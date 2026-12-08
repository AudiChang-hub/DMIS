// T-472：存檔、上傳、背景請求失敗的共用白話提示（沿用 T-461 分流）。
const test = require('node:test');
const assert = require('node:assert/strict');
const failure = require('../../static/js/request-failure.js');

const RID = '7F3A2C9D1B0E';
const response = (status, requestId = '') => ({status, headers: {get: name => (name === 'X-Request-ID' ? requestId || null : null)}});

test('分流：有查修編號的 5xx 是程式錯誤，沒有編號的 502／503／504 是系統更新中', () => {
  assert.equal(failure.kind({status: 500, requestId: RID}), 'bug');
  assert.equal(failure.kind({status: 502, requestId: RID}), 'bug');
  assert.equal(failure.kind({status: 500}), 'bug');
  [502, 503, 504].forEach(status => assert.equal(failure.kind({status}), 'unavailable', String(status)));
  assert.equal(failure.kind({status: 0}), 'offline');
  assert.equal(failure.kind({status: 403}), 'auth');
  assert.equal(failure.kind({status: 413}), 'too_large');
  assert.equal(failure.kind({status: 400}), 'other');
  assert.equal(failure.kind({status: 409}), 'other');
});

test('分流：fetch 被拒（TypeError）或帶 network 旗標是斷線，逾時另外算，自己丟的錯誤不算', () => {
  assert.equal(failure.kind({error: new TypeError('Failed to fetch')}), 'offline');
  assert.equal(failure.kind({error: Object.assign(new Error('網路連線中斷'), {network: true})}), 'offline');
  assert.equal(failure.kind({error: {name: 'AbortError'}}), 'timeout');
  assert.equal(failure.kind({error: new Error('請修正標示的欄位。')}), 'other');
});

test('程式錯誤：說明重試或等待都不會好，附查修編號與時間；沒有編號就不附', () => {
  assert.equal(
    failure.bugText({what: '這一區的修改沒有存進去', keep: true, note: '這一區改了什麼', requestId: RID, time: '14:32'}),
    '系統出錯，這一區的修改沒有存進去；重試或等待都不會好。畫面上的輸入仍保留，請先記下這一區改了什麼，再通知管理員，並告知查修編號 7F3A2C9D1B0E（14:32）。');
  assert.equal(
    failure.bugText({what: '檔案沒有上傳成功', again: '重新上傳或等待都不會好', requestId: RID, time: '09:05'}),
    '系統出錯，檔案沒有上傳成功；重新上傳或等待都不會好。請通知管理員，並告知查修編號 7F3A2C9D1B0E（09:05）。');
  assert.equal(failure.bugText({what: '草稿沒有存進去'}), '系統出錯，草稿沒有存進去；重試或等待都不會好。請通知管理員。');
  // 沒給時間就用現在的時:分
  assert.match(failure.bugText({what: '草稿沒有存進去', requestId: RID}), /查修編號 7F3A2C9D1B0E（\d{2}:\d{2}）。$/);
});

test('系統更新中：自動存檔的地方說會每 15 秒補存，手動送出的地方請店員等一下再送', () => {
  assert.equal(failure.unavailableText({what: '這一區還沒存', auto: true}),
    '系統正在更新或暫時連不上，這一區還沒存。會每 15 秒自動再試，請先不要關閉或重新整理頁面。');
  assert.equal(failure.unavailableText({what: '這次的修改還沒存', next: '輸入都還在，請等 1 分鐘再送出一次'}),
    '系統正在更新或暫時連不上，這次的修改還沒存。輸入都還在，請等 1 分鐘再送出一次；一直不行再通知管理員。');
  assert.equal(failure.unavailableText({what: '使用狀態沒有更新'}),
    '系統正在更新或暫時連不上，使用狀態沒有更新。請等 1 分鐘再試一次；一直不行再通知管理員。');
  assert.equal(failure.RETRY_SECONDS, 15);
});

test('斷線：自動存檔的地方說會補存，其他地方請店員確認網路', () => {
  assert.equal(failure.offlineText({what: '草稿還沒存', auto: true}),
    '網路中斷，草稿還沒存。恢復連線後會自動補存，請先不要關閉或重新整理頁面。');
  assert.equal(failure.offlineText({what: '位置沒有改'}), '網路中斷，位置沒有改。請確認網路後再試一次。');
});

test('一般背景請求：只有程式錯誤、系統更新中、斷線會換成白話，其他狀態交回各處自己的訊息', () => {
  assert.equal(failure.fromResponse(response(500, RID), {what: '使用狀態沒有更新', time: '14:32'}),
    '系統出錯，使用狀態沒有更新；再試也不會好。請通知管理員，並告知查修編號 7F3A2C9D1B0E（14:32）。');
  assert.equal(failure.fromResponse(response(503), {what: '使用狀態沒有更新'}),
    '系統正在更新或暫時連不上，使用狀態沒有更新。請等 1 分鐘再試一次；一直不行再通知管理員。');
  assert.equal(failure.fromResponse(response(400), {what: '使用狀態沒有更新'}), '');
  assert.equal(failure.fromResponse(response(403), {what: '使用狀態沒有更新'}), '');
  assert.equal(failure.fromError(new TypeError('Failed to fetch'), {what: '位置沒有改'}), '網路中斷，位置沒有改。請確認網路後再試一次。');
  assert.equal(failure.fromError({name: 'AbortError'}, {what: '位置沒有改'}), '');
  assert.equal(failure.fromError(new Error('伺服器寫好的原因'), {what: '位置沒有改'}), '');
});

test('查修編號可從 fetch 回應、上傳回應或 XMLHttpRequest 取得', () => {
  assert.equal(failure.requestIdOf(response(500, RID)), RID);
  assert.equal(failure.requestIdOf({getResponseHeader: name => (name === 'X-Request-ID' ? RID : null)}), RID);
  assert.equal(failure.requestIdOf({status: 502, headers: {get: () => null}}), '');
  assert.equal(failure.requestIdOf(null), '');
});

test('回應不是 JSON（500 錯誤頁）時回空物件，不讓英文解析錯誤上畫面', async () => {
  assert.deepEqual(await failure.readJson({json: () => Promise.reject(new SyntaxError("Unexpected token '<'"))}), {});
  assert.deepEqual(await failure.readJson({json: () => { throw new SyntaxError('bad'); }}), {});
  assert.deepEqual(await failure.readJson({json: async () => ({ok: true, id: 3})}), {ok: true, id: 3});
  assert.deepEqual(await failure.readJson({json: async () => null}), {});
});

test('所有提示都是中文，沒有英文技術訊息', () => {
  const texts = [
    failure.bugText({what: '草稿沒有存進去', keep: true, note: '剛才填了什麼'}),
    failure.unavailableText({what: '草稿還沒存', auto: true}),
    failure.offlineText({what: '草稿還沒存', auto: true}),
  ];
  texts.forEach(text => assert.doesNotMatch(text, /[A-Za-z]/, text));
});
