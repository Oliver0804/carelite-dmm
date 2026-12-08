import pytest

from carelite_dmm.zero import ZeroStore


def test_capture_persist_and_apply(tmp_path):
    p = tmp_path / "z.json"
    z = ZeroStore(p)
    e = z.capture("OHM2", [0.211, 0.212, 0.210, 0.211], nplc=10)
    assert abs(e.offset - 0.211) < 1e-6 and e.n == 4
    z2 = ZeroStore(p)                       # 重新載入（模擬下次開機）
    assert abs(z2.offset("OHM2") - 0.211) < 1e-6
    assert z2.offset("OHM4") == 0.0         # 沒擷取的功能不扣
    z2.set_enabled(False)
    assert ZeroStore(p).offset("OHM2") == 0.0
    z3 = ZeroStore(p); z3.set_enabled(True); z3.clear("OHM2")
    assert ZeroStore(p).offset("OHM2") == 0.0


def test_capture_rejects_not_shorted_and_overload(tmp_path):
    z = ZeroStore(tmp_path / "z.json")
    with pytest.raises(ValueError, match="沒有短路"):
        z.capture("OHM2", [1000.1, 1000.2, 1000.0], nplc=10)
    with pytest.raises(ValueError, match="OVLD"):
        z.capture("OHM4", [9.9e37, 9.9e37, 9.9e37], nplc=10)
    with pytest.raises(ValueError, match="不支援"):
        z.capture("ACV", [0.0, 0.0, 0.0], nplc=10)
    assert not (tmp_path / "z.json").exists()   # 失敗時不寫檔
