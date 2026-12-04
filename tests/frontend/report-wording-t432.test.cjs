// T-432（T-400 線③）：報表中心說法。C-22 依領牌日的報表把沒有領牌日的單寫「還沒領牌」，依其他日期的照舊。全部合成資料。
const test = require('node:test');
const assert = require('node:assert/strict');
const {reportMonthSwitchNotes} = require('../../static/js/report-interactions.js');
const {reportHeatData, reportHeatUndatedNote} = require('../../static/js/report-heat.js');

class FakeElement {
  constructor(tag, {cls = '', data = {}, text = ''} = {}, children = []) {
    this.tagName = tag; this.attrs = cls ? {class: cls} : {}; this.dataset = {...data};
    this.ownText = text; this.children = []; this.parent = null;
    this.append(...children);
  }
  set className(v) { this.attrs.class = String(v); }
  cn() { return (this.attrs.class || '').split(/\s+/).filter(Boolean); }
  append(...items) { items.forEach(i => { if (typeof i === 'string') this.ownText += i; else { i.parent = this; this.children.push(i); } }); }
  after(i) { i.parent = this.parent; this.parent.children.splice(this.parent.children.indexOf(this) + 1, 0, i); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  get textContent() { return this.ownText + this.children.map(c => c.textContent).join(''); }
  set textContent(v) { this.ownText = String(v); this.children = []; }
  descendants() { return this.children.flatMap(c => [c, ...c.descendants()]); }
  matches(sel) {
    const classes = [...sel.matchAll(/\.([\w-]+)/g)].map(m => m[1]), attrs = [...sel.matchAll(/\[([\w-]+)\]/g)].map(m => m[1]);
    const tag = /^([a-z0-9]*)/i.exec(sel)[1];
    const has = n => n.startsWith('data-') ? n.slice(5).replace(/-(\w)/g, (_, c) => c.toUpperCase()) in this.dataset : n in this.attrs;
    return (!tag || this.tagName.toLowerCase() === tag.toLowerCase()) && classes.every(n => this.cn().includes(n)) && attrs.every(has);
  }
  querySelectorAll(sel) { return this.descendants().filter(n => n.matches(sel.trim().split(/\s+/).pop())); }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
}
const doc = {createElement: t => new FakeElement(t)};
const el = (t, o, c) => new FakeElement(t, o, c);

// 月份切換圖：2026/10、2026/11 各 5 台，另有 2 台沒有日期（最後一列），合計 12。
function monthChart(undatedLabel) {
  const labels = ['2026/10', '2026/11', undatedLabel];
  const chart = el('section', {cls: 'report-chart', data: {chart: 'stacked', dimension: 'month', total: '12', metricLabel: '訂單台數'}}, [
    el('div', {cls: 'report-series-legend'}, [el('span', {text: '馭盛'})]),
    el('div', {cls: 'report-stacks'}, labels.map(label => el('div', {cls: 'report-stack-row'}, [
      el('div', {cls: 'report-stack-caption'}, [el('strong', {text: label})]),
      el('span', {data: {stackSegment: '', seriesLabel: '馭盛', pointValue: '1', pointDisplay: '1'}}),
    ]))),
  ]);
  chart.ownerDocument = doc;
  const rows = labels.map((label, index) => el('tr', {data: {pointValue: index === 2 ? '2' : '5', pointDisplay: index === 2 ? '2' : '5', pointLabel: label}}));
  const plotNode = el('div'); chart.append(plotNode);
  reportMonthSwitchNotes(chart, plotNode, chart.querySelectorAll('.report-stack-row'), rows, '');
  return chart.querySelector('p').textContent;
}

test('C-22 依領牌日：圖下寫「還沒領牌（沒有領牌日）……但算在合計 N 台裡」', () => {
  const note = monthChart('未領牌');
  assert.match(note, /另有 2 台還沒領牌（沒有領牌日），不畫在月份圖，但算在合計 12 台裡。/);
  assert.doesNotMatch(note, /日期未填寫/);
});

test('C-22 依成立日：圖下照舊寫「日期未填寫」', () => {
  const note = monthChart('日期未填寫');
  assert.match(note, /日期未填寫，不畫在月份圖，仍算在合計/);
  assert.doesNotMatch(note, /領牌/);
});

// 熱度格（車行版）：每列一家車行、細分是月份；沒有日期的那一段標籤是「未領牌」或「日期未填寫」。
function heatChart(undatedLabel) {
  const segment = (label, value) => ({dataset: {seriesLabel: label, pointValue: String(value)}, querySelector: () => null});
  const group = (name, segments) => ({querySelector: () => ({textContent: name}), querySelectorAll: () => segments});
  const groups = [group('示範車行甲', [segment('2026/11', 3), segment(undatedLabel, 2)]), group('示範車行乙', [segment('2026/09', 1)])];
  const rows = [{dataset: {pointValue: '5'}}, {dataset: {pointValue: '1'}}];
  return {dataset: {dimension: 'legacy_dealer', series: 'month', metricLabel: '訂單台數', total: '6'},
    querySelectorAll: selector => (selector === '.report-stack-row' ? groups : selector.startsWith('.report-results') ? rows : [])};
}

test('C-22 熱度格依領牌日：寫「還沒領牌」與合計', () => {
  const data = reportHeatData(heatChart('未領牌'));
  assert.equal(data.undated, 2);
  assert.equal(reportHeatUndatedNote(data, ' 台'), '另有 2 台還沒領牌（沒有領牌日），不在每月格子裡，但算在合計 6 台裡');
});

test('C-22 熱度格依其他日期：照舊寫「日期未填寫」', () => {
  const data = reportHeatData(heatChart('日期未填寫'));
  assert.equal(reportHeatUndatedNote(data, ' 張'), '另有 2 張日期未填寫，不在每月格子裡，仍算在台數');
  assert.equal(reportHeatUndatedNote({...data, undated: 0}, ' 台'), '');
});
