"""Agilent / HP 34401A 的 SCPI 驅動。"""

from __future__ import annotations

from dataclasses import dataclass

from .transport import Transport

OVERLOAD = 9.0e37  # 34401A 超量程回傳 +9.90000000E+37


@dataclass(frozen=True)
class Function:
    key: str
    label: str
    conf: str            # CONF 指令
    unit: str
    ranges: tuple        # 可選量程（空 = 只能自動）
    nplc_cmd: str | None  # 支援 NPLC 才有


FUNCTIONS: list[Function] = [
    Function("DCV", "DC 電壓", "CONF:VOLT:DC", "V", (0.1, 1, 10, 100, 1000), "VOLT:DC:NPLC"),
    Function("ACV", "AC 電壓", "CONF:VOLT:AC", "V", (0.1, 1, 10, 100, 750), None),
    Function("OHM2", "電阻 2W", "CONF:RES", "Ω", (100, 1e3, 1e4, 1e5, 1e6, 1e7, 1e8), "RES:NPLC"),
    Function("OHM4", "電阻 4W", "CONF:FRES", "Ω", (100, 1e3, 1e4, 1e5, 1e6, 1e7, 1e8), "FRES:NPLC"),
    Function("DCI", "DC 電流", "CONF:CURR:DC", "A", (0.01, 0.1, 1, 3), "CURR:DC:NPLC"),
    Function("ACI", "AC 電流", "CONF:CURR:AC", "A", (1, 3), None),
    Function("FREQ", "頻率", "CONF:FREQ", "Hz", (), None),
    Function("PER", "週期", "CONF:PER", "s", (), None),
    Function("CONT", "通斷", "CONF:CONT", "Ω", (), None),
    Function("DIOD", "二極體", "CONF:DIOD", "V", (), None),
]
FUNC_BY_KEY = {f.key: f for f in FUNCTIONS}
# CONF? 回報的功能名稱
CONF_TAG = {
    "DCV": "VOLT", "ACV": "VOLT:AC", "OHM2": "RES", "OHM4": "FRES", "DCI": "CURR",
    "ACI": "CURR:AC", "FREQ": "FREQ", "PER": "PER", "CONT": "CONT", "DIOD": "DIOD",
}
NPLC_CHOICES = (0.02, 0.2, 1, 10, 100)


def format_range(f: Function, r: float) -> str:
    return si_format(r, f.unit, digits=3).replace(".000", "").replace(".00", "")


def si_format(value: float, unit: str, digits: int = 6) -> str:
    """以工程前綴格式化數值，例如 0.0123 A → 12.30000 mA。"""
    if value != value:  # NaN
        return "---"
    if abs(value) >= OVERLOAD:
        return "OVLD"
    prefixes = [(1e9, "G"), (1e6, "M"), (1e3, "k"), (1, ""), (1e-3, "m"), (1e-6, "µ"), (1e-9, "n")]
    a = abs(value)
    for scale, p in prefixes:
        if a >= scale:
            break
    else:
        scale, p = 1e-9, "n"
    if a == 0:
        scale, p = 1, ""
    return f"{value / scale:.{digits}f} {p}{unit}"


class Agilent34401A:
    def __init__(self, transport: Transport):
        self.t = transport
        self.func: Function = FUNC_BY_KEY["DCV"]
        self.nplc: float | None = 10.0

    @property
    def read_timeout(self) -> float:
        # 100 NPLC @50Hz = 2 s，自動歸零時加倍，再留餘裕
        n = self.nplc if (self.func.nplc_cmd and self.nplc) else 10
        return max(3.0, n / 50.0 * 2.5 + 1.5)

    def idn(self) -> str:
        return self.t.query("*IDN?", 3.0)

    def reset(self) -> None:
        self.t.write("*RST")
        self.t.write("*CLS")

    def remote(self) -> None:
        self.t.write("SYST:REM")

    def configure(self, func_key: str, rng: float | None = None, nplc: float | None = None,
                  verify: bool = True) -> None:
        """設定功能／量程／NPLC，並以 CONF? 回讀確認（不符則重送一次）。"""
        for attempt in range(2):
            self._send_conf(func_key, rng, nplc)
            if not verify:
                return
            got = self.current_function()
            if got == CONF_TAG[func_key]:
                return
        raise ValueError(f"設定未生效：要求 {func_key}，儀器回報 {got}")

    def current_function(self) -> str:
        """CONF? 回傳如 "VOLT +1.0E+01,+3.0E-05"，取出功能名稱。"""
        return self.t.query("CONF?", 3.0).strip().strip('"').split(" ")[0]

    def _send_conf(self, func_key: str, rng: float | None, nplc: float | None) -> None:
        f = FUNC_BY_KEY[func_key]
        if f.ranges:
            self.t.write(f"{f.conf} {('%g' % rng) if rng else 'AUTO'}")
        else:
            self.t.write(f.conf)
        if f.nplc_cmd and nplc:
            self.t.write(f"{f.nplc_cmd} {nplc:g}")
        self.func = f
        self.nplc = nplc

    def read(self) -> float:
        raw = self.t.query("READ?", self.read_timeout)
        try:
            return float(raw.split(",")[0])
        except ValueError as e:
            raise ValueError(f"無法解析讀值：{raw!r}") from e

    def error(self) -> str:
        return self.t.query("SYST:ERR?", 2.0)

    def display_text(self, text: str) -> None:
        if text:
            self.t.write(f'DISP:TEXT "{text[:12]}"')
        else:
            self.t.write("DISP:TEXT:CLE")
