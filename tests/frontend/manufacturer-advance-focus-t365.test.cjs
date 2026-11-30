// T-365 營運總表「原廠代墊／代轉」卡：按「看明細」打開側邊明細、再用 Esc、×、點外面（桌機）或遮罩（手機）關掉，
// 焦點要回到卡片上的「看明細」。勾過東西時，關閉後卡片會非同步換成新的（refreshCard），原本的連結被整個換掉，
// 共用元件把焦點交給舊連結後，焦點就跟著舊卡片消失。用最小的假 DOM 跑真的 side-drawer.js 與 manufacturer-advance.js。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const read = (name) => fs.readFileSync(path.join(__dirname, '../../static/js', name), 'utf8');
const drawerSource = read('side-drawer.js');
const advanceSource = read('manufacturer-advance.js');

const advance = require('../../static/js/manufacturer-advance.js');

// ── 最小假 DOM：標籤、.class、[屬性]、[屬性="值"]、子孫選擇器與逗號 ──
const splitOutside = (text, separator) => {
  const parts = [];
  let depth = 0;
  let current = '';
  for (const char of text) {
    if (char === '[') depth += 1;
    if (char === ']') depth -= 1;
    if (depth === 0 && separator.test(char)) {
      if (current) parts.push(current);
      current = '';
    } else current += char;
  }
  if (current) parts.push(current);
  return parts;
};
function parseCompound(text) {
  const match = /^([a-z][\w-]*)?/i.exec(text);
  const compound = {tag: match[1]?.toUpperCase(), classes: [], attrs: []};
  const re = /\.([\w-]+)|\[([\w-]+)(?:=(?:"([^"]*)"|'([^']*)'|([^\]]*)))?\]/g;
  let part;
  while ((part = re.exec(text))) {
    if (part[1]) compound.classes.push(part[1]);
    else compound.attrs.push({name: part[2], value: part[3] ?? part[4] ?? part[5]});
  }
  return compound;
}
const matchesCompound = (el, {tag, classes, attrs}) => (!tag || el.tagName === tag)
  && classes.every((name) => el.classes.has(name))
  && attrs.every(({name, value}) => el.attrs.has(name) && (value === undefined || el.attrs.get(name) === value));

let currentDocument = null;
const fragments = new Map(); // innerHTML 字串 → 建出子元素的函式

class El {
  constructor(tag, attrs = {}, classes = []) {
    this.tagName = tag.toUpperCase();
    this.attrs = new Map(Object.entries(attrs));
    this.classes = new Set(classes);
    this.children = [];
    this.parent = null;
    this.listeners = {};
    this.text = '';
    this.hidden = false;
    this.tabIndex = -1;
    const self = this;
    this.classList = {
      add: (name) => self.classes.add(name),
      remove: (name) => self.classes.delete(name),
      contains: (name) => self.classes.has(name),
      toggle: (name, on) => ((on ?? !self.classes.has(name)) ? self.classes.add(name) : self.classes.delete(name)),
    };
    const key = (name) => `data-${String(name).replace(/[A-Z]/g, (c) => `-${c.toLowerCase()}`)}`;
    this.dataset = new Proxy({}, {
      get: (_, name) => self.attrs.get(key(name)),
      set: (_, name, value) => { self.attrs.set(key(name), String(value)); return true; },
      deleteProperty: (_, name) => { self.attrs.delete(key(name)); return true; },
    });
  }
  set className(value) { this.classes = new Set(String(value).split(/\s+/).filter(Boolean)); }
  get id() { return this.attrs.get('id') || ''; }
  set id(value) { this.attrs.set('id', String(value)); }
  get href() { return this.attrs.get('href') || ''; }
  set href(value) { this.attrs.set('href', String(value)); }
  setAttribute(name, value) { this.attrs.set(name, String(value)); }
  getAttribute(name) { return this.attrs.has(name) ? this.attrs.get(name) : null; }
  removeAttribute(name) { this.attrs.delete(name); }
  hasAttribute(name) { return this.attrs.has(name); }
  get textContent() { return this.text + this.children.map((child) => child.textContent).join(''); }
  set textContent(value) { this.text = String(value); this.detachAll(); }
  set innerHTML(html) {
    this.text = '';
    this.detachAll();
    const build = fragments.get(html);
    if (build) this.append(...build());
    else this.text = html;
  }
  detachAll() { const old = this.children; this.children = []; old.forEach((child) => this.release(child)); }
  release(child) {
    child.parent = null;
    // 被移除的元素帶著焦點時，瀏覽器把焦點交回 body。
    const doc = currentDocument;
    if (doc && (doc.activeElement === child || child.contains(doc.activeElement))) doc.activeElement = doc.body;
  }
  append(...nodes) {
    nodes.forEach((node) => {
      if (node.parent) node.parent.children = node.parent.children.filter((child) => child !== node);
      node.parent = this;
      this.children.push(node);
    });
    return this;
  }
  replaceChildren(...nodes) { this.text = ''; this.detachAll(); this.append(...nodes); }
  replaceWith(node) {
    const parent = this.parent;
    if (!parent) return;
    if (node.parent) node.parent.children = node.parent.children.filter((child) => child !== node);
    parent.children = parent.children.map((child) => (child === this ? node : child));
    node.parent = parent;
    parent.release(this);
  }
  contains(node) { for (let cur = node; cur; cur = cur.parent) if (cur === this) return true; return false; }
  get isConnected() { return !!currentDocument && currentDocument.documentElement.contains(this); }
  *descendants() { for (const child of this.children) { yield child; yield* child.descendants(); } }
  matches(selector) {
    return splitOutside(selector, /,/).some((one) => {
      const chain = splitOutside(one.trim(), /\s/).map(parseCompound);
      if (!matchesCompound(this, chain[chain.length - 1])) return false;
      let node = this.parent;
      for (let i = chain.length - 2; i >= 0; i -= 1) {
        while (node && !matchesCompound(node, chain[i])) node = node.parent;
        if (!node) return false;
        node = node.parent;
      }
      return true;
    });
  }
  querySelectorAll(selector) { return [...this.descendants()].filter((el) => el.matches(selector)); }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  closest(selector) { for (let node = this; node; node = node.parent) if (node.matches(selector)) return node; return null; }
  addEventListener(type, handler) { (this.listeners[type] ||= []).push(handler); }
  focus() {
    // 已移除或在 inert 裡的元素無法取得焦點。
    if (!this.isConnected) return;
    for (let node = this; node; node = node.parent) if (node.attrs.has('inert')) return;
    currentDocument.activeElement = this;
  }
  click() { this.listeners.click?.forEach((handler) => handler({type: 'click', target: this})); }
}

// 卡片：標題列「追蹤頁 →」＋「看明細 →」（data-advance-open="all"），version 標出是第幾版卡片。
function buildCard(version, {empty = false} = {}) {
  const card = new El('section', {'data-advance-ops-card': '', 'data-card-url': '/advances/?fragment=card',
    'data-panel-url': '/advances/?fragment=panel', 'data-version': String(version)}, ['ops-card']);
  const head = new El('header', {}, ['ops-card__head']);
  head.append(new El('a', {href: '/advances/'}));
  card.append(head);
  if (!empty) {
    const go = new El('a', {href: '/advances/', 'data-advance-open': 'all'}, ['advance-ops__go']);
    go.textContent = '看明細 →';
    card.append(go);
  }
  return card;
}

function opsPage() {
  const documentElement = new El('html');
  const body = new El('body');
  const main = new El('main', {id: 'main-content', tabindex: '-1'});
  const elsewhere = new El('button', {type: 'button'}); // 頁面上別的可聚焦元素
  documentElement.append(body);
  body.append(main);
  main.append(buildCard(1), elsewhere);

  const listeners = {};
  const document = {
    documentElement,
    body,
    activeElement: body,
    createElement: (tag) => new El(tag),
    querySelector: (selector) => documentElement.querySelector(selector),
    querySelectorAll: (selector) => documentElement.querySelectorAll(selector),
    addEventListener(type, handler) { (listeners[type] ||= []).push(handler); },
  };
  currentDocument = document;

  let cardVersion = 1;
  let pendingCards = [];
  let holdCards = false;
  let emptyNext = false;
  fragments.set('<panel/>', () => [new El('div', {'data-advance-panel': ''})]);
  const fetch = async (url) => {
    if (url.includes('fragment=card')) {
      cardVersion += 1;
      const html = `<card v${cardVersion}/>`;
      const version = cardVersion;
      const empty = emptyNext;
      fragments.set(html, () => [buildCard(version, {empty})]);
      const response = {ok: true, status: 200, text: async () => html};
      if (!holdCards) return response;
      return new Promise((resolve) => pendingCards.push(() => resolve(response)));
    }
    return {ok: true, status: 200, text: async () => '<panel/>'};
  };
  const window = {setTimeout, clearTimeout, location: {href: 'http://dmis.test/operations/'}};
  let drawer = null;
  const context = vm.createContext({window, document, fetch, FormData, AbortController, URL, setTimeout, clearTimeout,
    CSS: {escape: (value) => String(value)}});
  vm.runInContext(drawerSource, context);
  const create = window.SideDrawer.create;
  window.SideDrawer.create = (options) => (drawer = create(options)); // 取得原廠代墊那一份，模擬「勾過」
  vm.runInContext(advanceSource, context);

  const settle = async () => { for (let i = 0; i < 6; i += 1) await new Promise((resolve) => setTimeout(resolve, 0)); };
  const ancestors = (node) => { const list = []; for (let cur = node; cur; cur = cur.parent) list.push(cur); return list; };
  const fire = (type, target, extra = {}) => {
    const event = {type, target, button: 0, defaultPrevented: false, ...extra,
      preventDefault() { this.defaultPrevented = true; }, stopPropagation() {}, composedPath: () => ancestors(target)};
    (listeners[type] || []).forEach((handler) => handler(event));
    return event;
  };
  const link = () => document.querySelector('[data-advance-open="all"]');
  return {
    document,
    elsewhere,
    main,
    drawer: () => drawer,
    link,
    card: () => document.querySelector('[data-advance-ops-card]'),
    holdCards(on = true) { holdCards = on; },
    nextCardEmpty() { emptyNext = true; },
    clickOn(target) { fire('click', target); },
    releaseCards() { const list = pendingCards; pendingCards = []; list.forEach((release) => release()); },
    async open() {
      const opener = link();
      opener.focus();
      fire('click', opener);
      await settle();
      assert.ok(drawer?.opened, '按「看明細」要打開側邊明細');
      assert.notEqual(document.activeElement, opener, '打開後焦點在明細標題');
    },
    tickSomething() { drawer.dirty = true; }, // 在明細裡勾過東西：關閉後卡片要換成新數字
    async closeBy(how) {
      const state = drawer;
      if (how === 'esc') fire('keydown', document.body, {key: 'Escape'});
      if (how === 'x') state.element.querySelector('.side-drawer__close').click();
      if (how === 'scrim') state.scrim.click();
      if (how === 'outside') {
        document.activeElement = body; // 桌機按頁面空白處：mousedown 先把焦點交給 body
        fire('click', main);
      }
      if (how === 'outsideMain') {
        document.activeElement = main; // 版面的 <main tabindex="-1">：點它裡面的空白處時焦點落在 main
        fire('click', main);
      }
      assert.equal(state.opened, false, `${how} 要關掉明細`);
      await settle();
    },
    settle,
  };
}

const HOW = {esc: 'Esc', x: '×', scrim: '手機遮罩', outside: '點外面（桌機）', outsideMain: '點外面（焦點落在 main）'};

for (const [how, label] of Object.entries(HOW)) {
  test(`勾過後用 ${label} 關閉：卡片換新，焦點回到新的「看明細」`, async () => {
    const page = opsPage();
    await page.open();
    page.tickSomething();
    await page.closeBy(how);
    assert.equal(page.card().dataset.version, '2', '關閉後卡片換成新的');
    assert.equal(page.document.activeElement, page.link(), '焦點要在新卡片的「看明細」');
    assert.ok(page.link().isConnected);
  });

  test(`沒勾東西用 ${label} 關閉：卡片不換，焦點回到「看明細」`, async () => {
    const page = opsPage();
    await page.open();
    await page.closeBy(how);
    assert.equal(page.card().dataset.version, '1');
    assert.equal(page.document.activeElement, page.link());
  });
}

test('卡片在明細開著時才換新（關掉→換新前又打開）：焦點不被搶，再關掉時回到新的「看明細」', async () => {
  const page = opsPage();
  await page.open();
  page.tickSomething();
  page.holdCards();
  await page.closeBy('esc');
  assert.equal(page.card().dataset.version, '1', '新卡片還沒回來');
  await page.open(); // 用舊卡片上的連結再打開
  const title = page.document.activeElement;
  page.releaseCards();
  await page.settle();
  assert.equal(page.card().dataset.version, '2', '明細開著時卡片換新');
  assert.equal(page.document.activeElement, title, '明細開著時不能把焦點搶回卡片');
  page.holdCards(false);
  await page.closeBy('x');
  assert.equal(page.document.activeElement, page.link(), '關掉後回到新卡片的「看明細」');
});

test('點外面時按到頁面上別的按鈕：焦點留在那個按鈕，卡片換新也不搶', async () => {
  const page = opsPage();
  await page.open();
  page.tickSomething();
  page.elsewhere.focus(); // mousedown 已把焦點交給別的按鈕
  page.clickOn(page.elsewhere);
  assert.equal(page.drawer().opened, false);
  await page.settle();
  assert.equal(page.card().dataset.version, '2');
  assert.equal(page.document.activeElement, page.elsewhere);
});

test('卡片換新後沒有「看明細」（全部結案）：焦點落在新卡片的「追蹤頁 →」', async () => {
  const page = opsPage();
  await page.open();
  page.tickSomething();
  page.nextCardEmpty();
  await page.closeBy('esc');
  assert.equal(page.link(), null);
  assert.equal(page.document.activeElement, page.card().querySelector('.ops-card__head a'));
});

test('focusIsLost：body、已移除、在關掉的明細裡、停在包住卡片的容器上算沒有落點；頁面上別的元素不算', () => {
  const box = {contains: (node) => node === 'inside'};
  const body = {name: 'body'};
  assert.equal(advance.focusIsLost(null, {body}), true);
  assert.equal(advance.focusIsLost(body, {body}), true);
  assert.equal(advance.focusIsLost({isConnected: false}, {body}), true);
  assert.equal(advance.focusIsLost('inside', {body, within: [box]}), true);
  assert.equal(advance.focusIsLost({isConnected: true}, {body, within: [box]}), false);
  const card = {name: 'card'};
  assert.equal(advance.focusIsLost({isConnected: true, contains: (node) => node === card}, {body, around: [card]}), true, '包住卡片的 main');
  assert.equal(advance.focusIsLost({isConnected: true, contains: () => false}, {body, around: [card]}), false, '別的按鈕');
});
