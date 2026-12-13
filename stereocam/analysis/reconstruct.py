#!/usr/bin/env python3
"""Calibrate the two cameras from a ChArUco video and reconstruct the board in 3D.

    python reconstruct.py DEPLOY/calibration
        calibrate from this session and reconstruct the board's path. Accuracy is
        measured on 2-second blocks of video that were NOT used to calibrate.

    python reconstruct.py DEPLOY/calibration --test DEPLOY/other_session
        calibrate from the first folder, reconstruct the board in the second.

    python reconstruct.py DEPLOY/calibration --calibration old/calibration.toml
        reuse a calibration instead of computing one.

Use --square-mm with the square size you measured on the printed board.
Results go to <session>/reconstruction/:
    trajectories.html    interactive 3D animation (open in a browser)
    trajectories.png     the same, as a picture
    reprojection_check.jpg   detected (green) and re-projected (red) corners
    points3d.csv         x, y, z in mm of every corner in every frame
    calibration.toml     aniposelib camera parameters
    report.json          accuracy numbers
"""
import argparse
import contextlib
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import plotly.graph_objects as go  # noqa: E402
from aniposelib.boards import CharucoBoard  # noqa: E402
from aniposelib.cameras import CameraGroup  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pi"))
import pairing  # noqa: E402

SQUARES_X, SQUARES_Y = 7, 5
N_CORNERS = (SQUARES_X - 1) * (SQUARES_Y - 1)
CAM_NAMES = ["cam0", "cam1"]
MIN_CORNERS = 8
MAX_CALIBRATION_FRAMES = 200
BLOCK_US = 2_000_000


def fail(message):
    sys.exit(f"ERROR: {message}")


# ---------------------------------------------------------------- reading video

def paired_frames(session, stride):
    """Every stride-th left/right pair of a session, with their timestamps."""
    session = Path(session)
    fps = pairing.session_fps(session)
    cams = [pairing.load_camera(session, c) for c in (0, 1)]
    if not cams[0] or not cams[1]:
        fail(f"{session} has no cam0_*/cam1_* video with .csv files")
    pairs = pairing.pair_frames(cams[0], cams[1], 0.5e6 / fps)[::stride]
    if not pairs:
        fail(f"No frames from the two cameras match in time in {session}")
    return [(cams[0][i], cams[1][j]) for i, j in pairs], fps


def detect_camera(frames, board):
    """Board corners in the given frames of one camera: (list of detections, size)."""
    detections = [None] * len(frames)
    size, first_image = None, None
    by_video = {}
    for k, frame in enumerate(frames):
        by_video.setdefault(frame.video, {})[frame.index] = k
    for video, wanted in by_video.items():
        capture = cv2.VideoCapture(str(video))
        for index in range(max(wanted) + 1):
            if not capture.grab():
                break                      # file cut short by a power failure
            if index not in wanted:
                continue
            ok, image = capture.retrieve()
            if not ok:
                continue
            size = (image.shape[1], image.shape[0])
            corners, ids = board.detect_image(image)
            if len(corners):
                detections[wanted[index]] = (corners, ids)
                if first_image is None and len(ids) >= MIN_CORNERS:
                    first_image = (wanted[index], image)
        capture.release()
    return detections, size, first_image


def detect_session(session, board, stride):
    pairs, fps = paired_frames(session, stride)
    print(f"{session}: detecting the board in {len(pairs)} frame pairs ...", flush=True)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda c: detect_camera([p[c] for p in pairs], board), (0, 1)))
    times = np.array([p[0].sensor_us for p in pairs])
    data = {
        "session": Path(session), "fps": fps, "stride": stride,
        "t": (times - times[0]) / 1e6,
        "offset_ms": np.array([(b.sensor_us - a.sensor_us) / 1000 for a, b in pairs]),
        "block": (times - times[0]) // BLOCK_US,
        "detections": [r[0] for r in results],
        "sizes": [r[1] for r in results],
        "images": [r[2] for r in results],
    }
    points = np.full((2, len(pairs), N_CORNERS, 2), np.nan)
    for c in (0, 1):
        for k, det in enumerate(data["detections"][c]):
            if det is not None:
                points[c, k, det[1].ravel()] = det[0].reshape(-1, 2)
    data["points"] = points
    seen = np.isfinite(points[..., 0]).sum(axis=2) >= MIN_CORNERS
    print(f"  board visible in: cam0 {seen[0].sum()}, cam1 {seen[1].sum()}, both {(seen[0] & seen[1]).sum()}")
    return data


# ---------------------------------------------------------------- calibration

def calibrate(data, board, use, log_path):
    """aniposelib calibration from the frames selected by the boolean array `use`."""
    counts = np.isfinite(data["points"][..., 0]).sum(axis=2)
    both = np.flatnonzero(use & (counts >= MIN_CORNERS).all(axis=0))
    if len(both) < 15:
        fail(f"Only {len(both)} frames show the board to both cameras; need at least 15 "
             "(and many more for a good result). Record the board again.")
    any_view = np.flatnonzero(use & (counts >= MIN_CORNERS).any(axis=0))

    def spread(indices, n):
        return indices[np.linspace(0, len(indices) - 1, min(n, len(indices))).astype(int)]

    chosen = sorted(set(spread(both, MAX_CALIBRATION_FRAMES)) | set(spread(any_view, MAX_CALIBRATION_FRAMES // 2)))
    rows = []
    for c in (0, 1):
        cam_rows = [{"framenum": int(k), "corners": data["detections"][c][k][0],
                     "ids": data["detections"][c][k][1]} for k in chosen if counts[c, k] >= MIN_CORNERS]
        rows.append(board.fill_points_rows(cam_rows))

    cameras = CameraGroup.from_names(CAM_NAMES)
    for camera, size in zip(cameras.cameras, data["sizes"]):
        camera.set_size(size)
    print(f"Calibrating from {len(chosen)} frames ({len(both)} seen by both cameras) ...", flush=True)
    np.random.seed(0)
    with open(log_path, "w") as log, contextlib.redirect_stdout(log):
        cameras.calibrate_rows(rows, board, verbose=True)
    return cameras


def camera_centres(cameras):
    centres = []
    for camera in cameras.cameras:
        R, _ = cv2.Rodrigues(np.asarray(camera.get_rotation(), float))
        centres.append(-R.T @ np.asarray(camera.get_translation(), float))
    return np.array(centres)


def camera_axes(cameras):
    """Each camera's viewing direction in world coordinates."""
    return np.array([cv2.Rodrigues(np.asarray(c.get_rotation(), float))[0][2] for c in cameras.cameras])


# ---------------------------------------------------------------- reconstruction

def reconstruct(cameras, data, max_reprojection_px):
    """(frames, corners, 3) positions in mm and (frames, corners) reprojection error."""
    flat = data["points"].reshape(2, -1, 2)
    points = np.array(cameras.triangulate(flat))
    error = np.array(cameras.reprojection_error(points, flat, mean=True))
    seen_by_both = np.isfinite(flat[..., 0]).all(axis=0)
    points[~seen_by_both | ~(error <= max_reprojection_px)] = np.nan
    error[~seen_by_both] = np.nan
    shape = (len(data["t"]), N_CORNERS)
    return points.reshape(*shape, 3), error.reshape(shape)


def rigid_fit_residuals(model, measured):
    """Distances left after the best rotation + shift of the flat board onto the points."""
    a, b = model - model.mean(0), measured - measured.mean(0)
    U, _, Vt = np.linalg.svd(a.T @ b)
    D = np.diag([1, 1, np.sign(np.linalg.det(U @ Vt))])
    return np.linalg.norm(a @ U @ D @ Vt - b, axis=1)


def accuracy(points, error, use, model, square_mm):
    """How well the reconstruction matches the known shape of the board."""
    grid = points[use].reshape(-1, SQUARES_Y - 1, SQUARES_X - 1, 3)
    spacing = np.concatenate([np.linalg.norm(np.diff(grid, axis=2), axis=-1).ravel(),
                              np.linalg.norm(np.diff(grid, axis=1), axis=-1).ravel()])
    spacing = spacing[np.isfinite(spacing)]
    residuals = []
    for frame in points[use]:
        good = np.isfinite(frame[:, 0])
        if good.sum() >= 6:
            residuals.extend(rigid_fit_residuals(model[good], frame[good]))
    if not len(spacing) or not residuals:
        fail("Nothing could be reconstructed in the test frames. Check the calibration and sync.")
    used_error = error[use][np.isfinite(points[use][..., 0])]
    return {
        "test_points": int(len(used_error)),
        "reprojection_error_median_px": float(np.median(used_error)),
        "reprojection_error_mean_px": float(np.mean(used_error)),
        "square_length_true_mm": square_mm,
        "square_length_mean_mm": float(np.mean(spacing)),
        "square_length_rms_error_mm": float(np.sqrt(np.mean((spacing - square_mm) ** 2))),
        "board_shape_rms_error_mm": float(np.sqrt(np.mean(np.square(residuals)))),
    }


# ---------------------------------------------------------------- output

def to_plot(p):
    """Camera-0 axes (x right, y down, z forward) to plot axes (right, depth, up)."""
    return np.stack([p[..., 0], p[..., 2], -p[..., 1]], axis=-1)


def with_gaps(t, path, max_gap_s):
    """Break a trajectory line wherever time is missing."""
    breaks = np.flatnonzero(np.diff(t) > max_gap_s) + 1
    return np.insert(path, breaks, np.nan, axis=0)


def colours():
    cmap = plt.get_cmap("turbo")
    return [matplotlib.colors.to_hex(cmap(i / (N_CORNERS - 1))) for i in range(N_CORNERS)]


def board_outline(frame):
    """Grid lines joining neighbouring corners (NaN separates the lines)."""
    grid = frame.reshape(SQUARES_Y - 1, SQUARES_X - 1, 3)
    gap = np.full((1, 3), np.nan)
    lines = [np.vstack([row, gap]) for row in grid]
    lines += [np.vstack([grid[:, i], gap]) for i in range(grid.shape[1])]
    return np.vstack(lines)


def plot_html(path, t, points, centres, axes, max_gap_s, title):
    xyz = to_plot(points)
    cams, directions = to_plot(centres), to_plot(axes)
    visible = np.flatnonzero(np.isfinite(xyz[..., 0]).sum(axis=1) >= 4)
    steps = visible[::max(1, len(visible) // 300)]        # keeps the file small
    colour = colours()

    def line(p, **kw):
        return go.Scatter3d(x=p[:, 0], y=p[:, 1], z=p[:, 2], **kw)

    def current(k):
        return [line(xyz[k], mode="markers", marker=dict(size=4, color=colour), name="corners now",
                     text=[f"corner {i}" for i in range(N_CORNERS)]),
                line(board_outline(xyz[k]), mode="lines", line=dict(color="black", width=7), name="board now")]

    traces = current(steps[0])
    for i in range(N_CORNERS):
        traces.append(line(with_gaps(t, xyz[:, i], max_gap_s), mode="lines", opacity=0.3,
                           line=dict(color=colour[i], width=2), name=f"path of corner {i}",
                           legendgroup="paths", showlegend=i == 0, connectgaps=False))
    reach = 0.15 * np.linalg.norm(cams[0] - cams[1])
    for c, (centre, direction) in enumerate(zip(cams, directions)):
        traces.append(line(np.array([centre, centre + reach * direction]), mode="lines+markers+text",
                           marker=dict(size=[8, 0], color="crimson"), line=dict(color="crimson", width=5),
                           text=[CAM_NAMES[c], ""], name=CAM_NAMES[c]))

    everything = np.vstack([xyz.reshape(-1, 3)[np.isfinite(xyz.reshape(-1, 3)[:, 0])], cams])
    lo, hi = everything.min(0), everything.max(0)
    mid, half = (lo + hi) / 2, (hi - lo).max() / 2 * 1.05
    frames = [go.Frame(data=current(k), traces=[0, 1], name=f"{t[k]:.2f}") for k in steps]
    play = dict(frame=dict(duration=50, redraw=True), fromcurrent=True, transition=dict(duration=0))
    scene = {f"{a}axis": dict(title=label, range=[mid[i] - half, mid[i] + half])
             for i, (a, label) in enumerate(zip("xyz", ["right (mm)", "depth (mm)", "up (mm)"]))}
    layout = go.Layout(
        title=title, height=720,
        scene=dict(aspectmode="cube", camera=dict(eye=dict(x=0.5, y=-1.9, z=0.8)), **scene),
        updatemenus=[dict(type="buttons", direction="left", x=0.12, y=0, xanchor="right", yanchor="top",
                          pad=dict(t=45, r=10), buttons=[
            dict(label="Play", method="animate", args=[None, play]),
            dict(label="Pause", method="animate",
                 args=[[None], dict(mode="immediate", frame=dict(duration=0, redraw=False))])])],
        sliders=[dict(x=0.12, y=0, len=0.88, currentvalue=dict(prefix="time (s): "), steps=[
            dict(label=f.name, method="animate",
                 args=[[f.name], dict(mode="immediate", frame=dict(duration=0, redraw=True))]) for f in frames])])
    go.Figure(data=traces, layout=layout, frames=frames).write_html(path, include_plotlyjs=True, auto_play=False)


def plot_png(path, t, points, centres, max_gap_s, title):
    xyz, cams = to_plot(points), to_plot(centres)
    visible = np.flatnonzero(np.isfinite(xyz[..., 0]).sum(axis=1) >= 12)
    snapshots = visible[np.linspace(0, len(visible) - 1, min(8, len(visible))).astype(int)] if len(visible) else []
    colour = colours()
    figure = plt.figure(figsize=(14, 7))
    for n, (elev, azim) in enumerate([(20, -70), (89, -90)]):
        ax = figure.add_subplot(1, 2, n + 1, projection="3d")
        for i in range(N_CORNERS):
            p = with_gaps(t, xyz[:, i], max_gap_s)
            ax.plot(*p.T, color=colour[i], lw=0.6, alpha=0.6)
        for k in snapshots:
            ax.plot(*board_outline(xyz[k]).T, color="black", lw=0.8)
        ax.scatter(*cams.T, c="crimson", s=50, marker="^")
        for c, centre in enumerate(cams):
            ax.text(*centre, CAM_NAMES[c])
        everything = np.vstack([xyz.reshape(-1, 3), cams])
        everything = everything[np.isfinite(everything[:, 0])]
        ax.set_box_aspect(np.ptp(everything, axis=0).clip(1))
        ax.view_init(elev, azim)
        ax.set_xlabel("right (mm)")
        ax.set_ylabel("depth (mm)")
        ax.set_zlabel("up (mm)" if n == 0 else "")
        ax.set_title("oblique view" if n == 0 else "from above")
    figure.suptitle(title)
    figure.tight_layout(rect=(0, 0, 1, 0.94))
    figure.savefig(path, dpi=130)
    plt.close(figure)


def save_check_image(path, cameras, data, points):
    """Detected and re-projected corners on one frame from each camera."""
    panels = []
    for c, camera in enumerate(cameras.cameras):
        if data["images"][c] is None:
            return
        k, image = data["images"][c]
        image = image.copy()
        for p in data["points"][c, k]:
            if np.isfinite(p[0]):
                cv2.circle(image, (int(round(p[0])), int(round(p[1]))), 7, (0, 255, 0), 1)
        good = np.isfinite(points[k][:, 0])
        if good.any():
            for p in camera.project(points[k][good].astype(float)).reshape(-1, 2):
                cv2.drawMarker(image, (int(round(p[0])), int(round(p[1]))), (0, 0, 255), cv2.MARKER_CROSS, 8, 1)
        cv2.putText(image, CAM_NAMES[c], (20, 40), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 255, 255), 2)
        panels.append(image)
    cv2.imwrite(str(path), np.hstack(panels))


def save_points(path, data, points, error):
    with open(path, "w") as f:
        f.write("time_s,left_right_offset_ms,corner_id,x_mm,y_mm,z_mm,reprojection_px\n")
        for k, i in zip(*np.nonzero(np.isfinite(points[..., 0]))):
            x, y, z = points[k, i]
            f.write(f"{data['t'][k]:.6f},{data['offset_ms'][k]:.3f},{i},{x:.3f},{y:.3f},{z:.3f},{error[k, i]:.3f}\n")


# ---------------------------------------------------------------- main

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("session", type=Path, help="folder with the ChArUco video")
    parser.add_argument("--test", type=Path, help="reconstruct this session instead")
    parser.add_argument("--calibration", type=Path, help="reuse this calibration.toml")
    parser.add_argument("--square-mm", type=float, default=15.0, help="measured square size")
    parser.add_argument("--marker-mm", type=float, help="default: square x 11/15")
    parser.add_argument("--stride", type=int, default=5, help="use every Nth frame pair (default 5)")
    parser.add_argument("--max-reprojection", type=float, default=3.0, help="drop points worse than this (px)")
    parser.add_argument("--out", type=Path, help="output folder")
    args = parser.parse_args(argv)

    marker_mm = args.marker_mm or args.square_mm * 11 / 15
    board = CharucoBoard(SQUARES_X, SQUARES_Y, square_length=args.square_mm, marker_length=marker_mm,
                         marker_bits=4, dict_size=50)
    target = args.test or args.session
    out = args.out or target / "reconstruction"
    out.mkdir(parents=True, exist_ok=True)

    calibration_data = None
    if args.calibration:
        cameras = CameraGroup.load(str(args.calibration))
    else:
        calibration_data = detect_session(args.session, board, args.stride)
        held_out = args.test is None
        use = calibration_data["block"] % 2 == 0 if held_out else np.ones(len(calibration_data["t"]), bool)
        cameras = calibrate(calibration_data, board, use, out / "calibration_log.txt")
    cameras.dump(str(out / "calibration.toml"))

    if args.test or calibration_data is None:
        data = detect_session(target, board, args.stride)
        test = np.ones(len(data["t"]), bool)
        tested_on = "the whole session" + ("" if args.test else " (check: calibration may include these frames)")
    else:
        data = calibration_data
        test = data["block"] % 2 == 1
        tested_on = "frames not used for calibration"

    points, error = reconstruct(cameras, data, args.max_reprojection)
    model = np.asarray(board.get_object_points(), float)
    report = {"session": str(target), "tested_on": tested_on}
    report.update(accuracy(points, error, test, model, args.square_mm))
    report["left_right_offset_median_ms"] = float(np.median(np.abs(data["offset_ms"])))

    centres, axes = camera_centres(cameras), camera_axes(cameras)
    report["camera_separation_mm"] = float(np.linalg.norm(centres[0] - centres[1]))
    report["angle_between_views_deg"] = float(np.degrees(np.arccos(np.clip(axes[0] @ axes[1], -1, 1))))
    report["focal_length_px"] = [float(c.get_camera_matrix()[0, 0]) for c in cameras.cameras]

    max_gap_s = 2.5 * args.stride / data["fps"]
    title = (f"ChArUco board in 3D: shape error {report['board_shape_rms_error_mm']:.3f} mm RMS, "
             f"reprojection {report['reprojection_error_median_px']:.2f} px")
    save_points(out / "points3d.csv", data, points, error)
    plot_html(out / "trajectories.html", data["t"], points, centres, axes, max_gap_s, title)
    plot_png(out / "trajectories.png", data["t"], points, centres, max_gap_s, title)
    save_check_image(out / "reprojection_check.jpg", cameras, data, points)
    (out / "report.json").write_text(json.dumps(report, indent=2))

    print()
    for key, value in report.items():
        print(f"  {key:32s} {round(value, 4) if isinstance(value, float) else value}")
    if report["reprojection_error_mean_px"] > 1.0:
        print("\nWARNING: reprojection error above 1 px. Check focus, sharpness, coverage and sync.")
    if not 30 <= report["angle_between_views_deg"] <= 120:
        print("\nWARNING: the cameras view from nearly the same (or opposite) directions; depth will be poor.")
    print(f"\nResults in {out}")
    return report


if __name__ == "__main__":
    main()
