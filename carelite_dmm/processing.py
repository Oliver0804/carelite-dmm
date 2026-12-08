"""電腦端訊號處理：離群值剔除、數位濾波、面板數學（Null / dB / dBm）與統計。

處理順序：原始讀值 → 離群值剔除 → 平滑濾波 → 數學運算 → 顯示值
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass

FILTER_MODES = {
    "none": "關閉",
    "moving": "移動平均",
    "median": "移動中位數",
    "ema": "指數平均 (EMA)",
}


@dataclass
class FilterSettings:
    mode: str = "none"
    window: int = 10          # 移動平均／中位數的視窗長度
    ema_tau: float = 5.0      # EMA 時間常數（以筆數計），alpha = 1/tau
    outlier: bool = False     # Hampel 離群值剔除
    outlier_k: float = 4.0    # 門檻：k × MAD 估計的標準差
    reset_step: float = 0.0   # 讀值跳動超過此比例（如 0.05 = 5%）時重置濾波器，0 = 不重置


class SoftFilter:
    def __init__(self, cfg: FilterSettings | None = None):
        self.cfg = cfg or FilterSettings()
        self.reset()

    def reset(self):
        n = max(3, self.cfg.window, 15)
        self.buf: deque[float] = deque(maxlen=max(2, self.cfg.window))
        self.hist: deque[float] = deque(maxlen=n)   # 離群值判斷用
        self.ema: float | None = None
        self.rejected = 0

    def configure(self, cfg: FilterSettings):
        self.cfg = cfg
        self.reset()

    def process(self, v: float) -> tuple[float, bool]:
        """回傳 (濾波後值, 是否被判定為離群值)。NaN 原樣通過。"""
        if v != v:
            return v, False
        c = self.cfg
        outlier = False

        # 大幅跳動（例如換接待測物）時重置，避免濾波拖尾
        if c.reset_step > 0 and self.hist:
            ref = self.hist[-1]
            if ref and abs(v - ref) / abs(ref) > c.reset_step:
                self.reset()

        if c.outlier and len(self.hist) >= 5:
            srt = sorted(self.hist)
            med = srt[len(srt) // 2]
            mad = sorted(abs(x - med) for x in srt)[len(srt) // 2]
            sigma = 1.4826 * mad
            if sigma > 0 and abs(v - med) > c.outlier_k * sigma:
                outlier = True
                self.rejected += 1
        self.hist.append(v)
        if outlier:
            # 以濾波器目前的輸出取代，離群值不進入平滑濾波
            prev = self._current()
            return (prev if prev is not None else v), True

        if c.mode == "moving":
            self.buf.append(v)
            return sum(self.buf) / len(self.buf), False
        if c.mode == "median":
            self.buf.append(v)
            s = sorted(self.buf)
            n = len(s)
            return (s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2), False
        if c.mode == "ema":
            a = 1.0 / max(1.0, c.ema_tau)
            self.ema = v if self.ema is None else self.ema + a * (v - self.ema)
            return self.ema, False
        self.buf.append(v)
        return v, False

    def _current(self) -> float | None:
        c = self.cfg
        if c.mode == "ema":
            return self.ema
        if not self.buf:
            return None
        if c.mode == "median":
            s = sorted(self.buf)
            return s[len(s) // 2]
        if c.mode == "moving":
            return sum(self.buf) / len(self.buf)
        return self.buf[-1]

    @property
    def settled(self) -> bool:
        c = self.cfg
        if c.mode in ("moving", "median"):
            return len(self.buf) >= c.window
        if c.mode == "ema":
            return self.ema is not None and len(self.hist) >= 3 * c.ema_tau
        return True


# ---------------------------------------------------------------- 面板數學
MATH_MODES = ("off", "null", "db", "dbm", "minmax")


@dataclass
class MathState:
    mode: str = "off"
    null_offset: float | None = None   # None = 等下一筆讀值作為零點
    db_ref: float | None = None        # dB 參考電壓（None = 取下一筆）
    dbm_ref_ohm: float = 600.0         # dBm 參考阻抗


def apply_math(m: MathState, v: float) -> tuple[float, str | None]:
    """回傳 (運算後值, 單位覆寫)。單位覆寫 None 表示沿用原單位。"""
    if v != v:
        return v, None
    if m.mode == "null":
        if m.null_offset is None:
            m.null_offset = v
        return v - m.null_offset, None
    if m.mode == "db":
        if m.db_ref is None:
            m.db_ref = v if v else 1.0
        if v == 0 or m.db_ref == 0:
            return float("nan"), "dB"
        return 20 * math.log10(abs(v / m.db_ref)), "dB"
    if m.mode == "dbm":
        p = v * v / m.dbm_ref_ohm
        return (10 * math.log10(p / 1e-3) if p > 0 else float("nan")), "dBm"
    return v, None


# ---------------------------------------------------------------- 統計
class RunningStats:
    """Welford 線上演算法，O(1) 更新。"""

    def __init__(self):
        self.reset()

    def reset(self):
        self.n = 0
        self.mean = 0.0
        self.m2 = 0.0
        self.min = math.inf
        self.max = -math.inf

    def add(self, x: float):
        if x != x or math.isinf(x):
            return
        self.n += 1
        d = x - self.mean
        self.mean += d / self.n
        self.m2 += d * (x - self.mean)
        self.min = min(self.min, x)
        self.max = max(self.max, x)

    @property
    def std(self) -> float:
        return math.sqrt(self.m2 / (self.n - 1)) if self.n > 1 else 0.0

    @property
    def ppm(self) -> float | None:
        return self.std / abs(self.mean) * 1e6 if self.n > 1 and self.mean else None
