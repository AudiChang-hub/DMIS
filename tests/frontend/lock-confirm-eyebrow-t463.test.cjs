// T-463（使用者 12-08 選 A 案）：確認卡最上方的小字可由按鈕的 data-lock-eyebrow 換掉（中古車用「確認後列入報表」）；
// 沒給這個屬性的確認卡（訂金確認、收款入帳、新車領牌確認、退款等）維持預設「確認後會鎖定」。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function node(extra = {}) {
  return {hidden: false, disabled: false, textContent: '', className: '', focus() {}, append() {}, replaceChildren() {}, ...extra};
}

// 最小的假 DOM：dialog 的 innerHTML 寫入時，依模板帶出小字的初始文字，模擬瀏覽器解析。
function mount() {
  const parts = {};
  let closeListener = null;
  // 不走 node() 的展開：展開會丟掉 innerHTML 的 setter。
  const dialog = {
    className: '',
    returnValue: '',
    setAttribute() {},
    set innerHTML(html) {
      const eyebrow = /<p class="lock-confirm__eyebrow">([^<]*)<\/p>/.exec(html);
      for (const selector of ['.lock-confirm__title', '.lock-confirm__lead', '.lock-confirm__values', '.lock-confirm__missing', '[data-lock-ok]', '[data-lock-cancel]']) parts[selector] = node();
      parts['.lock-confirm__eyebrow'] = node({textContent: eyebrow ? eyebrow[1] : ''});
    },
    querySelector: selector => parts[selector] || null,
    addEventListener(type, fn) { if (type === 'close') closeListener = fn; },
    showModal() {},
    close(value) { dialog.returnValue = value; if (closeListener) { const fn = closeListener; closeListener = null; fn(); } },
  };
  const document = {
    createElement: () => dialog,
    body: {append() {}},
    addEventListener() {},
    querySelector: () => null,
  };
  const context = {document, window: {}, CSS: {escape: value => value}};
  vm.runInNewContext(fs.readFileSync('static/js/lock-confirm.js', 'utf8'), context);
  const api = context.window.DMISLockConfirm;
  const eyebrow = () => parts['.lock-confirm__eyebrow'].textContent;
  const cancel = () => dialog.close('cancel');
  return {api, eyebrow, cancel};
}

function trigger(dataset) {
  return {dataset, closest: () => null};
}

test('沒給 data-lock-eyebrow：小字維持「確認後會鎖定」', async () => {
  const view = mount();
  const answer = view.api.fromElement(trigger({lockConfirm: '確認領牌完成'}));
  assert.equal(view.eyebrow(), '確認後會鎖定');
  view.cancel();
  assert.equal(await answer, false);
});

test('fromElement 讀按鈕的 data-lock-eyebrow', async () => {
  const view = mount();
  const answer = view.api.fromElement(trigger({lockConfirm: '確認過戶完成', lockEyebrow: '確認後列入報表'}));
  assert.equal(view.eyebrow(), '確認後列入報表');
  view.cancel();
  assert.equal(await answer, false);
});

test('同一張確認卡重複使用：換過小字之後，沒給屬性的確認又回到預設', async () => {
  const view = mount();
  const first = view.api.fromElement(trigger({lockConfirm: '確認過戶完成', lockEyebrow: '確認後列入報表'}));
  view.cancel();
  await first;
  const second = view.api.fromElement(trigger({lockConfirm: '確認訂金'}));
  assert.equal(view.eyebrow(), '確認後會鎖定');
  view.cancel();
  assert.equal(await second, false);
});

test('ask() 直接呼叫也可帶 eyebrow，不帶就是預設', async () => {
  const view = mount();
  const custom = view.api.ask({title: '確認', eyebrow: '確認後列入報表'});
  assert.equal(view.eyebrow(), '確認後列入報表');
  view.cancel();
  await custom;
  const plain = view.api.ask({title: '確認'});
  assert.equal(view.eyebrow(), '確認後會鎖定');
  view.cancel();
  await plain;
});
