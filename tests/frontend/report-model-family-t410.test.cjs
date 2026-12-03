// T-410：電動車／油車銷售統計的型號圖標籤改成「車種（型號）」後，配色改依原型號文字（data-color-key）取色，
// 畫出來的顏色要和改前（標籤就是型號）一模一樣。全部為合成資料，型號是公開產品型號。
const test = require('node:test');
const assert = require('node:assert/strict');
const {reportChartOverviewColor, reportStackPlot, reportElectricColor} = require('../../static/js/report-interactions.js');

globalThis.getComputedStyle = () => ({});

class FakeElement {
  constructor(tag, {cls = '', data = {}, text = '', style = {}} = {}, children = []) {
    this.tagName = tag; this.attrs = cls ? {class: cls} : {}; this.dataset = {...data}; this.style = {...style};
    this.ownText = text; this.children = []; this.parent = null;
    this.classList = {add: (...names) => { this.attrs.class = [...new Set([...this.classNames(), ...names])].join(' '); },
      contains: name => this.classNames().includes(name)};
    this.append(...children);
  }
  classNames() { return (this.attrs.class || '').split(/\s+/).filter(Boolean); }
  append(...items) { items.forEach(item => { if (typeof item === 'string') this.ownText += item; else { item.parent = this; this.children.push(item); } }); }
  prepend(item) { item.parent = this; this.children.unshift(item); }
  setAttribute(key, value) { this.attrs[key] = String(value); }
  getAttribute(key) { return key in this.attrs ? this.attrs[key] : null; }
  get textContent() { return this.ownText + this.children.map(child => child.textContent).join(''); }
  set textContent(value) { this.ownText = String(value); this.children = []; }
  descendants() { return this.children.flatMap(child => [child, ...child.descendants()]); }
  matches(compound) {
    const classes = [...compound.matchAll(/\.([\w-]+)/g)].map(match => match[1]);
    const attrs = [...compound.matchAll(/\[([\w-]+)\]/g)].map(match => match[1]);
    const tag = /^([a-z0-9]*)/i.exec(compound)[1];
    const has = name => name.startsWith('data-') ? name.slice(5).replace(/-(\w)/g, (_, ch) => ch.toUpperCase()) in this.dataset : name in this.attrs;
    return (!tag || this.tagName.toLowerCase() === tag.toLowerCase()) && classes.every(name => this.classNames().includes(name)) && attrs.every(has);
  }
  querySelectorAll(selector) { return this.descendants().filter(node => node.matches(selector.trim().split(/\s+/).pop())); }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  getBoundingClientRect() { return {width: 800, left: 0, top: 0, right: 800, bottom: 400}; }
}
const fakeDocument = {createElementNS: (ns, tag) => new FakeElement(tag), createElement: tag => new FakeElement(tag)};

const MODELS = [['EV060L', 'Fun（EV060L）', 3], ['EV076SZV', '76 Belt（EV076SZV）', 2], ['EV076S', 'Run（EV076S）', 1]];

// 月份圖：一個月一根長條，細分是型號。withKey＝改後（標籤是車種（型號），另帶 data-color-key）；否則＝改前（標籤就是型號）。
function monthChart(withKey) {
  const el = (tag, options, children) => new FakeElement(tag, options, children);
  const months = ['2026/09', '2026/10'];
  const chart = el('section', {cls: 'report-chart', data: {chart: 'stacked', dimension: 'month', series: 'legacy_model', palette: '', chartIndex: '0'}}, [
    el('h2', {text: '電動車每月銷售型號'}),
    el('div', {cls: 'report-stacks'}, months.map(month => el('div', {cls: 'report-stack-row'}, [
      el('div', {cls: 'report-stack-caption'}, [el('strong', {text: month})]),
      ...MODELS.map(([model, label, value]) => el('span', {cls: 'report-stack-segment', style: {backgroundColor: ''},
        data: {stackSegment: '', seriesLabel: withKey ? label : model, ...(withKey ? {colorKey: model} : {}),
          pointLabel: `${month} · ${withKey ? label : model}`, pointValue: String(value), pointDisplay: String(value)}})),
    ]))),
  ]);
  chart.ownerDocument = fakeDocument;
  const rows = months.map(month => el('tr', {data: {pointValue: '6', pointLabel: month, pointDisplay: '6'}}));
  return {chart, groups: chart.querySelectorAll('.report-stack-row'), rows};
}

function fills(withKey, layout) {
  const {chart, groups, rows} = monthChart(withKey);
  const colorOf = (label, fallback) => reportChartOverviewColor(chart.dataset, label, fallback, {layout});
  const {svg} = reportStackPlot(chart, groups, rows, {colorOf, attach: () => {}});
  return svg.querySelectorAll('.report-plot-segment').map(rect => rect.getAttribute('fill'));
}

test('T-410 電動車月份圖：標籤改成車種（型號）後，每一段顏色和改前相同（依型號鍵取色）', () => {
  const before = fills(false, 'electric_overview');
  assert.deepEqual(before.slice(0, 3), MODELS.map(([model]) => reportElectricColor(model, '')));
  assert.ok(before.every(Boolean), '改前每段都有固定色');
  assert.deepEqual(fills(true, 'electric_overview'), before);
});

test('T-410 油車月份圖：同樣依型號鍵取色，顏色和改前相同', () => {
  assert.deepEqual(fills(true, 'gasoline_overview'), fills(false, 'gasoline_overview'));
});

test('T-410 只換標籤、不帶型號鍵時顏色會對不到（說明為什麼一定要帶 data-color-key）', () => {
  const label = 'Fun（EV060L）';
  assert.equal(reportChartOverviewColor({chart: 'donut', palette: ''}, label, '', {layout: 'electric_overview'}), '');
  assert.notEqual(reportChartOverviewColor({chart: 'donut', palette: ''}, 'EV060L', '', {layout: 'electric_overview'}), '');
});
