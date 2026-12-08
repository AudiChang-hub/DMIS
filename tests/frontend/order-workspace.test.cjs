const test = require('node:test');
const assert = require('node:assert/strict');
const {canonical, decision} = require('../../static/js/order-workspace.js');
test('金額正規化避免 0、空白與小數位造成假衝突', () => {
  assert.equal(canonical({type:'number'}, '0.0000'), canonical({type:'number'}, ''));
  assert.equal(canonical({type:'number'}, '800.00'), 800);
});
test('布林欄位與空值正規化', () => {
  assert.equal(canonical({type:'checkbox'}, true), true);
  assert.equal(canonical({type:'checkbox'}, false), false);
  assert.equal(canonical({type:'text'}, null), '');
});
test('跨頁籤三方合併：乾淨欄位更新、未儲存輸入保留、重疊衝突不覆寫', () => {
  assert.equal(decision(100, 100, 200), 'update');
  assert.equal(decision(100, 150, 100), 'keep');
  assert.equal(decision(100, 150, 150), 'keep');
  assert.equal(decision(100, 150, 200), 'conflict');
});
test('同名勾選組合併比對：部分勾選不會永遠判定未儲存，改勾才算修改', () => {
  const {snapshot} = require('../../static/js/order-workspace.js');
  const box = (checked) => ({name: 'subsidy_programs', type: 'checkbox', checked});
  const before = snapshot([box(true), box(false)]);
  assert.equal(before.get('subsidy_programs'), snapshot([box(true), box(false)]).get('subsidy_programs'));
  assert.notEqual(before.get('subsidy_programs'), snapshot([box(false), box(false)]).get('subsidy_programs'));
});
test('radio 只看選中的選項', () => {
  const {snapshot} = require('../../static/js/order-workspace.js');
  const radio = (value, checked) => ({name: 'plate', type: 'radio', value, checked});
  assert.equal(snapshot([radio('a', true), radio('b', false)]).get('plate'), snapshot([radio('a', true), radio('b', false)]).get('plate'));
  assert.notEqual(snapshot([radio('a', true), radio('b', false)]).get('plate'), snapshot([radio('a', false), radio('b', true)]).get('plate'));
});
test('儲存後重編明細：應收設定列一起編號、儲存中新增的列保留在最後、只移除送出時已刪除的列', () => {
  const {rowPlan} = require('../../static/js/order-workspace.js');
  const deposit = {name:'訂金', saved:true}, added = {name:'新增尾款', saved:true};
  const expectation = {name:'應收設定尾款', saved:true}, typing = {name:'儲存中新增', saved:false};
  const removed = {name:'已刪除', saved:true, deletedWhenSent:true};
  const plan = rowPlan([deposit, added, typing, removed, expectation]);
  assert.deepEqual(plan.order.map(row => row.name), ['訂金', '新增尾款', '應收設定尾款', '儲存中新增']);
  assert.deepEqual(plan.removed, [removed]);
  assert.equal(plan.initial, 3);
});
test('原地更新後取新頁面現值：略過管理欄位、檔案、密碼與版本號，明細列 id 不同整列略過（T-92）', () => {
  const {remoteValues} = require('../../static/js/order-workspace.js');
  const field = (name, value, type = 'text', checked = false) => ({name, value, type, checked});
  const fresh = [
    field('csrfmiddlewaretoken', 'x', 'hidden'), field('_order_revision', '9', 'hidden'), field('_section', 'fulfillment', 'hidden'),
    field('payments-TOTAL_FORMS', '2', 'hidden'), field('payments-INITIAL_FORMS', '2', 'hidden'),
    field('operations-promotion_subsidy', '1500'), field('operations-vehicle_control_confirmed', 'on', 'checkbox', true),
    field('operations-proof', '', 'file'), field('operations-vehicle_control_password', '', 'password'),
    field('payments-0-id', '11', 'hidden'), field('payments-0-received_amount', '2100'),
    field('payments-1-id', '13', 'hidden'), field('payments-1-received_amount', '500'),
    field('plate', 'a', 'radio', false), field('plate', 'b', 'radio', true),
  ];
  const own = name => ({'payments-0-id': '11', 'payments-1-id': '12'})[name];
  assert.deepEqual(remoteValues(fresh, own), {
    'operations-promotion_subsidy': '1500',
    'operations-vehicle_control_confirmed': true,
    'payments-0-id': '11',
    'payments-0-received_amount': '2100',
    plate: 'b',
  });
});
test('原地更新後依 id、儲存種類、網址與營運區段認同一張表單（T-92）', () => {
  const {identity} = require('../../static/js/order-workspace.js');
  const form = (id, kind, action, section) => ({
    id, dataset: {workspaceSave: kind}, getAttribute: () => action,
    querySelector: () => (section ? {value: section} : null),
  });
  assert.equal(identity(form('', 'operations', '/orders/1/operations/', 'fulfillment')),
    identity(form('', 'operations', '/orders/1/operations/', 'fulfillment')));
  assert.notEqual(identity(form('', 'operations', '/orders/1/operations/', 'fulfillment')),
    identity(form('', 'operations', '/orders/1/operations/', '')));
  assert.notEqual(identity(form('ops-subsidy-form', 'operations', '/orders/1/operations/', 'subsidy')),
    identity(form('ops-old-vehicle-form', 'operations', '/orders/1/operations/', 'old_vehicle')));
});
test('儲存失敗分類：斷線、逾時、我方說明與其他錯誤分開，不露出瀏覽器英文訊息（UAT U-08）', () => {
  const {failureKind} = require('../../static/js/order-workspace.js');
  const offline = Object.assign(new TypeError('Failed to fetch'), {network: true});
  assert.equal(failureKind(offline), 'network');
  assert.equal(failureKind(new TypeError('Failed to fetch'), false), 'network');
  assert.equal(failureKind(Object.assign(new Error('x'), {name: 'AbortError'})), 'timeout');
  assert.equal(failureKind(Object.assign(new Error('登入狀態可能已變更'), {known: true})), 'known');
  // 程式本身的錯誤（例如畫面更新失敗）不可誤判為斷線，也不顯示英文原文。
  assert.equal(failureKind(new TypeError("Cannot read properties of null (reading 'value')")), 'other');
});
test('斷線提示列出還沒存的欄位，沒有標籤時改說這一區（UAT U-08）', () => {
  const {listFields, offlineText} = require('../../static/js/order-workspace.js');
  assert.equal(listFields(['車主電話', '地址']), '「車主電話」、「地址」');
  assert.equal(listFields([]), '這一區的修改');
  const text = offlineText(['車主電話']);
  assert.match(text, /^網路中斷，「車主電話」還沒存。恢復連線後會自動補存/);
  assert.doesNotMatch(text, /[A-Za-z]/);
});
test('500 程式錯誤：說明重試或等待都不會好，附查修編號與時間，不再叫人稍候一分鐘（T-461）', () => {
  const {serverFailureText, serverFailure, failureKind} = require('../../static/js/order-workspace.js');
  const text = serverFailureText(500, '7F3A2C9D1B0E', '14:32');
  assert.equal(text, '系統出錯，這一區的修改沒有存進去；重試或等待都不會好。畫面上的輸入仍保留，請先記下這一區改了什麼，再通知管理員，並告知查修編號 7F3A2C9D1B0E（14:32）。');
  assert.doesNotMatch(text, /稍候一分鐘/);
  const error = serverFailure(500, '7F3A2C9D1B0E', '14:32');
  assert.equal(failureKind(error), 'known');
  assert.equal(error.message, text);
});
test('502／503／504 沒有查修編號：當成暫時連不上，分類為 network 走自動補存（T-461）', () => {
  const {serverFailure, failureKind, unavailableText} = require('../../static/js/order-workspace.js');
  [502, 503, 504].forEach(status => {
    const error = serverFailure(status, null, '14:32');
    assert.equal(failureKind(error), 'network', String(status));
    assert.equal(error.transient, true, String(status));
  });
  // 有查修編號代表程式有回應（程式錯誤），不當成暫時性問題。
  assert.equal(failureKind(serverFailure(502, '7F3A2C9D1B0E', '14:32')), 'known');
  assert.equal(unavailableText, '系統正在更新或暫時連不上，這一區還沒存。會每 15 秒自動再試，請先不要關閉或重新整理頁面。');
});
test('進頁分頁：隱藏或空白的即時錯誤欄不算表單錯誤（T-129，否則都被拉回訂車與配件）', () => {
  const {shownError} = require('../../static/js/order-workspace.js');
  const node = (props) => ({hidden: false, textContent: '', getAttribute: () => null, ...props});
  assert.equal(shownError([node({hidden: true, textContent: ''})]), null);
  assert.equal(shownError([node({hidden: false, textContent: '  '})]), null);
  assert.equal(shownError([node({hidden: true, textContent: '身分證字號格式不對'})]), null);
  const real = node({textContent: '此欄位為必填'});
  assert.equal(shownError([node({hidden: true}), real]), real);
  const invalid = node({getAttribute: (name) => (name === 'aria-invalid' ? 'true' : null)});
  assert.equal(shownError([invalid]), invalid);
});
