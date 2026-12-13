"""Mirrors the parts of picamera2's Encoder that rig.py uses."""
import threading


class H264Encoder:
    def __init__(self, bitrate=None, iperiod=30, framerate=30):
        self.iperiod = iperiod
        self.sync_enable = False
        self.sync = threading.Event()
        self.firsttimestamp = None
        self._output = None
        self._count = 0

    def start(self, output):
        self._output = output
        self.firsttimestamp = None
        output.start()

    def encode(self, stream, request):
        metadata = request.get_metadata()
        if self.sync_enable:
            if not metadata.get("SyncReady", False):
                return
            self.sync_enable = False
            self.sync.set()
        ts = int(metadata["SensorTimestamp"] / 1000)
        if self.firsttimestamp is None:
            self.firsttimestamp = ts
        keyframe = self._count % self.iperiod == 0
        self._count += 1
        self._output.outputframe(b"K" if keyframe else b"p", keyframe, ts - self.firsttimestamp)

    def stop(self):
        self._output.stop()
