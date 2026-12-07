"""Shared helpers for talking to the ESP8266 LED strip (see docs/udp-api.md)."""
import socket
import time

# pyrefly: ignore[missing-import]
import numpy as np

NUM_LEDS = 100
PORT = 4210
FRAME_BYTES = NUM_LEDS * 3


class Strip:
    """Sends raw RGB frames to the strip over UDP."""

    def __init__(self, ip, port=PORT):
        self.dest = (ip, port)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    def send(self, frame):
        """frame: (NUM_LEDS, 3) array of 0..255, or raw bytes of length FRAME_BYTES."""
        if not isinstance(frame, (bytes, bytearray)):
            frame = np.clip(frame, 0, 255).astype(np.uint8).tobytes()
        self.sock.sendto(frame, self.dest)

    def blank(self):
        self.sock.sendto(bytes(FRAME_BYTES), self.dest)


def frame_clock(fps):
    """Yields once per frame at a steady rate (deadline-based, no drift)."""
    frame_time = 1 / fps
    next_t = time.perf_counter()
    while True:
        yield
        next_t += frame_time
        wait = next_t - time.perf_counter()
        if wait > 0:
            time.sleep(wait)
        else:
            next_t = time.perf_counter()     # fell behind: resync instead of bursting
