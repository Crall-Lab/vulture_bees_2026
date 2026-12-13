#!/usr/bin/env python3
"""Check that camera sync messages can travel on this Pi, with or without a network.

libcamera's software sync sends UDP multicast from the server camera to the
client. On a Pi with no network there may be no route for it, so install.sh adds
one on the loopback interface. Run this with the network cable and Wi-Fi off.
"""
import socket
import struct
import sys

GROUP, PORT = "239.255.255.250", 10001   # libcamera's group; a spare port
FIX = """Fix with:
  sudo ip link set lo multicast on
  sudo ip route replace 239.255.255.250/32 dev lo
(install.sh makes this permanent: stereocam-sync-route.service)"""


def check():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as rx, \
         socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as tx:
        rx.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        rx.bind(("", PORT))
        rx.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                      struct.pack("4sl", socket.inet_aton(GROUP), socket.INADDR_ANY))
        rx.settimeout(2)
        tx.sendto(b"stereocam", (GROUP, PORT))
        return rx.recv(64) == b"stereocam"


if __name__ == "__main__":
    try:
        ok, why = check(), "message not received"
    except OSError as e:
        ok, why = False, str(e)
    if ok:
        print("OK: camera sync messages can be delivered on this machine.")
        sys.exit(0)
    print(f"FAILED: {why}\n{FIX}")
    sys.exit(1)
