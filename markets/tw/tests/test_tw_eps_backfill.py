import importlib.util
from pathlib import Path
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('backfill', ROOT / 'scripts/backfill_tw_eps.py')
backfill = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backfill)


class BackfillTests(unittest.TestCase):
    def setUp(self):
        self.ns = backfill.provider_namespace()

    def test_inline_markup_preserves_exact_ticker_and_eps(self):
        text = self.ns['_html_text']('(<mark>2330</mark>-TW)<mark>EPS預估</mark>')
        self.assertEqual(text, '(2330-TW)EPS預估')

    def test_encoded_table_preserves_medians_future_years_and_negative_values(self):
        body = ('<p>共9位分析師，2026年EPS預估：中位數為26.63元，平均值為25.79元</p>'
                '<script>市場預估EPS garbage 市場預估營收</script>'
                '<p>市場預估EPS</p><table><tr><td>預估值</td><td>2026年(前值)</td><td>2027年</td></tr>'
                '<tr><td>中位數</td><td>26.63(25.68)</td><td>-2.5</td></tr>'
                '<tr><td>平均值</td><td>25.79</td><td>-2.7</td></tr></table><p>市場預估營收</p>')
        from html import escape
        parsed = self.ns['_parse_cnyes_eps_forecast']('', escape(body), '6446', 'source')
        self.assertEqual(parsed['analyst_count'], 9)
        self.assertEqual(parsed['estimates'], [
            {'fiscal_year': 2026, 'eps': 26.63, 'average': 25.79},
            {'fiscal_year': 2027, 'eps': -2.5, 'average': -2.7}])

    def test_feed_paginates_and_keeps_latest_exact_taiwan_ticker(self):
        def item(ticker, value, timestamp):
            return {'title': f'({ticker})EPS預估', 'content': f'2026年EPS預估：中位數為{value}元',
                    'newsId': timestamp, 'publishAt': timestamp}
        self.ns['requests'] = Mock()
        self.ns['requests'].get.side_effect = [
            Mock(json=lambda: {'items': {'last_page': 2, 'data': [item('2330-TW', 10, 200), item('TSM-US', 5, 300)]}}),
            Mock(json=lambda: {'items': {'last_page': 2, 'data': [item('2330-TW', 9, 100), item('2317-TW', 3, 200)]}}),
        ]
        rows = self.ns['_fetch_tw_eps_forecast_feed'](['2330', '2317'])
        self.assertEqual(set(rows), {'2330', '2317'})
        self.assertEqual(rows['2330']['estimates'][0]['eps'], 10)
        self.assertEqual(self.ns['requests'].get.call_count, 2)

    def test_empty_cell_does_not_shift_next_year(self):
        body = ('市場預估EPS<table><tr><td>預估值</td><td>2026年</td><td>2027年</td></tr>'
                '<tr><td>中位數</td><td></td><td>4.5</td></tr></table>市場預估營收')
        parsed = self.ns['_parse_cnyes_eps_forecast']('', body, '2330', 'source')
        self.assertEqual(parsed['estimates'], [{'fiscal_year': 2027, 'eps': 4.5}])

    def test_seed_does_not_replace_newer_runtime_forecast(self):
        import ast
        tree = ast.parse((ROOT / 'markets/tw/app.py').read_text())
        tree.body = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'get_tw_eps_forecast']
        ns = {'_TW_EPS_SEED': {'2330': {'source_published_at': '2026-09-01', 'estimates': [1]}},
              '_load_cache': lambda *a: {'source_published_at': '2026-09-20', 'estimates': [2]},
              '_tw_eps_forecast_key': str}
        exec(compile(tree, 'seed_loader', 'exec'), ns)
        self.assertEqual(ns['get_tw_eps_forecast']('2330')['estimates'], [2])
        ns['_load_cache'] = lambda *a: {}
        self.assertEqual(ns['get_tw_eps_forecast']('2330')['estimates'], [1])

    def test_forced_search_cannot_overwrite_newer_feed_data(self):
        import ast
        tree = ast.parse((ROOT / 'markets/tw/app.py').read_text())
        tree.body = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'refresh_tw_eps_forecast']
        newer = {'source_published_at': '2026-09-20', 'estimates': [2]}
        ns = {'get_tw_eps_forecast': lambda code: newer,
              '_fetch_tw_eps_forecast_cnyes': lambda *a: {'source_published_at': '2026-08-01', 'estimates': [1]},
              '_save_cache': Mock()}
        exec(compile(tree, 'refresh', 'exec'), ns)
        self.assertEqual(ns['refresh_tw_eps_forecast']('2330', force=True), newer)
        ns['_save_cache'].assert_not_called()

    def test_source_failure_is_not_an_empty_successful_scan(self):
        self.ns['requests'] = Mock()
        self.ns['requests'].get.side_effect = RuntimeError('outage')
        with self.assertRaisesRegex(RuntimeError, 'outage'):
            self.ns['_fetch_tw_eps_forecast_feed'](['2330'])


if __name__ == '__main__':
    unittest.main()
