# stereocam: two-camera Raspberry Pi 5 recorder for 3D tracking

**Status:** the recording and control logic is tested against a fake camera, and the
3D reconstruction against synthetic video. **Nothing has run on a real Pi yet.** Do
the whole bench test below before taking it into the field.

| Folder | Runs on | What |
|---|---|---|
| `pi/record_stereo.py` | Pi | synchronized two-camera recording |
| `pi/record_charuco.py` | Pi | ChArUco calibration video, with countdown |
| `analysis/reconstruct.py` | Mac or Pi | calibration, 3D trajectories, visualisation, accuracy |
| `pi/field_controller.py` | Pi | unattended: calibrate, then record to USB or SD |
| `pi/preview.py` | Pi + monitor | aim and focus both cameras |
| `config.toml` | | all settings |

## Quick test: Pi 5, two Camera Module 3s, a phone, no USB drive

No install step or printer is needed. Replace `USER@PINAME` with what this prints on
the Pi: `echo "$USER@$(hostname).local"`.

**On the Pi (once, with internet):** `sudo apt update && sudo apt full-upgrade`, then
`sudo systemctl enable --now ssh`.

**Copy the code over, from the Mac** (both on the same network or phone hotspot, or
joined by an Ethernet cable):

```bash
scp -r /Users/jamescrall/Documents/ClaudeProjects/stereo_tracking/stereocam USER@PINAME.local:
```

**Put the board on the phone.** Send `charuco_phone.png` to it (AirDrop or email).
Set auto-lock to never, lock rotation, set brightness to about half, and show the
picture full screen. Measure the long side of the black-and-white pattern (not the
grey border) and divide by 7: that is the square size in mm, about 11-12 on a
typical phone. Do not zoom the picture after measuring.

**On the Pi:**

```bash
cd ~/stereocam/pi
```

```bash
python3 preview.py --board
```

Aim both cameras so they overlap, then press Ctrl-C. Hold the phone 25-45 cm away
(focus is set to 40 cm). If the two preview windows fail, add `--no-window`.

```bash
python3 record_charuco.py
```

After a 10 s countdown it records 30 s. Move the phone to many places and angles,
pausing at each one, visible to both cameras, without glare on the screen.

```bash
python3 record_stereo.py
```

This records 30 s with the short bee exposure, into `~/stereocam_data/` like the
board video. The first lines show the exposure and gain it chose, and the summary
shows whether the cameras synced and how many frames were dropped.

**Get the files onto the Mac** (the Mac cannot read the Pi's SD card directly):

```bash
scp -r USER@PINAME.local:stereocam_data ~/Downloads/
```

**Or run the calibration on the Pi** (needs internet once; uses about 1 GB of the SD
card; all packages have Pi builds, but this has not been tried on a Pi):

```bash
python3 -m venv ~/stereocam-analysis && ~/stereocam-analysis/bin/pip install -r ~/stereocam/analysis/requirements.txt
```

```bash
~/stereocam-analysis/bin/python ~/stereocam/analysis/reconstruct.py "$(ls -td ~/stereocam_data/calibration_* | head -1)" --square-mm 11.5
```

Use your measured square size in place of 11.5. Results are in `reconstruction/`
inside that recording's folder; open `trajectories.html` in the Pi's web browser.

## Exposure and motion blur

Light is measured at the start of each session and then locked.

- **Bees:** gain goes up to 16 first, so exposure is as short as the light allows,
  between 0.1 and 1 ms. If it is darker than that, the image gets darker rather
  than blurrier. Raise `max_exposure_us` if bees cannot be seen; lower
  `target_brightness` for still shorter exposures.
- **Board video:** up to 8.3 ms, shorter in bright light. The board can be held
  still, and 8.3 ms evens out 60 Hz lamps and phone screens.
- At 40 cm and 1 m/s, a bee smears about 3 pixels per millisecond of exposure.
- Short exposures under indoor lamps may show flicker or bands. Daylight does not.

**Camera Module 3 has a rolling shutter**, which a short exposure does not fix. The
image is read from top to bottom over roughly 17 ms, so a flying bee at a different
height in the two images was photographed at slightly different times. Mount both
cameras the same way up and level with each other to keep this small. Tracking code
can correct for it using each detection's image row; `reconstruct.py` does not, so
hold the board still.

## How sync works

1. One program drives both cameras. libcamera **software sync** makes cam1 adjust its
   frame timing to match cam0, and both start saving together.
2. Every saved frame's **sensor timestamp** (one clock for both cameras) goes into a
   `.csv` next to the video. Frames are matched by time afterwards, so dropped frames
   do not shift the pairing, and it still works if sync fails (offset then up to 10 ms
   at 50 fps).

Each recording reports whether it synced, the left-right offset and dropped frames
(`session.json`). Expect a median offset well under 1 ms.

> **Note on the old 3Dcam scripts:** their `.txt` timestamps count from each camera's
> own first frame, so the offset between cameras is lost and `merge.py` cannot measure
> it. Their `LensPosition: 0.0` also focuses at infinity, not at 40 cm.

## 1. Set up the Pi (once, with internet)

1. Raspberry Pi OS (64-bit, Bookworm or newer), then
   `sudo apt update && sudo apt full-upgrade`. Software sync needs a recent version.
2. Fit the RTC battery and set up the clock as in `3Dcam-main/README.md`. Without
   it the Pi has no idea what time it is in the field.
3. Set the time zone: `sudo timedatectl set-timezone America/Costa_Rica`
4. Remove old camera and mount lines from `crontab -e` and `sudo crontab -e`.
5. Format the USB drive as **exFAT** (formatting erases it) so the Mac can read it.
6. Copy this `stereocam` folder to the Pi and run:

```bash
sudo ./install/install.sh
```

## 2. Bench test (monitor and keyboard attached)

Run these from `/opt/stereocam`. In order:

1. **Sync with no network.** Unplug Ethernet, turn Wi-Fi off:
   `python3 check_sync_network.py` should print OK.
2. **Aim and focus:** `python3 preview.py`. For Camera Module 3, set `lens_position`
   (1 / distance in metres) in `/etc/stereocam/config.toml`.
3. **Sync and frame drops:**
   `python3 record_stereo.py --duration 300`
   Check `synced True`, offset median below 1 ms, and `missing` near 0. Then run
   `vcgencmd get_throttled` (`0x0` is good). The Pi 5 encodes video on the CPU, so
   this is the test most likely to fail: fit the active cooler, and if frames drop,
   lower `fps`, `width`/`height` or `bitrate_mbps`.
4. **Check sync independently (recommended once):** put a running millisecond timer,
   or a blinking LED, in view of both cameras and compare paired frames.
5. **Board video:** print `ChArUco_7x5_15mm.pdf` at 100 %, mount it flat, measure a
   square with calipers, then `python3 record_charuco.py`.
6. Copy the folder from `~/stereocam_data/` to the Mac and run the reconstruction (below).
7. **Dress rehearsal:** `sudo systemctl enable --now stereocam`, unplug the monitor,
   reboot, and watch the LED. Pull the USB drive afterwards and check the files.
   Also check that the power button shuts it down cleanly.

Watch the service: `journalctl -u stereocam -f`. Stop it before using the cameras by
hand: `sudo systemctl stop stereocam`.

## 3. In the field

**Before leaving, set `use_usb = true`** in `/etc/stereocam/config.toml`. It is
`false` now, which records to `/srv/stereocam` on the SD card.

Power up with the USB drive in. Each power-up makes a new deployment:

| Green LED | Meaning | What to do |
|---|---|---|
| solid | starting | wait |
| 1 blink per second | 60 s countdown (also 30 s after calibration) | pick up / put away the board |
| fast flicker | **calibration recording, 30 s** | move the board |
| double blink every 3 s | recording bees | leave it alone |
| 1 blink every 10 s | outside recording hours | |
| 3 blinks, pause | no usable USB drive | check the drive |
| 2 s on, 2 s off | drive full | change the drive |
| long + 3 short | error, retrying | check cameras and `stereocam.log` |

**Moving the board:** slowly through the whole flight volume, corners and near/far
included, tilted 30-45 degrees in several directions, pausing often, visible to both
cameras. Do not move the cameras or lenses afterwards.

**To stop:** press the Pi 5 power button twice and wait for it to power off. Do not
pull the drive or the power while recording if you can avoid it. (A power cut costs
a few seconds of video, but can damage an exFAT drive.)

**To recalibrate** (end of deployment, or after a bump): power it off and on again.

**To change a setting without a keyboard:** put a file `stereocam.toml` in the top
folder of the USB drive (from any laptop), for example:

```toml
[schedule]
active_start_hour = 6
active_end_hour = 10
```

### Storage: plan this before you go

At the default 10 Mbit/s per camera, both cameras use **about 9 GB per hour**. The
default 05:00-18:00 day is about **117 GB per day**, so a 256 GB drive lasts about two
days. Options: shorter hours, or `bitrate_mbps = 5` (the lab's old value; check that
bees still look sharp).

### Power saving at night (optional)

`halt_when_inactive = true` powers the Pi off at night and wakes it by the RTC (the
EEPROM settings in `3Dcam-main/README.md` are required). Test it on the bench with a
short window first. It does not recalibrate after waking.

### Files on the drive

```
stereo/<pi name>/deploy_0000_<date>/
    calibration/                cam0_0000.h264  cam0_0000.csv  cam1_...  session.json
    recordings/00000_<time>/    same, a new file every 5 minutes, a new folder every 15 minutes
    stereocam.log
```

There is a gap of a few seconds between those folders while the cameras restart and
re-measure the light. If there is a `calibration_1` folder, the Pi restarted during
calibration; use the highest number.

## 4. Analysis on the Mac or Pi

The environment already exists at `stereo_tracking/.venv-analysis`. From the
`stereocam` folder:

```bash
../.venv-analysis/bin/python analysis/reconstruct.py /path/to/deploy_folder/calibration --square-mm 15.0
```

(On another computer: `python -m venv env && env/bin/pip install -r analysis/requirements.txt`.)

It writes `reconstruction/` inside the session: open `trajectories.html` in a browser
for the animation. In `report.json`:

- `reprojection_error_mean_px`: below 1 is good, below 3 acceptable.
- `square_length_rms_error_mm`, `board_shape_rms_error_mm`: how far the 3D points are
  from the true board shape, measured on frames **not** used for calibration.
- The board also sets the scale, so these do not replace the **rod test** (two marks a
  known distance apart) from your protocol.

Other options: `--test OTHER_SESSION`, `--calibration calibration.toml`, `--stride 1`.

## Tests (any computer)

```bash
python3 -m unittest discover -s tests
```

Synthetic end-to-end check (needs ffmpeg; use the analysis environment):

```bash
../.venv-analysis/bin/python tests/make_synthetic.py /tmp/syn && ../.venv-analysis/bin/python analysis/reconstruct.py /tmp/syn/session && ../.venv-analysis/bin/python tests/check_against_truth.py /tmp/syn
```

Last result: 0.12 mm RMS error against the true positions (ideal images: no motion
blur, good light; real footage will be worse).

## Not done yet

- World coordinates (entrance as origin, plumb line vertical). Coordinates are
  currently relative to cam0.
- Rod-length validation script.
- Bee detection, matching and tracking.
