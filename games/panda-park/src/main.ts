import { BUILD, Game } from './core/Game';

const $ = (id: string) => document.getElementById(id)!;
const nextPaint = () => new Promise<void>(r => requestAnimationFrame(() => setTimeout(r, 0)));

async function start() {
  const bar = $('bootBar'), txt = $('bootTxt');
  const game = new Game($('stage'), $('notice'));
  // 給自動化測試與除錯用
  (window as unknown as { __pp: unknown }).__pp = { game, build: BUILD };
  try {
    await game.boot(async (pct, label) => { bar.style.width = `${pct}%`; txt.textContent = label; await nextPaint(); });
    $('boot').classList.add('done');
    setTimeout(() => $('boot').remove(), 500);
    (window as unknown as { __ppReady: boolean }).__ppReady = true;
  } catch (e) {
    console.error(e);
    txt.textContent = /webgl/i.test(String(e)) ? '這個瀏覽器無法使用 WebGL，請改用 Safari 或 Chrome 最新版' : '載入失敗，請重新整理頁面';
  }
}
// 存檔存在瀏覽器裡、每個網址各一份：www 進來的先導到正式網址，避免同一個人有兩份進度
if (/^www\.stock-coffee\.com$/i.test(location.hostname)) location.replace(`https://stock-coffee.com${location.pathname}${location.search}`);
else start();
