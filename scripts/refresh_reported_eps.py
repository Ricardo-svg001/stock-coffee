"""Backfill current public top-300 quarterly EPS and consensus snapshots.

Run with --market tw/us. Failed symbols remain listed; existing records survive.
The production scheduler subsequently refreshes these snapshots in its cache.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import reported_eps as reported


def load_market(market, cache):
    os.environ.update(ENABLE_PREFETCH='0', ENABLE_DAILY_UPDATE='0', ENABLE_EPS_FORECAST_MAINTENANCE='0',
                      ENABLE_REPORTED_EPS='0', CACHE_DIR=cache)
    path = ROOT / 'markets' / market / 'app.py'
    spec = importlib.util.spec_from_file_location('eps_backfill_'+market, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def write(path, payload):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2)+'\n')
    temp.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--market', required=True, choices=['tw', 'us'])
    args = parser.parse_args()
    market = args.market
    import requests
    if market == 'us':
        r=requests.get('https://stock-coffee.com/us/api/eps-coverage', timeout=30)
        r.raise_for_status()
        codes=[s['symbol'] for s in r.json()['data']['rows']]
    else:
        page=requests.get('https://stock-coffee.com/tw/short-term', timeout=30)
        page.raise_for_status()
        token=re.search(r'APP_TOKEN\s*=\s*["\']([^"\']+)',page.text).group(1)
        r=requests.get('https://stock-coffee.com/tw/api/prophet/stocks',headers={'X-App-Token':token},timeout=30)
        r.raise_for_status()
        codes=[s['code'] for s in r.json()['stocks']]
    path=ROOT/'markets'/market/'reported_eps_seed.json'
    rows=json.loads(path.read_text()).get('rows',{}) if path.exists() else {}
    forecast_path=ROOT/'markets'/market/'eps_forecast_seed.json'
    forecasts=json.loads(forecast_path.read_text()).get('rows',{}) if market=='us' and forecast_path.exists() else {}
    errors={}
    with tempfile.TemporaryDirectory(prefix='eps-backfill-') as cache:
        module=load_market(market,cache)
        def work(code):
            forecast=module.get_eps_forecast(code,max_age_hours=0,allow_network=True) if market=='us' else None
            try:
                payload=reported.fetch(module,market,code)
                return code,payload,forecast,None
            except Exception as exc:
                return code,None,forecast,str(exc)[:160]
        with ThreadPoolExecutor(max_workers=4) as pool:
            for i,(code,payload,forecast,error) in enumerate(pool.map(work,codes),1):
                if payload: rows[code]=payload
                if forecast and forecast.get('estimates'):forecasts[code]=forecast
                if error:errors[code]=error
                if i%25==0:print(market,i,'reported',len(rows),'forecasts',len(forecasts),'errors',len(errors),flush=True)
        if market=='tw':
            try:
                forecasts=module._fetch_tw_eps_forecast_feed(codes, module._tpe_now())
            except Exception as exc:
                forecasts={}
                print('Forecast feed failed; retained previous snapshot:',str(exc)[:160],flush=True)
            old=json.loads((ROOT/'markets/tw/eps_forecast_seed.json').read_text())
            for code,payload in forecasts.items():
                if payload.get('source_published_at','') >= old['rows'].get(code,{}).get('source_published_at',''):
                    old['rows'][code]=payload
            old.update(generated_at=reported.utcnow().isoformat(),total=len(codes),covered=sum(c in old['rows'] for c in codes),missing=[c for c in codes if c not in old['rows']])
            write(ROOT/'markets/tw/eps_forecast_seed.json',old)
    if not rows:raise RuntimeError('No quarterly data; snapshot unchanged')
    result=dict(generated_at=reported.utcnow().isoformat(),universe=codes,rows=rows,errors=errors)
    write(path,result)
    if market=='us' and forecasts:
        write(ROOT/'markets/us/eps_forecast_seed.json',dict(generated_at=reported.utcnow().isoformat(),rows=forecasts))
    target=reported.expected_quarter()
    missing=[c for c in codes if not any((r['year'],r['quarter'])==target for r in rows.get(c,{}).get('quarters',[]))]
    print(json.dumps(dict(market=market,total=len(codes),target=target,missing=missing,errors=errors),ensure_ascii=False),flush=True)


if __name__=='__main__':main()
