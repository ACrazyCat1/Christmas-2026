import socket

class LedStrip:
    def __init__(self, ip: str, port: int, num_leds: int, sock: socket.socket):
        self.addr = (ip, port)
        self.num_leds = num_leds
        self.sock = sock
        self.pixels: list[tuple[int,int,int]] = [(0,0,0)] * num_leds

    def clear(self) -> None:
        self.pixels[:] = [(0,0,0)] * self.num_leds

    def fill(self, color: tuple[int, int, int]) -> None:
        self.pixels[:] = [color] * self.num_leds

    def __getitem__(self, index: int) -> tuple[int, int, int]:
        return self.pixels[index]

    def __setitem__(self, index: int, color: tuple[int, int, int]) -> None:
        r, g, b = color
        self.pixels[index] = (
            max(0, min(255, int(r))),
            max(0, min(255, int(g))),
            max(0, min(255, int(b))),
        )
    
    def show(self) -> None:
        buf = bytearray(self.num_leds*3)
        for idx, (r, g, b) in enumerate(self.pixels):
            offset = idx * 3
            buf[offset] = r
            buf[offset + 1] = g
            buf[offset + 2] = b
        self.sock.sendto(buf, self.addr)