# LED Strip UDP API Guide

How to drive the ESP8266 + WS2811 LED strip from a sender server (Python script, daemon, anything that can send UDP).

## 1. Overview

The strip listens for **raw pixel frames over UDP**. There is no handshake, no authentication, no reply. You send one packet per frame, and the strip shows the newest frame it has received.

| Property | Value |
| --- | --- |
| Transport | UDP, unicast to the strip's IP |
| Port | `4210` |
| LED count | `100` |
| Packet size | exactly `300` bytes (100 LEDs × 3 bytes) |
| Byte order per LED | `R, G, B` |
| LED order | byte 0–2 = first LED (nearest the controller), byte 297–299 = last LED |
| Responses | none |

## 2. Packet format

One packet is one full frame: 100 pixels, three bytes each, no header, no checksum, no length field.

```
[R0 G0 B0][R1 G1 B1][R2 G2 B2] ... [R99 G99 B99]
   LED 0     LED 1     LED 2          LED 99
```

- Every value is an unsigned byte, 0–255.
- The packet **must be exactly 300 bytes**. Any other size is silently discarded.
- The old 8-byte band-level packets are no longer supported and will be ignored.

## 3. Behaviour you should know about

- **Newest frame wins.** If several packets are queued, the strip drains them and shows only the last one. Sending faster than the strip can display is harmless.
- **Stream timeout.** If no valid frame arrives for **500 ms**, the strip blanks itself once and then stays dark until the next frame. This means you need to keep sending (a repeat of the last frame every \~200 ms works as a keep-alive) if you want a static image to stay lit.
- **Global brightness.** The firmware scales all output by `FastLED.setBrightness()` in `setup()` (currently 255, i.e. no scaling). Lower it there if your power supply can't handle a full-white strip, or scale on the sender (`effects.py --brightness`).
- **No delivery guarantee.** This is plain UDP over WiFi. Occasional dropped packets are normal, and at 30+ fps you won't notice them.
- **Multiple senders** are not arbitrated. If two programs send at once, frames will interleave.

## 4. Finding the strip's IP

The strip prints its address on the serial console (115200 baud) after connecting: `Connected. IP address: x.x.x.x`.

The firmware has no mDNS or discovery, so give the strip a **DHCP reservation** in your router (or a static lease on your Pi DNS/DHCP) so the address never changes, then hard-code it or put it in a config file on the sender.

## 5. Recommended send rate

- **30–60 fps** is a good target. Each frame is 300 bytes, which fits comfortably in one UDP datagram (well under the MTU, so no fragmentation).
- Pushing 100 WS2811 pixels takes about 3 ms, so the strip itself isn't the bottleneck. WiFi latency and jitter are.
- Send at a steady rate using a timer or `sleep` based on a deadline rather than a fixed sleep, so frames don't drift.

## 6. Examples

### Minimal Python (no dependencies)

```python
import socket
import time

STRIP_IP = "192.168.1.50"   # your strip's address
PORT = 4210
NUM_LEDS = 100

sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

def send_frame(pixels):
    """pixels: list of (r, g, b) tuples, length NUM_LEDS."""
    assert len(pixels) == NUM_LEDS
    data = bytes(c for px in pixels for c in px)
    sock.sendto(data, (STRIP_IP, PORT))

# Solid red, refreshed as a keep-alive
while True:
    send_frame([(255, 0, 0)] * NUM_LEDS)
    time.sleep(0.2)
```

### Animated example (moving dot)

```python
import socket, time

STRIP_IP, PORT, NUM_LEDS = "192.168.1.50", 4210, 100
sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

FPS = 60
frame_time = 1.0 / FPS
next_t = time.monotonic()
pos = 0

while True:
    buf = bytearray(NUM_LEDS * 3)
    i = pos * 3
    buf[i:i+3] = bytes((0, 255, 120))      # one cyan-green pixel
    sock.sendto(buf, (STRIP_IP, PORT))

    pos = (pos + 1) % NUM_LEDS
    next_t += frame_time
    time.sleep(max(0, next_t - time.monotonic()))
```

### With NumPy

```python
import numpy as np, socket

sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
frame = np.zeros((100, 3), dtype=np.uint8)   # shape (LEDs, RGB)
frame[:, 2] = 255                            # all blue
sock.sendto(frame.tobytes(), ("192.168.1.50", 4210))
```

### Turn the strip off

Send an all-zero frame, or simply stop sending and let the 500 ms timeout blank it:

```python
sock.sendto(bytes(300), ("192.168.1.50", 4210))
```

### Quick test from a shell

Solid green (300 bytes of `00 FF 00` repeated):

```bash
python3 -c "import sys; sys.stdout.buffer.write(bytes([0,255,0])*100)" | nc -u -w1 192.168.1.50 4210
```

The strip will go dark again after 500 ms, since this is a one-shot.

## 7. Status lights (before it's on WiFi)

Until the strip is connected, it can't accept frames. The LEDs show its state:

| Animation | Meaning |
| --- | --- |
| Slow blue pulse | Connecting to the saved WiFi network |
| Fast red double blink (about 5 s) | Connection failed, about to open the setup portal |
| Slow purple pulse | Setup portal is open: join the `LED-Strip-Setup` WiFi network and enter your credentials |
| Dim white (2 s after a reset press) | "Press reset again now" window for the double-reset |

**Re-entering setup:** press the reset button twice within 2 seconds. The strip will open the setup portal (3-minute timeout) instead of using the saved network.

## 8. Troubleshooting

| Symptom | Likely cause |
| --- | --- |
| Nothing happens | Wrong IP, different VLAN/subnet, or the strip isn't connected (check status lights) |
| Strip lights up then goes dark | Not sending continuously; add a keep-alive under 500 ms |
| Colors swapped (e.g. red shows green) | Your strip's native order differs; swap `COLOR_ORDER` in the firmware (`RGB`, `GRB`, `BRG`...) or reorder bytes on the sender |
| Only part of the strip lights | Packet isn't 300 bytes; check `len(data)` |
| Flicker or stutter | WiFi jitter or the sender sleeping unevenly; use deadline-based timing and a stable signal |
| Last pixels flicker or show garbage | Power or data-line issue: shared ground, a level shifter on the data pin, and adequate 5 V supply |
