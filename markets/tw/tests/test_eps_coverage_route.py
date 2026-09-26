import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
APP_PATH = ROOT / "markets" / "tw" / "app.py"


def load_app_module():
    spec = importlib.util.spec_from_file_location("tw_app_eps_coverage_route_test", APP_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class EpsCoverageRouteTest(unittest.TestCase):
    def test_eps_coverage_page_renders_login_shell_without_embedding_private_data(self):
        mod = load_app_module()
        resp = mod.app.test_client().get("/eps-forecast-coverage")
        self.assertEqual(resp.status_code, 200)
        text = resp.get_data(as_text=True)
        self.assertIn("台股 EPS 預估覆蓋", text)
        self.assertIn("登入後才可查看", text)
        self.assertIn("client.api('/tw-eps-coverage')", text)
        self.assertNotIn("50.0%", text)
        self.assertNotIn("/stock?code=2330", text)


if __name__ == "__main__":
    unittest.main()
