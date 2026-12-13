#!/usr/bin/env python3
"""Line up the two cameras' frames using their sensor timestamps.

Both cameras on one Pi are stamped by the same kernel clock, so the timestamps
can be compared directly. Each video file has a .csv next to it with one row per
saved frame, in the same order as the frames in the video.

Usage: python3 pairing.py SESSION_DIR      (prints a summary, writes pairs.csv)

Standard library only, so it runs on the Pi and on the analysis computer.
"""
import bisect
import csv
import json
import sys
from dataclasses import dataclass
from pathlib import Path

VIDEO_SUFFIXES = (".h264", ".mp4", ".avi", ".mkv")


@dataclass
class Frame:
    video: Path      # video file holding this frame
    index: int       # frame number inside that file
    sensor_us: int   # sensor timestamp, microseconds


def load_camera(session_dir, cam):
    """All saved frames of one camera, across its video segments, in time order."""
    frames = []
    for csv_path in sorted(Path(session_dir).glob(f"cam{cam}_*.csv")):
        video = next((csv_path.with_suffix(s) for s in VIDEO_SUFFIXES
                      if csv_path.with_suffix(s).exists()), None)
        if video is None:
            continue
        with open(csv_path, newline="", errors="replace") as f:
            for row in csv.DictReader(f):
                try:
                    if None in row.values():
                        raise ValueError("short row")
                    frames.append(Frame(video, int(row["frame"]), int(row["sensor_us"])))
                except (KeyError, TypeError, ValueError):
                    break   # half-written last line after a power cut
    return frames


def pair_frames(a, b, max_offset_us):
    """Mutual nearest neighbours in time. Returns [(index_in_a, index_in_b), ...]."""
    ta = [f.sensor_us for f in a]
    tb = [f.sensor_us for f in b]

    def nearest(times, t):
        i = bisect.bisect_left(times, t)
        options = [k for k in (i - 1, i) if 0 <= k < len(times)]
        return min(options, key=lambda k: abs(times[k] - t)) if options else None

    pairs = []
    for i, t in enumerate(ta):
        j = nearest(tb, t)
        if j is not None and abs(tb[j] - t) <= max_offset_us and nearest(ta, tb[j]) == i:
            pairs.append((i, j))
    return pairs


def missing_frames(times_us, period_us):
    """Number of frames lost between saved frames, judged from gaps in the timestamps."""
    return sum(max(0, round((t1 - t0) / period_us) - 1) for t0, t1 in zip(times_us, times_us[1:]))


def _percentile(sorted_values, q):
    return sorted_values[min(len(sorted_values) - 1, int(q * len(sorted_values)))]


def summarize(session_dir, fps):
    """Frame counts, drops and left-right timing offsets for one session."""
    cams = [load_camera(session_dir, c) for c in (0, 1)]
    period = 1e6 / fps
    pairs = pair_frames(cams[0], cams[1], period / 2)
    signed = [cams[1][j].sensor_us - cams[0][i].sensor_us for i, j in pairs]
    offsets = sorted(abs(d) for d in signed)
    out = {"fps": fps, "pairs": len(pairs)}
    for c, frames in enumerate(cams):
        out[f"cam{c}_frames"] = len(frames)
        out[f"cam{c}_missing"] = missing_frames([f.sensor_us for f in frames], period)
    if offsets:
        out["offset_median_ms"] = _percentile(offsets, 0.5) / 1000
        out["offset_p95_ms"] = _percentile(offsets, 0.95) / 1000
        out["offset_max_ms"] = offsets[-1] / 1000
    return out, cams, pairs


def session_fps(session_dir, default=50.0):
    try:
        return float(json.loads((Path(session_dir) / "session.json").read_text())["settings"]["video"]["fps"])
    except (OSError, ValueError, KeyError, TypeError):
        return default


def main(argv):
    if len(argv) != 2:
        print(__doc__)
        return 2
    session = Path(argv[1])
    summary, cams, pairs = summarize(session, session_fps(session))
    if not pairs:
        print(f"No paired frames found in {session}")
        return 1
    with open(session / "pairs.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["cam0_video", "cam0_frame", "cam1_video", "cam1_frame", "offset_us"])
        for i, j in pairs:
            a, b = cams[0][i], cams[1][j]
            w.writerow([a.video.name, a.index, b.video.name, b.index, b.sensor_us - a.sensor_us])
    for key, value in summary.items():
        print(f"{key:18s} {value}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
