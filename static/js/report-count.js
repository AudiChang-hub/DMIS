/* T-311 台數統計（#13 #14，count_overview）：點車行名稱就在表格裡展開該車行的訂單，不用捲到下面的全部明細再找。
   展開內容由原本的 report_detail（同一個網址、同一個 group，加 view=count）提供，欄位沿用明細的口徑；
   金額欄的 0 顯示成淡灰「—」。Ctrl／⌘／中鍵點名稱仍照原連結開新頁。 */
function initReportCountExpand(root) {
  root.querySelectorAll('.report-reader-main[data-reader-layout="count_overview"] .report-summary-table').forEach(table => {
    if (table.dataset.countExpandReady) return;
    table.dataset.countExpandReady = 'true';
    const doc = table.ownerDocument;
    const columns = table.tHead ? table.tHead.rows[0].cells.length : 1;
    [...table.tBodies[0].rows, ...(table.tFoot ? table.tFoot.rows : [])].forEach(row => {
      row.querySelectorAll('td.is-zero').forEach(cell => {
        if (cell.querySelector('.report-count-cell')) return; // 台數欄有長條，保留數字
        cell.setAttribute('aria-label', '0'); cell.textContent = '—';
      });
    });
    [...table.tBodies[0].rows].forEach((row, position) => {
      const link = row.querySelector('th [data-report-drill]');
      if (!link) return;
      const name = link.textContent.trim();
      const panelId = `report-count-orders-${position}`;
      link.removeAttribute('data-report-drill');
      link.classList.add('report-count-toggle');
      link.setAttribute('role', 'button');
      link.setAttribute('aria-expanded', 'false');
      link.setAttribute('aria-controls', panelId);
      link.setAttribute('aria-label', `展開 ${name} 的訂單`);
      let detail = null;
      link.addEventListener('click', event => {
        if (event.ctrlKey || event.metaKey || event.shiftKey || event.button === 1) return;
        event.preventDefault();
        const open = link.getAttribute('aria-expanded') !== 'true';
        link.setAttribute('aria-expanded', String(open));
        row.classList.toggle('is-expanded', open);
        if (detail) { detail.hidden = !open; return; }
        detail = doc.createElement('tr'); detail.className = 'report-count-detail'; detail.id = panelId;
        const cell = doc.createElement('td'); cell.colSpan = columns;
        const status = doc.createElement('p'); status.className = 'report-count-detail__status'; status.setAttribute('role', 'status'); status.textContent = '正在載入訂單…';
        cell.append(status); detail.append(cell); row.after(detail);
        const url = new URL(link.href, location.href);
        url.searchParams.set('inline', '1'); url.searchParams.set('view', 'count'); url.searchParams.set('label', name);
        fetch(url, {credentials: 'same-origin', headers: {'X-Requested-With': 'XMLHttpRequest'}})
          .then(response => { if (!response.ok) throw new Error(String(response.status)); return response.text(); })
          .then(html => {
            const content = new DOMParser().parseFromString(html, 'text/html').querySelector('[data-count-orders]');
            if (!content) throw new Error('empty');
            cell.replaceChildren(doc.importNode(content, true));
          })
          .catch(() => {
            status.textContent = '訂單載入失敗。';
            const retry = doc.createElement('a'); retry.href = link.href; retry.textContent = '改看完整明細 →'; status.append(' ', retry);
          });
      });
    });
  });
}

/* T-311 共用基礎：閱讀版型的明細預設只顯示常用欄，「顯示其他 N 欄」切換其餘欄位。
   狀態記在 .report-reader-main（明細原地換新後仍維持），按鈕文字由 CSS 依狀態切換。 */
if (typeof document !== 'undefined') document.addEventListener('click', event => {
  const button = event.target.closest('[data-record-extra-toggle]');
  if (!button) return;
  const reader = button.closest('.report-reader-main');
  if (!reader) return;
  const show = !reader.hasAttribute('data-show-record-extra');
  reader.toggleAttribute('data-show-record-extra', show);
  reader.querySelectorAll('[data-record-extra-toggle]').forEach(item => item.setAttribute('aria-pressed', String(show)));
});

/* T-418 G：內建報表頁的來源訂單明細凍結前幾欄（CSS 在 reporting.css「T-418 G」）。第 2 欄起的 left＝前面凍結欄的實際寬度累加，
   寫在外層捲動框（.report-table-wrap[data-record-freeze]）的 --record-freeze-N，凍結欄繼承。欄寬會因字型載入、視窗縮放、打開收合的明細或「顯示其他欄」改變，用 ResizeObserver 重算。
   明細在排序、換頁、連動篩選時會整塊原地換新（report-interactions.js），這裡自己用 MutationObserver 找新表格，不改那支檔。 */
function reportRecordFreezeOffsets(widths) {
  const offsets = [];
  widths.reduce((left, width) => { offsets.push(left); return left + width; }, 0);
  return offsets;
}

function initReportRecordFreeze(wrap) {
  if (wrap.dataset.recordFreezeReady) return;
  wrap.dataset.recordFreezeReady = 'true';
  const heads = [...wrap.querySelectorAll('thead [data-record-frozen]')];
  const update = () => {
    reportRecordFreezeOffsets(heads.map(cell => cell.getBoundingClientRect().width)).forEach((left, index) => {
      if (index) wrap.style.setProperty(`--record-freeze-${index}`, `${Math.round(left * 100) / 100}px`);
    });
  };
  update();
  if (typeof ResizeObserver === 'function') {
    const observer = new ResizeObserver(update);
    heads.forEach(cell => observer.observe(cell));
  }
}

function scanReportRecordFreeze(root) {
  root.querySelectorAll('[data-record-freeze]').forEach(wrap => {
    if (!wrap.dataset.recordFreezeReady) initReportRecordFreeze(wrap);
  });
}

if (typeof document !== 'undefined' && typeof MutationObserver === 'function') {
  const start = () => {
    scanReportRecordFreeze(document);
    let pending = false;
    new MutationObserver(() => {
      if (pending) return;
      pending = true;
      requestAnimationFrame(() => { pending = false; scanReportRecordFreeze(document); });
    }).observe(document.body, {childList: true, subtree: true});
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start); else start();
}

if (typeof module !== 'undefined' && module.exports) module.exports = {reportRecordFreezeOffsets, initReportRecordFreeze, scanReportRecordFreeze};
