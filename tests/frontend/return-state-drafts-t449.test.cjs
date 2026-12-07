// T-449：列表返回狀態不記住草稿（drafts、status=draft），其他列表條件照記。
// 同事點「查看草稿」（/orders/?status=draft#drafts）後進訂單，按麵包屑「全部訂單」被帶回 status=draft，
// 而 status=draft 是舊狀態、訂單一律 0 張，看起來像訂單消失。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../../static/js/ui-navigation.js'), 'utf8');

const sessionStore = () => {
  const data = new Map();
  return {getItem: key => (data.has(key) ? data.get(key) : null), setItem: (key, value) => data.set(key, String(value)), removeItem: key => data.delete(key)};
};

// 在指定網址載入 ui-navigation.js；同一個 sessionStorage 代表同一個瀏覽器分頁。
function loadPage(href, {storage, links = [], scrollY = 0} = {}) {
  const location = new URL(href);
  const listeners = {};
  const scrolled = [];
  const history = {
    length: 2,
    back() {},
    pushState(state, title, url) { const next = new URL(url, location.href); location.search = next.search; location.pathname = next.pathname; },
    replaceState(state, title, url) { this.pushState(state, title, url); },
  };
  const window = {
    location, history, sessionStorage: storage, scrollY,
    addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
    scrollTo(options) { scrolled.push(options); },
    requestAnimationFrame(fn) { fn(); },
  };
  const document = {
    readyState: 'complete', referrer: '',
    querySelector: () => null,
    querySelectorAll(selector) { return selector === 'a[data-return-to]' ? links : []; },
  };
  vm.runInNewContext(source, {window, document, URL, URLSearchParams, JSON, Math});
  return {window, scrolled, fire: type => (listeners[type] || []).forEach(fn => fn())};
}

const returnLink = href => ({
  href, attrs: {href}, handlers: {},
  getAttribute(name) { return this.attrs[name]; },
  addEventListener(type, fn) { this.handlers[type] = fn; },
});

const backHrefAfter = (listUrl, storage = sessionStore()) => {
  loadPage(listUrl, {storage});
  const back = returnLink('/orders/');
  loadPage('https://dmis.test/orders/12/', {storage, links: [back]});
  return back.href;
};

test('「查看草稿」的 status=draft 不記住：回全部訂單不會停在 0 張的舊狀態', () => {
  assert.equal(backHrefAfter('https://dmis.test/orders/?status=draft#drafts'), '/orders/');
});

test('「未完成草稿」的 drafts=1 不記住', () => {
  assert.equal(backHrefAfter('https://dmis.test/orders/?drafts=1#drafts'), '/orders/');
});

test('去掉草稿參數後，同一網址上的其他列表條件照記', () => {
  assert.equal(
    backHrefAfter('https://dmis.test/orders/?q=王&status=draft&tab=all&sort=-number&per_page=100&drafts=1'),
    '/orders/?q=%E7%8E%8B&tab=all&sort=-number&per_page=100',
  );
});

test('其他狀態值照記（只排除 status=draft）', () => {
  for (const status of ['allocated', 'in_progress', 'completed', 'unregistered']) {
    assert.equal(backHrefAfter(`https://dmis.test/orders/?status=${status}`), `/orders/?status=${status}`);
  }
});

test('pushState 切到草稿時同樣不記住草稿參數', () => {
  const storage = sessionStore();
  const list = loadPage('https://dmis.test/orders/?tab=closed', {storage});
  list.window.history.pushState({}, '', '/orders/?tab=closed&status=draft');

  const back = returnLink('/orders/');
  loadPage('https://dmis.test/orders/12/', {storage, links: [back]});
  assert.equal(back.href, '/orders/?tab=closed');
});

test('草稿畫面的捲動位置不蓋掉列表原本記住的位置', () => {
  const storage = sessionStore();
  const list = loadPage('https://dmis.test/orders/', {storage, scrollY: 900});
  list.fire('pagehide');
  const drafts = loadPage('https://dmis.test/orders/?status=draft#drafts', {storage, scrollY: 300});
  drafts.fire('pagehide');

  const back = returnLink('/orders/');
  loadPage('https://dmis.test/orders/12/', {storage, links: [back]});
  back.handlers.click();
  const returned = loadPage('https://dmis.test/orders/', {storage});
  assert.ok(returned.scrolled.length > 0);
  assert.ok(returned.scrolled.every(options => options.top === 900));
});
