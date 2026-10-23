import importlib.util
import pathlib

_p = pathlib.Path(__file__).resolve().parents[1] / "markets" / "tw" / "daytrade_real.py"
_spec = importlib.util.spec_from_file_location("daytrade_real", _p)
dr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dr)


def _days(n, start=1):
    return ["2026-09-%02d" % d for d in range(start, start + n)]


def _fake(close0):
    def fetch(code):
        out = {}
        for i, d in enumerate(_days(30)):
            c = close0 + i
            out[d] = {"open": c - 1, "high": c + 2, "low": c - 2, "close": c,
                      "volume": 5_000_000}
        return out
    return fetch


ROWS = [("2330", "台積電", 900000.0, "半導體業", "TSMC", "tse"),
        ("6488", "環球晶", 1200.0, "半導體業", "GW", "otc")]


def test_bundle_shape_and_units():
    b = dr.build_bundle(ROWS, _fake(100))
    assert b["asof"] == "2026-09-30" and len(b["dates"]) == 30
    assert [s["c"] for s in b["stocks"]] == ["2330", "6488"]
    bar = b["stocks"][0]["d"][0]
    assert bar == [99.0, 102.0, 98.0, 100.0, 5000]      # 股 → 張
    assert b["stocks"][1]["m"] == "otc"


def test_bundle_caps_days_and_drops_thin_stocks():
    def fetch(code):
        if code == "2330":
            return {d: {"open": 10, "high": 11, "low": 9, "close": 10, "volume": 1000}
                    for d in ["2026-%02d-%02d" % (m, d) for m in (7, 8, 9) for d in range(1, 29)]}
        return {"2026-09-01": {"open": 1, "high": 1, "low": 1, "close": 1, "volume": 1}}
    b = dr.build_bundle(ROWS, fetch, max_days=60)
    assert len(b["dates"]) == 60
    assert [s["c"] for s in b["stocks"]] == ["2330"]


def test_bad_bars_are_rejected_or_repaired():
    assert dr._bar({"open": 0, "high": 1, "low": 1, "close": 1}) is None
    fixed = dr._bar({"open": 10, "high": 9, "low": 11, "close": 10, "volume": 2000})
    assert fixed[1] >= fixed[0] and fixed[2] <= fixed[0]


def test_default_sim_date_is_latest_day_before_today():
    dates = ["2026-10-20", "2026-10-21", "2026-10-22"]
    assert dr.default_sim_date(dates, "2026-10-23") == "2026-10-22"
    assert dr.default_sim_date(dates, "2026-10-22") == "2026-10-21"   # 今天的資料不拿來當預設
    assert dr.default_sim_date(dates, "2026-10-01") == "2026-10-20"
    assert dr.default_sim_date([], "2026-10-23") == ""


def test_bundle_covers():
    b = {"asof": "2026-10-22"}
    assert dr.bundle_covers(b, "2026-10-22") and not dr.bundle_covers(b, "2026-10-23")
    assert not dr.bundle_covers(None, "2026-10-22")
