"""34401A 數據擷取 GUI（PySide6 + pyqtgraph，Windows / macOS / Linux 通用）。

所有串口 I/O 在獨立 worker 執行緒中進行，GUI 不會因 GPIB 讀取而卡住。
"""

from __future__ import annotations

import csv
import math
import os
import queue
import sys
import threading
import time
from datetime import datetime

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QObject, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QFrame,
    QGridLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMessageBox,
    QPlainTextEdit, QPushButton, QScrollArea, QSpinBox, QSplitter, QTabWidget, QVBoxLayout,
    QWidget,
)

from .frontpanel import FrontPanel
from .helpui import AZ_HINT, FUNCTION_HINTS, IMP_HINT, NPLC_HINT, SAMPLES_HINT, HelpDialog, Section, hint
from .instrument import (
    AC_FILTERS, APERTURES, AUTOZERO, DIGITS_NPLC, FUNC_BY_KEY, FUNCTIONS, NPLC_CHOICES, OVERLOAD,
    Agilent34401A, MeasSettings, format_range, si_format, si_split,
)
from .processing import FILTER_MODES, FilterSettings, MathState, RunningStats, SoftFilter, apply_math
from .zero import ZERO_LABELS, ZERO_LIMITS, ZeroStore
from .transport import PrologixLikeTransport, SimTransport, Transport, TransportError, list_serial_ports

ADAPTER_READ_LIMIT_S = 9.0  # CareLite ++read_tmo_ms 上限 9999 ms


# --------------------------------------------------------------------------- worker
class Bridge(QObject):
    log = Signal(str)
    connected = Signal(str)             # IDN
    disconnected = Signal()
    sample = Signal(float, float, int)  # (unix time, value, 區塊取樣數)
    applied = Signal(object, str)       # (MeasSettings, 儀器錯誤佇列)
    reply = Signal(str)
    acq_state = Signal(bool)
    error = Signal(str)
    message = Signal(str)               # 顯示在 VFD 的短訊息
    zero_values = Signal(str, object, float)  # (功能, 短路讀值, NPLC)


class DeviceWorker:
    """單一執行緒處理所有裝置 I/O。GUI 透過 submit() 丟工作進來。"""

    def __init__(self, bridge: Bridge):
        self.b = bridge
        self.q: queue.Queue = queue.Queue()
        self.transport: Transport | None = None
        self.dmm: Agilent34401A | None = None
        self.acquiring = False
        self.interval = 0.5
        self.max_samples = 0
        self.count = 0
        self._next_t = 0.0
        self._stop = False
        self._fail_streak = 0
        self.th = threading.Thread(target=self._run, daemon=True)
        self.th.start()

    def submit(self, fn, *args):
        self.q.put((fn, args))

    def shutdown(self):
        self._stop = True
        self.submit(self._disconnect)
        self.th.join(timeout=3)

    def _run(self):
        while not self._stop:
            try:
                fn, args = self.q.get(timeout=0.02)
            except queue.Empty:
                fn = None
            if fn:
                try:
                    fn(*args)
                except Exception as e:  # noqa: BLE001
                    self.b.error.emit(f"{type(e).__name__}: {e}")
                continue
            if self.acquiring and self.dmm and time.monotonic() >= self._next_t:
                self._acquire_one()

    def _acquire_one(self):
        now = time.monotonic()
        self._next_t = max(self._next_t + self.interval, now)
        try:
            vals = self.dmm.read_block()
            self._fail_streak = 0
        except Exception as e:  # noqa: BLE001
            self._fail_streak += 1
            self.b.log.emit(f"讀取失敗：{e}")
            if self._fail_streak >= 3:
                self.b.error.emit("連續 3 次讀取失敗，已停止擷取。")
                self._set_acq(False)
            return
        self._emit_block(vals)
        self.count += 1
        if self.max_samples and self.count >= self.max_samples:
            self._set_acq(False)
            self.b.log.emit(f"已達設定筆數 {self.max_samples}，停止擷取。")

    def _emit_block(self, vals: list[float]):
        good = [v for v in vals if abs(v) < OVERLOAD]
        v = sum(good) / len(good) if good else (vals[0] if vals else math.nan)
        self.b.sample.emit(time.time(), v, self.dmm.s.samples if self.dmm else len(vals))

    def _set_acq(self, on: bool):
        self.acquiring = on
        if on:
            self.count = 0
            self._fail_streak = 0
            self._next_t = time.monotonic()
        self.b.acq_state.emit(on)

    # ---- jobs ----
    def connect(self, kind: str, port: str, addr: int, check_online: bool):
        self._disconnect(silent=True)
        if kind == "sim":
            t: Transport = SimTransport(addr)
        else:
            t = PrologixLikeTransport(port, addr, kind, check_online=check_online, log=self.b.log.emit)
        self.b.log.emit(f"連線中：{t.name} {port if kind != 'sim' else ''} 位址 {addr}")
        try:
            t.open()
            dmm = Agilent34401A(t)
            idn = dmm.idn()
            if not idn:
                raise TransportError("*IDN? 沒有回應")
            t.write("*CLS")
        except Exception:
            t.close()
            raise
        self.transport, self.dmm = t, dmm
        self.b.connected.emit(idn)

    def _disconnect(self, silent: bool = False):
        if self.acquiring:
            self._set_acq(False)
        if self.transport:
            try:
                self.transport.write("DISP ON")
                self.transport.go_local()
            except Exception:  # noqa: BLE001
                pass
            self.transport.close()
            self.transport = self.dmm = None
            if not silent:
                self.b.disconnected.emit()

    def disconnect(self):
        self._disconnect()

    def apply(self, s: MeasSettings):
        self._need()
        cmds = self.dmm.apply(s)
        err = self.dmm.error()
        self.b.log.emit("設定 → " + "; ".join(cmds))
        self.b.applied.emit(s, err)

    def single(self):
        self._need()
        self._emit_block(self.dmm.read_block())

    def start(self, interval: float, max_samples: int):
        self._need()
        self.interval, self.max_samples = interval, max_samples
        self._set_acq(True)

    def stop(self):
        self._set_acq(False)

    def capture_zero(self, n: int):
        self._need()
        f = self.dmm.func.key
        vals = [self.dmm.read_block()[0] for _ in range(n)]
        self.b.zero_values.emit(f, vals, self.dmm.s.nplc)

    def read_errors(self):
        self._need()
        errs = []
        for _ in range(20):
            e = self.dmm.error()
            if not e or e.startswith("+0"):
                break
            errs.append(e)
        for e in errs:
            self.b.log.emit(f"儀器錯誤：{e}")
        self.b.message.emit(("ERR " + errs[0].split(",")[0].lstrip("+")) if errs else "NO ERRORS")
        self.b.applied.emit(self.dmm.s, '+0,"No error"')

    def scpi(self, cmd: str):
        self._need()
        cmd = cmd.strip()
        if cmd.startswith("++"):
            self.b.reply.emit(f"<< {self.transport.adapter_command(cmd, 2.0).strip() or '(無回應)'}")
        elif cmd.endswith("?"):
            self.b.reply.emit(f"<< {self.transport.query(cmd, 5.0)}")
        else:
            self.transport.write(cmd)
            self.b.reply.emit("<< (已送出)")

    def reset(self):
        self._need()
        self.dmm.reset()
        self.b.log.emit("已送出 *RST / *CLS")

    def _need(self):
        if not self.dmm:
            raise TransportError("尚未連線")


# --------------------------------------------------------------------------- VFD 格式化
VFD_PREFIX: dict[str, str] = {}


def guess_range(f, v: float) -> float | None:
    """以讀值推估自動量程目前所在的量程（34401A 有 20% 超量程）。"""
    if not f.ranges:
        return None
    if v != v or abs(v) >= OVERLOAD:
        return f.ranges[-1]
    for r in f.ranges:
        if abs(v) <= r * 1.2:
            return r
    return f.ranges[-1]


def vfd_format(v: float, s: MeasSettings, unit_override: str | None = None,
               force_range: float | None = None) -> tuple[str, str]:
    """模擬 34401A 顯示格式：依量程固定小數位，例如 100 mV 量程 6½ 位 → +004.1700 mVDC。"""
    f = s.function
    if unit_override:  # dB / dBm
        if v != v:
            return "-----", unit_override
        return f"{v:+.3f}", unit_override
    if v != v:
        return "-----", f.vfd_unit
    total = s.digits + 1
    r = force_range or s.rng or guess_range(f, v)
    if abs(v) >= OVERLOAD:
        if r:
            _, p = si_split(r)
            return "OVLD", VFD_PREFIX.get(p, p) + f.vfd_unit
        return "OVLD", f.vfd_unit
    if r:
        m, p = si_split(r)
        if f.unit == "V" and p == "k":  # 1000 V 量程顯示為 VDC
            m, p = r, ""
        scale = r / m
        intd = len(str(int(round(m))))
    else:
        m, p = si_split(v)
        scale = (v / m) if m else 1.0
        intd = max(1, len(str(int(abs(m)))))
    dec = max(0, total - intd)
    width = 1 + intd + (1 + dec if dec else 0)
    return f"{v / scale:+0{width}.{dec}f}", VFD_PREFIX.get(p, p) + f.vfd_unit


# --------------------------------------------------------------------------- 主視窗
def _form_label(text: str) -> QLabel:
    lb = QLabel(text)
    lb.setStyleSheet("color:#9aa3ad;")
    return lb


def _note(text: str) -> QLabel:
    lb = QLabel(text)
    lb.setWordWrap(True)
    lb.setStyleSheet("color:#8b949e; font-size:11px;")
    return lb


class StatTile(QFrame):
    def __init__(self, title: str):
        super().__init__()
        self.setObjectName("StatTile")
        v = QVBoxLayout(self)
        v.setContentsMargins(10, 6, 10, 6)
        v.setSpacing(0)
        t = QLabel(title); t.setStyleSheet("color:#7d8590; font-size:11px; background:transparent;")
        self.val = QLabel("—")
        self.val.setStyleSheet("color:#e4e7eb; font-size:15px; font-weight:600; background:transparent;"
                               "font-family: Menlo, Consolas, monospace;")
        self.val.setTextInteractionFlags(Qt.TextSelectableByMouse)
        v.addWidget(t); v.addWidget(self.val)

    def set(self, text: str):
        self.val.setText(text)


VIEWS = ["", "MIN", "MAX", "AVG", "SDEV", "N"]


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("CareLite DMM — 34401A Remote Panel")
        self.resize(1360, 920)
        # 自動測試用 CARELITE_DMM_PROFILE 指定獨立設定檔，避免覆寫使用者的偏好設定
        self.settings = QSettings("bashcat", os.environ.get("CARELITE_DMM_PROFILE", "carelite-dmm"))

        self.bridge = Bridge()
        self.worker = DeviceWorker(self.bridge)
        self.connected = False
        self.acquiring = False

        self.ms = MeasSettings()          # 使用者要求的儀器設定
        self.active_ms = MeasSettings()   # 儀器已套用的設定
        self.fs = FilterSettings()
        self.filter = SoftFilter(self.fs)
        self.math = MathState()
        self.zeros = ZeroStore()
        self.stats = RunningStats()
        self.view = 0
        self.last_raw = math.nan
        self.last_disp = math.nan
        self.unit_override: str | None = None

        self.t: list[float] = []
        self.raw: list[float] = []
        self.proc: list[float] = []
        self.outl: list[bool] = []
        self.t_start: float | None = None
        self._rate_marks: list[float] = []
        self._dirty = False
        self._autosave = None
        self._autosave_w = None

        self._apply_timer = QTimer(self, singleShot=True, interval=200, timeout=self._apply_now)
        self._plot_timer = QTimer(self, interval=70, timeout=self._refresh_plot)
        self._plot_timer.start()

        self._build_ui()
        self._wire()
        self._refresh_ports()
        self._sync_widgets()
        self._sync_filter_widgets()
        self._set_connected(False)
        if not self.settings.value("help_shown", False, type=bool) and not os.environ.get("CARELITE_DMM_PROFILE"):
            self.settings.setValue("help_shown", True)
            QTimer.singleShot(400, self._show_help)

    # ================================================================ UI
    def _build_ui(self):
        self.panel = FrontPanel()

        # ---- 左側：依操作步驟排列的可收合分段 ----
        self.sec_conn = Section("① 連線", self._sec_connection(), expanded=True)
        self.sec_meas = Section("② 量測項目", self._sec_measure(), expanded=True)
        self.sec_prec = Section("③ 精度與速度", self._sec_precision(), expanded=False)
        self.sec_zero = Section("④ 歸零校正", self._sec_zero(), expanded=False)
        self.sec_trig = Section("進階：觸發與取樣", self._sec_trigger(), expanded=False)
        self.sec_filt = Section("數位濾波（電腦端）", self._sec_filter(), expanded=False)
        self.sec_math = Section("數學運算", self._sec_math(), expanded=False)
        side = QWidget(); sv = QVBoxLayout(side)
        sv.setContentsMargins(0, 0, 6, 0); sv.setSpacing(8)
        for sec in (self.sec_conn, self.sec_meas, self.sec_prec, self.sec_zero, self.sec_trig, self.sec_filt, self.sec_math):
            sv.addWidget(sec)
        sv.addStretch(1)
        self.sidebar = self._scroll(side)
        self.sidebar.setMinimumWidth(350)
        self.sidebar.setMaximumWidth(440)

        # ---- 動作列（常用操作固定顯示，不用切換分頁）----
        self.bt_start = QPushButton("▶  開始量測"); self.bt_start.setObjectName("Primary")
        self.bt_start.setMinimumWidth(120)
        self.bt_start.setToolTip("開始／暫停連續量測（面板：Shift → Single）")
        self.bt_single = QPushButton("單次讀取")
        self.bt_single.setToolTip("暫停時讀一筆（面板：Single）")
        self.sp_interval = QSpinBox(); self.sp_interval.setRange(0, 3_600_000); self.sp_interval.setSuffix(" ms")
        self.sp_interval.setValue(0); self.sp_interval.setSpecialValueText("最快")
        self.sp_interval.setSingleStep(100)
        self.sp_interval.setToolTip("兩筆讀值之間的間隔；「最快」＝儀器能多快就多快")
        self.sp_max = QSpinBox(); self.sp_max.setRange(0, 10_000_000); self.sp_max.setSpecialValueText("不限")
        self.sp_max.setSingleStep(100)
        self.sp_max.setToolTip("量到這麼多筆就自動停止；「不限」＝一直量")
        self.bt_record = QPushButton("●  記錄 CSV"); self.bt_record.setCheckable(True)
        self.bt_record.setObjectName("Record")
        self.bt_record.setToolTip("按下後選擇檔案，之後每一筆讀值都會即時寫入；再按一次停止記錄")
        self.bt_export = QPushButton("匯出")
        self.bt_export.setToolTip("把畫面上目前所有資料存成 CSV")
        self.bt_clear = QPushButton("清除")
        self.bt_clear.setToolTip("清空圖表與統計（不影響儀器）")
        self.bt_help = QPushButton("？ 說明")
        self.bt_help.setToolTip("使用說明：快速入門、面板按鍵、指示燈、小訊號技巧、常見問題")
        act = QHBoxLayout(); act.setSpacing(8)
        act.addWidget(self.bt_start); act.addWidget(self.bt_single)
        act.addSpacing(10)
        act.addWidget(_form_label("間隔")); act.addWidget(self.sp_interval)
        act.addWidget(_form_label("筆數")); act.addWidget(self.sp_max)
        act.addSpacing(10)
        act.addWidget(self.bt_record); act.addWidget(self.bt_export); act.addWidget(self.bt_clear)
        act.addStretch(1)
        act.addWidget(self.bt_help)

        # ---- 下一步提示 ----
        self.lb_guide = QLabel()
        self.lb_guide.setObjectName("Guide")
        self.lb_guide.setWordWrap(True)

        self.tiles = {k: StatTile(k) for k in
                      ["平均", "標準差", "穩定度", "最小", "最大", "峰峰值", "筆數", "剔除", "速率"]}
        tips = {"平均": "目前統計範圍內的平均值", "標準差": "讀值的離散程度（雜訊大小）",
                "穩定度": "標準差 ÷ 平均，以 ppm 表示；越小越穩定。平均接近 0 時無意義，顯示 —",
                "最小": "最小讀值", "最大": "最大讀值", "峰峰值": "最大 − 最小",
                "筆數": "目前圖表上的資料筆數", "剔除": "被離群值剔除排除的筆數（圖上紅點）",
                "速率": "最近 5 秒的實際讀取速度"}
        tiles = QGridLayout()
        tiles.setSpacing(6)
        for i, (k, tile) in enumerate(self.tiles.items()):
            tile.setToolTip(tips[k])
            tiles.addWidget(tile, 0, i)

        pg.setConfigOptions(antialias=True, background="#111418", foreground="#8a929c")
        self.plot = pg.PlotWidget()
        self.plot.showGrid(x=True, y=True, alpha=0.18)
        self.plot.setLabel("bottom", "時間", units="s")
        self.plot.addLegend(offset=(-12, 12), brush=pg.mkBrush(13, 17, 23, 200), labelTextSize="9pt")
        self.curve_raw = self.plot.plot(pen=pg.mkPen((150, 160, 170, 110), width=1), name="原始")
        self.curve = self.plot.plot(pen=pg.mkPen("#3fd4c0", width=2), name="顯示值")
        self.scatter_out = pg.ScatterPlotItem(size=7, brush=pg.mkBrush("#ff6b6b"), pen=None, name="離群值")
        self.plot.addItem(self.scatter_out)
        self.mean_line = pg.InfiniteLine(angle=0, pen=pg.mkPen("#f0b429", width=1, style=Qt.DashLine))
        self.plot.addItem(self.mean_line)
        self.mean_line.hide()

        self.hist = pg.PlotWidget()
        self.hist.showGrid(x=True, y=True, alpha=0.18)
        self.hist.setLabel("left", "次數")
        self.hist_bars = pg.BarGraphItem(x=[], height=[], width=1, brush="#2f81f7", pen=None)
        self.hist.addItem(self.hist_bars)
        self.hist_fit = self.hist.plot(pen=pg.mkPen("#f0b429", width=2))

        self.sp_window = QSpinBox(); self.sp_window.setRange(0, 1_000_000); self.sp_window.setValue(0)
        self.sp_window.setSpecialValueText("全部"); self.sp_window.setSingleStep(100)
        self.sp_window.setSuffix(" 點")
        self.sp_window.setToolTip("只畫最近 N 點（長時間記錄時讓圖表跟著捲動）")
        self.ck_raw = QCheckBox("原始曲線"); self.ck_raw.setChecked(True)
        self.ck_raw.setToolTip("開啟濾波時，用灰線同時顯示未濾波的原始讀值")
        self.ck_mean = QCheckBox("平均線"); self.ck_mean.setChecked(True)
        bar = QHBoxLayout()
        bar.addWidget(QLabel("顯示最近")); bar.addWidget(self.sp_window)
        bar.addSpacing(12); bar.addWidget(self.ck_raw); bar.addWidget(self.ck_mean); bar.addStretch(1)

        self.chart_tabs = QTabWidget()
        w_trend = QWidget(); vt = QVBoxLayout(w_trend); vt.setContentsMargins(4, 6, 4, 4)
        vt.addLayout(bar); vt.addWidget(self.plot, 1)
        self.chart_tabs.addTab(w_trend, "趨勢圖")
        self.chart_tabs.addTab(self.hist, "直方圖（讀值分布）")

        self.log = QPlainTextEdit(); self.log.setReadOnly(True); self.log.setMaximumBlockCount(3000)
        self.ed_cmd = QLineEdit()
        self.ed_cmd.setPlaceholderText("進階：直接輸入 SCPI 指令，例如 *IDN?、CONF?、SYST:ERR?（? 結尾會讀回應）")
        self.bt_send = QPushButton("送出")
        hc = QHBoxLayout(); hc.addWidget(self.ed_cmd, 1); hc.addWidget(self.bt_send)
        w_log = QWidget(); vl = QVBoxLayout(w_log); vl.setContentsMargins(0, 0, 0, 0)
        vl.addWidget(self.log, 1); vl.addLayout(hc)

        right = QWidget(); rv = QVBoxLayout(right); rv.setContentsMargins(0, 0, 0, 0); rv.setSpacing(8)
        rv.addLayout(act)
        rv.addWidget(self.lb_guide)
        rv.addLayout(tiles)
        split = QSplitter(Qt.Vertical)
        split.addWidget(self.chart_tabs); split.addWidget(w_log)
        split.setSizes([520, 110])
        rv.addWidget(split, 1)

        lower = QSplitter(Qt.Horizontal)
        lower.addWidget(self.sidebar); lower.addWidget(right)
        lower.setSizes([380, 980])

        central = QWidget(); v = QVBoxLayout(central)
        v.setContentsMargins(10, 10, 10, 10)
        v.addWidget(self.panel)
        v.addWidget(lower, 1)
        self.setCentralWidget(central)

    def _scroll(self, w: QWidget) -> QScrollArea:
        sa = QScrollArea(); sa.setWidgetResizable(True); sa.setFrameShape(QFrame.NoFrame)
        sa.setWidget(w)
        return sa

    @staticmethod
    def _form(w: QWidget) -> QFormLayout:
        f = QFormLayout(w)
        f.setContentsMargins(12, 6, 12, 12)
        f.setVerticalSpacing(6)
        f.setRowWrapPolicy(QFormLayout.DontWrapRows)
        return f

    def _sec_connection(self):
        w = QWidget(); f = self._form(w)
        self.cb_adapter = QComboBox()
        self.cb_adapter.addItem("CareLite / MeterCare Lite", "carelite")
        self.cb_adapter.addItem("Prologix / AR488 相容", "prologix")
        self.cb_adapter.addItem("模擬器（沒有接儀器時試用）", "sim")
        self.cb_port = QComboBox(); self.cb_port.setMinimumWidth(180)
        self.bt_refresh = QPushButton("↻"); self.bt_refresh.setFixedWidth(34)
        self.bt_refresh.setToolTip("重新掃描串口（剛插上轉接卡時按一下）")
        hp = QHBoxLayout(); hp.addWidget(self.cb_port, 1); hp.addWidget(self.bt_refresh)
        self.sp_addr = QSpinBox(); self.sp_addr.setRange(1, 30); self.sp_addr.setValue(15)
        self.ck_online = QCheckBox("連線前用 ++online 確認位址（部分韌體不支援）")
        self.bt_connect = QPushButton("連線"); self.bt_connect.setObjectName("Primary")
        self.lb_idn = QLabel("未連線"); self.lb_idn.setWordWrap(True)
        f.addRow(_form_label("轉接卡"), self.cb_adapter)
        f.addRow(_form_label("串口"), hp)
        f.addRow(_form_label("GPIB 位址"), self.sp_addr)
        f.addRow(hint("必須和儀器相同：34401A 面板按 Shift → >（I/O MENU）→ HP-IB ADDR 查看。"
                      "填錯會讓轉接卡卡死，需要拔插 USB。"))
        f.addRow(self.bt_connect)
        f.addRow(_form_label("儀器"), self.lb_idn)
        f.addRow(self.ck_online)
        return w

    def _sec_measure(self):
        w = QWidget(); f = self._form(w)
        self.cb_func = QComboBox()
        for fn in FUNCTIONS:
            self.cb_func.addItem(f"{fn.label}（{fn.key}）", fn.key)
        self.cb_range = QComboBox()
        self.cb_range.setToolTip("「自動」會依讀值大小自動換檔；固定量程可以避免換檔延遲")
        self.lb_func_hint = hint("")
        f.addRow(_form_label("項目"), self.cb_func)
        f.addRow(_form_label("量程"), self.cb_range)
        f.addRow(self.lb_func_hint)
        g = QGridLayout(); g.setSpacing(6)
        presets = [("一般量測", "normal", "10 NPLC，平衡速度與精度"),
                   ("小訊號 / 高精度", "small", "100 NPLC、>10 GΩ、移動平均＋離群值剔除"),
                   ("低頻 AC", "lowac", "AC 電壓、3 Hz 濾波，適合 < 20 Hz 訊號"),
                   ("快速擷取", "fast", "0.02 NPLC、關閉歸零與顯示，速度最快")]
        for i, (t, k, tip) in enumerate(presets):
            b = QPushButton(t)
            b.setToolTip(tip)
            b.clicked.connect(lambda _=False, k=k: self._preset(k))
            g.addWidget(b, i // 2, i % 2)
        f.addRow(_form_label("一鍵預設"), QWidget())
        f.addRow(g)
        return w

    def _sec_precision(self):
        w = QWidget(); f = self._form(w)
        self.cb_nplc = QComboBox()
        for n in NPLC_CHOICES:
            d = {0.02: "4½ 位・最快", 0.2: "5½ 位", 1: "5½ 位", 10: "6½ 位・建議", 100: "6½ 位・最準"}[n]
            self.cb_nplc.addItem(f"{n:g} NPLC（{d}）", n)
        self.cb_az = QComboBox()
        for a, t in zip(AUTOZERO, ("開（最準，建議）", "關（快一倍，會漂移）", "只歸零一次")):
            self.cb_az.addItem(t, a)
        self.cb_imp = QComboBox()
        self.cb_imp.addItem("10 MΩ（一般）", False)
        self.cb_imp.addItem("> 10 GΩ（高阻抗訊號源）", True)
        self.cb_acf = QComboBox()
        for hz, t in zip(AC_FILTERS, ("3 Hz（低頻訊號，最慢）", "20 Hz（一般）", "200 Hz（快）")):
            self.cb_acf.addItem(t, hz)
        self.cb_aper = QComboBox()
        for a, t in zip(APERTURES, ("10 ms（4½ 位，快）", "100 ms（5½ 位）", "1 s（6½ 位，最準）")):
            self.cb_aper.addItem(t, a)
        self.lb_est = hint("")
        f.addRow(_form_label("積分時間"), self.cb_nplc)
        f.addRow(hint(NPLC_HINT))
        f.addRow(_form_label("自動歸零"), self.cb_az)
        f.addRow(hint(AZ_HINT))
        f.addRow(_form_label("輸入阻抗"), self.cb_imp)
        f.addRow(hint(IMP_HINT))
        f.addRow(_form_label("AC 濾波器"), self.cb_acf)
        f.addRow(_form_label("閘門時間"), self.cb_aper)
        f.addRow(self.lb_est)
        return w

    def _sec_zero(self):
        w = QWidget(); f = self._form(w)
        self.lb_zero_cur = QLabel(""); self.lb_zero_cur.setWordWrap(True)
        self.ck_zero_auto = QCheckBox("連線後自動套用已儲存的歸零值")
        self.sp_zero_n = QSpinBox(); self.sp_zero_n.setRange(3, 100); self.sp_zero_n.setValue(10)
        self.sp_zero_n.setSuffix(" 筆平均")
        self.bt_zero_capture = QPushButton("表筆已短路 → 擷取歸零")
        self.bt_zero_capture.setObjectName("Primary")
        self.bt_zero_clear = QPushButton("清除此項目的歸零值")
        self.lb_zero_all = hint("")
        f.addRow(hint("34401A 關機後不會記住歸零值，所以存在電腦上：表筆短路量一次，"
                      "之後每次連線都會自動扣掉（2 線電阻主要是扣掉表筆本身約 0.2 Ω 的電阻）。"))
        f.addRow(_form_label("目前項目"), self.lb_zero_cur)
        f.addRow(_form_label("擷取筆數"), self.sp_zero_n)
        f.addRow(self.bt_zero_capture)
        f.addRow(hint("步驟：① 切到要歸零的項目（Ω 2W / Ω 4W / DC V / DC I）② 把表筆夾在一起"
                      "（4 線要 HI、LO、Sense HI、Sense LO 四條一起短路）③ 按上面的按鈕。"))
        f.addRow(self.bt_zero_clear)
        f.addRow(self.ck_zero_auto)
        f.addRow(_form_label("已儲存"), self.lb_zero_all)
        return w

    def _update_zero_ui(self):
        if not hasattr(self, "lb_zero_cur"):
            return
        f = self.ms.function
        z = self.zeros
        supported = f.key in ZERO_LIMITS
        e = z.entries.get(f.key)
        if not supported:
            cur = f"{f.label} 不需要歸零"
        elif e:
            cur = ("扣除 " if z.enabled else "（未套用）") + e.describe(f.unit)
        else:
            cur = "尚未擷取"
        self.lb_zero_cur.setText(cur)
        self.bt_zero_capture.setEnabled(self.connected and supported)
        self.bt_zero_clear.setEnabled(bool(e))
        self.ck_zero_auto.blockSignals(True)
        self.ck_zero_auto.setChecked(z.enabled)
        self.ck_zero_auto.blockSignals(False)
        lines = [f"{ZERO_LABELS[k]}：{v.describe(FUNC_BY_KEY[k].unit)}" for k, v in z.entries.items()]
        self.lb_zero_all.setText("\n".join(lines) if lines else "（無）")
        active = [ZERO_LABELS[k] for k in z.entries] if z.enabled else []
        self.sec_zero.set_summary(("已套用：" + "、".join(active)) if active else ("已停用" if z.entries else ""))

    def _zero_capture(self):
        f = self.ms.function
        four = "（4 線：HI、LO、Sense HI、Sense LO 四條一起短路）" if f.key == "OHM4" else ""
        ok = QMessageBox.question(
            self, "擷取歸零",
            f"請確認表筆已經短路{four}。\n\n將以「{f.label}」量 {self.sp_zero_n.value()} 筆，"
            "取平均作為歸零值並儲存，之後的讀值會自動扣除。")
        if ok != QMessageBox.Yes:
            return
        self._log(f"擷取歸零：{f.label} × {self.sp_zero_n.value()} 筆…")
        self._vfd_message("ZEROING")
        self.worker.submit(self.worker.capture_zero, self.sp_zero_n.value())

    def _on_zero_values(self, func: str, vals: list, nplc: float):
        f = FUNC_BY_KEY[func]
        try:
            e = self.zeros.capture(func, list(vals), nplc, self.lb_idn.text())
        except ValueError as ex:
            self._log(f"歸零失敗：{ex}")
            QMessageBox.warning(self, "歸零失敗", str(ex))
            return
        self._log(f"歸零已儲存：{f.label} {e.describe(f.unit)} → {self.zeros.path}")
        self._vfd_message("ZERO SAVED")
        self.filter.reset(); self.stats.reset()
        self._update_zero_ui()

    def _zero_clear(self):
        f = self.ms.function
        self.zeros.clear(f.key)
        self._log(f"已清除 {f.label} 的歸零值")
        self.filter.reset(); self.stats.reset()
        self._update_zero_ui()

    def _zero_auto(self, on: bool):
        self.zeros.set_enabled(on)
        self._log("歸零值：" + ("自動套用" if on else "停用"))
        self.filter.reset(); self.stats.reset()
        self._update_zero_ui()

    def _sec_trigger(self):
        w = QWidget(); f = self._form(w)
        self.ck_tdel_auto = QCheckBox("自動"); self.ck_tdel_auto.setChecked(True)
        self.sp_tdel = QDoubleSpinBox(); self.sp_tdel.setRange(0, 3600); self.sp_tdel.setDecimals(3)
        self.sp_tdel.setSuffix(" s"); self.sp_tdel.setSingleStep(0.1)
        ht = QHBoxLayout(); ht.addWidget(self.ck_tdel_auto); ht.addWidget(self.sp_tdel, 1)
        self.sp_samples = QSpinBox(); self.sp_samples.setRange(1, 512)
        self.ck_disp = QCheckBox("儀器面板顯示讀值"); self.ck_disp.setChecked(True)
        self.bt_reset = QPushButton("儀器重置（*RST）")
        self.bt_reset.setToolTip("把 34401A 恢復成出廠預設的量測設定")
        f.addRow(_form_label("觸發延遲"), ht)
        f.addRow(hint("觸發後等多久才開始量，讓訊號穩定。一般用「自動」即可。"))
        f.addRow(_form_label("每點取樣數"), self.sp_samples)
        f.addRow(hint(SAMPLES_HINT))
        f.addRow(self.ck_disp)
        f.addRow(hint("關閉後 34401A 面板不顯示讀值，可以稍微加快；中斷連線時會自動恢復。"))
        f.addRow(self.bt_reset)
        return w

    def _sec_filter(self):
        w = QWidget(); f = self._form(w)
        self.cb_fmode = QComboBox()
        for k, t in FILTER_MODES.items():
            self.cb_fmode.addItem(t, k)
        self.sp_fwin = QSpinBox(); self.sp_fwin.setRange(2, 1000); self.sp_fwin.setValue(10)
        self.sp_fwin.setSuffix(" 點")
        self.sp_tau = QDoubleSpinBox(); self.sp_tau.setRange(1, 1000); self.sp_tau.setValue(5)
        self.sp_tau.setSuffix(" 點")
        self.sp_reset = QDoubleSpinBox(); self.sp_reset.setRange(0, 100); self.sp_reset.setSuffix(" %")
        self.ck_outlier = QCheckBox("離群值剔除（Hampel）")
        self.sp_k = QDoubleSpinBox(); self.sp_k.setRange(1.5, 20); self.sp_k.setValue(4)
        self.sp_k.setSingleStep(0.5); self.sp_k.setSuffix(" σ")
        f.addRow(hint("只讓顯示與圖表更平滑，不會改變儀器設定。真正降低雜訊請優先調「③ 精度與速度」。"))
        f.addRow(_form_label("濾波方式"), self.cb_fmode)
        f.addRow(_form_label("視窗長度"), self.sp_fwin)
        f.addRow(_form_label("EMA 時間常數"), self.sp_tau)
        f.addRow(_form_label("跳動重置"), self.sp_reset)
        f.addRow(hint("移動平均／中位數：取最近 N 點；EMA：越大越平滑但反應越慢。"
                      "跳動重置：讀值突然變化超過此比例（例如換接待測物）就重新開始平均，0 = 關閉。"))
        f.addRow(self.ck_outlier)
        f.addRow(_form_label("剔除門檻"), self.sp_k)
        f.addRow(hint("偏離近期中位數超過門檻的突波會被排除（圖上標紅點），數字越小剔除越積極。"))
        return w

    def _sec_math(self):
        w = QWidget(); f = self._form(w)
        self.cb_math = QComboBox()
        for k, t in (("off", "關閉"), ("null", "Null 歸零（相對值）"), ("db", "dB（相對參考電壓）"),
                     ("dbm", "dBm（功率）"), ("minmax", "Min / Max 統計")):
            self.cb_math.addItem(t, k)
        self.ed_null = QDoubleSpinBox(); self.ed_null.setDecimals(9); self.ed_null.setRange(-1e9, 1e9)
        self.bt_null_take = QPushButton("取下一筆")
        hn = QHBoxLayout(); hn.addWidget(self.ed_null, 1); hn.addWidget(self.bt_null_take)
        self.ed_dbref = QDoubleSpinBox(); self.ed_dbref.setDecimals(6); self.ed_dbref.setRange(1e-9, 1e6)
        self.ed_dbref.setValue(1.0); self.ed_dbref.setSuffix(" V")
        self.cb_dbm = QComboBox()
        for ohm in (50, 75, 93, 110, 124, 125, 135, 150, 250, 300, 500, 600, 800, 900, 1000, 1200, 8000):
            self.cb_dbm.addItem(f"{ohm} Ω", float(ohm))
        self.cb_dbm.setCurrentIndex(self.cb_dbm.findData(600.0))
        f.addRow(_form_label("模式"), self.cb_math)
        f.addRow(hint("Null：以某一筆讀值當作 0，常用來扣掉表筆電阻或偏移（表筆短路後按面板 Null 鍵）。"))
        f.addRow(_form_label("Null 偏移"), hn)
        f.addRow(_form_label("dB 參考"), self.ed_dbref)
        f.addRow(_form_label("dBm 參考阻抗"), self.cb_dbm)
        f.addRow(hint("面板快捷：Null＝歸零，Shift + Null＝dB，Shift + Min Max＝dBm。"))
        return w

    # ================================================================ wiring
    def _wire(self):
        b = self.bridge
        b.log.connect(self._log)
        b.error.connect(self._on_error)
        b.connected.connect(self._on_connected)
        b.disconnected.connect(lambda: self._set_connected(False))
        b.sample.connect(self._on_sample)
        b.applied.connect(self._on_applied)
        b.reply.connect(self._log)
        b.acq_state.connect(self._on_acq_state)
        b.message.connect(self._vfd_message)

        self.panel.key.connect(self._on_key)
        self.panel.connect_clicked.connect(self._toggle_connect)

        self.bt_refresh.clicked.connect(self._refresh_ports)
        self.cb_adapter.currentIndexChanged.connect(self._on_adapter_changed)
        self.bt_connect.clicked.connect(self._toggle_connect)

        for wdg in (self.cb_func, self.cb_range, self.cb_nplc, self.cb_az, self.cb_imp, self.cb_acf, self.cb_aper):
            wdg.currentIndexChanged.connect(self._on_meas_widget)
        self.ck_tdel_auto.toggled.connect(self._on_meas_widget)
        self.sp_tdel.valueChanged.connect(self._on_meas_widget)
        self.sp_samples.valueChanged.connect(self._on_meas_widget)
        self.ck_disp.toggled.connect(self._on_meas_widget)
        self.bt_reset.clicked.connect(self._reset_instrument)

        self.cb_fmode.currentIndexChanged.connect(self._on_filter_widget)
        for wdg in (self.sp_fwin, self.sp_tau, self.sp_k, self.sp_reset):
            wdg.valueChanged.connect(self._on_filter_widget)
        self.ck_outlier.toggled.connect(self._on_filter_widget)

        self.cb_math.currentIndexChanged.connect(lambda _: self._set_math(self.cb_math.currentData()))
        self.ed_null.valueChanged.connect(lambda v: setattr(self.math, "null_offset", v))
        self.bt_null_take.clicked.connect(self._null_take)
        self.ed_dbref.valueChanged.connect(lambda v: setattr(self.math, "db_ref", v))
        self.cb_dbm.currentIndexChanged.connect(
            lambda _: setattr(self.math, "dbm_ref_ohm", self.cb_dbm.currentData()))

        self.bt_single.clicked.connect(lambda: self._on_key("SINGLE"))
        self.bt_start.clicked.connect(self._toggle_acq)
        self.bt_clear.clicked.connect(self._clear)
        self.bt_export.clicked.connect(self._export)
        self.bt_record.toggled.connect(self._toggle_record)
        self.bt_help.clicked.connect(lambda: self._show_help())
        self.bt_zero_capture.clicked.connect(self._zero_capture)
        self.bt_zero_clear.clicked.connect(self._zero_clear)
        self.ck_zero_auto.toggled.connect(self._zero_auto)
        b.zero_values.connect(self._on_zero_values)
        self.bt_send.clicked.connect(self._send_scpi)
        self.ed_cmd.returnPressed.connect(self._send_scpi)
        self.chart_tabs.currentChanged.connect(lambda _: setattr(self, "_dirty", True))

        s = self.settings
        self.cb_adapter.setCurrentIndex(max(0, self.cb_adapter.findData(s.value("adapter", "carelite"))))
        self.sp_addr.setValue(int(s.value("addr", 15)))

    # ================================================================ helpers
    def _log(self, msg: str):
        self.log.appendPlainText(f"[{datetime.now():%H:%M:%S}] {msg}")

    def _on_error(self, msg: str):
        self._log("錯誤：" + msg)
        if not self.connected:
            self.bt_connect.setEnabled(True)
            self.bt_connect.setText("連線")
            self.panel.set_connection("off", "連線失敗")
            self.panel.vfd.set_powered(False)
        else:
            self.panel.vfd.set_ann("ERROR", True)
        QMessageBox.warning(self, "錯誤", msg)

    def _vfd_message(self, text: str):
        self.panel.vfd.set_tag("")
        self.panel.vfd.set_message(text)
        QTimer.singleShot(1500, self._update_vfd)

    def _refresh_ports(self):
        cur = self.cb_port.currentData() or self.settings.value("port", "")
        self.cb_port.clear()
        for dev, desc in list_serial_ports():
            self.cb_port.addItem(f"{dev} — {desc}", dev)
        i = self.cb_port.findData(cur)
        if i >= 0:
            self.cb_port.setCurrentIndex(i)
        self._on_adapter_changed()

    def _on_adapter_changed(self):
        kind = self.cb_adapter.currentData()
        self.cb_port.setEnabled(kind != "sim" and not self.connected)
        self.bt_refresh.setEnabled(kind != "sim" and not self.connected)
        self.ck_online.setEnabled(kind == "carelite" and not self.connected)

    def _set_connected(self, on: bool):
        self.connected = on
        self.bt_connect.setEnabled(True)
        self.bt_connect.setText("中斷連線" if on else "連線")
        for wdg in (self.cb_adapter, self.sp_addr):
            wdg.setEnabled(not on)
        self._on_adapter_changed()
        for wdg in (self.bt_single, self.bt_start, self.bt_send, self.ed_cmd, self.bt_reset):
            wdg.setEnabled(on)
        if on:
            kind = {"carelite": "CareLite", "prologix": "Prologix", "sim": "模擬器"}.get(
                self.cb_adapter.currentData(), "")
            self.panel.set_connection("on", f"GPIB {self.sp_addr.value()} · {kind}")
        else:
            self.panel.set_connection("off", "未連線")
        if not on:
            self.lb_idn.setText("未連線")
            self.panel.vfd.set_powered(False)
            self.acquiring = False
        else:
            self.panel.vfd.set_powered(True)
        self.sec_conn.set_expanded(not on)
        self._update_zero_ui()
        self.sec_conn.set_summary(f"已連線 · GPIB {self.sp_addr.value()}" if on else "未連線")
        self._update_annunciators()
        self._update_guide()

    def _update_guide(self, busy: bool = False):
        """依目前狀態提示下一步。"""
        if busy:
            txt, kind = "連線中…（約 2 秒）。如果超過 15 秒還沒好，請拔插轉接卡 USB 再試一次。", "busy"
        elif not self.connected:
            txt, kind = ("<b>第 1 步：</b>確認 34401A 已開機、左側「① 連線」的 GPIB 位址和儀器相同，"
                         "然後按面板左下角的 <b>連線</b> 鍵（或左側的連線按鈕）。"
                         "第一次使用請按右上角 <b>？ 說明</b>。"), "idle"
        elif self.acquiring:
            txt, kind = ("<b>量測中</b>：按面板上的功能鍵（DC V、AC V、Ω 2W…）可直接切換量測項目；"
                         "按 <b>❚❚ 暫停</b> 停止，按 <b>● 記錄 CSV</b> 把讀值存檔。"), "run"
        else:
            txt, kind = ("<b>已連線、暫停中</b>：按 <b>▶ 開始量測</b> 連續讀值，或按 <b>單次讀取</b> 讀一筆。"), "hold"
        self.lb_guide.setText("ⓘ  " + txt)
        self.lb_guide.setProperty("kind", kind)
        self.lb_guide.style().unpolish(self.lb_guide)
        self.lb_guide.style().polish(self.lb_guide)

    # ================================================================ 連線 / 擷取
    def _toggle_connect(self):
        if self.connected:
            self.worker.submit(self.worker.disconnect)
            return
        kind = self.cb_adapter.currentData()
        port = self.cb_port.currentData()
        if kind != "sim" and not port:
            QMessageBox.information(self, "沒有串口", "找不到可用串口，請確認轉接卡已插上後按 ↻。")
            return
        s = self.settings
        s.setValue("adapter", kind); s.setValue("port", port or ""); s.setValue("addr", self.sp_addr.value())
        self.bt_connect.setEnabled(False)
        self.bt_connect.setText("連線中…")
        self.panel.set_connection("busy", f"GPIB {self.sp_addr.value()}…")
        self._update_guide(busy=True)
        self.panel.vfd.set_powered(True)
        self.panel.vfd.set_message("CONNECT")
        self.worker.submit(self.worker.connect, kind, port, self.sp_addr.value(), self.ck_online.isChecked())

    def _on_connected(self, idn: str):
        self._set_connected(True)
        self.lb_idn.setText(idn)
        self._log(f"已連線：{idn}")
        self.zeros.load()
        if self.zeros.enabled and self.zeros.entries:
            self._log("已載入歸零值：" + "；".join(
                f"{ZERO_LABELS[k]} {e.describe(FUNC_BY_KEY[k].unit)}" for k, e in self.zeros.entries.items()))
        self._update_zero_ui()
        model = idn.split(",")[1].strip() if "," in idn else "DMM"
        self._vfd_message(model[:10])
        # 跟實機一樣：連線後套用設定並自動開始連續量測（Shift + Single 可暫停）
        self._autostart = True
        self._apply_now()

    def _toggle_acq(self):
        if self.acquiring:
            self.worker.submit(self.worker.stop)
            return
        if not self.connected:
            return
        self.worker.submit(self.worker.start, self.sp_interval.value() / 1000.0, self.sp_max.value())

    def _on_acq_state(self, on: bool):
        self.acquiring = on
        self.bt_start.setText("❚❚  暫停" if on else "▶  開始量測")
        self.bt_single.setEnabled(self.connected and not on)
        self._update_annunciators()
        self._update_guide()

    def _toggle_record(self, checked: bool):
        if checked:
            path, _ = QFileDialog.getSaveFileName(
                self, "記錄讀值到 CSV", f"34401A_{datetime.now():%Y%m%d_%H%M%S}.csv", "CSV (*.csv)")
            if not path:
                self.bt_record.setChecked(False)
                return
            self._open_autosave(path)
            self.bt_record.setText("■  停止記錄")
        else:
            self._close_autosave()

    def _show_help(self, page: str = "快速入門"):
        dlg = HelpDialog(self, page)
        dlg.setAttribute(Qt.WA_DeleteOnClose)
        dlg.show()

    # ================================================================ 設定同步
    def _sync_widgets(self):
        """把 self.ms / math 同步到控制項（不觸發事件）。"""
        ms = self.ms
        f = ms.function
        ws = [self.cb_func, self.cb_range, self.cb_nplc, self.cb_az, self.cb_imp, self.cb_acf, self.cb_aper,
              self.ck_tdel_auto, self.sp_tdel, self.sp_samples, self.ck_disp, self.cb_math]
        for wdg in ws:
            wdg.blockSignals(True)
        self.cb_func.setCurrentIndex(self.cb_func.findData(ms.func))
        self.cb_range.clear()
        self.cb_range.addItem("自動", None)
        for r in f.ranges:
            self.cb_range.addItem(format_range(f, r), r)
        self.cb_range.setCurrentIndex(max(0, self.cb_range.findData(ms.rng)) if ms.rng else 0)
        self.cb_range.setEnabled(bool(f.ranges))
        self.cb_nplc.setCurrentIndex(max(0, self.cb_nplc.findData(ms.nplc)))
        self.cb_nplc.setEnabled(f.has_nplc)
        self.cb_az.setCurrentIndex(max(0, self.cb_az.findData(ms.autozero)))
        self.cb_az.setEnabled(f.has_autozero)
        self.cb_imp.setCurrentIndex(1 if ms.hi_z else 0)
        self.cb_imp.setEnabled(f.key == "DCV")
        self.cb_acf.setCurrentIndex(max(0, self.cb_acf.findData(ms.ac_filter)))
        self.cb_acf.setEnabled(f.key in ("ACV", "ACI"))
        self.cb_aper.setCurrentIndex(max(0, self.cb_aper.findData(ms.aperture)))
        self.cb_aper.setEnabled(f.key in ("FREQ", "PER"))
        self.ck_tdel_auto.setChecked(ms.trig_delay is None)
        self.sp_tdel.setEnabled(ms.trig_delay is not None)
        if ms.trig_delay is not None:
            self.sp_tdel.setValue(ms.trig_delay)
        self.sp_samples.setValue(ms.samples)
        self.ck_disp.setChecked(ms.display)
        self.cb_math.setCurrentIndex(self.cb_math.findData(self.math.mode))
        for wdg in ws:
            wdg.blockSignals(False)
        self.lb_func_hint.setText(FUNCTION_HINTS.get(f.key, ""))
        rng = "自動" if not ms.rng else format_range(f, ms.rng)
        self.sec_meas.set_summary(f"{f.label} · {rng}" if f.ranges else f.label)
        parts = []
        if f.has_nplc:
            parts.append(f"{ms.nplc:g} NPLC")
        if f.has_autozero:
            parts.append(f"歸零{'開' if ms.autozero == 'ON' else '關' if ms.autozero == 'OFF' else '一次'}")
        if f.key == "DCV" and ms.hi_z:
            parts.append(">10GΩ")
        if f.key in ("ACV", "ACI"):
            parts.append(f"{ms.ac_filter} Hz")
        if f.key in ("FREQ", "PER"):
            parts.append(f"閘門 {ms.aperture:g}s")
        self.sec_prec.set_summary(" · ".join(parts))
        self.sec_trig.set_summary(f"每點 {ms.samples} 筆" if ms.samples > 1 else "")
        self._update_zero_ui()
        self._update_estimate()
        self._update_annunciators()

    def _update_estimate(self):
        est = self.ms.est_sample_time() * self.ms.samples
        txt = f"預估每點約 {est:.2f} s（約 {1 / est:.1f} 點/秒，未含 GPIB 傳輸）" if est > 0 else ""
        if est > ADAPTER_READ_LIMIT_S:
            txt += "\n⚠ 超過 CareLite 讀取逾時上限 9.99 s，請降低 NPLC 或每點取樣數"
            self.lb_est.setStyleSheet("color:#ff7b72; font-size:11px;")
        else:
            self.lb_est.setStyleSheet("color:#8b949e; font-size:11px;")
        self.lb_est.setText(txt)

    def _on_meas_widget(self, *_):
        func = self.cb_func.currentData()
        changed_func = func != self.ms.func
        self.ms = self.ms.copy(
            func=func,
            rng=None if changed_func else self.cb_range.currentData(),
            nplc=self.cb_nplc.currentData(),
            autozero=self.cb_az.currentData(),
            hi_z=bool(self.cb_imp.currentData()),
            ac_filter=self.cb_acf.currentData(),
            aperture=self.cb_aper.currentData(),
            trig_delay=None if self.ck_tdel_auto.isChecked() else self.sp_tdel.value(),
            samples=self.sp_samples.value(),
            display=self.ck_disp.isChecked(),
        )
        if changed_func and self.math.mode in ("db", "dbm") and func not in ("DCV", "ACV"):
            self._set_math("off")
        self._sync_widgets()
        self._schedule_apply()

    def _schedule_apply(self):
        self._update_estimate()
        if self.connected:
            self._apply_timer.start()

    def _apply_now(self):
        if self.connected:
            self.worker.submit(self.worker.apply, self.ms)

    def _on_applied(self, s: MeasSettings, err: str):
        func_changed = s.func != self.active_ms.func
        self.active_ms = s
        if func_changed and self.t:
            self._log(f"功能切換為 {s.function.label}，清除舊資料（單位不同）")
            self._clear()
        self.filter.reset()
        self.stats.reset()
        bad = bool(err) and not err.startswith("+0")
        self.panel.vfd.set_ann("ERROR", bad)
        if bad:
            self._log(f"儀器回報錯誤：{err}（按 Shift + ▶ Recall 讀取錯誤佇列）")
        self.plot.setLabel("left", s.function.label, units=s.function.unit)
        self.hist.setLabel("bottom", s.function.label, units=s.function.unit)
        self._update_annunciators()
        self._update_vfd()
        if getattr(self, "_autostart", False):
            self._autostart = False
            if self.connected and not self.acquiring:
                self._log("自動開始連續量測（Shift + Single 暫停）")
                self._toggle_acq()

    def _preset(self, key: str):
        ms = self.ms
        if key == "normal":
            self.ms = ms.copy(nplc=10, autozero="ON", hi_z=False, samples=1, trig_delay=None, display=True,
                              ac_filter=20, aperture=0.1)
            self.fs = FilterSettings()
        elif key == "small":
            self.ms = ms.copy(nplc=100 if ms.function.has_nplc else ms.nplc, autozero="ON",
                              hi_z=ms.func == "DCV", samples=1, trig_delay=None, display=True,
                              ac_filter=3, aperture=1.0)
            self.fs = FilterSettings(mode="moving", window=10, outlier=True, outlier_k=4.0, reset_step=0.05)
        elif key == "lowac":
            func = ms.func if ms.func in ("ACV", "ACI") else "ACV"
            self.ms = ms.copy(func=func, rng=None if func != ms.func else ms.rng, ac_filter=3,
                              samples=1, trig_delay=None)
        elif key == "fast":
            self.ms = ms.copy(nplc=0.02, autozero="OFF", samples=1, trig_delay=0.0, display=False,
                              ac_filter=200, aperture=0.01)
            self.fs = FilterSettings()
        self.filter.configure(self.fs)
        self._sync_filter_widgets()
        self._sync_widgets()
        self._schedule_apply()
        self._log(f"套用預設：{key}")

    def _reset_instrument(self):
        self.worker.submit(self.worker.reset)
        self.ms = MeasSettings()
        self._sync_widgets()
        self._schedule_apply()

    # ---- 濾波 ----
    def _sync_filter_widgets(self):
        fs = self.fs
        ws = (self.cb_fmode, self.sp_fwin, self.sp_tau, self.ck_outlier, self.sp_k, self.sp_reset)
        for wdg in ws:
            wdg.blockSignals(True)
        self.cb_fmode.setCurrentIndex(self.cb_fmode.findData(fs.mode))
        self.sp_fwin.setValue(fs.window)
        self.sp_tau.setValue(fs.ema_tau)
        self.ck_outlier.setChecked(fs.outlier)
        self.sp_k.setValue(fs.outlier_k)
        self.sp_reset.setValue(fs.reset_step * 100)
        for wdg in ws:
            wdg.blockSignals(False)
        self.sec_filt.set_summary(("" if fs.mode == "none" else FILTER_MODES[fs.mode])
                                  + (" · 剔除" if fs.outlier else ""))
        self.sp_fwin.setEnabled(fs.mode in ("moving", "median"))
        self.sp_tau.setEnabled(fs.mode == "ema")
        self.sp_k.setEnabled(fs.outlier)

    def _on_filter_widget(self, *_):
        self.fs = FilterSettings(
            mode=self.cb_fmode.currentData(), window=self.sp_fwin.value(), ema_tau=self.sp_tau.value(),
            outlier=self.ck_outlier.isChecked(), outlier_k=self.sp_k.value(),
            reset_step=self.sp_reset.value() / 100.0)
        self.filter.configure(self.fs)
        self._sync_filter_widgets()
        self._dirty = True

    # ---- 數學 ----
    def _set_math(self, mode: str):
        self.math.mode = mode
        self.unit_override = {"db": "dB", "dbm": "dBm"}.get(mode)
        self.cb_math.blockSignals(True)
        self.cb_math.setCurrentIndex(self.cb_math.findData(mode))
        self.cb_math.blockSignals(False)
        self.sec_math.set_summary(self.cb_math.currentText().split("（")[0] if mode != "off" else "")
        self.stats.reset()
        self._update_annunciators()
        self._update_vfd()

    def _null_take(self):
        self.math.null_offset = None
        self._set_math("null")

    # ================================================================ 面板按鍵
    def _on_key(self, code: str):
        vfd = self.panel.vfd
        if code in FUNC_BY_KEY:
            self.ms = self.ms.copy(func=code, rng=None)
            if self.math.mode in ("db", "dbm") and code not in ("DCV", "ACV"):
                self._set_math("off")
            self._sync_widgets()
            self._schedule_apply()
            return
        if code == "NULL":
            if self.math.mode == "null":
                self._set_math("off")
            else:
                self.math.null_offset = None
                self._set_math("null")
            return
        if code in ("DB", "DBM"):
            if self.ms.func not in ("DCV", "ACV"):
                self._vfd_message("V ONLY")
                return
            mode = code.lower()
            if mode == "db":
                self.math.db_ref = None
            self._set_math("off" if self.math.mode == mode else mode)
            return
        if code == "MINMAX":
            self._set_math("off" if self.math.mode == "minmax" else "minmax")
            self.view = 1 if self.math.mode == "minmax" else 0
            self._update_vfd()
            return
        if code in ("LEFT", "RIGHT"):
            self.view = (self.view + (1 if code == "RIGHT" else -1)) % len(VIEWS)
            self._update_vfd()
            return
        if code == "MENU":
            self.sidebar.setVisible(not self.sidebar.isVisible())
            return
        if code == "RECALL":
            if self.connected:
                self.worker.submit(self.worker.read_errors)
            return
        f = self.ms.function
        if code in ("DOWN", "UP", "AUTOMAN"):
            if not f.ranges:
                self._vfd_message("NO RANGE")
                return
            cur = self.ms.rng or guess_range(f, self.last_raw) or f.ranges[0]
            idx = f.ranges.index(cur) if cur in f.ranges else 0
            if code == "AUTOMAN":
                new = None if self.ms.rng else cur
            else:
                idx = max(0, min(len(f.ranges) - 1, idx + (1 if code == "UP" else -1)))
                new = f.ranges[idx]
            self.ms = self.ms.copy(rng=new)
            self._sync_widgets()
            self._schedule_apply()
            if new:
                m, p = si_split(new)
                self._vfd_message(f"{m:g}{p.replace('µ', 'u')} RNG")
            else:
                self._vfd_message("AUTO RANGE")
            return
        if code in ("DIG4", "DIG5", "DIG6"):
            d = int(code[-1])
            if f.has_nplc:
                self.ms = self.ms.copy(nplc=DIGITS_NPLC[d])
            elif f.key in ("FREQ", "PER"):
                self.ms = self.ms.copy(aperture={4: 0.01, 5: 0.1, 6: 1.0}[d])
            else:
                self._vfd_message("FIXED DIG")
                return
            self._sync_widgets()
            self._schedule_apply()
            self._vfd_message(f"{d}.5 DIGITS")
            return
        if code == "SINGLE":
            if self.connected and not self.acquiring:
                vfd.set_ann("Trig", True)
                QTimer.singleShot(250, lambda: vfd.set_ann("Trig", False))
                self.worker.submit(self.worker.single)
            return
        if code == "AUTOHOLD":
            self._toggle_acq()
            return
        if code == "LOCAL":
            if self.connected:
                self.worker.submit(self.worker.disconnect)

    def _update_annunciators(self):
        vfd = self.panel.vfd
        f = self.ms.function
        vfd.set_ann("Rmt", self.connected)
        vfd.set_ann("Man", self.ms.rng is not None)
        vfd.set_ann("Hold", self.connected and not self.acquiring)
        vfd.set_ann("Math", self.math.mode != "off")
        vfd.set_ann("4W", f.key == "OHM4")
        vfd.set_ann(")))", f.key == "CONT")
        vfd.set_ann("▶|", f.key == "DIOD")
        vfd.set_ann("Mem", self._autosave is not None)
        term = {"OHM4": {"HI", "LO", "SHI", "SLO"}, "DCI": {"I", "LO"}, "ACI": {"I", "LO"}}.get(f.key, {"HI", "LO"})
        self.panel.terminals.set_active(term)

    # ================================================================ 讀值處理
    def _on_sample(self, ts: float, v: float, n: int):
        vfd = self.panel.vfd
        vfd.flash_star()
        vfd.set_ann("Adrs", True)
        QTimer.singleShot(80, lambda: vfd.set_ann("Adrs", False))
        if self.t_start is None:
            self.t_start = ts
        el = ts - self.t_start
        ovl = abs(v) >= OVERLOAD
        raw = math.nan if ovl else v - self.zeros.offset(self.active_ms.func)
        filt, is_out = self.filter.process(raw)
        disp, uo = apply_math(self.math, filt)
        if self.math.mode == "null" and self.math.null_offset is not None:
            self.ed_null.blockSignals(True)
            self.ed_null.setValue(self.math.null_offset)
            self.ed_null.blockSignals(False)
        if self.math.mode == "db" and self.math.db_ref is not None:
            self.ed_dbref.blockSignals(True)
            self.ed_dbref.setValue(abs(self.math.db_ref))
            self.ed_dbref.blockSignals(False)
        self.unit_override = uo
        self.last_raw = v
        self.last_disp = math.inf if ovl else disp
        self.t.append(el); self.raw.append(raw); self.proc.append(disp); self.outl.append(is_out)
        if not is_out:
            self.stats.add(disp)
        now = time.monotonic()
        self._rate_marks.append(now)
        self._rate_marks = [x for x in self._rate_marks if now - x < 5.0]
        if self._autosave_w:
            self._autosave_w.writerow([datetime.fromtimestamp(ts).isoformat(timespec="milliseconds"),
                                       f"{el:.3f}", repr(v), repr(filt), repr(disp),
                                       uo or self.active_ms.function.unit, self.active_ms.func,
                                       int(is_out), n])
            self._autosave.flush()
        self._dirty = True
        self._update_vfd()
        self._update_stats()

    def _cur_unit(self) -> str:
        return self.unit_override or self.active_ms.function.unit

    def _update_vfd(self):
        vfd = self.panel.vfd
        if not self.connected:
            return
        s = self.active_ms
        view = VIEWS[self.view]
        vfd.set_tag(view)
        st = self.stats
        if view == "N":
            vfd.set_reading(str(st.n), "RDGS")
            return
        if view == "":
            if not self.t:
                vfd.set_reading("-----", s.function.vfd_unit)
                return
            v = OVERLOAD if self.last_disp == math.inf else self.last_disp
        elif st.n == 0:
            vfd.set_reading("-----", "")
            return
        else:
            v = {"MIN": st.min, "MAX": st.max, "AVG": st.mean, "SDEV": st.std}[view]
        force = None
        if s.function.ranges and (self.math.mode == "null" or view == "SDEV"):
            force = s.rng or guess_range(s.function, self.last_raw)
        main, unit = vfd_format(v, s, self.unit_override, force)
        vfd.set_reading(main, unit)

    def _update_stats(self):
        st = self.stats
        u = self._cur_unit()
        T = self.tiles
        T["筆數"].set(str(len(self.t)))
        T["剔除"].set(str(self.filter.rejected))
        if len(self._rate_marks) > 1:
            span = self._rate_marks[-1] - self._rate_marks[0]
            T["速率"].set(f"{(len(self._rate_marks) - 1) / span:.2f} /s" if span > 0 else "-")
        if st.n == 0:
            return
        log_unit = u in ("dB", "dBm")
        fmt = (lambda x: f"{x:+.4f} {u}") if log_unit else (lambda x: si_format(x, u, 6))
        T["平均"].set(fmt(st.mean))
        T["標準差"].set(f"{st.std:.4f} {u}" if log_unit else si_format(st.std, u, 3))
        ppm = st.ppm
        if ppm is None or log_unit or ppm > 1e5:
            T["穩定度"].set("—")
        else:
            T["穩定度"].set(f"{ppm:.3g} ppm" if ppm < 1000 else f"{ppm / 1e4:.2f} %")
        T["最小"].set(fmt(st.min))
        T["最大"].set(fmt(st.max))
        T["峰峰值"].set(f"{st.max - st.min:.4f} {u}" if log_unit else si_format(st.max - st.min, u, 3))

    def _refresh_plot(self):
        if not self._dirty:
            return
        self._dirty = False
        n = len(self.t)
        win = self.sp_window.value()
        i0 = max(0, n - win) if win else 0
        t = np.asarray(self.t[i0:], dtype=float)
        p = np.asarray(self.proc[i0:], dtype=float)
        filtering = self.fs.mode != "none" or self.fs.outlier
        same_units = self.math.mode in ("off", "minmax", "null")
        r = np.asarray(self.raw[i0:], dtype=float)
        if self.math.mode == "null" and self.math.null_offset is not None:
            r = r - self.math.null_offset
        if self.ck_raw.isChecked() and filtering and same_units:
            self.curve_raw.setData(t, r, connect="finite")
        else:
            self.curve_raw.setData([], [])
        self.curve.setData(t, p, connect="finite")
        o = np.asarray(self.outl[i0:], dtype=bool)
        if o.any() and same_units:
            self.scatter_out.setData(t[o], r[o])
        else:
            self.scatter_out.setData([], [])
        if self.ck_mean.isChecked() and self.stats.n:
            self.mean_line.setValue(self.stats.mean)
            self.mean_line.show()
        else:
            self.mean_line.hide()
        if self.chart_tabs.currentIndex() == 1:
            self._refresh_hist(p)

    def _refresh_hist(self, p: np.ndarray):
        p = p[np.isfinite(p)]
        if p.size < 3:
            self.hist_bars.setOpts(x=[], height=[], width=1)
            self.hist_fit.setData([], [])
            return
        bins = int(min(80, max(10, math.sqrt(p.size) * 2)))
        h, edges = np.histogram(p, bins=bins)
        w = edges[1] - edges[0] if edges[1] > edges[0] else 1e-12
        centers = (edges[:-1] + edges[1:]) / 2
        self.hist_bars.setOpts(x=centers, height=h, width=w * 0.92)
        mu, sd = float(p.mean()), float(p.std(ddof=1))
        if sd > 0:
            xs = np.linspace(edges[0], edges[-1], 200)
            ys = p.size * w / (sd * math.sqrt(2 * math.pi)) * np.exp(-0.5 * ((xs - mu) / sd) ** 2)
            self.hist_fit.setData(xs, ys)
        else:
            self.hist_fit.setData([], [])

    # ================================================================ 資料
    def _open_autosave(self, path):
        self._autosave = open(path, "w", newline="", encoding="utf-8")
        self._autosave_w = csv.writer(self._autosave)
        self._autosave_w.writerow(["timestamp", "elapsed_s", "raw", "filtered", "display", "unit",
                                   "function", "outlier", "block_n"])
        self._log(f"即時寫入：{path}")
        self._update_annunciators()

    def _close_autosave(self):
        if self._autosave:
            self._autosave.close()
            self._log("CSV 已關閉")
        self._autosave = self._autosave_w = None
        self.bt_record.blockSignals(True)
        self.bt_record.setChecked(False)
        self.bt_record.setText("●  記錄 CSV")
        self.bt_record.blockSignals(False)
        self._update_annunciators()

    def _clear(self):
        self.t.clear(); self.raw.clear(); self.proc.clear(); self.outl.clear()
        self.t_start = None
        self.stats.reset()
        self.filter.reset()
        self._rate_marks.clear()
        for k, tile in self.tiles.items():
            tile.set("0" if k in ("筆數", "剔除") else "-")
        self.curve.setData([], []); self.curve_raw.setData([], []); self.scatter_out.setData([], [])
        self.hist_bars.setOpts(x=[], height=[], width=1); self.hist_fit.setData([], [])
        self.mean_line.hide()
        self._update_vfd()

    def _export(self):
        if not self.t:
            QMessageBox.information(self, "沒有資料", "目前沒有資料可匯出。")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "匯出 CSV", f"34401A_{datetime.now():%Y%m%d_%H%M%S}.csv", "CSV (*.csv)")
        if not path:
            return
        s = self.active_ms
        with open(path, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow([f"# {self.lb_idn.text()}"])
            w.writerow([f"# func={s.func} range={s.rng or 'AUTO'} nplc={s.nplc:g} az={s.autozero} "
                        f"hiZ={s.hi_z} acfilter={s.ac_filter} aperture={s.aperture:g} samples={s.samples} "
                        f"filter={self.fs.mode} outlier={self.fs.outlier} math={self.math.mode}"])
            w.writerow(["timestamp", "elapsed_s", "raw", "display", "unit", "outlier"])
            for t, r, p, o in zip(self.t, self.raw, self.proc, self.outl):
                w.writerow([datetime.fromtimestamp(self.t_start + t).isoformat(timespec="milliseconds"),
                            f"{t:.3f}", repr(r), repr(p), self._cur_unit(), int(o)])
        self._log(f"已匯出 {len(self.t)} 筆 → {path}")

    def _send_scpi(self):
        cmd = self.ed_cmd.text().strip()
        if not cmd:
            return
        self._log(f">> {cmd}")
        self.worker.submit(self.worker.scpi, cmd)
        self.ed_cmd.clear()

    def closeEvent(self, ev):
        self._close_autosave()
        self.worker.shutdown()
        super().closeEvent(ev)


# --------------------------------------------------------------------------- 主題
DARK_QSS = """
QMainWindow, QWidget { background: #15181c; color: #e4e7eb; font-size: 13px; }
QGroupBox { border: 1px solid #2b3036; border-radius: 8px; margin-top: 16px; padding: 8px 6px 6px 6px; }
QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 4px; color: #8a929c; font-weight: 600; }
QTabWidget::pane { border: 1px solid #2b3036; border-radius: 8px; top: -1px; background: #181c20; }
QTabBar::tab { background: transparent; color: #8a929c; padding: 7px 14px; border: none;
               border-bottom: 2px solid transparent; margin-right: 2px; }
QTabBar::tab:selected { color: #e4e7eb; border-bottom: 2px solid #3fd4c0; }
QTabBar::tab:hover { color: #cfd5db; }
QPushButton { background: #23282e; border: 1px solid #333a42; border-radius: 7px; padding: 7px 12px; }
QPushButton:hover { background: #2c323a; border-color: #3fd4c0; }
QPushButton:pressed { background: #1d2126; }
QPushButton:disabled { color: #5d646c; border-color: #2b3036; }
QPushButton#Primary { background: #1b8f7f; border-color: #23a893; color: #ffffff; font-weight: 600; }
QPushButton#Primary:hover { background: #22a591; }
QComboBox, QSpinBox, QDoubleSpinBox, QLineEdit { background: #1d2126; border: 1px solid #333a42;
               border-radius: 6px; padding: 5px 8px; selection-background-color: #1b8f7f; }
QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QLineEdit:focus { border-color: #3fd4c0; }
QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled { color: #5d646c; background: #191c20; }
QComboBox QAbstractItemView { background: #1d2126; border: 1px solid #333a42; selection-background-color: #1b8f7f; }
QCheckBox { spacing: 8px; }
QCheckBox::indicator { width: 16px; height: 16px; border-radius: 4px; border: 1px solid #47505a; background: #1d2126; }
QCheckBox::indicator:checked { background: #1b8f7f; border-color: #3fd4c0; }
QPlainTextEdit { background: #0f1215; border: 1px solid #2b3036; border-radius: 8px; color: #9fb3c0;
                 font-family: Menlo, Consolas, monospace; font-size: 11px; }
#StatTile { background: #1b1f24; border: 1px solid #2b3036; border-radius: 8px; }
QScrollArea { border: none; background: transparent; }
QScrollBar:vertical { background: transparent; width: 10px; }
QScrollBar::handle:vertical { background: #333a42; border-radius: 5px; min-height: 24px; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; }
QSplitter::handle { background: transparent; }
#Section { background: #181c20; border: 1px solid #2b3036; border-radius: 8px; }
#SectionHeader { background: transparent; border: none; color: #e4e7eb; font-weight: 700; font-size: 13px;
                 padding: 9px 8px; text-align: left; }
#SectionHeader:hover { color: #3fd4c0; }
#SectionSummary { color: #3fd4c0; font-size: 11px; background: transparent; }
#Hint { color: #7d8590; font-size: 11px; background: transparent; }
#Guide { background: #16252a; border: 1px solid #1f4b47; border-radius: 8px; padding: 8px 12px;
         color: #cfe9e4; font-size: 12px; }
#Guide[kind="idle"] { background: #1f2329; border-color: #3a4048; color: #dfe3e8; }
#Guide[kind="busy"] { background: #2a2414; border-color: #6b5517; color: #f3dfa6; }
#Guide[kind="hold"] { background: #1c2230; border-color: #33415c; color: #d5def0; }
QPushButton#Record:checked { background: #6e1f24; border-color: #e5534b; color: #ffd7d5; font-weight: 600; }
QToolTip { background: #23282e; color: #e4e7eb; border: 1px solid #3fd4c0; padding: 4px; }
"""


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("CareLite DMM")
    app.setStyle("Fusion")
    pal = app.palette()
    pal.setColor(QPalette.Window, QColor("#15181c"))
    pal.setColor(QPalette.WindowText, QColor("#e4e7eb"))
    app.setPalette(pal)
    from pathlib import Path
    check = (Path(__file__).parent / "icons" / "check.svg").as_posix()
    app.setStyleSheet(DARK_QSS + f"QCheckBox::indicator:checked {{ image: url({check}); }}")
    w = MainWindow()
    w.show()
    w.raise_()
    w.activateWindow()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
