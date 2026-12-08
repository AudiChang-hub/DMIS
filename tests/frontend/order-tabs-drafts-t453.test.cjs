// T-453：頁籤列最後一格「草稿」展開的草稿區在列表區（data-order-results）外面，
// 局部替換列表區看不到草稿，所以草稿頁籤走一般整頁連結（同原「查看草稿」），order-tabs.js 不攔；其他頁籤照舊局部載入。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../../static/js/order-tabs.js'), 'utf8');

function setup() {
  const listeners = {};
  const fetched = [];
  const region = {
    addEventListener(type, fn) { listeners[type] = fn; },
    setAttribute() {}, removeAttribute() {}, replaceChildren() {}, querySelector: () => null,
  };
  const context = {
    document: {querySelector: selector => (selector === '[data-order-results]' ? region : null), querySelectorAll: () => []},
    fetch: url => { fetched.push(url); return new Promise(() => {}); },
    DOMParser: function DOMParser() {},
    window: {addEventListener() {}},
    location: {href: 'https://example.test/orders/', assign() {}},
    history: {pushState() {}},
    URL, URLSearchParams, getComputedStyle: () => ({position: 'static'}),
  };
  context.addEventListener = context.window.addEventListener;
  vm.runInNewContext(source, context);
  return {click: listeners.click, fetched};
}

function tabLink(href, attrs = {}) {
  return {
    href,
    getAttribute: name => (name in attrs ? attrs[name] : null),
    hasAttribute: name => name in attrs,
  };
}

function clickOn(click, link) {
  let prevented = false;
  click({
    button: 0, defaultPrevented: false,
    preventDefault() { prevented = true; },
    target: {closest: selector => (selector.includes('.order-scope-tabs') ? link : null)},
  });
  return prevented;
}

test('草稿頁籤不攔截，照一般連結整頁前往 ?drafts=1#drafts', () => {
  const {click, fetched} = setup();
  const prevented = clickOn(click, tabLink('https://example.test/orders/?drafts=1#drafts', {'data-order-drafts-tab': ''}));
  assert.equal(prevented, false);
  assert.deepEqual(fetched, []);
});

test('訂單頁籤照舊局部載入列表區', () => {
  const {click, fetched} = setup();
  const prevented = clickOn(click, tabLink('https://example.test/orders/?tab=closed'));
  assert.equal(prevented, true);
  assert.deepEqual(fetched, ['https://example.test/orders/?tab=closed']);
});
