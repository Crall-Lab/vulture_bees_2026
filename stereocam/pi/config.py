"""Load settings: built-in defaults, then the config file, then the USB override."""
import copy
import logging
import tomllib
from pathlib import Path

log = logging.getLogger("stereocam")

# Keep in step with ../config.toml (tests/test_recorder.py checks that they match).
DEFAULTS = {
    "video": {"fps": 50, "width": 0, "height": 0, "bitrate_mbps": 10.0, "segment_minutes": 5.0},
    "camera": {
        "exposure_us": 0, "min_exposure_us": 100, "max_exposure_us": 1000,
        "board_exposure_us": 8333, "gain": 0.0, "target_brightness": 70.0, "max_gain": 16.0,
        "red_gain": 2.0, "blue_gain": 1.8, "lens_position": 2.5,
        "server_camera": 0, "client_camera": 1,
    },
    "sync": {"enabled": True, "ready_frames": 100, "timeout_s": 20.0},
    "storage": {"use_usb": False, "sd_folder": "/srv/stereocam", "mount_point": "/mnt/ForageCam", "device": "/dev/sda1", "folder": "stereo",
                "min_free_gb": 2.0},
    "schedule": {
        "calibration_delay_s": 60, "calibration_duration_s": 30, "pause_after_calibration_s": 30,
        "session_minutes": 15.0, "active_start_hour": 5, "active_end_hour": 18,
        "halt_when_inactive": False,
    },
    "led": {"status_gpio": 0, "sync_flash_gpio": 0},
}

DEFAULT_PATHS = [Path("/etc/stereocam/config.toml"), Path(__file__).resolve().parent.parent / "config.toml"]


def _compatible(default, value):
    if isinstance(default, bool):
        return isinstance(value, bool)
    if isinstance(default, (int, float)):
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return isinstance(value, type(default))


def _merge(cfg, path):
    """Apply one TOML file over cfg. Bad entries are logged and skipped, never fatal."""
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        log.error("Ignoring config file %s: %s", path, e)
        return
    for section, values in data.items():
        if section not in cfg or not isinstance(values, dict):
            log.warning("%s: unknown section [%s] ignored", path, section)
            continue
        for key, value in values.items():
            if key not in cfg[section] or not _compatible(cfg[section][key], value):
                log.warning("%s: ignored [%s] %s = %r", path, section, key, value)
                continue
            cfg[section][key] = value


def load(path=None, override=None):
    cfg = copy.deepcopy(DEFAULTS)
    if path is None:
        path = next((p for p in DEFAULT_PATHS if p.exists()), None)
    elif not Path(path).exists():
        raise FileNotFoundError(f"Config file not found: {path}")
    if path is not None:
        _merge(cfg, path)
    if override is not None and Path(override).exists():
        log.info("Applying override %s", override)
        _merge(cfg, override)
    return cfg
