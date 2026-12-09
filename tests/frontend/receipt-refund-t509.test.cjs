// T-509（使用者 2026-12-09：「應該就統一開放負數，將實際的顯示出來，該寫收就寫收該寫退就寫退」）：
// 收款列自動儲存後，頁首收款格與收入與支出的尾款依 customer_overpaid 切換「應收／已收清／應退 −$X」三種狀態。
const test = require('node:test');
const assert = require('node:assert/strict');
const {showReceiptRefund} = require('../../static/js/order-workspace.js');

function el(extra = {}) {
  return {hidden: false, dataset: {}, parentElement: null, ...extra};
}

// 頁首：尚欠／應退／已收清三個 em；merge 先依 customer_due 設好尚欠與已收清（T-399），再呼叫 showReceiptRefund。
function mount() {
  const due = el(), refund = el({hidden: true}), settled = el({hidden: true});
  const dueStrong = el(), dueValue = el(), dueLabel = el();
  dueValue.parentElement = dueStrong;
  const refundAmount = el({hidden: true}), refundLabel = el({hidden: true});
  const balance = el({querySelectorAll: selector => ({
    '.is-refund': [refundAmount, refundLabel],
    '[data-receipt-value="delivery_due"]': [dueValue],
    '.is-due > span:not(.is-refund)': [dueLabel],
  })[selector] || []});
  const scope = {querySelectorAll: selector => ({
    '[data-hero-overpaid]': [refund],
    '[data-hero-receipt] [data-hero-settled]': [settled],
    '[data-receipt-balance]': [balance],
  })[selector] || []};
  const t399 = summary => {  // 同 merge 的 T-399 A-05 那兩行
    const isSettled = Number(summary.customer_due) <= 0;
    due.hidden = isSettled;
    settled.hidden = !isSettled;
    showReceiptRefund(scope, summary);
  };
  return {due, refund, settled, dueStrong, dueLabel, refundAmount, refundLabel, balance, update: t399};
}

test('多收：頁首只顯示應退，尾款區換成 −$X／多收，應退，琥珀狀態', () => {
  const view = mount();
  view.update({customer_due: '0', customer_overpaid: '106'});
  assert.deepEqual([view.due.hidden, view.refund.hidden, view.settled.hidden], [true, false, true]);
  assert.equal(view.balance.dataset.state, 'refund');
  assert.deepEqual([view.refundAmount.hidden, view.refundLabel.hidden], [false, false]);
  assert.deepEqual([view.dueStrong.hidden, view.dueLabel.hidden], [true, true]);
});

test('少收：頁首顯示尚欠，尾款區照舊寫還要收', () => {
  const view = mount();
  view.update({customer_due: '0', customer_overpaid: '106'});
  view.update({customer_due: '2050', customer_overpaid: '0'});
  assert.deepEqual([view.due.hidden, view.refund.hidden, view.settled.hidden], [false, true, true]);
  assert.equal(view.balance.dataset.state, undefined);
  assert.deepEqual([view.refundAmount.hidden, view.refundLabel.hidden], [true, true]);
  assert.deepEqual([view.dueStrong.hidden, view.dueLabel.hidden], [false, false]);
});

test('剛好收清（含已退客人後）：頁首寫已收清，不出現應退', () => {
  const view = mount();
  view.update({customer_due: '0', customer_overpaid: '1950'});
  view.update({customer_due: '0', customer_overpaid: '0'});
  assert.deepEqual([view.due.hidden, view.refund.hidden, view.settled.hidden], [true, true, false]);
  assert.equal(view.balance.dataset.state, undefined);
  assert.equal(view.refundAmount.hidden, true);
});
