import pathlib
import unittest


class YoyColumnOptInTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = (pathlib.Path(__file__).resolve().parents[1] / "app.py").read_text(encoding="utf-8")

    def test_screener_checkboxes_default_off(self):
        for checkbox_id in ("showRevM1", "showRevAcc1", "showRevM3", "showRevAcc3"):
            self.assertIn(f'id="{checkbox_id}"', self.src)
            self.assertNotIn(f'id="{checkbox_id}" checked', self.src)

    def test_result_columns_are_gated(self):
        self.assertIn("const showRevM = !!($('#showRevM1') && $('#showRevM1').checked);", self.src)
        self.assertIn("const showRevAcc = !!($('#showRevAcc1') && $('#showRevAcc1').checked);", self.src)
        self.assertIn("const showRevM3 = !!($('#showRevM3') && $('#showRevM3').checked);", self.src)
        self.assertIn("const showRevAcc3 = !!($('#showRevAcc3') && $('#showRevAcc3').checked);", self.src)
        self.assertIn("showRevM ? kv(t('col.revm','本月營收YOY')", self.src)
        self.assertIn("showRevAcc ? kv(t('col.revacc','累計營收YOY')", self.src)
        self.assertIn("showRevM3 ? kv(t('col.revm','本月營收YOY')", self.src)
        self.assertIn("showRevAcc3 ? kv(t('col.revacc','累計營收YOY')", self.src)
        self.assertNotIn("<th>${t('col.revm','本月營收YOY')}</th><th>${t('col.revacc','累計營收YOY')}</th>", self.src)

    def test_yoy_result_filter_still_present(self):
        self.assertIn("t('flt.rev','本月營收YOY')", self.src)
        self.assertIn("data-f=\"rev\"", self.src)


if __name__ == "__main__":
    unittest.main()
