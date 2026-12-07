"""Decode an internet radio stream and drive the ESP8266 LED strip over UDP."""
import argparse
import colorsys
import subprocess
import threading
import time
from collections import deque

# pyrefly: ignore[missing-import]
import numpy as np
from strip import NUM_LEDS, PORT, Strip, frame_clock

NUM_BANDS = 8
FPS       = 60
RATE      = 44100
FFT_SIZE  = 2048
F_MIN, F_MAX = 40, 16000
DECAY     = 0.85            # per frame; lower = faster fall

ring = np.zeros(FFT_SIZE, dtype=np.float32)
ffmpeg_alive = True

def reader(proc):
    """Read decoded PCM from ffmpeg into the ring buffer."""
    global ring, ffmpeg_alive
    chunk = 1024 * 2                                  # 1024 samples, s16le mono
    while True:
        data = proc.stdout.read(chunk)
        if not data:
            break
        samples = np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768
        ring = np.concatenate((ring[len(samples):], samples))
    ffmpeg_alive = False

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("url", help="radio stream URL")
    ap.add_argument("ip", help="strip IP address")
    ap.add_argument("--delay", type=float, default=0.0,
                    help="seconds to delay the lights to match your playback")
    args = ap.parse_args()

    proc = subprocess.Popen(
        ["ffmpeg", "-loglevel", "error",
         "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5",
         "-re", "-i", args.url,
         "-vn", "-f", "s16le", "-ac", "1", "-ar", str(RATE), "-"],
        stdout=subprocess.PIPE)
    threading.Thread(target=reader, args=(proc,), daemon=True).start()

    # FFT setup
    window = np.hanning(FFT_SIZE).astype(np.float32)
    freqs = np.fft.rfftfreq(FFT_SIZE, 1 / RATE)
    edges = np.geomspace(F_MIN, F_MAX, NUM_BANDS + 1)
    masks = [(freqs >= edges[b]) & (freqs < edges[b + 1]) for b in range(NUM_BANDS)]
    centers = np.sqrt(edges[:-1] * edges[1:])
    tilt = (centers / centers[0]) ** 0.3
    tilt = tilt.max() / tilt                           # boost highs a little

    hues = np.array([colorsys.hsv_to_rgb(b / NUM_BANDS, 1, 1) for b in range(NUM_BANDS)])
    band_of_led = np.arange(NUM_LEDS) * NUM_BANDS // NUM_LEDS
    led_colors = hues[band_of_led]

    strip = Strip(args.ip)

    levels = np.zeros(NUM_BANDS)
    peak = 1e-6
    pending = deque()                                  # (send_time, frame) for --delay

    print(f"Streaming {args.url} -> {args.ip}:{PORT}. Ctrl+C to stop.")
    try:
        for _ in frame_clock(FPS):
            if not ffmpeg_alive:
                break
            spec = np.abs(np.fft.rfft(ring * window))
            vals = np.array([spec[m].mean() if m.any() else 0 for m in masks]) * tilt

            peak = max(peak * 0.995, vals.max(), 1e-6)  # slow auto-gain
            norm = (vals / peak) ** 0.8
            levels = np.maximum(norm, levels * DECAY)   # instant up, slow down

            rgb = led_colors * levels[band_of_led][:, None] * 255
            pending.append((time.perf_counter() + args.delay,
                            rgb.astype(np.uint8).tobytes()))
            while pending and pending[0][0] <= time.perf_counter():
                strip.send(pending.popleft()[1])
        print("Stream ended.")
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        strip.blank()
        proc.terminate()

if __name__ == "__main__":
    main()