// T-397 A-01：原地更新把伺服器提示換成浮動提示時，選用的連結要一起帶過去；沒有連結的提示照舊只有文字。
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {messageLink, withoutLink} = require('../../static/js/inplace-regions.js');

function fakeToast(anchor) {
  return {querySelector: selector => (selector === 'a.message-link' ? anchor : null)};
}
function fakeAnchor(href, label) {
  return {getAttribute: name => (name === 'href' ? href : null), textContent: label};
}

test('沒有連結的提示：不帶連結，文字原樣保留', () => {
  assert.equal(messageLink(fakeToast(null)), null);
  assert.equal(withoutLink('已儲存。', null), '已儲存。');
  assert.equal(withoutLink('', null), '');
});

test('有連結的提示：取出站內網址與文字，提示文字去掉結尾的連結文字', () => {
  const link = messageLink(fakeToast(fakeAnchor('/orders/7/?tab=closing#step-closing', ' 前往結案 ')));
  assert.deepEqual(link, {href: '/orders/7/?tab=closing#step-closing', label: '前往結案'});
  const text = '車輛交付完成，訂單進入「已交車／待結案」；再到「取消與結案」按「確認結案」。 前往結案';
  assert.equal(withoutLink(text, link), '車輛交付完成，訂單進入「已交車／待結案」；再到「取消與結案」按「確認結案」。');
});

test('只接受站內路徑：外部或協定相對網址不轉成連結', () => {
  assert.equal(messageLink(fakeToast(fakeAnchor('https://example.com/', '外部'))), null);
  assert.equal(messageLink(fakeToast(fakeAnchor('//example.com/', '外部'))), null);
  assert.equal(messageLink(fakeToast(fakeAnchor('javascript:alert(1)', 'x'))), null);
  assert.equal(messageLink(fakeToast(fakeAnchor('', 'x'))), null);
});
