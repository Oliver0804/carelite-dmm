"""逐步檢測 CareLite 與 34401A：每步後用 ++mode 確認轉接卡沒卡死。
依原廠「CARE Command Order Note」：字串指令一律以 \\r\\n 結尾。
用法：uv run python tools_stepcheck.py [port] [addr]"""
import sys, time, serial
from serial.tools import list_ports

port = sys.argv[1] if len(sys.argv) > 1 else next(
    p.device for p in list_ports.comports() if "Care" in (p.product or ""))
addr = int(sys.argv[2]) if len(sys.argv) > 2 else 22
s = serial.Serial(port, 115200, timeout=1); time.sleep(0.3); s.reset_input_buffer()

def tx(c, wait):
    s.reset_input_buffer(); s.write((c + "\r\n").encode()); s.flush()
    d = b""; t0 = time.time()
    while time.time() - t0 < wait:
        n = s.in_waiting
        if n: d += s.read(n)
        time.sleep(0.02)
    return d

def alive():
    return b"mode" in tx("++mode", 0.8)

steps = [("CARE?", 0.8), ("CARE_AUTO:0", 0.8), (f"CARE_ADDR:{addr}", 0.8),
         ("*IDN?", 1.0), ("CARE_READ", 4.0)]
print("port", port, "addr", addr)
print("0. 轉接卡活著?", alive())
for i, (c, w) in enumerate(steps, 1):
    r = tx(c, w)
    ok = alive()
    print(f"{i}. {c!r:16} 回應={r!r}  之後轉接卡活著={ok}")
    if not ok:
        print("→ 這一步讓轉接卡卡死，請拔插 USB"); break
s.close()
