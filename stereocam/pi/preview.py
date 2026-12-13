#!/usr/bin/env python3
"""Show both cameras on a monitor to aim and focus them (bench or setup use).

Uses the same image size, exposure and focus as recording. Prints, for each
camera, the mean brightness and a sharpness score (higher is sharper; compare
only while the view is unchanged). Stop the service first:

    sudo systemctl stop stereocam
    python3 preview.py
"""
import argparse
import os
import time
from pathlib import Path

import numpy as np
from picamera2 import Picamera2

import config
import rig


def open_window(camera, cam):
    """Start a camera with a preview window: cam0 on the left, cam1 on the right."""
    try:
        camera.stop_preview()      # measuring the light leaves a windowless preview behind
    except RuntimeError:
        pass                       # there was none
    camera.start_preview(True, x=20 + 660 * cam, y=60, width=640, height=360)
    camera.start()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--no-window", action="store_true", help="numbers only (e.g. over SSH)")
    parser.add_argument("--board", action="store_true", help="use the board-video exposure")
    args = parser.parse_args()
    if not args.no_window and not os.environ.get("DISPLAY"):
        print("No desktop to open windows on (run this from the Pi's own desktop). Numbers only.")
        args.no_window = True
    cfg = config.load(args.config)
    info = rig.camera_list()

    cameras, sizes, metered = [], [], []
    numbers = (cfg["camera"]["server_camera"], cfg["camera"]["client_camera"])
    for number in numbers:
        camera = Picamera2(number)
        size, sensor = rig.choose_sizes(info[number].get("Model", "unknown"), cfg)
        cameras.append((camera, size))
        sizes.append(sensor)
        metered.append(rig.meter(camera, size, sensor, cfg, args.board))
    metered = rig.common_exposure(metered, cfg, args.board)
    for cam, ((camera, size), sensor, (exposure, gain)) in enumerate(zip(cameras, sizes, metered)):
        camera.configure(rig.make_config(camera, size, sensor, rig.fixed_controls(cfg, exposure, gain)))
        if args.no_window:
            camera.start()
        else:
            open_window(camera, cam)
        print(f"cam{cam}: CSI {numbers[cam]}, {size[0]}x{size[1]}, exposure {exposure} us, gain {gain}")

    try:
        while True:
            parts = []
            for cam, (camera, (w, h)) in enumerate(cameras):
                y = camera.capture_array("main")[h // 4:3 * h // 4, w // 4:3 * w // 4].astype(np.float32)
                sharp = float(np.mean(np.diff(y, axis=0) ** 2) + np.mean(np.diff(y, axis=1) ** 2))
                clipped = 100 * float(np.mean(y >= 250))
                parts.append(f"cam{cam} bright {y.mean():3.0f} clip {clipped:3.1f}% sharp {sharp:5.1f}")
            print(" | ".join(parts), end="\r", flush=True)
            time.sleep(0.5)
    except KeyboardInterrupt:
        print()
    finally:
        for camera, _ in cameras:
            camera.stop()
            camera.close()


if __name__ == "__main__":
    main()
