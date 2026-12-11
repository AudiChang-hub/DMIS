// T-524：自動儲存遇到登入逾時（@login_required 302 → fetch 跟隨到登入頁拿到 200 HTML），
// 紅色提示改說「登入已逾時」並附另開分頁的「重新登入」連結；403、CSRF、404 等其他非 JSON 回應不可誤判為逾時。
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const workspace = require('../../static/js/order-workspace.js');

const LOGIN = '/login/';
const response = props => ({redirected: false, url: 'http://127.0.0.1:8000/orders/7/operations/', status: 200, ...props});

test('被導向登入頁：顯示登入已逾時，請重新登入後再試，輸入仍保留', () => {
  const {saveNonJsonText, loginExpired} = workspace;
  const redirected = response({redirected: true, url: 'http://127.0.0.1:8000/login/?next=/orders/7/operations/'});
  assert.equal(loginExpired(redirected, LOGIN), true);
  assert.equal(saveNonJsonText(redirected, LOGIN), '登入已逾時，請重新登入後再試。您的輸入仍保留。');
});

test('403（權限或 CSRF）、404、一般非 JSON：不顯示逾時提示，維持原本說法', () => {
  const {saveNonJsonText, loginExpired} = workspace;
  const original = '登入狀態或權限可能已變更。您的輸入仍保留，請另開頁面確認後再試。';
  [
    response({status: 403}),
    response({status: 404}),
    response({status: 200}),
    // 被導到登入頁以外的地方（例如訂單頁本身）也不算逾時。
    response({redirected: true, url: 'http://127.0.0.1:8000/orders/7/'}),
    // 網址只是含有 login 字樣、路徑不同，不算。
    response({redirected: true, url: 'http://127.0.0.1:8000/admin/login/?next=/'}),
    // 沒有跟隨轉址（網址剛好是登入頁）不算：只認被導過去的情況。
    response({redirected: false, url: 'http://127.0.0.1:8000/login/'}),
  ].forEach(item => {
    assert.equal(loginExpired(item, LOGIN), false, `${item.status} ${item.url}`);
    assert.equal(saveNonJsonText(item, LOGIN), original, `${item.status} ${item.url}`);
  });
});

test('頁面沒有登入頁網址時不猜，一律維持原本說法', () => {
  const {saveNonJsonText, loginExpired} = workspace;
  const redirected = response({redirected: true, url: 'http://127.0.0.1:8000/login/?next=/orders/7/'});
  assert.equal(loginExpired(redirected, ''), false);
  assert.match(saveNonJsonText(redirected, ''), /^登入狀態或權限可能已變更/);
});

test('重新登入後重試用目前的 CSRF cookie：登入會換新安全碼，舊頁面的安全碼送出會被擋', () => {
  const {csrfCookie} = workspace;
  assert.equal(csrfCookie('sessionid=x; csrftoken=AbC123; theme=dark'), 'AbC123');
  assert.equal(csrfCookie('csrftoken=Zz9'), 'Zz9');
  assert.equal(csrfCookie('xcsrftoken=nope; theme=dark'), '');
  assert.equal(csrfCookie(''), '');
});

test('紅色提示列有「重新登入」連結：網址取自登入路由、另開分頁，本頁不跳走', () => {
  const html = fs.readFileSync(path.join(__dirname, '../../templates/sales/order_detail.html'), 'utf8');
  const bar = html.slice(html.indexOf('data-save-alert '), html.indexOf('</div>\n</div>', html.indexOf('data-save-alert ')));
  const link = bar.match(/<a [^>]*data-save-login[^>]*>/);
  assert.ok(link, '提示列要有 data-save-login 連結');
  assert.match(link[0], /href="\{% url 'login' %\}"/);
  assert.match(link[0], /target="_blank"/);
  assert.match(link[0], /rel="noopener"/);
  assert.match(link[0], /\shidden[\s>]/);
});
