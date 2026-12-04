// T-420 重現：型號不在寫死配色清單時，電動車／油車月份圖「依型號」長條變黑、浮動框色塊透明、圖例／圓餅各一色。
// 瀏覽器對 style="background:var(--chart-sN)" 讀 style.backgroundColor 會得到空字串，這裡的假 DOM 照實模擬。全部合成資料。
const test = require('node:test');
const assert = require('node:assert/strict');
const {reportOverviewSeriesColor, reportStackPlot, reportElectricColor} = require('../../static/js/report-interactions.js');
// 總覽頁取系列色＝initReportVisuals 改用的 reportOverviewSeriesColor。
const seriesColor = (data, label, fallback, layout, pointColor) => reportOverviewSeriesColor(data, label, fallback, {layout, pointColor});
globalThis.getComputedStyle = () => ({});

class FakeElement {
  constructor(tag, {cls = '', data = {}, style = {}, text = ''} = {}, children = []) {
    this.tagName = tag; this.attrs = cls ? {class: cls} : {}; this.dataset = {...data}; this.style = {...style};
    this.ownText = text; this.children = []; this.parent = null;
    this.classList = {add: (...n) => { this.attrs.class = [...new Set([...this.cn(), ...n])].join(' '); }, contains: n => this.cn().includes(n)};
    this.append(...children);
  }
  cn() { return (this.attrs.class || '').split(/\s+/).filter(Boolean); }
  append(...items) { items.forEach(i => { if (typeof i === 'string') this.ownText += i; else { i.parent = this; this.children.push(i); } }); }
  prepend(i) { i.parent = this; this.children.unshift(i); }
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
  getBoundingClientRect() { return {width: 800, left: 0, top: 0, right: 800, bottom: 400}; }
}
const doc = {createElementNS: (ns, t) => new FakeElement(t), createElement: t => new FakeElement(t)};

// 引擎依「本圖排名」配的色：清單內型號 + 一個新型號 EV099X（伺服器給 s2）。
const SEGMENTS = [['EV060L', 'var(--chart-s1)'], ['EV099X', 'var(--chart-s2)'], ['EV076S', 'var(--chart-s3)']];
function fills(layout, models = SEGMENTS, series = 'legacy_model') {
  const el = (t, o, c) => new FakeElement(t, o, c);
  const chart = el('section', {cls: 'report-chart', data: {chart: 'stacked', dimension: 'month', series, palette: '', chartIndex: '0'}}, [
    el('h2', {text: '每月銷售型號'}),
    el('div', {cls: 'report-stacks'}, ['2026/09', '2026/10'].map(month => el('div', {cls: 'report-stack-row'}, [
      el('div', {cls: 'report-stack-caption'}, [el('strong', {text: month})]),
      ...models.map(([model, color]) => el('span', {cls: 'report-stack-segment', style: {backgroundColor: '', background: color},
        data: {stackSegment: '', colorKey: model, seriesLabel: model, pointColor: color, pointLabel: month + ' · ' + model, pointValue: '2', pointDisplay: '2'}})),
    ]))),
  ]);
  chart.ownerDocument = doc;
  const rows = ['2026/09', '2026/10'].map(m => el('tr', {data: {pointValue: '6', pointLabel: m, pointDisplay: '6'}}));
  const points = new Map(models);
  const colorOf = (label, fallback) => seriesColor(chart.dataset, label, fallback, layout, points.get(label));
  const {svg} = reportStackPlot(chart, chart.querySelectorAll('.report-stack-row'), rows, {colorOf, attach: () => {}});
  return svg.querySelectorAll('.report-plot-segment').map(r => [r.parentNode, r.getAttribute('fill')]).map(([, f]) => f);
}

for (const layout of ['electric_overview', 'gasoline_overview']) {
  test(`T-420 ${layout} 月份圖：不在配色清單的型號不可畫成黑色（fill 不可空白）`, () => {
    const result = fills(layout);
    assert.ok(result.every(Boolean), '每一段都要有顏色，實際：' + JSON.stringify(result));
  });
}

test('T-420 同一個新型號在圖例、圓餅、月份圖要同一色（不隨本圖排名改變）', () => {
  // 月份圖：data-series＝legacy_model；圓餅沒有 data-series，看 data-dimension＝legacy_model。
  const color = (fallback, chart) => seriesColor(chart === 'stacked' ? {chart, dimension: 'month', series: 'legacy_model', palette: ''} : {chart, dimension: 'legacy_model', palette: ''}, 'EV099X', fallback, 'electric_overview');
  // 伺服器依排名給：圖例 s2、圓餅 s4 —— 修前直接沿用，兩處不同色。
  assert.equal(color('var(--chart-s2)', 'stacked'), color('var(--chart-s4)', 'donut'));
  assert.ok(color('', 'stacked'), '退回色是空字串時也要有顏色');
});

test('T-420 清單內型號顏色不變（EV060L s1、EV076S s3、M02 s3）', () => {
  for (const model of ['EV060L', 'EV076S', 'M02', 'UQ125DA'])
    assert.equal(seriesColor({chart: 'donut', dimension: 'legacy_model', palette: ''}, model, 'var(--chart-s8)', model.startsWith('UQ') ? 'gasoline_overview' : 'electric_overview'),
      model.startsWith('UQ') ? 'var(--chart-s1)' : reportElectricColor(model, ''));
});

test('T-420 總車輛銷售（sales_overview）月份圖：清單外的銷售來源改用引擎色（與圖例同色），不畫黑色', () => {
  const result = fills('sales_overview', [['車行', 'var(--chart-s1)'], ['示範新來源', 'var(--chart-s4)']]);
  assert.deepEqual(result.slice(0, 2), ['var(--chart-s1)', 'var(--chart-s4)']);
});

// QA 補充：文字固定色只給電動車／油車頁的「依型號」「依銷售來源」；車種分類、車色等其他細分用伺服器色。
const stacked = series => ({chart: 'stacked', dimension: 'month', series, palette: ''});
const donut = dimension => ({chart: 'donut', dimension, palette: ''});
for (const layout of ['electric_overview', 'gasoline_overview']) {
  test(`T-420 ${layout} 依銷售來源：清單外的來源得到固定色，月份圖、圓餅同色`, () => {
    const month = seriesColor(stacked('legacy_sales_source'), '示範新來源', 'var(--chart-s2)', layout);
    assert.equal(month, seriesColor(donut('legacy_sales_source'), '示範新來源', 'var(--chart-s5)', layout));
    assert.equal(month, seriesColor(stacked('legacy_sales_source'), '示範新來源', '', layout), '退回色是空字串時也同色');
    assert.match(month, /^var\(--chart-s[1-8]\)$/);
    const result = fills(layout, [['車行', 'var(--chart-s1)'], ['示範新來源', 'var(--chart-s2)']], 'legacy_sales_source');
    assert.deepEqual(result.slice(0, 2), ['var(--chart-s1)', month], '清單內的「車行」照舊 s1，清單外來源用固定色');
  });

  test(`T-420 ${layout} 依車種分類：清單外的分類用伺服器色，不套文字固定色`, () => {
    for (const data of [stacked('legacy_motor_type'), {...stacked('legacy_motor_type'), classificationColors: 'true'}])
      assert.equal(seriesColor(data, '示範新分類', 'var(--chart-s4)', layout), 'var(--chart-s4)');
    assert.equal(seriesColor(donut('legacy_motor_type'), '示範新分類', 'var(--chart-s4)', layout), 'var(--chart-s4)');
    // style 讀回空字串時，改用段落上的 data-point-color（伺服器色）。
    assert.equal(seriesColor(stacked('legacy_motor_type'), '示範新分類', '', layout, 'var(--chart-s6)'), 'var(--chart-s6)');
    const result = fills(layout, [['示範新分類', 'var(--chart-s4)'], ['另一示範分類', 'var(--chart-s7)']], 'legacy_motor_type');
    assert.deepEqual(result.slice(0, 2), ['var(--chart-s4)', 'var(--chart-s7)']);
  });

  test(`T-420 ${layout} 車色細分與其他細分：用伺服器色`, () => {
    assert.equal(seriesColor(stacked('color'), '示範新車色', 'var(--chart-s3)', layout), 'var(--chart-s3)');
    assert.equal(seriesColor(stacked('legacy_dealer'), '示範車行', '', layout, 'var(--chart-s5)'), 'var(--chart-s5)');
    assert.equal(seriesColor(stacked('legacy_dealer'), '示範車行', '', layout), 'var(--chart-other)', '都沒有時用中性灰');
  });
}
