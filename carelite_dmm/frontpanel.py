"""仿 34401A 實體面板的元件：VFD 顯示器、按鍵（含藍色 Shift 第二功能）、輸入端子。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush, QColor, QFont, QFontDatabase, QFontMetricsF, QLinearGradient, QPainter, QPainterPath,
    QPen, QRadialGradient,
)
from PySide6.QtWidgets import (
    QAbstractButton, QGridLayout, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget,
)

_FONT_FAMILY: str | None = None


def vfd_font_family() -> str:
    global _FONT_FAMILY
    if _FONT_FAMILY is None:
        fid = QFontDatabase.addApplicationFont(str(Path(__file__).parent / "fonts" / "DSEG14Classic-Bold.ttf"))
        fams = QFontDatabase.applicationFontFamilies(fid) if fid >= 0 else []
        _FONT_FAMILY = fams[0] if fams else "Menlo"
    return _FONT_FAMILY


# 34401A 顯示器下緣的狀態指示燈
ANNUNCIATORS = ["*", "Adrs", "Rmt", "Man", "Trig", "Hold", "Mem", "Ratio", "Math",
                "ERROR", "Rear", "Shift", "4W", ")))", "▶|"]

VFD_ON = QColor("#74f7dc")
VFD_GHOST = QColor(116, 247, 220, 22)
VFD_GLOW = QColor(116, 247, 220, 55)


class VfdDisplay(QWidget):
    """真空螢光顯示器（VFD）：段碼殘影＋發光字＋狀態指示燈。"""

    N_POS = 10  # 主顯示的字元格數（不含小數點）

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(560, 130)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._main = ""
        self._unit = ""
        self._tag = ""
        self._ann: set[str] = set()
        self._powered = False
        self._star = False
        self._star_timer = QTimer(self, singleShot=True, interval=120, timeout=self._star_off)
        self.family = vfd_font_family()

    def sizeHint(self):
        return QSize(640, 140)

    # ---- API ----
    def set_powered(self, on: bool):
        self._powered = on
        if not on:
            self._ann.clear()
            self._main = self._unit = self._tag = ""
        self.update()

    def set_reading(self, main: str, unit: str):
        self._main, self._unit = main, unit
        self.update()

    def set_message(self, text: str, unit: str = ""):
        self.set_reading(text.upper(), unit)

    def set_tag(self, tag: str):
        self._tag = tag
        self.update()

    def set_ann(self, name: str, on: bool):
        if on:
            self._ann.add(name)
        else:
            self._ann.discard(name)
        self.update()

    def ann(self, name: str) -> bool:
        return name in self._ann

    def flash_star(self):
        self._star = True
        self._star_timer.start()
        self.update()

    def _star_off(self):
        self._star = False
        self.update()

    # ---- 繪圖 ----
    @staticmethod
    def _dseg(text: str) -> str:
        # DSEG：'!' 是與數字等寬的空白
        return text.replace(" ", "!")

    @staticmethod
    def _ghost(text: str) -> str:
        return "".join(c if c in ".:" else "~" for c in text)

    def _pad(self, text: str, n: int) -> str:
        visible = sum(1 for c in text if c not in ".:")
        return "!" * max(0, n - visible) + text

    def _draw_seg_text(self, p: QPainter, text: str, font: QFont, right: float, base: float, lit: bool):
        fm = QFontMetricsF(font)
        ghost = self._ghost(text)
        w = fm.horizontalAdvance(ghost)
        x = right - w
        p.setFont(font)
        p.setPen(VFD_GHOST)
        p.drawText(QPointF(x, base), ghost)
        if not lit or not text.strip("!"):
            return
        path = QPainterPath()
        path.addText(QPointF(x, base), font, text)
        p.setPen(QPen(VFD_GLOW, max(2.0, font.pixelSize() / 14), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)
        p.setPen(Qt.NoPen)
        p.setBrush(VFD_ON)
        p.drawPath(path)

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)

        # 外框
        g = QLinearGradient(r.topLeft(), r.bottomLeft())
        g.setColorAt(0, QColor("#1b1d1f")); g.setColorAt(1, QColor("#2c2f33"))
        p.setPen(QPen(QColor("#0b0c0d"), 2)); p.setBrush(g)
        p.drawRoundedRect(r, 8, 8)
        glass = r.adjusted(10, 8, -10, -8)
        gg = QLinearGradient(glass.topLeft(), glass.bottomLeft())
        gg.setColorAt(0, QColor("#06110f")); gg.setColorAt(1, QColor("#0b1a17"))
        p.setPen(Qt.NoPen); p.setBrush(gg)
        p.drawRoundedRect(glass, 4, 4)

        h = glass.height()
        main_px = int(h * 0.50)
        unit_px = int(h * 0.27)
        ann_px = max(9, int(h * 0.10))
        f_main = QFont(self.family); f_main.setPixelSize(main_px)
        f_unit = QFont(self.family); f_unit.setPixelSize(unit_px)
        base = glass.top() + h * 0.66

        unit_w = QFontMetricsF(f_unit).horizontalAdvance("~~~~") + 10
        unit_right = glass.right() - 14
        main_right = unit_right - unit_w - 6

        main = self._pad(self._dseg(self._main), self.N_POS) if self._powered else "!" * self.N_POS
        unit = self._dseg(self._unit).ljust(4, "!")[:6] if self._powered else "!!!!"
        self._draw_seg_text(p, main, f_main, main_right, base, self._powered)
        self._draw_seg_text(p, unit, f_unit, unit_right, base, self._powered)

        # 左上角的檢視標籤（MAX / MIN / AVG …）
        if self._powered and self._tag:
            ft = QFont("Helvetica"); ft.setPixelSize(ann_px + 2); ft.setBold(True)
            p.setFont(ft); p.setPen(VFD_ON)
            p.drawText(QPointF(glass.left() + 12, glass.top() + ann_px + 6), self._tag)

        # 狀態指示燈
        fa = QFont("Helvetica"); fa.setPixelSize(ann_px); fa.setBold(True)
        p.setFont(fa)
        fm = QFontMetricsF(fa)
        y = glass.bottom() - 8
        total = sum(fm.horizontalAdvance(a) for a in ANNUNCIATORS)
        gap = (glass.width() - 24 - total) / (len(ANNUNCIATORS) - 1)
        x = glass.left() + 12
        for a in ANNUNCIATORS:
            on = self._powered and ((a == "*" and self._star) or (a != "*" and a in self._ann))
            p.setPen(VFD_ON if on else VFD_GHOST)
            p.drawText(QPointF(x, y), a)
            x += fm.horizontalAdvance(a) + gap
        p.end()


class PanelKey(QAbstractButton):
    """34401A 風格的橡膠按鍵。"""

    def __init__(self, text: str, blue: bool = False, parent=None):
        super().__init__(parent)
        self.setText(text)
        self.blue = blue
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(62, 34)

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(2, 2, -2, -3)
        down = self.isDown()
        if self.blue:
            top, bot, txt = QColor("#4f86c6"), QColor("#2f5f9a"), QColor("white")
        else:
            top, bot, txt = QColor("#f1f0ec"), QColor("#c9c8c2"), QColor("#26282a")
        if down:
            top, bot = bot.darker(110), top.darker(115)
        # 陰影
        p.setPen(Qt.NoPen); p.setBrush(QColor(0, 0, 0, 70))
        p.drawRoundedRect(r.translated(0, 2), 5, 5)
        g = QLinearGradient(r.topLeft(), r.bottomLeft())
        g.setColorAt(0, top); g.setColorAt(1, bot)
        p.setPen(QPen(QColor(0, 0, 0, 90), 1)); p.setBrush(g)
        p.drawRoundedRect(r.translated(0, 1 if down else 0), 5, 5)
        f = QFont("Helvetica"); f.setPixelSize(12); f.setBold(True)
        p.setFont(f); p.setPen(txt)
        p.drawText(r.translated(0, 1 if down else 0), Qt.AlignCenter, self.text())
        p.end()


class TerminalBlock(QWidget):
    """右側的輸入端子（純視覺）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(190, 200)
        self.active: set[str] = {"HI", "LO"}

    def set_active(self, names: set[str]):
        self.active = names
        self.update()

    def _jack(self, p: QPainter, c: QPointF, color: QColor, name: str):
        on = name in self.active
        rg = QRadialGradient(c, 17)
        rg.setColorAt(0, color.lighter(140)); rg.setColorAt(0.7, color); rg.setColorAt(1, color.darker(160))
        p.setPen(QPen(QColor("#ffd24d") if on else QColor(0, 0, 0, 120), 3 if on else 1))
        p.setBrush(rg); p.drawEllipse(c, 16, 16)
        p.setPen(Qt.NoPen); p.setBrush(QColor("#c9a646")); p.drawEllipse(c, 5, 5)

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        f = QFont("Helvetica"); f.setPixelSize(10); f.setBold(True)
        p.setFont(f)
        red, black = QColor("#b3261e"), QColor("#1d1d1f")
        cols = [(45, "HI", "Input V Ω ▶|", red), (130, "SHI", "Sense 4W", red)]
        p.setPen(QColor("#3b3d40"))
        p.drawText(QRectF(10, 4, 80, 14), Qt.AlignCenter, "Input  V Ω")
        p.drawText(QRectF(95, 4, 80, 14), Qt.AlignCenter, "Sense  Ω 4W")
        self._jack(p, QPointF(50, 40), red, "HI")
        self._jack(p, QPointF(135, 40), red, "SHI")
        self._jack(p, QPointF(50, 95), black, "LO")
        self._jack(p, QPointF(135, 95), black, "SLO")
        self._jack(p, QPointF(50, 155), red, "I")
        p.setPen(QColor("#3b3d40"))
        p.drawText(QRectF(0, 62, 100, 14), Qt.AlignCenter, "HI  1000V Max")
        p.drawText(QRectF(0, 117, 100, 14), Qt.AlignCenter, "LO  500V Pk")
        p.drawText(QRectF(85, 62, 100, 14), Qt.AlignCenter, "200V Max")
        p.drawText(QRectF(0, 177, 100, 14), Qt.AlignCenter, "I  3A rms")
        # Front/Rear 按鈕
        p.setPen(QPen(QColor(0, 0, 0, 90))); p.setBrush(QColor("#d9d8d2"))
        p.drawRoundedRect(QRectF(105, 140, 60, 26), 4, 4)
        p.setPen(QColor("#26282a"))
        p.drawText(QRectF(105, 140, 60, 26), Qt.AlignCenter, "Front")
        p.drawText(QRectF(95, 170, 80, 14), Qt.AlignCenter, "Front / Rear")
        _ = cols
        p.end()


# 按鍵配置：(主功能代碼, 鍵面文字, Shift 代碼, Shift 文字)
TOP_ROW = [
    ("DCV", "DC V", "DCI", "DC I"),
    ("ACV", "AC V", "ACI", "AC I"),
    ("OHM2", "Ω 2W", "OHM4", "Ω 4W"),
    ("FREQ", "Freq", "PER", "Period"),
    ("CONT", "Cont )))", "DIOD", "▶|"),
    ("NULL", "Null", "DB", "dB"),
    ("MINMAX", "Min Max", "DBM", "dBm"),
]
BOTTOM_ROW = [
    ("LEFT", "◀", "MENU", "Menu On/Off"),
    ("RIGHT", "▶", "RECALL", "Recall"),
    ("DOWN", "▼", "DIG4", "4½"),
    ("UP", "▲", "DIG5", "5½"),
    ("AUTOMAN", "Auto/Man", "DIG6", "6½"),
    ("SINGLE", "Single", "AUTOHOLD", "Auto/Hold"),
    ("SHIFT", "Shift", "LOCAL", "Local"),
]
TOOLTIPS = {
    "DCV": "DC 電壓（Shift：DC 電流）", "ACV": "AC 電壓（Shift：AC 電流）",
    "OHM2": "2 線電阻（Shift：4 線電阻）", "FREQ": "頻率（Shift：週期）",
    "CONT": "通斷測試（Shift：二極體）", "NULL": "Null 歸零（Shift：dB）",
    "MINMAX": "Min/Max 統計（Shift：dBm）", "LEFT": "切換顯示內容（Shift：開關參數選單）",
    "RIGHT": "切換顯示內容（Shift：讀取儀器錯誤佇列）", "DOWN": "量程下降（Shift：4½ 位）",
    "UP": "量程上升（Shift：5½ 位）", "AUTOMAN": "自動／手動量程（Shift：6½ 位）",
    "SINGLE": "單次觸發（Shift：連續擷取／暫停）", "SHIFT": "第二功能（再按一次 Shift：Local）",
}


class FrontPanel(QWidget):
    """整個前面板。key 訊號送出已解析 Shift 的按鍵代碼。"""

    key = Signal(str)
    power = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.shift = False
        self.setObjectName("FrontPanel")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet("""
            QWidget { background: transparent; }
            #FrontPanel { background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #dedcd5, stop:1 #c4c2bb);
                          border: 2px solid #9a9892; border-radius: 10px; }
            QLabel { color: #3b3d40; background: transparent; }
            QLabel[shiftlbl="true"] { color: #2f5f9a; font-weight: bold; font-size: 10px; }
            QLabel[grouplbl="true"] { color: #55585c; font-size: 9px; font-weight: bold; letter-spacing: 1px; }
        """)

        self.vfd = VfdDisplay()

        brand = QLabel("<b>34401A</b>&nbsp;&nbsp;MULTIMETER&nbsp;&nbsp;<span style='color:#666'>6½ DIGIT · Remote Panel</span>")
        brand.setStyleSheet("font-size: 12px;")

        self.bt_power = PanelKey("Power")
        self.bt_power.setFixedSize(64, 40)
        self.bt_power.setToolTip("連線／中斷連線")
        self.bt_power.clicked.connect(self.power.emit)
        self.led = QLabel()
        self.set_power_led(False)

        keys = QGridLayout()
        keys.setHorizontalSpacing(6)
        keys.setVerticalSpacing(0)
        self.buttons: dict[str, PanelKey] = {}
        for row_i, row in enumerate((TOP_ROW, BOTTOM_ROW)):
            for col, (code, text, scode, stext) in enumerate(row):
                sl = QLabel(stext)
                sl.setProperty("shiftlbl", True)
                sl.setAlignment(Qt.AlignCenter)
                b = PanelKey(text, blue=(code == "SHIFT"))
                b.setToolTip(TOOLTIPS.get(code, ""))
                b.clicked.connect(lambda _=False, c=code, s=scode: self._pressed(c, s))
                self.buttons[code] = b
                keys.addWidget(sl, row_i * 3, col)
                keys.addWidget(b, row_i * 3 + 1, col)
            groups = (["FUNCTION", "", "", "", "", "MATH", ""] if row_i == 0
                      else ["MENU", "", "RANGE / DIGITS", "", "", "TRIG", ""])
            for col, gname in enumerate(groups):
                if gname:
                    gl = QLabel(gname); gl.setProperty("grouplbl", True)
                    span = {"FUNCTION": 5, "MATH": 2, "MENU": 2, "RANGE / DIGITS": 3, "TRIG": 1}[gname]
                    keys.addWidget(gl, row_i * 3 + 2, col, 1, span, Qt.AlignCenter)

        center = QVBoxLayout()
        center.addWidget(brand)
        center.addWidget(self.vfd)
        center.addSpacing(4)
        center.addLayout(keys)

        left = QVBoxLayout()
        left.addStretch(1)
        left.addWidget(self.led, 0, Qt.AlignHCenter)
        left.addWidget(self.bt_power, 0, Qt.AlignHCenter)
        pl = QLabel("Power"); pl.setAlignment(Qt.AlignCenter)
        left.addWidget(pl)

        self.terminals = TerminalBlock()

        h = QHBoxLayout(self)
        h.setContentsMargins(16, 10, 16, 10)
        h.addLayout(left)
        h.addSpacing(10)
        h.addLayout(center, 1)
        h.addSpacing(10)
        h.addWidget(self.terminals, 0, Qt.AlignVCenter)

    def set_power_led(self, on: bool):
        c = "#38e07b" if on else "#3a3f3b"
        self.led.setFixedSize(12, 12)
        self.led.setStyleSheet(f"background:{c}; border-radius:6px; border:1px solid #222;")

    def _pressed(self, code: str, scode: str):
        if code == "SHIFT" and not self.shift:
            self.shift = True
            self.vfd.set_ann("Shift", True)
            return
        resolved = scode if self.shift else code
        self.shift = False
        self.vfd.set_ann("Shift", False)
        self.key.emit(resolved)
