"""側欄可收合分段、使用說明視窗與新手提示文字。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFrame, QHBoxLayout, QLabel, QTabWidget, QTextBrowser, QToolButton,
    QVBoxLayout, QWidget,
)


class Section(QFrame):
    """可收合的側欄分段：標題列（含摘要）＋內容。"""

    def __init__(self, title: str, content: QWidget, expanded: bool = True, parent=None):
        super().__init__(parent)
        self.setObjectName("Section")
        self.btn = QToolButton()
        self.btn.setObjectName("SectionHeader")
        self.btn.setText(title)
        self.btn.setCheckable(True)
        self.btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.btn.setCursor(Qt.PointingHandCursor)
        self.summary = QLabel("")
        self.summary.setObjectName("SectionSummary")
        self.summary.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 8, 0)
        head.addWidget(self.btn, 1)
        head.addWidget(self.summary)
        self.content = content
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        v.addLayout(head)
        v.addWidget(content)
        self.btn.toggled.connect(self.set_expanded)
        self.btn.setChecked(expanded)
        self.set_expanded(expanded)

    def set_expanded(self, on: bool):
        self.btn.blockSignals(True)
        self.btn.setChecked(on)
        self.btn.blockSignals(False)
        self.btn.setArrowType(Qt.DownArrow if on else Qt.RightArrow)
        self.content.setVisible(on)

    def set_summary(self, text: str):
        self.summary.setText(text)


def hint(text: str) -> QLabel:
    """選項下方的白話說明。"""
    lb = QLabel(text)
    lb.setWordWrap(True)
    lb.setObjectName("Hint")
    return lb


FUNCTION_HINTS = {
    "DCV": "量直流電壓（電池、電源供應器）。紅色表筆接 HI、黑色接 LO。不確定大小就用「自動」量程。",
    "ACV": "量交流電壓（真有效值）。訊號頻率低於 20 Hz 時，請在「精度與速度」把 AC 濾波器設為 3 Hz。",
    "OHM2": "量電阻。⚠ 待測物必須先斷電！紅接 HI、黑接 LO。量 100 Ω 以下的小電阻建議改用 4 線。",
    "OHM4": "4 線電阻：HI/LO 送出電流、Sense HI/LO 量電壓，可扣掉表筆導線電阻，適合精密的小電阻。",
    "DCI": "量直流電流。⚠ 紅色表筆要改插 I 端子（最大 3 A），黑接 LO，電錶必須「串聯」在電路中。",
    "ACI": "量交流電流。⚠ 紅色表筆改插 I 端子（最大 3 A），電錶串聯在電路中。",
    "FREQ": "量訊號頻率，接 HI/LO。閘門時間越長位數越多，但每筆越慢。",
    "PER": "量訊號週期（頻率的倒數），接 HI/LO。",
    "CONT": "通斷測試：電阻小於 10 Ω 時儀器會嗶聲，適合找斷線或短路。待測物必須斷電。",
    "DIOD": "二極體測試：紅接陽極、黑接陰極，正常矽二極體約 0.5–0.8 V，反接或開路顯示 OVLD。",
}

NPLC_HINT = ("積分時間（NPLC）＝每筆量測持續幾個電源週期。數字越大雜訊越低、位數越多，但越慢："
             "0.02 很快但只有 4½ 位；10 是一般建議；100 最準，適合小訊號。")
AZ_HINT = "自動歸零會在每筆量測之間校正偏移，讓小訊號更準。關掉可以快一倍，但讀值會慢慢漂移。"
IMP_HINT = ("量測高阻抗訊號源（如感測器、分壓電路）時選 >10 GΩ，避免電錶本身吃掉電流造成誤差。"
            "⚠ 選 >10 GΩ 時表筆不要空接，空接的讀值會亂飄。")
SAMPLES_HINT = "每點取樣數 N：儀器連續量 N 筆、自己算平均後才回傳一個點，可以降低雜訊。"


HELP_HTML = {
    "快速入門": """
<h2>三個步驟開始量測</h2>
<ol>
<li><b>接好硬體</b>：CareLite 插上電腦 USB，GPIB 線接 34401A 背面的 IEEE-488 接頭，34401A 開機。</li>
<li><b>連線</b>：左側「① 連線」確認 <b>GPIB 位址</b> 跟儀器一致（34401A 面板按 Shift → &gt; 進 I/O MENU，
看 HP-IB ADDR），然後按面板左下角的 <b>連線</b> 鍵。燈變綠就成功了。</li>
<li><b>量測</b>：連線後會自動開始連續量測。按面板上的功能鍵（DC V、AC V、Ω 2W…）切換量測項目，
讀值、趨勢圖與統計會即時更新。</li>
</ol>
<h3>常用操作都在圖表上方的工具列</h3>
<ul>
<li><b>▶ 開始量測 / ❚❚ 暫停</b>：連續讀值或暫停。</li>
<li><b>單次讀取</b>：暫停時讀一筆。</li>
<li><b>● 記錄 CSV</b>：按下後選擇檔案，之後每一筆讀值都會即時寫進檔案；再按一次停止記錄。</li>
<li><b>匯出 CSV</b>：把畫面上目前所有資料存成檔案。<b>清除</b>：清空圖表與統計。</li>
</ul>
<p>想要更準？在「② 量測項目」按 <b>小訊號 / 高精度</b> 預設即可，一鍵設定好積分時間、自動歸零與濾波。</p>
""",
    "面板按鍵": """
<h2>面板按鍵</h2>
<p>按鍵上方的<span style="color:#5b9be0"><b>藍色字</b></span>是第二功能：先按藍色 <b>Shift</b>，
再按該鍵。</p>
<table cellpadding="5" border="0">
<tr><td><b>DC V / AC V / Ω 2W / Freq / Cont</b></td><td>切換量測項目。Shift：DC I / AC I / Ω 4W / Period / 二極體</td></tr>
<tr><td><b>Null</b></td><td>歸零：以目前讀值當作 0，之後顯示相對值（例如扣掉表筆電阻）。再按一次取消。Shift：dB</td></tr>
<tr><td><b>Min Max</b></td><td>重新開始統計最大／最小／平均。Shift：dBm</td></tr>
<tr><td><b>◀ ▶</b></td><td>切換顯示：讀值 → MIN → MAX → AVG → SDEV（標準差）→ N（筆數）</td></tr>
<tr><td><b>▼ ▲</b></td><td>量程下降／上升（進入手動量程，亮 Man）。Shift：4½ / 5½ 位</td></tr>
<tr><td><b>Auto/Man</b></td><td>自動／手動量程切換。Shift：6½ 位</td></tr>
<tr><td><b>Single</b></td><td>讀一筆。Shift：Auto/Hold（開始／暫停連續量測）</td></tr>
<tr><td><b>Shift → Shift</b></td><td>Local：中斷連線，把控制權還給儀器面板</td></tr>
<tr><td><b>連線鍵（左下）</b></td><td>連線／中斷。灰燈＝未連線、黃燈閃＝連線中、綠燈＝已連線</td></tr>
</table>
""",
    "指示燈": """
<h2>VFD 下方的指示燈</h2>
<table cellpadding="5" border="0">
<tr><td><b>*</b></td><td>正在取樣，每讀一筆閃一次</td></tr>
<tr><td><b>Adrs</b></td><td>儀器正在 GPIB 上被點名收發資料（每筆讀值閃一下＝通訊正常）</td></tr>
<tr><td><b>Rmt</b></td><td>遠端模式：儀器由電腦控制，實機面板按鍵被鎖住。按實機 Shift（Local）或中斷連線可解除</td></tr>
<tr><td><b>Man</b></td><td>手動量程（沒亮＝自動量程）</td></tr>
<tr><td><b>Trig</b></td><td>單次觸發中</td></tr>
<tr><td><b>Hold</b></td><td>暫停中，沒有連續量測</td></tr>
<tr><td><b>Mem</b></td><td>正在記錄 CSV</td></tr>
<tr><td><b>Math</b></td><td>數學功能開啟（Null、dB、dBm、Min/Max）</td></tr>
<tr><td><b>ERROR</b></td><td>儀器有錯誤訊息，按 Shift → ▶（Recall）讀出來</td></tr>
<tr><td><b>Shift</b></td><td>下一個按鍵會執行藍色第二功能</td></tr>
<tr><td><b>4W / ))) / ▶|</b></td><td>4 線電阻 / 通斷 / 二極體</td></tr>
</table>
""",
    "小訊號技巧": """
<h2>量測小訊號（µV、mV、低電流）的技巧</h2>
<ol>
<li><b>一鍵預設</b>：在「② 量測項目」按 <b>小訊號 / 高精度</b>。</li>
<li><b>積分時間</b>：10 NPLC 起跳，100 NPLC 最安靜（每筆約 4 秒）。</li>
<li><b>自動歸零 ON</b>：消除電錶內部偏移與溫漂。</li>
<li><b>輸入阻抗 &gt;10 GΩ</b>：訊號源阻抗高時避免負載誤差。</li>
<li><b>Null 歸零</b>：表筆短路後按 Null，可扣掉熱電動勢與表筆偏移。</li>
<li><b>每點取樣數</b>：設 5～20，由儀器先平均再回傳。</li>
<li><b>電腦端濾波</b>：移動平均讓趨勢更平滑；離群值剔除可排除偶發雜訊突波（圖上紅點）。</li>
<li><b>看「穩定度」</b>：以 ppm 表示雜訊相對大小，數字越小越穩。</li>
</ol>
<p>硬體面：使用短而絞合的表筆、遠離變壓器與馬達、量測前讓電錶暖機 1 小時。</p>
""",
    "常見問題": """
<h2>常見問題</h2>
<h3>按連線後一直黃燈 / 顯示「轉接卡沒有回應」</h3>
<p>CareLite 卡死了，<b>拔插一次轉接卡 USB</b> 即可。常見原因：GPIB 位址填錯、量測途中強制關閉程式、
或 34401A 在連線中被關機。<b>要重開 34401A 前，請先按連線鍵中斷。</b></p>
<h3>連線成功但讀不到值 / 連線失敗</h3>
<p>確認 34401A 的 I/O 介面是 <b>HP-IB/488</b>（不是 RS-232），位址與左側設定相同。</p>
<h3>讀值顯示 OVLD</h3>
<p>超出量程：改用「自動」量程或往上換檔（▲）。電阻與通斷在表筆開路時顯示 OVLD 是正常的。</p>
<h3>表筆沒接時電壓亂跳</h3>
<p>正常現象，尤其在 &gt;10 GΩ 輸入阻抗下。把表筆短路或接上待測物就會穩定。</p>
<h3>34401A 面板沒有畫面</h3>
<p>可能「儀器面板顯示」被關閉了：中斷連線、或在實機按 Shift（Local）就會恢復。</p>
<h3>34401A 亮 ERROR</h3>
<p>按面板 Shift → ▶（Recall）讀出錯誤代碼，讀完 ERROR 就會熄滅。</p>
""",
}

HELP_CSS = """
body { color: #dfe3e8; font-size: 13px; line-height: 150%; }
h2 { color: #3fd4c0; font-size: 17px; }
h3 { color: #e4e7eb; font-size: 14px; margin-top: 14px; }
td { vertical-align: top; }
b { color: #ffffff; }
"""


class HelpDialog(QDialog):
    def __init__(self, parent=None, page: str = "快速入門"):
        super().__init__(parent)
        self.setWindowTitle("使用說明")
        self.resize(720, 620)
        tabs = QTabWidget()
        for title, html in HELP_HTML.items():
            tb = QTextBrowser()
            tb.setOpenExternalLinks(True)
            tb.document().setDefaultStyleSheet(HELP_CSS)
            tb.setHtml(html)
            tabs.addTab(tb, title)
        tabs.setCurrentIndex(list(HELP_HTML).index(page) if page in HELP_HTML else 0)
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.button(QDialogButtonBox.Close).setText("關閉")
        bb.rejected.connect(self.close)
        v = QVBoxLayout(self)
        v.addWidget(tabs, 1)
        v.addWidget(bb)
