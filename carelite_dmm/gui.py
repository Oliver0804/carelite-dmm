"""34401A 數據擷取 GUI（PySide6 + pyqtgraph，Windows / macOS / Linux 通用）。

所有串口 I/O 在獨立 worker 執行緒中進行，GUI 不會因 GPIB 讀取而卡住。
"""

from __future__ import annotations

import csv
import math
import queue
import sys
import threading
import time
from datetime import datetime

import pyqtgraph as pg
from PySide6.QtCore import QObject, QSettings, Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFileDialog, QFormLayout, QGridLayout, QGroupBox,
    QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit, QPushButton,
    QSpinBox, QSplitter, QVBoxLayout, QWidget,
)

from .instrument import FUNCTIONS, NPLC_CHOICES, OVERLOAD, Agilent34401A, format_range, si_format
from .transport import PrologixLikeTransport, SimTransport, Transport, TransportError, list_serial_ports


# --------------------------------------------------------------------------- worker
class Bridge(QObject):
    log = Signal(str)
    connected = Signal(str)          # IDN
    disconnected = Signal()
    sample = Signal(float, float)    # (unix time, value)
    reply = Signal(str)              # SCPI 主控台回應
    acq_state = Signal(bool)
    error = Signal(str)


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

    # ---- loop ----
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
            v = self.dmm.read()
            self._fail_streak = 0
        except Exception as e:  # noqa: BLE001
            self._fail_streak += 1
            self.b.log.emit(f"讀取失敗：{e}")
            if self._fail_streak >= 3:
                self.b.error.emit("連續 3 次讀取失敗，已停止擷取。")
                self._set_acq(False)
            return
        self.b.sample.emit(time.time(), v)
        self.count += 1
        if self.max_samples and self.count >= self.max_samples:
            self._set_acq(False)
            self.b.log.emit(f"已達設定筆數 {self.max_samples}，停止擷取。")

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
        except Exception:
            t.close()
            raise
        self.transport, self.dmm = t, dmm
        self.b.connected.emit(idn)

    def _disconnect(self, silent: bool = False):
        self._set_acq(False) if self.acquiring else None
        if self.transport:
            try:
                self.transport.go_local()
            except Exception:  # noqa: BLE001
                pass
            self.transport.close()
            self.transport = self.dmm = None
            if not silent:
                self.b.disconnected.emit()

    def disconnect(self):
        self._disconnect()

    def configure(self, func_key, rng, nplc):
        self._need()
        self.dmm.configure(func_key, rng, nplc)
        err = self.dmm.error()
        self.b.log.emit(f"已設定 {func_key} 量程={rng or 'AUTO'} NPLC={nplc or '-'}；儀器狀態 {err}")

    def single(self):
        self._need()
        self.b.sample.emit(time.time(), self.dmm.read())

    def start(self, interval: float, max_samples: int):
        self._need()
        self.interval, self.max_samples = interval, max_samples
        self._set_acq(True)

    def stop(self):
        self._set_acq(False)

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


# --------------------------------------------------------------------------- UI
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("CareLite DMM — Agilent 34401A 數據擷取")
        self.resize(1200, 760)
        self.settings = QSettings("bashcat", "carelite-dmm")

        self.bridge = Bridge()
        self.worker = DeviceWorker(self.bridge)
        self.data_t: list[float] = []
        self.data_v: list[float] = []
        self.t_start: float | None = None
        self.unit = "V"

        self._build_ui()
        self._wire()
        self._refresh_ports()
        self._on_func_changed()
        self._set_connected(False)

    # ---- layout ----
    def _build_ui(self):
        # 連線
        g_conn = QGroupBox("連線")
        f = QFormLayout(g_conn)
        self.cb_adapter = QComboBox()
        self.cb_adapter.addItem("CareLite / MeterCare Lite", "carelite")
        self.cb_adapter.addItem("Prologix / AR488 相容", "prologix")
        self.cb_adapter.addItem("模擬器（無硬體）", "sim")
        self.cb_port = QComboBox()
        self.cb_port.setMinimumWidth(220)
        self.bt_refresh = QPushButton("重新整理")
        hp = QHBoxLayout(); hp.addWidget(self.cb_port, 1); hp.addWidget(self.bt_refresh)
        self.sp_addr = QSpinBox(); self.sp_addr.setRange(1, 30); self.sp_addr.setValue(22)
        self.ck_online = QCheckBox("連線前用 ++online 確認位址（部分韌體不支援，會卡死）"); self.ck_online.setChecked(False)
        self.bt_connect = QPushButton("連線")
        f.addRow("轉接卡", self.cb_adapter)
        f.addRow("串口", hp)
        f.addRow("GPIB 位址", self.sp_addr)
        f.addRow(self.ck_online)
        f.addRow(self.bt_connect)
        self.lb_idn = QLabel("未連線"); self.lb_idn.setWordWrap(True)
        f.addRow("儀器", self.lb_idn)

        # 量測設定
        g_meas = QGroupBox("量測設定")
        f2 = QFormLayout(g_meas)
        self.cb_func = QComboBox()
        for fn in FUNCTIONS:
            self.cb_func.addItem(f"{fn.label} ({fn.key})", fn.key)
        self.cb_range = QComboBox()
        self.cb_nplc = QComboBox()
        for n in NPLC_CHOICES:
            self.cb_nplc.addItem(f"{n:g} NPLC", n)
        self.cb_nplc.setCurrentIndex(NPLC_CHOICES.index(10))
        self.bt_apply = QPushButton("套用設定")
        self.bt_reset = QPushButton("儀器重置 (*RST)")
        f2.addRow("功能", self.cb_func)
        f2.addRow("量程", self.cb_range)
        f2.addRow("積分時間", self.cb_nplc)
        hb = QHBoxLayout(); hb.addWidget(self.bt_apply); hb.addWidget(self.bt_reset)
        f2.addRow(hb)

        # 擷取
        g_acq = QGroupBox("擷取")
        f3 = QFormLayout(g_acq)
        self.sp_interval = QSpinBox(); self.sp_interval.setRange(0, 3_600_000); self.sp_interval.setSuffix(" ms")
        self.sp_interval.setValue(500); self.sp_interval.setToolTip("0 = 儀器能多快就多快")
        self.sp_max = QSpinBox(); self.sp_max.setRange(0, 10_000_000); self.sp_max.setSpecialValueText("不限")
        self.bt_single = QPushButton("單次讀取")
        self.bt_start = QPushButton("開始擷取")
        self.bt_clear = QPushButton("清除資料")
        self.bt_export = QPushButton("匯出 CSV…")
        self.ck_autosave = QCheckBox("擷取時即時寫入 CSV")
        f3.addRow("取樣間隔", self.sp_interval)
        f3.addRow("筆數上限", self.sp_max)
        g = QGridLayout()
        g.addWidget(self.bt_single, 0, 0); g.addWidget(self.bt_start, 0, 1)
        g.addWidget(self.bt_clear, 1, 0); g.addWidget(self.bt_export, 1, 1)
        f3.addRow(g)
        f3.addRow(self.ck_autosave)

        # SCPI 主控台
        g_con = QGroupBox("SCPI 主控台（以 ? 結尾會讀回應；++ 開頭送轉接卡）")
        v = QVBoxLayout(g_con)
        self.ed_cmd = QLineEdit(); self.ed_cmd.setPlaceholderText("例如 *IDN?  或  CONF?  或  ++addr")
        self.bt_send = QPushButton("送出")
        h = QHBoxLayout(); h.addWidget(self.ed_cmd, 1); h.addWidget(self.bt_send)
        v.addLayout(h)

        left = QWidget(); lv = QVBoxLayout(left)
        for w in (g_conn, g_meas, g_acq, g_con):
            lv.addWidget(w)
        lv.addStretch(1)
        left.setFixedWidth(380)

        # 右側：讀值 + 統計 + 圖
        self.lb_value = QLabel("---")
        fnt = QFont("Menlo" if sys.platform == "darwin" else "Consolas" if sys.platform == "win32" else "Monospace")
        fnt.setPointSize(44); fnt.setBold(True)
        self.lb_value.setFont(fnt)
        self.lb_value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.lb_value.setStyleSheet("background:#111; color:#7CFC9A; padding:12px; border-radius:6px;")
        self.lb_raw = QLabel(""); self.lb_raw.setAlignment(Qt.AlignRight)

        self.stat_labels = {}
        gs = QGridLayout()
        for i, k in enumerate(["筆數", "平均", "標準差", "最小", "最大", "峰峰值"]):
            t = QLabel(k); t.setStyleSheet("color:gray")
            val = QLabel("-"); val.setTextInteractionFlags(Qt.TextSelectableByMouse)
            gs.addWidget(t, 0, i); gs.addWidget(val, 1, i)
            self.stat_labels[k] = val

        pg.setConfigOptions(antialias=True)
        self.plot = pg.PlotWidget()
        self.plot.showGrid(x=True, y=True, alpha=0.3)
        self.plot.setLabel("bottom", "時間", units="s")
        self.curve = self.plot.plot(pen=pg.mkPen("#2e86de", width=1.5))

        self.log = QPlainTextEdit(); self.log.setReadOnly(True); self.log.setMaximumBlockCount(2000)

        right = QWidget(); rv = QVBoxLayout(right)
        rv.addWidget(self.lb_value); rv.addWidget(self.lb_raw); rv.addLayout(gs)
        split = QSplitter(Qt.Vertical)
        split.addWidget(self.plot); split.addWidget(self.log)
        split.setSizes([500, 160])
        rv.addWidget(split, 1)

        central = QWidget(); hl = QHBoxLayout(central)
        hl.addWidget(left); hl.addWidget(right, 1)
        self.setCentralWidget(central)

        # 還原設定
        s = self.settings
        self.cb_adapter.setCurrentIndex(max(0, self.cb_adapter.findData(s.value("adapter", "carelite"))))
        self.sp_addr.setValue(int(s.value("addr", 22)))
        self.sp_interval.setValue(int(s.value("interval", 500)))

    def _wire(self):
        b = self.bridge
        b.log.connect(self._log)
        b.error.connect(self._on_error)
        b.connected.connect(self._on_connected)
        b.disconnected.connect(lambda: self._set_connected(False))
        b.sample.connect(self._on_sample)
        b.reply.connect(self._log)
        b.acq_state.connect(self._on_acq_state)

        self.bt_refresh.clicked.connect(self._refresh_ports)
        self.cb_adapter.currentIndexChanged.connect(self._on_adapter_changed)
        self.bt_connect.clicked.connect(self._toggle_connect)
        self.cb_func.currentIndexChanged.connect(self._on_func_changed)
        self.bt_apply.clicked.connect(self._apply)
        self.bt_reset.clicked.connect(lambda: self.worker.submit(self.worker.reset))
        self.bt_single.clicked.connect(lambda: self.worker.submit(self.worker.single))
        self.bt_start.clicked.connect(self._toggle_acq)
        self.bt_clear.clicked.connect(self._clear)
        self.bt_export.clicked.connect(self._export)
        self.bt_send.clicked.connect(self._send_scpi)
        self.ed_cmd.returnPressed.connect(self._send_scpi)

    # ---- helpers ----
    def _log(self, msg: str):
        self.log.appendPlainText(f"[{datetime.now():%H:%M:%S}] {msg}")

    def _on_error(self, msg: str):
        self._log("錯誤：" + msg)
        if not self.connected:
            self.bt_connect.setEnabled(True)
            self.bt_connect.setText("連線")
        QMessageBox.warning(self, "錯誤", msg)

    def _refresh_ports(self):
        cur = self.cb_port.currentData() or self.settings.value("port", "")
        self.cb_port.clear()
        for dev, desc in list_serial_ports():
            self.cb_port.addItem(f"{dev}  —  {desc}", dev)
        i = self.cb_port.findData(cur)
        if i >= 0:
            self.cb_port.setCurrentIndex(i)
        self._on_adapter_changed()

    def _on_adapter_changed(self):
        sim = self.cb_adapter.currentData() == "sim"
        self.cb_port.setEnabled(not sim)
        self.bt_refresh.setEnabled(not sim)
        self.ck_online.setEnabled(self.cb_adapter.currentData() == "carelite")

    def _on_func_changed(self):
        fn = FUNCTIONS[self.cb_func.currentIndex()]
        self.cb_range.clear()
        self.cb_range.addItem("自動", None)
        for r in fn.ranges:
            self.cb_range.addItem(format_range(fn, r), r)
        self.cb_range.setEnabled(bool(fn.ranges))
        self.cb_nplc.setEnabled(fn.nplc_cmd is not None)

    def _set_connected(self, on: bool):
        self.connected = on
        self.bt_connect.setEnabled(True)
        self.bt_connect.setText("中斷連線" if on else "連線")
        for w in (self.cb_adapter, self.cb_port, self.bt_refresh, self.sp_addr, self.ck_online):
            w.setEnabled(not on)
        if not on:
            self._on_adapter_changed()
            self.lb_idn.setText("未連線")
        for w in (self.bt_apply, self.bt_reset, self.bt_single, self.bt_start, self.bt_send, self.ed_cmd):
            w.setEnabled(on)

    def _toggle_connect(self):
        if self.connected:
            self.worker.submit(self.worker.disconnect)
            return
        kind = self.cb_adapter.currentData()
        port = self.cb_port.currentData()
        if kind != "sim" and not port:
            QMessageBox.information(self, "沒有串口", "找不到可用串口，請確認轉接卡已插上後按「重新整理」。")
            return
        s = self.settings
        s.setValue("adapter", kind); s.setValue("port", port or ""); s.setValue("addr", self.sp_addr.value())
        self.bt_connect.setEnabled(False)
        self.bt_connect.setText("連線中…")
        self.worker.submit(self.worker.connect, kind, port, self.sp_addr.value(), self.ck_online.isChecked())

    def _on_connected(self, idn: str):
        self._set_connected(True)
        self.lb_idn.setText(idn)
        self._log(f"已連線：{idn}")
        self._apply()

    def _apply(self):
        fn = FUNCTIONS[self.cb_func.currentIndex()]
        self.unit = fn.unit
        self.plot.setLabel("left", fn.label, units=fn.unit)
        nplc = self.cb_nplc.currentData() if fn.nplc_cmd else None
        self.worker.submit(self.worker.configure, fn.key, self.cb_range.currentData(), nplc)

    def _toggle_acq(self):
        if self.worker.acquiring:
            self.worker.submit(self.worker.stop)
            return
        self.settings.setValue("interval", self.sp_interval.value())
        if self.ck_autosave.isChecked():
            path, _ = QFileDialog.getSaveFileName(
                self, "即時寫入 CSV", f"34401A_{datetime.now():%Y%m%d_%H%M%S}.csv", "CSV (*.csv)")
            if not path:
                return
            self._open_autosave(path)
        self.worker.submit(self.worker.start, self.sp_interval.value() / 1000.0, self.sp_max.value())

    def _on_acq_state(self, on: bool):
        self.bt_start.setText("停止擷取" if on else "開始擷取")
        for w in (self.bt_apply, self.bt_reset, self.bt_single, self.cb_func, self.cb_range, self.cb_nplc):
            w.setEnabled(not on and self.connected)
        if on:
            self.cb_range.setEnabled(False)
        else:
            self._on_func_changed() if self.connected else None
            self._close_autosave()

    # ---- data ----
    _autosave = None
    _autosave_w = None

    def _open_autosave(self, path):
        self._autosave = open(path, "w", newline="", encoding="utf-8")
        self._autosave_w = csv.writer(self._autosave)
        self._autosave_w.writerow(["timestamp", "elapsed_s", "value", "unit", "function"])
        self._log(f"即時寫入：{path}")

    def _close_autosave(self):
        if self._autosave:
            self._autosave.close()
            self._log("CSV 已關閉")
        self._autosave = self._autosave_w = None

    def _on_sample(self, ts: float, v: float):
        if self.t_start is None:
            self.t_start = ts
        el = ts - self.t_start
        self.lb_value.setText(si_format(v, self.unit, 6))
        self.lb_raw.setText(f"{v:+.8E} {self.unit}   {datetime.fromtimestamp(ts):%H:%M:%S.%f}"[:-3])
        if abs(v) >= OVERLOAD:
            v = math.nan
        self.data_t.append(el)
        self.data_v.append(v)
        if self._autosave_w:
            self._autosave_w.writerow([datetime.fromtimestamp(ts).isoformat(timespec="milliseconds"),
                                       f"{el:.3f}", repr(v), self.unit, self.cb_func.currentData()])
            self._autosave.flush()
        self.curve.setData(self.data_t, self.data_v, connect="finite")
        self._update_stats()

    def _update_stats(self):
        vals = [x for x in self.data_v if x == x]
        n = len(vals)
        st = self.stat_labels
        st["筆數"].setText(str(len(self.data_v)))
        if not n:
            return
        mean = sum(vals) / n
        sd = math.sqrt(sum((x - mean) ** 2 for x in vals) / (n - 1)) if n > 1 else 0.0
        lo, hi = min(vals), max(vals)
        u = self.unit
        st["平均"].setText(si_format(mean, u, 6))
        st["標準差"].setText(si_format(sd, u, 3) + (f"  ({sd / abs(mean) * 1e6:.1f} ppm)" if mean else ""))
        st["最小"].setText(si_format(lo, u, 6))
        st["最大"].setText(si_format(hi, u, 6))
        st["峰峰值"].setText(si_format(hi - lo, u, 3))

    def _clear(self):
        self.data_t.clear(); self.data_v.clear(); self.t_start = None
        self.curve.setData([], [])
        for k, lb in self.stat_labels.items():
            lb.setText("0" if k == "筆數" else "-")
        self.lb_value.setText("---"); self.lb_raw.setText("")

    def _export(self):
        if not self.data_v:
            QMessageBox.information(self, "沒有資料", "目前沒有資料可匯出。")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "匯出 CSV", f"34401A_{datetime.now():%Y%m%d_%H%M%S}.csv", "CSV (*.csv)")
        if not path:
            return
        with open(path, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["timestamp", "elapsed_s", "value", "unit"])
            for t, v in zip(self.data_t, self.data_v):
                w.writerow([datetime.fromtimestamp(self.t_start + t).isoformat(timespec="milliseconds"),
                            f"{t:.3f}", repr(v), self.unit])
        self._log(f"已匯出 {len(self.data_v)} 筆 → {path}")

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


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("CareLite DMM")
    w = MainWindow()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
