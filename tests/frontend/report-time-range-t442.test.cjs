// T-442：月份堆疊圖、折線也加期間切換（近 12／24／全部，手機近 6／12／全部），重用 report-range.js，行為與 T-441 熱度格一致：
// 只畫期間內最新的月份、同一分頁記住選擇。使用者 12-07 決定：電腦預設近 24（題 1）；標題「共 N 台」、圖例、占比跟著期間（題 2，
// 熱度格的「共 N 台」也一起）；折線下的數字表只列期間內（題 3）；窄卡片的折線一律 1:1 繪製（題 4）；月份切換圖共用一組（題 5）。全部合成資料。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const range = require('../../static/js/report-range.js');
const {reportMonthSwitchNotes, reportStackPlot} = require('../../static/js/report-interactions.js');
const heat = require('../../static/js/report-heat.js');
globalThis.reportRangeCaption = range.reportRangeCaption; // 瀏覽器裡 report-range.js 的函式是全域的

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

/* 精簡假 DOM（沿用 report-heat-range-t441 的寫法），另補 createElementNS、dispatchEvent 給折線用，熱度格要的捲動、樣式屬性也補上。 */
const camel = name => name.replace(/-(\w)/g, (_m, letter) => letter.toUpperCase());
function compound(text) {
  const tag = /^[a-z][\w-]*/i.exec(text)?.[0] || '';
  return {tag: tag.toUpperCase(), classes: [...text.matchAll(/\.([\w-]+)/g)].map(m => m[1]), attrs: [...text.matchAll(/\[([\w-]+)(?:="?([^\]"]*)"?)?\]/g)].map(m => [m[1], m[2]])};
}
class El {
  constructor(tag, doc) {
    this.tagName = tag.toUpperCase(); this.ownerDocument = doc; this.children = []; this.parent = null; this.attrs = {}; this.dataset = {};
    this.listeners = {}; this.className = ''; this.text = ''; this.clientWidth = 0; this.scrollWidth = 0; this.scrollLeft = 0; this.hidden = false; this.width = 0;
    this.namespaceURI = 'http://www.w3.org/2000/svg';
    const props = {};
    this.style = {setProperty(name, value) { props[name] = value; }, getPropertyValue(name) { return props[name] || ''; }};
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
  replaceWith(node) { const list = this.parent.children; node.parent = this.parent; list.splice(list.indexOf(this), 1, node); this.parent = null; }
  prepend(node) { node.parent = this; this.children.unshift(node); }
  removeAttribute(name) { delete this.attrs[name]; }
  scrollTo({left}) { this.scrollLeft = left; }
  getBoundingClientRect() { return {width: this.width, left: 0, right: this.width}; }
  get isConnected() { let node = this; while (node.parent) node = node.parent; return node === this.ownerDocument.body; }
  closest(selector) { for (let current = this; current; current = current.parent) if (current.tagName !== '#TEXT' && current.matches(selector)) return current; return null; }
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
  const win = {location: {pathname}, matchMedia: query => ({matches: phone && query === range.REPORT_RANGE_MOBILE_QUERY}), addEventListener() {}};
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

test('開圖期間：堆疊圖、折線電腦近 24（題 1）、手機近 6，本分頁記住的選擇優先；月份太少不出現切換鈕', () => {
  const session = fakeSession();
  try {
    const desktop = {matchMedia: () => ({matches: false})}, phone = {matchMedia: () => ({matches: true})};
    const plan = range.reportRangePlan(desktop, 30, 'report-range:/r/:a', '24');
    assert.deepEqual([plan.options.map(option => option.value), plan.initial], [['12', '24', 'all'], '24']);
    assert.equal(range.reportRangePlan(desktop, 30, 'report-range:/r/:e').initial, '12'); // 不傳＝近 12
    assert.equal(range.reportRangePlan(desktop, 20, 'report-range:/r/:f', '24').initial, 'all'); // 只有 20 個月：沒有「近 24」，全部就是 20 個月
    assert.deepEqual(range.reportRangePlan(phone, 30, 'report-range:/r/:b', '24').initial, '6');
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

test('標題「共 N 台」跟著期間、全部時還原伺服器的字；期間說明寫起訖月份', () => {
  const {doc} = page();
  const chart = el(doc, 'section', 'report-chart');
  const count = el(doc, 'small', 'report-card-count', {}, '共 809 台'); chart.append(count);
  range.reportRangeCardCount(chart, 1234);
  assert.equal(count.textContent, '共 1,234 台');
  range.reportRangeCardCount(chart, null);
  assert.equal(count.textContent, '共 809 台');
  range.reportRangeCardCount(el(doc, 'section'), 5); // 沒有標題台數（一般版型）就不做事
  assert.equal(range.reportRangeCaption(['2026/12', '2025/01', '未領牌', '2026/01']), '目前顯示 2025/01–2026/12，共 3 個月');
});

/* 月份切換圖：圖例＋每月一列（伺服器由近到遠），最後一列是沒有日期的「未領牌」。 */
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
  const undated = el(doc, 'div', 'report-stack-row');
  const caption = el(doc, 'div', 'report-stack-caption'); caption.append(el(doc, 'strong', '', {}, '未領牌')); undated.append(caption);
  stacks.append(undated);
  rows.push(el(doc, 'tr', '', {'point-value': '2', 'point-label': '未領牌', 'point-display': '2'}));
  const plot = el(doc, 'div');
  chart.append(legend, plot, stacks); doc.body.append(chart);
  return {chart, groups: chart.querySelectorAll('.report-stack-row'), rows, plot};
}
const counts = chart => chart.querySelectorAll('.report-series-legend__count').map(node => node.textContent);

test('月份切換圖的圖例與註記：期間內重算台數、註記改寫成目前顯示的期間（不再寫未領牌仍算在合計）；切回全部回到原本', () => {
  const {doc} = page();
  const {chart, groups, rows, plot} = monthChart(doc, [...monthsFrom(2025, 1, 20)].reverse());
  const note = () => chart.querySelector('.report-month-note')?.textContent || '';
  reportMonthSwitchNotes(chart, plot, groups, rows, '');
  assert.deepEqual(counts(chart), ['210 台', '20 台']); // 原本：整段期間 1+…+20、20×1
  assert.match(note(), /另有 2 台還沒領牌/);
  chart.querySelector('.report-month-note').remove();
  reportMonthSwitchNotes(chart, plot, groups, rows, '', {groups: groups.slice(0, 12)}); // 最新 12 個月：1+…+12
  assert.deepEqual(counts(chart), ['78 台', '12 台']);
  assert.equal(note(), '目前顯示 2025/09–2026/08，共 12 個月。');
  assert.equal(chart.querySelectorAll('.report-series-legend__count').length, 2); // 改寫原本的台數，不疊第二個
  chart.querySelector('.report-month-note').remove();
  reportMonthSwitchNotes(chart, plot, groups, rows, '', {groups: null});
  assert.deepEqual(counts(chart), ['210 台', '20 台']);
  assert.match(note(), /另有 2 台還沒領牌.*但算在合計/);
});

/* 折線：從 reporting.js 取出 renderReportLines／reportLineDraw，在 vm 裡用假 DOM 跑（檔案頂層的頁面程式需要真的 document）。 */
function lineFunctions(context) {
  const source = fs.readFileSync(path.join(root, 'static', 'js', 'reporting.js'), 'utf8');
  vm.runInNewContext(source.slice(source.indexOf('function renderReportLines(root)')), context);
  return context;
}
function lineChart(doc, labels, {dimension = 'month', width = 1200} = {}) {
  const chart = el(doc, 'section', 'report-chart', {chart: 'line', dimension});
  chart.append(el(doc, 'h2', '', {}, '每月銷售走勢'), el(doc, 'small', 'report-card-count', {}, '共 999 台'));
  const host = el(doc, 'div', '', {'line-chart': ''}); host.clientWidth = width;
  const tbody = el(doc, 'tbody');
  labels.forEach((label, index) => tbody.append(el(doc, 'tr', '', {'point-value': String(index + 1), 'point-count': String(index + 1), 'point-label': label, 'point-percentage': '1'})));
  chart.append(host, tbody); doc.body.append(chart);
  return {chart, host, rows: tbody.children};
}
function lineContext(doc, win, withRange = true) {
  const context = {document: doc, window: win, CustomEvent: class { constructor(type) { this.type = type; } }, Number, Math, String, Object};
  if (withRange) Object.assign(context, range);
  return lineFunctions(context);
}
const dots = host => host.querySelector('svg').children.filter(node => node.tagName === 'CIRCLE');

test('折線：按月且月份夠多時，圖上方出現切換鈕、電腦預設近 24 個月；數字表與標題台數跟著期間；點記著第幾列；切換重畫後再接提示並記住', () => {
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
    assert.equal(bar.querySelector('[aria-pressed="true"]').getAttribute('data-report-range'), '24');
    assert.deepEqual(dots(host).map(dot => rows[Number(dot.getAttribute('data-point-index'))].dataset.pointLabel), labels.slice(-24));
    assert.equal(rows[29].dataset.pointScope, '這 24 個月');
    assert.deepEqual(rows.filter(row => !row.hidden).map(row => row.dataset.pointLabel), labels.slice(-24)); // 題 3：表只列這 24 個月
    assert.equal(chart.querySelector('.report-card-count').textContent, `共 ${(7 + 30) * 24 / 2} 台`); // 題 2：7+…+30
    buttons[0].fire('click');
    assert.equal(dots(host).length, 12);
    assert.equal(rows.filter(row => !row.hidden).length, 12);
    buttons[2].fire('click');
    assert.equal(host.querySelectorAll(':scope > svg').length, 1); // 換掉舊圖，不疊兩張
    assert.equal(dots(host).length, 30);
    assert.equal(wired.length, 2);
    assert.deepEqual(chart.dispatched, ['report-range-redraw', 'report-range-redraw']);
    assert.equal(rows[29].dataset.pointPercentage, '1'); // 全部：回到伺服器的占比
    assert.equal(rows.filter(row => row.hidden).length, 0);
    assert.equal(chart.querySelector('.report-card-count').textContent, '共 999 台');
    assert.equal(session.store.get('report-range:/reports/3/:每月銷售走勢'), 'all');
  } finally { session.restore(); }
});

test('折線：手機窄卡片近 6 個月；窄卡片一律 1:1 繪製（題 4，含按年、沒有切換鈕的折線）；不是按月、月份太少或沒載入 report-range.js 時畫全部', () => {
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
    assert.equal(few.host.querySelector('svg').getAttribute('viewBox'), '0 0 620 190'); // 寬卡片維持原本的 620 畫布縮放
    assert.equal(few.rows.filter(row => row.hidden).length, 0); // 沒有切換鈕：數字表不動
    assert.equal(few.chart.querySelector('.report-card-count').textContent, '共 999 台');

    const yearly = page('/reports/11/', true);
    const years = lineChart(yearly.doc, ['2021', '2022', '2023', '2024', '2025', '2026'], {dimension: 'year', width: 257});
    lineContext(yearly.doc, yearly.win).renderReportLines(yearly.doc.body);
    assert.equal(yearly.doc.body.querySelectorAll('.report-range').length, 0);
    assert.equal(dots(years.host).length, 6);
    assert.equal(years.host.querySelector('svg').getAttribute('viewBox'), '0 0 257 190'); // 手機按年：依卡片寬度 1:1
    assert.equal(years.host.querySelector('svg').style.width, '257px');

    const canvas = page('/reports/2/');
    const plain = lineChart(canvas.doc, monthsFrom(2024, 1, 30));
    lineContext(canvas.doc, canvas.win, false).renderReportLines(canvas.doc.body);
    assert.equal(dots(plain.host).length, 30);
    const tiny = page('/reports/12/');
    const unmeasured = lineChart(tiny.doc, ['2025', '2026'], {dimension: 'year', width: 0}); // 量不到寬度（隱藏中）：照舊 620
    lineContext(tiny.doc, tiny.win).renderReportLines(tiny.doc.body);
    assert.equal(unmeasured.host.querySelector('svg').getAttribute('viewBox'), '0 0 620 190');
  } finally { session.restore(); }
});

/* 熱度格（車行版）：標題「共 N 台」跟著期間（題 2）；熱度格電腦預設仍是近 12（T-441 不改）。 */
function dealerHeat(doc, sales) {
  const chart = el(doc, 'section', 'report-chart', {dimension: 'dealer', series: 'month', 'metric-label': '訂單台數'});
  chart.append(el(doc, 'h2', '', {}, '電動車車行每月銷售'), el(doc, 'small', 'report-card-count', {}, '共 999 台'));
  const stacks = el(doc, 'div', 'report-stacks'), tbody = el(doc, 'tbody');
  let total = 0;
  Object.entries(sales).forEach(([name, cells]) => {
    const group = el(doc, 'div', 'report-stack-row');
    const caption = el(doc, 'div', 'report-stack-caption'); caption.append(el(doc, 'strong', '', {}, name)); group.append(caption);
    let sum = 0;
    Object.entries(cells).forEach(([month, value]) => { group.append(el(doc, 'span', '', {'stack-segment': '', 'series-label': month, 'point-value': String(value)})); sum += value; });
    stacks.append(group); tbody.append(el(doc, 'tr', '', {'point-value': String(sum)})); total += sum;
  });
  chart.setAttribute('data-total', String(total));
  const table = el(doc, 'table', 'report-results'); table.append(tbody);
  const wrap = el(doc, 'div', 'report-table-wrap'); wrap.append(table);
  chart.append(stacks, wrap); doc.body.append(chart);
  return chart;
}

test('熱度格：標題「共 N 台」跟著期間（＝每月合計），切回全部還原；預設仍是近 12 個月', () => {
  const session = fakeSession();
  try {
    const {doc} = page('/reports/7/');
    const months = monthsFrom(2024, 1, 30);
    const chart = dealerHeat(doc, {示範甲車行: Object.fromEntries(months.map(month => [month, 2])), 示範乙車行: Object.fromEntries(months.map(month => [month, 1]))});
    assert.ok(heat.renderReportHeat(chart, {defaultRange: '12'}));
    const count = chart.querySelector('.report-card-count');
    assert.equal(count.textContent, '共 36 台'); // 近 12 個月：(2+1)×12
    const pick = value => chart.querySelectorAll('[data-report-range]').find(button => button.getAttribute('data-report-range') === value);
    pick('24').fire('click');
    assert.equal(count.textContent, '共 72 台');
    pick('all').fire('click');
    assert.equal(count.textContent, '共 999 台'); // 全部：還原伺服器的字
  } finally { session.restore(); }
});

/* 2.55.0 CI（375 寬）：折線下方的「起 → 迄（逐群數值詳見下表）」在窄卡片 1:1 繪製時超出 SVG 被切掉。
   每一行用保守字寬（中文 13px、英數 7.5px）估算，從 x 起算都要落在 SVG 寬度內；寬卡片維持一行、原本的高度。 */
const estimate = text => [...text].reduce((sum, ch) => sum + (ch.codePointAt(0) > 255 ? 13 : 7.5), 0);
const caption = host => host.querySelector('svg').children.filter(node => node.tagName === 'TEXT').at(-1);
const captionLines = node => (node.children.length ? node.children.map(part => part.textContent) : [node.textContent]);

test('折線期間說明：375 寬（卡片約 257px）拆成兩行、每行都在 SVG 內、不加高；寬卡片照舊一行', () => {
  const session = fakeSession();
  try {
    for (const [width, phone] of [[257, true], [200, true]]) {
      const {doc, win} = page(`/reports/${width}/`, phone);
      const {host} = lineChart(doc, monthsFrom(2024, 1, 30), {width});
      lineContext(doc, win).renderReportLines(doc.body);
      const svg = host.querySelector('svg'), [, , viewWidth, viewHeight] = svg.getAttribute('viewBox').split(' ').map(Number);
      const node = caption(host), lines = captionLines(node);
      assert.deepEqual(lines, ['2026/01 → 2026/06', '（逐群數值詳見下表）'], String(width)); // 手機近 6 個月
      lines.forEach(line => assert.ok(Number(node.getAttribute('x')) + estimate(line) <= viewWidth, `${width}：${line}`));
      // 兩行都在 190 高的畫布內（CSS 固定 190px，不加高才不會整張縮小）：第一行 y 172、第二行再往下 14（基線 186，下緣留 4）。
      assert.equal(viewHeight, 190);
      assert.equal(Number(node.getAttribute('y')) + Number(node.children[1].getAttribute('dy')) + 4, viewHeight);
    }
    for (const width of [1200, 594, 300]) { // 電腦全寬、1440 的半寬卡片、放得下的窄卡片：一行，高度不變
      const {doc, win} = page(`/reports/w${width}/`);
      const {host} = lineChart(doc, monthsFrom(2024, 1, 30), {width});
      lineContext(doc, win).renderReportLines(doc.body);
      const node = caption(host);
      assert.equal(node.children.length, 0, String(width));
      assert.equal(node.textContent, '2024/07 → 2026/06（逐群數值詳見下表）'); // 電腦近 24 個月
      assert.equal(host.querySelector('svg').getAttribute('viewBox').split(' ')[3], '190');
    }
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
