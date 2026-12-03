/* T-399 A-08（使用者 2026-12-03）：取消待退款結算，填沒收金額時即時顯示應退金額，送出前的確認視窗列出金額。
 *
 * 應退＝已確認實收（伺服器放在沒收金額欄的 data-refund-received）－沒收金額，只做同一個減法；送出時伺服器照舊驗證、照舊計算
 * （RefundCompletionForm），畫面上的數字只是預覽。確認視窗沿用 lock-confirm.js（按鈕的 data-lock-confirm），
 * 值放在表單內的 <dl data-lock-values>，由這支依畫面上的值換新；共用的 lock-confirm.js 不改。
 */
(() => {
  const FORM = '[data-refund-form]';
  const amount = value => Math.round(value).toLocaleString('zh-TW');

  function setRows(list, rows) {
    list.replaceChildren(...rows.map(row => {
      const item = document.createElement('div');
      if (row.missing) item.setAttribute('data-missing', '');
      const term = document.createElement('dt'); term.textContent = row.label;
      const value = document.createElement('dd'); value.textContent = row.value;
      item.append(term, value);
      return item;
    }));
  }

  function update(form) {
    const forfeitField = form.querySelector('[data-refund-received]');
    const preview = form.querySelector('[data-refund-preview]');
    const values = form.querySelector('[data-refund-confirm-values]');
    if (!forfeitField || !preview || !values) return;
    const received = Number(forfeitField.dataset.refundReceived) || 0;
    const raw = forfeitField.value.trim().replace(/,/g, '');
    const forfeited = raw === '' ? null : Number(raw);
    const valid = forfeited !== null && Number.isFinite(forfeited) && forfeited >= 0;
    const over = valid && forfeited > received;
    const refund = valid && !over ? received - forfeited : null;

    preview.classList.toggle('is-error', over);
    if (!valid) {
      preview.hidden = true;
      preview.replaceChildren();
    } else if (over) {
      preview.hidden = false;
      preview.textContent = `沒收金額不可超過已收 ${amount(received)} 元。`;
    } else {
      preview.hidden = false;
      const label = document.createElement('span'); label.textContent = '應退';
      const total = document.createElement('strong'); total.textContent = `$${amount(refund)}`;
      const formula = document.createElement('small');
      formula.textContent = `＝已確認實收 $${amount(received)}－沒收 $${amount(forfeited)}`;
      preview.replaceChildren(label, total, formula);
    }

    const method = form.elements.namedItem('method');
    const methodText = method && method.value ? method.selectedOptions[0].textContent.trim() : '';
    const completed = form.elements.namedItem('completed_on');
    const completedText = completed && completed.value ? completed.value.replaceAll('-', '/') : '';
    setRows(values, [
      {label: '已確認實收', value: `${amount(received)} 元`},
      {label: '沒收金額', value: valid ? `${amount(forfeited)} 元` : '', missing: !valid},
      {label: '應退金額', value: refund === null ? '' : `${amount(refund)} 元`},
      // 有應退金額才要退款方式（同伺服器 RefundCompletionForm.clean）。
      {label: '退款方式', value: methodText || (refund === 0 ? '不需退款' : ''), missing: refund > 0 && !methodText},
      {label: '退款完成日期', value: completedText, missing: !completedText},
    ]);
  }

  const refresh = () => document.querySelectorAll(FORM).forEach(update);
  document.addEventListener('input', event => { const form = event.target.closest?.(FORM); if (form) update(form); });
  document.addEventListener('change', event => { const form = event.target.closest?.(FORM); if (form) update(form); });
  // 送出失敗時表單會原地換成伺服器版（inplace-regions.js），換完重算一次。
  document.addEventListener('inplace:updated', refresh);
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', refresh); else refresh();
})();
