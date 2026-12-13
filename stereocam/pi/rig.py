"""Record from both cameras at once, with libcamera software sync.

One process drives both cameras. cam0 is the sync server and cam1 the client:
the client nudges its frame timing to match the server, and both start saving
once libcamera reports SyncReady. Every saved frame's sensor timestamp goes into
a .csv beside the video, so frames are matched afterwards by time (pairing.py),
whether or not sync worked.
"""
import json
import logging
import os
import socket
import threading
import time
from datetime import datetime
from pathlib import Path

import numpy as np
from libcamera import controls
from picamera2 import Picamera2
from picamera2.encoders import H264Encoder
from picamera2.outputs import Output

import pairing

log = logging.getLogger("stereocam")

STALL_S = 10.0       # no frames for this long means the camera stack has hung
FSYNC_EVERY_S = 10.0
BOARD_HIGHLIGHT = 220    # board video: brightest parts of the image are kept below this

# model: (saved image size, sensor readout size). Unknown models get (1280, 720).
MODEL_SIZES = {
    "imx296": ((1456, 1088), (1456, 1088)),   # Global Shutter camera
    "imx708": ((1536, 864), (2304, 1296)),    # Camera Module 3, full field of view
    "imx477": ((1332, 990), (1332, 990)),     # HQ camera, cropped high-speed mode
}


class CameraError(RuntimeError):
    pass


class CameraStall(CameraError):
    """A camera stopped delivering frames. The process should exit and restart."""


def sd_notify(message):
    """Tell systemd we are alive (does nothing when not run as a service)."""
    address = os.environ.get("NOTIFY_SOCKET")
    if not address:
        return
    if address.startswith("@"):
        address = "\0" + address[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.sendto(message.encode(), address)
    except OSError:
        pass


class SegmentClock:
    """Shared time origin, so both cameras cut their files at the same moments."""

    def __init__(self, segment_s):
        self.segment_us = max(1, round(segment_s)) * 1_000_000    # whole seconds
        self.origin_us = None
        self._lock = threading.Lock()

    def segment(self, sensor_us):
        with self._lock:
            if self.origin_us is None:
                # Keyframes come once a second. Putting the boundaries half way
                # between them makes both cameras cut at the same keyframe (unless
                # frames were dropped; pairing works across files either way).
                self.origin_us = sensor_us - 500_000
        return (sensor_us - self.origin_us) // self.segment_us


class SegmentedOutput(Output):
    """Writes H.264 to numbered files, with a timestamp row for every frame."""

    def __init__(self, directory, cam, encoder, clock, frame_info):
        super().__init__()
        self.directory = Path(directory)
        self.cam = cam
        self.encoder = encoder
        self.clock = clock
        self.frame_info = frame_info   # sensor_us -> (sync_timer_us, exposure_us, gain)
        self.error = None
        self.count = 0                 # frames written, all segments
        self._lock = threading.Lock()
        self._video = self._csv = None
        self._segment = -1             # clock segment of the open file
        self._file_number = 0
        self._index = 0
        # Offset from the sensor's clock to wall-clock time, for human-readable stamps.
        self._wall_offset_ns = time.time_ns() - time.clock_gettime_ns(time.CLOCK_MONOTONIC)

    def outputframe(self, frame, keyframe=True, timestamp=None, packet=None, audio=False):
        if audio or not self.recording or timestamp is None or self.error:
            return
        # The encoder reports time since its first frame; add that back on.
        sensor_us = self.encoder.firsttimestamp + timestamp
        try:
            with self._lock:
                segment = self.clock.segment(sensor_us)
                if keyframe and (self._video is None or segment > self._segment):
                    self._open_next(segment)
                if self._video is None:
                    return             # wait for the first keyframe
                self._video.write(frame)
                sync_timer, exposure, gain = self.frame_info.pop(sensor_us, ("", "", ""))
                wall = datetime.fromtimestamp((sensor_us * 1000 + self._wall_offset_ns) / 1e9)
                self._csv.write(f"{self._index},{sensor_us},{wall.isoformat()},"
                                f"{sync_timer},{exposure},{gain}\n")
                self._index += 1
                self.count += 1
        except OSError as e:           # disk full, drive unplugged, ...
            self.error = e

    def _open_next(self, segment):
        self._close_files()
        stem = self.directory / f"cam{self.cam}_{self._file_number:04d}"
        self._video = open(f"{stem}.h264", "wb")
        self._csv = open(f"{stem}.csv", "w", buffering=1)
        self._csv.write("frame,sensor_us,wall_time,sync_timer_us,exposure_us,gain\n")
        self._segment = segment
        self._file_number += 1
        self._index = 0

    def sync_to_disk(self):
        """Push data to the drive, to limit what a power cut can lose."""
        with self._lock:
            if self._video is None:
                return
            self._video.flush()
            fds = [os.dup(self._video.fileno()), os.dup(self._csv.fileno())]
        for fd in fds:                 # outside the lock: fsync can be slow
            try:
                os.fsync(fd)
            except OSError as e:
                self.error = self.error or e
            finally:
                os.close(fd)

    def _close_files(self):
        for f in (self._video, self._csv):
            if f is not None:
                try:
                    f.flush()
                    os.fsync(f.fileno())
                except OSError as e:
                    self.error = self.error or e
                try:
                    f.close()
                except OSError as e:
                    self.error = self.error or e
        self._video = self._csv = None

    def stop(self):
        super().stop()
        with self._lock:
            self._close_files()


def camera_list():
    cameras = Picamera2.global_camera_info()
    if len(cameras) < 2:
        raise CameraError(f"Need 2 cameras, found {len(cameras)}: {cameras}")
    return cameras


def choose_sizes(model, cfg):
    """(saved image size, sensor size or None)."""
    width, height = cfg["video"]["width"], cfg["video"]["height"]
    main, sensor = MODEL_SIZES.get(model.split("_")[0], ((1280, 720), None))
    if width and height:
        main = (width, height)
    return main, sensor


def make_config(camera, main_size, sensor_size, wanted_controls):
    """Video configuration, skipping controls this camera does not have."""
    optional = ("AfMode", "LensPosition", "AwbEnable", "ColourGains")
    usable = {k: v for k, v in wanted_controls.items()
              if k not in optional or k in camera.camera_controls}
    kwargs = {"main": {"size": main_size, "format": "YUV420"}, "controls": usable, "buffer_count": 8}
    if sensor_size:
        kwargs["sensor"] = {"output_size": sensor_size, "bit_depth": 10}
    return camera.create_video_configuration(**kwargs)


def fixed_controls(cfg, exposure_us, gain):
    """Manual exposure, gain, white balance and focus: nothing may drift."""
    c = cfg["camera"]
    wanted = {
        "FrameRate": float(cfg["video"]["fps"]),
        "AeEnable": False,
        "ExposureTime": int(exposure_us),
        "AnalogueGain": float(gain),
        "AwbEnable": False,
        "ColourGains": (float(c["red_gain"]), float(c["blue_gain"])),
        "LensPosition": float(c["lens_position"]),
    }
    if hasattr(controls, "AfModeEnum"):
        wanted["AfMode"] = controls.AfModeEnum.Manual
    return wanted


def exposure_limits(cfg, board):
    """((shortest, longest) exposure in us, (lowest, highest) gain) allowed."""
    c = cfg["camera"]
    if board:
        return (c["min_exposure_us"], c["board_exposure_us"]), (1.0, c["max_gain"])
    exposure, gain = c["exposure_us"], c["gain"]
    exposures = (exposure, exposure) if exposure else (c["min_exposure_us"], c["max_exposure_us"])
    gains = (gain, gain) if gain else (1.0, c["max_gain"])
    return exposures, gains


def split_light(light, exposures, gains, board):
    """Turn a wanted exposure x gain into the two settings.

    Bees: the shortest exposure possible (high gain first), to limit motion blur.
    Board: the longest allowed (low gain first). It is held still, and a long
    exposure also evens out flickering lamps and phone screens.
    """
    exposure = light / (gains[0] if board else gains[1])
    exposure = int(round(min(max(exposure, exposures[0]), exposures[1])))
    gain = min(max(light / exposure, gains[0]), gains[1])
    return exposure, round(gain, 2)


def meter(camera, main_size, sensor_size, cfg, board=False):
    """Choose (exposure_us, gain) for the light there is now. They then stay fixed."""
    exposures, gains = exposure_limits(cfg, board)
    if exposures[0] == exposures[1] and gains[0] == gains[1]:
        return int(exposures[0]), float(gains[0])
    target = cfg["camera"]["target_brightness"]
    width, height = main_size
    lowest, highest = exposures[0] * gains[0], exposures[1] * gains[1]
    light = min(max(2000.0, lowest), highest)
    start = split_light(light, exposures, gains, board)
    camera.configure(make_config(camera, main_size, sensor_size, fixed_controls(cfg, *start)))
    camera.start()
    try:
        for _ in range(10):
            exposure, gain = split_light(light, exposures, gains, board)
            camera.set_controls({"ExposureTime": exposure, "AnalogueGain": gain})
            time.sleep(0.3)
            image = camera.capture_array("main")[:height, :width]       # Y plane
            mean = float(image.mean())
            # The image is gamma encoded, so brightness rises slowly with light.
            factor = (target / max(mean, 1.0)) ** 2.2
            brightest = float(np.percentile(image[::4, ::4], 99.5))
            if board:     # a clipped board (or phone screen) cannot be detected
                factor = min(factor, 0.4 if brightest >= 250 else (BOARD_HIGHLIGHT / max(brightest, 1.0)) ** 2.2)
            new = min(max(light * min(max(factor, 0.25), 4.0), lowest), highest)
            done = abs(new - light) <= 0.05 * light
            light = new
            if done:
                break
    finally:
        camera.stop()
    if mean < target / 2 and light >= highest:
        log.warning("Very dark (mean brightness %.0f) even at the longest exposure and highest gain.", mean)
    if board and brightest >= 250 and light <= lowest:
        log.warning("The board is overexposed. Lower the screen brightness or the light on it.")
    return split_light(light, exposures, gains, board)


def common_exposure(settings, cfg, board=False):
    """Give both cameras the same exposure time, making up any difference with gain."""
    _, gains = exposure_limits(cfg, board)
    exposure = (min if board else max)(e for e, _ in settings)
    return [(exposure, round(min(max(e * g / exposure, gains[0]), gains[1]), 2)) for e, g in settings]


def sync_supported():
    """Both libcamera and Picamera2 have to be new enough."""
    return (hasattr(controls, "rpi") and hasattr(controls.rpi, "SyncModeEnum")
            and hasattr(H264Encoder(), "sync"))


class _Flasher:
    """Optional LED in view of both cameras: a timing check independent of software."""

    def __init__(self, pin):
        self.led, self.events = None, []
        if pin:
            try:
                from gpiozero import LED
                self.led = LED(pin)
            except Exception as e:     # never let an LED stop a recording
                log.warning("Sync flash LED on GPIO %s unavailable: %s", pin, e)

    def flash(self, label, times=3):
        if not self.led:
            return
        for _ in range(times):
            on = time.clock_gettime_ns(time.CLOCK_MONOTONIC) // 1000
            self.led.on()
            time.sleep(0.1)
            self.led.off()
            self.events.append({"label": label, "sensor_clock_on_us": on})
            time.sleep(0.2)

    def close(self):
        if self.led:
            self.led.close()


def record_session(out_dir, duration_s, cfg, stop_event=None, on_recording=None, note="", board=False):
    """Record both cameras into out_dir for duration_s. Returns the session summary."""
    stop_event = stop_event or threading.Event()
    out_dir = Path(out_dir)
    if any(out_dir.glob("cam*.h264")):
        raise CameraError(f"{out_dir} already holds video; refusing to overwrite it")

    info = camera_list()
    numbers = [cfg["camera"]["server_camera"], cfg["camera"]["client_camera"]]
    if sorted(numbers) != [0, 1]:
        raise CameraError(f"server_camera and client_camera must be 0 and 1, got {numbers}")
    fps = float(cfg["video"]["fps"])
    use_sync = bool(cfg["sync"]["enabled"])
    if use_sync and not sync_supported():
        log.warning("This camera software has no software sync; run 'sudo apt full-upgrade'. Recording unsynced.")
        use_sync = False

    cameras, outputs, encoders, meta = [], [], [], []
    stalled = False
    flasher = _Flasher(cfg["led"]["sync_flash_gpio"])
    last_frame = [time.monotonic(), time.monotonic()]
    session = {"started": datetime.now().isoformat(), "note": note, "settings": cfg,
               "sync_requested": use_sync, "synced": False, "cameras": meta, "completed": False}
    clock = SegmentClock(cfg["video"]["segment_minutes"] * 60)
    try:
        sizes, metered = [], []
        for number in numbers:
            camera = Picamera2(number)
            cameras.append(camera)
            sizes.append(choose_sizes(info[number].get("Model", "unknown"), cfg))
            metered.append(meter(camera, *sizes[-1], cfg, board))
        metered = common_exposure(metered, cfg, board)

        for cam, number in enumerate(numbers):
            camera = cameras[cam]
            model = info[number].get("Model", "unknown")
            (main_size, sensor_size), (exposure, gain) = sizes[cam], metered[cam]
            wanted = fixed_controls(cfg, exposure, gain)
            if use_sync:
                role = "Server" if cam == 0 else "Client"
                wanted["SyncMode"] = getattr(controls.rpi.SyncModeEnum, role)
                if cam == 0:
                    wanted["SyncFrames"] = int(cfg["sync"]["ready_frames"])
            camera.configure(make_config(camera, main_size, sensor_size, wanted))
            meta.append({"cam": cam, "csi_number": number, "model": model,
                         "id": info[number].get("Id", ""), "size": list(main_size),
                         "exposure_us": exposure, "gain": gain})
            log.info("cam%d: %s, exposure %d us, gain %s", cam, model, exposure, gain)

            encoder = H264Encoder(bitrate=int(cfg["video"]["bitrate_mbps"] * 1e6),
                                  iperiod=int(round(fps)), framerate=int(round(fps)))
            encoder.sync_enable = use_sync     # hold back frames until SyncReady
            frame_info = {}

            def before_encode(request, cam=cam, frame_info=frame_info):
                last_frame[cam] = time.monotonic()
                m = request.get_metadata()
                frame_info[int(m["SensorTimestamp"] / 1000)] = (
                    m.get("SyncTimer", ""), m.get("ExposureTime", ""), m.get("AnalogueGain", ""))
                while len(frame_info) > 500:   # frames dropped before saving
                    del frame_info[next(iter(frame_info))]

            camera.pre_callback = before_encode
            encoders.append(encoder)
            outputs.append(SegmentedOutput(out_dir, cam, encoder, clock, frame_info))

        out_dir.mkdir(parents=True, exist_ok=True)   # only once both cameras are ready
        _write_json(out_dir / "session.json", session)
        for cam in (1, 0):                     # client first, so it is listening
            cameras[cam].start_encoder(encoders[cam], outputs[cam], name="main")
            last_frame[cam] = time.monotonic()
            cameras[cam].start()

        if use_sync:
            session["synced"] = _wait_for_sync(encoders, cfg["sync"]["timeout_s"], stop_event)
            if not session["synced"] and not stop_event.is_set():
                log.warning("Cameras did not sync (see check_sync_network.py). Recording unsynced.")
                for encoder in encoders:
                    encoder.sync_enable = False
        log.info("Recording to %s (synced=%s)", out_dir, session["synced"])
        if on_recording:
            on_recording()
        flasher.flash("start")

        end = time.monotonic() + duration_s
        next_fsync = time.monotonic() + FSYNC_EVERY_S
        while time.monotonic() < end and not stop_event.is_set():
            stop_event.wait(min(0.2, max(0.0, end - time.monotonic())))
            sd_notify("WATCHDOG=1")
            now = time.monotonic()
            for output in outputs:
                if output.error:
                    raise OSError(f"Writing video failed: {output.error}")
            if any(now - t > STALL_S for t in last_frame):
                stalled = True
                raise CameraStall(f"No frames for {STALL_S:.0f} s from cam"
                                  f"{[i for i, t in enumerate(last_frame) if now - t > STALL_S]}")
            if now >= next_fsync:
                next_fsync = now + FSYNC_EVERY_S
                for output in outputs:
                    output.sync_to_disk()
        flasher.flash("end")
        session["completed"] = True
    finally:
        flasher.close()
        if not stalled:                        # stopping a hung camera can hang too
            for camera in cameras:
                for action in (camera.stop_recording, camera.close):
                    try:
                        action()
                    except Exception as e:
                        log.warning("Camera shutdown: %s", e)
        for output in outputs:
            if output.recording:
                output.stop()

    for output in outputs:
        if output.error:
            raise OSError(f"Writing video failed: {output.error}")
    session["finished"] = datetime.now().isoformat()
    session["sync_flashes"] = flasher.events
    session["summary"] = pairing.summarize(out_dir, fps)[0]
    _write_json(out_dir / "session.json", session)
    _log_summary(session)
    return session


def _wait_for_sync(encoders, timeout_s, stop_event):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline and not stop_event.is_set():
        if all(e.sync.is_set() for e in encoders):
            return True
        sd_notify("WATCHDOG=1")
        time.sleep(0.05)
    return False


def _write_json(path, data):
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _log_summary(session):
    s = session["summary"]
    log.info("Frames cam0=%s cam1=%s paired=%s missing=%s/%s offset median=%s ms p95=%s ms",
             s["cam0_frames"], s["cam1_frames"], s["pairs"], s["cam0_missing"], s["cam1_missing"],
             s.get("offset_median_ms"), s.get("offset_p95_ms"))
    frames = max(s["cam0_frames"], 1)
    if (s["cam0_missing"] + s["cam1_missing"]) / frames > 0.01:
        log.warning("More than 1%% of frames were dropped. Lower fps or size in the config.")
    if session["synced"] and s.get("offset_median_ms", 0) > 1.0:
        log.warning("Cameras reported sync but frames are more than 1 ms apart.")
