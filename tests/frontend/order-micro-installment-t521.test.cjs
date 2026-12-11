// T-521：微電車分期金額可大於車價（static/js/order-form.js）。
// 付款只有分期、金額大於售價時車價維持售價；一般車與含現金的多筆照舊「車價＝各筆合計」；
// 既有訂單比對開頁時存的車價，不在開頁時改掉已存的成交價；微電車分期的訂金頁只寫「分期」與金額。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const source = fs.readFileSync(path.join(__dirname, '../../static/js/order-form.js'), 'utf8');
const splits = source.slice(source.indexOf('const paymentSplits = (() => {'), source.indexOf('// 計價基準（隱藏欄位）由付款明細推導'));
const totals = source.slice(source.indexOf('function updateIntakeTotals()'), source.indexOf('const balanceBox = intakeTotals'));

test('只有微電車、付款全是分期、金額大於售價時車價維持售價', () => {
  assert.match(splits, /const microOver = micro && rows\.every\(row => row\.method === "installment"\)/);
  assert.match(splits, /total > systemPrice/);
  assert.match(splits, /String\(microOver \? systemPrice : total\)/);
  assert.match(splits, /const micro = vehicleEnergyType\?\.value === "micro_electric"/);
});

test('既有訂單用開頁時存的車價比對，換車型或付款方式（force）才改用售價', () => {
  assert.match(splits, /let microBase = editingOrderId && savedVehiclePrice > 0 \? savedVehiclePrice : null;/);
  assert.match(splits, /if \(force \|\| !editingOrderId \|\| microBase === null\) microBase = Number\(price\);/);
});

test('付款方式說明：微電車換成分期可大於車價的說法，一般車照舊', () => {
  assert.match(splits, /hint\.textContent = micro \? hint\.dataset\.microHint : hint\.dataset\.defaultHint/);
  const template = fs.readFileSync(path.join(__dirname, '../../templates/sales/_order_form_content.html'), 'utf8');
  assert.match(template, /data-micro-hint="[^"]*可以大於車價[^"]*不可超過總價[^"]*"/);
  assert.match(template, /data-payment-splits-hint[^>]*>客人同時用多種方式付款時，逐筆新增並填各自金額；車價＝各筆合計。<\/span>/);
});

test('訂金頁：微電車分期只寫「分期」，不寫由分期公司支付；一般車保留原字', () => {
  assert.match(totals, /financedLabel\.textContent = microInstallment \? "分期" : financedLabel\.dataset\.defaultText/);
  assert.match(totals, /financedNote\.textContent = microInstallment \? "不算在上面的合計" : financedNote\.dataset\.defaultText/);
  assert.match(totals, /values\.vehicle < 0 \? "分期代付其他費用" : "自付車款"/);
  assert.match(totals, /Math\.min\(installmentFinancedAmount\(\), vehicle \|\| 0\)/);   // 一般車照舊截在車價
});
