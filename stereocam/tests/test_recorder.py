"""Recording, pairing and field-controller logic, run against a fake camera stack.

    python3 -m unittest discover -s tests -v       (from the stereocam folder)

This checks our code, not the Pi's camera software.
"""
import argparse
import copy
import json
import logging
import os
import sys
import tempfile
import threading
import tomllib
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "tests" / "fake_pi"), str(ROOT / "pi")]

import config          # noqa: E402
import field_controller as fc  # noqa: E402
import pairing         # noqa: E402
import preview         # noqa: E402
import rig             # noqa: E402
import storage         # noqa: E402
from picamera2 import FAKE  # noqa: E402

_log = logging.getLogger("stereocam")   # keep test output quiet, but let files be written
_log.setLevel(logging.INFO)
_log.addHandler(logging.NullHandler())
_log.propagate = False


def settings(**overrides):
    cfg = copy.deepcopy(config.DEFAULTS)
    cfg["sync"]["timeout_s"] = 1.0
    for key, value in overrides.items():
        section, name = key.split("__")
        cfg[section][name] = value
    return cfg


class Recording(unittest.TestCase):
    def setUp(self):
        FAKE.reset()
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name) / "session"

    def tearDown(self):
        self.tmp.cleanup()

    def test_synced_segmented_recording(self):
        session = rig.record_session(self.out, 4.6, settings(video__segment_minutes=2 / 60))
        s = session["summary"]
        self.assertTrue(session["synced"])
        self.assertGreater(s["pairs"], 120)
        self.assertAlmostEqual(s["offset_median_ms"], 0.12, places=3)
        self.assertEqual((s["cam0_missing"], s["cam1_missing"]), (0, 0))
        for cam in (0, 1):
            videos = sorted(self.out.glob(f"cam{cam}_*.h264"))
            self.assertGreaterEqual(len(videos), 2)
            for video in videos:
                data = video.read_bytes()
                rows = video.with_suffix(".csv").read_text().splitlines()[1:]
                self.assertEqual(data[:1], b"K", "every file must start on a keyframe")
                self.assertEqual(len(data), len(rows), "one csv row per saved frame")

    def test_both_cameras_cut_at_the_same_frames(self):
        rig.record_session(self.out, 4.6, settings(video__segment_minutes=2 / 60))
        a, b = pairing.load_camera(self.out, 0), pairing.load_camera(self.out, 1)
        for i, j in pairing.pair_frames(a, b, 10_000):
            self.assertEqual(a[i].video.name[4:], b[j].video.name[4:])
            self.assertEqual(a[i].index, b[j].index)

    def test_dropped_frames_are_counted_and_do_not_shift_pairs(self):
        FAKE.drop = {(1, 30), (1, 31), (0, 50)}
        session = rig.record_session(self.out, 2.0, settings())
        s = session["summary"]
        self.assertEqual((s["cam0_missing"], s["cam1_missing"]), (1, 2))
        self.assertLess(s["offset_max_ms"], 1.0)

    def test_records_anyway_when_sync_fails(self):
        FAKE.client_syncs = False
        session = rig.record_session(self.out, 1.0, settings())
        self.assertFalse(session["synced"])
        self.assertGreater(session["summary"]["pairs"], 30)

    def test_stall_is_detected(self):
        FAKE.stall_after = (1, 20)
        with mock.patch.object(rig, "STALL_S", 0.5), self.assertRaises(rig.CameraStall):
            rig.record_session(self.out, 5.0, settings())

    def test_stop_event_ends_early(self):
        stop = threading.Event()
        threading.Timer(1.0, stop.set).start()
        session = rig.record_session(self.out, 60, settings(), stop_event=stop)
        self.assertLess(session["summary"]["cam0_frames"], 100)

    def test_never_overwrites(self):
        rig.record_session(self.out, 0.6, settings())
        with self.assertRaises(rig.CameraError):
            rig.record_session(self.out, 0.6, settings())

    def exposure_and_gain(self, board=False, **scene):
        FAKE.__dict__.update(scene)
        session = rig.record_session(self.out, 0.6, settings(), board=board)
        a, b = session["cameras"]
        self.assertEqual(a["exposure_us"], b["exposure_us"])
        return a["exposure_us"], a["gain"]

    def level(self, exposure, gain, scene):
        return min(255, scene * (exposure * gain / 1000) ** (1 / 2.2))

    def test_bees_get_the_shortest_exposure_the_light_allows(self):
        exposure, gain = self.exposure_and_gain()
        self.assertEqual(gain, 16.0)                    # gain goes up before exposure
        self.assertLess(exposure, 400)
        self.assertAlmostEqual(self.level(exposure, gain, 40), 70, delta=4)

    def test_dim_scene_stops_at_the_exposure_limit(self):
        self.assertEqual(self.exposure_and_gain(scene_brightness=5.0), (1000, 16.0))

    def test_bright_scene_stops_at_the_shortest_exposure(self):
        exposure, gain = self.exposure_and_gain(scene_brightness=200.0)
        self.assertEqual(exposure, 100)
        self.assertLess(gain, 2.0)

    def test_board_gets_long_exposure_and_low_gain(self):
        exposure, gain = self.exposure_and_gain(board=True, scene_brightness=20.0)
        self.assertEqual(exposure, 8333)
        self.assertLess(gain, 3.0)

    def test_board_exposure_shortens_in_bright_light(self):
        exposure, gain = self.exposure_and_gain(board=True, scene_brightness=200.0)
        self.assertLess(exposure, 500)
        self.assertEqual(gain, 1.0)

    def test_phone_screen_is_not_clipped_in_a_dark_room(self):
        exposure, gain = self.exposure_and_gain(board=True, scene_brightness=3.0, screen_brightness=100.0)
        self.assertLess(self.level(exposure, gain, 100), 235)
        self.assertGreater(self.level(exposure, gain, 100), 180)

    def test_half_written_csv_line_is_ignored(self):
        rig.record_session(self.out, 0.8, settings())
        before = len(pairing.load_camera(self.out, 0))
        with open(sorted(self.out.glob("cam0_*.csv"))[-1], "a") as f:
            f.write("99,12")
        self.assertEqual(len(pairing.load_camera(self.out, 0)), before)


class Controller(unittest.TestCase):
    def setUp(self):
        FAKE.reset()
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.drive = base / "drive"
        self.drive.mkdir()
        cfg = base / "config.toml"
        cfg.write_text(
            "[schedule]\ncalibration_delay_s = 0\ncalibration_duration_s = 1\n"
            "pause_after_calibration_s = 0\nsession_minutes = 0.02\n"
            "[sync]\ntimeout_s = 1.0\n[storage]\nuse_usb = true\nmin_free_gb = 0.0\n"
            f'mount_point = "{self.drive}"\n')
        self.args = argparse.Namespace(config=cfg, skip_calibration=False, once=True)
        patches = [mock.patch.object(storage, "ensure_mounted", lambda c: str(self.drive)),
                   mock.patch.object(fc, "RUN_DIR", base / "run"),
                   mock.patch.object(fc, "STATE_DIR", base / "state")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)

    def run_controller(self):
        controller = fc.Controller(self.args)
        try:
            return controller.run()
        finally:
            controller.led.close()

    def deployments(self):
        return sorted(self.drive.glob("stereo/*/deploy_*"))

    def test_calibration_then_recording(self):
        self.assertEqual(self.run_controller(), 0)
        dep = self.deployments()[0]
        self.assertTrue((dep / "calibration" / "cam1_0000.h264").exists())
        sessions = list((dep / "recordings").iterdir())
        self.assertEqual(len(sessions), 1)
        self.assertTrue(json.loads((sessions[0] / "session.json").read_text())["completed"])
        self.assertIn("Deployment", (dep / "stereocam.log").read_text())

    def test_records_to_sd_folder_without_a_usb_drive(self):
        sd = Path(self.tmp.name) / "sd"
        text = self.args.config.read_text().replace("use_usb = true", f'use_usb = false\nsd_folder = "{sd}"')
        self.args.config.write_text(text)
        with mock.patch.object(storage, "ensure_mounted", side_effect=AssertionError("USB used")):
            self.assertEqual(self.run_controller(), 0)
        self.assertEqual(len(list(sd.glob("stereo/*/deploy_*/recordings/*/cam1_0000.h264"))), 1)

    def test_restart_keeps_deployment_and_skips_calibration(self):
        self.run_controller()
        self.run_controller()
        self.assertEqual(len(self.deployments()), 1)
        dep = self.deployments()[0]
        self.assertFalse((dep / "calibration_1").exists())
        self.assertEqual(len(list((dep / "recordings").iterdir())), 2)

    def test_new_boot_makes_new_deployment(self):
        self.run_controller()
        (fc.RUN_DIR / "state.json").unlink()          # /run is emptied at boot
        self.run_controller()
        self.assertEqual([d.name[:11] for d in self.deployments()], ["deploy_0000", "deploy_0001"])

    def test_bad_usb_override_is_ignored(self):
        (self.drive / "stereocam.toml").write_text("[video\nfps = ")
        self.assertEqual(self.run_controller(), 0)

    def test_usb_override_applies(self):
        (self.drive / "stereocam.toml").write_text('[video]\nfps = 25\nbitrate_mbps = "lots"\n')
        self.run_controller()
        session = json.loads((self.deployments()[0] / "calibration" / "session.json").read_text())
        self.assertEqual(session["settings"]["video"]["fps"], 25)
        self.assertEqual(session["settings"]["video"]["bitrate_mbps"], 10.0)


class Preview(unittest.TestCase):
    def test_window_opens_after_measuring_the_light(self):
        FAKE.reset()
        cfg = settings()
        for gain in (0.0, 4.0):          # measured, and fixed (nothing left behind)
            cfg["camera"]["gain"], cfg["camera"]["exposure_us"] = gain, 1000 if gain else 0
            camera = rig.Picamera2(0)
            exposure, used = rig.meter(camera, (640, 480), None, cfg)
            camera.configure(rig.make_config(camera, (640, 480), None, rig.fixed_controls(cfg, exposure, used)))
            preview.open_window(camera, 0)
            self.addCleanup(camera.stop)
            self.assertEqual(camera.preview, "window")


class Small(unittest.TestCase):
    def test_config_file_matches_defaults(self):
        with open(ROOT / "config.toml", "rb") as f:
            self.assertEqual(tomllib.load(f), config.DEFAULTS)

    def test_active_hours(self):
        at = lambda h: datetime(2026, 12, 20, h, 30)
        self.assertTrue(fc.active_now(at(5), 5, 18))
        self.assertFalse(fc.active_now(at(18), 5, 18))
        self.assertTrue(fc.active_now(at(2), 20, 4))
        self.assertEqual(fc.seconds_until_hour(at(18), 5), 10.5 * 3600)


if __name__ == "__main__":
    unittest.main()
