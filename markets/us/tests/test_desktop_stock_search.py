from pathlib import Path

APP_SOURCE = Path(__file__).resolve().parents[1].joinpath("app.py").read_text()


def test_desktop_stock_search_is_in_us_header():
    assert 'id="desktopStockSearch"' in APP_SOURCE
    assert 'id="desktopStockSearchInput"' in APP_SOURCE
    assert 'id="desktopStockSearchResults"' in APP_SOURCE
    assert 'function initDesktopStockSearch()' in APP_SOURCE
    assert 'function desktopStockSearchRender()' in APP_SOURCE
    assert "await ensureStockLookupRows()" in APP_SOURCE
    assert "slice(0,8)" in APP_SOURCE
    assert 'href="/stock?code=' in APP_SOURCE
    assert '#desktopStockSearch{display:none!important}' in APP_SOURCE
    assert 'initDesktopStockSearch();' in APP_SOURCE
