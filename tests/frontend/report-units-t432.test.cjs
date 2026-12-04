// T-432 C-25：月份切換圖圖例的訂單台數寫「台」；熱度格點開的訂單面板列的是訂單，仍寫「張」。全部合成資料。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {reportMonthSwitchNotes} = require('../../static/js/report-interactions.js');

class FakeElement {
  constructor(tag, {cls = '', data = {}, text = ''} = {}, children = []) {
    this.tagName = tag; this.attrs = cls ? {class: cls} : {}; this.dataset = {...data}; this.ownText = text; this.children = []; this.parent = null;
    this.append(...children);
  }
  set className(v) { this.attrs.class = String(v); }
  cn() { return (this.attrs.class || '').split(/\s+/).filter(Boolean); }
  append(...items) { items.forEach(i => { if (typeof i === 'string') this.ownText += i; else { i.parent = this; this.children.push(i); } }); }
  after(i) { i.parent = this.parent; this.parent.children.splice(this.parent.children.indexOf(this) + 1, 0, i); }
  get textContent() { return this.ownText + this.children.map(c => c.textContent).join(''); }
  set textContent(v) { this.ownText = String(v); this.children = []; }
  descendants() { return this.children.flatMap(c => [c, ...c.descendants()]); }
  matches(sel) {
    const classes = [...sel.matchAll(/\.([\w-]+)/g)].map(m => m[1]), attrs = [...sel.matchAll(/\[([\w-]+)\]/g)].map(m => m[1]);
    const has = n => n.slice(5).replace(/-(\w)/g, (_, c) => c.toUpperCase()) in this.dataset;
    return classes.every(n => this.cn().includes(n)) && attrs.every(has);
  }
  querySelectorAll(sel) { return this.descendants().filter(n => n.matches(sel.trim().split(/\s+/).pop())); }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
}
const el = (t, o, c) => new FakeElement(t, o, c);

test('C-25 月份切換圖圖例：訂單台數寫「台」', () => {
  const chart = el('section', {data: {metricLabel: '訂單台數', total: '15'}}, [
    el('div', {cls: 'report-series-legend'}, [el('span', {text: '馭盛'}), el('span', {text: '車行'})]),
    el('div', {cls: 'report-stacks'}, ['2026/10', '2026/11', '2026/12'].map(month => el('div', {cls: 'report-stack-row'}, [
      el('div', {cls: 'report-stack-caption'}, [el('strong', {text: month})]),
      el('span', {data: {stackSegment: '', seriesLabel: '馭盛', pointValue: '3'}}),
      el('span', {data: {stackSegment: '', seriesLabel: '車行', pointValue: '2'}}),
    ]))),
  ]);
  chart.ownerDocument = {createElement: t => new FakeElement(t)};
  const plotNode = el('div'); chart.append(plotNode);
  const rows = ['2026/10', '2026/11', '2026/12'].map(month => el('tr', {data: {pointValue: '5', pointLabel: month, pointDisplay: '5'}}));
  reportMonthSwitchNotes(chart, plotNode, chart.querySelectorAll('.report-stack-row'), rows, '');
  assert.deepEqual(chart.querySelectorAll('.report-series-legend__count').map(n => n.textContent), ['9 台', '6 台']);
});

test('C-25 熱度格點開的訂單面板仍寫「張」（列的是訂單）', () => {
  const source = fs.readFileSync(path.join(__dirname, '../../static/js/report-heat.js'), 'utf8');
  assert.match(source, /const shown = Number\(button\.dataset\.heatValue\) \|\| 0, unit = ' 張';/);
  assert.match(source, /const unit = chart\.dataset\.metricLabel === '訂單台數' \? ' 台' : '';/);
});
