// T-359 追蹤頁整頁表格（static/js/manufacturer-advance.js）：直接勾「原廠已撥」「已交給對象」或按「復原」，
// 頁籤上的筆數要跟重新整理後一樣增減。原本拿勾選框「目前」的狀態當「之前」，使用者一勾框就已經變了，
// 勾了筆數不減、復原反而加一。用最小的假 DOM 跑真的腳本，模擬伺服器回傳。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../../static/js/manufacturer-advance.js'), 'utf8');

// ── 最小假 DOM：只支援這支腳本在追蹤頁表格用到的屬性選擇器與子孫選擇器 ──
function parseCompound(text) {
  const parts = [];
  const re = /\[([\w-]+)(?:=(?:"([^"]*)"|([^\]]*)))?\]/g;
  let match;
  while ((match = re.exec(text))) parts.push({name: match[1], value: match[2] ?? match[3]});
  if (!parts.length) throw new Error(`假 DOM 不支援的選擇器：${text}`);
  return parts;
}
const matchesCompound = (el, parts) => parts.every(({name, value}) => el.attrs.has(name) && (value === undefined || el.attrs.get(name) === value));

class El {
  constructor(tag, attrs = {}) {
    this.tag = tag;
    this.attrs = new Map(Object.entries(attrs));
    this.children = [];
    this.parent = null;
    this.listeners = {};
    this.checked = false;
    this.disabled = false;
    this.hidden = false;
    this.indeterminate = false;
    this.text = '';
    const self = this;
    this.classes = new Set();
    this.classList = {
      toggle(name, on) { (on ?? !self.classes.has(name)) ? self.classes.add(name) : self.classes.delete(name); },
      add(name) { self.classes.add(name); },
      remove(name) { self.classes.delete(name); },
      contains(name) { return self.classes.has(name); },
    };
    this.dataset = new Proxy({}, {
      get: (_, key) => self.attrs.get(`data-${String(key).replace(/[A-Z]/g, (c) => `-${c.toLowerCase()}`)}`),
      set: (_, key, value) => { self.attrs.set(`data-${String(key).replace(/[A-Z]/g, (c) => `-${c.toLowerCase()}`)}`, String(value)); return true; },
    });
  }
  set className(value) { this.classes = new Set(String(value).split(/\s+/).filter(Boolean)); }
  get textContent() { return this.text + this.children.map((child) => child.textContent).join(''); }
  set textContent(value) { this.text = String(value); this.children = []; }
  append(...nodes) { nodes.forEach((node) => { node.parent = this; this.children.push(node); }); return this; }
  replaceChildren(...nodes) { this.children = []; this.text = ''; this.append(...nodes); }
  *descendants() { for (const child of this.children) { yield child; yield* child.descendants(); } }
  matches(selector) {
    const chain = selector.trim().split(/\s+(?![^[]*\])/).map(parseCompound);
    if (!matchesCompound(this, chain[chain.length - 1])) return false;
    let node = this.parent;
    for (let i = chain.length - 2; i >= 0; i -= 1) {
      while (node && !matchesCompound(node, chain[i])) node = node.parent;
      if (!node) return false;
      node = node.parent;
    }
    return true;
  }
  querySelectorAll(selector) { return [...this.descendants()].filter((el) => el.matches(selector)); }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  closest(selector) { let node = this; while (node && node.matches) { if (node.matches(selector)) return node; node = node.parent; } return null; }
  addEventListener(type, handler) { (this.listeners[type] ||= []).push(handler); }
}

function trackingPage({tab = 'reimburse', counts = {reimburse: 3, handover: 3}} = {}) {
  const root = new El('html');
  const panel = new El('div', {'data-advance-panel': '', 'data-csrf': 'test-csrf', 'data-tab': tab});
  const tabs = ['reimburse', 'handover'].map((key) => {
    const link = new El('a', {'data-advance-tab': key});
    const badge = new El('b', {'data-advance-tab-count': ''});
    badge.textContent = String(counts[key]);
    return link.append(badge);
  });
  const row = new El('tr', {'data-advance-item': '7'});
  const boxes = {};
  ['reimbursed', 'handed_over'].forEach((flag) => {
    const label = new El('label', {'data-advance-check': flag});
    const box = new El('input', {'data-advance-toggle': flag, 'data-url': `/operations/manufacturer-advances/7/toggle/`});
    label.append(box, new El('small', {'data-advance-meta': flag}));
    boxes[flag] = box;
    row.append(new El('td').append(label));
  });
  const status = new El('p', {'data-advance-row-status': ''});
  row.append(status);
  panel.append(...tabs, new El('table').append(row));
  root.append(panel);

  const listeners = {};
  const document = {
    querySelector: (selector) => root.querySelector(selector),
    querySelectorAll: (selector) => root.querySelectorAll(selector),
    createElement: (tag) => new El(tag),
    addEventListener(type, handler) { (listeners[type] ||= []).push(handler); },
  };
  const server = {reimbursed: false, handed_over: false};
  const fetch = async (url, {body}) => {
    const flag = body.get('flag');
    server[flag] = body.get('value') === '1';
    const state = {id: 7, ...server, settled: server.reimbursed && server.handed_over, voided: false,
      reimbursed_label: '', handed_over_label: ''};
    return {ok: true, status: 200, json: async () => ({ok: true, changed: true, message: '已儲存', items: [state]})};
  };
  const window = {setTimeout, clearTimeout};
  vm.runInNewContext(source, {window, document, fetch, FormData, AbortController});

  const settle = () => new Promise((resolve) => setImmediate(resolve));
  const fire = (type, target) => {
    const event = {type, target};
    (listeners[type] || []).forEach((handler) => handler(event));
  };
  return {
    boxes,
    count: (key) => Number(tabs.find((link) => link.dataset.advanceTab === key).querySelector('[data-advance-tab-count]').textContent),
    async tick(flag) { boxes[flag].checked = !boxes[flag].checked; fire('change', boxes[flag]); await settle(); await settle(); },
    async undo() {
      const button = status.children.find((child) => child.classes.has('advance-status__undo'));
      assert.ok(button, '勾完要出現「復原」');
      button.listeners.click.forEach((handler) => handler({type: 'click', target: button}));
      await settle(); await settle();
    },
  };
}

test('追蹤頁表格勾「原廠已撥」：等原廠撥款少一筆，復原後加回原數', async () => {
  const page = trackingPage({tab: 'reimburse'});
  await page.tick('reimbursed');
  assert.equal(page.boxes.reimbursed.checked, true);
  assert.equal(page.count('reimburse'), 2, '勾了要減一，跟重新整理後一樣');
  assert.equal(page.count('handover'), 3, '另一個頁籤不動');
  await page.undo();
  assert.equal(page.boxes.reimbursed.checked, false);
  assert.equal(page.count('reimburse'), 3, '復原只加回原數，不能多一');
  assert.equal(page.count('handover'), 3);
});

test('追蹤頁表格勾「已交給對象」：等交給對象少一筆，復原後加回原數', async () => {
  const page = trackingPage({tab: 'handover'});
  await page.tick('handed_over');
  assert.equal(page.count('handover'), 2);
  assert.equal(page.count('reimburse'), 3);
  await page.undo();
  assert.equal(page.count('handover'), 3);
  assert.equal(page.count('reimburse'), 3);
});

test('直接取消勾選（不是按復原）也會加回一筆', async () => {
  const page = trackingPage({tab: 'handover'});
  await page.tick('handed_over');
  await page.tick('handed_over');
  assert.equal(page.boxes.handed_over.checked, false);
  assert.equal(page.count('handover'), 3);
});
