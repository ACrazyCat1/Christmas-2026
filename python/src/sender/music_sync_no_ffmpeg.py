"""
Tree-friendly music visualizer for the ESP8266/ESP32 + WS2811 UDP LED strip.

Why it looks good on a tree
---------------------------
Wrapped in a spiral, only ONE thing about each LED is reliably meaningful:
its HEIGHT (index 0 = bottom). Neighbouring LEDs are close together, but
"left/right" and "center" mean nothing. So every effect here is a function of
height only:
- bass lives at the bottom of the tree, treble at the top (smooth gradient)
- beats launch glowing rings that travel UP the tree
- voices and instruments appear as height positions and brightness levels along the strip
- highs make twinkles that fade out like ornaments
- no mirrored/centered effects, no single racing dot (which reads as a
    random corkscrew on a spiral)

Input (no ffmpeg):
  system audio   : python3 tree_visualizer.py 192.168.1.50
  MP3/radio URL  : python3 tree_visualizer.py 192.168.1.50 -i http://host:8000/stream.mp3
  local file     : python3 tree_visualizer.py 192.168.1.50 -i song.mp3

Deps: numpy, parec (Arch: sudo pacman -S libpulse python-numpy)
      miniaudio only for -i file/URL (pip install miniaudio)
"""
import argparse
import collections
import shutil
import socket
import subprocess
import sys
import threading
import time
from itertools import pairwise

# pyrefly: ignore[missing-import]
import numpy as np

PORT = 4210
SR = 44100
FPS = 60
HOP = SR // FPS          # samples consumed per frame
WIN = 2048               # FFT window
BANDS = 16


# ---------------------------------------------------------------- audio input
def default_monitor():
    """PulseAudio/PipeWire monitor of the current output (what you hear)."""
    try:
        sink = subprocess.check_output(["pactl", "get-default-sink"], text=True).strip()
        return sink + ".monitor"
    except Exception:  # noqa: BLE001
        return None


def read_exact(stream, n):
    buf = b""
    while len(buf) < n:
        chunk = stream.read(n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return buf


def open_system(args):
    """Capture the monitor source with parec. Blocks at the real audio rate."""
    if not shutil.which("parec"):
        sys.exit("parec not found (sudo pacman -S libpulse)")
    src = args.source or default_monitor()
    if not src:
        sys.exit("Could not find a monitor source. Run `pactl list short sources` "
                 "and pass one with --source.")
    print(f"[audio] system audio from '{src}'", file=sys.stderr)
    proc = subprocess.Popen(
        ["parec", "--device", src, "--format=s16le", f"--rate={SR}",
         "--channels=1", "--latency-msec=20"],
        stdout=subprocess.PIPE, bufsize=0)

    def blocks():
        while True:
            raw = read_exact(proc.stdout, HOP * 2)
            if raw is None:
                return
            yield np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0

    return blocks(), proc.terminate


def open_decoded(args):
    """Decode a file / stream URL in-process with miniaudio (mono, SR Hz)."""
    try:
        import miniaudio  # pyrefly: ignore[missing-import]
    except ImportError:
        sys.exit("File/URL input needs miniaudio: pip install miniaudio")

    fmt = miniaudio.SampleFormat.SIGNED16
    closer = lambda: None  # noqa: E731
    if args.input.startswith(("http://", "https://")):
        client = miniaudio.IceCastClient(args.input)
        stream = miniaudio.stream_any(client, client.audio_format, output_format=fmt,
                                      nchannels=1, sample_rate=SR, frames_to_read=HOP)
        closer = client.close
    else:
        stream = miniaudio.stream_file(args.input, output_format=fmt, nchannels=1,
                                       sample_rate=SR, frames_to_read=HOP)
    print(f"[audio] {args.input}", file=sys.stderr)

    def blocks():
        for chunk in stream:
            yield np.frombuffer(chunk, dtype=np.int16).astype(np.float32) / 32768.0

    return blocks(), closer


def open_audio(args):
    """Returns (iterator of float32 sample blocks, cleanup(), needs_pacing)."""
    if args.input == "system":
        blocks, close = open_system(args)
        return blocks, close, False
    blocks, close = open_decoded(args)
    return blocks, close, True      # decoders run faster than real time


# ------------------------------------------------------------------- analysis
class Analyzer:
    def __init__(self):
        self.window = np.hanning(WIN)
        freqs = np.fft.rfftfreq(WIN, 1 / SR)
        self.freqs = freqs
        edges = np.geomspace(40, 16000, BANDS + 1)
        self.band_centers = np.sqrt(edges[:-1] * edges[1:])
        self.slices = []
        for lo, hi in pairwise(edges):
            idx = np.where((freqs >= lo) & (freqs < hi))[0]
            if len(idx) == 0:
                idx = np.array([np.searchsorted(freqs, lo)])
            self.slices.append(idx)

        # Dedicated masks for voice (~250 Hz - 3.5 kHz) and instruments (~80 Hz - 8 kHz)
        self.voice_mask = (freqs >= 250.0) & (freqs <= 3500.0)
        self.instr_mask = (freqs >= 80.0) & (freqs <= 8000.0)
        self.voice_freqs = freqs[self.voice_mask]
        self.instr_freqs = freqs[self.instr_mask]

        self.buf = np.zeros(WIN, dtype=np.float32)
        self.peak = np.full(BANDS, 1e-3)
        self.gpeak = 1e-3
        self.voice_peak = 1e-3
        self.instr_peak = 1e-3
        self.levels = np.zeros(BANDS)
        self.bass_avg = 0.0
        self.last_beat = 0.0

    def _norm_pos(self, freq, lo, hi):
        pos = (np.log10(max(freq, lo)) - np.log10(lo)) / (np.log10(hi) - np.log10(lo))
        return float(np.clip(pos, 0.0, 1.0))

    def process(self, samples, now):
        samples = samples[-WIN:]
        self.buf = np.concatenate([self.buf[len(samples):], samples])
        mag = np.abs(np.fft.rfft(self.buf * self.window)) / (WIN / 4)
        raw = np.array([mag[s].mean() for s in self.slices])

        # Auto-gain with softer floor so mids/voices aren't crushed by loud peaks
        self.peak = np.maximum(raw, self.peak * 0.996)
        self.gpeak = max(float(raw.max()), self.gpeak * 0.996, 1e-3)
        ref = np.maximum(self.peak, 0.12 * self.gpeak)
        norm = np.clip(raw / ref, 0.0, 1.0) ** 0.75

        # Instant attack, smooth release
        self.levels = np.maximum(norm, self.levels * 0.87)

        bass = float(norm[:3].mean())
        treble = float(norm[10:].mean())

        # Voice energy & height position (mapped onto [0.22, 0.78] along the tree)
        v_mag = mag[self.voice_mask]
        v_raw = float(np.percentile(v_mag, 80)) if len(v_mag) else 0.0
        self.voice_peak = max(v_raw, self.voice_peak * 0.995, 1e-4)
        voice_level = float(np.clip((v_raw / self.voice_peak) ** 0.7, 0.0, 1.0))
        if v_mag.sum() > 1e-6 and len(self.voice_freqs):
            v_centroid = float((v_mag * self.voice_freqs).sum() / v_mag.sum())
        else:
            v_centroid = 1000.0
        voice_pos = 0.22 + 0.56 * self._norm_pos(v_centroid, 250.0, 3500.0)

        # Instrument energy & height position (mapped onto [0.12, 0.90] along the tree)
        i_mag = mag[self.instr_mask]
        i_raw = float(np.percentile(i_mag, 75)) if len(i_mag) else 0.0
        self.instr_peak = max(i_raw, self.instr_peak * 0.995, 1e-4)
        instr_level = float(np.clip((i_raw / self.instr_peak) ** 0.7, 0.0, 1.0))
        if i_mag.sum() > 1e-6 and len(self.instr_freqs):
            i_centroid = float((i_mag * self.instr_freqs).sum() / i_mag.sum())
        else:
            i_centroid = 1800.0
        instr_pos = 0.12 + 0.78 * self._norm_pos(i_centroid, 80.0, 8000.0)

        beat = 0.0
        if bass > self.bass_avg * 1.35 + 0.08 and now - self.last_beat > 0.18:
            beat = min(1.0, (bass - self.bass_avg) * 2 + 0.3)
            self.last_beat = now
        self.bass_avg = self.bass_avg * 0.93 + bass * 0.07

        features = {
            "voice_level": voice_level,
            "voice_pos": voice_pos,
            "instr_level": instr_level,
            "instr_pos": instr_pos,
        }
        return self.levels, bass, treble, beat, features


# ------------------------------------------------------------------ rendering
def hsv2rgb(h, s, v):
    h, s, v = np.broadcast_arrays(np.asarray(h, dtype=float) % 1.0, s, v)
    i = np.floor(h * 6).astype(int)
    f = h * 6 - i
    p, q, t = v * (1 - s), v * (1 - f * s), v * (1 - (1 - f) * s)
    i %= 6
    r = np.choose(i, [v, q, p, p, t, v])
    g = np.choose(i, [t, v, v, q, p, p])
    b = np.choose(i, [p, p, t, v, v, q])
    return np.stack([r, g, b], axis=1)


class TreeRenderer:
    def __init__(self, n, mode, flip, rng):
        self.n = n
        self.mode = mode
        self.h = np.linspace(0, 1, n)[::-1] if flip else np.linspace(0, 1, n)
        self.centers = np.linspace(0, 1, BANDS)
        self.rng = rng
        self.hue = 0.0
        self.pulses = []            # [pos, speed, hue, amp]
        self.spark = np.zeros(n)
        self.spark_hue = np.zeros(n)
        self.smooth_v_pos = 0.5
        self.smooth_i_pos = 0.5

    def render(self, levels, bass, treble, beat, features, dt):
        h, n = self.h, self.n
        mode = self.mode
        self.hue += dt * 0.02 + beat * 0.01

        # Smooth spectrum mapped to height (bass bottom -> treble top)
        spec = np.interp(h, self.centers, levels)

        # Smooth voice & instrument heights so position glides cleanly
        alpha = min(1.0, dt * 10.0)
        self.smooth_v_pos += (features["voice_pos"] - self.smooth_v_pos) * alpha
        self.smooth_i_pos += (features["instr_pos"] - self.smooth_i_pos) * alpha
        v_lvl = features["voice_level"]
        i_lvl = features["instr_level"]

        # Base: hue gradient up the tree, brightness follows spectrum + voice/instrument presence
        base_hue = self.hue + 0.30 * h
        if mode == "spectrum":
            val = 0.06 + 0.94 * spec ** 0.85
        elif mode == "fireflies":
            val = 0.04 + 0.14 * spec + 0.12 * v_lvl
        else:
            val = 0.08 + 0.65 * spec ** 0.85
        rgb = hsv2rgb(base_hue, 0.95, val)

        # Bass glow pooling at the base (like a lit trunk)
        if mode != "fireflies":
            glow = bass * np.exp(-h / 0.15) * 0.6
            rgb += hsv2rgb(self.hue + 0.05, 0.9, glow)

        # Voices & instruments as height position + brightness along the strip
        if mode != "fireflies":
            voice_band = v_lvl * 0.75 * np.exp(-((h - self.smooth_v_pos) / 0.13) ** 2)
            rgb += hsv2rgb(np.full(n, self.hue + 0.14), 0.55, voice_band)

            instr_band = i_lvl * 0.65 * np.exp(-((h - self.smooth_i_pos) / 0.11) ** 2)
            rgb += hsv2rgb(np.full(n, self.hue + 0.52), 0.75, instr_band)

        # Beat rings travelling up the tree
        if mode == "tree":
            if beat > 0:
                self.pulses.append([-0.05, 0.6 + 0.9 * beat,
                                    self.hue + self.rng.uniform(0.1, 0.4),
                                    0.5 + 0.5 * beat])
            alive = []
            for p in self.pulses:
                p[0] += p[1] * dt
                if p[0] < 1.3:
                    alive.append(p)
                    ring = p[3] * np.exp(-((h - p[0]) / 0.06) ** 2)
                    rgb += hsv2rgb(np.full(n, p[2]), 0.45, ring)
            self.pulses = alive

        # Twinkles: density driven by treble + instrument highs
        rate = (treble + 0.5 * i_lvl) * (1.3 if mode != "fireflies" else 2.5)
        if mode == "fireflies":
            rate += 0.15 + bass * 1.5
        for _ in range(self.rng.poisson(rate)):
            i = self.rng.integers(0, n)
            self.spark[i] = 1.0
            self.spark_hue[i] = self.hue + self.rng.uniform(0, 0.15)
        rgb += hsv2rgb(self.spark_hue, 0.35, self.spark * 0.9)
        self.spark *= 0.90 if mode != "fireflies" else 0.95

        return np.clip(rgb, 0, 1)


def to_packet(rgb, brightness):
    out = (rgb ** 1.7) * brightness * 255          # softer gamma so voices stay bright
    return np.clip(out, 0, 255).astype(np.uint8).tobytes()


# ----------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description="Tree-friendly LED music visualizer")
    ap.add_argument("ip", help="LED strip IP address")
    ap.add_argument("-i", "--input", default="system",
                    help="'system' (default), an MP3/stream URL, or a file path")
    ap.add_argument("--source", help="PulseAudio/PipeWire source name for system mode")
    ap.add_argument("-d", "--delay", type=float, default=0,
                    help="delay the lights by this many ms to sync with the audio")
    ap.add_argument("--fps", type=int, default=60, help="packets per second to the strip")
    ap.add_argument("-m", "--mode", choices=["tree", "spectrum", "fireflies"],
                    default="tree")
    ap.add_argument("-n", "--leds", type=int, default=100)
    ap.add_argument("-b", "--brightness", type=float, default=0.6,
                    help="0-1 (100 WS2811 at full white can draw ~6 A at 5 V)")
    ap.add_argument("--flip", action="store_true",
                    help="use if LED 0 is at the TOP of the tree")
    args = ap.parse_args()

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    dest = (args.ip, PORT)
    blocks, close_audio, paced = open_audio(args)
    ana = Analyzer()
    ren = TreeRenderer(args.leds, args.mode, args.flip, np.random.default_rng())

    delay = max(0.0, args.delay) / 1000
    q = collections.deque(maxlen=600)       # (due_time, packet)
    state = {"bass": 0.0, "treble": 0.0, "voice": 0.0, "instr": 0.0, "done": False}

    def reader():
        last = time.monotonic()
        t0, played = last, 0
        try:
            for samples in blocks:
                if paced:
                    # decoders run faster than real time: hold to the audio clock
                    played += len(samples)
                    wait = t0 + played / SR - time.monotonic()
                    if wait > 0:
                        time.sleep(wait)
                    elif wait < -0.5:           # stream stalled, resync the clock
                        t0, played = time.monotonic(), 0
                now = time.monotonic()
                dt, last = now - last, now
                levels, bass, treble, beat, features = ana.process(samples, now)
                rgb = ren.render(levels, bass, treble, beat, features, min(dt, 0.1))
                q.append((now + delay, to_packet(rgb, args.brightness)))
                state["bass"], state["treble"] = bass, treble
                state["voice"] = features["voice_level"]
                state["instr"] = features["instr_level"]
        except Exception as e:  # noqa: BLE001
            print(f"[audio] stopped: {e}", file=sys.stderr)
        finally:
            state["done"] = True

    threading.Thread(target=reader, daemon=True).start()

    print(f"[udp] sending {args.leds * 3}-byte frames to {args.ip}:{PORT} "
          f"at {args.fps} fps ({args.mode} mode, Ctrl+C to stop)", file=sys.stderr)

    tick = 1.0 / args.fps
    next_t = time.monotonic()
    last_pkt = bytes(args.leds * 3)
    sent, t_report = 0, next_t
    try:
        while not state["done"]:
            now = time.monotonic()
            while q and q[0][0] <= now:
                last_pkt = q.popleft()[1]       # newest due frame wins
            sock.sendto(last_pkt, dest)         # also acts as keep-alive
            sent += 1
            if now - t_report >= 2:
                print(f"[udp] {sent / (now - t_report):.0f} pkt/s  "
                      f"bass={state['bass']:.2f} voice={state['voice']:.2f} "
                      f"instr={state['instr']:.2f} treble={state['treble']:.2f}  "
                      f"queued={len(q)}", file=sys.stderr)
                sent, t_report = 0, now
            next_t += tick
            wait = next_t - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            else:
                next_t = time.monotonic()       # fell behind, resync
    except KeyboardInterrupt:
        pass
    finally:
        sock.sendto(bytes(args.leds * 3), dest)   # lights off
        close_audio()


if __name__ == "__main__":
    main()