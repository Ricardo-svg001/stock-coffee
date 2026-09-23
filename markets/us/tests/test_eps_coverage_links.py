from pathlib import Path

APP_SOURCE = Path(__file__).resolve().parents[1].joinpath("app.py").read_text()


def test_covered_eps_symbol_links_to_stock_page():
    assert 'r.has_data?\'<a href="/stock?code=\'+encodeURIComponent(r.symbol)' in APP_SOURCE
    assert 'title="查看 '+ "'+sym+'" + ' EPS 預估"' in APP_SOURCE
    assert '.sym a{color:var(--caramel);text-decoration:none}' in APP_SOURCE
