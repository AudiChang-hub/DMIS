// T-418 G：來源訂單明細凍結前幾欄。每一欄的 left＝前面凍結欄實際寬度的累加，寫在表格的 CSS 變數上，
// 明細原地換新（排序、換頁、連動篩選）或欄寬改變（字型載入、視窗縮放、打開收合）時要重算。
const test = require('node:test');
const assert = require('node:assert/strict');
const {reportRecordFreezeOffsets, initReportRecordFreeze, scanReportRecordFreeze} = require('../../static/js/report-count.js');

function fakeTable(widths, {freeze = widths.length} = {}) {
  const props = {};
  const heads = widths.map((width, index) => ({index, width, getBoundingClientRect() { return {width: this.width}; },
    getAttribute: name => (name === 'data-record-frozen' ? String(index) : null)}));
  const table = {
    dataset: {recordFreeze: String(freeze)}, style: {setProperty: (name, value) => { props[name] = value; }, getPropertyValue: name => props[name] || ''},
    querySelectorAll: selector => (selector === 'thead [data-record-frozen]' ? heads : []),
  };
  return {table, heads, props};
}

test('凍結欄的 left 是前面各欄寬度的累加（第一欄貼左）', () => {
  assert.deepEqual(reportRecordFreezeOffsets([96.5, 80, 120.25, 88, 140]), [0, 96.5, 176.5, 296.75, 384.75]);
  assert.deepEqual(reportRecordFreezeOffsets([]), []);
});

test('初始化把第 2 欄起的位移寫進表格的 CSS 變數，並在欄寬改變時重算', () => {
  const observed = [];
  global.ResizeObserver = class { constructor(callback) { this.callback = callback; observed.push(this); } observe(node) { (this.nodes ||= []).push(node); } };
  try {
    const {table, heads, props} = fakeTable([100, 80, 120, 90, 150]);
    initReportRecordFreeze(table);
    assert.equal(props['--record-freeze-1'], '100px');
    assert.equal(props['--record-freeze-2'], '180px');
    assert.equal(props['--record-freeze-3'], '300px');
    assert.equal(props['--record-freeze-4'], '390px');
    assert.equal(table.dataset.recordFreezeReady, 'true');
    assert.equal(observed.length, 1);
    assert.equal(observed[0].nodes.length, 5);
    heads[0].width = 110; // 字型載入後第一欄變寬
    observed[0].callback([]);
    assert.equal(props['--record-freeze-4'], '400px');
    initReportRecordFreeze(table); // 同一張表不重複綁
    assert.equal(observed.length, 1);
  } finally { delete global.ResizeObserver; }
});

test('掃描只處理尚未初始化、有凍結欄的表格（明細原地換新時找得到新表）', () => {
  const first = fakeTable([50, 60, 70, 80]);
  const second = fakeTable([40, 40, 40, 40]);
  second.table.dataset.recordFreezeReady = 'true';
  const root = {querySelectorAll: selector => (selector === 'table[data-record-freeze]' ? [first.table, second.table] : [])};
  scanReportRecordFreeze(root);
  assert.equal(first.props['--record-freeze-3'], '180px');
  assert.equal(second.props['--record-freeze-1'], undefined);
});
