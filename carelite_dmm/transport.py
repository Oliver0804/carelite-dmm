"""USB-GPIB 轉接卡的傳輸層。

支援：
- CareLite / MeterCare Lite（STM32F401，類 Prologix 的 ++ 指令集，韌體 1.90）
- 標準 Prologix / AR488 相容轉接卡
- 模擬器（無硬體時開發與展示用）

CareLite 韌體需注意（見 OpenhimerLab/CareLite-GPIB FW/Src/parser.c）：
- ``++ver`` / ``++help`` 被註解掉，不會回應
- ``++eos`` 只接受 0/1
- ``++read`` 不吃參數（Prologix 的 ``++read eoi`` 照樣可用，參數被忽略）
- 實測（使用者手上的卡）：``++online``、``++info``、``CARE?`` 不回應且可能讓韌體卡死；
  對無回應的 GPIB 位址寫入也可能卡死。卡死後連 ``++mode`` 都不回，只能拔插 USB
"""

from __future__ import annotations

import math
import random
import threading
import time
from abc import ABC, abstractmethod

import serial
from serial.tools import list_ports


class TransportError(Exception):
    pass


def list_serial_ports() -> list[tuple[str, str]]:
    """回傳 [(device, 描述)]，CareLite 排最前面。"""
    ports = []
    for p in list_ports.comports():
        parts: list[str] = []
        for x in (p.manufacturer, p.product, p.description):
            if x and x != "n/a" and x != p.device and not any(x in y for y in parts):
                parts = [y for y in parts if y not in x] + [x]
        desc = " / ".join(parts)
        ports.append((p.device, desc or p.device))
    # macOS 會同時出現 /dev/cu.* 與 /dev/tty.*，只留 cu.*
    ports = [p for p in ports if not p[0].startswith("/dev/tty.")]
    ports.sort(key=lambda p: (0 if "care" in p[1].lower() else 1 if "usbmodem" in p[0] or "USB" in p[1] else 2, p[0]))
    return ports


class Transport(ABC):
    """以 SCPI 字串為單位的傳輸介面。所有方法須在同一條 worker 執行緒呼叫。"""

    name = "base"

    @abstractmethod
    def open(self) -> None: ...

    @abstractmethod
    def close(self) -> None: ...

    @abstractmethod
    def write(self, cmd: str) -> None: ...

    @abstractmethod
    def query(self, cmd: str, timeout: float = 3.0) -> str: ...

    def adapter_command(self, cmd: str, timeout: float = 1.0) -> str:
        """直接送轉接卡指令（++xxx），回傳原始回應。"""
        raise TransportError("此傳輸方式不支援轉接卡指令")

    def go_local(self) -> None:
        pass

    def clear_device(self) -> None:
        pass


MAX_LINE = 60  # CareLite 實測：超過一個 USB 封包（64 bytes，含 CRLF）的行會被截斷


class PrologixLikeTransport(Transport):
    """CareLite 與 Prologix/AR488 共用的實作，差異由 flavor 決定。"""

    def __init__(self, port: str, address: int, flavor: str = "carelite",
                 baud: int = 115200, check_online: bool = False, log=None):
        self.port = port
        self.address = address
        self.flavor = flavor  # "carelite" | "prologix"
        self.baud = baud
        self.check_online = check_online
        self.ser: serial.Serial | None = None
        self.log = log or (lambda msg: None)
        self.name = "CareLite" if flavor == "carelite" else "Prologix/AR488"

    # ---- 低階 ----
    def _send(self, line: str) -> None:
        if not self.ser:
            raise TransportError("尚未連線")
        if self.flavor == "carelite" and len(line) > MAX_LINE:
            raise TransportError(f"指令過長（{len(line)} 字元，上限 {MAX_LINE}），"
                                 f"CareLite 會截斷並可能卡死：{line[:40]}…")
        self.ser.write((line + "\r\n").encode("ascii", errors="replace"))
        self.ser.flush()

    def _readline(self, timeout: float, continue_cmd: str | None = None) -> str:
        """讀到 LF 為止。

        實測 CareLite 在儀器忙碌時（例如剛套用 100 NPLC 設定），偶爾只讀到半個回應
        就結束 ++read，剩下的位元組留在儀器輸出緩衝區；若不讀完，下一個指令會造成
        -410 Query INTERRUPTED。因此收到不完整的回應且靜默一段時間後，
        再送一次 continue_cmd（++read）把剩下的部分讀回來。
        """
        assert self.ser
        buf = bytearray()
        deadline = time.monotonic() + timeout
        last_rx = time.monotonic()
        retries = 0
        while time.monotonic() < deadline:
            n = self.ser.in_waiting
            if n:
                buf += self.ser.read(n)
                last_rx = time.monotonic()
                if buf.endswith(b"\n"):
                    return buf.decode(errors="replace").strip()
            elif buf and continue_cmd and retries < 5 and time.monotonic() - last_rx > 0.3:
                retries += 1
                self.log(f"回應不完整（{bytes(buf)!r}），續讀第 {retries} 次")
                self._send(continue_cmd)
                last_rx = time.monotonic()
            else:
                time.sleep(0.005)
        if not buf:
            raise TransportError(f"讀取逾時（{timeout:.1f}s 無回應）")
        raise TransportError(f"回應不完整（可能超過轉接卡 64 bytes 上限）：{bytes(buf)!r}")

    def _drain(self, settle: float = 0.15) -> str:
        assert self.ser
        time.sleep(settle)
        data = bytearray()
        while self.ser.in_waiting:
            data += self.ser.read(self.ser.in_waiting)
            time.sleep(0.02)
        return data.decode(errors="replace")

    # ---- Transport ----
    def open(self) -> None:
        try:
            # 獨佔開啟：GUI 與 MCP 伺服器不能同時使用同一個轉接卡（Windows 串口本來就是獨佔）
            self.ser = serial.Serial(self.port, self.baud, timeout=0.2, write_timeout=2, exclusive=True)
        except (serial.SerialException, OSError, ValueError) as e:
            busy = any(k in str(e).lower() for k in ("busy", "resource temporarily", "access is denied",
                                                    "permission", "locked", "errno 35", "errno 16"))
            if busy:
                raise TransportError(f"{self.port} 正被其他程式使用（例如 GUI 或 MCP 伺服器），"
                                     "請先在那邊中斷連線。") from e
            raise TransportError(f"無法開啟 {self.port}：{e}") from e
        time.sleep(0.2)
        self.ser.reset_input_buffer()

        # 先確認轉接卡本身活著
        if self.flavor == "carelite":
            resp = self.adapter_command("++mode", 1.0)
            if "mode" not in resp:
                self.close()
                raise TransportError(
                    "轉接卡沒有回應 ++mode。若之前曾對無裝置的位址下指令，"
                    "韌體可能已卡死，請拔插 USB 後重試。")
        else:
            resp = self.adapter_command("++ver", 1.0)
            if not resp:
                self.close()
                raise TransportError("轉接卡沒有回應 ++ver，請確認是 Prologix/AR488 相容裝置")
        self.log(f"轉接卡回應：{resp.strip()}")

        cmds = ["++mode 1", f"++addr {self.address}", "++auto 0", "++eoi 1"]
        if self.flavor == "carelite":
            # ++eos 的 0/1 意義在 CareLite 韌體中未文件化，維持預設不動
            cmds += ["++read_tmo_ms 9999"]
        else:
            cmds += ["++eos 2", "++read_tmo_ms 3000"]
        for c in cmds:
            self._send(c)
            time.sleep(0.05)
        self._drain(0.3)

        if self.check_online and self.flavor == "carelite":
            resp = self.adapter_command(f"++online {self.address}", 3.0)
            self.log(f"位址檢查：{resp.strip() or '(無回應)'}")
            if "online:1" not in resp.replace(" ", ""):
                self.close()
                raise TransportError(
                    f"GPIB 位址 {self.address} 沒有裝置回應。請確認 34401A 已開機、"
                    "I/O 介面設為 HP-IB/488、位址設定正確（出廠為 22）。")

    def close(self) -> None:
        if self.ser:
            try:
                self.ser.close()
            finally:
                self.ser = None

    def write(self, cmd: str) -> None:
        if cmd.startswith("++"):
            raise TransportError("轉接卡指令請用 adapter_command()")
        self._send(cmd)
        # 實測：多行在同一個 USB 封包送達時，CareLite 偶爾會漏掉其中一行
        time.sleep(0.03)

    def query(self, cmd: str, timeout: float = 3.0) -> str:
        assert self.ser
        self.ser.reset_input_buffer()
        self._send(cmd)
        self._send("++read eoi")
        # 註：實測 CareLite 回應超過 64 bytes 時，後段資料會遺失，再送 ++read 也讀不回來，
        # 所以不做續讀；呼叫端必須確保每個查詢的回應夠短（見 Agilent34401A.read_block）
        return self._readline(timeout)

    def adapter_command(self, cmd: str, timeout: float = 1.0) -> str:
        assert self.ser
        self.ser.reset_input_buffer()
        self._send(cmd)
        deadline = time.monotonic() + timeout
        data = bytearray()
        quiet_since = None
        while time.monotonic() < deadline:
            n = self.ser.in_waiting
            if n:
                data += self.ser.read(n)
                quiet_since = time.monotonic()
            elif quiet_since and time.monotonic() - quiet_since > 0.25:
                break
            time.sleep(0.01)
        return data.decode(errors="replace")

    def go_local(self) -> None:
        if self.ser:
            self._send("++loc")
            time.sleep(0.05)

    def clear_device(self) -> None:
        if self.ser:
            self._send("++clr")
            time.sleep(0.1)


class SimTransport(Transport):
    """模擬一台 34401A，讓 GUI 在沒有硬體時也能操作。"""

    name = "Simulator"

    def __init__(self, address: int = 22, log=None):
        self.address = address
        self.func = "VOLT"
        self.nplc = 10.0
        self.samples = 1
        self.t0 = time.monotonic()
        self.lock = threading.Lock()
        self.errors: list[str] = []

    def open(self) -> None:
        self.t0 = time.monotonic()

    def close(self) -> None:
        pass

    def write(self, cmd: str) -> None:
        for part in cmd.split(";"):
            p = part.strip().upper().lstrip(":")
            if p.startswith("CONF:"):
                self.func = p[5:].split()[0]
            elif "NPLC" in p and " " in p:
                try:
                    self.nplc = float(p.split()[-1])
                except ValueError:
                    pass
            elif p.startswith("SAMP:COUN"):
                try:
                    self.samples = max(1, int(float(p.split()[-1])))
                except ValueError:
                    pass
            elif p == "*RST":
                self.func, self.nplc, self.samples = "VOLT", 10.0, 1

    def _value(self) -> float:
        t = time.monotonic() - self.t0
        noise = random.gauss(0, 1) / math.sqrt(max(self.nplc, 0.02))
        base = {
            "VOLT": 5.0 + 0.002 * math.sin(t / 7) + 20e-6 * noise,
            "VOLT:DC": 5.0 + 0.002 * math.sin(t / 7) + 20e-6 * noise,
            "VOLT:AC": 0.70711 + 50e-6 * noise,
            "RES": 1000.12 + 0.01 * math.sin(t / 11) + 2e-3 * noise,
            "FRES": 99.987 + 5e-4 * noise,
            "CURR": 0.0123 + 1e-6 * noise,
            "CURR:DC": 0.0123 + 1e-6 * noise,
            "CURR:AC": 0.25 + 2e-5 * noise,
            "FREQ": 1000.003 + 0.002 * noise,
            "PER": 1 / 1000.003,
            "CONT": 0.35 + 0.01 * noise,
            "DIOD": 0.6213 + 1e-4 * noise,
        }
        return base.get(self.func, 1.0)

    def query(self, cmd: str, timeout: float = 3.0) -> str:
        self.write(cmd)
        c = cmd.strip().upper()
        if c == "*IDN?":
            return "HEWLETT-PACKARD,34401A,0,11-5-2 (SIMULATED)"
        if c.endswith("*OPC?"):
            return "1"
        if c.endswith("CALC:AVER:AVER?"):
            time.sleep(min(self.nplc / 60.0 * self.samples, 2.0) + 0.01)
            vals = [self._value() for _ in range(self.samples)]
            return f"{sum(vals) / len(vals):+.8E}"
        if c in ("READ?", "MEAS?", "FETC?"):
            time.sleep(min(self.nplc / 60.0 * self.samples, 2.0) + 0.01)
            return ",".join(f"{self._value():+.8E}" for _ in range(self.samples))
        if c.startswith("SYST:ERR"):
            return self.errors.pop(0) if self.errors else '+0,"No error"'
        if c == "CONF?":
            tag = self.func[:-3] if self.func.endswith(":DC") else self.func
            return f'"{tag} +1.000000E+01,+3.000000E-06"'
        return "0"

    def adapter_command(self, cmd: str, timeout: float = 1.0) -> str:
        if cmd.startswith("++addr"):
            return f"++addr {self.address}\r\n"
        if cmd.startswith("++mode"):
            return "++mode 1\r\n"
        return ""
