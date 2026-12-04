// T-418 A＋B：月份切換圖最後一期標籤只寫月份（不寫「·進行中」），不可超出 SVG 右緣、不可和前一個標籤重疊；
// 長條圖上方圖例只寫張數，不寫占比。全部合成資料。
const test = require('node:test');
const assert = require('node:assert/strict');
const {reportStackPlot, reportMonthSwitchNotes} = require('../../static/js/report-interactions.js');
globalThis.getComputedStyle = () => ({});

class FakeElement {
  constructor(tag, {cls = '', data = {}, style = {}, text = ''} = {}, children = []) {
    this.tagName = tag; this.attrs = cls ? {class: cls} : {}; this.dataset = {...data}; this.style = {...style};
    this.ownText = text; this.children = []; this.parent = null; this.width = 800;
    this.classList = {add: (...n) => { this.attrs.class = [...new Set([...this.cn(), ...n])].join(' '); }, contains: n => this.cn().includes(n)};
    this.append(...children);
  }
  set className(v) { this.attrs.class = String(v); }
  cn() { return (this.attrs.class || '').split(/\s+/).filter(Boolean); }
  append(...items) { items.forEach(i => { if (typeof i === 'string') this.ownText += i; else { i.parent = this; this.children.push(i); } }); }
  prepend(i) { i.parent = this; this.children.unshift(i); }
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
  getBoundingClientRect() { return {width: this.width, left: 0, top: 0, right: this.width, bottom: 400}; }
}
const doc = {createElementNS: (ns, t) => new FakeElement(t), createElement: t => new FakeElement(t)};
const el = (t, o, c) => new FakeElement(t, o, c);

function months(count, start = [2025, 1]) {
  return Array.from({length: count}, (_, i) => {
    const total = start[0] * 12 + start[1] - 1 + i;
    return `${Math.floor(total / 12)}/${String(total % 12 + 1).padStart(2, '0')}`;
  });
}
function monthChart(labels, width) {
  const chart = el('section', {cls: 'report-chart', data: {chart: 'stacked', dimension: 'month', series: 'legacy_sales_source', chartIndex: '0', total: String(labels.length * 5), metricLabel: '訂單台數'}}, [
    el('h2', {text: '每月銷售'}),
    el('div', {cls: 'report-series-legend'}, [el('span', {text: '馭盛'}), el('span', {text: '車行'})]),
    el('div', {cls: 'report-stacks'}, labels.map(month => el('div', {cls: 'report-stack-row'}, [
      el('div', {cls: 'report-stack-caption'}, [el('strong', {text: month})]),
      el('span', {cls: 'report-stack-segment', data: {stackSegment: '', seriesLabel: '馭盛', pointValue: '3', pointDisplay: '3', pointLabel: month + ' · 馭盛'}}),
      el('span', {cls: 'report-stack-segment', data: {stackSegment: '', seriesLabel: '車行', pointValue: '2', pointDisplay: '2', pointLabel: month + ' · 車行'}}),
    ]))),
  ]);
  chart.ownerDocument = doc; chart.width = width;
  const rows = labels.map(m => el('tr', {data: {pointValue: '5', pointLabel: m, pointDisplay: '5'}}));
  return {chart, rows};
}
// 和繪圖端同一套保守估寬：非 ASCII 13px、其他 7.5px（實際 12px 字約 12／6.7px）。
const textWidth = text => [...text].reduce((sum, ch) => sum + (ch.codePointAt(0) > 255 ? 13 : 7.5), 0);
function extent(node) {
  const x = Number(node.getAttribute('x')), w = textWidth(node.textContent), anchor = node.getAttribute('text-anchor');
  const left = anchor === 'end' ? x - w : anchor === 'middle' ? x - w / 2 : x;
  return {left, right: left + w, text: node.textContent};
}
function plot(count, width, {current = true, start} = {}) {
  const labels = months(count, start), {chart, rows} = monthChart(labels, width);
  const {svg} = reportStackPlot(chart, chart.querySelectorAll('.report-stack-row'), rows, {colorOf: () => '#888', attach: () => {}, currentPeriod: current ? labels.at(-1) : '', skipUndated: true});
  const viewWidth = Number(svg.getAttribute('viewBox').split(' ')[2]);
  const ticks = svg.querySelectorAll('text').filter(t => t.cn().includes('report-plot-tick') && !t.cn().includes('report-plot-year') && /月/.test(t.textContent));
  const years = svg.querySelectorAll('text').filter(t => t.cn().includes('report-plot-year'));
  return {svg, viewWidth, ticks: ticks.map(extent), years: years.map(extent), labels};
}

test('T-418 A 最後一期（進行中）標籤只寫月份，不寫「·進行中」', () => {
  const {ticks, svg} = plot(12, 1276);
  assert.equal(ticks.at(-1).text, '12月');
  assert.ok(!svg.querySelectorAll('text').some(t => /進行中/.test(t.textContent)), '月份圖文字不可再出現「進行中」');
  // 當月仍以斜條紋辨識。
  assert.ok(svg.querySelectorAll('rect').some(r => r.cn().includes('report-plot-partial')));
});

for (const width of [560, 640, 800, 1024, 1276]) {
  for (const count of [2, 3, 6, 11, 12, 13, 18, 23, 24, 25, 30, 36, 48, 60]) {
    for (const current of [true, false]) {
      test(`T-418 A 寬 ${width}、${count} 期、${current ? '有' : '無'}進行中：月份與年份標籤不超出右緣、不互相重疊`, () => {
        const {ticks, years, viewWidth} = plot(count, width, {current});
        assert.ok(ticks.length >= 1);
        for (const tick of [...ticks, ...years]) {
          assert.ok(tick.right <= viewWidth, `「${tick.text}」右緣 ${tick.right.toFixed(1)} 超出 viewBox ${viewWidth}`);
          assert.ok(tick.left >= 0, `「${tick.text}」左緣 ${tick.left.toFixed(1)} < 0`);
        }
        for (const row of [ticks, years])
          for (let i = 1; i < row.length; i++)
            assert.ok(row[i - 1].right + 4 <= row[i].left, `「${row[i - 1].text}」右緣 ${row[i - 1].right.toFixed(1)} 和「${row[i].text}」左緣 ${row[i].left.toFixed(1)} 太近或重疊`);
      });
    }
  }
}

test('T-418 A 跨年時最後一期的年份標籤也不超出右緣', () => {
  for (const width of [560, 800, 1276]) for (const count of [2, 13, 25, 37]) {
    // 最後一期落在 2026/01，年份標籤「2026」畫在最後一根長條下方。
    const first = 2026 * 12 - (count - 1);
    const {years, viewWidth, labels} = plot(count, width, {start: [Math.floor(first / 12), first % 12 + 1]});
    assert.equal(labels.at(-1), '2026/01');
    assert.equal(years.at(-1).text, '2026');
    for (const year of years) assert.ok(year.right <= viewWidth, `寬 ${width}、${count} 期：「${year.text}」超出右緣`);
  }
});

test('T-418 B 月份切換圖圖例只寫張數，不寫占比', () => {
  const labels = months(3), {chart, rows} = monthChart(labels, 800);
  const plotNode = el('div'); chart.append(plotNode);
  reportMonthSwitchNotes(chart, plotNode, chart.querySelectorAll('.report-stack-row'), rows, '');
  const counts = chart.querySelectorAll('.report-series-legend__count').map(n => n.textContent);
  assert.deepEqual(counts, ['9 台', '6 台']);  // T-432 C-25：訂單台數寫「台」
  assert.ok(counts.every(text => !text.includes('%')));
});

test('T-418 B 非訂單台數指標：圖例只寫數字，不加單位也不寫占比', () => {
  const labels = months(2), {chart, rows} = monthChart(labels, 800);
  chart.dataset.metricLabel = '訂單車價合計';
  const plotNode = el('div'); chart.append(plotNode);
  reportMonthSwitchNotes(chart, plotNode, chart.querySelectorAll('.report-stack-row'), rows, '');
  assert.deepEqual(chart.querySelectorAll('.report-series-legend__count').map(n => n.textContent), ['6', '4']);
});
