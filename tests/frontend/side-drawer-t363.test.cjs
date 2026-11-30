// T-363 共用側邊明細（static/js/side-drawer.js）：觸發元素帶的參數、哪些點擊交給明細。
// 畫面接線（Esc、關閉後焦點回去、載入失敗）由 Django 測試與瀏覽器驗收涵蓋；這裡測純計算。
const test = require('node:test');
const assert = require('node:assert/strict');
const drawer = require('../../static/js/side-drawer.js');

const opener = (dataset, {href = '', label = '', text = ''} = {}) => ({
  dataset,
  textContent: text,
  getAttribute: (name) => ({href, 'aria-label': label}[name] || null),
});

test('開完整頁預設用觸發連結的 href，標題用 data-drawer-title', () => {
  const options = drawer.openerOptions(opener(
    {drawerOpen: '/operations/drawer/orders/?risk=outstanding', drawerTitle: '待收合計'},
    {href: '/orders/?risk=outstanding'},
  ));
  assert.equal(options.url, '/operations/drawer/orders/?risk=outstanding');
  assert.equal(options.fullUrl, '/orders/?risk=outstanding');
  assert.equal(options.title, '待收合計');
});

test('data-drawer-full 優先於 href；沒有標題時用 aria-label，再沒有用文字', () => {
  assert.equal(drawer.openerOptions(opener({drawerOpen: '/x/', drawerFull: '/full/'}, {href: '/href/'})).fullUrl, '/full/');
  assert.equal(drawer.openerOptions(opener({drawerOpen: '/x/'}, {label: '已領牌 3 台'})).title, '已領牌 3 台');
  assert.equal(drawer.openerOptions(opener({drawerOpen: '/x/'}, {text: '  12 張 '})).title, '12 張');
});

test('有修飾鍵、非左鍵或已被處理的點擊照常換頁（開新分頁）', () => {
  const click = (extra = {}) => ({defaultPrevented: false, button: 0, metaKey: false, ctrlKey: false, shiftKey: false, altKey: false, ...extra});
  assert.equal(drawer.isPlainClick(click()), true);
  assert.equal(drawer.isPlainClick(click({ctrlKey: true})), false);
  assert.equal(drawer.isPlainClick(click({metaKey: true})), false);
  assert.equal(drawer.isPlainClick(click({button: 1})), false);
  assert.equal(drawer.isPlainClick(click({defaultPrevented: true})), false);
});

test('整列可點時，勾選框、按鈕、連結不算點到列', () => {
  for (const tag of ['a', 'button', 'input', 'label', 'select', 'summary']) {
    assert.ok(drawer.INTERACTIVE.split(', ').includes(tag), tag);
  }
});
