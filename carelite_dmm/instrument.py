"""Agilent / HP 34401A 的 SCPI 驅動。"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from .transport import Transport

OVERLOAD = 9.0e37  # 34401A 超量程回傳 +9.90000000E+37


@dataclass(frozen=True)
class Function:
    key: str
    label: str
    conf: str              # CONF 指令
    unit: str              # 計算用單位
    vfd_unit: str          # VFD 顯示的單位字樣（34401A 風格）
    ranges: tuple          # 可選量程（空 = 只能自動）
    sense: str | None      # SENSe 子系統前綴（NPLC、量程用）
    has_nplc: bool = False
    has_autozero: bool = False


FUNCTIONS: list[Function] = [
    Function("DCV", "DC 電壓", "CONF:VOLT:DC", "V", "VDC", (0.1, 1, 10, 100, 1000), "VOLT:DC", True, True),
    Function("ACV", "AC 電壓", "CONF:VOLT:AC", "V", "VAC", (0.1, 1, 10, 100, 750), "VOLT:AC"),
    Function("OHM2", "電阻 2W", "CONF:RES", "Ω", "OHM", (100, 1e3, 1e4, 1e5, 1e6, 1e7, 1e8), "RES", True, True),
    Function("OHM4", "電阻 4W", "CONF:FRES", "Ω", "OHM", (100, 1e3, 1e4, 1e5, 1e6, 1e7, 1e8), "FRES", True, True),
    Function("DCI", "DC 電流", "CONF:CURR:DC", "A", "ADC", (0.01, 0.1, 1, 3), "CURR:DC", True, True),
    Function("ACI", "AC 電流", "CONF:CURR:AC", "A", "AAC", (1, 3), "CURR:AC"),
    Function("FREQ", "頻率", "CONF:FREQ", "Hz", "HZ", (), "FREQ"),
    Function("PER", "週期", "CONF:PER", "s", "SEC", (), "PER"),
    Function("CONT", "通斷", "CONF:CONT", "Ω", "OHM", (), None),
    Function("DIOD", "二極體", "CONF:DIOD", "V", "VDC", (), None),
]
FUNC_BY_KEY = {f.key: f for f in FUNCTIONS}
# CONF? 回報的功能名稱
CONF_TAG = {
    "DCV": "VOLT", "ACV": "VOLT:AC", "OHM2": "RES", "OHM4": "FRES", "DCI": "CURR",
    "ACI": "CURR:AC", "FREQ": "FREQ", "PER": "PER", "CONT": "CONT", "DIOD": "DIOD",
}
NPLC_CHOICES = (0.02, 0.2, 1, 10, 100)
# 34401A 面板的 4½/5½/6½ 位數對應的 NPLC（使用手冊 Table：Integration Time vs Resolution）
DIGITS_NPLC = {4: 0.02, 5: 1.0, 6: 10.0}
AC_FILTERS = (3, 20, 200)          # DET:BAND，Hz（慢 / 中 / 快）
APERTURES = (0.01, 0.1, 1.0)       # FREQ/PER 閘門時間，s
AUTOZERO = ("ON", "OFF", "ONCE")


@dataclass
class MeasSettings:
    func: str = "DCV"
    rng: float | None = None          # None = 自動量程
    nplc: float = 10.0
    autozero: str = "ON"
    hi_z: bool = False                # DCV 100mV/1V/10V 量程時使用 >10 GΩ 輸入阻抗
    ac_filter: int = 20
    aperture: float = 0.1
    trig_delay: float | None = None   # None = 自動延遲
    samples: int = 1                  # 每次 READ? 取樣數（電腦端平均成一點）
    display: bool = True

    def copy(self, **kw) -> "MeasSettings":
        return replace(self, **kw)

    @property
    def function(self) -> Function:
        return FUNC_BY_KEY[self.func]

    @property
    def digits(self) -> int:
        """依 NPLC 推算面板顯示位數（4/5/6 代表 4½/5½/6½）。"""
        f = self.function
        if f.key in ("ACV", "ACI"):
            return 6 if self.ac_filter <= 20 else 5
        if f.key in ("FREQ", "PER"):
            return {0.01: 4, 0.1: 5, 1.0: 6}.get(self.aperture, 5)
        if not f.has_nplc:
            return 5
        return 4 if self.nplc < 1 else 5 if self.nplc < 10 else 6

    def est_sample_time(self) -> float:
        """單一讀值大約需要的時間（秒），用來估算逾時。"""
        f = self.function
        if f.has_nplc:
            t = self.nplc / 50.0 * (2 if self.autozero == "ON" else 1) + 0.01
        elif f.key in ("ACV", "ACI"):
            t = {3: 1.7, 20: 0.15, 200: 0.03}[self.ac_filter]
        elif f.key in ("FREQ", "PER"):
            t = self.aperture + 0.05
        else:
            t = 0.05
        return t + (self.trig_delay or 0)


def format_range(f: Function, r: float) -> str:
    return si_format(r, f.unit, digits=3).replace(".000", "").replace(".00", "")


PREFIXES = [(1e9, "G"), (1e6, "M"), (1e3, "k"), (1, ""), (1e-3, "m"), (1e-6, "µ"), (1e-9, "n")]


def si_split(value: float) -> tuple[float, str]:
    a = abs(value)
    if a == 0:
        return 0.0, ""
    for scale, p in PREFIXES:
        if a >= scale * 0.9999995:
            return value / scale, p
    return value / 1e-9, "n"


def si_format(value: float, unit: str, digits: int = 6) -> str:
    """以工程前綴格式化數值，例如 0.0123 A → 12.30000 mA。"""
    if value != value:  # NaN
        return "---"
    if abs(value) >= OVERLOAD:
        return "OVLD"
    m, p = si_split(value)
    return f"{m:.{digits}f} {p}{unit}"


class Agilent34401A:
    def __init__(self, transport: Transport):
        self.t = transport
        self.s = MeasSettings()

    @property
    def func(self) -> Function:
        return self.s.function

    @property
    def read_timeout(self) -> float:
        return max(3.0, self.s.est_sample_time() * self.s.samples * 1.5 + 2.0)

    def idn(self) -> str:
        return self.t.query("*IDN?", 3.0)

    def reset(self) -> None:
        self.write_synced(["*RST", "*CLS"])
        self.s = MeasSettings()

    # ---- 設定 ----
    def configure(self, func_key: str, rng: float | None = None, nplc: float | None = None,
                  verify: bool = True) -> None:
        """相容舊介面：只改功能／量程／NPLC。"""
        self.apply(self.s.copy(func=func_key, rng=rng, nplc=nplc or self.s.nplc), verify=verify)

    def apply(self, s: MeasSettings, verify: bool = True) -> list[str]:
        """把整組設定寫進儀器，回傳實際送出的指令（供紀錄）。"""
        for _ in range(2):
            sent = self._send_settings(s)
            if not verify or self.current_function() == CONF_TAG[s.func]:
                self.s = s
                return sent
        raise ValueError(f"設定未生效：要求 {s.func}，儀器回報 {self.current_function()}")

    def _send_settings(self, s: MeasSettings) -> list[str]:
        f = s.function
        cmds: list[str] = []
        if f.ranges:
            cmds.append(f"{f.conf} {('%g' % s.rng) if s.rng else 'AUTO'}")
        else:
            cmds.append(f.conf)
        if f.has_nplc:
            cmds.append(f"{f.sense}:NPLC {s.nplc:g}")
        if f.has_autozero:
            cmds.append(f"ZERO:AUTO {s.autozero}")
        if f.key == "DCV":
            cmds.append(f"INP:IMP:AUTO {'ON' if s.hi_z else 'OFF'}")
        if f.key in ("ACV", "ACI"):
            cmds.append(f"DET:BAND {s.ac_filter}")
        if f.key in ("FREQ", "PER"):
            cmds.append(f"{f.sense}:APER {s.aperture:g}")
        cmds.append("TRIG:DEL:AUTO ON" if s.trig_delay is None else f"TRIG:DEL {s.trig_delay:g}")
        n = max(1, s.samples)
        cmds.append(f"SAMP:COUN {n}")
        # 多筆取樣時由儀器內建 AVERage 運算平均，只回傳一個值
        # （CareLite 回傳方向同樣只能處理 64 bytes，無法一次傳回多筆讀值）
        if n > 1:
            cmds += ["CALC:FUNC AVER", "CALC:STAT ON"]
        else:
            cmds.append("CALC:STAT OFF")
        cmds.append("DISP ON" if s.display else "DISP OFF")
        self.write_synced(cmds)
        return cmds

    def write_synced(self, cmds: list[str], max_line: int = 56) -> None:
        """把多個指令以 ;: 串成複合指令，每行結尾加 *OPC? 等儀器執行完畢。

        實測：逐行快速送出設定時，CareLite 偶爾會把指令重送給儀器（例如 CONF? 被執行兩次），
        導致 -410 Query INTERRUPTED。合併成少數幾行並以 *OPC? 同步可以避免。
        實測：CareLite 一次只處理一個 USB 封包（64 bytes），較長的行會被截斷，儀器收到
        不完整指令而報語法錯誤，剩下的半行又被轉接卡當成新指令，最後卡死。
        因此每行（含 ;*OPC? 與 CRLF）限制在 max_line 字元內。
        """
        lines: list[str] = []
        cur = ""
        for c in cmds:
            sep = ";" if c.startswith("*") else ";:"
            cand = f"{cur}{sep}{c}" if cur else c
            if len(cand) + len(";*OPC?") > max_line and cur:
                lines.append(cur)
                cur = c
            else:
                cur = cand
        if cur:
            lines.append(cur)
        for line in lines:
            resp = self.t.query(line + ";*OPC?", timeout=10.0)
            if resp.strip() != "1":
                raise ValueError(f"儀器同步失敗：送出 {line!r}，回應 {resp!r}")

    def current_function(self) -> str:
        """CONF? 回傳如 "VOLT +1.0E+01,+3.0E-05"，取出功能名稱。"""
        return self.t.query("CONF?", 3.0).strip().strip('"').split(" ")[0]

    def current_range(self) -> float | None:
        f = self.func
        if not f.sense or not f.ranges:
            return None
        try:
            return float(self.t.query(f"{f.sense}:RANG?", 2.0))
        except ValueError:
            return None

    # ---- 量測 ----
    # 多筆取樣：關閉再開啟 CALC 會清除統計暫存器，*WAI 等量測完成後才讀平均值
    AVG_QUERY = "CALC:STAT OFF;:CALC:STAT ON;:INIT;*WAI;:CALC:AVER:AVER?"

    def read_block(self) -> list[float]:
        """讀一個點。samples > 1 時回傳儀器端平均後的單一值。"""
        cmd = self.AVG_QUERY if self.s.samples > 1 else "READ?"
        raw = self.t.query(cmd, self.read_timeout)
        try:
            vals = [float(x) for x in raw.split(",") if x.strip()]
        except ValueError as e:
            raise ValueError(f"無法解析讀值：{raw!r}") from e
        if not vals:
            raise ValueError(f"沒有讀值：{raw!r}")
        return vals[:1]

    def read(self) -> float:
        vals = self.read_block()
        good = [v for v in vals if abs(v) < OVERLOAD]
        if not good:
            return vals[0]
        return sum(good) / len(good)

    def error(self) -> str:
        return self.t.query("SYST:ERR?", 2.0)

    def display_text(self, text: str) -> None:
        if text:
            self.t.write(f'DISP:TEXT "{text[:12]}"')
        else:
            self.t.write("DISP:TEXT:CLE")
