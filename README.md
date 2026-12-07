# Christmas 2026 LED Strip

> **Note:** This is a personal hobby project. It's public only because it needs to be (for hosting/access reasons), not because it's meant for anyone else. There's nothing important here, so no support, stability, or maintenance is promised.

A 100-LED WS2811 strip driven by an ESP8266. The microcontroller is a "dumb" display: it receives raw RGB frames over UDP and shows them. All the animation logic runs on a computer (the sender).

```
firmware/led_strip/   ESP8266 sketch: WiFi setup portal + UDP frame receiver
python/src/sender/    Python scripts that generate frames and send them to the strip
  strip.py            shared constants, UDP sender, frame-rate clock
  effects.py          standalone light effects (rainbow, comet, fire, twinkle, ...)
  music_sync.py       spectrum visualizer driven by an internet radio stream
docs/udp-api.md       packet format, timing, status lights, troubleshooting
```

## Firmware

Open `firmware/led_strip/led_strip.ino` in the Arduino IDE (ESP8266 board package). Required libraries: **FastLED** and **WiFiManager** (tzapu). Data pin is D1 (GPIO5).

On first boot the strip opens a `LED-Strip-Setup` WiFi network; join it and enter your WiFi credentials. Press reset twice within 2 s to re-enter setup later. The IP is printed on serial at 115200 baud. Give it a DHCP reservation.

## Sender

```bash
cd python
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

source .venv/bin/python

cd src/sender

python effects.py <strip-ip>                     # cycle all effects
python effects.py <strip-ip> --effect fire --brightness 0.5
python music_sync_no_ffmpeg.py <strip-ip> <stream-url> --delay 1000[ms] --fps 30 --brightness 1[0..1] -m [tree | spectrum | fireflies]
```

`music_sync.py` requires `ffmpeg` on the PATH.

See [docs/udp-api.md](docs/udp-api.md) to write your own sender.