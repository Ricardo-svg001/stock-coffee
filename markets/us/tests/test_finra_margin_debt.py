import ast
from datetime import datetime, timezone
from io import BytesIO
import json
from pathlib import Path
import re
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from openpyxl import Workbook

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / 'app.py').read_text(encoding='utf-8')


def namespace():
    names = {'_parse_finra_margin_html', '_parse_finra_margin_xlsx', '_finra_margin_statistics_raw'}
    tree = ast.parse(SOURCE)
    module = ast.Module(body=[n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names], type_ignores=[])
    ns = dict(re=re, datetime=datetime, _utcnow=lambda: datetime(2026, 9, 20, tzinfo=timezone.utc),
              requests=SimpleNamespace(get=Mock()), HEADERS={}, FINRA_MARGIN_URL='page', FINRA_MARGIN_HISTORY_URL='xlsx')
    exec(compile(module, '<finra>', 'exec'), ns)
    return ns


def workbook(rows):
    wb = Workbook()
    wb.active.append(['Year-Month', "Debit Balances in Customers' Securities Margin Accounts", 'Cash', 'Margin'])
    for row in rows:
        wb.active.append(row)
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def history():
    return [[f'{1997 + i // 12:04d}-{i % 12 + 1:02d}', 200 if i == 0 else 100, 50, None] for i in range(37)]


def test_full_history_merge_and_all_time_high():
    ns = namespace()
    page = '<table><tr><td>Jan-00</td><td>150</td><td>50</td><td>20</td></tr><tr><td>Feb-00</td><td>160</td><td>50</td><td>20</td></tr></table>'
    ns['requests'].get.side_effect = [SimpleNamespace(text=page, raise_for_status=lambda: None),
                                    SimpleNamespace(content=workbook(list(reversed(history()))), raise_for_status=lambda: None)]
    data = ns['_finra_margin_statistics_raw']()
    assert len(data['history']) == 38
    assert data['history'][0]['period'] == '1997-01'
    assert data['history'][-2]['debit_million'] == 150
    assert data['latest']['period'] == '2000-02'
    assert data['mom_pct'] == 6.67
    assert data['yoy_pct'] == 60
    assert data['distance_from_high_pct'] == -20
    assert data['history_schema'] == 2


def test_at_high_and_missing_year_comparison():
    ns = namespace()
    ns['_parse_finra_margin_xlsx'] = lambda _: [{'period': '1997-01', 'debit_million': 100}]
    ns['requests'].get.return_value = SimpleNamespace(text='<tr><td>Feb-97</td><td>120</td><td>1</td><td>1</td></tr>', content=b'', raise_for_status=lambda: None)
    result = ns['_finra_margin_statistics_raw']()
    assert result['distance_from_high_pct'] == 0
    assert result['yoy_pct'] is None


@pytest.mark.parametrize('rows', [history()[1:], history()[:3] + history()[4:], [['1997-01', 0]], [['1997-01', 'bad']]])
def test_reject_incomplete_or_invalid_history(rows):
    with pytest.raises(ValueError):
        namespace()['_parse_finra_margin_xlsx'](workbook(rows))


def test_download_failure_propagates_to_existing_cache_fallback():
    ns = namespace()
    ns['requests'].get.side_effect = RuntimeError('offline')
    with pytest.raises(RuntimeError):
        ns['_finra_margin_statistics_raw']()
    assert 'margin_debt, errors = margin_cached, errors + [' in SOURCE
    assert 'margin_cached.get("history_schema") != 2' in SOURCE


def test_periods_use_calendar_months_and_include_anniversary():
    js = SOURCE.split('function selectMarginDebtRows', 1)[1].split('function drawMarginDebtChart', 1)[0]
    script = 'const assert=require("node:assert/strict"); function selectMarginDebtRows' + js
    rows = [[f'{1997 + i // 12:04d}-{i % 12 + 1:02d}', i] for i in range(356)]
    script += '\nconst rows=' + json.dumps(rows) + ';\n'
    script += '''
for(const [months,count] of [[12,13],[36,37],[60,61],[0,356]]) {
 const selected=selectMarginDebtRows(rows,months);
 assert.equal(selected.length,count);
 assert.deepEqual(selected.at(-1),rows.at(-1));
}
assert.equal(selectMarginDebtRows(rows.filter(r=>r[0]!=='2026-01'),12).length,12);
assert.deepEqual(selectMarginDebtRows([],12),[]);
'''
    subprocess.run(['node', '-e', script], check=True)


def test_ui_and_version_contract():
    assert '近13月區間位置' not in SOURCE
    assert '距歷史高點' in SOURCE
    assert 'From all-time high' in SOURCE
    assert 'rows=selectMarginDebtRows(rows,marginDebtMonths)' in SOURCE
    assert '[(12, "1Y"), (36, "3Y"), (60, "5Y"), (0, "ALL")]' in SOURCE
    assert 'APP_VERSION = "2026.09.20.2"' in SOURCE
    assert '"history": rows,' in SOURCE
    assert 'FINRA Rule 4521(d)' in SOURCE
