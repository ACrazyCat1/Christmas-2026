"""
LED strip emulator: a drop-in stand-in for the ESP8266 + WS2811 firmware.

Listens for raw pixel frames over UDP (default port 4210, 300 bytes = 100 LEDs x RGB)
and shows them live in a browser. Mirrors the firmware's documented behaviour:
- only packets of exactly LEDS*3 bytes are accepted, others are discarded
- newest frame wins
- if no valid frame arrives for 500 ms the strip blanks once, then stays dark
- no replies are ever sent over UDP

No dependencies, Python 3.8+.   Usage:  python3 led_emulator.py
Then open http://localhost:8080 and point your sender at 127.0.0.1:4210.
"""
import argparse
import base64
import json
import math
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

TIMEOUT_S = 0.5
MAX_BROWSER_FPS = 60


class Strip:
    def __init__(self, leds):
        self.leds = leds
        self.size = leds * 3
        self.cond = threading.Condition()
        self.frame = bytes(self.size)
        self.seq = 0
        self.state = "waiting"       # waiting | live | blanked
        self.last_rx = 0.0
        self.valid = 0
        self.invalid = 0
        self.last_invalid_len = None
        self.last_sender = None
        self.fps = 0.0
        self.log = []                # recent events

    def note(self, msg):
        self.log.append((time.strftime("%H:%M:%S"), msg))
        del self.log[:-8]

    def on_packet(self, data, addr):
        with self.cond:
            self.last_sender = f"{addr[0]}:{addr[1]}"
            if len(data) != self.size:
                self.invalid += 1
                self.last_invalid_len = len(data)
                self.note(f"discarded {len(data)}-byte packet (need {self.size})")
            else:
                self.valid += 1
                self.frame = data
                self.last_rx = time.monotonic()
                if self.state != "live":
                    self.note("stream started")
                self.state = "live"
                self.seq += 1
            self.cond.notify_all()

    def watchdog(self):
        prev, prev_t = 0, time.monotonic()
        while True:
            time.sleep(0.05)
            now = time.monotonic()
            with self.cond:
                if self.state == "live" and now - self.last_rx > TIMEOUT_S:
                    self.frame = bytes(self.size)
                    self.state = "blanked"
                    self.seq += 1
                    self.note("500 ms timeout: strip blanked")
                    self.cond.notify_all()
                if now - prev_t >= 0.5:
                    self.fps = (self.valid - prev) / (now - prev_t)
                    prev, prev_t = self.valid, now
                    self.cond.notify_all()


def udp_loop(strip, bind, port):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((bind, port))
    while True:
        data, addr = sock.recvfrom(4096)
        strip.on_packet(data, addr)


# ---------------------------------------------------------------- self tests
class Tester:
    """Sends test traffic to the emulator's own UDP port, like a real sender would."""

    def __init__(self, strip, port):
        self.strip, self.port = strip, port
        self.stop = threading.Event()
        self.name = None
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    def start(self, name):
        self.stop.set()
        self.stop = threading.Event()
        self.name = name
        threading.Thread(target=self._run, args=(name, self.stop), daemon=True).start()

    def halt(self):
        self.stop.set()
        self.name = None

    def _send(self, data):
        self.sock.sendto(bytes(data), ("127.0.0.1", self.port))

    def _run(self, name, stop):
        n = self.strip.leds
        fps, dt, t0 = 40, 1 / 40, time.monotonic()
        nxt = t0
        while not stop.is_set():
            t = time.monotonic() - t0
            buf = bytearray(n * 3)
            if name == "rainbow":
                for i in range(n):
                    buf[i*3:i*3+3] = hsv((i / n + t * 0.2) % 1, 1, 1)
            elif name == "dot":
                p = int(t * 40) % n
                buf[p*3:p*3+3] = bytes((0, 255, 120))
            elif name == "red":
                buf[:] = bytes((255, 0, 0)) * n
                dt = 0.2                      # keep-alive cadence from the docs
            elif name == "gradient":
                for i in range(n):
                    buf[i*3:i*3+3] = bytes((int(255 * i / (n - 1)), 0, int(255 * (1 - i / (n - 1)))))
                dt = 0.2
            elif name == "pulse":
                v = (math.sin(t * 3) + 1) / 2
                buf[:] = bytes((int(255 * v), int(80 * v), int(255 * v))) * n
            elif name == "ends":
                buf[0:3] = bytes((255, 255, 255))
                buf[-3:] = bytes((255, 0, 0))
                dt = 0.2
            elif name == "oneshot":           # single frame, then silence -> timeout
                self._send(bytes((0, 255, 0)) * n)
                return
            elif name == "badsize":           # wrong packet sizes -> must be ignored
                self._send(bytes(299)); self._send(bytes(301)); self._send(bytes(8))
                return
            else:
                return
            self._send(buf)
            nxt += dt
            time.sleep(max(0, nxt - time.monotonic()))


def hsv(h, s, v):
    i = int(h * 6); f = h * 6 - i
    p, q, t = v * (1 - s), v * (1 - f * s), v * (1 - (1 - f) * s)
    r, g, b = [(v, t, p), (q, v, p), (p, v, t), (p, q, v), (t, p, v), (v, p, q)][i % 6]
    return bytes((int(r * 255), int(g * 255), int(b * 255)))


# --------------------------------------------------------------------- HTTP
def make_handler(strip, tester, udp_port):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json"):
            body = body if isinstance(body, bytes) else body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = urlparse(self.path).path
            if path == "/":
                page = HTML.replace("__LEDS__", str(strip.leds)).replace("__PORT__", str(udp_port))
                self._send(200, page, "text/html; charset=utf-8")
            elif path == "/events":
                self.stream()
            else:
                self._send(404, "{}")

        def do_POST(self):
            u = urlparse(self.path)
            if u.path == "/api/test":
                name = parse_qs(u.query).get("name", [""])[0]
                if name == "stop":
                    tester.halt()
                else:
                    tester.start(name)
                self._send(200, json.dumps({"ok": True}))
            elif u.path == "/api/reset":
                with strip.cond:
                    strip.valid = strip.invalid = 0
                    strip.log.clear()
                self._send(200, json.dumps({"ok": True}))
            else:
                self._send(404, "{}")

        def stream(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            last_seq, last_stat = -1, 0.0
            try:
                while True:
                    with strip.cond:
                        strip.cond.wait(timeout=0.25)
                        seq, frame = strip.seq, strip.frame
                        stats = {
                            "state": strip.state, "fps": round(strip.fps, 1),
                            "valid": strip.valid, "invalid": strip.invalid,
                            "badlen": strip.last_invalid_len, "sender": strip.last_sender,
                            "test": tester.name, "log": strip.log[::-1],
                        }
                    now = time.monotonic()
                    msg = {}
                    if seq != last_seq:
                        msg["frame"] = base64.b64encode(frame).decode()
                        last_seq = seq
                    if msg or now - last_stat > 0.25:
                        msg["stats"] = stats
                        last_stat = now
                        self.wfile.write(f"data: {json.dumps(msg)}\n\n".encode())
                        self.wfile.flush()
                    time.sleep(1 / MAX_BROWSER_FPS)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

    return H


HTML = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>LED Strip Emulator</title>
<style>
:root{--bg:#0b0c10;--panel:#14161d;--line:#232632;--fg:#e6e8ef;--mut:#8b90a3;--ok:#3ddc84;--warn:#ffb020;--bad:#ff5a5f}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.4 system-ui,sans-serif;display:flex;flex-direction:column;height:100vh}
header{display:flex;gap:16px;align-items:center;padding:12px 18px;border-bottom:1px solid var(--line);flex-wrap:wrap}
h1{font-size:16px;margin:0;font-weight:600}
.badge{padding:3px 10px;border-radius:99px;font-size:12px;font-weight:600;background:var(--line);color:var(--mut)}
.badge.live{background:#12331f;color:var(--ok)}.badge.blanked{background:#3a2b0a;color:var(--warn)}.badge.off{background:#3a1416;color:var(--bad)}
.mut{color:var(--mut)}
main{flex:1;display:grid;grid-template-columns:1fr 300px;min-height:0}
#stage{position:relative;min-height:0}
canvas{width:100%;height:100%;display:block}
#tip{position:absolute;pointer-events:none;background:var(--panel);border:1px solid var(--line);padding:4px 8px;border-radius:6px;font:12px ui-monospace,monospace;display:none;white-space:nowrap}
aside{border-left:1px solid var(--line);background:var(--panel);padding:14px;overflow:auto;display:flex;flex-direction:column;gap:16px}
h2{font-size:11px;letter-spacing:.08em;text-transform:uppercase;color:var(--mut);margin:0 0 8px}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:6px}
button,select{background:var(--bg);color:var(--fg);border:1px solid var(--line);border-radius:6px;padding:6px 8px;font:inherit;cursor:pointer}
button:hover{border-color:#3b4052}button.on{border-color:var(--ok);color:var(--ok)}
.row{display:flex;justify-content:space-between;gap:8px;padding:2px 0}
.row b{font-weight:500;font-family:ui-monospace,monospace}
input[type=range]{width:100%}
#log{font:12px ui-monospace,monospace;color:var(--mut);display:flex;flex-direction:column;gap:2px}
code{background:var(--bg);padding:1px 5px;border-radius:4px}
@media(max-width:760px){main{grid-template-columns:1fr;grid-template-rows:55vh auto}aside{border-left:0;border-top:1px solid var(--line)}}
</style></head><body>
<header>
  <h1>LED Strip Emulator</h1>
  <span id="badge" class="badge off">connecting</span>
  <span class="mut">UDP <code>:__PORT__</code> &middot; __LEDS__ LEDs &middot; <code>__LEDS__&times;3</code> bytes/frame</span>
</header>
<main>
  <div id="stage"><canvas id="cv"></canvas><div id="tip"></div></div>
  <aside>
    <section><h2>Stats</h2>
      <div class="row"><span>State</span><b id="sState">-</b></div>
      <div class="row"><span>Frame rate</span><b id="sFps">0</b></div>
      <div class="row"><span>Valid frames</span><b id="sValid">0</b></div>
      <div class="row"><span>Discarded</span><b id="sBad">0</b></div>
      <div class="row"><span>Last sender</span><b id="sSender">-</b></div>
    </section>
    <section><h2>Display</h2>
      <div class="row"><span>Layout</span>
        <select id="layout"><option value="strip">Straight strip</option><option value="snake">Serpentine rows</option><option value="ring">Ring</option><option value="grid">Grid (row-major)</option><option value="tree">Christmas tree</option></select></div>
      <div class="row"><span>Brightness</span><span id="bv" class="mut">100%</span></div>
      <input id="bright" type="range" min="5" max="100" value="100">
      <div class="row"><span>Show indices</span><input id="idx" type="checkbox"></div>
    </section>
    <section><h2>Send test traffic</h2>
      <div class="grid" id="tests">
        <button data-t="rainbow">Rainbow</button><button data-t="dot">Moving dot</button>
        <button data-t="gradient">Gradient</button><button data-t="pulse">Pulse</button>
        <button data-t="red">Solid red (keep-alive)</button><button data-t="ends">First/last LED</button>
        <button data-t="oneshot">One-shot (timeout)</button><button data-t="badsize">Bad sizes</button>
      </div>
      <button id="stop" style="width:100%;margin-top:6px">Stop test</button>
    </section>
    <section><h2>Event log</h2><div id="log"></div>
      <button id="reset" style="margin-top:8px">Reset counters</button></section>
  </aside>
</main>
<script>
const N=__LEDS__, cv=document.getElementById('cv'), ctx=cv.getContext('2d'), tip=document.getElementById('tip');
const $=id=>document.getElementById(id);
let frame=new Uint8Array(N*3), pos=[], radius=8, bright=1, layout='strip', dpr=1;

function computeLayout(){
  const r=cv.getBoundingClientRect(); dpr=devicePixelRatio||1;
  cv.width=r.width*dpr; cv.height=r.height*dpr;
  const W=r.width,H=r.height,pad=40; pos=[];
  if(layout==='strip'){
    const step=(W-pad*2)/(N-1); radius=Math.max(2,Math.min(10,step*.42));
    for(let i=0;i<N;i++)pos.push([pad+i*step,H/2]);
  }else if(layout==='ring'){
    const R=Math.min(W,H)/2-pad; radius=Math.max(2,Math.min(12,Math.PI*R/N*.8));
    for(let i=0;i<N;i++){const a=i/N*Math.PI*2-Math.PI/2;pos.push([W/2+R*Math.cos(a),H/2+R*Math.sin(a)]);}
  }else if(layout==='tree'){
    const topY=pad+16, botY=H-pad-12, hSpan=Math.max(40,botY-topY);
    const maxHalfW=Math.min((W-pad*2)/2, hSpan*0.48), turns=5.5;
    radius=Math.max(3,Math.min(11,Math.hypot(maxHalfW*2,hSpan)/N*1.35));
    for(let i=0;i<N;i++){
      const t=N>1?i/(N-1):0;
      const y=topY+t*hSpan;
      const halfW=maxHalfW*(0.06+0.94*t);
      const x=W/2+Math.cos(t*turns*Math.PI*2)*halfW;
      pos.push([x,y]);
    }
  }else{
    const cols=Math.ceil(Math.sqrt(N*W/H)),rows=Math.ceil(N/cols);
    const sx=(W-pad*2)/Math.max(1,cols-1),sy=(H-pad*2)/Math.max(1,rows-1);
    radius=Math.max(3,Math.min(14,Math.min(sx,sy)*.4));
    for(let i=0;i<N;i++){
      const row=Math.floor(i/cols);let col=i%cols;
      if(layout==='snake'&&row%2)col=cols-1-col;
      pos.push([pad+col*sx,pad+row*sy]);
    }
  }
  draw();
}
function draw(){
  const w=cv.width,h=cv.height; ctx.setTransform(1,0,0,1,0,0); ctx.clearRect(0,0,w,h); ctx.scale(dpr,dpr);
  if(layout==='strip'||layout==='snake'||layout==='ring'||layout==='tree'){
    ctx.strokeStyle='#1a1d27';ctx.lineWidth=2;ctx.beginPath();
    pos.forEach((p,i)=>i?ctx.lineTo(p[0],p[1]):ctx.moveTo(p[0],p[1]));ctx.stroke();
  }
  for(let i=0;i<N;i++){
    const r=frame[i*3]*bright,g=frame[i*3+1]*bright,b=frame[i*3+2]*bright,[x,y]=pos[i];
    const lit=r+g+b>0;
    if(lit){
      const gl=ctx.createRadialGradient(x,y,0,x,y,radius*3.2);
      gl.addColorStop(0,`rgba(${r|0},${g|0},${b|0},.55)`);gl.addColorStop(1,`rgba(${r|0},${g|0},${b|0},0)`);
      ctx.fillStyle=gl;ctx.beginPath();ctx.arc(x,y,radius*3.2,0,7);ctx.fill();
    }
    ctx.fillStyle=lit?`rgb(${r|0},${g|0},${b|0})`:'#181b24';
    ctx.beginPath();ctx.arc(x,y,radius,0,7);ctx.fill();
    ctx.strokeStyle='#2a2e3b';ctx.lineWidth=1;ctx.stroke();
    if($('idx').checked&&radius>5){ctx.fillStyle=lit&&(r+g+b)>380?'#000':'#8b90a3';ctx.font=Math.max(7,radius*.9)+'px monospace';ctx.textAlign='center';ctx.textBaseline='middle';ctx.fillText(i,x,y);}
  }
}
function onFrame(b64){const s=atob(b64);for(let i=0;i<s.length&&i<frame.length;i++)frame[i]=s.charCodeAt(i);draw();}
function onStats(s){
  const bd=$('badge');
  bd.className='badge '+(s.state==='live'?'live':s.state==='blanked'?'blanked':'');
  bd.textContent=s.state==='live'?'receiving':s.state==='blanked'?'timed out (dark)':'waiting for frames';
  $('sState').textContent=s.state;$('sFps').textContent=s.fps+' fps';
  $('sValid').textContent=s.valid;$('sBad').textContent=s.invalid+(s.badlen!=null?` (last ${s.badlen} B)`:'');
  $('sSender').textContent=s.sender||'-';
  $('log').innerHTML=s.log.map(l=>`<div>${l[0]} ${l[1]}</div>`).join('')||'<div>no events yet</div>';
  document.querySelectorAll('#tests button').forEach(b=>b.classList.toggle('on',b.dataset.t===s.test));
}
function connect(){
  const es=new EventSource('/events');
  es.onmessage=e=>{const m=JSON.parse(e.data);if(m.frame)onFrame(m.frame);if(m.stats)onStats(m.stats);};
  es.onerror=()=>{$('badge').className='badge off';$('badge').textContent='server disconnected';};
}
document.querySelectorAll('#tests button').forEach(b=>b.onclick=()=>fetch('/api/test?name='+b.dataset.t,{method:'POST'}));
$('stop').onclick=()=>fetch('/api/test?name=stop',{method:'POST'});
$('reset').onclick=()=>fetch('/api/reset',{method:'POST'});
$('layout').onchange=e=>{layout=e.target.value;computeLayout();};
$('bright').oninput=e=>{bright=e.target.value/100;$('bv').textContent=e.target.value+'%';draw();};
$('idx').onchange=draw;
cv.onmousemove=e=>{
  const r=cv.getBoundingClientRect(),mx=e.clientX-r.left,my=e.clientY-r.top;let hit=-1;
  for(let i=0;i<N;i++)if(Math.hypot(pos[i][0]-mx,pos[i][1]-my)<=Math.max(radius,6)){hit=i;break;}
  if(hit<0){tip.style.display='none';return;}
  tip.style.display='block';tip.style.left=(mx+14)+'px';tip.style.top=(my+14)+'px';
  tip.textContent=`LED ${hit}  RGB(${frame[hit*3]}, ${frame[hit*3+1]}, ${frame[hit*3+2]})  bytes ${hit*3}-${hit*3+2}`;
};
cv.onmouseleave=()=>tip.style.display='none';
addEventListener('resize',computeLayout);computeLayout();connect();
</script></body></html>
"""


def main():
    ap = argparse.ArgumentParser(description="LED strip UDP emulator with a browser view")
    ap.add_argument("--udp-port", type=int, default=4210)
    ap.add_argument("--http-port", type=int, default=8080)
    ap.add_argument("--bind", default="0.0.0.0", help="address for UDP listener")
    ap.add_argument("--http-bind", default="127.0.0.1", help="address for the web UI")
    ap.add_argument("--leds", type=int, default=100)
    a = ap.parse_args()

    strip = Strip(a.leds)
    tester = Tester(strip, a.udp_port)
    threading.Thread(target=udp_loop, args=(strip, a.bind, a.udp_port), daemon=True).start()
    threading.Thread(target=strip.watchdog, daemon=True).start()

    httpd = ThreadingHTTPServer((a.http_bind, a.http_port), make_handler(strip, tester, a.udp_port))
    httpd.daemon_threads = True
    print(f"UDP listening on {a.bind}:{a.udp_port} ({a.leds} LEDs, {strip.size}-byte frames)")
    print(f"Open http://{a.http_bind}:{a.http_port}   (Ctrl+C to quit)")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")


if __name__ == "__main__":
    main()