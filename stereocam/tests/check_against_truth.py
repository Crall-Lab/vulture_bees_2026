#!/usr/bin/env python3
"""Compare reconstruct.py output on synthetic video with the known positions.

    python check_against_truth.py OUTDIR      (the folder given to make_synthetic.py)
"""
import csv
import sys
from pathlib import Path

import numpy as np


def main():
    out = Path(sys.argv[1])
    truth = np.load(out / "truth.npz")
    estimated, true = [], []
    with open(out / "session" / "reconstruction" / "points3d.csv") as f:
        for row in csv.DictReader(f):
            frame = int(round(float(row["time_s"]) * 50))
            estimated.append([float(row[k]) for k in ("x_mm", "y_mm", "z_mm")])
            true.append(truth["points"][frame, int(row["corner_id"])])
    estimated, true = np.array(estimated), np.array(true)

    # Reconstruction is in camera-0 coordinates: find the rotation and shift (no scaling).
    a, b = estimated - estimated.mean(0), true - true.mean(0)
    U, _, Vt = np.linalg.svd(a.T @ b)
    D = np.diag([1, 1, np.sign(np.linalg.det(U @ Vt))])
    distance = np.linalg.norm(a @ U @ D @ Vt - b, axis=1)
    rms, p99 = np.sqrt(np.mean(distance ** 2)), np.percentile(distance, 99)
    scale = np.sum(np.linalg.norm(b, axis=1)) / np.sum(np.linalg.norm(a, axis=1))
    print(f"{len(distance)} points: error RMS {rms:.3f} mm, 99th percentile {p99:.3f} mm, "
          f"max {distance.max():.3f} mm, true/estimated scale {scale:.5f}")
    ok = rms < 0.5 and abs(scale - 1) < 0.005 and len(distance) > 1000
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
