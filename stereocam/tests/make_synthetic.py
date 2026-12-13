#!/usr/bin/env python3
"""Make fake stereo video of the ChArUco board with known 3D positions.

    python make_synthetic.py OUTDIR [--seconds 24]

Writes OUTDIR/session/ in the same form the Pi records (raw H.264 + csv), and
OUTDIR/truth.npz with the true corner positions and camera geometry. Needs
ffmpeg. Used to check reconstruct.py against a known answer.
"""
import argparse
import subprocess
from pathlib import Path

import cv2
import numpy as np

FPS = 50
SIZE = (1456, 1088)
SQUARE, MARKER = 15.0, 11.0
TEXTURE_PX_PER_MM = 10
MARGIN_MM = 10                 # white border of the printed sheet
OFFSET_US = 150                # cam1 exposes this much later than cam0
DROPPED_FRAME = 137            # cam1 loses this one


def look_at(centre, target=np.zeros(3)):
    """World-to-camera rotation and translation (OpenCV axes; world y points down)."""
    z = (target - centre) / np.linalg.norm(target - centre)
    x = np.cross([0.0, 1.0, 0.0], z)
    x /= np.linalg.norm(x)
    R = np.stack([x, np.cross(z, x), z])
    return R, -R @ centre


def cameras():
    out = []
    for azimuth, elevation, distance, focal, k1 in [(-28, 8, 420, 1739, -0.10), (28, 14, 440, 1752, -0.12)]:
        a, e = np.radians(azimuth), np.radians(elevation)
        centre = distance * np.array([np.sin(a) * np.cos(e), -np.sin(e), -np.cos(a) * np.cos(e)])
        K = np.array([[focal, 0, SIZE[0] / 2 + 6], [0, focal, SIZE[1] / 2 - 4], [0, 0, 1]], float)
        R, t = look_at(centre)
        out.append({"K": K, "dist": np.array([k1, 0.02, 0, 0, 0.0]), "R": R, "t": t, "centre": centre})
    return out


def board_pose(time_s):
    """Smooth hand-like motion: the board drifts through the volume and tilts."""
    s = time_s
    angles = np.radians([32 * np.sin(1.9 * s), 36 * np.sin(1.3 * s + 1), 22 * np.sin(0.8 * s + 2)])
    R, _ = cv2.Rodrigues(angles)
    position = np.array([85 * np.sin(0.9 * s), 55 * np.sin(1.4 * s + 0.5), 70 * np.sin(0.55 * s + 1)])
    centre_on_board = np.array([3.5 * SQUARE, 2.5 * SQUARE, 0])
    return R, position - R @ centre_on_board


def texture():
    board = cv2.aruco.CharucoBoard((7, 5), SQUARE, MARKER,
                                   cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50))
    image = board.generateImage((int(7 * SQUARE * TEXTURE_PX_PER_MM), int(5 * SQUARE * TEXTURE_PX_PER_MM)))
    margin = MARGIN_MM * TEXTURE_PX_PER_MM
    image = cv2.copyMakeBorder(image, margin, margin, margin, margin, cv2.BORDER_CONSTANT, value=255)
    return cv2.GaussianBlur(image, (0, 0), 1.0)


def pixel_rays(camera):
    """For every pixel, its direction in normalised camera coordinates (distortion removed)."""
    u, v = np.meshgrid(np.arange(SIZE[0], dtype=np.float32), np.arange(SIZE[1], dtype=np.float32))
    pixels = np.stack([u, v], axis=-1).reshape(-1, 1, 2)
    xy = cv2.undistortPoints(pixels, camera["K"], camera["dist"]).reshape(SIZE[1], SIZE[0], 2)
    return np.concatenate([xy, np.ones((SIZE[1], SIZE[0], 1), np.float32)], axis=-1)


def render(camera, rays, image, R_board, t_board, noise):
    R = camera["R"] @ R_board
    t = camera["R"] @ t_board + camera["t"]
    H = np.column_stack([R[:, 0], R[:, 1], t])          # board plane -> normalised image
    plane = rays @ np.linalg.inv(H).T.astype(np.float32)
    mm_x, mm_y = plane[..., 0] / plane[..., 2], plane[..., 1] / plane[..., 2]
    map_x = ((mm_x + MARGIN_MM) * TEXTURE_PX_PER_MM - 0.5).astype(np.float32)
    map_y = ((mm_y + MARGIN_MM) * TEXTURE_PX_PER_MM - 0.5).astype(np.float32)
    behind = plane[..., 2] <= 0
    map_x[behind] = -1e4
    frame = cv2.remap(image, map_x, map_y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=110)
    return np.clip(frame + noise, 0, 255).astype(np.uint8)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("out", type=Path)
    parser.add_argument("--seconds", type=float, default=24)
    args = parser.parse_args()
    session = args.out / "session"
    session.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(1)
    image = texture()
    cams = cameras()
    rays = [pixel_rays(c) for c in cams]
    n_frames = int(args.seconds * FPS)
    start_us = 5_000_000_000
    corners = np.array([[(i + 1) * SQUARE, (j + 1) * SQUARE, 0] for j in range(4) for i in range(6)])

    for c, camera in enumerate(cams):
        video = session / f"cam{c}_0000.h264"
        ffmpeg = subprocess.Popen(
            ["ffmpeg", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "gray",
             "-s", f"{SIZE[0]}x{SIZE[1]}", "-r", str(FPS), "-i", "-", "-c:v", "libx264",
             "-preset", "ultrafast", "-tune", "zerolatency", "-b:v", "10M", "-g", str(FPS),
             "-pix_fmt", "yuv420p", "-f", "h264", str(video)], stdin=subprocess.PIPE)
        rows, index = ["frame,sensor_us,wall_time,sync_timer_us,exposure_us,gain"], 0
        for k in range(n_frames):
            if c == 1 and k == DROPPED_FRAME:
                continue
            stamp = start_us + k * 1_000_000 // FPS + (OFFSET_US if c else 0)
            R, t = board_pose((stamp - start_us) / 1e6)     # cam1 really does see it later
            noise = rng.normal(0, 2.0, (SIZE[1], SIZE[0]))
            ffmpeg.stdin.write(render(camera, rays[c], image, R, t, noise).tobytes())
            rows.append(f"{index},{stamp},,0,1000,2.0")
            index += 1
        ffmpeg.stdin.close()
        if ffmpeg.wait():
            raise SystemExit("ffmpeg failed")
        video.with_suffix(".csv").write_text("\n".join(rows) + "\n")
        print(f"wrote {video} ({index} frames)")

    truth = []
    for k in range(n_frames):
        R, t = board_pose(k / FPS)
        truth.append(corners @ R.T + t)
    np.savez(args.out / "truth.npz", points=np.array(truth), centres=np.array([c["centre"] for c in cams]),
             K=np.array([c["K"] for c in cams]), dist=np.array([c["dist"] for c in cams]))


if __name__ == "__main__":
    main()
