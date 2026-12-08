// T-450：檔案縮圖改向伺服器要小圖（?size=thumb，長邊 640）；點開放大才載原圖，「下載檔案」照舊是原檔。
// 已經指定 ?card=1、?size=view 的連結（車主與證件、附件分頁）維持原本網址。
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
    showModal() { node.open = true; }, close() {}, focus() {}, remove() {},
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
  const document = {
    body,
    createElement: element,
    querySelectorAll(selector) {
      if (selector.startsWith('a[data-preview-name]')) return links.filter(item => !item.dataset.previewReady);
      return [];
    },
  };
  const context = {
    document, URL, location: new URL('https://dmis.test/orders/1/'),
    window: {addEventListener() {}},
    MutationObserver: class { observe() {} },
    fetch: (url) => { fetched.push(url); return new Promise(() => {}); },
  };
  vm.runInNewContext(source, context);
  return {body, fetched};
}

const thumbButton = item => item.placedBefore.children.find(child => child.className === 'document-thumbnail');
const params = href => new URL(href).searchParams;

test('圖片縮圖請求 ?preview=1&size=thumb 並保留 v=檔名；下載連結仍是原檔', () => {
  const item = link('/files/order/1/id_front/', 'orders/ids/front.jpg');
  run([item]);
  const img = thumbButton(item).children[0];
  assert.equal(img.tagName, 'IMG');
  assert.equal(params(img.src).get('preview'), '1');
  assert.equal(params(img.src).get('size'), 'thumb');
  assert.equal(params(img.src).get('v'), 'orders/ids/front.jpg');
  assert.equal(item.href, 'https://dmis.test/files/order/1/id_front/');
  assert.equal(item.textContent, '下載檔案');
});

test('點縮圖放大載入原圖（不帶 size=thumb）', () => {
  const item = link('/orders/intake-attachments/5/', 'bankbook.png');
  const {body} = run([item]);
  thumbButton(item).listeners.click.forEach(fn => fn());
  const dialog = body.children.find(child => child.tagName === 'DIALOG');
  const content = dialog.children.find(child => child.tagName === 'IMG');
  assert.equal(params(content.src).get('size'), null);
  assert.equal(params(content.src).get('preview'), '1');
  assert.equal(params(content.src).get('v'), 'bankbook.png');
});

test('已指定 card=1 或 size=view 的連結維持原本網址', () => {
  const card = link('/files/order/1/id_front/?card=1&c=abc', 'orders/ids/front.jpg');
  const view = link('/files/order/1/id_back/?size=view', 'orders/ids/back.jpg');
  run([card, view]);
  const cardImg = thumbButton(card).children[0];
  assert.equal(params(cardImg.src).get('card'), '1');
  assert.equal(params(cardImg.src).get('size'), null);
  const viewImg = thumbButton(view).children[0];
  assert.equal(params(viewImg.src).get('size'), 'view');
});

test('PDF 預覽照舊，不帶 size=thumb', () => {
  const item = link('/files/subsidy/9/', 'subsidy/doc.pdf');
  const {fetched} = run([item]);
  assert.equal(fetched.length, 1);
  assert.equal(params(fetched[0]).get('size'), null);
  assert.equal(params(fetched[0]).get('preview'), '1');
});
