"""Regression checks for EPS CAGR and real dashboard scripts."""
import ast
from datetime import datetime
import json
from pathlib import Path
import re
import subprocess
from types import SimpleNamespace

import pytest
from flask import Flask

from eps_forecast_metrics import future_eps_cagr
from prefix import _rewrite_body

ROOT = Path(__file__).resolve().parents[1]


def forecasts(values=(4, 6, 9), start=2026):
    return [{"fiscal_year": start + i, "eps": value}
            for i, value in enumerate(values)]


def test_two_intervals_and_year_rollover():
    estimates = forecasts() + [{"fiscal_year": 2029, "eps": 12},
                               {"fiscal_year": 2025, "eps": 99}]
    result = future_eps_cagr(list(reversed(estimates)), 2026)
    assert result["cagr_years"] == [2026, 2027, 2028]
    assert result["cagr_pct"] == pytest.approx(50)
    rolled = future_eps_cagr(estimates, 2027)
    assert rolled["cagr_years"] == [2027, 2028, 2029]
    assert rolled["cagr_pct"] == pytest.approx((2 ** .5 - 1) * 100)
    assert future_eps_cagr(forecasts(start=2028), 2026)["cagr_pct"] == pytest.approx(50)


@pytest.mark.parametrize("values", [(0, 6, 9), (-4, 6, 9), (4, 0, 9),
                                   (4, None, 9), (4, "NaN", 9),
                                   (4, "Infinity", 9), (True, 6, 9)])
def test_invalid_eps_is_not_numeric(values):
    result = future_eps_cagr(forecasts(values), 2026)
    assert result["cagr_pct"] is None
    assert result["cagr_reason"]


def test_missing_years_and_duplicates():
    assert future_eps_cagr(forecasts()[:2], 2026)["cagr_pct"] is None
    gap = forecasts()
    gap[1]["fiscal_year"] = 2029
    assert future_eps_cagr(gap, 2026)["cagr_pct"] is None
    assert future_eps_cagr(forecasts() + [forecasts((8, 6, 9))[0]], 2026)["cagr_pct"] is None
    assert future_eps_cagr(forecasts() + [forecasts()[0]], 2026)["cagr_pct"] == pytest.approx(50)
    assert future_eps_cagr([], 2026)["cagr_pct"] is None


def test_zero_negative_and_formatted_results():
    assert future_eps_cagr(forecasts((4, 4, 4)), 2026)["cagr_pct"] == pytest.approx(0)
    assert future_eps_cagr(forecasts((9, 6, 4)), 2026)["cagr_pct"] == pytest.approx(-100 / 3)
    assert future_eps_cagr(forecasts(("1,000", "1,500", "2,250")), 2026)["cagr_pct"] == pytest.approx(50)


def test_taiwan_coverage_preserves_rank_and_derives_metrics():
    source = ROOT.joinpath("markets/tw/app.py").read_text()
    fn = next(n for n in ast.parse(source).body
              if isinstance(n, ast.FunctionDef) and n.name == "tw_eps_forecast_coverage")
    data = {"2330": {"estimates": forecasts()}, "2454": {"estimates": forecasts((4, 0, 9))}}
    namespace = {
        "_tpe_now": lambda: datetime(2026, 10, 1),
        "_stock_parts": lambda row: (*row[:4], row[1]),
        "get_tw_eps_forecast": lambda code: data.get(code, {}),
    }
    exec(compile(ast.Module(body=[fn], type_ignores=[]), "<coverage>", "exec"), namespace)
    result = namespace["tw_eps_forecast_coverage"]([
        ("2330", "台積電", 100, "半導體"), ("2454", "聯發科", 50, "半導體"),
        ("9999", "缺資料", 10, "其他"),
    ])
    assert (result["total"], result["covered"], result["missing"]) == (3, 2, 1)
    assert [r["rank"] for r in result["rows"]] == [1, 2, 3]
    assert result["rows"][0]["cagr_pct"] == pytest.approx(50)
    assert result["rows"][1]["cagr_pct"] is None
    assert result["rows"][2]["cagr_reason"]


def test_us_coverage_requires_login_and_allowlist(monkeypatch):
    import member_system as member

    monkeypatch.setenv("PRIVATE_RESEARCH_EMAILS", "owner@example.com")
    monkeypatch.delenv("PRIVATE_RESEARCH_UIDS", raising=False)
    monkeypatch.setattr(member, "_verify_id_token", lambda token: {
        "email": "owner@example.com" if token == "owner" else "other@example.com"
    })
    year = datetime.now().year
    calls = []

    def get_forecast(symbol, allow_network):
        calls.append((symbol, allow_network))
        return {"estimates": forecasts(start=year), "provider": "test"}

    market = SimpleNamespace(
        _load_cache=lambda name, ttl: [{"symbol": "ABC", "name": "Example"}],
        get_eps_forecast=get_forecast, zh_company=lambda symbol, name: name,
    )
    app = Flask(__name__)
    member.attach_member_api(app, market="us", market_module=market)
    client = app.test_client()
    assert client.get("/api/account/eps-coverage").status_code == 401
    assert client.get("/api/account/eps-coverage",
                      headers={"Authorization": "Bearer other"}).status_code == 403
    assert calls == []
    response = client.get("/api/account/eps-coverage",
                          headers={"Authorization": "Bearer owner"})
    assert response.status_code == 200
    row = response.get_json()["data"]["rows"][0]
    assert row["cagr_pct"] == pytest.approx(50)
    assert row["cagr_years"] == [year, year + 1, year + 2]
    assert "estimates" not in row
    assert calls == [("ABC", False)]
    monkeypatch.delenv("PRIVATE_RESEARCH_EMAILS")
    assert client.get("/api/account/eps-coverage",
                      headers={"Authorization": "Bearer owner"}).status_code == 503


@pytest.mark.parametrize("market", ["tw", "us"])
@pytest.mark.parametrize("mounted", [False, True])
def test_dashboard_filters_stats_and_logout(market, mounted):
    source = ROOT.joinpath("markets", market, "app.py").read_text()
    name = "eps_forecast_coverage_page" if market == "tw" else "eps_coverage_page"
    fn = next(n for n in ast.parse(source).body
              if isinstance(n, ast.FunctionDef) and n.name == name)
    html = next(n.value for n in ast.walk(fn) if isinstance(n, ast.Constant)
                and isinstance(n.value, str) and "<!doctype html>" in n.value)
    prefix = "/" + market if mounted else ""
    if mounted:
        html = _rewrite_body(html.encode(), prefix, "https://stock-coffee.com", "").decode()
    script = "\n".join(re.sub(r"^import .*?;\s*$", "", s, flags=re.M)
                       for s in re.findall(r"<script\b[^>]*>(.*?)</script>", html, re.S))
    harness = r"""
const assert=require('node:assert/strict'),vm=require('node:vm');
const input=JSON.parse(require('node:fs').readFileSync(0,'utf8'));
const events={},calls=[],timers=[];
const elements=Object.fromEntries(['q','filter','capScope','epsSort','rows','covered','missing','total','pct','status','filterSummary','locked','privateContent'].map(id=>[id,{
 value:({filter:'all',capScope:'300',epsSort:'rank'})[id]||'',innerHTML:'',textContent:'',hidden:false,
 addEventListener(type,fn){events[id+':'+type]=fn}
}]));
let signed=true,authWork,authCallback;
const data=Array.from({length:300},(_,i)=>({
 rank:i+1,code:String(1000+i),symbol:'SYM'+(i+1),name:'Company'+(i+1),
 name_zh:i===3?'<script>unsafe</script>':'Company'+(i+1),
 has_data:(i+1)%3!==0,cagr_pct:null,cagr_years:[2026,2027,2028],
 cagr_reason:'缺少連續三個未來年度 EPS',years:[2026,2027,2028],fiscal_years:[2026,2027,2028]
}));
for(const [rank,cagr] of [[2,-5],[3,0],[4,20],[5,20],[50,80],[100,90],[299,999]]){
 data[rank-1].cagr_pct=cagr;data[rank-1].has_data=true;
}
const context={
 document:{getElementById:id=>elements[id],querySelector:s=>elements[s.slice(1)],
 addEventListener(type,fn){events['document:'+type]=fn}},
 location:{pathname:input.prefix+(input.market==='tw'?'/eps-forecast-coverage':'/eps-coverage')},
 history:{pushState(){},replaceState(){}},
 setTimeout:fn=>{timers.push(fn)},addEventListener(type,fn){events['window:'+type]=fn},
 StockCoffeeAccount:{isSignedIn:()=>signed,api:async url=>{
  calls.push(url);assert.equal(url,'/tw-eps-coverage');return {ok:true,data:{rows:data}};
 }},
 initializeApp:()=>({}),getApps:()=>[],getAuth:()=>({}),
 onAuthStateChanged:(_,fn)=>{authCallback=fn;authWork=fn({getIdToken:async()=>'token'})},
 fetch:async(url,options)=>{
  calls.push(url);
  if(url===input.prefix+'/api/account/config')return {json:async()=>({enabled:true,firebase:{}})};
  assert.equal(url,input.prefix+'/api/account/eps-coverage');
  assert.equal(options.headers.Authorization,'Bearer token');
  return {ok:true,status:200,json:async()=>({ok:true,data:{rows:data}})};
 }
};
context.window=context;
const ranks=()=>Array.from(elements.rows.innerHTML.matchAll(/<tr><td>#(\d+)/g),m=>Number(m[1]));
function change(id,value){elements[id].value=value;events[id+':change']()}
(async()=>{
 await vm.runInNewContext('(async()=>{'+input.script+'\n})()',context);
 if(input.market==='tw')await timers.pop()();else await authWork;
 assert.equal(ranks().length,300);assert.equal(ranks()[0],1);
 change('capScope','50');change('epsSort','cagr');
 assert.equal(ranks().length,50);
 assert.deepEqual(ranks().slice(0,6),[50,4,5,3,2,1]);
 assert.ok(!ranks().includes(100)&&!ranks().includes(299));
 assert.match(elements.rows.innerHTML,/80.00%/);
 assert.match(elements.rows.innerHTML,/0.00%/);
 assert.match(elements.rows.innerHTML,/-5.00%/);
 assert.match(elements.rows.innerHTML,/2026E → 2028E/);
 assert.equal(elements.total.textContent,50);
 assert.equal(elements.covered.textContent,data.slice(0,50).filter(r=>r.has_data).length);
 assert.equal(elements.missing.textContent,50-elements.covered.textContent);
 assert.match(elements.filterSummary.textContent,/5 檔可計算 CAGR/);
 if(input.market==='us'){
  assert.ok(!elements.rows.innerHTML.includes('<script>unsafe'));
  assert.match(elements.rows.innerHTML,/&lt;script&gt;unsafe/);
 }
 change('capScope','100');
 assert.equal(ranks().length,100);assert.equal(ranks()[0],100);
 change('epsSort','rank');assert.deepEqual(ranks().slice(0,3),[1,2,3]);
 if(input.market==='us'){
  elements.q.value='SYM50';events['q:input']();assert.deepEqual(ranks(),[50]);
  elements.q.value='';change('filter','missing');
  assert.ok(ranks().length>0);assert.equal(elements.covered.textContent,0);
  elements.q.value='DOES_NOT_EXIST';events['q:input']();
  assert.equal(ranks().length,0);assert.equal(elements.pct.textContent,'0.0%');
  elements.q.value='';change('filter','all');await authCallback(null);
 }else{
  signed=false;await events['window:stockcoffee-auth-changed']();
  assert.equal(elements.privateContent.hidden,true);
 }
 change('capScope','300');assert.equal(ranks().length,0);
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    result = subprocess.run(["node", "-e", harness], input=json.dumps({
        "script": script, "market": market, "prefix": prefix,
    }), text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
