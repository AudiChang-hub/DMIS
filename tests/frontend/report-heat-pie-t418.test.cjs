// T-418 線③：熱度格（F）每年一月欄的分隔、手機排版跟著可視寬度更新；圓餅「其他」收合清單（E）。
// 用最小的假 DOM（只支援報表程式用到的選擇器）跑真的 renderReportHeat 與「其他」清單的產生函式。
const test = require('node:test');
const assert = require('node:assert/strict');
const heat = require('../../static/js/report-heat.js');
const pie = require('../../static/js/report-pie.js');

/* ── 最小假 DOM ── */
const camel = name => name.replace(/-(\w)/g, (_m, letter) => letter.toUpperCase());
function compound(text) {
  const tag = /^[a-z][\w-]*/i.exec(text)?.[0] || '';
  return {tag: tag.toUpperCase(), classes: [...text.matchAll(/\.([\w-]+)/g)].map(m => m[1]), attrs: [...text.matchAll(/\[([\w-]+)\]/g)].map(m => m[1])};
}
class El {
  constructor(tag, doc) {
    this.tagName = tag.toUpperCase(); this.ownerDocument = doc; this.children = []; this.parent = null; this.attrs = {}; this.dataset = {};
    this.listeners = {}; this.className = ''; this.text = ''; this.hidden = false; this.tabIndex = -1; this.width = 0; this.clientWidth = 0;
    const props = {}; this.props = props;
    this.style = {setProperty(name, value) { props[name] = value; }, getPropertyValue(name) { return props[name] || ''; }};
    const self = this;
    this.classList = {
      add: (...names) => { self.className = [...new Set([...self.className.split(' ').filter(Boolean), ...names])].join(' '); },
      remove: (...names) => { self.className = self.className.split(' ').filter(name => name && !names.includes(name)).join(' '); },
      contains: name => self.className.split(' ').includes(name),
    };
  }
  get textContent() { return this.text + this.children.map(child => child.textContent).join(''); }
  set textContent(value) { this.children.forEach(child => { child.parent = null; }); this.children = []; this.text = String(value); }
  get attributes() { return Object.entries(this.attrs).map(([name, value]) => ({name, value})); }
  append(...nodes) { nodes.forEach(node => { if (typeof node === 'string') { const text = new El('#text', this.ownerDocument); text.text = node; node = text; } node.parent = this; this.children.push(node); }); }
  replaceChildren(...nodes) { this.children.forEach(child => { child.parent = null; }); this.children = []; this.text = ''; this.append(...nodes); }
  before(node) { const list = this.parent.children; node.parent = this.parent; list.splice(list.indexOf(this), 0, node); }
  remove() { if (this.parent) this.parent.children.splice(this.parent.children.indexOf(this), 1); this.parent = null; }
  setAttribute(name, value) { this.attrs[name] = String(value); if (name.startsWith('data-')) this.dataset[camel(name.slice(5))] = String(value); if (name === 'class') this.className = String(value); }
  getAttribute(name) { return name in this.attrs ? this.attrs[name] : null; }
  hasAttribute(name) { return name in this.attrs; }
  removeAttribute(name) { delete this.attrs[name]; }
  addEventListener(type, handler) { (this.listeners[type] = this.listeners[type] || []).push(handler); }
  cloneNode() { const copy = new El(this.tagName, this.ownerDocument); Object.entries(this.attrs).forEach(([name, value]) => copy.setAttribute(name, value)); copy.className = this.className; return copy; }
  getBoundingClientRect() { return {width: this.width, left: 0, right: this.width}; }
  get isConnected() { let node = this; while (node.parent) node = node.parent; return node === this.ownerDocument.body; }
  matchesCompound(spec) {
    if (this.tagName === '#TEXT') return false;
    if (spec.tag && spec.tag !== this.tagName) return false;
    const classes = this.className.split(' ');
    return spec.classes.every(name => classes.includes(name))
      && spec.attrs.every(name => name in this.attrs || (name.startsWith('data-') && camel(name.slice(5)) in this.dataset));
  }
  matches(selector) {
    const parts = selector.trim().split(/\s+/).map(compound);
    if (!this.matchesCompound(parts[parts.length - 1])) return false;
    let index = parts.length - 2;
    for (let node = this.parent; node && index >= 0; node = node.parent) if (node.matchesCompound(parts[index])) index -= 1;
    return index < 0;
  }
  closest(selector) { for (let current = this; current; current = current.parent) if (current.tagName !== '#TEXT' && current.matches(selector)) return current; return null; }
  querySelectorAll(selector) {
    if (selector.startsWith(':scope >')) { const spec = selector.replace(':scope >', '').trim(); return this.children.filter(child => child.matches(spec)); }
    const found = [];
    const walk = node => node.children.forEach(child => { if (child.tagName !== '#TEXT' && child.matches(selector) && this.contains(child.parent)) found.push(child); walk(child); });
    walk(this); return found;
  }
  contains(node) { for (let current = node; current; current = current.parent) if (current === this) return true; return false; }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
}
function page() {
  const observers = [];
  class FakeResizeObserver {
    constructor(callback) { this.callback = callback; this.targets = []; observers.push(this); }
    observe(target) { this.targets.push(target); }
    disconnect() { this.targets = []; }
  }
  const win = {ResizeObserver: FakeResizeObserver, addEventListener() {}};
  const doc = {defaultView: win, createElement(tag) { return new El(tag, doc); }, addEventListener() {}};
  doc.body = new El('body', doc);
  return {doc, win, observers};
}
const el = (doc, tag, className = '', data = {}, text = '') => {
  const node = doc.createElement(tag); if (className) node.className = className;
  Object.entries(data).forEach(([key, value]) => node.setAttribute(`data-${key}`, value));
  if (text) node.text = text; return node;
};
/* 車行版熱度格的原始 DOM：每列一家車行、每段一個月。 */
function dealerChart(doc, months, dealers) {
  const chart = el(doc, 'section', 'report-chart', {dimension: 'dealer', series: 'month', 'metric-label': '訂單台數', total: '0'});
  chart.append(el(doc, 'h2', '', {}, '電動車車行每月銷售'));
  const stacks = el(doc, 'div', 'report-stacks');
  const tbody = el(doc, 'tbody');
  let total = 0;
  dealers.forEach(name => {
    const group = el(doc, 'div', 'report-stack-row');
    const caption = el(doc, 'div', 'report-stack-caption'); caption.append(el(doc, 'strong', '', {}, name)); group.append(caption);
    let sum = 0;
    months.forEach((month, index) => {
      const segment = el(doc, 'span', 'report-stack-segment', {'stack-segment': '', 'series-label': month, 'point-value': String(index + 1)});
      const link = el(doc, 'a'); link.setAttribute('data-report-drill', ''); link.setAttribute('href', `/reports/7/charts/0/orders/?group=${index}`);
      segment.append(link); group.append(segment); sum += index + 1;
    });
    stacks.append(group);
    const row = el(doc, 'tr', '', {'point-value': String(sum)}); tbody.append(row);
    total += sum;
  });
  chart.dataset.total = String(total);
  const table = el(doc, 'table', 'report-results'); table.append(tbody);
  const wrap = el(doc, 'div', 'report-table-wrap'); wrap.append(table);
  chart.append(stacks, wrap);
  doc.body.append(chart);
  return chart;
}
const yearStart = node => node.classList.contains('is-year-start');

test('F：每年一月那一欄（表頭、各列、每月合計）左側有分隔；第一欄就算是一月也不加', () => {
  const {doc} = page();
  const months = ['2025/01', '2025/11', '2025/12', '2026/01', '2026/02'];
  const chart = dealerChart(doc, months, ['示範車行甲', '示範車行乙']);
  assert.equal(heat.renderReportHeat(chart), true);
  const allMonths = heat.reportHeatMonths(months); // 補齊成連續月份
  const january = allMonths.indexOf('2026/01');
  const rows = chart.querySelectorAll('.report-heat__row');
  assert.equal(rows.length, 4); // 表頭＋兩家車行＋每月合計
  rows.forEach(row => {
    const cells = row.querySelectorAll('.report-heat__months')[0].children;
    assert.equal(cells.length, allMonths.length);
    cells.forEach((cell, index) => assert.equal(yearStart(cell), index === january, `${row.className} 第 ${index} 欄`));
  });
});

test('F：手機排版用的可視寬度與數字寬度寫在表上，轉螢幕／縮放視窗後跟著更新', () => {
  const {doc, observers} = page();
  const chart = dealerChart(doc, ['2026/01', '2026/02', '2026/03'], ['示範車行甲']);
  heat.renderReportHeat(chart);
  const box = chart.querySelector('.report-heat');
  const scroll = chart.querySelector('.report-heat-scroll');
  assert.ok(observers.some(observer => observer.targets.includes(scroll)), '要觀察捲動容器的寬度');
  chart.querySelectorAll('.report-heat__total strong').forEach((number, index) => { number.width = 60 + index * 5; });
  scroll.clientWidth = 343;
  observers.forEach(observer => observer.callback([{target: scroll}]));
  assert.equal(box.style.getPropertyValue('--report-heat-view'), '343px');
  assert.equal(box.style.getPropertyValue('--report-heat-number'), '65px'); // 取最寬的數字（含每月合計）
  scroll.clientWidth = 700; // 轉成橫向
  observers.forEach(observer => observer.callback([{target: scroll}]));
  assert.equal(box.style.getPropertyValue('--report-heat-view'), '700px');
});

test('F：reportHeatFit 直接量一次（沒有 ResizeObserver 的瀏覽器也能用）', () => {
  const {doc} = page();
  const scroll = el(doc, 'div', 'report-heat-scroll'), box = el(doc, 'div', 'report-heat');
  const total = el(doc, 'span', 'report-heat__total'), number = el(doc, 'strong'); number.width = 58.2; total.append(number); box.append(total); scroll.append(box);
  scroll.clientWidth = 375;
  heat.reportHeatFit(scroll, box);
  assert.equal(box.style.getPropertyValue('--report-heat-view'), '375px');
  assert.equal(box.style.getPropertyValue('--report-heat-number'), '59px');
});

function member(doc, label, display, href) {
  const row = el(doc, 'tr');
  if (href) { const link = el(doc, 'a'); link.setAttribute('data-report-drill', ''); link.setAttribute('href', href); row.append(link); }
  return {label, display, value: Number(display), row};
}

test('E：「其他」包含的項目收合成「包含 N 項」，展開是單欄清單：名稱（下鑽連結）左、張數右', () => {
  const {doc} = page();
  const merged = [member(doc, '70 Belt（EV070V）', '38', '/reports/5/charts/1/orders/?group=a'), member(doc, 'EZ1', '12', ''), member(doc, 'SHINE', '3', '/reports/5/charts/1/orders/?group=c')];
  const details = pie.reportPieMembers(doc, {merged, hidden: 0}, ' 張');
  assert.equal(details.tagName, 'DETAILS');
  assert.ok(details.classList.contains('report-pie-legend__members'));
  assert.ok(!details.open && !details.hasAttribute('open')); // 預設收起
  const [summary, list] = details.children;
  assert.equal(summary.tagName, 'SUMMARY');
  assert.equal(summary.textContent, '包含 3 項');
  assert.equal(list.tagName, 'UL');
  assert.equal(list.children.length, 3);
  const [first, second] = list.children;
  assert.equal(first.tagName, 'LI');
  assert.equal(first.children[0].tagName, 'A');
  assert.equal(first.children[0].getAttribute('href'), '/reports/5/charts/1/orders/?group=a');
  assert.ok(first.children[0].hasAttribute('data-report-drill'));
  assert.equal(first.children[0].textContent, '70 Belt（EV070V）');
  assert.equal(first.children[0].title, '70 Belt（EV070V）');
  assert.equal(first.children[1].textContent, '38');
  assert.equal(second.children[0].tagName, 'SPAN'); // 沒有查看權限：只有文字
  assert.equal(second.children[0].textContent, 'EZ1');
});

test('E：原報表未列出的張數放在清單最後一列，也算一項', () => {
  const {doc} = page();
  const details = pie.reportPieMembers(doc, {merged: [member(doc, 'EZ1', '12', '/x')], hidden: 1204}, ' 張');
  const [summary, list] = details.children;
  assert.equal(summary.textContent, '包含 2 項');
  const last = list.children[list.children.length - 1];
  assert.ok(last.classList.contains('report-pie-legend__unlisted'));
  assert.equal(last.textContent.replace(/\s+/g, ''), '原報表未列出的1,204張');
  const only = pie.reportPieMembers(doc, {merged: [], hidden: 7}, '');
  assert.equal(only.children[0].textContent, '包含 1 項');
  assert.equal(only.children[1].children[0].textContent.replace(/\s+/g, ''), '原報表未列出的7');
});
