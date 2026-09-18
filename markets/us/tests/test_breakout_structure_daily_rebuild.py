from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
SOURCE = (ROOT / "app.py").read_text(encoding="utf-8")


def test_us_breakout_structure_prefers_daily_cache_over_deploy_seed():
    assert 'BREAKOUT_STRUCTURE_CACHE = "breakout_structure_seed_v4.json"' in SOURCE
    assert "def _breakout_structure_seed_paths():" in SOURCE
    assert "os.path.join(CACHE_DIR, BREAKOUT_STRUCTURE_CACHE)" in SOURCE
    assert "BREAKOUT_STRUCTURE_FILE" in SOURCE
    assert '"missing", "stale_codes", "counts"' in SOURCE


def test_us_prefetch_rebuilds_structure_from_existing_histories_without_extra_fetch():
    assert "def _prefetch_breakout_structure(universe, histories, force=False):" in SOURCE
    assert '_prefetch_breakout_structure(uni, histories, force=force)' in SOURCE
    assert 'PREFETCH_STATE["stage"] = "重算飆股結構"' in SOURCE
    assert '"source": "daily Nasdaq history cache; no extra network requests"' in SOURCE
    assert 'hist = list((histories or {}).get(symbol) or [])' in SOURCE


def test_us_structure_tracks_freshness_and_stale_stocks():
    assert "def _structure_session_as_of(histories=None):" in SOURCE
    assert "def _breakout_structure_freshness(meta=None, histories=None):" in SOURCE
    assert '"freshness": _breakout_structure_freshness(meta)' in SOURCE
    assert 'fresh.status==="partial"' in SOURCE
    assert "檔仍沿用較舊歷史" in SOURCE


def test_us_structure_still_has_all_backtest_periods():
    assert 'STRUCTURE_PERIODS = {"6m": 126, "1y": 252, "2y": 504, "5y": 1260}' in SOURCE
    assert "for key, sessions in STRUCTURE_PERIODS.items():" in SOURCE
    assert "analyze_breakout_structure(rows, lookback_sessions=sessions)" in SOURCE
