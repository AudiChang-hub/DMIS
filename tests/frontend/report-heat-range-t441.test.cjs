// T-441：熱度格打開就看到最新月份（A：捲到最右）、閱讀頁預設近 12 個月並可切換（C）。
// 假 DOM 沿用 report-heat-pie-t418.test.cjs 的寫法，另補 replaceWith、捲動屬性給切換期間與捲到最右用。
// 期間選項、記住選擇、切換鈕在共用的 report-range.js（T-442 會沿用），這裡一起測。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const heat = require('../../static/js/report-heat.js');
const range = require('../../static/js/report-range.js');

/* 假 sessionStorage：每個測試自己裝、自己拆。 */
function fakeSession({broken = false} = {}) {
  const store = new Map();
  const storage = {
    getItem(key) { if (broken) throw new Error('blocked'); return store.has(key) ? store.get(key) : null; },
    setItem(key, value) { if (broken) throw new Error('blocked'); store.set(key, String(value)); },
  };
  const before = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage');
  Object.defineProperty(globalThis, 'sessionStorage', {value: storage, configurable: true, writable: true});
  return {store, restore() { if (before) Object.defineProperty(globalThis, 'sessionStorage', before); else delete globalThis.sessionStorage; }};
}

const camel = name => name.replace(/-(\w)/g, (_m, letter) => letter.toUpperCase());
function compound(text) {
  const tag = /^[a-z][\w-]*/i.exec(text)?.[0] || '';
  return {tag: tag.toUpperCase(), classes: [...text.matchAll(/\.([\w-]+)/g)].map(m => m[1]), attrs: [...text.matchAll(/\[([\w-]+)(?:="?([^\]"]*)"?)?\]/g)].map(m => [m[1], m[2]])};
}
class El {
  constructor(tag, doc) {
    this.tagName = tag.toUpperCase(); this.ownerDocument = doc; this.children = []; this.parent = null; this.attrs = {}; this.dataset = {};
    this.listeners = {}; this.className = ''; this.text = ''; this.hidden = false; this.tabIndex = -1; this.width = 0; this.clientWidth = 0; this.scrollWidth = 0;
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
  before(node) { const list = this.parent.children; node.parent = this.parent; list.splice(list.indexOf(this), 0, node); }
  replaceWith(node) { const list = this.parent.children; node.parent = this.parent; list.splice(list.indexOf(this), 1, node); this.parent = null; }
  remove() { if (this.parent) this.parent.children.splice(this.parent.children.indexOf(this), 1); this.parent = null; }
  setAttribute(name, value) { this.attrs[name] = String(value); if (name.startsWith('data-')) this.dataset[camel(name.slice(5))] = String(value); if (name === 'class') this.className = String(value); }
  getAttribute(name) {
    if (name.startsWith('data-') && camel(name.slice(5)) in this.dataset) return this.dataset[camel(name.slice(5))];
    return name in this.attrs ? this.attrs[name] : null;
  }
  hasAttribute(name) { return this.getAttribute(name) !== null; }
  removeAttribute(name) { delete this.attrs[name]; }
  addEventListener(type, handler) { (this.listeners[type] = this.listeners[type] || []).push(handler); }
  fire(type) { (this.listeners[type] || []).forEach(handler => handler({target: this})); }
  scrollTo({left, behavior}) { this.scrollLeft = left; this.lastBehavior = behavior; }
  getBoundingClientRect() { return {width: this.width, left: 0, right: this.width}; }
  get isConnected() { let node = this; while (node.parent) node = node.parent; return node === this.ownerDocument.body; }
  matchesCompound(spec) {
    if (this.tagName === '#TEXT') return false;
    if (spec.tag && spec.tag !== this.tagName) return false;
    const classes = this.className.split(' ');
    return spec.classes.every(name => classes.includes(name))
      && spec.attrs.every(([name, value]) => (value === undefined ? this.hasAttribute(name) : this.getAttribute(name) === value));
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
    const walk = node => node.children.forEach(child => { if (child.tagName !== '#TEXT' && child.matches(selector)) found.push(child); walk(child); });
    walk(this); return found;
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
}
function page(pathname = `/reports/${Math.random()}/`) {
  const observers = [];
  class FakeResizeObserver {
    constructor(callback) { this.callback = callback; this.targets = []; observers.push(this); }
    observe(target) { this.targets.push(target); }
    disconnect() { this.targets = []; }
  }
  const win = {ResizeObserver: FakeResizeObserver, addEventListener() {}, location: {pathname}};
  const doc = {defaultView: win, createElement(tag) { return new El(tag, doc); }, addEventListener() {}};
  doc.body = new El('body', doc);
  return {doc, win, observers};
}
const el = (doc, tag, className = '', data = {}, text = '') => {
  const node = doc.createElement(tag); if (className) node.className = className;
  Object.entries(data).forEach(([key, value]) => node.setAttribute(`data-${key}`, value));
  if (text) node.text = text; return node;
};
const monthsFrom = (year, month, count) => Array.from({length: count}, (_v, index) => {
  const total = year * 12 + (month - 1) + index;
  return `${Math.floor(total / 12)}/${String(total % 12 + 1).padStart(2, '0')}`;
});
/* 車行版原始 DOM：sales[車行] = {月份: 台數}。 */
function dealerChart(doc, sales) {
  const chart = el(doc, 'section', 'report-chart', {dimension: 'dealer', series: 'month', 'metric-label': '訂單台數'});
  chart.append(el(doc, 'h2', '', {}, '電動車車行每月銷售'));
  const stacks = el(doc, 'div', 'report-stacks');
  const tbody = el(doc, 'tbody');
  let total = 0;
  Object.entries(sales).forEach(([name, cells]) => {
    const group = el(doc, 'div', 'report-stack-row');
    const caption = el(doc, 'div', 'report-stack-caption'); caption.append(el(doc, 'strong', '', {}, name)); group.append(caption);
    let sum = 0;
    Object.entries(cells).forEach(([month, value]) => {
      const segment = el(doc, 'span', 'report-stack-segment', {'stack-segment': '', 'series-label': month, 'point-value': String(value)});
      group.append(segment); sum += value;
    });
    stacks.append(group);
    tbody.append(el(doc, 'tr', '', {'point-value': String(sum)}));
    total += sum;
  });
  chart.setAttribute('data-total', String(total));
  const table = el(doc, 'table', 'report-results'); table.append(tbody);
  const wrap = el(doc, 'div', 'report-table-wrap'); wrap.append(table);
  chart.append(stacks, wrap);
  doc.body.append(chart);
  return chart;
}
const headMonths = chart => chart.querySelector('.report-heat__head').querySelector('.report-heat__months').children.map(cell => cell.getAttribute('aria-label'));
const rowNames = chart => chart.querySelectorAll('.report-heat__row').slice(1, -1).map(row => row.children[0].textContent);
const rowTotals = chart => chart.querySelectorAll('.report-heat__row').slice(1, -1).map(row => row.children[1].children[1].text);
const buttons = chart => chart.querySelectorAll('[data-report-range]');
const pick = (chart, value) => buttons(chart).find(button => button.getAttribute('data-report-range') === value);
const pressed = chart => buttons(chart).find(button => button.getAttribute('aria-pressed') === 'true')?.getAttribute('data-report-range');
/* 平台版原始 DOM：每列是月份、細分是平台；sales[月份] = {平台: 台數}，rest[月份] = 前 N 名以外的台數（併成「其他平台」）。 */
function platformChart(doc, sales, rest = {}) {
  const chart = el(doc, 'section', 'report-chart', {dimension: 'month', series: 'legacy_dealer', 'metric-label': '訂單台數'});
  chart.append(el(doc, 'h2', '', {}, '電動車平台每月銷售'));
  const stacks = el(doc, 'div', 'report-stacks');
  const tbody = el(doc, 'tbody');
  let total = 0;
  Object.entries(sales).forEach(([month, cells]) => {
    const group = el(doc, 'div', 'report-stack-row');
    const caption = el(doc, 'div', 'report-stack-caption'); caption.append(el(doc, 'strong', '', {}, month)); group.append(caption);
    let sum = rest[month] || 0;
    Object.entries(cells).forEach(([name, value]) => {
      group.append(el(doc, 'span', 'report-stack-segment', {'stack-segment': '', 'series-label': name, 'point-value': String(value)}));
      sum += value;
    });
    stacks.append(group);
    tbody.append(el(doc, 'tr', '', {'point-value': String(sum)}));
    total += sum;
  });
  chart.setAttribute('data-total', String(total));
  const table = el(doc, 'table', 'report-results'); table.append(tbody);
  const wrap = el(doc, 'div', 'report-table-wrap'); wrap.append(table);
  chart.append(stacks, wrap);
  doc.body.append(chart);
  return chart;
}
// 2024/03–2026/12 共 34 個月：舊車行只在 2024 有單，新車行只在近一年有單，大車行每年都有。
const SALES = {
  舊車行: {'2024/03': 9},
  大車行: {'2024/05': 1, '2025/06': 2, '2026/02': 3, '2026/12': 1},
  新車行: {'2026/01': 2, '2026/11': 4},
};

test('期間選項：月份超過 12 個才有；只列比全部少的，再加「全部」', () => {
  const values = count => range.reportRangeOptions(count).map(option => option.value);
  assert.deepEqual(values(5), []);
  assert.deepEqual(values(12), []);
  assert.deepEqual(values(13), ['12', 'all']);
  assert.deepEqual(values(24), ['12', 'all']);
  assert.deepEqual(values(25), ['12', '24', 'all']);
  assert.deepEqual(range.reportRangeOptions(40).map(option => option.label), ['近 12 個月', '近 24 個月', '全部']);
  assert.deepEqual(range.reportRangeWindow(monthsFrom(2024, 1, 36), '12'), monthsFrom(2026, 1, 12)); // 取最新的 12 個月
  assert.deepEqual(range.reportRangeWindow(monthsFrom(2024, 1, 36), '24'), monthsFrom(2025, 1, 24));
  assert.deepEqual(range.reportRangeWindow(monthsFrom(2026, 1, 8), '12'), monthsFrom(2026, 1, 8));  // 不到 12 個月就全部
  assert.deepEqual(range.reportRangeWindow(monthsFrom(2024, 1, 36), 'all').length, 36);
});

test('A：打開就捲到最右（最新月份），用 instant 不播動畫；視窗大小改變時仍貼在最右', () => {
  const {doc, observers} = page();
  const chart = dealerChart(doc, SALES);
  const scroll = () => chart.querySelector('.report-heat-scroll');
  // 假 DOM 沒有版面：在掛上 ResizeObserver 前先給寬度，模擬瀏覽器量到的尺寸。
  assert.equal(heat.renderReportHeat(chart, {defaultRange: 'all'}), true);
  Object.assign(scroll(), {scrollWidth: 1472, clientWidth: 1262});
  observers.forEach(observer => observer.callback([{target: scroll()}]));
  assert.equal(scroll().scrollLeft, 210);
  assert.equal(scroll().lastBehavior, 'instant');
  // 使用者往左捲之後，視窗大小改變就不再拉回最右。
  scroll().scrollLeft = 0; scroll().fire('scroll');
  observers.forEach(observer => observer.callback([{target: scroll()}]));
  assert.equal(scroll().scrollLeft, 0);
  // 切換期間後重新貼右。
  pick(chart, '12').fire('click');
  assert.equal(scroll().scrollLeft, 210);
  observers.forEach(observer => observer.callback([{target: scroll()}]));
  assert.equal(scroll().scrollLeft, 210);
});

test('C：閱讀頁預設近 12 個月；台數、占比、排序只算這 12 個月，沒單的列收起來並寫註記', () => {
  const {doc} = page();
  const chart = dealerChart(doc, SALES);
  heat.renderReportHeat(chart, {currentMonth: '2026/12', defaultRange: '12'});
  assert.deepEqual(buttons(chart).map(button => [button.textContent, button.getAttribute('aria-pressed')]),
    [['近 12 個月', 'true'], ['近 24 個月', 'false'], ['全部', 'false']]);
  const group = chart.querySelector('.report-range__group');
  assert.equal(group.getAttribute('role'), 'group');
  assert.equal(group.getAttribute('aria-label'), '顯示期間');
  assert.ok(buttons(chart).every(button => button.type === 'button'));
  // 切換鈕在表格上方（熱度格容器的第一個）。
  assert.equal(chart.querySelector('.report-heat-wrap').children[0].className, 'report-range');
  const months = headMonths(chart);
  assert.equal(months.length, 12);
  assert.equal(months[0], '2026年1月');
  assert.equal(months[11], '2026年12月（進行中）'); // 最新月份在最右
  assert.deepEqual(rowNames(chart), ['新車行', '大車行']); // 依近 12 個月台數重排；舊車行收起
  assert.deepEqual(rowTotals(chart), ['6', '4']);
  const shares = chart.querySelectorAll('.report-heat__row').slice(1, -1).map(row => row.children[1].children[1].children[0].text);
  assert.deepEqual(shares, ['60.0%', '40.0%']); // 占比也只算這 12 個月
  const foot = chart.querySelector('.report-heat__foot');
  assert.equal(foot.children[1].textContent, '10');
  assert.equal(foot.children[2].children.length, 12);
  assert.deepEqual([foot.children[2].children[0].textContent, foot.children[2].children[1].textContent, foot.children[2].children[11].textContent], ['2', '3', '1']);
  const note = chart.querySelector('.report-heat__note').textContent;
  assert.match(note, /2026\/01–2026\/12/);
  assert.match(note, /只算這 12 個月/);
  assert.match(note, /另有 1 家車行這段期間沒有訂單，選「全部」可以看到/);
});

test('C：切到近 24 個月、全部時跟著重算；全部＝原本的合計、順序與月份；切換後仍停在最右', () => {
  const {doc} = page();
  const chart = dealerChart(doc, SALES);
  heat.renderReportHeat(chart, {defaultRange: '12'});
  const scroll = chart.querySelector('.report-heat-scroll');
  Object.assign(scroll, {scrollWidth: 1472, clientWidth: 1262, scrollLeft: 0});
  pick(chart, '24').fire('click');
  assert.equal(headMonths(chart).length, 24);
  assert.equal(headMonths(chart)[0], '2025年1月');
  assert.deepEqual(rowNames(chart), ['大車行', '新車行']); // 2025/06 的 2 台也算進來，大車行 6 台排第一
  assert.deepEqual(rowTotals(chart), ['6', '6']);
  assert.equal(pressed(chart), '24');
  pick(chart, 'all').fire('click');
  assert.equal(headMonths(chart).length, 34);
  assert.deepEqual(rowNames(chart), ['舊車行', '大車行', '新車行']); // 原本伺服器給的順序
  assert.deepEqual(rowTotals(chart), ['9', '7', '6']);
  assert.equal(chart.querySelector('.report-heat__foot').children[1].textContent, '22');
  assert.equal(pressed(chart), 'all');
  assert.equal(scroll.scrollLeft, 210);
  assert.equal(chart.querySelectorAll('.report-heat__note').length, 1);
  assert.doesNotMatch(chart.querySelector('.report-heat__note').textContent, /只算這/);
  assert.equal(chart.querySelectorAll('.report-heat').length, 1); // 整批換新，不會疊出第二張表
  assert.equal(chart.querySelectorAll('.report-heat__scale').length, 1);
});

test('C：平台版近 12 個月也重算，「其他平台」只算這段期間', () => {
  const {doc} = page();
  const sales = {}; const rest = {};
  monthsFrom(2025, 1, 18).forEach(month => { sales[month] = {甲平台: 1}; });
  sales['2025/01'] = {甲平台: 1, 乙平台: 5}; // 乙平台只在最早的月份有單
  rest['2025/02'] = 4; rest['2026/06'] = 2; // 前 N 名以外：一段在期間外、一段在期間內
  const chart = platformChart(doc, sales, rest);
  heat.renderReportHeat(chart, {defaultRange: '12'});
  assert.equal(headMonths(chart).length, 12);
  assert.equal(headMonths(chart)[11], '2026年6月');
  assert.deepEqual(rowNames(chart), ['甲平台', '其他平台']);
  assert.deepEqual(rowTotals(chart), ['12', '2']);
  const note = chart.querySelector('.report-heat__note').textContent;
  assert.match(note, /這段期間共 2 台/);
  assert.match(note, /另有 1 個平台這段期間沒有訂單/);
});

test('不到 13 個月：沒有切換鈕，畫面和原本一樣；不傳 defaultRange（設計預覽等）＝全部', () => {
  const {doc} = page();
  const short = dealerChart(doc, {甲: {'2026/03': 1, '2026/10': 2}});
  heat.renderReportHeat(short, {defaultRange: '12'});
  assert.equal(buttons(short).length, 0);
  assert.equal(short.querySelector('.report-range'), null);
  assert.equal(headMonths(short).length, 8);
  assert.doesNotMatch(short.querySelector('.report-heat__note').textContent, /只算這/);
  const {doc: doc2} = page();
  const long = dealerChart(doc2, SALES);
  heat.renderReportHeat(long);
  assert.equal(headMonths(long).length, 34);
  assert.equal(pressed(long), 'all');
});

test('記住選擇：同一分頁（sessionStorage）記住，連動換新圖卡後維持；新分頁回到近 12 個月', () => {
  const session = fakeSession();
  try {
    const where = `/reports/${Math.random()}/`;
    const {doc} = page(where);
    const chart = dealerChart(doc, SALES);
    heat.renderReportHeat(chart, {defaultRange: '12'});
    assert.equal(session.store.size, 0); // 沒選過不寫
    pick(chart, 'all').fire('click');
    assert.equal(session.store.get(`report-range:${where}:電動車車行每月銷售`), 'all');
    // 點圖連動：同一頁換一張新圖卡重畫，維持「全部」。
    const {doc: again} = page(where);
    const next = dealerChart(again, SALES);
    heat.renderReportHeat(next, {defaultRange: '12'});
    assert.equal(pressed(next), 'all');
    assert.equal(headMonths(next).length, 34);
    // 同一頁的另一張圖各記各的。
    const other = dealerChart(again, SALES); other.querySelector('h2').text = '油車車行每月銷售';
    heat.renderReportHeat(other, {defaultRange: '12'});
    assert.equal(pressed(other), '12');
    // 重新打開（新的分頁、sessionStorage 是空的，頁面記憶也沒有）：回到近 12 個月。
    const {doc: fresh} = page(`/reports/${Math.random()}/`);
    const reopened = dealerChart(fresh, SALES);
    heat.renderReportHeat(reopened, {defaultRange: '12'});
    assert.equal(pressed(reopened), '12');
    // sessionStorage 裡的值不在選項中（例如月份變少了）就用預設。
    const odd = `/reports/${Math.random()}/`;
    session.store.set(`report-range:${odd}:電動車車行每月銷售`, '24');
    const {doc: fewer} = page(odd);
    const shorter = dealerChart(fewer, {甲: {'2025/09': 1, '2026/12': 1}}); // 16 個月，只有近 12／全部
    heat.renderReportHeat(shorter, {defaultRange: '12'});
    assert.equal(pressed(shorter), '12');
  } finally { session.restore(); }
});

test('記住選擇：sessionStorage 讀寫失敗也照常切換，同一頁仍記得', () => {
  const session = fakeSession({broken: true});
  try {
    const where = `/reports/${Math.random()}/`;
    const {doc} = page(where);
    const chart = dealerChart(doc, SALES);
    heat.renderReportHeat(chart, {defaultRange: '12'});
    assert.equal(pressed(chart), '12');
    pick(chart, '24').fire('click');
    assert.equal(headMonths(chart).length, 24);
    const {doc: again} = page(where);
    const next = dealerChart(again, SALES);
    heat.renderReportHeat(next, {defaultRange: '12'});
    assert.equal(pressed(next), '24');
  } finally { session.restore(); }
});

test('共用切換鈕：點目前選中的不觸發；回傳目前的值（給 T-442 的堆疊圖、折線用）', () => {
  const {doc} = page();
  const calls = [];
  const control = range.createReportRangeSwitch(doc, {options: range.reportRangeOptions(30), value: '12', onChange: value => calls.push(value)});
  const [twelve, twentyFour] = control.element.querySelectorAll('[data-report-range]');
  twelve.fire('click');
  assert.deepEqual(calls, []);
  twentyFour.fire('click');
  assert.deepEqual(calls, ['24']);
  assert.equal(control.value(), '24');
  assert.equal(twentyFour.getAttribute('aria-pressed'), 'true');
  assert.equal(twelve.getAttribute('aria-pressed'), 'false');
  const scroll = {scrollWidth: 900, clientWidth: 300, scrollLeft: 0, scrollTo({left, behavior}) { this.scrollLeft = left; this.behavior = behavior; }};
  range.reportScrollToEnd(scroll);
  assert.deepEqual([scroll.scrollLeft, scroll.behavior], [600, 'instant']);
  const old = {scrollWidth: 900, clientWidth: 300, scrollLeft: 0};
  range.reportScrollToEnd(old); // 沒有 scrollTo 的舊瀏覽器
  assert.equal(old.scrollLeft, 600);
});

test('頁面載入：report-range.js 在 report-heat.js 之前；閱讀頁熱度格預設近 12 個月，設計預覽不傳', () => {
  const root = path.join(__dirname, '..', '..');
  for (const name of ['layout.html', 'designer_frame.html']) {
    const html = fs.readFileSync(path.join(root, 'templates', 'sales', 'reporting', name), 'utf8');
    assert.ok(html.indexOf('js/report-range.js') > 0, name);
    assert.ok(html.indexOf('js/report-range.js') < html.indexOf('js/report-heat.js'), name);
  }
  const interactions = fs.readFileSync(path.join(root, 'static', 'js', 'report-interactions.js'), 'utf8');
  assert.equal((interactions.match(/defaultRange: '12'/g) || []).length, 1);
  assert.match(interactions, /\['dealer_overview', 'platform_overview'\]\.includes\(layout\)[\s\S]{0,200}defaultRange: '12'/);
});

/* ── T-441 手機版（767px 以下）：近 6／近 12／全部，預設近 6；格子夠寬時寫「7月」＋年份 ── */
function phonePage(where, phone) {
  const env = page(where);
  const state = {phone};
  env.win.matchMedia = query => ({media: query, get matches() { return query === range.REPORT_RANGE_MOBILE_QUERY && state.phone; }});
  return {...env, state};
}

test('手機：期間是近 6／近 12／全部，預設近 6；電腦維持近 12／近 24／全部', () => {
  assert.equal(range.reportRangeProfile({matchMedia: () => ({matches: true})}).fallback, '6');
  assert.equal(range.reportRangeProfile({matchMedia: () => ({matches: false})}).fallback, '12');
  assert.equal(range.reportRangeProfile({}).fallback, '12'); // 沒有 matchMedia（舊環境）＝電腦
  const phone = range.REPORT_RANGE_PROFILES.mobile.choices;
  assert.deepEqual(range.reportRangeOptions(5, phone), []);
  assert.deepEqual(range.reportRangeOptions(6, phone), []);
  assert.deepEqual(range.reportRangeOptions(7, phone).map(option => option.value), ['6', 'all']);
  assert.deepEqual(range.reportRangeOptions(34, phone).map(option => option.label), ['近 6 個月', '近 12 個月', '全部']);
  assert.deepEqual(range.reportRangeOptions(34).map(option => option.value), ['12', '24', 'all']); // 不傳＝電腦那組
  const {doc} = phonePage(`/reports/${Math.random()}/`, true);
  const chart = dealerChart(doc, SALES);
  heat.renderReportHeat(chart, {currentMonth: '2026/12', defaultRange: '12'});
  assert.deepEqual(buttons(chart).map(button => [button.textContent, button.getAttribute('aria-pressed')]),
    [['近 6 個月', 'true'], ['近 12 個月', 'false'], ['全部', 'false']]);
  assert.deepEqual(headMonths(chart), ['2026年7月', '2026年8月', '2026年9月', '2026年10月', '2026年11月', '2026年12月（進行中）']);
  assert.deepEqual(rowNames(chart), ['新車行', '大車行']); // 近 6 個月：新車行 4（11 月）、大車行 1（12 月）
  assert.deepEqual(rowTotals(chart), ['4', '1']);
  assert.match(chart.querySelector('.report-heat__note').textContent, /只算這 6 個月/);
  const box = chart.querySelector('.report-heat');
  assert.ok(box.classList.contains('report-heat--phone'));
  assert.ok(box.classList.contains('report-heat--roomy')); // 6 個月：月份寫「7月」並標年份（CSS）
  const year = chart.querySelector('.report-heat__head').querySelector('.report-heat__months').children.map(cell => cell.children.find(child => child.tagName === 'SMALL').text);
  assert.deepEqual(year, ['2026', '', '', '', '', '']); // 第一格標年份
  pick(chart, '12').fire('click');
  assert.equal(headMonths(chart).length, 12);
  assert.ok(chart.querySelector('.report-heat').classList.contains('report-heat--phone'));
  assert.ok(!chart.querySelector('.report-heat').classList.contains('report-heat--roomy')); // 12 個月格子窄，維持原本只寫數字
});

test('手機：6 個月內沒有切換鈕；設計預覽（不傳 defaultRange）仍顯示全部', () => {
  const {doc} = phonePage(`/reports/${Math.random()}/`, true);
  const short = dealerChart(doc, {甲: {'2026/07': 1, '2026/12': 2}});
  heat.renderReportHeat(short, {defaultRange: '12'});
  assert.equal(buttons(short).length, 0);
  assert.equal(headMonths(short).length, 6);
  const {doc: doc2} = phonePage(`/reports/${Math.random()}/`, true);
  const preview = dealerChart(doc2, SALES);
  heat.renderReportHeat(preview);
  assert.equal(pressed(preview), 'all');
  assert.equal(headMonths(preview).length, 34);
});

test('電腦版不受手機版影響：不加手機類別、月份照舊', () => {
  const {doc} = phonePage(`/reports/${Math.random()}/`, false);
  const chart = dealerChart(doc, {甲: {'2026/07': 1, '2026/12': 2}});
  heat.renderReportHeat(chart, {defaultRange: '12'});
  const box = chart.querySelector('.report-heat');
  assert.ok(!box.classList.contains('report-heat--phone'));
  assert.ok(!box.classList.contains('report-heat--roomy'));
  assert.equal(buttons(chart).length, 0);
});

test('手機記到近 6 個月後換成電腦寬度：退回電腦預設近 12；轉回手機再用記住的近 6', () => {
  const session = fakeSession();
  try {
    const where = `/reports/${Math.random()}/`;
    const {doc, state, observers} = phonePage(where, true);
    const chart = dealerChart(doc, SALES);
    heat.renderReportHeat(chart, {defaultRange: '12'});
    pick(chart, '12').fire('click'); pick(chart, '6').fire('click');
    assert.equal(session.store.get(`report-range:${where}:電動車車行每月銷售`), '6');
    // 同一分頁轉成電腦寬度（月份區變寬，ResizeObserver 觸發）
    state.phone = false;
    observers.forEach(observer => observer.callback([]));
    assert.deepEqual(buttons(chart).map(button => [button.textContent, button.getAttribute('aria-pressed')]),
      [['近 12 個月', 'true'], ['近 24 個月', 'false'], ['全部', 'false']]);
    assert.equal(headMonths(chart).length, 12);
    assert.ok(!chart.querySelector('.report-heat').classList.contains('report-heat--phone'));
    assert.equal(chart.querySelectorAll('.report-range').length, 1); // 換掉切換鈕，不會疊出兩組
    // 電腦寬度重新打開同一頁：也是近 12
    const {doc: desk} = phonePage(where, false);
    const again = dealerChart(desk, SALES);
    heat.renderReportHeat(again, {defaultRange: '12'});
    assert.equal(pressed(again), '12');
    // 轉回手機：記住的近 6 還在這組裡
    state.phone = true;
    observers.forEach(observer => observer.callback([]));
    assert.equal(pressed(chart), '6');
    assert.equal(headMonths(chart).length, 6);
  } finally { session.restore(); }
});

test('手機版樣式只套在熱度格圖卡：標題區規則限 .report-chart--heat 且在 767px 以下，不改共用 .report-card-toolbar', () => {
  const css = fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'css', 'report-overview.css'), 'utf8');
  const block = css.slice(css.indexOf('/* T-441 手機版'), css.indexOf('/* T-322 熱度格有數字的格子是按鈕'));
  assert.match(block, /@media \(max-width: 767px\)/);
  const selectors = [...block.matchAll(/^\s*([^@/{}][^{]*)\{/gm)].map(match => match[1].trim()).filter(selector => selector.includes('report-card-toolbar'));
  assert.ok(selectors.length >= 5);
  assert.ok(selectors.every(selector => selector.includes('.report-chart--heat')), selectors.join('\n'));
  assert.match(block, /\.report-heat--phone/);
  assert.match(block, /\.report-heat--roomy/);
});
