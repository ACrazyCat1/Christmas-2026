import argparse
import math
import socket
import time

STRIP_IP = "192.168.1.50"
PORT = 4210
NUM_LEDS = 100
FPS = 60


def wavelength_to_rgb(wavelength_nm: float) -> tuple[int, int, int]:
    """Approximate visible wavelength (380-750 nm) to (R, G, B) in 0..255."""
    w = max(380.0, min(750.0, wavelength_nm))

    if w < 440.0:
        r, g, b = -(w - 440.0) / (440.0 - 380.0), 0.0, 1.0
    elif w < 490.0:
        r, g, b = 0.0, (w - 440.0) / (490.0 - 440.0), 1.0
    elif w < 510.0:
        r, g, b = 0.0, 1.0, -(w - 510.0) / (510.0 - 490.0)
    elif w < 580.0:
        r, g, b = (w - 510.0) / (580.0 - 510.0), 1.0, 0.0
    elif w < 645.0:
        r, g, b = 1.0, -(w - 645.0) / (645.0 - 580.0), 0.0
    else:
        r, g, b = 1.0, 0.0, 0.0

    # Attenuate intensity near vision limits
    if w < 420.0:
        factor = 0.3 + 0.7 * (w - 380.0) / (420.0 - 380.0)
    elif w > 700.0:
        factor = 0.3 + 0.7 * (750.0 - w) / (750.0 - 700.0)
    else:
        factor = 1.0

    return (
        int(round(r * factor * 255)),
        int(round(g * factor * 255)),
        int(round(b * factor * 255)),
    )


def bounce_position(distance: float, span: int) -> float:
    """
    Map non-negative distance onto [0, span] with ping-pong reflection.
    Starts at 0.0 and bounces smoothly back and forth at 0 and span.
    """
    if span <= 0:
        return 0.0
    period = 2.0 * span
    pos = distance % period
    return pos if pos <= span else period - pos


def build_dispersion_frame(
    elapsed_s: float,
    num_leds: int,
    speed: float,
    dispersion: float,
    num_bands: int = 12,
    trail_width: float = 4.5,
    brightness: float = 1.0,
) -> bytes:
    """
    Render one 300-byte RGB frame.
    All bands start at LED 0 when elapsed_s == 0, then travel at different rates
    and bounce between index 0 and num_leds - 1.
    """
    r_buf = [0.0] * num_leds
    g_buf = [0.0] * num_leds
    b_buf = [0.0] * num_leds

    span = num_leds - 1
    inv_two_sigma_sq = 1.0 / (2.0 * trail_width * trail_width)

    for idx in range(num_bands):
        frac = idx / max(1, num_bands - 1)  # 0.0 (shortest wavelength) -> 1.0 (longest)
        wavelength = 410.0 + frac * (680.0 - 410.0)
        br, bg, bb = wavelength_to_rgb(wavelength)

        # Normal dispersion: shorter wavelengths (blue/violet) refract more;
        # here we give each wavelength band a distinct velocity in LEDs/sec.
        # Adjust the rate spread via `dispersion`.
        rate_multiplier = 1.0 + (frac - 0.5) * dispersion
        velocity_leds_per_sec = max(1.0, speed * rate_multiplier)

        center = bounce_position(elapsed_s * velocity_leds_per_sec, span)

        # Only evaluate nearby LEDs for fast 60 FPS updates
        lo = max(0, int(math.floor(center - trail_width * 3.0)))
        hi = min(num_leds - 1, int(math.ceil(center + trail_width * 3.0)))

        for led in range(lo, hi + 1):
            d = led - center
            weight = math.exp(-(d * d) * inv_two_sigma_sq)
            if weight > 0.005:
                r_buf[led] += br * weight
                g_buf[led] += bg * weight
                b_buf[led] += bb * weight

    out = bytearray(num_leds * 3)
    scale = max(0.0, min(1.0, brightness))
    for led in range(num_leds):
        i = led * 3
        out[i] = min(255, int(r_buf[led] * scale))
        out[i + 1] = min(255, int(g_buf[led] * scale))
        out[i + 2] = min(255, int(b_buf[led] * scale))

    return bytes(out)


def run(
    ip: str,
    port: int,
    speed: float,
    dispersion: float,
    trail_width: float,
    brightness: float,
    fps: int = FPS,
) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    frame_interval = 1.0 / fps
    start_t = time.monotonic()
    next_t = start_t

    try:
        while True:
            now = time.monotonic()
            elapsed = now - start_t
            packet = build_dispersion_frame(
                elapsed_s=elapsed,
                num_leds=NUM_LEDS,
                speed=speed,
                dispersion=dispersion,
                trail_width=trail_width,
                brightness=brightness,
            )
            sock.sendto(packet, (ip, port))

            next_t += frame_interval
            sleep_for = next_t - time.monotonic()
            if sleep_for > 0:
                time.sleep(sleep_for)
            else:
                # Reset deadline if we fell behind so bursts don't happen
                next_t = time.monotonic()
    except KeyboardInterrupt:
        # Blank the strip cleanly on exit
        sock.sendto(bytes(NUM_LEDS * 3), (ip, port))
    finally:
        sock.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="UDP bouncing dispersion effect for WS2811 strip")
    parser.add_argument("ip", nargs="?", default=STRIP_IP, help="ESP8266 IP address")
    parser.add_argument("--port", type=int, default=PORT, help="UDP port (default: 4210)")
    parser.add_argument(
        "--speed",
        type=float,
        default=45.0,
        help="Base travel speed in LEDs/sec (controls overall speed)",
    )
    parser.add_argument(
        "--dispersion",
        type=float,
        default=0.7,
        help="How differently each wavelength moves (0.0 = locked together, 0.7 = strong spread)",
    )
    parser.add_argument(
        "--width",
        type=float,
        default=4.5,
        help="Width/softness of each color pulse in LEDs",
    )
    parser.add_argument(
        "--brightness",
        type=float,
        default=1.0,
        help="Sender-side brightness multiplier (0.0 to 1.0)",
    )
    args = parser.parse_args()

    run(
        ip=args.ip,
        port=args.port,
        speed=args.speed,
        dispersion=args.dispersion,
        trail_width=args.width,
        brightness=args.brightness,
    )