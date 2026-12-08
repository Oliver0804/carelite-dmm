import math

from carelite_dmm.gui import guess_range, vfd_format
from carelite_dmm.instrument import MeasSettings
from carelite_dmm.processing import FilterSettings, MathState, RunningStats, SoftFilter, apply_math


def test_vfd_format_fixed_range_digits():
    s = MeasSettings(func="DCV", rng=0.1, nplc=10)          # 100 mV 量程、6½ 位
    assert vfd_format(0.00417, s) == ("+004.1700", "mVDC")
    s = MeasSettings(func="DCV", rng=10, nplc=10)           # 10 V 量程
    assert vfd_format(4.170005, s) == ("+04.17000", "VDC")
    s = MeasSettings(func="DCV", rng=1000, nplc=0.02)       # 1000 V 量程、4½ 位
    assert vfd_format(230.4, s) == ("+0230.4", "VDC")
    s = MeasSettings(func="OHM2", rng=1e3, nplc=10)
    assert vfd_format(1000.12, s) == ("+1.000120", "kOHM")


def test_vfd_format_autorange_and_overload():
    s = MeasSettings(func="DCV", rng=None, nplc=10)
    assert guess_range(s.function, 0.0042) == 0.1
    assert guess_range(s.function, 11.5) == 10        # 20% 超量程
    assert vfd_format(9.9e37, s)[0] == "OVLD"
    assert vfd_format(-1.5, s) == ("-01.50000", "VDC")


def test_vfd_format_db():
    s = MeasSettings(func="ACV")
    assert vfd_format(-3.0103, s, "dB") == ("-3.010", "dB")


def test_moving_average_and_median():
    f = SoftFilter(FilterSettings(mode="moving", window=4))
    out = [f.process(x)[0] for x in (1, 2, 3, 4, 5)]
    assert out == [1, 1.5, 2, 2.5, 3.5]
    f = SoftFilter(FilterSettings(mode="median", window=3))
    out = [f.process(x)[0] for x in (1, 100, 2, 3)]
    assert out[-1] == 3 and out[2] == 2


def test_hampel_rejects_spike():
    f = SoftFilter(FilterSettings(mode="none", outlier=True, outlier_k=4))
    vals = [1.0, 1.01, 0.99, 1.0, 1.02, 0.98, 1.0, 50.0, 1.0]
    res = [f.process(v) for v in vals]
    assert res[7][1] is True and res[7][0] != 50.0
    assert f.rejected == 1
    assert not any(r[1] for i, r in enumerate(res) if i != 7)


def test_ema_converges():
    f = SoftFilter(FilterSettings(mode="ema", ema_tau=2))
    for _ in range(50):
        y, _ = f.process(10.0)
    assert abs(y - 10.0) < 1e-9


def test_math_null_db_dbm():
    m = MathState(mode="null")
    assert apply_math(m, 1.5)[0] == 0.0
    assert math.isclose(apply_math(m, 1.75)[0], 0.25)
    m = MathState(mode="db")
    apply_math(m, 1.0)
    assert math.isclose(apply_math(m, 0.5)[0], -6.0206, abs_tol=1e-3)
    m = MathState(mode="dbm", dbm_ref_ohm=600)
    v, u = apply_math(m, 0.7746)       # 0.7746 V @600Ω ≈ 0 dBm
    assert u == "dBm" and abs(v) < 0.01


def test_running_stats():
    s = RunningStats()
    for x in (1, 2, 3, 4):
        s.add(x)
    assert s.n == 4 and s.mean == 2.5 and math.isclose(s.std, 1.2909944, rel_tol=1e-6)
    assert s.min == 1 and s.max == 4


def test_write_synced_splits_lines_under_buffer_limit():
    from carelite_dmm.instrument import Agilent34401A

    class Fake:
        def __init__(self):
            self.q = []

        def query(self, cmd, timeout=3.0):
            self.q.append(cmd)
            return "1"

    f = Fake()
    d = Agilent34401A(f)
    cmds = ["CONF:VOLT:DC AUTO", "VOLT:DC:NPLC 100", "ZERO:AUTO ON", "INP:IMP:AUTO ON",
            "TRIG:DEL:AUTO ON", "SAMP:COUN 1", "DISP ON", "*CLS"]
    d.write_synced(cmds)
    assert all(len(q) <= 56 for q in f.q) and all(q.endswith(";*OPC?") for q in f.q)
    joined = ";".join(q[: -len(";*OPC?")] for q in f.q)
    for c in cmds:
        assert c in joined
    assert ";:*CLS" not in joined


def test_multi_sample_uses_instrument_average_and_short_lines():
    from carelite_dmm.instrument import Agilent34401A
    from carelite_dmm.transport import MAX_LINE, SimTransport

    t = SimTransport()
    d = Agilent34401A(t)
    d.apply(MeasSettings(func="DCV", nplc=0.02, samples=20))
    vals = d.read_block()
    assert len(vals) == 1 and 4.9 < vals[0] < 5.1
    assert len(Agilent34401A.AVG_QUERY) <= MAX_LINE
    d.apply(MeasSettings(func="DCV", nplc=0.02, samples=1))
    assert len(d.read_block()) == 1
