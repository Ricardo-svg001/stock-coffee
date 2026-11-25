import os
import sys
import types
import unittest
from datetime import datetime
from unittest import mock

os.environ.setdefault("CACHE_DIR", "/tmp/stock-coffee-top-stocks-test")
os.environ.setdefault("ENABLE_PREFETCH", "0")
os.environ.setdefault("ENABLE_DAILY_UPDATE", "0")
try:
    import holidays  # noqa: F401
except ModuleNotFoundError:
    sys.modules["holidays"] = types.SimpleNamespace(
        country_holidays=lambda *args, **kwargs: {})

import pandas as pd

import app


class TopStocksUniverseTest(unittest.TestCase):
    def test_equity_code_keeps_four_digit_and_drops_warrants(self):
        self.assertTrue(app._is_equity_code("2330"))
        self.assertTrue(app._is_equity_code("6488"))
        # 0050 是四碼 ETF，要靠「不在公司基本資料」排除，不是靠代號長度
        self.assertTrue(app._is_equity_code("0050"))
        self.assertFalse(app._is_equity_code("00631L"))
        self.assertFalse(app._is_equity_code("00411A"))
        self.assertFalse(app._is_equity_code("03001"))
        self.assertFalse(app._is_equity_code("2330A"))

    def test_rank_merges_listed_and_otc_and_excludes_etf(self):
        profiles = {
            "2330": {"shares": 2.59e10, "name": "台積電", "name_en": "TSMC",
                     "industry": "半導體", "market": "tse"},
            "1101": {"shares": 1e10, "name": "台泥", "name_en": "TCC",
                     "industry": "水泥", "market": "tse"},
            "6488": {"shares": 4.33e8, "name": "環球晶", "name_en": "GlobalWafers",
                     "industry": "半導體", "market": "otc"},
            "1240": {"shares": 4.4e7, "name": "茂生農經", "name_en": "MORNSUN",
                     "industry": "農業科技", "market": "otc"},
        }
        closes = {
            "2330": 1200.0,
            "1101": 30.0,
            "6488": 900.0,
            "1240": 55.0,
            "0050": 180.0,
            "00411A": 9.81,
        }
        ranked = app._rank_top_equities(profiles, closes, n=2)
        codes = [row[0] for row in ranked]
        self.assertEqual(codes, ["2330", "6488"])
        self.assertNotIn("1101", codes)
        self.assertNotIn("0050", codes)
        self.assertNotIn("00411A", codes)
        self.assertEqual(ranked[1][5], "otc")

    def test_otc_profile_parser_ignores_non_equity(self):
        rows = [
            {"SecuritiesCompanyCode": "6488", "CompanyAbbreviation": "環球晶",
             "Symbol": "GWC", "SecuritiesIndustryCode": "24",
             "IssueShares": "433000000"},
            {"SecuritiesCompanyCode": "00411A", "CompanyAbbreviation": "ETF",
             "IssueShares": "1000"},
            {"SecuritiesCompanyCode": "00687B", "CompanyAbbreviation": "債券",
             "IssueShares": "1000"},
        ]
        parsed = app._otc_company_profiles(rows)
        self.assertEqual(set(parsed), {"6488"})
        self.assertEqual(parsed["6488"]["market"], "otc")
        self.assertEqual(parsed["6488"]["industry"], "半導體")

    def test_listed_close_map_skips_blank_and_lettered_codes(self):
        rows = [
            {"Code": "2330", "ClosingPrice": "1,200.00"},
            {"Code": "0050", "ClosingPrice": "180"},
            {"Code": "1101", "ClosingPrice": "-"},
            {"Code": "00631L", "ClosingPrice": "10"},
        ]
        self.assertEqual(app._listed_close_map(rows),
                         {"2330": 1200.0, "0050": 180.0})

    def test_mis_uses_otc_prefix_for_otc_codes(self):
        with mock.patch.object(app, "_stock_market",
                               side_effect=lambda c: "otc" if c == "6488" else "tse"):
            captured = {}

            def fake_get(url, params=None, headers=None, timeout=None):
                captured["ex_ch"] = params["ex_ch"]
                resp = mock.Mock()
                resp.json.return_value = {"msgArray": []}
                return resp

            with mock.patch.object(app.requests, "get", side_effect=fake_get):
                app._mis_fetch(["2330", "6488"])
        self.assertEqual(captured["ex_ch"], "tse_2330.tw|otc_6488.tw")

    def test_overlay_otc_closes_only_on_matching_date(self):
        dt = datetime(2026, 9, 4)
        listed = {"2330": 1200.0}
        with mock.patch.object(app, "_tpex_latest_equity_closes",
                               return_value=("2026-09-04", {"6488": 900.0})):
            merged = app._overlay_otc_closes(dt, listed)
        self.assertEqual(merged["2330"], 1200.0)
        self.assertEqual(merged["6488"], 900.0)
        with mock.patch.object(app, "_tpex_latest_equity_closes",
                               return_value=("2026-09-03", {"6488": 900.0})):
            skipped = app._overlay_otc_closes(dt, listed)
        self.assertNotIn("6488", skipped)

    def test_price_history_backfills_otc_from_long_close(self):
        dates = pd.bdate_range("2026-01-02", periods=80)
        listed = pd.Series(range(100, 180), index=dates)
        otc = pd.Series(range(200, 280), index=dates)

        def fake_day(dt):
            key = pd.Timestamp(dt.date())
            if key in listed.index:
                return {"2330": float(listed.loc[key])}
            return None

        with mock.patch.object(app, "_get_day_closes", side_effect=fake_day), \
             mock.patch.object(app, "_stock_market",
                               side_effect=lambda c: "otc" if c == "6488" else "tse"), \
             mock.patch.object(app, "_stock_long_close_cached",
                               return_value=(otc, True)), \
             mock.patch.object(app, "adjust_close_series",
                               side_effect=lambda s, code: s), \
             mock.patch.object(app, "_tpe_now",
                               return_value=datetime(2026, 4, 24, 16, 0)):
            hist = app.get_price_history(["2330", "6488"], sessions=80)
        self.assertIn("2330", hist)
        self.assertIn("6488", hist)
        self.assertGreaterEqual(len(hist["6488"]), 65)

    def test_otc_backfill_keeps_official_as_of(self):
        dates = pd.bdate_range("2026-01-02", periods=80)
        as_of = pd.Timestamp(dates[-1]).normalize()
        listed = pd.Series(range(100, 180), index=dates)
        otc_long = pd.Series(range(200, 279), index=dates[:-1])

        def fake_day(dt):
            key = pd.Timestamp(dt.date()).normalize()
            if key == as_of:
                return {"2330": float(listed.loc[key]), "6488": 999.0}
            if key in listed.index:
                return {"2330": float(listed.loc[key])}
            return None

        with mock.patch.object(app, "_get_day_closes", side_effect=fake_day), \
             mock.patch.object(app, "_stock_market",
                               side_effect=lambda c: "otc" if c == "6488" else "tse"), \
             mock.patch.object(app, "_long_close_raw_from_disk",
                               side_effect=lambda c: otc_long if c == "6488"
                               else pd.Series(dtype=float)), \
             mock.patch.object(app, "adjust_close_series",
                               side_effect=lambda s, code: s), \
             mock.patch.object(app, "_tpe_now",
                               return_value=datetime(as_of.year, as_of.month,
                                                    as_of.day, 16, 0)):
            hist = app.get_price_history(["2330", "6488"], sessions=80)
        self.assertEqual(pd.Timestamp(hist["2330"].index[-1]).normalize(), as_of)
        self.assertEqual(pd.Timestamp(hist["6488"].index[-1]).normalize(), as_of)
        self.assertEqual(float(hist["6488"].loc[as_of]), 999.0)

    def test_top300_return_base_includes_otc(self):
        as_of = pd.Timestamp("2026-09-15")
        idx = pd.bdate_range(end=as_of, periods=80)
        stocks = [
            ("2330", "台積電", 1, "半導體", "TSMC", "tse"),
            ("6488", "環球晶", 1, "半導體", "GWC", "otc"),
            ("1101", "台泥", 1, "水泥", "TCC", "tse"),
        ]
        hist = {code: pd.Series([100.0 + i + n for n in range(80)], index=idx)
                for i, (code, *_rest) in enumerate(stocks)}
        with mock.patch.object(app, "get_top_stocks", return_value=stocks), \
             mock.patch.object(app, "get_price_history", return_value=hist), \
             mock.patch.object(app, "_stitch_latest_otc_closes",
                               side_effect=lambda h, codes=None: h), \
             mock.patch.object(app, "_compute_industry_analysis"), \
             mock.patch.object(app, "_save_cache"):
            data = app._compute_top300_market_stats()
        rows = {int(r["days"]): r for r in data["recent_returns"]["rows"]}
        self.assertEqual(data["universe"], 3)
        self.assertEqual(data["recent_returns"]["as_of"], "2026-09-15")
        self.assertEqual(rows[20]["base"], 3)
        self.assertEqual(rows[60]["base"], 3)

    def test_tpex_keeps_otc_when_markets_map_is_listed_only(self):
        closes = {"6488": 900.0, "2330": 1200.0, "8299": 500.0}
        with mock.patch.object(app, "_load_cache", return_value={"2330": "tse"}):
            kept = app._tpex_keep_otc_closes(closes)
        self.assertEqual(kept["6488"], 900.0)
        self.assertEqual(kept["8299"], 500.0)
        self.assertNotIn("2330", kept)

    def test_tpex_iso_date_passthrough(self):
        self.assertEqual(app._tpex_roc_to_iso("1150915"), "2026-09-15")
        self.assertEqual(app._tpex_roc_to_iso("2026-09-15"), "2026-09-15")

    def test_tpex_refetches_when_cached_date_behind_session(self):
        stale = {"date": "2026-09-14", "closes": {"6488": 880.0}}
        rows = [{"Date": "1150915", "SecuritiesCompanyCode": "6488",
                 "Close": "900"}]
        app._TPEX_FETCH_MEMO.update(expected=None, tried=False)
        with mock.patch.object(app, "_load_cache", return_value=stale), \
             mock.patch.object(app, "_expected_last_session",
                               return_value="2026-09-15"), \
             mock.patch.object(app, "_get_json", return_value=rows), \
             mock.patch.object(app, "_tpex_keep_otc_closes",
                               side_effect=lambda c: c), \
             mock.patch.object(app, "_save_cache") as save:
            date, closes = app._tpex_latest_equity_closes()
        self.assertEqual(date, "2026-09-15")
        self.assertEqual(closes["6488"], 900.0)
        save.assert_called()

    def test_stitch_otc_as_of_onto_hist(self):
        as_of = pd.Timestamp("2026-09-15")
        idx = pd.bdate_range(end=as_of - pd.Timedelta(days=3), periods=80)
        hist = {"6488": pd.Series([200.0 + n for n in range(80)], index=idx),
                "2330": pd.Series([100.0 + n for n in range(80)], index=idx)}
        with mock.patch.object(app, "_tpex_latest_equity_closes",
                               return_value=("2026-09-15", {"6488": 999.0})), \
             mock.patch.object(app, "_persist_otc_into_day_file"):
            out = app._stitch_latest_otc_closes(hist, codes=["2330", "6488"])
        self.assertEqual(pd.Timestamp(out["6488"].index[-1]).normalize(), as_of)
        self.assertEqual(float(out["6488"].loc[as_of]), 999.0)
        self.assertNotIn(as_of, out["2330"].index)


if __name__ == "__main__":
    unittest.main()
