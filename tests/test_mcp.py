"""透過 stdio 啟動 MCP 伺服器，以真正的 MCP client 呼叫工具（使用模擬器，不需要硬體）。"""
import json
import sys

import anyio
import pytest
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client


def _data(res):
    assert not res.is_error, res.content
    if getattr(res, "structured_content", None):
        sc = res.structured_content
        return sc.get("result", sc)
    return json.loads(res.content[0].text)


async def _run(zero_file):
    import os
    env = dict(os.environ, CARELITE_DMM_ZERO_FILE=str(zero_file))
    params = StdioServerParameters(command=sys.executable, args=["-m", "carelite_dmm.mcp_server"], env=env)
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            tools = {t.name for t in (await s.list_tools()).tools}
            assert {"dmm_connect", "dmm_configure", "dmm_read", "dmm_disconnect", "dmm_scpi"} <= tools

            st = _data(await s.call_tool("dmm_status", {}))
            assert st["connected"] is False

            c = _data(await s.call_tool("dmm_connect", {"adapter": "sim", "address": 15}))
            assert c["connected"] and "34401A" in c["idn"]

            cfg = _data(await s.call_tool("dmm_configure", {"function": "DCV", "nplc": 1, "samples_per_point": 5}))
            assert cfg["applied"]["samples_per_point"] == 5 and cfg["instrument_error"] is None

            rd = _data(await s.call_tool("dmm_read", {"count": 5}))
            assert rd["count"] == 5 and len(rd["readings"]) == 5 and 4.9 < rd["stats"]["mean"] < 5.1

            bad = await s.call_tool("dmm_configure", {"function": "DCV", "range": 7})
            assert bad.is_error and "量程只能是" in bad.content[0].text   # 原因要傳給 AI

            bad = await s.call_tool("dmm_configure", {"function": "DCV", "nplc": 100, "samples_per_point": 100})
            assert bad.is_error and "讀取上限" in bad.content[0].text

            bad = await s.call_tool("dmm_scpi", {"command": "++addr 3"})
            assert bad.is_error and "不允許" in bad.content[0].text  # 禁止轉接卡指令

            d0 = _data(await s.call_tool("dmm_disconnect", {}))
            bad = await s.call_tool("dmm_read", {"count": 1})
            assert bad.is_error and "尚未連線" in bad.content[0].text
            _data(await s.call_tool("dmm_connect", {"adapter": "sim", "address": 15}))

            # 歸零：模擬器的電阻約 1 kΩ（等於「沒短路」）→ 必須拒絕且不存檔
            _data(await s.call_tool("dmm_configure", {"function": "OHM2", "nplc": 1}))
            bad = await s.call_tool("dmm_zero_capture", {"count": 3})
            assert bad.is_error and "沒有短路" in bad.content[0].text
            zs = _data(await s.call_tool("dmm_zero_status", {}))
            assert zs["offsets"] == {} and zs["auto_apply"] is True

            q = _data(await s.call_tool("dmm_scpi", {"command": "*IDN?"}))
            assert "34401A" in q["response"]

            d = _data(await s.call_tool("dmm_disconnect", {}))
            assert d["disconnected"] is True
            return tools


def test_mcp_stdio_roundtrip(tmp_path):
    tools = anyio.run(_run, tmp_path / "zero.json")
    print(sorted(tools))
