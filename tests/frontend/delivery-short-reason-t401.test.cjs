// T-401 A-11（使用者 2026-12-04 照提案）：實收不足時，交車按鈕旁直接寫原因「還差 $X，補足後才能完成交車」，
// 並列出應收與目前填的實收；實收還沒填寫「先填實收金額（應收 $Y）」；足額、多收、應收 0 時恢復原本的說明。
// 數字一律讀 data-delivery-due（和上方尾款區同一份），按鈕停用規則不變。收款日期不預填（T-130）。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function node(extra = {}) {
  return {hidden: false, textContent: '', dataset: {}, classList: {toggle() {}}, setAttribute() {}, addEventListener() {}, ...extra};
}

function mount(due, {blocked = false} = {}) {
  const listeners = {};
  const amount = node({value: '', required: true, labels: [],
    addEventListener(type, fn) { (listeners[type] ||= []).push(fn); }, focus() { amount.focused = true; }});
  const parts = {'[data-balance-received]': node(), '[data-balance-gap-label]': node(), '[data-balance-gap]': node(), '[data-balance-state]': node()};
  const summary = node({querySelector: selector => parts[selector]});
  const fieldset = node({dataset: {deliveryDue: String(due)},
    querySelector: selector => ({'[data-balance-summary]': summary})[selector] || null,
    addEventListener(type, fn) { (listeners[type] ||= []).push(fn); }});
  const button = node({disabled: false});
  const blockers = node({hidden: !blocked});
  const copy = node();
  const shortTitle = node();
  const shortDetail = node();
  const shortLink = node({addEventListener(type, fn) { (listeners[`link:${type}`] ||= []).push(fn); }});
  const shortBox = node({hidden: true});
  const form = node({elements: {namedItem: () => amount},
    querySelector: selector => ({
      '.delivery-completion-actions button[type="submit"]': button, '[data-delivery-blockers]': blockers,
      '[data-delivery-copy]': copy, '[data-delivery-short]': shortBox, '[data-delivery-short-title]': shortTitle,
      '[data-delivery-short-detail]': shortDetail, '[data-delivery-short-link]': shortLink,
    })[selector] || null,
    querySelectorAll: () => []});
  const document = {getElementById: id => (id === 'delivery-balance' ? fieldset : null), addEventListener() {}};
  const context = {document, MutationObserver: class { observe() {} }, Event: class {}, Number, Math, String, Boolean, Array};
  vm.runInNewContext(fs.readFileSync('static/js/delivery-form.js', 'utf8'), context);
  context.bindDeliveryForms({querySelectorAll: () => [form]});
  const fire = type => (listeners[type] || []).forEach(fn => fn({preventDefault() {}}));
  const type = value => { amount.value = value; fire('input'); };
  return {amount, button, fieldset, copy, shortBox, shortTitle, shortDetail, fire, type};
}

test('實收還沒填：寫「先填實收金額（應收 $Y）」，原本的說明收起，按鈕停用', () => {
  const view = mount(70364);
  assert.equal(view.shortBox.hidden, false);
  assert.equal(view.copy.hidden, true);
  assert.equal(view.shortTitle.textContent, '先填實收金額（應收 $70,364）');
  assert.equal(view.button.disabled, true);
});

test('實收不足：寫「還差 $X，補足後才能完成交車」與應收、實收', () => {
  const view = mount(70364);
  view.type('1000');
  assert.equal(view.shortBox.hidden, false);
  assert.equal(view.copy.hidden, true);
  assert.equal(view.shortTitle.textContent, '還差 $69,364，補足後才能完成交車');
  assert.equal(view.shortDetail.textContent, '應收 $70,364、實收目前填 $1,000。');
  assert.equal(view.button.disabled, true);
});

test('剛好足額與多收：恢復原本的說明，按鈕可按', () => {
  const view = mount(70364);
  view.type('70364');
  assert.equal(view.shortBox.hidden, true);
  assert.equal(view.copy.hidden, false);
  assert.equal(view.button.disabled, false);
  view.type('80000');
  assert.equal(view.shortBox.hidden, true);
  assert.equal(view.copy.hidden, false);
  assert.equal(view.button.disabled, false);
});

test('應收 0：不出現「還差」', () => {
  const view = mount(0);
  assert.equal(view.shortBox.hidden, true);
  assert.equal(view.copy.hidden, false);
  assert.equal(view.button.disabled, false);
});

test('收款列存檔讓應收變動（delivery:due）：文字跟著最新應收', () => {
  const view = mount(70364);
  view.type('1000');
  view.fieldset.dataset.deliveryDue = '5000';
  view.fire('delivery:due');
  assert.equal(view.shortTitle.textContent, '還差 $4,000，補足後才能完成交車');
  assert.equal(view.shortDetail.textContent, '應收 $5,000、實收目前填 $1,000。');
  view.fieldset.dataset.deliveryDue = '0';
  view.fire('delivery:due');
  assert.equal(view.shortBox.hidden, true);
  assert.equal(view.copy.hidden, false);
});

test('「回到實收金額」把焦點移回實收欄', () => {
  const view = mount(70364);
  view.fire('link:click');
  assert.equal(view.amount.focused, true);
});
