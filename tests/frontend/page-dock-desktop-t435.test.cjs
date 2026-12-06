// T-435（使用者 2026-12-06 選 A）：電腦版右下角懸浮鈕會蓋住表格最右欄的按鈕，改成和手機（T-434）一樣依捲動方向出現：
// 往下捲收起；往上捲超過 48px 才出現；停 3 秒收起；鍵盤焦點在鈕上不收。電腦版另外加一條：滑鼠停在鈕上時不收。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../../static/js/page-dock.js'), 'utf8');

function loadPage({innerHeight = 900, scrollY = 0, mobile = false} = {}) {
  const listeners = {};
  const frames = [];
  const timers = new Map();
  let now = 0;
  let nextTimer = 1;
  const set = new Set();
  const main = {focus() { document.activeElement = main; }};
  const topButton = {addEventListener() {}, focus() { document.activeElement = topButton; }};
  const arrow = {};  // 鈕裡的箭頭；滑鼠移到它上面也算停在鈕上
  const outside = {};
  const dock = {
    classList: {toggle(name, on) { if (on) set.add(name); else set.delete(name); }, contains: name => set.has(name)},
    style: {setProperty() {}},
    querySelector: selector => (selector === '[data-page-dock-top]' ? topButton : null),
    contains: node => node === dock || node === topButton || node === arrow,
    getBoundingClientRect: () => ({left: 1362, right: 1416, top: innerHeight - 78, bottom: innerHeight - 24, width: 54, height: 54}),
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
  const hover = (target = topButton, pointerType = 'mouse') => fire('pointerover', {target, pointerType, relatedTarget: outside});
  const leave = (target = topButton, pointerType = 'mouse') => fire('pointerout', {target, pointerType, relatedTarget: outside});
  const shown = () => dock.classList.contains('is-shown');
  return {dock, topButton, arrow, outside, main, document, media, scrollTo, scrollBy, advance, shown, fire, flush, hover, leave};
}

test('電腦版：往下捲一直不出現，就算已超過一個畫面（不會蓋到表格最右欄）', () => {
  const page = loadPage();
  page.scrollBy(0, 4000, 40);
  assert.equal(page.shown(), false);
});

test('電腦版：往上捲超過 48px 才出現；只動一點點不出現', () => {
  const page = loadPage();
  page.scrollBy(0, 3000, 40);
  page.scrollTo(2960);
  assert.equal(page.shown(), false, '往上 40px 還不出現');
  page.scrollTo(2950);
  assert.equal(page.shown(), true, '往上累積 50px 出現');
  page.scrollTo(2990);
  assert.equal(page.shown(), false, '再往下捲立刻收起');
});

test('電腦版：停 3 秒沒捲動就收起', () => {
  const page = loadPage();
  page.scrollBy(0, 3000, 40);
  page.scrollBy(3000, 2900, 10);
  page.advance(2900);
  assert.equal(page.shown(), true);
  page.advance(100);
  assert.equal(page.shown(), false);
});

test('電腦版：滑鼠停在鈕上時不收（停 3 秒、往下捲都不收）；移開後 3 秒收起', () => {
  const page = loadPage();
  page.scrollBy(0, 3000, 40);
  page.scrollBy(3000, 2900, 10);
  page.hover();
  page.advance(10000);
  assert.equal(page.shown(), true, '停 10 秒仍在');
  page.scrollTo(2960);
  assert.equal(page.shown(), true, '滾輪往下捲也不收');
  page.fire('pointerout', {target: page.topButton, pointerType: 'mouse', relatedTarget: page.arrow});
  page.advance(5000);
  assert.equal(page.shown(), true, '只是移到鈕裡的箭頭，仍算停在鈕上');
  page.leave(page.arrow);
  page.advance(2900);
  assert.equal(page.shown(), true);
  page.advance(100);
  assert.equal(page.shown(), false);
});

test('電腦版：滑鼠移開時鍵盤焦點仍在鈕上，就等焦點離開才計時', () => {
  const page = loadPage();
  page.scrollBy(0, 3000, 40);
  page.scrollBy(3000, 2900, 10);
  page.hover();
  page.topButton.focus();
  page.fire('focusin', {target: page.topButton});
  page.leave();
  page.advance(5000);
  assert.equal(page.shown(), true);
  page.document.activeElement = page.main;
  page.fire('focusout', {target: page.topButton, relatedTarget: page.main});
  page.advance(3000);
  assert.equal(page.shown(), false);
});

test('電腦版：鍵盤焦點在鈕上時不收', () => {
  const page = loadPage();
  page.scrollBy(0, 3000, 40);
  page.scrollBy(3000, 2900, 10);
  page.topButton.focus();
  page.fire('focusin', {target: page.topButton});
  page.advance(5000);
  page.scrollTo(2950);
  assert.equal(page.shown(), true);
});

test('滑鼠停在別處、觸控點到鈕都不算停在鈕上', () => {
  const page = loadPage();
  page.scrollBy(0, 3000, 40);
  page.scrollBy(3000, 2900, 10);
  page.hover(page.outside);
  page.hover(page.topButton, 'touch');
  page.advance(3000);
  assert.equal(page.shown(), false);
});

test('回到頂部附近收起後，停留狀態跟著清掉，下次出現照樣 3 秒收起', () => {
  const page = loadPage();
  page.scrollBy(0, 3000, 40);
  page.scrollBy(3000, 2900, 10);
  page.hover();
  page.scrollTo(300);
  assert.equal(page.shown(), false, '回到頂部附近照樣收起');
  page.scrollBy(300, 3000, 40);
  page.scrollBy(3000, 2900, 10);
  assert.equal(page.shown(), true);
  page.advance(3000);
  assert.equal(page.shown(), false, '收起時鈕不能點也不能停，舊的停留狀態不算');
});

test('手機寬度：滑鼠停留不作用，維持 T-434 的規則', () => {
  const page = loadPage({innerHeight: 800, mobile: true});
  page.scrollBy(0, 3000, 60);
  page.scrollBy(3000, 2800, 20);
  page.hover();
  page.advance(3000);
  assert.equal(page.shown(), false);
});
