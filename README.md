# CareLite DMM

> Cross-platform desktop app + MCP server for the **HP/Agilent 34401A** multimeter over a low-cost **MeterCare / CareLite** USB-GPIB adapter (also Prologix / AR488 compatible). 34401A-style front panel, small-signal settings, filtering, statistics, CSV logging, persistent zero offsets, and AI control via MCP.


跨平台（Windows / macOS / Linux）GUI 工具，透過 **MeterCare / CareLite USB-GPIB 轉接卡**（或 Prologix、AR488 相容卡）讀取 **Agilent / HP 34401A** 的量測數據。

![實機畫面：CareLite + HP 34401A](docs/screenshot-hardware.png)

<sub>實機畫面：CareLite 轉接卡 + HP 34401A，表筆短路量測 DC 電壓（1000 V 量程）。</sub>

## 功能

### 仿 34401A 前面板
- **VFD 顯示器**：14 段字型帶未點亮段的殘影，依量程和位數固定小數位（例如 100 mV 量程 6½ 位 → `+004.1700 mVDC`）
- **狀態指示燈**：`*`（取樣）、Adrs、Rmt、Man、Trig、Hold、Mem、Math、ERROR、Shift、4W、)))、▶|
- **按鍵**：配置參照實機，藍色 **Shift** 第二功能

| 鍵 | 功能 | Shift + 鍵 |
|---|---|---|
| DC V / AC V / Ω 2W / Freq / Cont | 切換量測功能 | DC I / AC I / Ω 4W / Period / ▶\| |
| Null | 歸零（相對值） | dB |
| Min Max | 重新開始 MIN/MAX/AVG 統計 | dBm |
| ◀ ▶ | 切換 VFD 顯示：讀值 / MIN / MAX / AVG / SDEV / N | Menu On/Off（顯示或隱藏參數面板）/ Recall（讀取錯誤佇列） |
| ▼ ▲ Auto/Man | 量程下降 / 上升 / 自動 | 4½ / 5½ / 6½ 位 |
| Single | 單次觸發 | Auto/Hold（連續擷取 / 暫停） |
| Shift | — | Local（交還面板控制） |
| 連線鍵（左下，取代 Power） | 連線 / 中斷連線，狀態燈：灰＝未連線、黃閃＝連線中、綠＝已連線 | |

### 小訊號量測參數（儀器端）
- **積分時間** 0.02 / 0.2 / 1 / 10 / 100 NPLC
- **自動歸零** ON / OFF / ONCE
- **輸入阻抗** 10 MΩ 或 >10 GΩ（DCV 100 mV / 1 V / 10 V 量程；量測高阻抗訊號源時避免負載誤差）
- **AC 濾波器** 3 / 20 / 200 Hz
- **頻率閘門時間** 10 ms / 100 ms / 1 s
- **觸發延遲**
- **每點取樣數**：儀器連續取 N 筆，由 34401A 內建的 AVERage 運算平均後只回傳一個值
- **關閉儀器面板顯示**，可以稍微加快讀取
- **快速預設**：一般量測、小訊號 / 高精度、低頻 AC、快速擷取

### 電腦端處理
- **數位濾波**：移動平均、移動中位數、指數平均（EMA），可設定跳動重置門檻
- **離群值剔除**：Hampel 濾波（以中位數 ± k × MAD 估計），被剔除的點會在圖上標紅
- **數學運算**：Null、dB（相對）、dBm（可選參考阻抗）、Min/Max
- **統計**：平均、標準差、ppm 穩定度、最小、最大、峰峰值、剔除數、取樣速率
- **圖表**：趨勢圖（原始 + 濾波後 + 平均線），直方圖附常態分布擬合
- **CSV**：可以事後匯出（檔頭含完整量測設定），也可以在擷取時即時寫入

### 其他
- SCPI 主控台：`?` 結尾的指令會讀回應，`++` 開頭的指令直接送給轉接卡
- 內建 34401A 模擬器，沒有接硬體也能操作

## 畫面

| 直方圖：讀值分布＋常態分布擬合 | 歸零校正：扣除表筆電阻、離群值標紅 |
|---|---|
| ![直方圖](docs/screenshot-histogram.png) | ![歸零校正](docs/screenshot-zero.png) |

| 內建使用說明（快速入門、面板按鍵、指示燈、小訊號技巧、常見問題） |
|---|
| ![使用說明](docs/screenshot-help.png) |

<sub>直方圖與歸零校正兩張是用內建模擬器產生的畫面（左下角顯示「模擬器」）。</sub>

## 安裝與執行

```bash
git clone https://github.com/Oliver0804/carelite-dmm.git
cd carelite-dmm
```

需要 [uv](https://docs.astral.sh/uv/)（會自動下載 Python 3.12）：

```bash
uv sync
uv run carelite-dmm            # GUI（macOS 也可在 Finder 雙擊 run.command）
uv run carelite-dmm-cli --list # 列出串口
uv run carelite-dmm-cli --addr 15 -n 5   # 命令列連線測試（位址依儀器面板）
uv run carelite-dmm-cli --sim            # 模擬器
```

不用 uv 的話：`pip install pyserial PySide6-Essentials pyqtgraph` 後執行 `python -m carelite_dmm`。

Windows 需先安裝 STM32 VCP 驅動（Win10 以上通常不用），驅動放在上游 repo 的 `FW/VCP Driver/`。

### 打包成單一執行檔（選用）

```bash
uv run --with pyinstaller pyinstaller -w -n CareLiteDMM carelite_dmm/__main__.py
```

PyInstaller 不能跨平台編譯，要在哪個系統用，就在哪個系統上打包。

## 34401A 端設定

1. 按 `Shift` + `I/O Menu`，把 **INTERFACE** 設為 `HP-IB / 488`（不能是 RS-232）
2. **HP-IB ADDR** 出廠預設是 `22`，但**一定要看面板實際顯示的值**（這台是 `15`），GUI 的 GPIB 位址要跟這裡一致
3. **LANGUAGE** 設為 `SCPI`

## 歸零校正（開機自動套用）

34401A 關機後不會記住 Null 值，所以把「表筆短路時的讀值」存到電腦上，每次連線（GUI 或 MCP）都會自動扣除。

- **GUI**：側欄「④ 歸零校正」→ 表筆短路 → 按「表筆已短路 → 擷取歸零」。可以隨時清除或停用。
- **MCP**：`dmm_zero_capture` / `dmm_zero_status` / `dmm_zero_clear`；`dmm_read` 會自動扣除，並在 `zero_offset` 欄位註明扣了多少。
- **支援的項目**：Ω 2W（主要用來扣掉表筆電阻，約 0.2 Ω）、Ω 4W、DC V、DC I。
- **防呆**：讀值太大（例如 2 線超過 5 Ω）代表表筆沒有短路，會拒絕存檔。
- **儲存位置**：macOS `~/Library/Application Support/carelite-dmm/zero_offsets.json`、Windows `%APPDATA%\carelite-dmm\`、Linux `~/.config/carelite-dmm/`。
- 換表筆或重新夾線後請重新歸零：接觸電阻會改變，實測 2 線兩次相差約 17 mΩ。

這不是 34401A 的儀器校準。儀器校準需要標準器和校準密碼，本程式不會去動。

## MCP：讓 AI 助理直接操作儀器

`carelite-dmm-mcp` 是一個 MCP（Model Context Protocol）伺服器，Claude Code 等 AI 助理可以透過它連線、設定與讀取 34401A。

註冊到 Claude Code：

```bash
git clone https://github.com/Oliver0804/carelite-dmm.git
cd carelite-dmm && uv sync
claude mcp add carelite-dmm -s user -- uv --directory "$(pwd)" run carelite-dmm-mcp
```

提供的工具：

| 工具 | 用途 |
|---|---|
| `dmm_list_ports` | 列出串口 |
| `dmm_connect` | 連線（預設位址 15、自動找 CareLite；`adapter="sim"` 用模擬器） |
| `dmm_configure` | 設定量測項目、量程、NPLC、自動歸零、輸入阻抗、AC 濾波器、閘門時間、每點取樣數、觸發延遲 |
| `dmm_read` | 讀 N 筆（可設間隔），回傳讀值與統計（平均、標準差、ppm、最小、最大、峰峰值） |
| `dmm_status` / `dmm_disconnect` | 查詢狀態／中斷連線（恢復面板顯示並交還 Local） |
| `dmm_zero_capture` / `dmm_zero_status` / `dmm_zero_clear` | 歸零校正：表筆短路擷取／查詢／清除（自動套用到 `dmm_read`） |
| `dmm_check_errors` / `dmm_reset` | 讀出並清空錯誤佇列／`*RST` |
| `dmm_scpi` | 進階：直接送 SCPI（限 60 字元、禁止 `++` 轉接卡指令） |

使用範例（對 AI 說）：「用 34401A 量一下這顆電阻，4 線、高精度，讀 20 筆給我平均和 ppm」。

注意：串口以獨佔模式開啟，**GUI 連線中時 MCP 無法使用，反之亦然**，請先在其中一邊中斷連線。

## 字型授權

VFD 字型使用 [DSEG](https://github.com/keshikan/DSEG)（DSEG14 Classic Bold），授權為 SIL Open Font License 1.1，授權全文見 `carelite_dmm/fonts/DSEG-LICENSE.txt`。

## 測試

```bash
uv run --with pytest pytest -q   # 含 MCP stdio 往返測試（使用模擬器）
```

## CareLite 韌體的特性與注意事項

韌體原始碼：<https://github.com/OpenhimerLab/CareLite-GPIB>（`FW/Src/parser.c`，版本 1.90）

實測環境：CareLite 1.90 + HP 34401A（fw 11-5-2），macOS。10 種量測功能都已在實機上驗證過。

| 項目 | 說明 |
|---|---|
| **行尾** | 必須送 `\r\n`。只送 `\n` 時，`++auto` 這類指令不會回應 |
| **位址設錯會卡死** | 對沒有裝置的 GPIB 位址寫入 SCPI，韌體會卡在握手（沒有逾時機制），之後連 `++mode` 都不回，只能拔插 USB。連不上時，先檢查儀器面板上的實際位址 |
| `++eoi` | 回應印的是錯的變數（`++eoi 1` 會回 `++eoi 0`），不影響功能 |
| **64 bytes 上限（送出）** | 每行指令超過一個 USB 封包（64 bytes，含 CRLF）會被截斷：儀器收到半行指令會報錯，剩下的半行又被轉接卡當成新指令，最後卡死。傳輸層會拒絕送出超過 60 字元的行 |
| **64 bytes 上限（回傳）** | 回應超過 64 bytes 時，後段資料會遺失，而且讀不回來。所以「每點取樣數 > 1」改用儀器內建的 `CALC:FUNC AVER` 計算平均，只回傳一個值 |
| 連續寫入 | 逐行快速送出設定時，轉接卡偶爾會把指令重送一次（例如 `CONF?` 被執行兩次），造成 -410 Query INTERRUPTED。所以設定改成合併為短的複合指令，每行結尾用 `*OPC?` 同步，再用 `CONF?` 回讀確認 |
| 中斷程式 | 程式在等待 GPIB 回應時被強制結束，轉接卡會卡在讀取中，只能拔插 USB。重開 34401A 前，請先在 GUI 中斷連線 |
| `++ver`、`++help` | 韌體裡被註解掉了，不會回應，所以用 `++mode` 判斷轉接卡是否活著 |
| `++eos` | 只接受 0 或 1，和 Prologix 的 0–3 不同 |
| `++read` | 會忽略參數 |
| `++online`、`++info`、`CARE?` | 原始碼裡有，但實測沒有回應，所以 `++online` 檢查預設關閉 |

## 授權與聲明

- 程式碼：MIT License（見 `LICENSE`）
- VFD 字型 DSEG：SIL Open Font License 1.1
- 本專案與 Keysight / Agilent / HP 無關。34401A 是其各自擁有者的商標，前面板只是仿照操作方式繪製的介面，方便遠端操作。
- CareLite 硬體與韌體資訊參考 [OpenhimerLab/CareLite-GPIB](https://github.com/OpenhimerLab/CareLite-GPIB)。
- 使用本軟體操作儀器的風險由使用者自負；量測電流或高電壓時請注意接線與安全。
