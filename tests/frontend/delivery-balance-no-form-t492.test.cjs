// T-492（使用者 2026-12-09）：還沒領牌時交車頁沒有交車表單，尾款區右欄沒被綁定。
// 改配件自動儲存後，左邊「應收怎麼算」與應收換成新的 $0，右欄的尚差、實收必填、提示卻停在載入時的 $910。
// 沒有交車表單時，右欄也要跟著最新應收更新，和左邊同一個數字。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function node(extra = {}) {
  return {hidden: false, textContent: '', dataset: {}, classList: {toggle() {}}, setAttribute() {}, addEventListener() {}, ...extra};
}

// 交車頁還沒開放交車（未領牌）：只有尾款區，沒有 .delivery-completion-form。
function mountWithoutForm(due) {
  const listeners = {};
  const on = (type, fn) => { (listeners[type] ||= []).push(fn); };
  const mark = node({textContent: '必填'});
  const amount = node({value: '', required: true, labels: [{querySelector: () => mark}], addEventListener: on});
  const parts = {'[data-balance-received]': node({textContent: '—'}), '[data-balance-gap-label]': node({textContent: '尚差'}),
    '[data-balance-gap]': node({textContent: `$${due.toLocaleString('zh-TW')}`}), '[data-balance-state]': node()};
  const summary = node({querySelector: selector => parts[selector]});
  const hint = node();
  const zeroHint = node({hidden: true});
  const fieldset = node({dataset: {deliveryDue: String(due)}, addEventListener: on,
    querySelector: selector => ({'[data-balance-hint]': hint, '[data-balance-hint-zero]': zeroHint, '[data-balance-summary]': summary,
      '[name="balance-received_amount"]': amount})[selector] || null});
  const document = {getElementById: id => (id === 'delivery-balance' ? fieldset : null), addEventListener() {}};
  const context = {document, MutationObserver: class { observe() {} }, Event: class {}, Number, Math, String, Boolean, Array};
  vm.runInNewContext(fs.readFileSync('static/js/delivery-form.js', 'utf8'), context);
  context.bindDeliveryForms({querySelectorAll: () => []});
  // 模擬 order-workspace.js 的 merge：自動儲存回應換新應收後發 delivery:due。
  const autosave = (next, overpaid = 0) => {
    fieldset.dataset.deliveryDue = String(next);
    fieldset.dataset.deliveryOverpaid = String(overpaid);
    (listeners['delivery:due'] || []).forEach(fn => fn());
  };
  const type = value => { amount.value = value; (listeners.input || []).forEach(fn => fn()); };
  return {amount, mark, hint, zeroHint, summary, gap: parts['[data-balance-gap]'], label: parts['[data-balance-gap-label]'],
    received: parts['[data-balance-received]'], state: parts['[data-balance-state]'], autosave, type};
}

test('未領牌：改配件讓應收從 910 變 0，尚差跟著變、實收免填、提示換成免填', () => {
  const view = mountWithoutForm(910);
  view.autosave(0);
  assert.equal(view.gap.textContent, '$0');
  assert.equal(view.label.textContent, '尚差');
  assert.equal(view.amount.required, false);
  assert.equal(view.mark.hidden, true);
  assert.equal(view.hint.hidden, true);
  assert.equal(view.zeroHint.hidden, false);
  assert.doesNotMatch(view.state.textContent, /填入實收金額/);
});

test('未領牌：改配件讓應收從 0 變 910（訂金 86,000、總價 86,910），尚差＝應收 910、實收必填', () => {
  const view = mountWithoutForm(0);
  assert.equal(view.amount.required, false);
  view.autosave(910);
  assert.equal(view.gap.textContent, '$910');
  assert.equal(view.amount.required, true);
  assert.equal(view.mark.hidden, false);
  assert.equal(view.hint.hidden, false);
  assert.equal(view.zeroHint.hidden, true);
});

test('未領牌：右欄的實收與尚差跟著輸入即時更新（與有交車表單時同一規則）', () => {
  const view = mountWithoutForm(910);
  view.type('500');
  assert.equal(view.received.textContent, '$500');
  assert.equal(view.gap.textContent, '$410');
  view.type('1000');
  assert.equal(view.label.textContent, '多收');
  assert.equal(view.gap.textContent, '$90');
});

test('現金單多收（使用者選 A）：自動儲存後應收 0、多收 1,710，右欄寫應退客人 $1,710，實收免填', () => {
  const view = mountWithoutForm(910);
  view.autosave(0, 1710);
  assert.equal(view.label.textContent, '應退客人');
  assert.equal(view.gap.textContent, '$1,710');
  assert.equal(view.summary.dataset.state, 'refund');  // 多收換提醒色（CSS data-state="refund"）
  assert.match(view.state.textContent, /多收 \$1,710，應退客人/);
  assert.equal(view.amount.required, false);
  assert.equal(view.zeroHint.hidden, false);
  // 之後補了配件、應收回到正數：照舊寫尚差，不殘留應退。
  view.autosave(500, 0);
  assert.equal(view.label.textContent, '尚差');
  assert.equal(view.gap.textContent, '$500');
  assert.equal(view.summary.dataset.state, 'empty');
  assert.equal(view.amount.required, true);
});
