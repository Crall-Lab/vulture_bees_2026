#!/usr/bin/env python3
"""Record the ChArUco calibration video from both cameras.

    python3 record_charuco.py                    # 10 s countdown, then 30 s
    python3 record_charuco.py --duration 60 --delay 20

It uses the same image size and focus as the bee recordings, which calibration
requires. Exposure is longer (board_exposure_us), so hold the board steady.
While it records:
  * move the board slowly through the whole volume the bees will use,
    including the edges and the near and far ends;
  * tilt it 30-45 degrees in different directions;
  * pause often, so frames are sharp;
  * keep it visible to BOTH cameras as much as you can.
Do not move the cameras or touch focus or aperture afterwards.
"""
import sys
import time

from record_stereo import run


def countdown(args, stop):
    remaining = int(10 if args.delay is None else args.delay)
    print("Get the board ready.")
    while remaining > 0 and not stop.is_set():
        print(f"  starting in {remaining} s", flush=True)
        time.sleep(min(5, remaining))
        remaining -= 5


if __name__ == "__main__":
    sys.exit(run("calibration", __doc__, before=countdown, board=True))
