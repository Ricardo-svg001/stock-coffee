import pathlib
import unittest


class YoyColumnOptInTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = (pathlib.Path(__file__).resolve().parents[1] / "app.py").read_text(encoding="utf-8")

    def test_screener_checkboxes_default_off(self):
        for checkbox_id in ("showEpsYoy1", "showRevYoy1", "showEpsYoy3", "showRevYoy3"):
            self.assertIn(f'id="{checkbox_id}"', self.src)
            self.assertNotIn(f'id="{checkbox_id}" checked', self.src)

    def test_result_columns_are_gated(self):
        self.assertIn('const showEpsYoy = !!($("#showEpsYoy1") && $("#showEpsYoy1").checked);', self.src)
        self.assertIn('const showRevYoy = !!($("#showRevYoy1") && $("#showRevYoy1").checked);', self.src)
        self.assertIn('const showEpsYoy3 = !!($("#showEpsYoy3") && $("#showEpsYoy3").checked);', self.src)
        self.assertIn('const showRevYoy3 = !!($("#showRevYoy3") && $("#showRevYoy3").checked);', self.src)
        self.assertIn('showEpsYoy ? "<div class=\'kv\'><span>" + t("th.eps","季EPS年增")', self.src)
        self.assertIn('showRevYoy ? "<div class=\'kv\'><span>" + t("th.rev","季營收年增")', self.src)
        self.assertNotIn('+ "<th>" + t("th.eps","季EPS年增") + "</th><th>" + t("th.rev","季營收年增")', self.src)

    def test_eps_yoy_result_filter_still_present(self):
        self.assertIn('bucketSelect("epsFilter"', self.src)
        self.assertIn('bucketSelect("epsFilter3"', self.src)


if __name__ == "__main__":
    unittest.main()
