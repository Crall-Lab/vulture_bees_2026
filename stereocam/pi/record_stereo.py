#!/usr/bin/env python3
"""Record synchronized video from both cameras (for bench testing).

    python3 record_stereo.py                       # 30 s into ~/stereocam_data/
    python3 record_stereo.py --duration 120 --out /mnt/ForageCam/test1
    python3 record_stereo.py --no-sync             # compare timing without sync
"""
import argparse
import logging
import signal
import sys
import threading
from datetime import datetime
from pathlib import Path

import config
import rig


def run(default_name, description, before=None, board=False):
    parser = argparse.ArgumentParser(description=description,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--duration", type=float, help="seconds")
    parser.add_argument("--out", type=Path, help="output folder (must not already hold video)")
    parser.add_argument("--config", type=Path, help="settings file (default: /etc/stereocam/config.toml)")
    parser.add_argument("--no-sync", action="store_true", help="do not use libcamera software sync")
    parser.add_argument("--delay", type=float, help="seconds to wait before recording")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    cfg = config.load(args.config)
    if args.no_sync:
        cfg["sync"]["enabled"] = False
    duration = args.duration or (cfg["schedule"]["calibration_duration_s"] if board else 30.0)
    out = args.out or Path.home() / "stereocam_data" / f"{default_name}_{datetime.now():%Y%m%d-%H%M%S}"

    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())    # Ctrl-C ends the recording cleanly
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    if before:
        before(args, stop)
    if stop.is_set():
        return 1

    session = rig.record_session(out, duration, cfg, stop_event=stop, note=default_name, board=board,
                                 on_recording=lambda: print("*** RECORDING ***", flush=True))
    print(f"\nSaved to {out}")
    for key, value in session["summary"].items():
        print(f"  {key:18s} {value}")
    print(f"  {'synced':18s} {session['synced']}")
    return 0 if session["summary"]["pairs"] else 1


if __name__ == "__main__":
    sys.exit(run("stereo", __doc__))
