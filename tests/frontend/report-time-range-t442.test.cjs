// T-442：月份堆疊圖、折線也加期間切換（近 12／24／全部，手機近 6／12／全部），重用 report-range.js，行為與 T-441 熱度格一致：
// 只畫期間內最新的月份、圖例台數與折線占比跟著期間重算、同一分頁記住選擇。全部合成資料。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const range = require('../../static/js/report-range.js');
const {reportMonthSwitchNotes, reportStackPlot} = require('../../static/js/report-interactions.js');

const root = path.join(__dirname, '..', '..');
const monthsFrom = (year, month, count) => Array.from({length: count}, (_v, index) => {
  const total = year * 12 + (month - 1) + index;
  return `${Math.floor(total / 12)}/${String(total % 12 + 1).padStart(2, '0')}`;
});
function fakeSession() {
  const store = new Map();
  const before = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage');
  Object.defineProperty(globalThis, 'sessionStorage', {value: {getItem: key => store.get(key) ?? null, setItem: (key, value) => store.set(key, String(value))}, configurable: true, writable: true});
  return {store, restore() { if (before) Object.defineProperty(globalThis, 'sessionStorage', before); else delete globalThis.sessionStorage; }};
}

/* 精簡假 DOM（沿用 report-heat-range-t441 的寫法），另補 createElementNS、dispatchEvent 給折線用。 */
const camel = name => name.replace(/-(\w)/g, (_m, letter) => letter.toUpperCase());
function compound(text) {
  const tag = /^[a-z][\w-]*/i.exec(text)?.[0] || '';
  return {tag: tag.toUpperCase(), classes: [...text.matchAll(/\.([\w-]+)/g)].map(m => m[1]), attrs: [...text.matchAll(/\[([\w-]+)(?:="?([^\]"]*)"?)?\]/g)].map(m => [m[1], m[2]])};
}
class El {
  constructor(tag, doc) {
    this.tagName = tag.toUpperCase(); this.ownerDocument = doc; this.children = []; this.parent = null; this.attrs = {}; this.dataset = {};
    this.listeners = {}; this.className = ''; this.text = ''; this.clientWidth = 0; this.scrollWidth = 0; this.scrollLeft = 0; this.style = {};
    this.namespaceURI = 'http://www.w3.org/2000/svg';
    const self = this;
    this.classList = {
      add: (...names) => { self.className = [...new Set([...self.className.split(' ').filter(Boolean), ...names])].join(' '); },
      remove: (...names) => { self.className = self.className.split(' ').filter(name => name && !names.includes(name)).join(' '); },
      contains: name => self.className.split(' ').includes(name),
    };
  }
  get textContent() { return this.text + this.children.map(child => child.textContent).join(''); }
  set textContent(value) { this.children = []; this.text = String(value); }
  append(...nodes) { nodes.forEach(node => { if (typeof node === 'string') { const text = new El('#text', this.ownerDocument); text.text = node; node = text; } node.parent = this; this.children.push(node); }); }
  before(node) { const list = this.parent.children; node.parent = this.parent; list.splice(list.indexOf(this), 0, node); }
  after(node) { const list = this.parent.children; node.parent = this.parent; list.splice(list.indexOf(this) + 1, 0, node); }
  remove() { if (this.parent) this.parent.children.splice(this.parent.children.indexOf(this), 1); this.parent = null; }
  setAttribute(name, value) { this.attrs[name] = String(value); if (name.startsWith('data-')) this.dataset[camel(name.slice(5))] = String(value); if (name === 'class') this.className = String(value); }
  getAttribute(name) {
    if (name.startsWith('data-') && camel(name.slice(5)) in this.dataset) return this.dataset[camel(name.slice(5))];
    return name in this.attrs ? this.attrs[name] : null;
  }
  hasAttribute(name) { return this.getAttribute(name) !== null; }
  addEventListener(type, handler) { (this.listeners[type] = this.listeners[type] || []).push(handler); }
  dispatchEvent(event) { (this.dispatched = this.dispatched || []).push(event.type); }
  fire(type) { (this.listeners[type] || []).forEach(handler => handler({target: this})); }
  matchesCompound(spec) {
    if (this.tagName === '#TEXT') return false;
    if (spec.tag && spec.tag !== this.tagName) return false;
    const classes = this.className.split(' ');
    return spec.classes.every(name => classes.includes(name)) && spec.attrs.every(([name, value]) => (value === undefined ? this.hasAttribute(name) : this.getAttribute(name) === value));
  }
  matches(selector) {
    const parts = selector.trim().split(/\s+/).filter(part => part !== '>').map(compound); // 子代（>）當成子孫，假 DOM 夠用
    if (!this.matchesCompound(parts[parts.length - 1])) return false;
    let index = parts.length - 2;
    for (let node = this.parent; node && index >= 0; node = node.parent) if (node.matchesCompound(parts[index])) index -= 1;
    return index < 0;
  }
  querySelectorAll(selector) {
    if (selector.startsWith(':scope >')) { const spec = selector.replace(':scope >', '').trim(); return this.children.filter(child => child.matches(spec)); }
    const found = [];
    const walk = node => node.children.forEach(child => { if (child.tagName !== '#TEXT' && child.matches(selector)) found.push(child); walk(child); });
    walk(this); return found;
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
}
function page(pathname = `/reports/${Math.random()}/`, phone = false) {
  const win = {location: {pathname}, matchMedia: query => ({matches: phone && query === range.REPORT_RANGE_MOBILE_QUERY})};
  const doc = {defaultView: win, createElement(tag) { return new El(tag, doc); }, createElementNS(_ns, tag) { return new El(tag, doc); }};
  doc.body = new El('body', doc);
  return {doc, win};
}
const el = (doc, tag, className = '', data = {}, text = '') => {
  const node = doc.createElement(tag); if (className) node.className = className;
  Object.entries(data).forEach(([key, value]) => node.setAttribute(`data-${key}`, value));
  if (text) node.text = text; return node;
};

test('月份與期間：只留最新的 N 個月、順序不變（由近到遠也行），沒有日期的列不算在期間內；全部原樣回傳', () => {
  const labels = [...monthsFrom(2024, 1, 30)].reverse(); // 伺服器 key_desc：最新在前
  const rows = [...labels, '未領牌'].map(label => ({label}));
  assert.deepEqual(range.reportRangeMonths(rows.map(row => row.label)), monthsFrom(2024, 1, 30));
  const twelve = range.reportRangePick(rows, '12', row => row.label);
  assert.deepEqual(twelve.map(row => row.label), [...monthsFrom(2025, 7, 12)].reverse());
  assert.equal(range.reportRangePick(rows, 'all', row => row.label), rows);
  const short = monthsFrom(2026, 1, 8).map(label => ({label}));
  assert.equal(range.reportRangePick(short, '12', row => row.label), short); // 不到 12 個月就全部
  assert.deepEqual(range.reportRangeMonths(['2026/1', '2026', '車行', '2026/03', '2026/03']), ['2026/03']); // 只認 YYYY/MM
});

test('開圖期間：電腦近 12、手機近 6，本分頁記住的選擇優先；月份太少不出現切換鈕', () => {
  const session = fakeSession();
  try {
    const desktop = {matchMedia: () => ({matches: false})}, phone = {matchMedia: () => ({matches: true})};
    const plan = range.reportRangePlan(desktop, 30, 'report-range:/r/:a');
    assert.deepEqual([plan.options.map(option => option.value), plan.initial], [['12', '24', 'all'], '12']);
    assert.deepEqual(range.reportRangePlan(phone, 30, 'report-range:/r/:b').initial, '6');
    assert.deepEqual(range.reportRangePlan(desktop, 12, 'report-range:/r/:c').options, []);
    range.reportRangeRemember('report-range:/r/:d', 'all');
    assert.equal(range.reportRangePlan(desktop, 30, 'report-range:/r/:d').initial, 'all');
  } finally { session.restore(); }
});

test('折線占比跟著期間：只算這段期間的合計、範圍寫「這 N 個月」；回到全部還原伺服器的占比；沒有占比的列不動', () => {
  const row = (label, value, percentage) => ({dataset: {pointLabel: label, pointValue: String(value), ...(percentage === undefined ? {} : {pointPercentage: percentage})}});
  const rows = [row('2026/01', 10, '10'), row('2026/02', 30, '30'), row('2026/03', 10, '10')];
  range.reportRangeShare(rows, rows.slice(1));
  assert.deepEqual(rows.map(item => [item.dataset.pointPercentage, item.dataset.pointScope]), [['10', undefined], ['75', '這 2 個月'], ['25', '這 2 個月']]);
  range.reportRangeShare(rows, rows);
  assert.deepEqual(rows.map(item => [item.dataset.pointPercentage, 'pointScope' in item.dataset]), [['10', false], ['30', false], ['10', false]]);
  const average = [row('2026/01', 80000, ''), row('2026/02', 90000, '')];
  range.reportRangeShare(average, average.slice(1));
  assert.deepEqual(average.map(item => item.dataset.pointPercentage), ['', '']);
});

/* 月份切換圖：圖例＋每月一列（伺服器由近到遠）。 */
function monthChart(doc, labels) {
  const chart = el(doc, 'section', 'report-chart', {chart: 'stacked', dimension: 'month', 'metric-label': '訂單台數', total: String(labels.length * 5)});
  chart.append(el(doc, 'h2', '', {}, '電動車每月銷售型號'));
  const legend = el(doc, 'div', 'report-series-legend');
  legend.append(el(doc, 'span', '', {}, '甲型號'), el(doc, 'span', '', {}, '乙型號'));
  const stacks = el(doc, 'div', 'report-stacks');
  const rows = [];
  labels.forEach((label, index) => {
    const group = el(doc, 'div', 'report-stack-row');
    const caption = el(doc, 'div', 'report-stack-caption'); caption.append(el(doc, 'strong', '', {}, label)); group.append(caption);
    group.append(el(doc, 'span', '', {'stack-segment': '', 'series-label': '甲型號', 'point-value': String(index + 1)}));
    group.append(el(doc, 'span', '', {'stack-segment': '', 'series-label': '乙型號', 'point-value': '1'}));
    stacks.append(group);
    rows.push(el(doc, 'tr', '', {'point-value': String(index + 2), 'point-label': label, 'point-display': String(index + 2)}));
  });
  const plot = el(doc, 'div');
  chart.append(legend, plot, stacks); doc.body.append(chart);
  return {chart, groups: chart.querySelectorAll('.report-stack-row'), rows, plot};
}
const counts = chart => chart.querySelectorAll('.report-series-legend__count').map(node => node.textContent);

test('月份切換圖的圖例：期間內重算台數並註明，切回全部回到整個篩選範圍；沒給期間時和原本一樣', () => {
  const {doc} = page();
  const {chart, groups, rows, plot} = monthChart(doc, [...monthsFrom(2025, 1, 20)].reverse());
  reportMonthSwitchNotes(chart, plot, groups, rows, '');
  assert.deepEqual(counts(chart), ['210 台', '20 台']); // 原本：整段期間 1+…+20、20×1
  chart.querySelector('.report-month-note')?.remove();
  reportMonthSwitchNotes(chart, plot, groups, rows, '', {groups: groups.slice(0, 12)}); // 最新 12 個月：1+…+12
  assert.deepEqual(counts(chart), ['78 台', '12 台']);
  assert.match(chart.querySelector('.report-month-note').textContent, /圖例台數只算這 12 個月/);
  assert.equal(chart.querySelectorAll('.report-series-legend__count').length, 2); // 改寫原本的台數，不疊第二個
  chart.querySelector('.report-month-note').remove();
  reportMonthSwitchNotes(chart, plot, groups, rows, '', {groups: null});
  assert.deepEqual(counts(chart), ['210 台', '20 台']);
  assert.equal(chart.querySelector('.report-month-note'), null);
});

/* 折線：從 reporting.js 取出 renderReportLines／reportLineDraw，在 vm 裡用假 DOM 跑（檔案頂層的頁面程式需要真的 document）。 */
function lineFunctions(context) {
  const source = fs.readFileSync(path.join(root, 'static', 'js', 'reporting.js'), 'utf8');
  vm.runInNewContext(source.slice(source.indexOf('function renderReportLines(root)')), context);
  return context;
}
function lineChart(doc, labels, {dimension = 'month', width = 1200} = {}) {
  const chart = el(doc, 'section', 'report-chart', {chart: 'line', dimension});
  chart.append(el(doc, 'h2', '', {}, '每月銷售走勢'));
  const host = el(doc, 'div', '', {'line-chart': ''}); host.clientWidth = width;
  const tbody = el(doc, 'tbody');
  labels.forEach((label, index) => tbody.append(el(doc, 'tr', '', {'point-value': String(index + 1), 'point-label': label, 'point-percentage': '1'})));
  chart.append(host, tbody); doc.body.append(chart);
  return {chart, host, rows: tbody.children};
}
function lineContext(doc, win, withRange = true) {
  const context = {document: doc, window: win, CustomEvent: class { constructor(type) { this.type = type; } }, Number, Math, String, Object};
  if (withRange) Object.assign(context, range);
  return lineFunctions(context);
}
const dots = host => host.querySelector('svg').children.filter(node => node.tagName === 'CIRCLE');

test('折線：按月且月份夠多時，圖上方出現切換鈕、預設只畫近 12 個月；點記著第幾列；切換重畫後再接提示並記住', () => {
  const session = fakeSession();
  try {
    const {doc, win} = page('/reports/3/');
    const labels = monthsFrom(2024, 1, 30);
    const {chart, host, rows} = lineChart(doc, labels);
    const wired = [];
    chart.reportLineWire = svg => wired.push(svg);
    const context = lineContext(doc, win);
    context.renderReportLines(doc.body);
    const bar = host.parent.children[host.parent.children.indexOf(host) - 1];
    assert.ok(bar.classList.contains('report-range') && bar.classList.contains('report-range--plot'));
    const buttons = bar.querySelectorAll('[data-report-range]');
    assert.deepEqual(buttons.map(button => button.getAttribute('data-report-range')), ['12', '24', 'all']);
    assert.deepEqual(dots(host).map(dot => rows[Number(dot.getAttribute('data-point-index'))].dataset.pointLabel), labels.slice(-12));
    assert.equal(rows[29].dataset.pointScope, '這 12 個月');
    buttons[2].fire('click');
    assert.equal(host.querySelectorAll(':scope > svg').length, 1); // 換掉舊圖，不疊兩張
    assert.equal(dots(host).length, 30);
    assert.equal(wired.length, 1);
    assert.deepEqual(chart.dispatched, ['report-range-redraw']);
    assert.equal(rows[29].dataset.pointPercentage, '1'); // 全部：回到伺服器的占比
    assert.equal(session.store.get('report-range:/reports/3/:每月銷售走勢'), 'all');
  } finally { session.restore(); }
});

test('折線：手機窄卡片近 6 個月、依卡片寬度 1:1 繪製；不是按月、月份太少或沒載入 report-range.js 時照舊畫全部', () => {
  const session = fakeSession();
  try {
    const phone = page('/reports/1/', true);
    const narrow = lineChart(phone.doc, monthsFrom(2024, 1, 30), {width: 300});
    lineContext(phone.doc, phone.win).renderReportLines(phone.doc.body);
    assert.equal(dots(narrow.host).length, 6);
    assert.equal(narrow.host.querySelector('svg').getAttribute('viewBox'), '0 0 300 190');

    const {doc, win} = page('/reports/9/');
    const brand = lineChart(doc, ['SYM', 'SUZUKI', 'KYMCO'].concat(Array.from({length: 20}, (_v, i) => `品牌${i}`)), {dimension: 'brand'});
    const few = lineChart(doc, monthsFrom(2026, 1, 12));
    lineContext(doc, win).renderReportLines(doc.body);
    assert.equal(doc.body.querySelectorAll('.report-range').length, 0);
    assert.equal(dots(brand.host).length, 23);
    assert.equal(dots(few.host).length, 12);
    assert.equal(few.host.querySelector('svg').getAttribute('viewBox'), '0 0 620 190'); // 沒有切換鈕的折線維持原本的繪製寬度

    const canvas = page('/reports/2/');
    const plain = lineChart(canvas.doc, monthsFrom(2024, 1, 30));
    lineContext(canvas.doc, canvas.win, false).renderReportLines(canvas.doc.body);
    assert.equal(dots(plain.host).length, 30);
  } finally { session.restore(); }
});

test('頁面載入：report-range.js 在 reporting.js 之前（折線在 reporting.js 載入時就畫）', () => {
  for (const name of ['layout.html', 'designer_frame.html']) {
    const html = fs.readFileSync(path.join(root, 'templates', 'sales', 'reporting', name), 'utf8');
    assert.equal((html.match(/js\/report-range\.js/g) || []).length, 1, name);
    assert.ok(html.indexOf('js/report-range.js') < html.indexOf('js/reporting.js'), name);
  }
});

test('不波及非時間序列圖：共用的 reportStackPlot 沒有改；期間切換只在按月的閱讀版型堆疊圖呼叫端', () => {
  const source = fs.readFileSync(path.join(root, 'static', 'js', 'report-interactions.js'), 'utf8');
  const plot = source.slice(source.indexOf('function reportStackPlot('), source.indexOf('function reportWrapLabel('));
  assert.doesNotMatch(plot, /reportRange/);
  assert.equal(typeof reportStackPlot, 'function');
  assert.match(source, /const months = chart\.dataset\.dimension === 'month' && typeof reportRangePlan === 'function'/);
  // 人口分析（analysis_overview）走 renderReportAnalysis，不進這一段。
  assert.match(source, /if \(!heat && overview && layout !== 'analysis_overview' && chart\.dataset\.chart === 'stacked'\)/);
  const analysis = fs.readFileSync(path.join(root, 'static', 'js', 'report-analysis.js'), 'utf8');
  assert.doesNotMatch(analysis, /reportRange/);
});
