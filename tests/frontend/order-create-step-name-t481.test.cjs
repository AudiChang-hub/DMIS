// T-481 Q3：建立訂單頁「領牌日期另行記錄」跟著交易類型切換，選中古車交易時寫「過戶日期另行記錄」。
// 模板用既有的 data-conditional="new-vehicle"／"used-vehicle"，由 order-form.js 的 syncUsedVehicleFields 切換；
// 伺服器依 form.used_vehicle_selected 輸出初始狀態（Django 測試 test_used_residuals_t481 另外驗證）。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const template = fs.readFileSync(path.join(__dirname, '../../templates/sales/_order_form_content.html'), 'utf8');
const script = fs.readFileSync(path.join(__dirname, '../../static/js/order-form.js'), 'utf8');

function establishedNote() {
  const match = template.match(/<p class="muted form-heading__established">([\s\S]*?)<\/p>/);
  assert.ok(match, '建立訂單頁的成立日期說明還在');
  return match[1];
}

// 依伺服器的初始狀態把模板片段變成假元素；hidden 屬性對應 element.hidden。
function elementsFor(note, usedSelected) {
  const spans = [...note.matchAll(/<span data-conditional="([a-z-]+)"([^>]*)>([^<]*)<\/span>/g)];
  return spans.map(([, conditional, attrs, text]) => {
    const hiddenWhenUsed = /\{% if form\.used_vehicle_selected %\} hidden\{% endif %\}/.test(attrs);
    const hiddenWhenNew = /\{% if not form\.used_vehicle_selected %\} hidden\{% endif %\}/.test(attrs);
    return {dataset: {conditional}, text, hidden: usedSelected ? hiddenWhenUsed : hiddenWhenNew};
  });
}

function visibleText(note, elements) {
  let i = 0;
  return note
    .replace(/<span data-conditional="[a-z-]+"[^>]*>[^<]*<\/span>/g, () => {
      const el = elements[i++];
      return el.hidden ? '' : el.text;
    });
}

// 從 order-form.js 取出 showConditional 本體，在假 document 上執行。
function loadShowConditional(elements) {
  const source = script.match(/function showConditional\(name, show\) \{[\s\S]*?\n  \}/);
  assert.ok(source, 'order-form.js 仍有 showConditional');
  const document = {
    querySelectorAll(selector) {
      const name = selector.match(/\[data-conditional="([a-z-]+)"\]/)[1];
      return elements.filter(el => el.dataset.conditional === name);
    },
  };
  return new Function('document', `${source[0]}; return showConditional;`)(document);
}

function switchTo(elements, used) {
  const showConditional = loadShowConditional(elements);
  // syncUsedVehicleFields 的前兩行：showConditional("used-vehicle", used); showConditional("new-vehicle", !used);
  showConditional('used-vehicle', used);
  showConditional('new-vehicle', !used);
}

test('伺服器初始：新車寫領牌、中古車（例如驗證失敗重新顯示）寫過戶', () => {
  const note = establishedNote();
  assert.equal(visibleText(note, elementsFor(note, false)), '訂單成立日期：首次儲存成立當日；領牌日期另行記錄。');
  assert.equal(visibleText(note, elementsFor(note, true)), '訂單成立日期：首次儲存成立當日；過戶日期另行記錄。');
});

test('切換交易類型：選中古車改過戶，切回新車恢復原文', () => {
  const note = establishedNote();
  const elements = elementsFor(note, false);
  switchTo(elements, true);
  assert.equal(visibleText(note, elements), '訂單成立日期：首次儲存成立當日；過戶日期另行記錄。');
  switchTo(elements, false);
  assert.equal(visibleText(note, elements), '訂單成立日期：首次儲存成立當日；領牌日期另行記錄。');
});

test('order-form.js：交易類型改變會重跑 syncUsedVehicleFields，裡面切換 used-vehicle／new-vehicle', () => {
  const sync = script.match(/function syncUsedVehicleFields\(\) \{[\s\S]*?\n  \}/);
  assert.ok(sync);
  assert.match(sync[0], /showConditional\("used-vehicle", used\)/);
  assert.match(sync[0], /showConditional\("new-vehicle", !used\)/);
  assert.match(script, /const isUsedVehicle = \(\) => transactionType\?\.value === "used";/);
  const listener = script.match(/transactionType\?\.addEventListener\("change", \(\) => \{[\s\S]*?\n  \}\);/);
  assert.ok(listener);
  assert.match(listener[0], /refresh\(\);/);
  const refresh = script.match(/syncUsedVehicleFields\(\);\s+showConditional\("installment"/);
  assert.ok(refresh, 'refresh 仍會呼叫 syncUsedVehicleFields');
});
