// T-397 B-02 庫存「調出」小視窗（static/js/inventory-transfer-out.js）：
// 打店名時建議清單展開、把下方按鈕往下推。按下「確認調出」那一刻輸入框先失焦，
// 舊寫法在失焦當下就收起清單，按鈕跟著往上移，放開滑鼠時已不在按鈕上，這一下不算點擊（要按第二次）。
// 修正後：按住期間不收清單（版面不動），放開、點擊處理完才收。
// 專案沒有 jsdom，這裡用一份只夠這支程式用的小型 DOM；事件依瀏覽器順序觸發。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const source = fs.readFileSync(path.join(__dirname, '../../static/js/inventory-transfer-out.js'), 'utf8');
const kebab = name => name.replace(/[A-Z]/g, letter => `-${letter.toLowerCase()}`);

function matches(node, selector) {
  const found = selector.trim().match(/^([a-z]+)?((?:\.[\w-]+)*)((?:\[[^\]]+\])*)$/i);
  if (!found) throw new Error(`測試用 DOM 不支援選擇器：${selector}`);
  const [, tag, classes, attrs] = found;
  if (tag && node.tagName !== tag.toUpperCase()) return false;
  if (classes.split('.').filter(Boolean).some(name => !node.classList.contains(name))) return false;
  return [...attrs.matchAll(/\[([\w-]+)(?:=['"]?([^'"\]]*)['"]?)?\]/g)]
    .every(([, name, value]) => node.hasAttribute(name) && (value === undefined || node.getAttribute(name) === value));
}

class El {
  constructor(tag, page) {
    this.tagName = tag.toUpperCase();
    this.page = page;
    this.attrs = new Map();
    this.children = [];
    this.parentElement = null;
    this.listeners = {};
    this.hidden = false;
    this.open = false;
    this.checked = false;
    this.disabled = false;
    this.value = '';
    const el = this;
    this.dataset = new Proxy({}, {
      get: (_, name) => el.attrs.get(`data-${kebab(name)}`),
      set: (_, name, value) => { el.attrs.set(`data-${kebab(name)}`, String(value)); return true; },
    });
    this.classList = {
      names: () => (el.attrs.get('class') || '').split(/\s+/).filter(Boolean),
      contains: name => el.classList.names().includes(name),
      add: name => { if (!el.classList.contains(name)) el.attrs.set('class', [...el.classList.names(), name].join(' ')); },
      remove: name => el.attrs.set('class', el.classList.names().filter(item => item !== name).join(' ')),
      toggle: (name, on) => (on ? el.classList.add(name) : el.classList.remove(name)),
    };
  }
  setAttribute(name, value) { this.attrs.set(name, String(value)); }
  getAttribute(name) { return this.attrs.has(name) ? this.attrs.get(name) : null; }
  hasAttribute(name) { return this.attrs.has(name); }
  removeAttribute(name) { this.attrs.delete(name); }
  get id() { return this.attrs.get('id') || ''; }
  set id(value) { this.attrs.set('id', value); }
  set className(value) { this.attrs.set('class', value); }
  get name() { return this.attrs.get('name') || ''; }
  set name(value) { this.attrs.set('name', value); }
  set type(value) { this.attrs.set('type', value); }
  get elements() {
    const all = this.descendants();
    return new Proxy(all, {get: (target, key) => (key in target ? target[key] : all.find(node => node.name === key))});
  }
  get textContent() { return this.children.map(child => (child instanceof El ? child.textContent : child)).join(''); }
  set textContent(value) { this.replaceChildren(); if (value !== '') this.children.push(String(value)); }
  append(...nodes) {
    nodes.forEach(node => {
      if (node instanceof El) { node.parentElement = this; }
      this.children.push(node instanceof El ? node : String(node));
    });
  }
  replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
  descendants() { return this.children.filter(child => child instanceof El).flatMap(child => [child, ...child.descendants()]); }
  querySelectorAll(selector) { return this.descendants().filter(node => matches(node, selector)); }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  closest(selector) {
    for (let node = this; node; node = node.parentElement) if (matches(node, selector)) return node;
    return null;
  }
  contains(node) {
    for (let current = node; current; current = current.parentElement) if (current === this) return true;
    return false;
  }
  addEventListener(type, handler) { (this.listeners[type] ||= []).push(handler); }
  focus() {
    const previous = this.page.document.activeElement;
    if (previous === this) return;
    this.page.document.activeElement = this;
    if (previous) this.page.fire(previous, 'blur', {bubbles: false});
    this.page.fire(this, 'focus', {bubbles: false});
  }
  scrollIntoView() {}
  getBoundingClientRect() { return {left: 0, right: 400, top: 0, bottom: 600}; }
  getClientRects() { return [1]; }
  showModal() { this.open = true; }
  close() { this.open = false; }
}

function loadPage() {
  const page = {};
  const make = (tag, attrs = {}, ...children) => {
    const node = new El(tag, page);
    Object.entries(attrs).forEach(([name, value]) => node.setAttribute(name, value));
    node.append(...children);
    return node;
  };
  const check = make('input', {'data-transfer-out-check': '', 'data-model': '示範 150', 'data-color': '消光黑', 'data-identifier': 'ENG-1'});
  check.value = '1';
  const table = make('table', {'data-transfer-out-table': ''}, make('tr', {}, check,
    make('button', {'data-transfer-out-one': '1'}, '調出')));
  const nameInput = make('input', {name: 'name', 'data-transfer-out-name': ''});
  const list = make('ul', {'data-transfer-out-suggest': ''});
  list.hidden = true;
  const submit = make('button', {type: 'submit', 'data-transfer-out-submit': ''}, '確認調出');
  const form = make('form', {action: '/inventory/transfer-out/', 'data-transfer-out-form': ''},
    make('div', {'data-transfer-out-inputs': ''}), make('h2', {'data-transfer-out-title': ''}),
    make('ul', {'data-transfer-out-cars': ''}), nameInput, list, make('input', {name: 'note'}),
    make('p', {'data-transfer-out-error': ''}),
    make('div', {class: 'transfer-out-dialog__actions'}, make('button', {type: 'button', 'data-transfer-out-cancel': ''}, '取消'), submit));
  const dialog = make('dialog', {'data-transfer-out-dialog': ''}, form);
  const data = make('script', {id: 'transfer-out-names'},
    JSON.stringify({used: [], dealers: ['興隆機車行', '興旺車業'], home: ['示範總店'], factory: ''}));
  const body = make('body', {}, table, dialog, data);
  const documentListeners = {};
  const document = {
    activeElement: body, body,
    createElement: tag => new El(tag, page),
    getElementById: id => body.descendants().find(node => node.id === id) || null,
    querySelector: selector => body.querySelector(selector),
    addEventListener(type, handler) { (documentListeners[type] ||= []).push(handler); },
  };
  page.document = document;
  const timers = [];
  const window = {
    setTimeout: fn => { timers.push(fn); return timers.length; },
    dispatchEvent() {}, addEventListener() {}, location: {href: '/inventory/', assign: url => { page.assigned = url; }},
  };
  const posts = [];
  const fetch = async (url, {body: formData}) => {
    posts.push({url, ...Object.fromEntries(formData.entries())});
    return {ok: true, json: async () => ({ok: true, redirect: '/inventory/?tab=sold'})};
  };
  class FakeFormData {
    constructor(target) { this.pairs = target.descendants().filter(node => node.name).map(node => [node.name, node.value]); }
    entries() { return this.pairs; }
  }
  class FakeEvent { constructor(type) { this.type = type; } }

  page.fire = (target, type, init = {}) => {
    const event = {
      type, target, key: '', isComposing: false, defaultPrevented: false, stopped: false,
      preventDefault() { this.defaultPrevented = true; }, stopPropagation() { this.stopped = true; }, ...init,
    };
    const path = init.bubbles === false ? [target] : [];
    if (init.bubbles !== false) for (let node = target; node; node = node.parentElement) path.push(node);
    for (const node of path) {
      if (event.stopped) break;
      [...(node.listeners[type] || [])].forEach(handler => handler(event));
    }
    if (init.bubbles !== false && !event.stopped) [...(documentListeners[type] || [])].forEach(handler => handler(event));
    return event;
  };
  // 依瀏覽器順序按一下滑鼠：pointerdown → mousedown（焦點移到按下的元素，輸入框失焦）→
  // 放開前看版面 → pointerup → mouseup → click（按鈕的 click 會觸發表單送出）→ 之後的計時器。
  const press = target => {
    page.fire(target, 'pointerdown');
    const down = page.fire(target, 'mousedown');
    if (!down.defaultPrevented) target.focus();
  };
  const release = target => {
    page.fire(target, 'pointerup');
    page.fire(target, 'mouseup');
    page.fire(target, 'click');
    if (target === submit) page.fire(form, 'submit');
    timers.splice(0).forEach(fn => fn());
  };
  vm.runInNewContext(source, {window, document, fetch, FormData: FakeFormData, Event: FakeEvent, JSON});
  return {
    page, document, table, dialog, form, nameInput, list, submit, posts, press, release,
    type(text) { nameInput.value = text; page.fire(nameInput, 'input'); },
    open() { page.fire(table.querySelector('[data-transfer-out-one]'), 'click'); },
    settle: () => new Promise(resolve => setImmediate(resolve)),
  };
}

test('打完店名直接按「確認調出」：按住時建議清單不收（按鈕不移位），放開就送出一次', async () => {
  const ui = loadPage();
  ui.open();
  assert.equal(ui.dialog.open, true);
  assert.equal(ui.document.activeElement, ui.nameInput);
  ui.type('興隆機車行');
  assert.equal(ui.list.hidden, false, '打字時建議清單展開');

  ui.press(ui.submit);
  assert.equal(ui.document.activeElement, ui.submit, '按下按鈕時輸入框已失焦');
  assert.equal(ui.list.hidden, false, '按住期間清單不收，按鈕才不會在放開前移位');

  ui.release(ui.submit);
  await ui.settle();
  assert.equal(ui.list.hidden, true, '放開後清單收起');
  assert.equal(ui.posts.length, 1, '第一次按就送出');
  assert.equal(ui.posts[0].name, '興隆機車行');
  assert.equal(ui.posts[0].vehicles, '1');
});

test('按在小視窗其他地方（例如標題）放開後才收清單；用 Tab 離開輸入框照舊立刻收', () => {
  const ui = loadPage();
  ui.open();
  ui.type('興');
  const title = ui.form.querySelector('[data-transfer-out-title]');
  ui.press(title);
  ui.nameInput.page.document.activeElement = ui.form;
  ui.page.fire(ui.nameInput, 'blur', {bubbles: false});
  assert.equal(ui.list.hidden, false);
  ui.release(title);
  assert.equal(ui.list.hidden, true);
  assert.equal(ui.posts.length, 0);

  ui.nameInput.focus();
  assert.equal(ui.list.hidden, false, '回到輸入框重新展開');
  ui.form.elements.note.focus();
  assert.equal(ui.list.hidden, true, '鍵盤移走焦點時立刻收起');
});

test('點建議帶入店名不受影響：清單的 mousedown 不讓輸入框失焦', () => {
  const ui = loadPage();
  ui.open();
  ui.type('興');
  const option = ui.list.querySelector('.transfer-out-suggest__option');
  ui.press(option);
  assert.equal(ui.document.activeElement, ui.nameInput);
  ui.release(option);
  assert.equal(ui.nameInput.value, '興隆機車行');
  assert.equal(ui.list.hidden, true);
  assert.equal(ui.posts.length, 0);
});
