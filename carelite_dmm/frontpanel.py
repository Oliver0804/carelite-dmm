"""仿 34401A 實體面板的元件：VFD 顯示器、分組按鍵（含藍色 Shift 第二功能）、輸入端子、連線鍵。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor, QFont, QFontDatabase, QFontMetricsF, QLinearGradient, QPainter, QPainterPath, QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QAbstractButton, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget,
)

_FONT_FAMILY: str | None = None


def vfd_font_family() -> str:
    global _FONT_FAMILY
    if _FONT_FAMILY is None:
        fid = QFontDatabase.addApplicationFont(str(Path(__file__).parent / "fonts" / "DSEG14Classic-Bold.ttf"))
        fams = QFontDatabase.applicationFontFamilies(fid) if fid >= 0 else []
        _FONT_FAMILY = fams[0] if fams else "Menlo"
    return _FONT_FAMILY


def ui_font(px: int, bold: bool = False) -> QFont:
    f = QFont()
    f.setFamilies(["Helvetica Neue", "Segoe UI", "Arial", "sans-serif"])
    f.setPixelSize(px)
    f.setBold(bold)
    return f


# 34401A 顯示器下緣的狀態指示燈
ANNUNCIATORS = ["*", "Adrs", "Rmt", "Man", "Trig", "Hold", "Mem", "Ratio", "Math",
                "ERROR", "Rear", "Shift", "4W", ")))", "▶|"]

VFD_ON = QColor("#7cf5dc")
VFD_GHOST = QColor(124, 245, 220, 13)
VFD_ANN_OFF = QColor(124, 245, 220, 30)
VFD_GLOW = QColor(124, 245, 220, 50)
SHIFT_BLUE = QColor("#2f6fb5")
INK = QColor("#2b2d30")


# ============================================================== VFD
class VfdDisplay(QWidget):
    """真空螢光顯示器：14 段數字（含未點亮段殘影）＋ 單位 ＋ 狀態指示燈。"""

    N_POS = 9  # 主顯示字元格數（不含小數點）

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(560, 128)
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
        return QSize(700, 136)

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
        (self._ann.add if on else self._ann.discard)(name)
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
    def _glow_path(p: QPainter, path: QPainterPath, width: float):
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(VFD_GLOW, width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPath(path)
        p.setPen(Qt.NoPen)
        p.setBrush(VFD_ON)
        p.drawPath(path)

    def _draw_digits(self, p: QPainter, text: str, font: QFont, right: float, base: float):
        text = text.replace(" ", "!")  # DSEG：'!' 是與數字等寬的空白
        visible = sum(1 for c in text if c not in ".:")
        text = "!" * max(0, self.N_POS - visible) + text
        ghost = "".join(c if c in ".:" else "~" for c in text)
        fm = QFontMetricsF(font)
        x = right - fm.horizontalAdvance(ghost)
        p.setFont(font)
        p.setPen(VFD_GHOST)
        p.drawText(QPointF(x, base), ghost)
        if self._powered and text.strip("!"):
            path = QPainterPath()
            path.addText(QPointF(x, base), font, text)
            self._glow_path(p, path, max(2.0, font.pixelSize() / 13))

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)

        # 外框（黑色壓克力窗）
        g = QLinearGradient(r.topLeft(), r.bottomLeft())
        g.setColorAt(0, QColor("#16181a")); g.setColorAt(1, QColor("#25282c"))
        p.setPen(QPen(QColor("#0a0b0c"), 1.5)); p.setBrush(g)
        p.drawRoundedRect(r, 7, 7)
        glass = r.adjusted(8, 7, -8, -7)
        gg = QLinearGradient(glass.topLeft(), glass.bottomLeft())
        gg.setColorAt(0, QColor("#050d0c")); gg.setColorAt(1, QColor("#08130f"))
        p.setPen(Qt.NoPen); p.setBrush(gg)
        p.drawRoundedRect(glass, 4, 4)
        # 玻璃反光
        sheen = QLinearGradient(glass.topLeft(), QPointF(glass.left(), glass.top() + glass.height() * 0.45))
        sheen.setColorAt(0, QColor(255, 255, 255, 14)); sheen.setColorAt(1, QColor(255, 255, 255, 0))
        p.setBrush(sheen)
        p.drawRoundedRect(QRectF(glass.left(), glass.top(), glass.width(), glass.height() * 0.45), 4, 4)

        h = glass.height()
        f_main = QFont(self.family); f_main.setPixelSize(int(h * 0.50))
        f_unit = ui_font(int(h * 0.25), bold=True)
        base = glass.top() + h * 0.64

        unit_box_w = QFontMetricsF(f_unit).horizontalAdvance("mVDC") + 18
        unit_left = glass.right() - unit_box_w - 10
        self._draw_digits(p, self._main if self._powered else "", f_main, unit_left - 8, base)

        if self._powered and self._unit:
            path = QPainterPath()
            path.addText(QPointF(unit_left, base), f_unit, self._unit)
            self._glow_path(p, path, 2.5)

        if self._powered and self._tag:
            ft = ui_font(int(h * 0.13), bold=True)
            path = QPainterPath()
            path.addText(QPointF(glass.left() + 14, glass.top() + h * 0.24), ft, self._tag)
            self._glow_path(p, path, 2)

        # 狀態指示燈
        fa = ui_font(max(9, int(h * 0.095)), bold=True)
        p.setFont(fa)
        fm = QFontMetricsF(fa)
        y = glass.bottom() - h * 0.09
        total = sum(fm.horizontalAdvance(a) for a in ANNUNCIATORS)
        gap = (glass.width() - 28 - total) / (len(ANNUNCIATORS) - 1)
        x = glass.left() + 14
        for a in ANNUNCIATORS:
            on = self._powered and ((a == "*" and self._star) or (a != "*" and a in self._ann))
            p.setPen(VFD_ON if on else VFD_ANN_OFF)
            p.drawText(QPointF(x, y), a)
            x += fm.horizontalAdvance(a) + gap
        p.end()


# ============================================================== 按鍵
class PanelKey(QAbstractButton):
    """34401A 風格的橡膠按鍵。"""

    def __init__(self, text: str, blue: bool = False, parent=None):
        super().__init__(parent)
        self.setText(text)
        self.blue = blue
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(70, 34)
        self.setFocusPolicy(Qt.NoFocus)

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        down = self.isDown()
        r = QRectF(self.rect()).adjusted(2, 1, -2, -4)
        if self.blue:
            top, bot, txt = QColor("#4a86c8"), QColor("#2a5c97"), QColor("white")
        else:
            top, bot, txt = QColor("#fbfaf7"), QColor("#d3d1ca"), INK
        if self.underMouse() and not down:
            top, bot = top.lighter(104), bot.lighter(104)
        dy = 2 if down else 0
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 40 if down else 75))
        p.drawRoundedRect(r.translated(0, 3), 6, 6)
        g = QLinearGradient(r.topLeft(), r.bottomLeft())
        g.setColorAt(0, bot if down else top); g.setColorAt(1, top if down else bot)
        p.setPen(QPen(QColor(0, 0, 0, 70), 1)); p.setBrush(g)
        p.drawRoundedRect(r.translated(0, dy), 6, 6)
        p.setFont(ui_font(12, bold=True)); p.setPen(txt)
        p.drawText(r.translated(0, dy), Qt.AlignCenter, self.text())
        p.end()

    def enterEvent(self, e):
        self.update(); super().enterEvent(e)

    def leaveEvent(self, e):
        self.update(); super().leaveEvent(e)


class KeyGroup(QWidget):
    """一組按鍵，下方畫分組線並在中間嵌入群組名稱（如實機面板）。"""

    def __init__(self, title: str, cells: list[QWidget], parent=None):
        super().__init__(parent)
        self.title = title
        h = QHBoxLayout()
        h.setSpacing(8)
        h.setContentsMargins(0, 0, 0, 0)
        for c in cells:
            h.addWidget(c)
        v = QVBoxLayout(self)
        v.setContentsMargins(4, 0, 4, 0)
        v.setSpacing(0)
        v.addLayout(h)
        v.addSpacing(16)

    def paintEvent(self, ev):
        if not self.title:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        f = ui_font(9, bold=True)
        f.setLetterSpacing(QFont.AbsoluteSpacing, 1.2)
        p.setFont(f)
        fm = QFontMetricsF(f)
        tw = fm.horizontalAdvance(self.title)
        w = self.width()
        y = self.height() - 8
        p.setPen(QPen(QColor("#8c8a83"), 1))
        x0, x1 = 6, w - 6
        mid = w / 2
        p.drawLine(QPointF(x0, y - 5), QPointF(x0, y))
        p.drawLine(QPointF(x1, y - 5), QPointF(x1, y))
        p.drawLine(QPointF(x0, y), QPointF(mid - tw / 2 - 6, y))
        p.drawLine(QPointF(mid + tw / 2 + 6, y), QPointF(x1, y))
        p.setPen(QColor("#5d5b56"))
        p.drawText(QRectF(mid - tw / 2 - 2, y - 7, tw + 4, 14), Qt.AlignCenter, self.title)
        p.end()


def key_cell(code: str, text: str, stext: str, on_click, tooltip: str) -> tuple[QWidget, PanelKey]:
    w = QWidget()
    v = QVBoxLayout(w)
    v.setContentsMargins(0, 0, 0, 0)
    v.setSpacing(2)
    sl = QLabel(stext)
    sl.setAlignment(Qt.AlignCenter)
    sl.setStyleSheet(f"color:{SHIFT_BLUE.name()}; font-size:10px; font-weight:700;")
    b = PanelKey(text, blue=(code == "SHIFT"))
    b.setToolTip(tooltip)
    b.clicked.connect(on_click)
    v.addWidget(sl)
    v.addWidget(b)
    return w, b


# ============================================================== 端子
class TerminalBlock(QWidget):
    """右側的輸入端子（純視覺，依量測功能標示使用中的端子）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(176, 214)
        self.active: set[str] = {"HI", "LO"}

    def set_active(self, names: set[str]):
        self.active = names
        self.update()

    def _jack(self, p: QPainter, c: QPointF, color: QColor, name: str):
        on = name in self.active
        if on:
            p.setPen(Qt.NoPen); p.setBrush(QColor(255, 196, 0, 70))
            p.drawEllipse(c, 22, 22)
        rg = QRadialGradient(c - QPointF(4, 4), 20)
        rg.setColorAt(0, color.lighter(150)); rg.setColorAt(0.6, color); rg.setColorAt(1, color.darker(170))
        p.setPen(QPen(QColor(0, 0, 0, 110), 1))
        p.setBrush(rg); p.drawEllipse(c, 15, 15)
        p.setBrush(QColor("#1a1a1a")); p.drawEllipse(c, 6, 6)
        p.setBrush(QColor("#b89a4a")); p.drawEllipse(c, 4, 4)

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        # 端子區底板
        p.setPen(QPen(QColor("#a9a7a0"), 1)); p.setBrush(QColor(0, 0, 0, 14))
        p.drawRoundedRect(QRectF(2, 2, self.width() - 4, self.height() - 4), 8, 8)
        red, black = QColor("#b3261e"), QColor("#202022")
        p.setFont(ui_font(10, bold=True)); p.setPen(INK)
        p.drawText(QRectF(8, 8, 78, 14), Qt.AlignCenter, "HI")
        p.drawText(QRectF(90, 8, 78, 14), Qt.AlignCenter, "Sense")
        cx1, cx2 = 47, 129
        self._jack(p, QPointF(cx1, 44), red, "HI")
        self._jack(p, QPointF(cx2, 44), red, "SHI")
        self._jack(p, QPointF(cx1, 106), black, "LO")
        self._jack(p, QPointF(cx2, 106), black, "SLO")
        self._jack(p, QPointF(cx1, 170), red, "I")
        p.setFont(ui_font(9)); p.setPen(QColor("#4a4844"))
        p.drawText(QRectF(8, 64, 78, 12), Qt.AlignCenter, "1000V Max")
        p.drawText(QRectF(90, 64, 78, 12), Qt.AlignCenter, "Ω 4W  200V")
        p.setFont(ui_font(10, bold=True)); p.setPen(INK)
        p.drawText(QRectF(8, 124, 78, 14), Qt.AlignCenter, "LO")
        p.drawText(QRectF(8, 190, 78, 14), Qt.AlignCenter, "I  3A")
        # Front/Rear
        p.setPen(QPen(QColor(0, 0, 0, 70))); p.setBrush(QColor("#e7e5df"))
        p.drawRoundedRect(QRectF(cx2 - 30, 156, 60, 26), 5, 5)
        p.setFont(ui_font(10, bold=True)); p.setPen(INK)
        p.drawText(QRectF(cx2 - 30, 156, 60, 26), Qt.AlignCenter, "Front")
        p.setFont(ui_font(9)); p.setPen(QColor("#4a4844"))
        p.drawText(QRectF(cx2 - 40, 186, 80, 12), Qt.AlignCenter, "Front / Rear")
        p.end()


# ============================================================== 連線鍵
class ConnectButton(QAbstractButton):
    """取代 Power 開關的連線鍵：顯示狀態燈與狀態文字。"""

    STATES = {
        "off": ("連線", "#3d4146", "#2a2d31", "#5b6067"),
        "busy": ("連線中…", "#7a5a12", "#5c430c", "#f0b429"),
        "on": ("中斷連線", "#155e52", "#0e443b", "#3ff0c8"),
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self.state = "off"
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(118, 46)
        self.setFocusPolicy(Qt.NoFocus)
        self._blink = False
        self._t = QTimer(self, interval=350, timeout=self._tick)

    def set_state(self, state: str):
        self.state = state
        self.setEnabled(state != "busy")
        (self._t.start if state == "busy" else self._t.stop)()
        self.update()

    def _tick(self):
        self._blink = not self._blink
        self.update()

    def paintEvent(self, ev):
        text, top, bot, led = self.STATES[self.state]
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(2, 1, -2, -4)
        down = self.isDown()
        p.setPen(Qt.NoPen); p.setBrush(QColor(0, 0, 0, 80))
        p.drawRoundedRect(r.translated(0, 3), 8, 8)
        g = QLinearGradient(r.topLeft(), r.bottomLeft())
        g.setColorAt(0, QColor(top).lighter(115 if self.underMouse() else 100)); g.setColorAt(1, QColor(bot))
        p.setPen(QPen(QColor(0, 0, 0, 120), 1)); p.setBrush(g)
        rr = r.translated(0, 2 if down else 0)
        p.drawRoundedRect(rr, 8, 8)
        # 狀態燈
        c = QPointF(rr.left() + 18, rr.center().y())
        lit = self.state == "on" or (self.state == "busy" and self._blink)
        if lit:
            p.setBrush(QColor(QColor(led).red(), QColor(led).green(), QColor(led).blue(), 70))
            p.drawEllipse(c, 9, 9)
        p.setPen(QPen(QColor(0, 0, 0, 160), 1))
        p.setBrush(QColor(led) if lit else QColor("#22262a"))
        p.drawEllipse(c, 5, 5)
        p.setFont(ui_font(13, bold=True)); p.setPen(QColor("#f2f4f5"))
        p.drawText(rr.adjusted(30, 0, -6, 0), Qt.AlignVCenter | Qt.AlignLeft, text)
        p.end()

    def enterEvent(self, e):
        self.update(); super().enterEvent(e)

    def leaveEvent(self, e):
        self.update(); super().leaveEvent(e)


# ============================================================== 面板
# 按鍵：(主功能代碼, 鍵面文字, Shift 代碼, Shift 文字)
FUNCTION_KEYS = [
    ("DCV", "DC V", "DCI", "DC I"),
    ("ACV", "AC V", "ACI", "AC I"),
    ("OHM2", "Ω 2W", "OHM4", "Ω 4W"),
    ("FREQ", "Freq", "PER", "Period"),
    ("CONT", "Cont )))", "DIOD", "▶|"),
]
MATH_KEYS = [
    ("NULL", "Null", "DB", "dB"),
    ("MINMAX", "Min Max", "DBM", "dBm"),
]
MENU_KEYS = [
    ("LEFT", "◀", "MENU", "Menu On/Off"),
    ("RIGHT", "▶", "RECALL", "Recall"),
]
RANGE_KEYS = [
    ("DOWN", "▼", "DIG4", "4½"),
    ("UP", "▲", "DIG5", "5½"),
    ("AUTOMAN", "Auto/Man", "DIG6", "6½"),
]
TRIG_KEYS = [("SINGLE", "Single", "AUTOHOLD", "Auto/Hold")]
SHIFT_KEYS = [("SHIFT", "Shift", "LOCAL", "Local")]

TOOLTIPS = {
    "DCV": "DC 電壓（Shift：DC 電流）", "ACV": "AC 電壓（Shift：AC 電流）",
    "OHM2": "2 線電阻（Shift：4 線電阻）", "FREQ": "頻率（Shift：週期）",
    "CONT": "通斷測試（Shift：二極體）", "NULL": "Null 歸零（Shift：dB）",
    "MINMAX": "Min/Max 統計（Shift：dBm）", "LEFT": "切換顯示內容（Shift：開關參數面板）",
    "RIGHT": "切換顯示內容（Shift：讀取儀器錯誤佇列）", "DOWN": "量程下降（Shift：4½ 位）",
    "UP": "量程上升（Shift：5½ 位）", "AUTOMAN": "自動／手動量程（Shift：6½ 位）",
    "SINGLE": "單次觸發（Shift：連續擷取／暫停）", "SHIFT": "第二功能（再按一次 Shift：Local）",
}


class FrontPanel(QWidget):
    """整個前面板。key 訊號送出已解析 Shift 的按鍵代碼；connect_clicked 由連線鍵發出。"""

    key = Signal(str)
    connect_clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.shift = False
        self.setObjectName("FrontPanel")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet("""
            QWidget { background: transparent; }
            #FrontPanel { background: qlineargradient(x1:0,y1:0,x2:0,y2:1,
                              stop:0 #e2e0d9, stop:0.5 #d6d4cd, stop:1 #c8c6bf);
                          border: 1px solid #8f8d86; border-radius: 12px; }
            QLabel { background: transparent; }
        """)

        self.vfd = VfdDisplay()
        self.buttons: dict[str, PanelKey] = {}

        def group(title, keys):
            cells = []
            for code, text, scode, stext in keys:
                cell, b = key_cell(code, text, stext,
                                   lambda _=False, c=code, s=scode: self._pressed(c, s),
                                   TOOLTIPS.get(code, ""))
                self.buttons[code] = b
                cells.append(cell)
            return KeyGroup(title, cells)

        row1 = QHBoxLayout(); row1.setSpacing(14)
        row1.addWidget(group("FUNCTION", FUNCTION_KEYS))
        row1.addWidget(group("MATH", MATH_KEYS))
        row1.addStretch(1)
        row2 = QHBoxLayout(); row2.setSpacing(14)
        row2.addWidget(group("MENU", MENU_KEYS))
        row2.addWidget(group("RANGE / DIGITS", RANGE_KEYS))
        row2.addWidget(group("TRIG", TRIG_KEYS))
        row2.addWidget(group("", SHIFT_KEYS))
        row2.addStretch(1)

        brand = QLabel("<span style='font-size:15px; font-weight:800; color:#2b2d30;'>34401A</span>"
                       "<span style='font-size:11px; color:#5d5b56;'>&nbsp;&nbsp;6½ DIGIT MULTIMETER</span>")
        sub = QLabel("CareLite GPIB Remote Panel")
        sub.setStyleSheet("font-size:10px; color:#77756f;")
        head = QHBoxLayout(); head.addWidget(brand); head.addStretch(1); head.addWidget(sub)

        center = QVBoxLayout(); center.setSpacing(8)
        center.addLayout(head)
        center.addWidget(self.vfd)
        center.addSpacing(2)
        center.addLayout(row1)
        center.addLayout(row2)

        # 左下：連線鍵（取代 Power 開關）
        self.bt_connect = ConnectButton()
        self.bt_connect.setToolTip("連線／中斷連線 34401A")
        self.bt_connect.clicked.connect(self.connect_clicked.emit)
        self.lb_status = QLabel("未連線")
        self.lb_status.setAlignment(Qt.AlignCenter)
        self.lb_status.setWordWrap(True)
        self.lb_status.setFixedWidth(118)
        self.lb_status.setStyleSheet("font-size:10px; color:#55534e;")
        left = QVBoxLayout(); left.setSpacing(6)
        left.addStretch(1)
        left.addWidget(self.bt_connect, 0, Qt.AlignHCenter)
        left.addWidget(self.lb_status, 0, Qt.AlignHCenter)
        left.addSpacing(18)

        self.terminals = TerminalBlock()
        right = QVBoxLayout()
        right.addStretch(1)
        right.addWidget(self.terminals)
        right.addSpacing(6)

        h = QHBoxLayout(self)
        h.setContentsMargins(18, 12, 18, 10)
        h.setSpacing(18)
        h.addLayout(left)
        h.addLayout(center, 1)
        h.addLayout(right)

    def set_connection(self, state: str, text: str):
        """state：off / busy / on。"""
        self.bt_connect.set_state(state)
        self.lb_status.setText(text)

    def _pressed(self, code: str, scode: str):
        if code == "SHIFT" and not self.shift:
            self.shift = True
            self.vfd.set_ann("Shift", True)
            return
        resolved = scode if self.shift else code
        self.shift = False
        self.vfd.set_ann("Shift", False)
        self.key.emit(resolved)
