// T-356 營運總表側邊明細依案件看（static/js/manufacturer-advance.js）：勾或取消後四個篩選的筆數各自加減。
const test = require('node:test');
const assert = require('node:assert/strict');

const advance = require('../../static/js/manufacturer-advance.js');

const none = {reimbursed: false, handed_over: false};
const paid = {reimbursed: true, handed_over: false};
const both = {reimbursed: true, handed_over: true};

test('只勾一步：那一步的篩選少一筆，全部（未結）不變', () => {
  assert.deepEqual(advance.viewDeltas(none, paid), {all: 0, reimburse: -1, handover: 0, recent: 0});
});

test('勾完第二步：未結少一筆、最近完成多一筆', () => {
  assert.deepEqual(advance.viewDeltas(paid, both), {all: -1, reimburse: 0, handover: -1, recent: 1});
});

test('復原已完成：改回未結、離開最近完成', () => {
  assert.deepEqual(advance.viewDeltas(both, paid), {all: 1, reimburse: 0, handover: 1, recent: -1});
});

test('狀態沒變：都不加減', () => {
  const deltas = advance.viewDeltas(paid, paid);
  assert.ok(Object.values(deltas).every((value) => value === 0));
});
