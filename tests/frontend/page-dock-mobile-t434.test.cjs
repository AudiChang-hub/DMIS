// T-434（T-404 B-13，使用者 2026-12-04 照提案做）：手機（≤860px）右下角懸浮鈕依捲動方向出現。
// 往下捲（在讀列表）收起；往上捲超過一小段才浮出；停下 3 秒沒動作又收起；鍵盤焦點在鈕上時不收；電腦版 T-435 起也用同一套規則。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../../static/js/page-dock.js'), 'utf8');

function loadPage({innerHeight = 800, scrollY = 0, mobile = true} = {}) {
  const listeners = {};
  const frames = [];
  const timers = new Map();
  let now = 0;
  let nextTimer = 1;
  const set = new Set();
  const main = {focus() { document.activeElement = main; }};
  const topButton = {addEventListener() {}, focus() { document.activeElement = topButton; }};
  const dock = {
    classList: {toggle(name, on) { if (on) set.add(name); else set.delete(name); }, contains: name => set.has(name)},
    style: {setProperty() {}},
    querySelector: selector => (selector === '[data-page-dock-top]' ? topButton : null),
    contains: node => node === dock || node === topButton,
    getBoundingClientRect: () => ({left: 300, right: 360, top: innerHeight - 140, bottom: innerHeight - 92, width: 60, height: 48}),
  };
  const media = {matches: mobile};
  const window = {
    innerHeight, scrollY,
    addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
    requestAnimationFrame(fn) { frames.push(fn); return frames.length; },
    scrollTo() {},
    matchMedia: query => (query === '(max-width: 860px)' ? media : {matches: false}),
    getComputedStyle: () => ({position: 'static', bottom: 'auto'}),
    setTimeout(fn, ms) { const id = nextTimer++; timers.set(id, {fn, at: now + ms}); return id; },
    clearTimeout(id) { timers.delete(id); },
  };
  const document = {
    activeElement: null, body: {}, documentElement: {},
    querySelector(selector) {
      if (selector === '[data-page-dock]') return dock;
      if (selector === '[data-page-dock-spacer]') return {hidden: true};
      if (selector === 'main') return main;
      return null;
    },
    getElementById: id => (id === 'main-content' ? main : null),
    elementsFromPoint: () => [],
  };
  vm.runInNewContext(source, {window, document, Math, Set});
  const flush = () => { while (frames.length) frames.shift()(); };
  const fire = (type, event = {}) => (listeners[type] || []).forEach(fn => fn(event));
  const scrollTo = y => { window.scrollY = y; fire('scroll'); flush(); };
  const scrollBy = (from, to, step = 20) => {
    for (let y = from; from < to ? y <= to : y >= to; y += from < to ? step : -step) scrollTo(y);
  };
  const advance = ms => {
    now += ms;
    [...timers].filter(([, timer]) => timer.at <= now).forEach(([id, timer]) => { timers.delete(id); timer.fn(); });
  };
  const shown = () => dock.classList.contains('is-shown');
  return {dock, topButton, main, document, window, media, scrollTo, scrollBy, advance, shown, fire, flush};
}

test('手機：往下捲一直不出現，就算已超過一個畫面', () => {
  const page = loadPage();
  page.scrollBy(0, 3000, 60);
  assert.equal(page.shown(), false);
});

test('手機：往上捲一小段才出現；只動一點點不出現', () => {
  const page = loadPage();
  page.scrollBy(0, 3000, 60);
  page.scrollTo(2980);
  assert.equal(page.shown(), false, '往上 20px 還不出現，避免手指微動就閃出來');
  page.scrollTo(2930);
  assert.equal(page.shown(), true, '往上累積超過一小段就出現');
});

test('手機：出現後再往下捲立刻收起', () => {
  const page = loadPage();
  page.scrollBy(0, 3000, 60);
  page.scrollBy(3000, 2800, 20);
  assert.equal(page.shown(), true);
  page.scrollTo(2830);
  assert.equal(page.shown(), false);
});

test('手機：停下 3 秒沒捲動就收起；3 秒內再捲會重新計時', () => {
  const page = loadPage();
  page.scrollBy(0, 3000, 60);
  page.scrollBy(3000, 2800, 20);
  page.advance(2900);
  assert.equal(page.shown(), true);
  page.scrollTo(2780);
  page.advance(2900);
  assert.equal(page.shown(), true, '往上捲又重新計時');
  page.advance(200);
  assert.equal(page.shown(), false);
});

test('手機：鍵盤焦點在懸浮鈕上時不收（停 3 秒、往下捲都不收），焦點離開後再計時', () => {
  const page = loadPage();
  page.scrollBy(0, 3000, 60);
  page.scrollBy(3000, 2800, 20);
  page.topButton.focus();
  page.fire('focusin', {target: page.topButton});
  page.advance(5000);
  assert.equal(page.shown(), true);
  page.scrollTo(2900);
  assert.equal(page.shown(), true);
  page.document.activeElement = page.main;
  page.fire('focusout', {target: page.topButton, relatedTarget: page.main});
  page.advance(3000);
  assert.equal(page.shown(), false);
});

test('手機：回到頂部附近（半個畫面內）收起；載入時已在下方也先不出現', () => {
  const page = loadPage();
  page.scrollBy(0, 3000, 60);
  page.scrollBy(3000, 380, 40);
  assert.equal(page.shown(), false);
  const restored = loadPage({scrollY: 3000});
  assert.equal(restored.shown(), false);
});

// T-435（使用者 2026-12-06 選 A）：電腦版也改用同一套規則；電腦版另外的「滑鼠停在鈕上不收」見 page-dock-desktop-t435。
test('電腦版也依捲動方向：往下捲不出現、往上捲出現、停 3 秒收起', () => {
  const page = loadPage({mobile: false});
  page.scrollBy(0, 3000, 60);
  assert.equal(page.shown(), false);
  page.scrollBy(3000, 2800, 20);
  assert.equal(page.shown(), true);
  page.advance(3000);
  assert.equal(page.shown(), false);
});

test('視窗在手機與電腦寬度間切換，規則相同，不會因此跳出來', () => {
  const page = loadPage();
  page.scrollBy(0, 3000, 60);
  assert.equal(page.shown(), false);
  page.media.matches = false;
  page.fire('resize');
  page.flush();
  assert.equal(page.shown(), false);
});
