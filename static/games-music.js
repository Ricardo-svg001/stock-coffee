/* Stock Coffee 桌遊背景音樂（UNO、拉密、皇輿爭霸、上洛、情書、股市大富翁）
   兩首原創輕快小曲，用 Web Audio 即時合成，不需要音檔、沒有版權問題。
   預設開啟、小音量；瀏覽器不允許網頁未經互動就出聲，所以在第一次點擊或按鍵時才開始。
   頂欄的 ♪ 按鈕可以開關、選曲、調音量，設定存在 localStorage。分頁切到背景時自動暫停。 */
(function () {
  'use strict';
  var AC = window.AudioContext || window.webkitAudioContext;
  if (!AC) return;

  var KEY = 'sc-bgm';
  var cfg = { on: true, vol: 0.35, track: 'mix' };
  try { var saved = JSON.parse(localStorage.getItem(KEY) || 'null'); if (saved) for (var k in cfg) if (k in saved) cfg[k] = saved[k]; } catch (e) {}
  function save() { try { localStorage.setItem(KEY, JSON.stringify(cfg)); } catch (e) {} }

  /* ── 曲目：每首 8 小節循環，每小節 8 個八分音符。數字為 MIDI 音高，0 = 休止 ── */
  var _ = 0;
  var SONGS = {
    a: {
      name: '咖啡館小步舞', bpm: 100, swing: 0,
      chords: [[48, 60, 64, 67], [45, 57, 60, 64], [41, 53, 57, 60], [43, 55, 59, 62],
               [48, 60, 64, 67], [45, 57, 60, 64], [41, 53, 57, 60], [43, 55, 59, 62]],
      melody: [
        [76, _, 79, _, 81, 79, 76, _], [72, _, 76, _, 74, 72, 69, _],
        [72, _, 74, 76, 77, _, 76, 74], [74, _, _, 71, 74, _, 79, _],
        [76, _, 79, _, 84, _, 81, 79], [81, _, 79, 76, 72, _, 74, _],
        [77, 76, 74, 72, 74, _, 76, _], [74, _, 71, _, 67, _, _, _]
      ],
      lead: 'marimba', bass: [0, 4], bassFifth: [4], pluck: [0, 3], arp: false
    },
    b: {
      name: '午後跳跳糖', bpm: 118, swing: 0.16,
      chords: [[41, 65, 69, 72], [38, 62, 65, 69], [46, 58, 62, 65], [48, 60, 64, 67],
               [41, 65, 69, 72], [38, 62, 65, 69], [46, 58, 62, 65], [48, 60, 64, 67]],
      melody: [
        [81, _, _, 79, 77, _, _, _], [74, _, 77, _, 81, _, _, _],
        [82, _, 81, _, 77, _, 74, _], [76, _, _, _, 79, _, _, _],
        [81, _, 84, _, 81, 79, 77, _], [74, _, 77, _, 74, _, 69, _],
        [70, _, 74, _, 77, _, 82, _], [79, _, 76, _, 72, _, _, _]
      ],
      lead: 'whistle', bass: [0, 3], bassFifth: [6], pluck: [], arp: true
    }
  };

  var ctx = null, master = null, noiseBuf = null, timer = null;
  var song = null, step = 0, loops = 0, nextTime = 0, playing = false;
  var LEVEL = 0.32; // 整體上限再壓低，滑桿 100% 也只是背景音量

  var hz = function (m) { return 440 * Math.pow(2, (m - 69) / 12); };

  function ensureCtx() {
    if (ctx) return;
    ctx = new AC();
    var comp = ctx.createDynamicsCompressor();
    comp.threshold.value = -18; comp.ratio.value = 3;
    master = ctx.createGain();
    master.gain.value = cfg.vol * LEVEL;
    master.connect(comp); comp.connect(ctx.destination);
    noiseBuf = ctx.createBuffer(1, ctx.sampleRate * 0.25, ctx.sampleRate);
    var d = noiseBuf.getChannelData(0);
    for (var i = 0; i < d.length; i++) d[i] = Math.random() * 2 - 1;
  }

  function tone(midi, t, dur, type, gain, attack, release, detune) {
    var o = ctx.createOscillator(), g = ctx.createGain();
    o.type = type; o.frequency.value = hz(midi); if (detune) o.detune.value = detune;
    g.gain.setValueAtTime(0.0001, t);
    g.gain.exponentialRampToValueAtTime(gain, t + attack);
    g.gain.exponentialRampToValueAtTime(0.0001, t + dur + release);
    o.connect(g); g.connect(master);
    o.start(t); o.stop(t + dur + release + 0.05);
  }
  function marimba(m, t) { tone(m, t, 0.05, 'triangle', 0.32, 0.005, 0.32); tone(m + 12, t, 0.02, 'sine', 0.08, 0.003, 0.12); }
  function whistle(m, t, d) { tone(m, t, d * 0.8, 'sine', 0.2, 0.03, 0.18, 4); }
  function pluck(m, t) { tone(m, t, 0.03, 'triangle', 0.09, 0.004, 0.22); }
  function bass(m, t, d) { tone(m, t, d * 0.7, 'sine', 0.34, 0.01, 0.12); }
  function shaker(t, gain) {
    var s = ctx.createBufferSource(), f = ctx.createBiquadFilter(), g = ctx.createGain();
    s.buffer = noiseBuf; f.type = 'highpass'; f.frequency.value = 6500;
    g.gain.setValueAtTime(gain, t); g.gain.exponentialRampToValueAtTime(0.0001, t + 0.06);
    s.connect(f); f.connect(g); g.connect(master); s.start(t); s.stop(t + 0.08);
  }
  function kick(t) {
    var o = ctx.createOscillator(), g = ctx.createGain();
    o.frequency.setValueAtTime(120, t); o.frequency.exponentialRampToValueAtTime(48, t + 0.12);
    g.gain.setValueAtTime(0.28, t); g.gain.exponentialRampToValueAtTime(0.0001, t + 0.16);
    o.connect(g); g.connect(master); o.start(t); o.stop(t + 0.2);
  }

  function pickSong() {
    if (cfg.track === 'a' || cfg.track === 'b') return SONGS[cfg.track];
    // 輪播：每首播兩輪就換另一首
    if (!song) return SONGS.a;
    return loops > 0 && loops % 2 === 0 ? (song === SONGS.a ? SONGS.b : SONGS.a) : song;
  }

  function scheduleStep(t) {
    var bar = Math.floor(step / 8), s = step % 8;
    var spb = 60 / song.bpm / 2;
    var ch = song.chords[bar], root = ch[0];
    var m = song.melody[bar][s];
    if (m) { if (song.lead === 'marimba') marimba(m, t); else whistle(m, t, spb * 1.6); }
    if (song.bass.indexOf(s) >= 0) bass(root, t, spb * 2);
    if (song.bassFifth.indexOf(s) >= 0) bass(root + 7, t, spb);
    if (song.pluck.indexOf(s) >= 0) for (var i = 1; i < ch.length; i++) pluck(ch[i], t + i * 0.012);
    if (song.arp) pluck(ch[1 + (s % 3)] + (s >= 4 ? 12 : 0), t);
    if (s % 2 === 1) shaker(t, 0.05);
    if (song === SONGS.b && (s === 0 || s === 4)) kick(t);
  }

  function tick() {
    while (nextTime < ctx.currentTime + 0.15) {
      var spb = 60 / song.bpm / 2;
      var swing = (step % 2 === 1) ? song.swing * spb : 0;
      scheduleStep(nextTime + swing);
      nextTime += spb;
      step++;
      if (step >= 64) { step = 0; loops++; var nx = pickSong(); if (nx !== song) { song = nx; loops = 0; } }
    }
  }

  function start() {
    ensureCtx();
    if (ctx.state === 'suspended') ctx.resume();
    if (playing) return;
    playing = true;
    if (!song) song = pickSong();
    nextTime = ctx.currentTime + 0.08;
    timer = setInterval(tick, 30);
    updateUI();
  }
  function stop() {
    playing = false;
    if (timer) { clearInterval(timer); timer = null; }
    if (ctx) ctx.suspend();
    updateUI();
  }
  function setVol(v) {
    cfg.vol = v; save();
    if (master) master.gain.setTargetAtTime(v * LEVEL, ctx.currentTime, 0.05);
  }
  function setTrack(t) {
    cfg.track = t; save();
    if (t === 'a' || t === 'b') { song = SONGS[t]; step = 0; loops = 0; if (playing) nextTime = ctx.currentTime + 0.08; }
    updateUI();
  }

  /* ── 介面：頂欄 ♪ 按鈕＋小面板 ── */
  var css = document.createElement('style');
  css.textContent =
    '.bgm{position:relative;display:inline-flex}' +
    '.bgm-btn{min-height:36px;min-width:36px;padding:6px 12px;border-radius:999px;border:1px solid rgba(255,255,255,.18);background:transparent;color:inherit;font:inherit;font-weight:700;font-size:14px;cursor:pointer;display:inline-flex;align-items:center;gap:6px}' +
    '.bgm-btn:hover{background:rgba(255,255,255,.09)}' +
    '.bgm-btn[aria-pressed="false"]{opacity:.6}' +
    '.bgm-btn .eq{display:inline-flex;gap:2px;align-items:flex-end;height:12px}' +
    '.bgm-btn .eq i{width:2px;background:currentColor;border-radius:1px;height:4px}' +
    '.bgm-btn[aria-pressed="true"].live .eq i{animation:bgmEq .9s ease-in-out infinite alternate}' +
    '.bgm-btn .eq i:nth-child(2){animation-delay:.3s}.bgm-btn .eq i:nth-child(3){animation-delay:.6s}' +
    '@keyframes bgmEq{to{height:12px}}' +
    '.bgm-panel{position:absolute;right:0;top:calc(100% + 8px);z-index:40;width:236px;padding:12px;border-radius:14px;background:rgba(14,14,18,.96);color:#f3efe3;border:1px solid rgba(255,255,255,.14);box-shadow:0 14px 34px rgba(0,0,0,.45);display:flex;flex-direction:column;gap:10px;font-size:13px}' +
    '.bgm-panel[hidden]{display:none}' +
    '.bgm-panel .lbl2{font-size:11px;letter-spacing:.12em;opacity:.7;font-weight:700}' +
    '.bgm-panel .opts{display:flex;flex-wrap:wrap;gap:6px}' +
    '.bgm-panel .opts button{border:1px solid rgba(255,255,255,.2);background:transparent;color:inherit;border-radius:999px;padding:5px 11px;font:inherit;font-size:13px;cursor:pointer}' +
    '.bgm-panel .opts button[aria-pressed="true"]{background:#f3efe3;color:#15100c;border-color:#f3efe3}' +
    '.bgm-panel input[type=range]{width:100%;accent-color:#e3b75a}' +
    '.bgm-fab{position:fixed;left:max(12px,env(safe-area-inset-left,0px));bottom:max(12px,env(safe-area-inset-bottom,0px));z-index:60;background:rgba(14,14,18,.85);color:#f3efe3;border-radius:999px}' +
    '.bgm-fab .bgm-panel{top:auto;bottom:calc(100% + 8px);left:0;right:auto}' +
    '@media (prefers-reduced-motion:reduce){.bgm-btn .eq i{animation:none!important}}';
  document.head.appendChild(css);

  var wrap = document.createElement('div');
  wrap.className = 'bgm';
  wrap.innerHTML =
    '<button type="button" class="bgm-btn" aria-pressed="false" aria-expanded="false" aria-controls="bgmPanel" title="背景音樂">' +
    '<span aria-hidden="true">♪</span><span class="eq" aria-hidden="true"><i></i><i></i><i></i></span><span class="sr">音樂</span></button>' +
    '<div class="bgm-panel" id="bgmPanel" hidden role="group" aria-label="背景音樂設定">' +
    '<div class="opts"><button type="button" data-bgm="toggle"></button></div>' +
    '<div class="lbl2">曲目</div><div class="opts">' +
    '<button type="button" data-track="mix">兩首輪播</button><button type="button" data-track="a">' + SONGS.a.name + '</button>' +
    '<button type="button" data-track="b">' + SONGS.b.name + '</button></div>' +
    '<label class="lbl2" for="bgmVol">音量</label><input id="bgmVol" type="range" min="0" max="1" step="0.05"></div>';
  var btn = wrap.querySelector('.bgm-btn'), panel = wrap.querySelector('.bgm-panel');
  var vol = wrap.querySelector('#bgmVol');
  vol.value = cfg.vol;

  // 牌桌遊戲：放在頂欄選單前；股市大富翁：放進頂欄 nav 最後
  var menu = document.querySelector('.menubar .menu');
  var nav = document.querySelector('.topbar .nav');
  if (menu && menu.parentNode) menu.parentNode.insertBefore(wrap, menu);
  else if (nav) nav.appendChild(wrap);
  else { wrap.classList.add('bgm-fab'); document.body.appendChild(wrap); }

  function updateUI() {
    btn.setAttribute('aria-pressed', cfg.on ? 'true' : 'false');
    btn.classList.toggle('live', playing);
    btn.querySelector('.sr').textContent = cfg.on ? '音樂' : '靜音';
    wrap.querySelector('[data-bgm="toggle"]').textContent = cfg.on ? '♪ 音樂開啟中・點一下關閉' : '開啟背景音樂';
    wrap.querySelectorAll('[data-track]').forEach(function (b) { b.setAttribute('aria-pressed', b.dataset.track === cfg.track ? 'true' : 'false'); });
  }
  function openPanel(open) { panel.hidden = !open; btn.setAttribute('aria-expanded', open ? 'true' : 'false'); }

  btn.addEventListener('click', function (e) { e.stopPropagation(); openPanel(panel.hidden); if (cfg.on && !playing) start(); });
  panel.addEventListener('click', function (e) {
    e.stopPropagation();
    var b = e.target.closest('button'); if (!b) return;
    if (b.dataset.bgm === 'toggle') { cfg.on = !cfg.on; save(); if (cfg.on) start(); else stop(); }
    if (b.dataset.track) { setTrack(b.dataset.track); if (cfg.on && !playing) start(); }
  });
  vol.addEventListener('input', function () { setVol(+vol.value); });
  document.addEventListener('click', function (e) { if (!wrap.contains(e.target)) openPanel(false); });
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape') openPanel(false); });

  // 預設開啟：第一次互動時開始（瀏覽器規定要有使用者手勢才能出聲）
  function firstGesture() {
    removeEventListener('pointerdown', firstGesture, true);
    removeEventListener('keydown', firstGesture, true);
    if (cfg.on && !playing) start();
  }
  addEventListener('pointerdown', firstGesture, true);
  addEventListener('keydown', firstGesture, true);

  document.addEventListener('visibilitychange', function () {
    if (!ctx) return;
    if (document.hidden) { if (playing) ctx.suspend(); }
    else if (playing) { ctx.resume(); nextTime = Math.max(nextTime, ctx.currentTime + 0.05); }
  });

  updateUI();
  window.SC_BGM = { start: start, stop: stop, setVol: setVol, setTrack: setTrack, get playing() { return playing; }, get config() { return cfg; } };
})();
