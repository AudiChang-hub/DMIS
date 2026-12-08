// 配件自填名稱打字時不再先跳紅字（T-479，使用者 2026-12-08 選方案 A：等輸入完再檢查）。
// 重現：選「自行填寫名稱」後 250ms 自動存就因名稱必填報錯，打字時名稱欄的 input 停止冒泡，紅字一直收不掉。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const workspace = require('../../static/js/order-workspace.js');

const field = (waiting) => ({hasAttribute: name => waiting && name === 'data-autosave-wait-input'});
const read = file => fs.readFileSync(path.join(__dirname, '../../static/js', file), 'utf8');

test('自動存遇到「等輸入」的空白名稱欄：先不報錯（不記失敗、不顯示紅字）', () => {
  assert.equal(typeof workspace.waitsForInput, 'function');
  assert.equal(workspace.waitsForInput(field(true)), true);
});

test('沒有「等輸入」標記的必填欄位：時機和訊息都不變', () => {
  assert.equal(workspace.waitsForInput(field(false)), false);
  assert.equal(workspace.waitsForInput(null), false);
});

test('自動存檢查到第一個不合格欄位時，只有「等輸入」才先略過', () => {
  const source = read('order-workspace.js');
  const check = source.split('const invalid = fields(form).find(', 2)[1]?.split('form.requestSubmit();', 1)[0] || '';
  assert.match(check, /if \(waitsForInput\(invalid\)\) \{ renderSaveState\(\); return false; \}/);
});

test('按「儲存配件」與離開頁面前的 saveNow() 先結束等輸入再存：名稱空白照常顯示紅字', () => {
  const source = read('order-workspace.js');
  assert.match(source, /endWaiting\(form\);\s*if \(!autosave\(form\)\) resolve\(\);/);
  assert.match(source, /if \(action === 'save'\) endWaiting\(form\);[^\n]*\n\s*if \(action === 'save' && autosave\(form\)\)/);
});

test('名稱欄打字時收起這一欄的紅字：在 root 捕捉階段接（欄位上的 input 會停止冒泡），只認自填名稱欄，不排程存檔', () => {
  const source = read('order-workspace.js');
  const block = source.split('// ---- 自填名稱等輸入（T-479）', 2)[1]?.split('// ---- 自填名稱等輸入結束', 1)[0];
  assert.ok(block, '找不到 T-479 區塊');
  assert.match(block, /root\.addEventListener\('input', [\s\S]*?, true\);/);
  assert.match(block, /clearFieldError\(field\)/);
  assert.doesNotMatch(block, /schedule\(|autosave\(|requestSubmit\(/, '打一半不存（T-138）');
});

test('只有訂單頁加「等輸入」標記；建單精靈不移游標、不加標記', () => {
  const source = read('order-form.js');
  const block = source.split('// T-479：', 2)[1]?.split('\n    });', 1)[0];
  assert.ok(block, '找不到 order-form.js 的 T-479 段落');
  assert.match(block, /orderForm\.dataset\.workspaceSave/);
  assert.match(block, /autosaveWaitInput/);
});
