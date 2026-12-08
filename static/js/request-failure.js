/* 存檔、上傳、背景請求失敗時的白話提示（T-472，沿用 T-461 的分流），全站共用同一套文字。
 *
 * 分流依據：Django 的每個回應都帶 X-Request-ID（config/middleware.py），所以
 * - 5xx 有查修編號＝程式有回應但出錯，重試或等待都不會好 → 請店員通知管理員並附編號與時間；
 * - 502／503／504 沒有查修編號＝nginx／Cloudflare 暫時連不到程式（更新、重啟、通道斷線）→ 等一下再試，
 *   自動存檔的地方（訂單頁、新增訂單草稿）每 15 秒自動補存，手動送出的地方只提示、不自動重送；
 * - fetch 被拒（TypeError）或 XHR 狀態 0＝網路中斷。
 * 其他狀態（400、403、409…）由各處沿用自己的訊息，這裡回空字串。
 */
(() => {
  const RETRY_SECONDS = 15;
  const TRANSIENT = [502, 503, 504];

  const clock = (date = new Date()) => date.toLocaleTimeString('zh-TW', {hour: '2-digit', minute: '2-digit', hour12: false});

  // fetch 的 Response、dmisBusy.upload 的回應物件、XMLHttpRequest 都可以傳進來。
  const requestIdOf = response => (response?.headers?.get?.('X-Request-ID')
    || response?.getResponseHeader?.('X-Request-ID') || '');

  const kind = ({status = null, requestId = '', error = null} = {}) => {
    if (error?.name === 'AbortError') return 'timeout';
    if (error) return error instanceof TypeError || error.network ? 'offline' : 'other';
    if (status === 0) return 'offline';
    if (status >= 500) return !requestId && TRANSIENT.includes(status) ? 'unavailable' : 'bug';
    if (status === 403) return 'auth';
    if (status === 413) return 'too_large';
    return 'other';
  };

  // 回應不是 JSON（例如 500 錯誤頁的 HTML）時回空物件，不讓瀏覽器的英文解析錯誤跑到畫面上。
  const readJson = response => Promise.resolve()
    .then(() => response.json())
    .then(value => value ?? {})
    .catch(() => ({}));

  // what：「草稿沒有存進去」這類主詞＋結果；keep：畫面輸入是否還在；note：請店員先記下什麼。
  const bugText = ({what, again = '重試或等待都不會好', keep = false, note = '', requestId = '', time = ''}) =>
    `系統出錯，${what}；${again}。${keep ? '畫面上的輸入仍保留，' : ''}請${note ? `先記下${note}，再` : ''}通知管理員`
    + (requestId ? `，並告知查修編號 ${requestId}（${time || clock()}）。` : '。');

  // auto：這一處會自動補存；否則提示店員等一下再自己送一次（next 可換成這一處的動作）。
  const unavailableText = ({what, auto = false, next = '請等 1 分鐘再試一次'}) => auto
    ? `系統正在更新或暫時連不上，${what}。會每 ${RETRY_SECONDS} 秒自動再試，請先不要關閉或重新整理頁面。`
    : `系統正在更新或暫時連不上，${what}。${next}；一直不行再通知管理員。`;

  const offlineText = ({what, auto = false}) => auto
    ? `網路中斷，${what}。恢復連線後會自動補存，請先不要關閉或重新整理頁面。`
    : `網路中斷，${what}。請確認網路後再試一次。`;

  // 一般背景請求（快速切換、單一按鈕）用：程式錯誤或系統更新中才回文字，其他回空字串讓各處用自己的訊息。
  const fromResponse = (response, {what, again = '再試也不會好', next, time = ''} = {}) => {
    const requestId = requestIdOf(response);
    const found = kind({status: response?.status, requestId});
    if (found === 'bug') return bugText({what, again, requestId, time});
    if (found === 'unavailable') return unavailableText({what, next});
    return '';
  };

  const fromError = (error, {what} = {}) => kind({error}) === 'offline' ? offlineText({what}) : '';

  const api = {RETRY_SECONDS, clock, requestIdOf, kind, readJson, bugText, unavailableText, offlineText, fromResponse, fromError};
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (typeof window !== 'undefined') window.dmisFailure = api;
})();
