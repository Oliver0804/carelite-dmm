# CareLite DMM

跨平台（Windows / macOS / Linux）GUI 工具，透過 **MeterCare / CareLite USB-GPIB 轉接卡**（或 Prologix、AR488 相容卡）讀取 **Agilent / HP 34401A** 的量測數據。

![](docs/screenshot.png)

## 功能

- 自動偵測串口，CareLite 排第一順位
- 支援 DCV / ACV / 2W・4W 電阻 / DCI / ACI / 頻率 / 週期 / 通斷 / 二極體
- 可選量程、NPLC 積分時間
- 單次讀取、定時連續擷取（可設筆數上限），即時趨勢圖
- 統計：平均、標準差（含 ppm）、最小、最大、峰峰值
- 匯出 CSV，也可以在擷取時即時寫入 CSV（長時間記錄不怕當機遺失）
- SCPI 主控台：`?` 結尾的指令會讀回應，`++` 開頭的指令直接送給轉接卡
- 內建 34401A 模擬器，沒有接硬體也能操作

## 安裝與執行

需要 [uv](https://docs.astral.sh/uv/)（會自動下載 Python 3.12）：

```bash
uv sync
uv run carelite-dmm            # GUI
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

## CareLite 韌體的特性與注意事項

韌體原始碼：<https://github.com/OpenhimerLab/CareLite-GPIB>（`FW/Src/parser.c`，版本 1.90）

實測環境：CareLite 1.90 + HP 34401A（fw 11-5-2），macOS。10 種量測功能都已在實機上驗證過。

| 項目 | 說明 |
|---|---|
| **行尾** | 必須送 `\r\n`。只送 `\n` 時，`++auto` 這類指令不會回應 |
| **位址設錯會卡死** | 對沒有裝置的 GPIB 位址寫入 SCPI，韌體會卡在握手（沒有逾時機制），之後連 `++mode` 都不回，只能拔插 USB。連不上時，先檢查儀器面板上的實際位址 |
| `++eoi` | 回應印的是錯的變數（`++eoi 1` 會回 `++eoi 0`），不影響功能 |
| 連續寫入 | 多行 SCPI 擠在同一個 USB 封包時，偶爾會漏掉一行。所以每行寫入後間隔 30 ms，設定完再用 `CONF?` 回讀確認 |
| `++ver`、`++help` | 韌體裡被註解掉了，不會回應，所以用 `++mode` 判斷轉接卡是否活著 |
| `++eos` | 只接受 0 或 1，和 Prologix 的 0–3 不同 |
| `++read` | 會忽略參數 |
| `++online [addr]` | 原始碼裡有，但實際燒錄的韌體不一定支援 |
| `CARE?`、`CARE_TEMP?` | 自訂指令，回傳時間戳或 DS18B20 溫度 |
| `++online`、`++info`、`CARE?` | 實測沒有回應，所以 `++online` 檢查預設關閉 |
