// 配件區「儲存配件」鍵（T-468，使用者 2026-12-08 選方案 A）：平板觸控鍵盤很少離開欄位，打字後要等自動存才更新應收；
// 按這顆鍵立刻存。鍵上的文字就是所屬表單的存檔狀態；正在送或已排隊時不重複送出。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {saveNowState, saveNowAction} = require('../../static/js/order-workspace.js');

const base = {failed: false, sending: false, dirty: false, savedAt: '', confirmed: false};

test('四種狀態：有修改＝儲存配件、送出中＝儲存中…、存好＝已儲存 HH:MM、失敗＝重試儲存', () => {
  assert.deepEqual(saveNowState({...base, dirty: true}), {state: 'dirty', text: '儲存配件'});
  assert.deepEqual(saveNowState({...base, sending: true, dirty: true}), {state: 'saving', text: '儲存中…'});
  assert.deepEqual(saveNowState({...base, savedAt: '14:32'}), {state: 'saved', text: '已儲存 14:32'});
  assert.deepEqual(saveNowState({...base, failed: true, dirty: true}), {state: 'error', text: '重試儲存'});
});

test('還沒動過就是「儲存配件」（次要樣式）；按過但沒有修改顯示「已儲存」、不帶時間', () => {
  assert.deepEqual(saveNowState(base), {state: 'idle', text: '儲存配件'});
  assert.deepEqual(saveNowState({...base, confirmed: true}), {state: 'saved', text: '已儲存'});
});

test('狀態優先順序：送出中 > 失敗 > 有修改 > 已儲存（按「重試儲存」後先顯示儲存中…）', () => {
  assert.equal(saveNowState({...base, failed: true, sending: true, dirty: true, savedAt: '14:32'}).state, 'saving');
  assert.equal(saveNowState({...base, failed: true, dirty: true, savedAt: '14:32'}).state, 'error');
  assert.equal(saveNowState({...base, sending: true, dirty: true, savedAt: '14:32'}).state, 'saving');
  // 存好之後又改：回到「儲存配件」，不會一直停在舊的已儲存時間。
  assert.equal(saveNowState({...base, dirty: true, savedAt: '14:32'}).state, 'dirty');
});

test('按下時：正在送或已排隊就不再送，避免和自動存重複送出', () => {
  assert.equal(saveNowAction({sending: true, dirty: true, failed: false}), 'ignore');
  assert.equal(saveNowAction({sending: true, dirty: false, failed: true}), 'ignore');
});

test('按下時：有修改或上次失敗就立刻存；沒有修改不送出，只顯示已儲存', () => {
  assert.equal(saveNowAction({sending: false, dirty: true, failed: false}), 'save');
  assert.equal(saveNowAction({sending: false, dirty: false, failed: true}), 'save');
  assert.equal(saveNowAction({sending: false, dirty: false, failed: false}), 'confirm');
});

test('只作用在 [data-workspace-save-now]：點擊走既有的 autosave()（清計時器、同一套驗證、busy 時排隊），不另送 fetch', () => {
  const source = fs.readFileSync(path.join(__dirname, '../../static/js/order-workspace.js'), 'utf8');
  const block = source.split('// ---- 「儲存配件」鍵（T-468）', 2)[1]?.split('// ---- 「儲存配件」鍵結束', 1)[0];
  assert.ok(block, '找不到儲存配件鍵的程式區塊');
  assert.match(block, /closest\?\.\('\[data-workspace-save-now\]'\)/);
  assert.match(block, /autosave\(form\)/);
  assert.doesNotMatch(block, /fetch\(|requestSubmit\(/, '送出一律交給既有的 autosave()，不另開送出路徑');
  // 鍵是 type="button"：不走 submit 的「手動儲存」路徑（全頁 toast），提示方式和自動存一致。
  assert.doesNotMatch(block, /type\s*=\s*['"]submit/);
});
