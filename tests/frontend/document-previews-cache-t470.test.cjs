// T-470：裁切圖（card=1）的縮圖格也要 ?size=thumb；放大先看長邊 2000（?size=view），旁邊「查看原圖」；
// 放大過的圖同一頁只下載一次（fetch 成 blob 沿用）；v= 只取檔名，不同分頁的同一個檔是同一個網址。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../../static/js/document-previews.js'), 'utf8');

function element(tag) {
  const node = {
    tagName: tag.toUpperCase(), children: [], dataset: {}, attrs: {}, listeners: {}, className: '', textContent: '',
    classList: {add(name) { node.className = `${node.className} ${name}`.trim(); }},
    append(...items) { node.children.push(...items); },
    before(item) { node.placedBefore = item; },
    replaceWith(item) { node.replacedWith = item; },
    setAttribute(name, value) { node.attrs[name] = String(value); },
    removeAttribute(name) { delete node.attrs[name]; },
    addEventListener(type, fn) { (node.listeners[type] ||= []).push(fn); },
    showModal() { node.open = true; }, close() {}, focus() {}, remove() { node.removed = true; },
  };
  return node;
}

function link(href, name) {
  const node = element('a');
  node.href = new URL(href, 'https://dmis.test/orders/1/').href;
  node.dataset.previewName = name;
  node.textContent = '查看';
  return node;
}

function run(links) {
  const body = element('body');
  const fetched = [];
  let blobCount = 0;
  class PageURL extends URL {
    static createObjectURL() { blobCount += 1; return `blob:https://dmis.test/${blobCount}`; }
    static revokeObjectURL() {}
  }
  const context = {
    document: {
      body, createElement: element,
      querySelectorAll(selector) {
        if (selector.startsWith('a[data-preview-name]')) return links.filter(item => !item.dataset.previewReady);
        return [];
      },
    },
    URL: PageURL, location: new URL('https://dmis.test/orders/1/'),
    window: {addEventListener() {}},
    MutationObserver: class { observe() {} },
    fetch: (url) => { fetched.push(String(url)); return Promise.resolve({ok: true, blob: () => Promise.resolve({})}); },
  };
  vm.runInNewContext(source, context);
  return {body, fetched};
}

const thumbButton = item => item.placedBefore.children.find(child => child.className === 'document-thumbnail');
const params = href => new URL(href).searchParams;
const settle = () => new Promise(resolve => setTimeout(resolve, 0));
const dialogs = body => body.children.filter(child => child.tagName === 'DIALOG');

test('裁切圖（card=1）的縮圖格也要 size=thumb；v= 只取檔名', () => {
  const card = link('/files/order/1/id_front/?card=1&c=abc', 'front_card.jpg');
  const plain = link('/files/subsidy/3/', 'orders/subsidy/2026/12/bankbook.jpg');
  run([card, plain]);
  const cardImg = thumbButton(card).children[0];
  assert.equal(params(cardImg.src).get('card'), '1');
  assert.equal(params(cardImg.src).get('size'), 'thumb');
  assert.equal(params(thumbButton(plain).children[0].src).get('v'), 'bankbook.jpg');
});

test('放大先看 size=view，旁邊「查看原圖」是不帶 size 的原檔；同一頁再放大不重複下載', async () => {
  const item = link('/files/subsidy/5/', 'orders/subsidy/2026/12/license.jpg');
  const {body, fetched} = run([item]);
  const open = () => thumbButton(item).listeners.click.forEach(fn => fn());
  open();
  await settle();
  const dialog = dialogs(body)[0];
  const [bar, content] = dialog.children;
  assert.equal(content.tagName, 'IMG');
  assert.equal(fetched.length, 1);
  assert.equal(params(fetched[0]).get('size'), 'view');
  assert.equal(params(fetched[0]).get('preview'), '1');
  assert.ok(content.src.startsWith('blob:'));
  const original = bar.children.find(child => child.tagName === 'A');
  assert.equal(original.textContent, '查看原圖');
  assert.equal(params(original.href).get('size'), null);
  assert.equal(params(original.href).get('v'), 'license.jpg');

  open();
  await settle();
  assert.equal(fetched.length, 1, '同一頁再放大沿用第一次的 blob');

  original.listeners.click.forEach(fn => fn({button: 0, preventDefault() {}}));
  await settle();
  assert.equal(fetched.length, 2);
  assert.equal(params(fetched[1]).get('size'), null);
  assert.ok(original.removed);
});

test('裁切圖放大看整張裁切圖，「查看原圖」去掉 card／c', async () => {
  const card = link('/files/subsidy/1/?card=1&c=abc', 'old_front_card.jpg');
  const {body, fetched} = run([card]);
  thumbButton(card).listeners.click.forEach(fn => fn());
  await settle();
  assert.equal(params(fetched[0]).get('card'), '1');
  assert.equal(params(fetched[0]).get('size'), null);
  const original = dialogs(body)[0].children[0].children.find(child => child.tagName === 'A');
  assert.equal(params(original.href).get('card'), null);
  assert.equal(params(original.href).get('c'), null);
});

test('PDF 放大照舊直接載入，不加 size、沒有「查看原圖」', () => {
  const item = link('/files/subsidy/9/', 'subsidy/doc.pdf');
  const {body} = run([item]);
  thumbButton(item).listeners.click.forEach(fn => fn());
  const [bar, content] = dialogs(body)[0].children;
  assert.equal(content.tagName, 'IFRAME');
  assert.equal(params(content.src).get('size'), null);
  assert.equal(bar.children.some(child => child.tagName === 'A'), false);
});
