// T-508：快照列印框連結文件字型（static/js/signed-snapshot-print.js 的 documentHtml）。
const test = require('node:test');
const assert = require('node:assert/strict');

const print = require('../../static/js/signed-snapshot-print.js');

const group = {style: '.order-doc{}', nodes: [{outerHTML: '<article>內容</article>'}]};

test('列印框在快照樣式前連結文件字型 CSS，和網頁、存檔 PDF 用同一份字型', () => {
  const html = print.documentHtml(group, '標題', '/static/css/order-document-fonts.abc123.css');
  assert.match(html, /<link rel="stylesheet" href="\/static\/css\/order-document-fonts\.abc123\.css"><style>\.order-doc\{\}<\/style>/);
  assert.doesNotMatch(html, /<script/);
});

test('字型網址跳脫引號與角括號；沒有網址時不加連結', () => {
  const html = print.documentHtml(group, '標題', '/static/x.css"><script>alert(1)</script>');
  assert.doesNotMatch(html, /<script/);
  assert.match(html, /href="\/static\/x\.css&quot;>&lt;script>/);
  assert.doesNotMatch(print.documentHtml(group, '標題'), /<link/);
  assert.doesNotMatch(print.documentHtml(group, '標題', ''), /<link/);
});
