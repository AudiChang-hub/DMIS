// T-367：堆疊長條浮動框逐一列出不在前 N 名的系列（灰色色塊），不再只寫「未顯示系列 N」。
const test = require('node:test');
const assert = require('node:assert/strict');
const {reportBarTooltip, reportBarTooltipText, renderReportBarTooltip} = require('../../static/js/report-tooltip.js');

const shown = [
  {label: 'UQ125DA', value: '20', display: '20', color: '#2244ee'},
  {label: 'UC125DA', value: '8', display: '8', color: '#22aa66'},
];
const hidden = [
  {label: 'GSX150', value: '1', display: '1'},
  {label: 'DS250', value: '3', display: '3'},
];

for (const [view, label] of [['月份', '2026/11'], ['年度', '2026']]) {
  test(`${view}檢視：浮動框逐一列出未顯示的型號與台數，總計等於長條`, () => {
    const tip = reportBarTooltip({pointLabel: label, pointValue: '32', pointDisplay: '32'}, shown, '訂單台數', 300, '完整篩選範圍', hidden);
    const rows = tip.entries.map(item => [item.label, item.value, Boolean(item.hidden)]);
    assert.deepEqual(rows, [['UQ125DA', 20, false], ['UC125DA', 8, false], ['DS250', 3, true], ['GSX150', 1, true]]);
    assert.ok(!tip.entries.some(item => item.label === '未顯示系列'), '不再只寫未顯示系列');
    assert.ok(tip.entries.filter(item => item.hidden).every(item => item.color === 'var(--chart-other)'), '未顯示的型號用灰色色塊');
    assert.equal(tip.entries.reduce((sum, item) => sum + item.value, 0), 32);
    assert.equal(tip.total, '32');
    assert.deepEqual([tip.hiddenTotal.display, tip.hiddenTotal.percentage], ['4', '12.5%']);
    const text = reportBarTooltipText(tip);
    assert.match(text, /DS250：3/);
    assert.match(text, /未顯示系列（圖上空白）小計：4/);
    assert.match(text, /總計：32/);
  });
}

test('沒有傳入未顯示資料時（例如舊快取）仍以差額標示未顯示系列，不冒充完整', () => {
  const tip = reportBarTooltip({pointLabel: '2026', pointValue: '32', pointDisplay: '32'}, shown, '訂單台數', 300, '完整篩選範圍');
  assert.deepEqual(tip.entries.at(-1).label, '未顯示系列');
  assert.equal(tip.entries.at(-1).value, 4);
  assert.equal(tip.hiddenTotal, null);
});

test('灰色項目在畫面上排在小計列之下，名稱只用文字節點', () => {
  const doc = {createElement: tag => ({tag, ownerDocument: doc, children: [], style: {}, className: '', setAttribute() {},
    append(...children) { this.children.push(...children); }})};
  const tip = doc.createElement('div'); tip.classList = {add() {}}; tip.replaceChildren = () => { tip.children = []; };
  const model = reportBarTooltip({pointLabel: '2026/11', pointValue: '32', pointDisplay: '32'}, shown,
    '訂單台數', 300, '完整篩選範圍', [{label: '<b>DS250</b>', value: '4', display: '4'}]);
  renderReportBarTooltip(tip, model);
  const list = tip.children.find(child => child.className === 'report-tooltip-items');
  const classes = list.children.map(child => child.className);
  assert.deepEqual(classes, ['report-tooltip-row', 'report-tooltip-row', 'report-tooltip-row report-tooltip-subtotal', 'report-tooltip-row is-hidden-series']);
  const name = list.children[3].children[0].children[1];
  assert.equal(name.textContent, '<b>DS250</b>');
  assert.equal(list.children[3].children[0].children[0].style.backgroundColor, 'var(--chart-other)');
});
