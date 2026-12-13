"""Stand-in for libcamera, for testing our logic on a computer with no camera."""


class controls:
    class AfModeEnum:
        Manual = 0

    class rpi:
        class SyncModeEnum:
            Off, Server, Client = 0, 1, 2
