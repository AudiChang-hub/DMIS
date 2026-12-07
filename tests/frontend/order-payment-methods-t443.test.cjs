// T-443：中古車的付款方式選單不列「刷卡」；新車、代交車、中獎車照完整清單（static/js/order-payment-methods.js）。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {methodsFor, dropBlocked} = require('../../static/js/order-payment-methods.js');

const METHODS = [
  {value: 'cash', label: '現金'}, {value: 'card', label: '刷卡'},
  {value: 'transfer', label: '匯款'}, {value: 'installment', label: '分期'},
];
const values = list => list.map(method => method.value);

test('中古車選單不列刷卡', () => {
  assert.deepEqual(values(methodsFor(METHODS, {usedVehicle: true, current: 'cash'})), ['cash', 'transfer', 'installment']);
  assert.deepEqual(values(methodsFor(METHODS, {usedVehicle: true})), ['cash', 'transfer', 'installment']);
});

test('新車（非中古車）照完整清單，原樣回傳', () => {
  assert.equal(methodsFor(METHODS, {usedVehicle: false, current: 'card'}), METHODS);
  assert.equal(methodsFor(METHODS), METHODS);
});

test('已存的舊資料剛好是刷卡：那一列保留原值，不在載入時改掉', () => {
  assert.deepEqual(values(methodsFor(METHODS, {usedVehicle: true, current: 'card'})), ['cash', 'card', 'transfer', 'installment']);
});

test('切換成中古車時刷卡列改現金；其他交易類型不動', () => {
  const rows = [{method: 'card', amount: '30000'}, {method: 'transfer', amount: '5000'}];
  const used = dropBlocked(rows, {usedVehicle: true});
  assert.equal(used.changed, true);
  assert.deepEqual(used.rows, [{method: 'cash', amount: '30000'}, {method: 'transfer', amount: '5000'}]);
  const regular = dropBlocked(rows, {usedVehicle: false});
  assert.equal(regular.changed, false);
  assert.equal(regular.rows, rows);
  assert.equal(dropBlocked([{method: 'cash', amount: ''}], {usedVehicle: true}).changed, false);
});

test('order-form.js 的付款選單與新增列都經過 methodsFor，切換交易類型會同步', () => {
  const script = fs.readFileSync(path.join(__dirname, '../../static/js/order-form.js'), 'utf8');
  assert.match(script, /DmisPaymentMethods\.methodsFor\(methods, \{usedVehicle: isUsedVehicle\(\), current: row\.method\}\)/);
  assert.match(script, /DmisPaymentMethods\.methodsFor\(methods, \{usedVehicle: isUsedVehicle\(\)\}\)/);
  assert.match(script, /paymentSplits\.syncUsedVehicle\?\.\(\);/);
  const scripts = fs.readFileSync(path.join(__dirname, '../../templates/sales/_order_form_scripts.html'), 'utf8');
  assert.ok(scripts.indexOf('order-payment-methods.js') < scripts.indexOf('order-form.js'));
});

test('中古車收起「汰舊與補助」時，後面段落編號往前補；精靈不改號', () => {
  const script = fs.readFileSync(path.join(__dirname, '../../static/js/order-form.js'), 'utf8');
  assert.match(script, /showConditional\("subsidy", !used\)/);
  assert.match(script, /const hidden = used && !document\.querySelector\("\[data-wizard-panel\]"\);/);
  assert.match(script, /number\.textContent = String\(hidden \? base - 1 : base\);/);
  const form = fs.readFileSync(path.join(__dirname, '../../templates/sales/_order_form_content.html'), 'utf8');
  assert.equal((form.match(/data-after-subsidy/g) || []).length, 3);
  assert.match(form, /id="tradein"[^>]*\{% else %\}data-conditional="subsidy"/);
});
