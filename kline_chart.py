"""個股頁 K 棒走勢圖（台股、美股共用）。

只畫開盤價與收盤價（實體 K 棒，不畫上下影線），下方附成交量，
上方三個按鈕切換 3 個月／半年／1 年（63／126／250 個交易日）。

資料列格式：``[date, close, volume, open]``。open 缺漏的日子只畫收盤橫線，
不拿前一日收盤冒充開盤。顏色由呼叫端傳入（台股紅漲綠跌、美股綠漲紅跌）。
"""

KLINE_CSS = """
.kline{position:relative}
.kline-ranges{display:flex;flex-wrap:wrap;gap:6px;margin:4px 0 10px}
.kline-ranges button{appearance:none;min-width:58px;height:32px;padding:0 12px;border:1px solid rgba(47,62,48,.18);border-radius:999px;background:transparent;color:inherit;font-family:inherit;font-size:13px;font-weight:700;line-height:1;cursor:pointer}
.kline-ranges button.on{background:#24362C;border-color:#24362C;color:#F7F1E6}
.kline-ranges button:disabled{opacity:.4;cursor:default}
.kline-plot{position:relative}
.kline-plot svg{display:block;width:100%;height:auto!important;touch-action:none;cursor:crosshair}
.kline-tip{display:none;position:absolute;z-index:6;pointer-events:none;padding:6px 9px;border-radius:8px;background:#1F2A22;color:#FFFAF2;box-shadow:0 6px 16px rgba(31,42,34,.22);white-space:nowrap;font:600 11.5px/1.45 ui-monospace,SFMono-Regular,Menlo,monospace}
.kline-tip b{display:block;font-size:12px}
.kline-note{min-height:18px;margin-top:6px;font-size:12px;color:#6b6b6b}
"""

KLINE_JS = r"""
function klineChart(box,rows,opts){
  if(!box||!rows||rows.length<2)return;
  opts=opts||{};
  const en=!!opts.en,up=opts.up||'#c0392b',down=opts.down||'#2e7d32';
  const fmtVol=opts.fmtVol||(v=>Number(v).toLocaleString());
  const fmtPx=v=>{const n=Number(v);return Number.isFinite(n)?n.toLocaleString(undefined,{maximumFractionDigits:2}):'—'};
  const ranges=[[63,en?'3M':'3 個月'],[126,en?'6M':'半年'],[250,en?'1Y':'1 年']];
  let cur=opts.range||126;
  box.classList.add('kline');
  box.innerHTML='<div class="kline-ranges" role="group" aria-label="'+(en?'Chart range':'走勢期間')+'"></div><div class="kline-plot"></div><div class="kline-note"></div>';
  const bar=box.querySelector('.kline-ranges'),plot=box.querySelector('.kline-plot'),note=box.querySelector('.kline-note');
  ranges.forEach(([n,label])=>{
    const b=document.createElement('button');b.type='button';b.textContent=label;b.dataset.n=n;
    const prev={126:63,250:126}[n];if(prev&&rows.length<=prev)b.disabled=true;
    b.onclick=()=>{cur=n;draw();};bar.append(b);
  });
  function draw(){
    bar.querySelectorAll('button').forEach(b=>{const on=Number(b.dataset.n)===cur;b.classList.toggle('on',on);b.setAttribute('aria-pressed',String(on));});
    const data=rows.slice(-cur).map(r=>({d:String(r[0]),c:Number(r[1]),v:r[2]==null?null:Number(r[2]),o:(r[3]==null||r[3]==='')?null:Number(r[3])}))
      .filter(r=>Number.isFinite(r.c));
    if(data.length<2){plot.innerHTML='';return;}
    // 依實際寬度決定座標系，手機上字級才不會被整張縮小。
    const W=Math.max(300,Math.round(plot.clientWidth||800)),narrow=W<560;
    const H=narrow?280:340,L=narrow?44:52,R=8,T=12,PH=narrow?180:232,volTop=T+PH+18,VH=H-volTop-22;
    const px=data.flatMap(r=>Number.isFinite(r.o)?[r.c,r.o]:[r.c]);
    let lo=Math.min(...px),hi=Math.max(...px);const pad=(hi-lo)*.05||hi*.02||1;lo-=pad;hi+=pad;
    const n=data.length,step=(W-L-R)/n,bw=Math.max(.8,Math.min(14,step*.7));
    const x=i=>L+step*(i+.5),y=v=>T+(hi-v)/(hi-lo)*PH;
    const vmax=Math.max(1,...data.map(r=>r.v||0)),hasVol=data.some(r=>r.v);
    let body='',vol='',missing=0;
    data.forEach((r,i)=>{
      const xx=x(i);
      if(Number.isFinite(r.o)){
        const isUp=r.c>=r.o,top=y(Math.max(r.o,r.c)),h=Math.max(1,Math.abs(y(r.o)-y(r.c)));
        body+='<rect x="'+(xx-bw/2).toFixed(1)+'" y="'+top.toFixed(1)+'" width="'+bw.toFixed(1)+'" height="'+h.toFixed(1)+'" fill="'+(isUp?up:down)+'"/>';
      }else{
        missing++;
        body+='<line x1="'+(xx-bw/2).toFixed(1)+'" x2="'+(xx+bw/2).toFixed(1)+'" y1="'+y(r.c).toFixed(1)+'" y2="'+y(r.c).toFixed(1)+'" stroke="#8a8a8a" stroke-width="1.5"/>';
      }
      if(hasVol&&r.v){
        const vh=r.v/vmax*VH,isUp=Number.isFinite(r.o)?r.c>=r.o:(i>0&&r.c>=data[i-1].c);
        vol+='<rect x="'+(xx-bw/2).toFixed(1)+'" y="'+(volTop+VH-vh).toFixed(1)+'" width="'+bw.toFixed(1)+'" height="'+vh.toFixed(1)+'" fill="'+(isUp?up:down)+'" opacity=".4"/>';
      }
    });
    const grid=[hi-pad,(hi+lo)/2,lo+pad].map(v=>'<line x1="'+L+'" x2="'+(W-R)+'" y1="'+y(v).toFixed(1)+'" y2="'+y(v).toFixed(1)+'" stroke="rgba(0,0,0,.07)"/><text x="'+(L-6)+'" y="'+(y(v)+3).toFixed(1)+'" text-anchor="end" font-size="10" fill="#888">'+fmtPx(v)+'</text>').join('');
    const mid=Math.floor((n-1)/2);
    const dates='<text x="'+x(0).toFixed(1)+'" y="'+(H-4)+'" font-size="10" fill="#888">'+data[0].d+'</text>'
      +'<text x="'+x(mid).toFixed(1)+'" y="'+(H-4)+'" font-size="10" fill="#888" text-anchor="middle">'+data[mid].d+'</text>'
      +'<text x="'+x(n-1).toFixed(1)+'" y="'+(H-4)+'" font-size="10" fill="#888" text-anchor="end">'+data[n-1].d+'</text>';
    const volLabel=hasVol?'<text x="'+(L-6)+'" y="'+(volTop+9)+'" text-anchor="end" font-size="10" fill="#888">'+(en?'Vol':'量')+'</text>':'';
    const aria=en?'Candlestick chart (open and close) with volume':'K 棒走勢（開盤與收盤）與成交量';
    plot.innerHTML='<svg viewBox="0 0 '+W+' '+H+'" role="img" aria-label="'+aria+'">'+grid+body+vol+volLabel+dates
      +'<line class="kline-guide" x1="0" x2="0" y1="'+T+'" y2="'+(H-22)+'" stroke="#1F2A22" stroke-dasharray="3 3" opacity="0"/></svg><div class="kline-tip"></div>';
    note.textContent=missing?(en?missing+' day(s) have no opening price yet and show the close only.':'有 '+missing+' 天尚無開盤價，只標示收盤價。'):(en?'Bodies span the open and the close.':'K 棒實體為開盤價到收盤價。');
    const svg=plot.querySelector('svg'),guide=svg.querySelector('.kline-guide'),tip=plot.querySelector('.kline-tip');
    const show=clientX=>{
      const rect=svg.getBoundingClientRect(),local=(clientX-rect.left)/Math.max(1,rect.width)*W;
      const i=Math.max(0,Math.min(n-1,Math.floor((local-L)/step))),r=data[i],xx=x(i);
      guide.setAttribute('x1',xx);guide.setAttribute('x2',xx);guide.setAttribute('opacity','.5');
      const chg=Number.isFinite(r.o)&&r.o?((r.c/r.o-1)*100):null;
      tip.innerHTML='<b>'+r.d+'</b>'+(en?'Open ':'開 ')+fmtPx(r.o)+'<br>'+(en?'Close ':'收 ')+fmtPx(r.c)
        +(chg==null?'':' ('+(chg>0?'+':'')+chg.toFixed(2)+'%)')+(r.v?'<br>'+(en?'Vol ':'量 ')+fmtVol(r.v):'');
      tip.style.display='block';
      // 用版面寬度（不受 CSS zoom 影響）定位提示框。
      const pw=plot.clientWidth||W,sx=xx/W*pw;
      let left=sx+12;if(left+tip.offsetWidth>pw-4)left=sx-tip.offsetWidth-12;
      tip.style.left=Math.max(4,left)+'px';tip.style.top='8px';
    };
    const hide=()=>{guide.setAttribute('opacity','0');tip.style.display='none';};
    svg.addEventListener('pointermove',e=>show(e.clientX));
    svg.addEventListener('pointerdown',e=>show(e.clientX));
    svg.addEventListener('pointerleave',e=>{if(e.pointerType!=='touch')hide();});
  }
  draw();
  let lastW=plot.clientWidth,timer=null;
  window.addEventListener('resize',()=>{clearTimeout(timer);timer=setTimeout(()=>{if(box.isConnected&&Math.abs(plot.clientWidth-lastW)>8){lastW=plot.clientWidth;draw();}},150);});
}
"""
