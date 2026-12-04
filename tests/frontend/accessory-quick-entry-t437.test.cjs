// T-437 快速新增配件（static/js/accessory-quick-entry.js）：新增一列沿用上一列的類別（售價、成本不沿用）、
// 改類別時後面的空白列跟著改（遇到已填或自己選過的列就停）、刪除列不算進「上一列」、最多 100 列。
// 專案沒有 jsdom，這裡用一份只夠這支程式用的小型 DOM。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const source = fs.readFileSync(path.join(__dirname, '../../static/js/accessory-quick-entry.js'), 'utf8');

function matches(node, selector) {
  const found = selector.match(/^([a-z]+)?((?:\[[^\]]+\])*)$/i);
  if (!found) throw new Error(`測試用 DOM 不支援選擇器：${selector}`);
  const [, tag, attrs] = found;
  if (tag && node.tagName !== tag.toUpperCase()) return false;
  return [...attrs.matchAll(/\[([\w-]+)(\$?=)?(?:"([^"]*)")?\]/g)].every(([, name, op, value]) => {
    if (!node.attrs.has(name)) return false;
    if (!op) return true;
    const actual = node.attrs.get(name);
    return op === '$=' ? actual.endsWith(value) : actual === value;
  });
}

class El {
  constructor(tag, attrs = {}) {
    this.tagName = tag.toUpperCase();
    this.attrs = new Map(Object.entries(attrs));
    this.children = [];
    this.listeners = {};
    this.hidden = false;
    this.value = '';
    this.checked = false;
    this.disabled = false;
    this.textContent = '';
    this.dataset = {};
    for (const [name, value] of this.attrs) {
      if (name.startsWith('data-')) this.dataset[name.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase())] = value;
    }
  }
  append(...nodes) { this.children.push(...nodes); return this; }
  appendChild(node) { this.children.push(node); return node; }
  get firstElementChild() { return this.children[0] || null; }
  descendants() { return this.children.flatMap(child => [child, ...child.descendants()]); }
  querySelectorAll(selector) { return this.descendants().filter(node => matches(node, selector)); }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  addEventListener(type, handler) { (this.listeners[type] ||= []).push(handler); }
  dispatch(type) { (this.listeners[type] || []).forEach(handler => handler({ target: this })); }
  focus() { this.focused = true; }
}

function makeRow(prefix, values = {}) {
  const row = new El('div', { 'data-accessory-quick-row': '' });
  const field = (tag, name, extra = {}) => {
    const el = new El(tag, { name: `accessories-${prefix}-${name}`, ...extra });
    el.value = values[name] ?? (name === 'labor_fee' ? '0' : '');
    return el;
  };
  row.append(
    field('input', 'name'),
    field('select', 'category', { 'data-row-category': '1' }),
    field('input', 'sale_price'),
    field('input', 'labor_fee'),
    field('input', 'cost'),
    field('input', 'DELETE'),
    new El('button', { 'data-delete-row': '' }),
  );
  return row;
}

function page(rowCount = 5, { max = 100 } = {}) {
  const container = new El('div', { id: 'accessory-quick-rows' });
  for (let index = 0; index < rowCount; index += 1) container.appendChild(makeRow(index));
  const template = new El('template', { id: 'accessory-quick-empty-row' });
  template.innerHTML = 'ROW:__prefix__';
  const add = new El('button', { id: 'add-accessory-quick-row', 'data-max-rows': String(max) });
  add.textContent = '＋ 新增一列';
  const total = new El('input', { name: 'accessories-TOTAL_FORMS' });
  total.value = String(rowCount);
  const body = new El('body').append(container, template, add, total);
  const doc = {
    getElementById: id => body.descendants().find(node => node.attrs.get('id') === id) || null,
    querySelector: selector => body.querySelector(selector),
    createElement: () => {
      const wrapper = new El('div');
      Object.defineProperty(wrapper, 'innerHTML', {
        set(html) { const index = /^ROW:(\d+)$/.exec(html)[1]; wrapper.children = [makeRow(index)]; },
      });
      return wrapper;
    },
  };
  const context = { document: doc };
  vm.runInNewContext(source, context);  // 頁面上有 #accessory-quick-rows 時程式自己初始化
  const rows = () => container.querySelectorAll('[data-accessory-quick-row]');
  const category = row => row.querySelector('select[data-row-category]');
  const input = (row, name) => row.querySelector(`[name$="-${name}"]`);
  const choose = (row, value) => { category(row).value = value; category(row).dispatch('change'); };
  return { container, add, total, rows, category, input, choose };
}

test('新增一列：類別沿用上一列，售價與成本不沿用，TOTAL_FORMS 加一並聚焦名稱', () => {
  const p = page(1);
  const [first] = p.rows();
  p.choose(first, '7');
  p.input(first, 'name').value = 'SUI 前土除';
  p.input(first, 'sale_price').value = '1200';
  p.input(first, 'cost').value = '700';
  p.add.dispatch('click');
  const added = p.rows()[1];
  assert.equal(p.category(added).value, '7');
  assert.equal(p.input(added, 'sale_price').value, '');
  assert.equal(p.input(added, 'cost').value, '');
  assert.equal(p.input(added, 'labor_fee').value, '0');
  assert.equal(p.total.value, '2');
  assert.equal(p.input(added, 'name').focused, true);
  assert.equal(p.input(added, 'name').attrs.get('name'), 'accessories-1-name');
});

test('上一列選未分類，新列也是未分類', () => {
  const p = page(2);
  p.choose(p.rows()[0], '7');
  p.choose(p.rows()[1], '');
  p.add.dispatch('click');
  assert.equal(p.category(p.rows()[2]).value, '');
});

test('刪除的列不算上一列', () => {
  const p = page(2);
  const [first, second] = p.rows();
  p.choose(first, '7');
  p.choose(second, '9');
  second.querySelector('[data-delete-row]').dispatch('click');
  assert.equal(second.hidden, true);
  assert.equal(p.input(second, 'DELETE').checked, true);
  p.add.dispatch('click');
  assert.equal(p.category(p.rows()[2]).value, '7');
});

test('改類別時，後面還空白的列跟著改；遇到已填或自己選過類別的列就停', () => {
  const p = page(5);
  const rows = p.rows();
  p.choose(rows[0], '7');
  assert.deepEqual(rows.map(row => p.category(row).value), ['7', '7', '7', '7', '7']);
  p.input(rows[2], 'name').value = '已經填了';
  p.choose(rows[0], '8');
  assert.deepEqual(rows.map(row => p.category(row).value), ['8', '8', '7', '7', '7']);
  p.choose(rows[3], '9');
  p.choose(rows[2], '5');
  assert.deepEqual(rows.map(row => p.category(row).value), ['8', '8', '5', '9', '9']);
});

test('最多 100 列：到上限時按鈕停用，再按也不會加列', () => {
  const p = page(3, { max: 4 });
  p.add.dispatch('click');
  assert.equal(p.rows().length, 4);
  assert.equal(p.add.disabled, true);
  assert.equal(p.add.textContent, '已達 4 列上限');
  p.add.dispatch('click');
  assert.equal(p.rows().length, 4);
  p.rows()[0].querySelector('[data-delete-row]').dispatch('click');
  assert.equal(p.add.disabled, false);
  assert.equal(p.add.textContent, '＋ 新增一列');
});
