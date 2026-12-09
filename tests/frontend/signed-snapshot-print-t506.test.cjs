// T-506：快照列印頁的組合（static/js/signed-snapshot-print.js）與簽名畫布倍率（static/js/signature-pad.js）。
const test = require('node:test');
const assert = require('node:assert/strict');

const print = require('../../static/js/signed-snapshot-print.js');
const pad = require('../../static/js/signature-pad.js');

const node = (tagName, classes = [], html = '') => ({
  tagName,
  classList: {contains: (name) => classes.includes(name)},
  outerHTML: html || `<${tagName.toLowerCase()} class="${classes.join(' ')}"></${tagName.toLowerCase()}>`,
});

test('只留勾選的聯別，連同它前面的具名頁面樣式', () => {
  const storeStyle = node('STYLE', [], '<style>store</style>');
  const store = node('ARTICLE', ['order-doc', 'order-doc--store']);
  const customerStyle = node('STYLE', [], '<style>customer</style>');
  const customer = node('ARTICLE', ['order-doc', 'order-doc--customer']);
  const children = [storeStyle, store, customerStyle, customer];
  assert.deepEqual(print.pickNodes(children, ['customer']), [customerStyle, customer]);
  assert.deepEqual(print.pickNodes(children, ['store', 'customer']), children);
  // 個資同意書不分聯：keep 空就全部留下。
  const privacy = node('ARTICLE', ['order-doc', 'order-doc--privacy']);
  assert.deepEqual(print.pickNodes([privacy], []), [privacy]);
});

test('樣式相同的合併成一個列印框；不同的分開，順序照勾選', () => {
  const a = node('ARTICLE', [], '<article>A</article>');
  const b = node('ARTICLE', [], '<article>B</article>');
  const c = node('ARTICLE', [], '<article>C</article>');
  const groups = print.groupByStyle([
    {style: 'v1', nodes: [a], label: '車輛訂購單'},
    {style: 'v2', nodes: [b], label: '個人資料使用同意書'},
    {style: 'v1', nodes: [c], label: '個資同意書'},
  ]);
  assert.equal(groups.length, 2);
  assert.deepEqual(groups[0].nodes, [a, c]);
  assert.deepEqual(groups[0].labels, ['車輛訂購單', '個資同意書']);
  assert.equal(print.groupByStyle([{style: 'v1', nodes: [a], label: 'x'}, {style: 'v1', nodes: [b], label: 'y'}]).length, 1);
});

test('列印框的文件只有樣式與文件，沒有 script，標題跳脫', () => {
  const html = print.documentHtml({style: '.order-doc{}', nodes: [node('ARTICLE', [], '<article>內容</article>')]},
    'A<B> & C');
  assert.match(html, /<style>\.order-doc\{\}<\/style>/);
  assert.match(html, /<main class="order-doc-stack"><article>內容<\/article><\/main>/);
  assert.match(html, /<title>A&lt;B> &amp; C<\/title>/);
  assert.doesNotMatch(html, /<script/);
});

test('簽名畫布倍率至少 3、最多 4', () => {
  assert.equal(pad.signatureCanvasRatio(1), 3);
  assert.equal(pad.signatureCanvasRatio(2), 3);
  assert.equal(pad.signatureCanvasRatio(undefined), 3);
  assert.equal(pad.signatureCanvasRatio(3.5), 3.5);
  assert.equal(pad.signatureCanvasRatio(5), 4);
});

test('桌機寬簽名框（1338 CSS px）畫布長邊不超過伺服器上限 4000 px', () => {
  const ratio = pad.signatureCanvasRatio(1, 1338, 240);
  assert.ok(Math.round(1338 * ratio) <= 4000, `canvas ${Math.round(1338 * ratio)} px`);
  assert.ok(ratio > 2.9);
  // 平板（760 CSS px）照樣 3 倍。
  assert.equal(pad.signatureCanvasRatio(2, 760, 240), 3);
});
