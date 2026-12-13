"""Stand-in for Picamera2. It imitates only the behaviour our scripts rely on.

Both fake cameras tick on the same time grid (as if synced); cam1 is offset by
OFFSET_US. Set attributes on FAKE to provoke faults.
"""
import threading
import time

import numpy as np


class _Fake:
    def reset(self):
        self.offset_us = 120        # cam1 lags cam0 by this much
        self.client_syncs = True
        self.stall_after = None     # (camera number, frames)
        self.drop = set()           # (camera number, frame number)
        self.scene_brightness = 40.0   # image level at 1000 us, gain 1
        self.screen_brightness = None  # a small bright patch (a phone), same units

    def __init__(self):
        self.reset()


FAKE = _Fake()


class _Request:
    def __init__(self, metadata):
        self._metadata = metadata

    def get_metadata(self):
        return self._metadata


class Picamera2:
    @staticmethod
    def global_camera_info():
        return [{"Model": "imx296", "Id": f"/fake/i2c/{n}", "Num": n} for n in (0, 1)]

    def __init__(self, number):
        self.number = number
        self.camera_controls = {"AwbEnable": None, "ColourGains": None}
        self.pre_callback = None
        self.preview = None             # None, "null" (no window) or "window"
        self._encoder = None
        self._thread = None
        self._running = threading.Event()
        self._controls = {}
        self._config = None

    def create_video_configuration(self, **kwargs):
        return kwargs

    def configure(self, config):
        self._config = config
        self._controls = dict(config["controls"])

    def set_controls(self, controls):
        self._controls.update(controls)

    def capture_array(self, name):
        width, height = self._config["main"]["size"]
        light = self._controls["ExposureTime"] * self._controls["AnalogueGain"] / 1000
        image = np.full((height * 3 // 2, width), min(255.0, FAKE.scene_brightness * light ** (1 / 2.2)),
                        dtype=np.uint8)
        if FAKE.screen_brightness:
            image[: height // 5, : width // 5] = min(255.0, FAKE.screen_brightness * light ** (1 / 2.2))
        return image

    def start_encoder(self, encoder, output, name="main"):
        self._encoder = encoder
        encoder.start(output)

    def start_preview(self, preview=None, **kwargs):
        if self.preview:
            raise RuntimeError("An event loop is already running")
        self.preview = "window" if preview else "null"

    def stop_preview(self):
        if not self.preview:
            raise RuntimeError("No preview specified.")
        self.preview = None

    def start(self, show_preview=False):
        if not self.preview:            # otherwise show_preview is silently ignored
            self.start_preview(show_preview)
        self._running.set()
        self._thread = threading.Thread(target=self._frames, daemon=True)
        self._thread.start()

    def _frames(self):
        period_ns = int(1e9 / self._controls["FrameRate"])
        tick = time.monotonic_ns() // period_ns
        started_tick = None
        count = 0
        while self._running.is_set():
            tick += 1
            time.sleep(max(0, (tick * period_ns - time.monotonic_ns()) / 1e9))
            count += 1
            if FAKE.stall_after == (self.number, count):
                return
            if (self.number, count) in FAKE.drop or self._encoder is None:
                continue
            started_tick = started_tick or tick
            role = self._controls.get("SyncMode")
            ready = role is not None and tick - started_tick >= 5 and (role == 1 or FAKE.client_syncs)
            stamp = tick * period_ns + (FAKE.offset_us * 1000 if self.number else 0)
            request = _Request({"SensorTimestamp": stamp, "SyncReady": ready, "SyncTimer": 0,
                                "ExposureTime": self._controls["ExposureTime"],
                                "AnalogueGain": self._controls["AnalogueGain"]})
            if self.pre_callback:
                self.pre_callback(request)
            self._encoder.encode("main", request)

    def stop(self):
        self._running.clear()
        if self._thread:
            self._thread.join()
            self._thread = None

    def stop_recording(self):
        self.stop()
        if self._encoder:
            self._encoder.stop()
            self._encoder = None

    def close(self):
        pass
