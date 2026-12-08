"""MCP 伺服器：讓 AI 助理（Claude Code 等）直接操作 34401A。

啟動（stdio）：uv --directory <專案路徑> run carelite-dmm-mcp
註冊到 Claude Code：claude mcp add carelite-dmm -- uv --directory <專案路徑> run carelite-dmm-mcp

串口以獨佔模式開啟：GUI 連線中時，MCP 會收到「串口正被其他程式使用」的錯誤，反之亦然。
"""

from __future__ import annotations

import atexit
import functools
import math
import threading
import time
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from .instrument import CONF_TAG, FUNC_BY_KEY, OVERLOAD, Agilent34401A, MeasSettings
from .processing import RunningStats
from .zero import ZERO_LABELS, ZERO_LIMITS, ZeroStore
from .transport import MAX_LINE, PrologixLikeTransport, SimTransport, Transport, TransportError, list_serial_ports

INSTRUCTIONS = """\
控制透過 CareLite（MeterCare Lite）USB-GPIB 轉接卡連接的 Agilent/HP 34401A 六位半數位電錶。

建議流程：
1. dmm_connect（預設位址 15、自動挑選 CareLite 串口；沒接硬體時 adapter="sim" 可用模擬器）
2. dmm_configure 設定量測項目與精度（小訊號：nplc=100、autozero="ON"、high_impedance=True）
3. dmm_read 讀值（可多筆，會回傳統計）
4. 用完呼叫 dmm_disconnect，讓儀器回到面板操作

歸零校正（零點偏移）：
- 已儲存的歸零值會自動從 dmm_read 的讀值扣除（回傳的 zero_offset 欄位會註明扣了多少）。
- 要重新歸零：先請使用者把表筆短路（4 線要 HI/LO 與 Sense 一起短路），確認後再呼叫 dmm_zero_capture。
- 支援 OHM2、OHM4、DCV、DCI。

安全注意：
- GPIB 位址必須與儀器相同，填錯會讓轉接卡卡死（需要使用者手動拔插 USB）。
- 不要在讀值途中反覆中斷；若工具回報「轉接卡沒有回應」，請使用者拔插轉接卡 USB。
- 量測電流時使用者需把紅色表筆改插 I 端子；量電阻前待測物需斷電。下指令前若不確定接線，先詢問使用者。
- GUI 連線中時本伺服器無法使用串口（反之亦然），請使用者先在 GUI 中斷連線。
"""

mcp = MCPServer(name="carelite-dmm", title="34401A 數位電錶（CareLite GPIB）", instructions=INSTRUCTIONS)

FunctionName = Literal["DCV", "ACV", "OHM2", "OHM4", "DCI", "ACI", "FREQ", "PER", "CONT", "DIOD"]

MAX_READ_SECONDS = 300.0


class Device:
    """單一儀器連線，所有工具呼叫串行化。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.t: Transport | None = None
        self.dmm: Agilent34401A | None = None
        self.idn = ""
        self.port = ""
        self.adapter = ""

    def need(self) -> Agilent34401A:
        if not self.dmm:
            raise TransportError("尚未連線，請先呼叫 dmm_connect。")
        return self.dmm

    def close(self):
        if self.t:
            try:
                if self.dmm:
                    self.dmm.write_synced(["DISP ON", "CALC:STAT OFF", "SAMP:COUN 1"])
                self.t.go_local()
            except Exception:  # noqa: BLE001
                pass
            self.t.close()
        self.t = self.dmm = None
        self.idn = ""


dev = Device()
zeros = ZeroStore()
atexit.register(dev.close)


def _settings_dict(s: MeasSettings) -> dict[str, Any]:
    f = s.function
    return {
        "function": s.func,
        "function_label": f.label,
        "unit": f.unit,
        "range": s.rng if s.rng else "auto",
        "nplc": s.nplc if f.has_nplc else None,
        "autozero": s.autozero if f.has_autozero else None,
        "high_impedance": s.hi_z if f.key == "DCV" else None,
        "ac_filter_hz": s.ac_filter if f.key in ("ACV", "ACI") else None,
        "aperture_s": s.aperture if f.key in ("FREQ", "PER") else None,
        "trigger_delay_s": s.trig_delay if s.trig_delay is not None else "auto",
        "samples_per_point": s.samples,
        "front_panel_display": s.display,
        "estimated_seconds_per_point": round(s.est_sample_time() * s.samples, 3),
    }


def _ok_err(e: str) -> bool:
    return not e or e.startswith("+0")


def _expected(fn):
    """把可預期的錯誤（參數不合法、轉接卡無回應等）轉成 ToolError。

    mcp 2.x 只會把 ToolError 的訊息傳給 AI；其他例外會被當成崩潰，只回傳通用訊息，
    AI 就無法得知原因並自行修正參數。
    """
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (ValueError, TransportError) as e:
            raise ToolError(str(e)) from e
    return wrapper


# ---------------------------------------------------------------- 工具
@mcp.tool()
@_expected
def dmm_list_ports() -> list[dict[str, str]]:
    """列出電腦上的串口。CareLite 轉接卡的描述通常是「Care Lite ComPort」，會排在最前面。"""
    return [{"port": dev_, "description": desc} for dev_, desc in list_serial_ports()]


@mcp.tool()
@_expected
def dmm_connect(
    address: Annotated[int, Field(ge=1, le=30, description="34401A 的 GPIB 位址（面板 I/O MENU → HP-IB ADDR）")] = 15,
    port: Annotated[str | None, Field(description="串口路徑；省略則自動挑選 CareLite")] = None,
    adapter: Annotated[Literal["carelite", "prologix", "sim"],
                       Field(description="轉接卡類型；sim = 模擬器（沒有硬體時測試用）")] = "carelite",
) -> dict[str, Any]:
    """連線到 34401A，回傳儀器識別字串與目前設定。連線後儀器進入遠端模式（面板亮 Rmt）。"""
    with dev.lock:
        dev.close()
        if adapter == "sim":
            t: Transport = SimTransport(address)
            port = "(simulator)"
        else:
            if not port:
                ports = list_serial_ports()
                care = [p for p, d in ports if "care" in d.lower()]
                if not care:
                    raise TransportError("找不到 CareLite 串口，請確認轉接卡已插上，或用 dmm_list_ports 查看並指定 port。")
                port = care[0]
            t = PrologixLikeTransport(port, address, adapter)
        t.open()
        try:
            d = Agilent34401A(t)
            idn = d.idn()
            if not idn:
                raise TransportError("*IDN? 沒有回應，請確認 GPIB 位址。")
            d.write_synced(["*CLS"])
            d.apply(MeasSettings())
        except Exception:
            t.close()
            raise
        dev.t, dev.dmm, dev.idn, dev.port, dev.adapter = t, d, idn, port, adapter
        return {"connected": True, "idn": idn, "port": port, "address": address,
                "settings": _settings_dict(d.s)}


@mcp.tool()
@_expected
def dmm_disconnect() -> dict[str, Any]:
    """中斷連線：恢復面板顯示、關閉儀器端平均，並把儀器交還面板操作（Local）。"""
    with dev.lock:
        was = dev.dmm is not None
        dev.close()
        return {"disconnected": was}


@mcp.tool()
@_expected
def dmm_status() -> dict[str, Any]:
    """查詢連線狀態與目前的量測設定。"""
    with dev.lock:
        if not dev.dmm:
            return {"connected": False}
        return {"connected": True, "idn": dev.idn, "port": dev.port, "adapter": dev.adapter,
                "settings": _settings_dict(dev.dmm.s)}


@mcp.tool()
@_expected
def dmm_configure(
    function: Annotated[FunctionName, Field(description=(
        "量測項目：DCV 直流電壓、ACV 交流電壓、OHM2 二線電阻、OHM4 四線電阻、DCI 直流電流、"
        "ACI 交流電流、FREQ 頻率、PER 週期、CONT 通斷、DIOD 二極體"))],
    range: Annotated[float | None, Field(description=(
        "量程（基本單位：V、Ω、A）；省略 = 自動量程。DCV: 0.1/1/10/100/1000，ACV: 0.1/1/10/100/750，"
        "OHM: 100~1e8，DCI: 0.01/0.1/1/3，ACI: 1/3"))] = None,
    nplc: Annotated[Literal[0.02, 0.2, 1, 10, 100] | None, Field(description=(
        "積分時間（電源週期數）：越大越準越慢。0.02≈4½位、1≈5½位、10/100≈6½位。只適用 DCV/DCI/OHM"))] = None,
    autozero: Annotated[Literal["ON", "OFF", "ONCE"] | None, Field(description="自動歸零；小訊號建議 ON")] = None,
    high_impedance: Annotated[bool | None, Field(description=(
        "DCV 在 100mV/1V/10V 量程使用 >10GΩ 輸入阻抗（高阻抗訊號源用；表筆空接時讀值會亂飄）"))] = None,
    ac_filter_hz: Annotated[Literal[3, 20, 200] | None, Field(description="AC 濾波器；訊號 <20 Hz 用 3")] = None,
    aperture_s: Annotated[Literal[0.01, 0.1, 1.0] | None, Field(description="FREQ/PER 閘門時間")] = None,
    samples_per_point: Annotated[int | None, Field(ge=1, le=512, description=(
        "每個讀值由儀器連續取樣 N 筆後在儀器內平均（降低雜訊）"))] = None,
    trigger_delay_s: Annotated[float | None, Field(ge=0, le=3600, description="觸發延遲秒數；省略維持目前設定")] = None,
    auto_trigger_delay: Annotated[bool, Field(description="True 時使用儀器自動延遲（忽略 trigger_delay_s）")] = False,
    front_panel_display: Annotated[bool | None, Field(description="儀器面板是否顯示讀值")] = None,
) -> dict[str, Any]:
    """設定量測項目與參數；未指定的參數沿用目前值。設定後會回讀 CONF? 確認並回報儀器錯誤佇列。"""
    with dev.lock:
        d = dev.need()
        f = FUNC_BY_KEY[function]
        if range is not None and f.ranges and range not in f.ranges:
            raise ValueError(f"{function} 的量程只能是 {list(f.ranges)}（或省略代表自動）")
        s = d.s
        kw: dict[str, Any] = {"func": function, "rng": range if f.ranges else None}
        if nplc is not None:
            kw["nplc"] = float(nplc)
        if autozero is not None:
            kw["autozero"] = autozero
        if high_impedance is not None:
            kw["hi_z"] = high_impedance
        if ac_filter_hz is not None:
            kw["ac_filter"] = ac_filter_hz
        if aperture_s is not None:
            kw["aperture"] = float(aperture_s)
        if samples_per_point is not None:
            kw["samples"] = samples_per_point
        if auto_trigger_delay:
            kw["trig_delay"] = None
        elif trigger_delay_s is not None:
            kw["trig_delay"] = trigger_delay_s
        if front_panel_display is not None:
            kw["display"] = front_panel_display
        new = s.copy(**kw)
        est = new.est_sample_time() * new.samples
        if est > 9.0:
            raise ValueError(f"每點預估 {est:.1f} 秒，超過轉接卡 9.99 秒的讀取上限；請降低 nplc 或 samples_per_point。")
        d.apply(new)
        err = d.error()
        return {"applied": _settings_dict(d.s), "confirmed_function": CONF_TAG[function],
                "instrument_error": None if _ok_err(err) else err}


@mcp.tool()
@_expected
def dmm_read(
    count: Annotated[int, Field(ge=1, le=2000, description="讀幾筆")] = 1,
    interval_s: Annotated[float, Field(ge=0, le=60, description="每筆之間的間隔秒數（0 = 儘快）")] = 0.0,
    include_readings: Annotated[bool, Field(description="是否回傳每一筆讀值（筆數多時可關閉，只看統計）")] = True,
) -> dict[str, Any]:
    """依目前設定讀值。回傳讀值（含相對時間）與統計：平均、標準差、ppm、最小、最大、峰峰值。

    超量程的讀值以 null 表示並計入 overload_count。總時間上限 300 秒。
    """
    with dev.lock:
        d = dev.need()
        est = d.s.est_sample_time() * d.s.samples + interval_s + 0.05
        if est * count > MAX_READ_SECONDS:
            raise ValueError(f"預估需要 {est * count:.0f} 秒，超過單次上限 {MAX_READ_SECONDS:.0f} 秒；"
                             "請減少 count 或分次呼叫。")
        zeros.load()
        zoff = zeros.offset(d.func.key)
        st = RunningStats()
        readings: list[dict[str, Any]] = []
        ovl = 0
        t0 = time.monotonic()
        for i in range(count):
            if i and interval_s:
                time.sleep(interval_s)
            v = d.read_block()[0]
            el = round(time.monotonic() - t0, 4)
            if abs(v) >= OVERLOAD:
                ovl += 1
                readings.append({"t": el, "value": None})
            else:
                v -= zoff
                st.add(v)
                readings.append({"t": el, "value": v})
        f = d.func
        out: dict[str, Any] = {
            "function": f.key, "unit": f.unit, "count": count, "overload_count": ovl,
            "elapsed_s": round(time.monotonic() - t0, 3),
            "zero_offset": zoff if zoff else None,
        }
        if st.n:
            ppm = st.ppm
            out["stats"] = {
                "mean": st.mean, "std": st.std, "min": st.min, "max": st.max,
                "peak_to_peak": st.max - st.min,
                "ppm": round(ppm, 3) if ppm is not None and ppm < 1e5 and math.isfinite(ppm) else None,
            }
        if include_readings:
            out["readings"] = readings
        if ovl == count:
            out["note"] = "全部超量程（OVLD）：可能量程太小，或表筆開路（量電阻/通斷時屬正常）。"
        return out


@mcp.tool()
@_expected
def dmm_zero_capture(
    count: Annotated[int, Field(ge=3, le=100, description="取幾筆平均作為歸零值")] = 10,
) -> dict[str, Any]:
    """歸零校正：以「表筆短路」時的讀值作為零點並存到電腦，之後每次連線自動扣除。

    ⚠ 呼叫前必須先請使用者把表筆短路並確認（4 線電阻要 HI/LO 與 Sense HI/LO 一起短路）。
    依目前的量測項目擷取（OHM2 / OHM4 / DCV / DCI），讀值太大時會拒絕儲存。
    """
    with dev.lock:
        d = dev.need()
        f = d.func
        if f.key not in ZERO_LIMITS:
            raise ValueError(f"目前功能 {f.key} 不支援歸零；請先用 dmm_configure 切到 {', '.join(ZERO_LIMITS)}。")
        vals = [d.read_block()[0] for _ in range(count)]
        zeros.load()
        e = zeros.capture(f.key, vals, d.s.nplc, dev.idn)
        return {"function": f.key, "label": ZERO_LABELS[f.key], "unit": f.unit,
                "offset": e.offset, "std": e.std, "n": e.n, "captured": e.captured,
                "saved_to": str(zeros.path), "auto_apply": zeros.enabled}


@mcp.tool()
@_expected
def dmm_zero_status() -> dict[str, Any]:
    """查詢已儲存的歸零值，以及是否自動套用。"""
    zeros.load()
    return {"auto_apply": zeros.enabled, "file": str(zeros.path),
            "offsets": {k: {"label": ZERO_LABELS[k], "unit": FUNC_BY_KEY[k].unit, "offset": e.offset,
                            "std": e.std, "n": e.n, "captured": e.captured}
                        for k, e in zeros.entries.items()}}


@mcp.tool()
@_expected
def dmm_zero_clear(
    function: Annotated[Literal["OHM2", "OHM4", "DCV", "DCI"] | None,
                        Field(description="要清除的功能；省略 = 全部清除")] = None,
    auto_apply: Annotated[bool | None, Field(description="同時設定是否自動套用歸零值")] = None,
) -> dict[str, Any]:
    """清除歸零值，或開關自動套用。"""
    zeros.load()
    if auto_apply is not None:
        zeros.set_enabled(auto_apply)
    if function is not None or auto_apply is None:
        zeros.clear(function)
    return {"auto_apply": zeros.enabled, "remaining": sorted(zeros.entries)}


@mcp.tool()
@_expected
def dmm_check_errors() -> dict[str, Any]:
    """讀出並清空儀器的錯誤佇列（34401A 面板亮 ERROR 時使用）。"""
    with dev.lock:
        d = dev.need()
        errs = []
        for _ in range(20):
            e = d.error()
            if _ok_err(e):
                break
            errs.append(e)
        return {"errors": errs, "count": len(errs)}


@mcp.tool()
@_expected
def dmm_reset() -> dict[str, Any]:
    """把 34401A 重置為出廠量測設定（*RST），並清除錯誤。"""
    with dev.lock:
        d = dev.need()
        d.reset()
        d.apply(MeasSettings())
        return {"reset": True, "settings": _settings_dict(d.s)}


@mcp.tool()
@_expected
def dmm_scpi(
    command: Annotated[str, Field(min_length=1, max_length=MAX_LINE, description=(
        "SCPI 指令。以 ? 結尾會讀回應（回應須短於 64 bytes）。不可用 ++ 轉接卡指令；長度上限 60 字元"))],
) -> dict[str, Any]:
    """進階：直接送 SCPI 指令給 34401A。一般量測請優先用 dmm_configure / dmm_read。"""
    with dev.lock:
        d = dev.need()
        cmd = command.strip()
        if cmd.startswith("++"):
            raise ValueError("不允許轉接卡（++）指令，以免讓轉接卡進入異常狀態。")
        if cmd.rstrip().endswith("?"):
            return {"command": cmd, "response": d.t.query(cmd, 5.0)}
        d.write_synced([cmd])
        err = d.error()
        return {"command": cmd, "sent": True, "instrument_error": None if _ok_err(err) else err}


def main():
    mcp.run("stdio")


if __name__ == "__main__":
    main()
