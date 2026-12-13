"""Mount the USB drive at the lab's usual place and keep data off the SD card.

Nothing here formats, deletes or overwrites anything on the drive.
"""
import json
import logging
import os
import shutil
import subprocess
import tempfile

log = logging.getLogger("stereocam")


class StorageError(RuntimeError):
    pass


def _run(*command):
    return subprocess.run(command, capture_output=True, text=True, timeout=60)


def find_usb_partition():
    """First partition on any USB disk, or the disk itself if it has no partitions."""
    result = _run("lsblk", "-J", "-o", "PATH,TRAN,FSTYPE")
    if result.returncode:
        return None
    for disk in json.loads(result.stdout).get("blockdevices", []):
        if disk.get("tran") != "usb":
            continue
        for part in disk.get("children", []) + [disk]:
            if part.get("fstype"):
                return part["path"]
    return None


def is_writable(path):
    try:
        with tempfile.NamedTemporaryFile(dir=path) as f:
            f.write(b"x")
            f.flush()
            os.fsync(f.fileno())
        return True
    except OSError:
        return False


def ensure_mounted(cfg):
    """Return the mount point once the drive is mounted and writable, else raise."""
    mount_point = cfg["storage"]["mount_point"]
    if os.path.ismount(mount_point):
        if is_writable(mount_point):
            return mount_point
        log.warning("%s is mounted but not writable; remounting", mount_point)
        _run("umount", "-l", mount_point)    # drive was pulled or went read-only

    device = cfg["storage"]["device"]
    if not os.path.exists(device):
        device = find_usb_partition()
    if not device:
        raise StorageError("No USB drive found")

    os.makedirs(mount_point, exist_ok=True)
    fstype = _run("blkid", "-o", "value", "-s", "TYPE", device).stdout.strip()
    # FAT-style drives have no Linux permissions, so open them to every user.
    options = "noatime,umask=000" if fstype in ("vfat", "exfat", "ntfs") else "noatime"
    result = _run("mount", "-o", options, device, mount_point)
    if result.returncode:
        raise StorageError(f"Could not mount {device}: {result.stderr.strip()}")
    if fstype.startswith("ext"):
        os.chmod(mount_point, 0o777)
    if not is_writable(mount_point):
        raise StorageError(f"{device} mounted at {mount_point} but is not writable")
    log.info("Mounted %s (%s) at %s", device, fstype, mount_point)
    return mount_point


def ensure_ready(cfg):
    """The folder to record into: the USB drive, or a folder on the SD card."""
    if cfg["storage"]["use_usb"]:
        return ensure_mounted(cfg)
    folder = cfg["storage"]["sd_folder"]
    os.makedirs(folder, exist_ok=True)
    if not is_writable(folder):
        raise StorageError(f"{folder} is not writable")
    return folder


def free_gb(path):
    return shutil.disk_usage(path).free / 1e9
