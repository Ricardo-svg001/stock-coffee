/* Stock Coffee 牌桌遊戲大廳分頁（UNO、拉密、皇輿爭霸、上洛、情書）
   原本手機大廳一頁塞進人數、座位、規則、牌組、牌桌背景與好友連線，頁面很長，
   使用者得用力往下滑。這裡把大廳分成「玩家／規則／背景／連線」分頁，一次只顯示一組；
   開始按鈕列固定在底部，任何分頁都能直接開局。桌機（≥960px）兩欄已放得下，不分頁。
   遊戲每次改設定都會用 innerHTML 重繪大廳，所以用 MutationObserver 在重繪後重新套用，
   並記住目前所在的分頁。 */
(function () {
  'use strict';
  var app = document.getElementById('app');
  if (!app || !('MutationObserver' in window)) return;

  var TABS = [
    { key: 'players', label: '玩家' },
    { key: 'rules', label: '規則' },
    { key: 'table', label: '背景' },
    { key: 'online', label: '連線' }
  ];
  var current = 'players';
  var applying = false;

  function stepOf(el) {
    if (el.classList.contains('steps') || el.classList.contains('row') || el.classList.contains('lobby-tabs')) return null;
    if (el.querySelector(':scope > h1')) return 'players';
    if (el.classList.contains('netbox')) return 'online';
    if (el.querySelector(':scope > .themes')) return 'table';
    if (el.querySelector(':scope > .seats')) return 'players';
    if (el.querySelector(':scope > .seg button[data-n]')) return 'players';
    if (el.querySelector(':scope > .seg, :scope > .cardrow')) return 'rules';
    return 'players';
  }

  function enhance() {
    var setup = app.querySelector(':scope > .setup');
    if (!setup || !setup.querySelector('.seats')) return;
    var kids = Array.prototype.slice.call(setup.children);
    var present = {};
    kids.forEach(function (el) {
      var step = stepOf(el);
      if (step) { el.setAttribute('data-step', step); present[step] = true; }
    });
    var tabs = TABS.filter(function (t) { return present[t.key]; });
    if (tabs.length < 2) return;
    if (!present[current]) current = 'players';

    var bar = setup.querySelector(':scope > .lobby-tabs');
    if (!bar) {
      bar = document.createElement('div');
      bar.className = 'lobby-tabs';
      bar.setAttribute('role', 'tablist');
      bar.setAttribute('aria-label', '大廳設定');
      tabs.forEach(function (t, i) {
        var b = document.createElement('button');
        b.type = 'button';
        b.setAttribute('role', 'tab');
        b.dataset.tab = t.key;
        b.innerHTML = '<span aria-hidden="true">' + (i + 1) + '</span>' + t.label;
        bar.appendChild(b);
      });
      var anchor = setup.querySelector(':scope > [data-step="players"]');
      // 放在介紹文字之後、第一組設定之前
      var intro = setup.querySelector(':scope > div > h1');
      var after = intro ? intro.parentElement : null;
      if (after && after.nextSibling) setup.insertBefore(bar, after.nextSibling);
      else if (anchor) setup.insertBefore(bar, anchor);
      else setup.prepend(bar);
      bar.addEventListener('click', function (e) {
        var b = e.target.closest('button[data-tab]');
        if (!b) return;
        current = b.dataset.tab;
        sync(setup, bar);
        var top = bar.getBoundingClientRect().top + window.scrollY - 80;
        if (window.scrollY > top) window.scrollTo({ top: top, behavior: 'auto' });
      });
      bar.addEventListener('keydown', function (e) {
        if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft') return;
        var btns = Array.prototype.slice.call(bar.querySelectorAll('button'));
        var i = btns.findIndex(function (x) { return x.dataset.tab === current; });
        var n = btns[(i + (e.key === 'ArrowRight' ? 1 : btns.length - 1)) % btns.length];
        current = n.dataset.tab;
        sync(setup, bar);
        n.focus();
        e.preventDefault();
      });
    }
    sync(setup, bar);
  }

  function sync(setup, bar) {
    setup.setAttribute('data-lobby-step', current);
    bar.querySelectorAll('button[data-tab]').forEach(function (b) {
      var on = b.dataset.tab === current;
      b.setAttribute('aria-selected', on ? 'true' : 'false');
      b.tabIndex = on ? 0 : -1;
    });
  }

  function run() {
    if (applying) return;
    applying = true;
    try { enhance(); } finally { applying = false; }
  }

  // 分頁列吸頂時要排在頂欄下方；頂欄在手機會換成兩行，所以量實際高度
  var bar = document.querySelector('.menubar');
  function measure() {
    if (bar) document.documentElement.style.setProperty('--gm-top', bar.offsetHeight + 'px');
  }
  if (bar && 'ResizeObserver' in window) new ResizeObserver(measure).observe(bar);
  measure();

  new MutationObserver(run).observe(app, { childList: true });
  run();
})();
