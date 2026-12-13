#!/usr/bin/env python3
"""Run the camera unattended: calibration video first, then bee recordings.

Started at boot by systemd (stereocam.service). Each power-up makes a new
deployment folder on the USB drive (or the SD card if use_usb = false):

    <drive>/stereo/<hostname>/deploy_0001_<date>/
        calibration/             ChArUco video, recorded right after boot
        recordings/00000_<time>/ bee video, one folder per session
        stereocam.log

To recalibrate (end of a deployment, or after a bump), power-cycle the Pi.
"""
import argparse
import json
import logging
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import config
import rig
import status_led
import storage

log = logging.getLogger("stereocam")

# systemd provides these; /run is emptied at every boot, /var/lib is not.
RUN_DIR = Path(os.environ.get("RUNTIME_DIRECTORY", "/run/stereocam"))
STATE_DIR = Path(os.environ.get("STATE_DIRECTORY", "/var/lib/stereocam"))
CLOCK_MIN_YEAR = 2026       # an earlier date means the clock was never set
MAX_REBOOTS = 3             # reboots tried to revive hung cameras
STALLS_BEFORE_REBOOT = 3


def active_now(now, start_hour, end_hour):
    if start_hour == end_hour:
        return True
    if start_hour < end_hour:
        return start_hour <= now.hour < end_hour
    return now.hour >= start_hour or now.hour < end_hour     # window crosses midnight


def seconds_until_hour(now, hour):
    target = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return (target - now).total_seconds()


def read_json(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data))
    os.replace(tmp, path)


def next_number(folder, prefix=""):
    numbers = [0]
    if folder.exists():
        for child in folder.iterdir():
            digits = child.name.removeprefix(prefix).split("_")[0]
            if child.name.startswith(prefix) and digits.isdigit():
                numbers.append(int(digits) + 1)
    return max(numbers)


class Controller:
    def __init__(self, args):
        self.args = args
        self.stop = threading.Event()
        self.cfg = config.load(args.config)
        self.led = status_led.StatusLed(self.cfg["led"]["status_gpio"])
        self.log_handler = None

    def wait(self, seconds):
        """Sleep, keeping the watchdog happy. Returns True if asked to stop."""
        end = time.monotonic() + seconds
        while not self.stop.is_set() and time.monotonic() < end:
            rig.sd_notify("WATCHDOG=1")
            self.stop.wait(min(5.0, max(0.0, end - time.monotonic())))
        return self.stop.is_set()

    def mount(self):
        """Wait for the storage (USB drive or SD folder) to be usable. None if stopping."""
        while not self.stop.is_set():
            try:
                return Path(storage.ensure_ready(self.cfg))
            except (storage.StorageError, OSError, subprocess.SubprocessError) as e:
                if self.led.state != "no_drive":
                    log.error("%s", e)
                self.led.set("no_drive")
                self.wait(5)
        return None

    def log_to(self, deployment):
        if self.log_handler:
            log.removeHandler(self.log_handler)
            self.log_handler.close()
        self.log_handler = logging.FileHandler(deployment / "stereocam.log")
        self.log_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(self.log_handler)

    def open_deployment(self, drive):
        """Reuse this boot's deployment after a restart, otherwise start a new one."""
        root = drive / self.cfg["storage"]["folder"] / socket.gethostname()
        state = read_json(RUN_DIR / "state.json")
        if state is None:
            resume = read_json(STATE_DIR / "resume.json")   # we rebooted on purpose
            if resume:
                (STATE_DIR / "resume.json").unlink()
                # Powered on before the wake alarm: a person did it, so start afresh.
                if time.time() >= resume.pop("wake_at", 0) - 300:
                    state = resume
        if state is None or not (root / state["deployment"]).is_dir():
            name = f"deploy_{next_number(root, 'deploy_'):04d}_{datetime.now():%Y%m%d-%H%M}"
            state = {"deployment": name, "calibrated": False, "reboots": 0}
            (root / name).mkdir(parents=True)
        write_json(RUN_DIR / "state.json", state)
        return root / state["deployment"], state

    def calibrate(self, deployment, state):
        schedule = self.cfg["schedule"]
        if state["calibrated"] or self.args.skip_calibration or schedule["calibration_duration_s"] <= 0:
            return
        self.led.set("countdown")
        if self.wait(schedule["calibration_delay_s"]):
            return
        number = 0
        while (folder := deployment / ("calibration" if not number else f"calibration_{number}")).exists():
            number += 1
        session = rig.record_session(folder, schedule["calibration_duration_s"], self.cfg,
                                     stop_event=self.stop, note="calibration", board=True,
                                     on_recording=lambda: self.led.set("calibrating"))
        if session["completed"] and not self.stop.is_set():
            state["calibrated"] = True
            write_json(RUN_DIR / "state.json", state)
            self.led.set("countdown")
            self.wait(schedule["pause_after_calibration_s"])

    def halt_until_morning(self, state):
        """Power off and ask the clock to switch the Pi back on. True if halting."""
        seconds = int(seconds_until_hour(datetime.now(), self.cfg["schedule"]["active_start_hour"]))
        alarm = Path("/sys/class/rtc/rtc0/wakealarm")
        try:
            alarm.write_text("0")
            alarm.write_text(f"+{seconds}")
            if not alarm.read_text().strip():
                raise OSError("alarm was not accepted")
        except OSError as e:
            log.error("Cannot set the wake alarm, staying on: %s", e)
            return False
        write_json(STATE_DIR / "resume.json", {**state, "wake_at": time.time() + seconds})
        log.info("Halting for %d s", seconds)
        os.sync()
        subprocess.run(["systemctl", "poweroff"], check=False)
        return True

    def run_once(self):
        """Mount, calibrate, then record until stopped. Raises on camera or disk trouble."""
        drive = self.mount()
        if drive is None:
            return
        self.cfg = config.load(self.args.config, drive / "stereocam.toml")
        self.led.set_gpio(self.cfg["led"]["status_gpio"])
        deployment, state = self.open_deployment(drive)
        self.log_to(deployment)
        log.info("Deployment %s on %s, local time %s", deployment.name, socket.gethostname(),
                 datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z"))
        clock_ok = datetime.now().year >= CLOCK_MIN_YEAR
        if not clock_ok:
            log.warning("Clock is not set (check the RTC battery). Recording at all hours.")

        self.calibrate(deployment, state)
        schedule = self.cfg["schedule"]
        while not self.stop.is_set():
            start, end = schedule["active_start_hour"], schedule["active_end_hour"]
            now = datetime.now()
            if clock_ok and not self.args.once and not active_now(now, start, end):
                self.led.set("idle")
                if schedule["halt_when_inactive"] and self.halt_until_morning(state):
                    self.stop.wait(120)
                    return
                self.wait(60)
                continue

            if self.mount() is None:
                return
            if storage.free_gb(drive) < self.cfg["storage"]["min_free_gb"]:
                if self.led.state != "disk_full":
                    log.error("Storage is full. Not recording.")
                self.led.set("disk_full")
                self.wait(60)
                continue

            duration = schedule["session_minutes"] * 60
            if clock_ok and start != end and not self.args.once:
                duration = min(duration, max(seconds_until_hour(now, end), 1))
            recordings = deployment / "recordings"
            folder = recordings / f"{next_number(recordings):05d}_{now:%Y%m%d-%H%M%S}"
            self.record(drive, folder, duration)
            if state.get("reboots") or state.get("stalls"):
                state["reboots"] = state["stalls"] = 0
                write_json(RUN_DIR / "state.json", state)
            if self.args.once:
                return

    def record(self, drive, folder, duration):
        """One bee session, cut short if the drive is about to fill up."""
        session_stop = threading.Event()
        done = threading.Event()

        def watch():
            while not done.wait(1):
                if self.stop.is_set():
                    session_stop.set()
                    return
                try:
                    if storage.free_gb(drive) < self.cfg["storage"]["min_free_gb"]:
                        session_stop.set()
                        return
                except OSError:
                    pass

        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        try:
            rig.record_session(folder, duration, self.cfg, stop_event=session_stop, note="bees",
                               on_recording=lambda: self.led.set("recording"))
        finally:
            done.set()
            watcher.join()

    def reboot_for_cameras(self):
        """Last resort for a hung camera stack. Limited so it cannot loop for ever."""
        state = read_json(RUN_DIR / "state.json")
        if not state or state.get("reboots", 0) >= MAX_REBOOTS:
            return
        state["reboots"] = state.get("reboots", 0) + 1
        write_json(STATE_DIR / "resume.json", state)
        log.error("Rebooting to recover the cameras (attempt %d)", state["reboots"])
        os.sync()
        subprocess.run(["systemctl", "reboot"], check=False)

    def note_stall(self):
        """Count camera hangs across restarts; reboot if restarting is not helping."""
        state = read_json(RUN_DIR / "state.json")
        if not state:
            return
        state["stalls"] = state.get("stalls", 0) + 1
        if state["stalls"] >= STALLS_BEFORE_REBOOT:
            state["stalls"] = 0
            write_json(RUN_DIR / "state.json", state)
            self.reboot_for_cameras()
        else:
            write_json(RUN_DIR / "state.json", state)

    def run(self):
        failures = 0
        while not self.stop.is_set():
            started = time.monotonic()
            try:
                self.run_once()
                if self.args.once:
                    break
            except rig.CameraStall as e:
                # A hung camera cannot be closed from inside; restart the process.
                log.error("%s", e)
                self.led.set("error")
                self.wait(10)
                if self.args.once:
                    return 1
                self.note_stall()
                os._exit(3)
            except Exception:
                log.exception("Recording failed")
                self.led.set("error")
                if self.args.once:
                    return 1
                failures = 1 if time.monotonic() - started > 600 else failures + 1
                if failures >= 5:
                    failures = 0
                    self.reboot_for_cameras()
                self.wait(30)
        return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--skip-calibration", action="store_true")
    parser.add_argument("--once", action="store_true", help="one recording session, then exit (testing)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s", stream=sys.stdout)

    controller = Controller(args)
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: controller.stop.set())
    rig.sd_notify("READY=1")
    try:
        return controller.run()
    finally:
        controller.led.close()


if __name__ == "__main__":
    sys.exit(main())
