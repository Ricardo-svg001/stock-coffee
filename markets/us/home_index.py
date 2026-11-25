"""Real Nasdaq Composite open/close/volume for the homepage; cache-only rendering."""
from datetime import datetime,timezone
from pathlib import Path
import json
import os
import tempfile
import threading
import time
import math

KEY='home_nasdaq_ohlcv_v1.json'
ROOT=Path(__file__).resolve().parent


def parse(payload,latest):
    chart=payload.get('chart') or {}
    if chart.get('error'):raise ValueError('Nasdaq chart provider error')
    result=(chart.get('result') or [None])[0] or {}
    quote=((result.get('indicators') or {}).get('quote') or [{}])[0]
    rows=[]
    for i,stamp in enumerate(result.get('timestamp') or []):
        date=datetime.fromtimestamp(stamp,timezone.utc).date().isoformat()
        if date>latest:continue
        def num(field):
            values=quote.get(field) or []
            if i>=len(values) or values[i] is None:return None
            value=float(values[i]);return value if math.isfinite(value) else None
        close,opened,volume=num('close'),num('open'),num('volume')
        if close is None or close<=0:continue
        rows.append([date,round(close,2),volume if volume is not None and volume>=0 else None,round(opened,2) if opened is not None and opened>0 else None])
    rows=sorted({r[0]:r for r in rows}.values())[-260:]
    if len(rows)<2:raise ValueError('No completed Nasdaq sessions')
    return dict(rows=rows,as_of=rows[-1][0],source='Yahoo Finance / ^IXIC',volume_unit='shares')


def save(module,payload):
    folder=Path(module.CACHE_DIR);folder.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w',dir=folder,delete=False) as f:
        try:
            json.dump(payload,f,separators=(',',':'));f.close();os.replace(f.name,folder/KEY)
        finally:
            if os.path.exists(f.name):os.unlink(f.name)


def read(module):
    data=module._load_cache(KEY,None) or {}
    if data.get('rows'):return data
    # Missing opens/volume remain null; do not manufacture candles or turnover.
    idx=module._load_cache('nasdaq_index.json',None) or {}
    rows=[[date,value,None,None] for date,value in sorted(idx.items()) if value][-260:]
    return dict(rows=rows,as_of=rows[-1][0] if rows else None,source='FRED/Nasdaq cached closes (open and volume unavailable)')


def refresh(module):
    latest=module._expected_last_session()
    response=module.requests.get('https://query1.finance.yahoo.com/v8/finance/chart/%5EIXIC',params={'range':'2y','interval':'1d'},headers=module.HEADERS,timeout=25)
    response.raise_for_status()
    data=parse(response.json(),latest)
    if data['as_of']<latest:raise ValueError('Nasdaq OHLCV is behind the latest completed session')
    data['fetched_at']=datetime.now(timezone.utc).isoformat()
    save(module,data)
    return data


def register(module):
    try:
        seed=json.loads((ROOT/'home_nasdaq_ohlcv_seed.json').read_text())
        cached=module._load_cache(KEY,None) or {}
        if cached.get('as_of','')<seed['as_of']:save(module,seed)
    except (OSError,ValueError,KeyError):pass
    state=dict(enabled=False,thread_started=False)
    module.HOME_INDEX_STATE=state
    lock=threading.Lock();pid=[None]
    def loop():
        state['enabled']=True
        while True:
            try:
                latest=module._expected_last_session()
                state['expected']=latest
                if read(module).get('as_of','')<latest or not (module._load_cache(KEY,None) or {}).get('rows'):
                    data=refresh(module)
                    state.update(as_of=data['as_of'],error=None,last_success=data['fetched_at'])
                else:state['as_of']=read(module)['as_of']
            except Exception as exc:state['error']=str(exc)[:160]
            time.sleep(1800)
    def boot():
        if os.environ.get('ENABLE_HOME_INDEX',os.environ.get('ENABLE_PREFETCH','1'))!='1':return
        with lock:
            if pid[0]==os.getpid():return
            pid[0]=os.getpid();threading.Thread(target=loop,name='us-home-index',daemon=True).start();state['thread_started']=True
    module.app.before_request(boot)
