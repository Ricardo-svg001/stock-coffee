"""Build reviewable all-equity breadth + compact official daily-history deployment seeds.
Usage: python markets/tw/build_market_breadth.py [--cache-dir /tmp/tw-all-breadth-build]
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timedelta
import gzip
import importlib.util
import json
import os
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
from markets.tw import market_breadth as breadth


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache-dir',default='/tmp/tw-all-breadth-build')
    args=parser.parse_args()
    os.environ.update(CACHE_DIR=args.cache_dir,ENABLE_PREFETCH='0',ENABLE_DAILY_UPDATE='0',ENABLE_REPORTED_EPS='0',ENABLE_EPS_FORECAST_MAINTENANCE='0',ENABLE_TW_MARKET_BREADTH='0')
    Path(args.cache_dir).mkdir(parents=True,exist_ok=True)
    spec=importlib.util.spec_from_file_location('tw_breadth_build',ROOT/'markets/tw/app.py')
    module=importlib.util.module_from_spec(spec);sys.modules[spec.name]=module;spec.loader.exec_module(module)
    stocks=breadth.profiles(module)
    target=module._expected_last_session(15)
    dates=[];dt=datetime.strptime(target,'%Y-%m-%d')
    for _ in range(500):
        if dt.weekday()<5:dates.append(dt.strftime('%Y-%m-%d'))
        dt-=timedelta(days=1)
    days=[]
    for start in range(0,len(dates),24):
        with ThreadPoolExecutor(max_workers=8) as pool:
            fetched=list(pool.map(lambda date:breadth.day(module,date),dates[start:start+24]))
        days.extend(d for d in fetched if not d['closed'])
        print('joint sessions',len(days),'target',target,flush=True)
        if len(days)>=240:break
    if len(days)<240:raise RuntimeError('not enough daily data; no published snapshot changed')
    days=sorted(days,key=lambda d:d['date'],reverse=True)[:240]
    # Strip non-ordinary instruments before packaging the historical snapshot.
    for day in days:
        for market in ('tse','otc'):
            day[market]={c:v for c,v in day[market].items() if c in stocks and stocks[c]['market']==market}
    result=breadth.calculate(stocks,days,module.adjust_close_series)
    result['updated_at']=module._tpe_now().isoformat()
    folder=ROOT/'markets/tw'
    (folder/'market_breadth_seed.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    (folder/'market_breadth_universe_seed.json').write_text(json.dumps(dict(stocks=stocks,as_of=target),ensure_ascii=False,indent=2)+'\n')
    with gzip.open(folder/'market_breadth_history_seed.json.gz','wt',encoding='utf-8') as f:
        json.dump(dict(as_of=target,days=days),f,ensure_ascii=False,separators=(',',':'))
    print(json.dumps(result,ensure_ascii=False,indent=2),flush=True)


if __name__=='__main__':main()
