"""VR crank scope - PC side.

Reads the sample stream from the capture device and serves a live scope
display at http://localhost:8765

    python scope.py                    MEGA144 test firmware, auto-detect port
    python scope.py --port COM5        use a specific port
    python scope.py --sim              no hardware: simulated 60-2 VR signal
    python scope.py --dfu              send the MEGA144 back to its USB bootloader
    python scope.py --device arduino   Uno/Nano sketch (vr_scope_fw) instead
"""
import argparse
import atexit
import json
import math
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
MAX_BYTES = 1_000_000

# frame  bytes per sample: 2 = one analog value, 4 = VR+ and VR- pair
#        (only the first byte of a sample has its top bit set)
# fs     samples per second
# bits   ADC resolution
# vfs    volts at the board's analog pin that read full scale
# shift  samples by which the digital bit lags its analog sample
# atten  default probe ratio shown in the display (depends on your resistors)
PROFILES = {
    "mega144": {"label": "MEGA144 test firmware", "fs": 50000.0, "bits": 12, "frame": 4,
                "vfs": 3.3 * 1.47, "shift": 0, "baud": 115200, "channels": 0,
                "channel": 0, "atten": 45.0, "bias": 2.44,
                # Speeduino v0.4 TPS/O2 input filter: 0.1 uF at the IDC pin, then
                # 470 R to 0.22 uF at the processor side. rs is the resistance the
                # external network presents at the pin (220 || 220 || 4.7k).
                "rc": {"rs": 107.5, "r": 470.0, "c1": 0.1e-6, "c2": 0.22e-6},
                "usb": {(0x0483, 0x5740)}},
    "arduino": {"label": "Arduino Uno/Nano sketch", "fs": 16e6 / 32 / 13, "bits": 10, "frame": 2,
                "vfs": 5.0, "shift": 1, "baud": 1_000_000, "channels": 6,
                "channel": 0, "atten": 21.0, "bias": 2.5,
                "usb": {(0x2341, None), (0x2A03, None), (0x1A86, None),
                        (0x0403, None), (0x10C4, None)}},
}
NOT_SCOPE = "no scope data on this port (is the test firmware flashed?)"


def looks_like_scope(data, frame):
    """Exactly one byte in every `frame` bytes has its top bit set."""
    if len(data) < 400:
        return False
    hi = sum(1 for b in data if b & 0x80)
    return abs(hi / len(data) - 1.0 / frame) < 0.03


class EcuLog:
    """Latest crank-input edges from the ECU's tooth logger, as [t_us, level, sync]."""

    def __init__(self):
        self.lock = threading.Lock()
        self.edges = []
        self.state = "off"
        self.stamp = 0.0

    def add(self, records):
        with self.lock:
            e = self.edges
            for t, pri, sync in records:
                # records lost between logger buffers: start a fresh run
                if e and (t < e[-1][0] or t - e[-1][0] > 100000):
                    e.clear()
                if not e or e[-1][1] != pri:
                    e.append([t, pri, sync])
            if len(e) > 1200:
                del e[: len(e) - 1200]
            self.stamp = time.time()
            self.state = "ok"

    def snapshot(self):
        with self.lock:
            age = round(time.time() - self.stamp, 2) if self.stamp else None
            return {"state": self.state, "age": age, "edges": list(self.edges)}


class ShimLog(EcuLog):
    """Drains the tooth logger through ts_shim's own HTTP routes (no raw ECU protocol).
    Only meaningful while the ECU runs its normal firmware."""

    def __init__(self, base):
        super().__init__()
        self.base = base.rstrip("/") + "/api/v1/triggerlog"
        self.state = "shim not running"
        self.started = False
        threading.Thread(target=self.run, daemon=True).start()

    def call(self, path, method="GET"):
        req = urllib.request.Request(self.base + path, method=method,
                                     data=b"" if method == "POST" else None)
        try:
            with urllib.request.urlopen(req, timeout=3) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.read().decode("utf-8", "replace")

    def run(self):
        while True:
            try:
                if not self.started:
                    self.call("/start", "POST")
                    self.started = True
                    self.state = "waiting for teeth"
                j = json.loads(self.call("/composite"))
                recs = j.get("records") if isinstance(j, dict) else None
                if recs:
                    self.add([(r["t"], r["pri"], r.get("sync", 0)) for r in recs])
                elif self.stamp and time.time() - self.stamp > 1.0:
                    self.state = "no teeth (engine stopped?)"
                time.sleep(0.02)
            except (OSError, ValueError):
                self.started = False
                self.state = "shim not running"
                time.sleep(2.0)

    def stop(self):
        if self.started:
            try:
                self.call("/stop", "POST")
            except OSError:
                pass


class Source:
    def __init__(self, device):
        self.device = device
        self.p = PROFILES[device]
        self.lock = threading.Lock()
        self.buf = bytearray()
        self.total = 0
        self.channel = self.p["channel"]
        self.name = ""
        self.error = ""

    def push(self, data):
        with self.lock:
            self.buf += data
            self.total += len(data)
            if len(self.buf) > MAX_BYTES:
                del self.buf[: len(self.buf) - MAX_BYTES // 2]

    def tail(self, n):
        with self.lock:
            return bytes(self.buf[-n:]), self.total

    def set_channel(self, channel):
        if 0 <= channel < self.p["channels"]:
            self.channel = channel
            self.apply()

    def apply(self):
        pass


class SerialSource(Source):
    def __init__(self, device, port):
        super().__init__(device)
        import serial

        self.name = port
        self.ser = serial.Serial(port, self.p["baud"], timeout=0.05)
        self.confirmed = False
        threading.Thread(target=self.run, daemon=True).start()

    def apply(self):
        # Never write to a port that has not shown scope data: with the normal
        # ECU firmware on it, this would be the ECU's tuning port.
        if not self.confirmed or self.device != "arduino":
            return
        try:
            self.ser.write(str(self.channel).encode())
        except Exception as e:  # port vanished
            self.error = str(e)

    def run(self):
        if self.device == "arduino":
            time.sleep(2.0)  # opening the port resets the board; wait for the bootloader
            self.ser.reset_input_buffer()
        opened = time.time()
        probe = bytearray()
        while True:
            try:
                data = self.ser.read(self.ser.in_waiting or 1)
            except Exception as e:
                self.error = "serial port lost: %s" % e
                return
            if not self.confirmed:
                probe += data
                if looks_like_scope(probe, self.p["frame"]):
                    self.confirmed = True
                    self.error = ""
                    self.apply()
                elif time.time() - opened > 1.5:
                    self.error = NOT_SCOPE
                    del probe[:-2000]
                continue
            if data:
                self.push(data)


class SimSource(Source):
    """60-2 wheel VR signal as it would look at the board's analog pin."""

    def __init__(self, device, reversed_wires=False):
        super().__init__(device)
        self.reversed = reversed_wires
        self.name = "simulated 60-2" + (", sensor wires swapped" if reversed_wires else "")
        self.ecu = EcuLog()
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        p = self.p
        fs, full = p["fs"], (1 << p["bits"]) - 1
        angle = 0.0  # crank revolutions
        t_next = time.perf_counter()
        t0 = t_next

        def level(a):
            tooth = (a % 1.0) * 60.0
            return 1 if tooth < 58.0 and int(tooth * 2) % 2 == 0 else 0

        # The board's input filter as a two-pole low-pass, 1 / (1 + a1 s + a2 s^2),
        # turned into a digital filter (bilinear transform), one per VR wire.
        rc = p.get("rc")
        if rc:
            a1 = rc["rs"] * (rc["c1"] + rc["c2"]) + rc["r"] * rc["c2"]
            a2 = rc["rs"] * rc["c1"] * rc["r"] * rc["c2"]
            k = 2.0 * fs
            d0 = 1 + a1 * k + a2 * k * k
            fb1, fb2 = (2 - 2 * a2 * k * k) / d0, (1 - a1 * k + a2 * k * k) / d0
            g = 1.0 / d0
        state = [[0.0] * 4, [0.0] * 4]  # x1, x2, y1, y2 per wire

        def lowpass(ch, x):
            if not rc:
                return x
            s = state[ch]
            y = g * (x + 2 * s[0] + s[1]) - fb1 * s[2] - fb2 * s[3]
            s[1], s[0], s[3], s[2] = s[0], x, s[2], y
            return y

        while True:
            n = int(fs * 0.02)
            rpm = 900 + 600 * math.sin((t_next - t0) * 0.3)
            step = rpm / 60.0 / fs
            amp = rpm / 900.0 * 6.0  # volts peak at the sensor
            out = bytearray()
            for _ in range(n):
                tooth = (angle % 1.0) * 60.0
                v = amp * math.sin(2 * math.pi * tooth) if tooth < 58.0 else 0.0
                if 57.5 <= tooth < 58.0 or tooth < 0.5:
                    v *= 1.6  # bigger swing either side of the gap
                if self.reversed:
                    v = -v
                pair = p["frame"] == 4
                # a floating differential sensor: each wire carries half the swing
                plus = v / 2 if pair else v
                c = int((p["bias"] + lowpass(0, plus) / p["atten"]) / p["vfs"] * full + 0.5)
                c = max(0, min(full, c))
                # swapped wires move the conditioner's edges by half a tooth
                crank = level(angle + step * p["shift"] + (0.5 / 60.0 if self.reversed else 0.0))
                angle += step
                out.append(0x80 | (crank << 6) | (c >> 7))
                out.append(c & 0x7F)
                if pair:
                    m = int((p["bias"] + lowpass(1, -v / 2) / p["atten"]) / p["vfs"] * full + 0.5)
                    m = max(0, min(full, m))
                    out.append(m >> 7)
                    out.append(m & 0x7F)
            self.push(bytes(out))
            t_next += 0.02
            delay = t_next - time.perf_counter()
            if delay > 0:
                time.sleep(delay)


def find_port(device):
    from serial.tools import list_ports

    wanted = PROFILES[device]["usb"]
    ports = list(list_ports.comports())
    hits = [p for p in ports if any(p.vid == v and (pid is None or p.pid == pid) for v, pid in wanted)]
    if len(hits) == 1:
        return hits[0].device
    print("Could not pick the %s port automatically. Ports seen:" % PROFILES[device]["label"])
    for p in ports:
        vid = "%04X:%04X" % (p.vid, p.pid) if p.vid else "-"
        print("  %-8s %s  %s" % (p.device, vid, p.description))
    print("Run again with --port COMx")
    sys.exit(1)


def reboot_to_dfu(port):
    """Ask the MEGA144 test firmware to restart in the STM32 USB bootloader."""
    import serial

    with serial.Serial(port, 115200, timeout=0.2) as ser:
        data = bytearray()
        end = time.time() + 1.5
        while time.time() < end and not looks_like_scope(data, 4):
            data += ser.read(4096)
        if not looks_like_scope(data, 4):
            print("%s is not sending scope data, so nothing was sent to it." % port)
            print("If the board runs the normal ECU firmware, use epicefi_flash as usual.")
            return 1
        ser.write(b"\xDF\xDF\xDF\xDF")
        ser.flush()
    print("Sent. The board should now appear as 'STM32 Bootloader' (0483:DF11).")
    return 0


def make_handler(src, ecu):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, body, ctype, extra=None):
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            if u.path == "/":
                with open(os.path.join(HERE, "scope.html"), "rb") as f:
                    self.send(f.read(), "text/html; charset=utf-8")
            elif u.path == "/data":
                n = max(4, min(MAX_BYTES // 2, int(q.get("n", ["8000"])[0])))
                data, total = src.tail(n)
                self.send(data, "application/octet-stream",
                          {"X-Total": str(total), "X-Error": src.error})
            elif u.path == "/teeth":
                self.send(json.dumps(ecu.snapshot()).encode(), "application/json")
            elif u.path == "/set":
                ch = q.get("ch", [None])[0]
                if ch is not None:
                    src.set_channel(int(ch))
                self.send(b"ok", "text/plain")
            elif u.path == "/status":
                p = src.p
                body = json.dumps({"source": src.name, "device": src.device, "label": p["label"],
                                   "fs": p["fs"], "bits": p["bits"], "vfs": p["vfs"],
                                   "frame": p["frame"], "rc": p.get("rc"),
                                   "shift": p["shift"], "atten": p["atten"],
                                   "channels": p["channels"], "channel": src.channel,
                                   "total": src.total, "error": src.error})
                self.send(body.encode(), "application/json")
            else:
                self.send_error(404)

    return Handler


def main():
    ap = argparse.ArgumentParser(description="VR crank scope")
    ap.add_argument("--device", choices=sorted(PROFILES), default="mega144")
    ap.add_argument("--port", help="serial port, e.g. COM5 (default: auto-detect)")
    ap.add_argument("--sim", action="store_true", help="simulated signal, no hardware")
    ap.add_argument("--sim-reversed", action="store_true",
                    help="with --sim: simulate the VR sensor wires swapped")
    ap.add_argument("--dfu", action="store_true",
                    help="send the MEGA144 test firmware to its USB bootloader and exit")
    ap.add_argument("--http", type=int, default=8765, help="web page port")
    ap.add_argument("--ecu", action="store_true",
                    help="also read the ECU tooth logger through ts_shim (normal ECU firmware only)")
    ap.add_argument("--shim", default="http://127.0.0.1:29002", help="ts_shim HTTP address")
    args = ap.parse_args()

    if args.dfu:
        sys.exit(reboot_to_dfu(args.port or find_port("mega144")))

    if args.sim:
        src = SimSource(args.device, args.sim_reversed)
    else:
        src = SerialSource(args.device, args.port or find_port(args.device))
    ecu = EcuLog()
    if args.ecu and not args.sim:
        ecu = ShimLog(args.shim)
        atexit.register(ecu.stop)
    print("Source: %s (%s)" % (src.name, src.p["label"]))
    print("Scope:  http://localhost:%d" % args.http)
    try:
        ThreadingHTTPServer(("127.0.0.1", args.http), make_handler(src, ecu)).serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
