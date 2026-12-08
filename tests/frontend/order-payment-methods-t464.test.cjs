// T-464：中古車訂金也不能刷卡。建單／精靈的訂金付款方式（#id_deposit_method）切成中古車時拿掉「刷卡」，
// 切回其他交易類型放回原位；原本選刷卡就改回「請選擇」。static/js/order-payment-methods.js 的 syncMethodSelect。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {syncMethodSelect, methodsFor} = require('../../static/js/order-payment-methods.js');

function fakeSelect(value = '') {
  const options = ['', 'cash', 'transfer', 'card', 'other'].map(v => ({value: v}));
  const select = {
    options,
    _value: value,
    get value() { return this._value; },
    set value(next) { this._value = this.options.some(option => option.value === next) ? next : ''; },
    replaceChildren(...next) { this.options = next; },
  };
  return select;
}
const values = select => [...select.options].map(option => option.value);

test('中古車拿掉刷卡，其他選項與目前的值不變', () => {
  const select = fakeSelect('cash');
  assert.equal(syncMethodSelect(select, {usedVehicle: true}), false);
  assert.deepEqual(values(select), ['', 'cash', 'transfer', 'other']);
  assert.equal(select.value, 'cash');
});

test('原本選刷卡：切成中古車改回請選擇，並回報有改', () => {
  const select = fakeSelect('card');
  assert.equal(syncMethodSelect(select, {usedVehicle: true}), true);
  assert.equal(select.value, '');
});

test('切回其他交易類型：刷卡放回原位', () => {
  const select = fakeSelect('transfer');
  const original = [...select.options];
  syncMethodSelect(select, {usedVehicle: true});
  assert.equal(syncMethodSelect(select, {usedVehicle: false}), false);
  assert.deepEqual(values(select), ['', 'cash', 'transfer', 'card', 'other']);
  assert.ok(select.options.every((option, index) => option === original[index]));   // 同一批選項物件，屬性不丟
  assert.equal(select.value, 'transfer');
});

test('新車不動選單；沒有選單時不出錯', () => {
  const select = fakeSelect('card');
  assert.equal(syncMethodSelect(select, {usedVehicle: false}), false);
  assert.deepEqual(values(select), ['', 'cash', 'transfer', 'card', 'other']);
  assert.equal(select.value, 'card');
  assert.equal(syncMethodSelect(null, {usedVehicle: true}), false);
});

test('T-443 的付款方式明細規則不受影響', () => {
  const methods = [{value: 'cash'}, {value: 'card'}];
  assert.deepEqual(methodsFor(methods, {usedVehicle: true}).map(m => m.value), ['cash']);
});

test('order-form.js 在交易類型同步時處理訂金付款方式', () => {
  const source = fs.readFileSync(path.join(__dirname, '../../static/js/order-form.js'), 'utf8');
  const body = source.slice(source.indexOf('function syncUsedVehicleFields'), source.indexOf('function lockStoreSource'));
  assert.match(body, /DmisPaymentMethods\.syncMethodSelect\(depositMethod, \{usedVehicle: used\}\)/);
  assert.match(body, /byId\("id_deposit_method"\)/);
});
