#!/usr/bin/env python3
"""Light effects for the ESP8266 LED strip, sent as raw RGB frames over UDP."""
import argparse
import time

import numpy as np

from strip import NUM_LEDS, PORT, Strip, frame_clock

FPS = 60

x = np.arange(NUM_LEDS)
RED, GREEN = (255, 0, 0), (0, 255, 0)
WARM_WHITE, BLUE = (255, 190, 90), (0, 80, 255)


def hsv(h, s=1.0, v=1.0):
    """Vectorized HSV -> RGB. h, s, v are arrays or scalars in 0..1."""
    h = np.asarray(h, dtype=float) % 1.0 * 6
    r = np.clip(np.abs(h - 3) - 1, 0, 1)
    g = np.clip(2 - np.abs(h - 2), 0, 1)
    b = np.clip(2 - np.abs(h - 4), 0, 1)
    c = np.stack([r, g, b], axis=-1)
    s = np.asarray(s, dtype=float)[..., None] if np.ndim(s) else s
    v = np.asarray(v, dtype=float)[..., None] if np.ndim(v) else v
    return ((1 - s) + s * c) * v * 255


# Each effect takes (t, state) and returns a (NUM_LEDS, 3) array of 0..255.

def rainbow(t, st):
    return hsv(x / NUM_LEDS + t * 0.1)


def comet(t, st):
    buf = st.setdefault("buf", np.zeros((NUM_LEDS, 3)))
    pos = (np.sin(t * 2) * 0.5 + 0.5) * (NUM_LEDS - 1)
    glow = np.exp(-((x - pos) / 3.0) ** 2)
    color = hsv(t * 0.07)
    st["buf"] = np.maximum(buf * 0.9, glow[:, None] * color)
    return st["buf"]


def xmas_chase(t, st):
    pal = np.array([RED, GREEN, WARM_WHITE], dtype=float)
    seg = ((x - int(t * 10)) // 5) % 3
    return pal[seg]


def twinkle(t, st):
    buf = st.setdefault("buf", np.zeros((NUM_LEDS, 3)))
    pal = np.array([RED, GREEN, WARM_WHITE, BLUE], dtype=float)
    buf *= 0.93
    for i in np.random.randint(0, NUM_LEDS, size=np.random.poisson(1.2)):
        buf[i] = pal[np.random.randint(len(pal))]
    return buf


def fire(t, st):
    heat = st.setdefault("heat", np.zeros(NUM_LEDS))
    heat -= np.random.uniform(0, 0.06, NUM_LEDS)             # cool down
    heat[2:] = (heat[1:-1] + heat[:-2] * 2) / 3              # drift along the strip
    if np.random.random() < 0.6:                             # new sparks at the start
        heat[np.random.randint(0, 7)] += np.random.uniform(0.6, 1.0)
    np.clip(heat, 0, 1, out=heat)
    return np.stack([np.clip(heat * 3, 0, 1),
                     np.clip(heat * 3 - 1, 0, 1),
                     np.clip(heat * 3 - 2, 0, 1)], axis=-1) * 255


def plasma(t, st):
    v = (np.sin(x * 0.12 + t) + np.sin(x * 0.07 - t * 1.3)
         + np.sin((x * 0.05 + t * 0.7) * 2)) / 3
    return hsv(v * 0.5 + 0.5, 1, 0.5 + 0.5 * np.sin(x * 0.2 - t * 2) ** 2)


EFFECTS = {
    "rainbow": rainbow, "comet": comet, "xmas": xmas_chase,
    "twinkle": twinkle, "fire": fire, "plasma": plasma,
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("ip", help="strip IP address")
    ap.add_argument("--effect", default="all", choices=["all", *EFFECTS],
                    help="effect name, or 'all' to cycle (default)")
    ap.add_argument("--seconds", type=float, default=15, help="time per effect when cycling")
    ap.add_argument("--brightness", type=float, default=1.0, help="0..1 scale")
    args = ap.parse_args()

    names = list(EFFECTS) if args.effect == "all" else [args.effect]
    strip = Strip(args.ip)

    idx, state = 0, {}
    start = effect_start = time.perf_counter()
    print(f"Sending to {args.ip}:{PORT}. Ctrl+C to stop.")
    try:
        for _ in frame_clock(FPS):
            now = time.perf_counter()
            if len(names) > 1 and now - effect_start > args.seconds:
                idx = (idx + 1) % len(names)
                state, effect_start = {}, now
                print("Effect:", names[idx])

            frame = EFFECTS[names[idx]](now - start, state)
            strip.send(frame * args.brightness)
    except KeyboardInterrupt:
        strip.blank()
        print("\nStopped.")

if __name__ == "__main__":
    main()