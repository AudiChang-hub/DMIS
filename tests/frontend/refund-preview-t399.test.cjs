// T-399 A-08（使用者 2026-12-03）：取消待退款結算，填沒收金額即時顯示應退＝已確認實收－沒收；
// 超過已收時顯示和伺服器同一句錯誤；確認視窗（lock-confirm.js 讀 data-lock-values）列出已收、沒收、應退、退款方式、日期。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function element(tag) {
  const attrs = {};
  const el = {
    tag, textContent: '', hidden: false, children: [], classes: new Set(),
    classList: {toggle(name, on) { on ? el.classes.add(name) : el.classes.delete(name); }},
    setAttribute(name, value) { attrs[name] = value; }, hasAttribute: name => name in attrs,
    append(...nodes) { el.children.push(...nodes); },
    replaceChildren(...nodes) { el.children = nodes; if (!nodes.length) el.textContent = ''; },
  };
  return el;
}

function mount({received = 3000, forfeited = '', method = '', methodLabel = '', completed = ''} = {}) {
  const forfeit = {value: forfeited, dataset: {refundReceived: String(received)}};
  const preview = element('p');
  preview.hidden = true;
  const values = element('dl');
  const methodField = {value: method, selectedOptions: [{textContent: methodLabel}]};
  const completedField = {value: completed};
  const form = {
    querySelector: selector => ({'[data-refund-received]': forfeit, '[data-refund-preview]': preview,
      '[data-refund-confirm-values]': values})[selector] || null,
    elements: {namedItem: name => ({method: methodField, completed_on: completedField})[name] || null},
  };
  forfeit.closest = () => form;
  const listeners = {};
  const document = {
    readyState: 'complete',
    createElement: element,
    querySelectorAll: () => [form],
    addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
  };
  vm.runInNewContext(fs.readFileSync('static/js/refund-preview.js', 'utf8'), {document, Number, Math, String});
  const input = () => (listeners.input || []).forEach(fn => fn({target: forfeit}));
  const rows = () => values.children.map(item => ({label: item.children[0].textContent, value: item.children[1].textContent,
    missing: item.hasAttribute('data-missing')}));
  return {forfeit, preview, methodField, completedField, input, rows};
}

test('沒收 1,000：應退 $2,000＝已確認實收 $3,000－沒收 $1,000，確認視窗列出金額', () => {
  const view = mount({forfeited: '1000', method: 'cash', methodLabel: '現金', completed: '2026-12-03'});
  assert.equal(view.preview.hidden, false);
  assert.deepEqual(view.preview.children.map(node => node.textContent), ['應退', '$2,000', '＝已確認實收 $3,000－沒收 $1,000']);
  assert.deepEqual(view.rows(), [
    {label: '已確認實收', value: '3,000 元', missing: false},
    {label: '沒收金額', value: '1,000 元', missing: false},
    {label: '應退金額', value: '2,000 元', missing: false},
    {label: '退款方式', value: '現金', missing: false},
    {label: '退款完成日期', value: '2026/12/03', missing: false},
  ]);
});

test('輸入就更新；超過已收顯示伺服器同一句錯誤', () => {
  const view = mount({completed: '2026-12-03'});
  assert.equal(view.preview.hidden, true);
  view.forfeit.value = '5000';
  view.input();
  assert.equal(view.preview.hidden, false);
  assert.equal(view.preview.textContent, '沒收金額不可超過已收 3,000 元。');
  assert.ok(view.preview.classes.has('is-error'));
});

test('有應退金額沒選退款方式：確認視窗標缺；全額沒收不需退款方式', () => {
  const view = mount({forfeited: '0', completed: '2026-12-03'});
  assert.deepEqual(view.rows()[3], {label: '退款方式', value: '', missing: true});
  view.forfeit.value = '3000';
  view.input();
  assert.deepEqual(view.rows()[2], {label: '應退金額', value: '0 元', missing: false});
  assert.deepEqual(view.rows()[3], {label: '退款方式', value: '不需退款', missing: false});
});
