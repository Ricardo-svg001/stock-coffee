"""Execute the actual EPS page scripts before and after gateway rewriting."""
import ast
import json
from pathlib import Path
import re
import subprocess

import pytest

from prefix import _rewrite_body


@pytest.mark.parametrize("mounted", [False, True])
@pytest.mark.parametrize("signed_in", [False, True])
def test_public_eps_requests_use_one_market_prefix(mounted, signed_in):
    source = Path("markets/us/app.py").read_text()
    tree = ast.parse(source)
    html = next(
        node.value for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
        and "id='privateEpsPanel'" in node.value
    )
    if mounted:
        html = _rewrite_body(html.encode(), "/us", "https://stock-coffee.com", "").decode()
    scripts = re.findall(r"<script\b[^>]*>(.*?)</script>", html, re.S)
    script = "\n".join(re.sub(r"^import .*?;\s*$", "", s, flags=re.M) for s in scripts)
    prefix = "/us" if mounted else ""
    harness = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const input = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const calls = [];
const elements = Object.fromEntries(['privateEpsPanel','privateEpsGrid','privateEpsSource']
  .map(id => [id, {dataset: {symbol: 'NVDA'}, innerHTML: '', textContent: ''}]));
let authWork;
const context = {
  document: {getElementById: id => elements[id]},
  location: {pathname: input.prefix + '/stock'},
  history: {pushState() {}, replaceState() {}},
  initializeApp: () => ({}), getApps: () => [], getAuth: () => ({}),
  onAuthStateChanged: (_, callback) => {
    authWork = callback(input.signed_in ? {getIdToken: async () => 'test-token'} : null);
  },
  fetch: async (url, options) => {
    calls.push({url, options});
    if (url === input.prefix + '/api/eps-forecast/NVDA')
      return {ok: true, status: 200, json: async () => ({ok: true, data: {estimates: []}})};
    throw new Error('Unexpected URL: ' + url);
  }
};
context.window = context;
(async () => {
  await vm.runInNewContext('(async () => {' + input.script + '\n})()', context);
  for (let i = 0; i < 5; i++) await new Promise(r => setImmediate(r));
  // 登入與否都一樣：不需帳號即可讀取
  assert.deepEqual(calls.map(c => c.url), [input.prefix + '/api/eps-forecast/NVDA']);
  assert.equal(calls[0].options.cache, 'no-store');
  assert.ok(!calls[0].options.headers);
  assert.match(elements.privateEpsGrid.innerHTML, /還沒有 EPS 預估資料/);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    result = subprocess.run(
        ["node", "-e", harness], input=json.dumps({
            "script": script, "prefix": prefix, "signed_in": signed_in,
        }), text=True, capture_output=True,
    )
    assert result.returncode == 0, result.stderr
