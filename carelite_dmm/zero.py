"""歸零校正（零點偏移）的儲存與套用。

34401A 關機後不會保留 Null 值，因此把「表筆短路時的讀值」存到電腦上，
每次連線（GUI 或 MCP）自動載入，之後的讀值扣掉對應功能的偏移量。

儲存位置：
- macOS：~/Library/Application Support/carelite-dmm/zero_offsets.json
- Windows：%APPDATA%\\carelite-dmm\\zero_offsets.json
- Linux：~/.config/carelite-dmm/zero_offsets.json
可用環境變數 CARELITE_DMM_ZERO_FILE 指定其他路徑（自動測試用）。
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

# 可以做歸零的功能，以及「表筆短路時讀值應該小於多少」的防呆門檻
ZERO_LIMITS = {
    "OHM2": 5.0,     # Ω：超過代表表筆沒有短路
    "OHM4": 1.0,     # Ω
    "DCV": 0.01,     # V
    "DCI": 1e-4,     # A
}
ZERO_LABELS = {"OHM2": "電阻 2 線", "OHM4": "電阻 4 線", "DCV": "DC 電壓", "DCI": "DC 電流"}


def default_path() -> Path:
    env = os.environ.get("CARELITE_DMM_ZERO_FILE")
    if env:
        return Path(env)
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    elif sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home()))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "carelite-dmm" / "zero_offsets.json"


@dataclass
class ZeroEntry:
    offset: float          # 要扣掉的值（基本單位）
    std: float             # 擷取時的標準差
    n: int                 # 擷取筆數
    nplc: float
    captured: str          # ISO 時間
    instrument: str = ""   # *IDN?

    def describe(self, unit: str) -> str:
        from .instrument import si_format
        return f"{si_format(self.offset, unit, 4)}（±{si_format(self.std, unit, 2)}，{self.captured[:16].replace('T', ' ')}）"


class ZeroStore:
    def __init__(self, path: Path | None = None):
        self.path = path or default_path()
        self.enabled = True
        self.entries: dict[str, ZeroEntry] = {}
        self.load()

    def load(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return
        self.enabled = bool(data.get("enabled", True))
        for k, v in data.get("offsets", {}).items():
            if k in ZERO_LIMITS:
                try:
                    self.entries[k] = ZeroEntry(**v)
                except TypeError:
                    pass

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {"enabled": self.enabled, "offsets": {k: asdict(v) for k, v in self.entries.items()}}
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def offset(self, func: str) -> float:
        """目前功能要扣掉的偏移；未啟用或沒有資料時為 0。"""
        if not self.enabled:
            return 0.0
        e = self.entries.get(func)
        return e.offset if e else 0.0

    def capture(self, func: str, values: list[float], nplc: float, instrument: str = "") -> ZeroEntry:
        """以短路讀值建立歸零值；讀值異常（沒短路、超量程）時丟 ValueError。"""
        if func not in ZERO_LIMITS:
            raise ValueError(f"{func} 不支援歸零校正（只支援 {', '.join(ZERO_LIMITS)}）")
        good = [v for v in values if abs(v) < 9e37]
        if len(good) < max(2, len(values) // 2):
            raise ValueError("讀值大多超量程（OVLD），表筆可能沒有短路或沒接好。")
        mean = sum(good) / len(good)
        std = (sum((x - mean) ** 2 for x in good) / (len(good) - 1)) ** 0.5
        lim = ZERO_LIMITS[func]
        if abs(mean) > lim:
            from .instrument import FUNC_BY_KEY, si_format
            u = FUNC_BY_KEY[func].unit
            raise ValueError(f"短路讀值 {si_format(mean, u, 4)} 太大（應小於 {si_format(lim, u, 0)}），"
                             "表筆可能沒有短路，未儲存。")
        e = ZeroEntry(offset=mean, std=std, n=len(good), nplc=nplc,
                      captured=datetime.now().isoformat(timespec="seconds"), instrument=instrument)
        self.entries[func] = e
        self.save()
        return e

    def clear(self, func: str | None = None):
        if func:
            self.entries.pop(func, None)
        else:
            self.entries.clear()
        self.save()

    def set_enabled(self, on: bool):
        self.enabled = on
        self.save()
