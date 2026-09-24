import importlib.util
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
APP_PATH = ROOT / "markets" / "tw" / "app.py"


def load_app_module():
    spec = importlib.util.spec_from_file_location("tw_app_eps_coverage_route_test", APP_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class EpsCoverageRouteTest(unittest.TestCase):
    def test_eps_coverage_page_renders_without_percent_format_error(self):
        mod = load_app_module()
        fake = {
            "covered": 1,
            "missing": 1,
            "total": 2,
            "rows": [
                {"rank": 1, "code": "2330", "name": "台積電", "has_data": True,
                 "source": "test", "source_url": "https://example.com",
                 "fetched_at": "2026-09-24T12:00:00+08:00", "years": [2026, 2027]},
                {"rank": 2, "code": "2317", "name": "鴻海", "has_data": False,
                 "source": None, "source_url": None, "fetched_at": None, "years": []},
            ],
        }
        with patch.object(mod, "tw_eps_forecast_coverage", return_value=fake):
            resp = mod.app.test_client().get("/eps-forecast-coverage")
        self.assertEqual(resp.status_code, 200)
        text = resp.get_data(as_text=True)
        self.assertIn("台股 EPS 預估覆蓋", text)
        self.assertIn("50.0%", text)
        self.assertIn("/stock?code=2330", text)


if __name__ == "__main__":
    unittest.main()
