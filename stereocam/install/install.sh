#!/bin/bash
# Set up a Raspberry Pi 5 for the stereo camera. Run once, with internet,
# before going into the field:
#
#   sudo ./install.sh            install, but do not start recording at boot
#   sudo ./install.sh --enable   also start recording at every boot
#
# Run it again after changing any script. Your /etc/stereocam/config.toml is kept.
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
    echo "Run this with sudo." >&2
    exit 1
fi

SRC="$(cd "$(dirname "$0")/.." && pwd)"

PACKAGES=(python3-picamera2 python3-av python3-gpiozero python3-numpy exfatprogs)
if ! dpkg -s "${PACKAGES[@]}" >/dev/null 2>&1; then
    echo "Installing system packages (needs internet)..."
    apt-get update
    apt-get install -y "${PACKAGES[@]}"
fi

install -d /opt/stereocam /etc/stereocam /mnt/ForageCam
install -m 644 "$SRC"/pi/*.py /opt/stereocam/
if [[ ! -f /etc/stereocam/config.toml ]]; then
    install -m 644 "$SRC/config.toml" /etc/stereocam/config.toml
else
    echo "Kept existing /etc/stereocam/config.toml"
fi
install -m 644 "$SRC/install/stereocam.service" /etc/systemd/system/
install -m 644 "$SRC/install/stereocam-sync-route.service" /etc/systemd/system/

# Hardware watchdog: reboot the Pi if the whole system freezes (after next boot).
install -d /etc/systemd/system.conf.d
printf '[Manager]\nRuntimeWatchdogSec=15\n' > /etc/systemd/system.conf.d/10-stereocam-watchdog.conf

systemctl daemon-reload
systemctl enable --now stereocam-sync-route.service
python3 /opt/stereocam/check_sync_network.py || true

# Old cron jobs that start cameras or mount the drive would get in the way.
if { crontab -l; [[ -n "${SUDO_USER:-}" ]] && crontab -u "$SUDO_USER" -l; } 2>/dev/null |
        grep -Eq '^[^#]*(cam[01]\.py|ForageCam)'; then
    echo "NOTE: remove the old camera and mount lines from 'crontab -e' and 'sudo crontab -e'."
fi

if [[ "${1:-}" == "--enable" ]]; then
    systemctl enable stereocam.service
    systemctl restart stereocam.service
    echo "Installed. Recording now starts at every boot."
else
    echo "Installed. When testing is done:  sudo systemctl enable --now stereocam"
fi
echo "Time zone is $(timedatectl show -p Timezone --value). Set it to where you will record, e.g."
echo "  sudo timedatectl set-timezone America/Costa_Rica"
