"""命令列連線測試：carelite-dmm-cli --port /dev/cu.usbmodemXXXX --addr 22"""

from __future__ import annotations

import argparse
import sys
import time

from .instrument import FUNC_BY_KEY, Agilent34401A, si_format
from .transport import PrologixLikeTransport, SimTransport, TransportError, list_serial_ports


def main() -> int:
    ap = argparse.ArgumentParser(description="34401A GPIB 連線測試")
    ap.add_argument("--port", help="串口（省略則自動挑 CareLite）")
    ap.add_argument("--addr", type=int, default=22, help="GPIB 位址（預設 22）")
    ap.add_argument("--adapter", choices=["carelite", "prologix"], default="carelite")
    ap.add_argument("--func", default="DCV", choices=list(FUNC_BY_KEY))
    ap.add_argument("-n", type=int, default=5, help="讀取次數")
    ap.add_argument("--online-check", action="store_true", help="先用 ++online 確認位址（部分韌體會卡死）")
    ap.add_argument("--sim", action="store_true", help="使用模擬器")
    ap.add_argument("--list", action="store_true", help="列出串口")
    a = ap.parse_args()

    if a.list:
        for dev, desc in list_serial_ports():
            print(f"{dev:40} {desc}")
        return 0

    if a.sim:
        t = SimTransport(a.addr)
    else:
        port = a.port or (list_serial_ports() or [(None, "")])[0][0]
        if not port:
            print("找不到串口", file=sys.stderr)
            return 1
        print(f"串口：{port}  位址：{a.addr}  轉接卡：{a.adapter}")
        t = PrologixLikeTransport(port, a.addr, a.adapter,
                                  check_online=a.online_check, log=print)
    try:
        t.open()
        dmm = Agilent34401A(t)
        print("IDN：", dmm.idn())
        dmm.configure(a.func, None, 10 if FUNC_BY_KEY[a.func].has_nplc else None)
        for i in range(a.n):
            t0 = time.monotonic()
            v = dmm.read()
            print(f"[{i + 1}] {v:+.8E}  ({si_format(v, dmm.func.unit)})  {time.monotonic() - t0:.2f}s")
        print("錯誤佇列：", dmm.error())
        t.go_local()
        return 0
    except (TransportError, ValueError) as e:
        print("失敗：", e, file=sys.stderr)
        return 2
    finally:
        t.close()


if __name__ == "__main__":
    sys.exit(main())
