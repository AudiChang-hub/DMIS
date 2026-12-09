// T-490：order-form.js 是同步腳本，進頁就查適用售價；request-failure.js（window.dmisFailure）在 base.html 是 defer。
// 售價回應先到時 failureCopy() 是 undefined：售價沒帶入、回應沒讀，瀏覽器一直把請求當成未完成（CI 等不到 networkidle）。
// 實際行為由 tests/browser/vehicle_price_race_t490.py 重現；這裡守住讀回應前一定先等 defer 腳本。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const source = fs.readFileSync(path.join(__dirname, '../../static/js/order-form.js'), 'utf8');
const loadPrice = source.split('async function loadVehiclePrice(', 2)[1]?.split('\n  function roundHalfUp(', 1)[0] || '';

test('request-failure.js 仍是 defer、order-form.js 仍是同步：才需要等', () => {
  const base = fs.readFileSync(path.join(__dirname, '../../templates/base.html'), 'utf8');
  const scripts = fs.readFileSync(path.join(__dirname, '../../templates/sales/_order_form_scripts.html'), 'utf8');
  assert.match(base, /js\/request-failure\.js' %\}" defer><\/script>/);
  assert.match(scripts, /js\/order-form\.js' %\}"><\/script>/);
});

test('等到 DOMContentLoaded（defer 腳本都已執行）；已經有 dmisFailure 或頁面已解析完就不等', () => {
  assert.match(source, /const failureCopyReady = window\.dmisFailure \|\| document\.readyState !== "loading"\s*\? Promise\.resolve\(\)\s*: new Promise\(resolve => document\.addEventListener\("DOMContentLoaded", resolve, \{once: true\}\)\);/);
});

test('查適用售價：回應讀取前、錯誤訊息前都先等 failureCopyReady', () => {
  assert.ok(loadPrice, '找不到 loadVehiclePrice');
  const ready = loadPrice.indexOf('await failureCopyReady;');
  const read = loadPrice.indexOf('failureCopy().readJson(response)');
  assert.ok(ready > 0 && read > ready, '讀回應前要先 await failureCopyReady');
  assert.match(loadPrice, /await failureCopyReady;\s*if \(signal\.aborted\) return;/, '等待期間被新的查詢取代就不再處理舊回應');
  const caught = loadPrice.split('} catch (error) {', 2)[1] || '';
  assert.ok(caught.indexOf('await failureCopyReady;') >= 0 && caught.indexOf('await failureCopyReady;') < caught.indexOf('failureCopy().fromError'));
});
