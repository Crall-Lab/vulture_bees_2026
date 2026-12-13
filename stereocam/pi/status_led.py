"""Blink codes on the Pi's green ACT LED, the only display in the field."""
import logging
import threading
from pathlib import Path

log = logging.getLogger("stereocam")

# state: list of (seconds on, seconds off), repeated
PATTERNS = {
    "starting":    [(1.0, 0.0)],                                      # solid
    "countdown":   [(0.5, 0.5)],                                      # 1 per second: get the board
    "calibrating": [(0.1, 0.1)],                                      # fast flicker: move the board
    "recording":   [(0.08, 0.15), (0.08, 2.7)],                       # double blink every 3 s
    "idle":        [(0.08, 9.9)],                                     # one blink every 10 s
    "no_drive":    [(0.2, 0.2), (0.2, 0.2), (0.2, 1.5)],              # three blinks, pause
    "disk_full":   [(2.0, 2.0)],                                      # slow on / off
    "error":       [(0.6, 0.3), (0.1, 0.3), (0.1, 0.3), (0.1, 1.5)],  # one long, three short
    "off":         [(0.0, 1.0)],
}


class StatusLed:
    def __init__(self, gpio_pin=0, act_dir="/sys/class/leds/ACT"):
        self.act = Path(act_dir)
        self.gpio = None
        self.state = "starting"
        self._changed = threading.Event()
        self._closing = False
        try:
            (self.act / "trigger").write_text("none")
        except OSError as e:
            log.info("ACT LED not controllable (needs root on the Pi): %s", e)
            self.act = None
        self.set_gpio(gpio_pin)
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def set_gpio(self, pin):
        if pin and self.gpio is None:
            try:
                from gpiozero import LED
                self.gpio = LED(pin)
            except Exception as e:
                log.warning("Status LED on GPIO %s unavailable: %s", pin, e)

    def set(self, state):
        if state != self.state:
            log.info("State: %s", state)
            self.state = state
            self._changed.set()

    def _write(self, on):
        if self.act:
            try:
                (self.act / "brightness").write_text("1" if on else "0")
            except OSError:
                pass
        if self.gpio:
            self.gpio.on() if on else self.gpio.off()

    def _run(self):
        while not self._closing:
            self._changed.clear()
            for on_s, off_s in PATTERNS[self.state]:
                for on, seconds in ((True, on_s), (False, off_s)):
                    if seconds and not self._changed.is_set():
                        self._write(on)
                        self._changed.wait(seconds)

    def close(self):
        self._closing = True
        self._changed.set()
        self._thread.join(timeout=2)
        self._write(False)
        if self.act:
            try:
                (self.act / "trigger").write_text("mmc0")   # back to SD card activity
            except OSError:
                pass
        if self.gpio:
            self.gpio.close()
