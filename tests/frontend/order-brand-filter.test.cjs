// T-384：全部訂單「品牌」多選沿用車行／平台的選擇器規則（static/js/order-source-filter.js）。
// 品牌只有一組、沒有整組選項與組名；母品牌、子品牌各自一項，勾母品牌不會帶入子品牌；子品牌用母品牌名稱也找得到。
const test = require('node:test');
const assert = require('node:assert/strict');
const f = require('../../static/js/order-source-filter.js');

const groups = [{key: '', label: '', options: [
  {value: '示範甲牌', label: '示範甲牌'},
  {value: '示範甲子牌', label: '示範甲子牌', child: true, tag: '示範甲牌 子品牌', search: '示範甲牌 示範甲子牌'},
  {value: '示範乙牌', label: '示範乙牌'},
  {value: 'Syn Brand', label: 'Syn Brand'},
]}];

test('母品牌、子品牌各自勾選，可以只勾一個或複選', () => {
  assert.deepEqual(f.toggle([], '示範甲牌', groups), ['示範甲牌']);
  assert.equal(f.isSelected(['示範甲牌'], '示範甲子牌', groups), false, '勾母品牌不會帶入子品牌');
  assert.deepEqual(f.toggle([], '示範甲子牌', groups), ['示範甲子牌']);
  let tokens = f.toggle(f.toggle([], '示範甲子牌', groups), '示範甲牌', groups);
  assert.deepEqual(tokens, ['示範甲牌', '示範甲子牌'], '依選項順序排好');
  tokens = f.toggle(tokens, '示範乙牌', groups);
  assert.equal(f.summarize(tokens, groups, '個'), '示範甲牌 等 3 個');
  assert.deepEqual(f.toggle(tokens, '示範甲牌', groups), ['示範甲子牌', '示範乙牌']);
  assert.equal(f.summarize(['示範甲牌', 'Syn Brand'], groups, '個'), '示範甲牌、Syn Brand');
});

test('沒有整組選項：打字找不會多出整組；子品牌用母品牌名稱也找得到', () => {
  const all = f.matchGroups(groups, '');
  assert.equal(all[0].all, null);
  assert.equal(all[0].options.length, 4);
  assert.deepEqual(f.matchGroups(groups, '甲牌')[0].options.map((option) => option.value), ['示範甲牌', '示範甲子牌']);
  assert.deepEqual(f.matchGroups(groups, '子牌')[0].options.map((option) => option.value), ['示範甲子牌']);
  assert.deepEqual(f.matchGroups(groups, 'synbrand')[0].options.map((option) => option.value), ['Syn Brand']);
  assert.deepEqual(f.matchGroups(groups, '不存在'), []);
});

test('網址值：逗號分隔，空值、未知值、重複值整理掉', () => {
  assert.deepEqual(f.parse('示範乙牌, 示範甲牌,示範甲牌,bogus,', groups), ['示範甲牌', '示範乙牌']);
  assert.deepEqual(f.parse('', groups), []);
});
