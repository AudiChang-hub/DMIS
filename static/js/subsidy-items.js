document.addEventListener("DOMContentLoaded", () => {
  const section = document.querySelector("[data-subsidy-items]");
  if (!section) return;
  const subsidyForm = document.querySelector("[data-subsidy-form]");
  // 「汰舊與舊車資料」卡在補助表單外（T-428，卡裡有文件的上傳、刪除表單），欄位以 form 屬性歸回：一律從 form.elements 找。
  const ownField = name => subsidyForm?.elements.namedItem(name) || null;
  // 「新舊車主不同人」（使用者 2026-10-22 T-84）：不勾＝同一人，舊車主欄位收起並沿用新車主；打勾才展開讓人填舊車主。
  ownField('old_owner_different')?.addEventListener('change', event => {
    const different = event.target.checked;
    document.querySelectorAll('[data-old-owner-field]').forEach(cell => { cell.hidden = !different; });
    document.querySelectorAll('[data-old-owner-same]').forEach(note => { note.hidden = different; });
    // T-447（使用者 2026-12-07）：舊車主存摺列同一人時是「新車主」區的合併列，不同人時搬到「舊車主與舊車」區的反面下面；整頁仍只有這一列。
    const oldBook = document.querySelector('[data-tradein-doc="old_owner_bankbook"]');
    const bookGroup = document.querySelector(`[data-tradein-group-docs="${different ? 'old' : 'new'}"]`);
    if (oldBook && bookGroup && oldBook.parentElement !== bookGroup) {
      bookGroup.insertBefore(oldBook, different ? null : bookGroup.querySelector('[data-tradein-doc="new_owner_bankbook"]'));
    }
    // 銀行帳號（T-428 追加，使用者 2026-12-04 選 B）：不同人時撥款帳戶（新車主）移到新車主存摺旁、小標加「（新車主）」，
    // 舊車主存摺旁換成舊車主銀行與帳號（選填）；同一人時搬回合併的存摺列。整頁仍只有一組，打到一半的值跟著走。
    const payout = document.querySelector('[data-tradein-payout]');
    const payoutRow = document.querySelector(`[data-tradein-doc="${different ? 'new' : 'old'}_owner_bankbook"]`);
    if (payout && payoutRow && payout.parentElement !== payoutRow) payoutRow.append(payout);
    payout?.querySelectorAll('[data-payout-owner-suffix]').forEach(suffix => { suffix.hidden = !different; });
    document.querySelectorAll('[data-old-owner-bank]').forEach(block => { block.hidden = !different; });
    for (const [name, value] of [['old_owner_name', subsidyForm.dataset.ownerName], ['old_owner_id_number', subsidyForm.dataset.ownerId]]) {
      const field = ownField(name);
      if (!field) continue;
      // 改成不同人時清掉沿用的新車主資料，避免把新車主當成舊車主送出。
      const next = different ? (field.value === (value || '') ? '' : field.value) : (value || '');
      if (field.value !== next) { field.value = next; field.dispatchEvent(new Event('input', {bubbles: true})); }
    }
    if (different) ownField('old_owner_name')?.focus({preventScroll: true});
  });
  // 列印聲明書（2026-11-03）：PDF 帶已儲存的資料；游標還在補助欄位時先離開欄位觸發自動儲存，存好再開聲明書。
  // 先開空白分頁再換網址，避免瀏覽器把延遲開窗當成彈出視窗擋掉。
  document.addEventListener("click", event => {
    const link = event.target.closest?.("[data-declaration-print]");
    const active = document.activeElement;
    if (!link || !subsidyForm || !active || active === link || !active.name) return;
    // 卡片在補助表單外（T-428）：補助欄位看 form 屬性，卡片裡的營運欄位（引擎號碼等，聲明書會帶入）也一樣先存。
    if (active.form !== subsidyForm && !active.closest("[data-tradein-card]")) return;
    event.preventDefault();
    const win = window.open("", "_blank");
    if (win) win.opener = null;
    let opened = false;
    const open = () => { if (opened) return; opened = true; if (win) win.location.href = link.href; else location.href = link.href; };
    subsidyForm.addEventListener("workspace-save-finished", open, {once: true});
    active.blur();
    setTimeout(open, 900);
  });
  // 汰舊流程改由補助項目推導（使用者 2026-10-22 T-81）：存檔後汰舊狀態改變時重新載入，文件區、完成條件與「新舊車主不同人」一起更新。
  const ownerDifferent = ownField('old_owner_different');
  let savedOwnerDifferent = ownerDifferent?.checked;
  subsidyForm?.addEventListener("workspace-saved", event => {
    const tradeIn = event.detail?.subsidy_trade_in;
    if (typeof tradeIn === "boolean" && String(tradeIn) !== subsidyForm.dataset.wasEnabled) { location.reload(); return; }
    // 新舊車主是否同人會改變必備文件（聲明書、舊車主證件）與「已備妥」件數：存好後原地換新文件區，不跳動、不搶焦點。
    if (ownerDifferent && ownerDifferent.checked !== savedOwnerDifferent) {
      savedOwnerDifferent = ownerDifferent.checked;
      window.DMISInplace?.refresh?.(location.href).catch(() => {});
    }
  });
  const subsidyToggle = subsidyForm?.querySelector("[name='is_trade_in_subsidy']");
  const toggleMessage = subsidyForm?.querySelector("[data-subsidy-toggle-message]");
  const revisionInput = subsidyForm?.querySelector("[name='_order_revision']");
  // 補助文件原地上傳或刪除後，關閉補助前的「已有文件」提醒跟著伺服器狀態。
  document.addEventListener("inplace:updated", event => {
    const fresh = event.detail.doc?.querySelector("[data-subsidy-form]");
    if (subsidyForm && fresh) subsidyForm.dataset.hasDocuments = fresh.dataset.hasDocuments || "";
  });
  // 文件區上傳後會原地換新（inplace-regions.js），每次都重新取得目前畫面上的節點。
  function setUploadControls(enabled) {
    // 上傳一律開放（T-128）：沒有汰舊時也能先傳選填或「目前不需要」的文件，例如新車主存摺封面。
    document.querySelectorAll("[data-subsidy-upload-control]").forEach(control => {
      control.hidden = false;
    });
    document.querySelectorAll("[data-subsidy-document-row]").forEach(row => {
      const required = enabled && row.dataset.requiredWhenEnabled === "true";
      const requiredBadge = row.querySelector("[data-subsidy-required-badge]");
      const optionalBadge = row.querySelector("[data-subsidy-optional-badge]");
      if (requiredBadge) requiredBadge.hidden = !required;
      if (optionalBadge) optionalBadge.hidden = required;
    });
  }

  function setCompletionState(enabled) {
    const stageStatus = document.querySelector("[data-subsidy-stage-status]");
    const completion = document.querySelector("[data-subsidy-completion]");
    if (stageStatus) {
      stageStatus.textContent = enabled ? "辦理中" : "未申請";
      stageStatus.classList.remove("done");
    }
    if (!completion) return;
    completion.classList.add("has-missing");
    completion.classList.remove("is-ready");
    const title = completion.querySelector("strong");
    const description = completion.querySelector("p");
    if (title) title.textContent = enabled ? "補助資料尚待補齊" : "目前未啟用補助申請";
    if (description) {
      description.textContent = enabled
        ? "可立即上傳文件；舊車資料與補助項目填妥後，再儲存補助資料。"
        : "已上傳的文件仍會保留；再次啟用後可繼續補齊資料。";
    }
  }

  async function persistSubsidyToggle() {
    if (!subsidyForm || !subsidyToggle || !revisionInput) return;
    const previousEnabled = subsidyForm.dataset.wasEnabled === "true";
    const enabled = subsidyToggle.checked;
    if (!enabled && previousEnabled && subsidyForm.dataset.hasDocuments === "true") {
      const confirmed = window.confirm("關閉補助申請後，既有文件仍會保留，但上傳按鈕會暫時隱藏。確定關閉嗎？");
      if (!confirmed) {
        subsidyToggle.checked = previousEnabled;
        return;
      }
    }

    subsidyToggle.disabled = true;
    subsidyToggle.closest("label")?.setAttribute("aria-busy", "true");
    if (toggleMessage) toggleMessage.textContent = enabled ? "正在啟用補助申請…" : "正在關閉補助申請…";
    const body = new URLSearchParams({
      enabled: enabled ? "1" : "0",
      _order_revision: revisionInput.value,
    });
    try {
      const response = await fetch(subsidyForm.dataset.subsidyToggleUrl, {
        method: "POST",
        headers: {
          "Accept": "application/json",
          "X-Requested-With": "XMLHttpRequest",
          "X-CSRFToken": subsidyForm.querySelector("[name='csrfmiddlewaretoken']").value,
          "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
        },
        body,
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok || !payload.ok) {
        throw new Error(payload.error
          || window.dmisFailure?.fromResponse(response, {what: "補助狀態沒有存進去"})
          || "補助狀態未能儲存，請重新整理頁面確認後再試一次。");
      }
      subsidyForm.dataset.wasEnabled = payload.enabled ? "true" : "false";
      subsidyForm.classList.remove("has-toggle-error");
      revisionInput.value = String(payload.revision);
      document.dispatchEvent(new CustomEvent('workspace-subsidy-toggle', {detail: payload}));
      subsidyToggle.checked = payload.enabled;
      setUploadControls(payload.enabled);
      setCompletionState(payload.enabled);
      if (toggleMessage) toggleMessage.textContent = payload.message;
    } catch (error) {
      subsidyToggle.checked = previousEnabled;
      setUploadControls(previousEnabled);
      subsidyForm.classList.add("has-toggle-error");
      if (toggleMessage) toggleMessage.textContent = window.dmisFailure?.fromError(error, {what: "補助狀態沒有存進去"}) || error.message;
    } finally {
      subsidyToggle.disabled = false;
      subsidyToggle.closest("label")?.removeAttribute("aria-busy");
    }
  }

  if (subsidyToggle) {
    setUploadControls(subsidyForm.dataset.wasEnabled === "true");
    subsidyToggle.addEventListener("change", persistSubsidyToggle);
  }

  const list = section.querySelector("[data-form-list]");
  const template = section.querySelector("[data-empty-form]");
  const total = section.querySelector("input[name$='-TOTAL_FORMS']");
  const refreshTotal = () => {
    let sum = 0;
    list.querySelectorAll('[data-form-row]').forEach(row => {
      if (row.querySelector('[name$="-DELETE"]')?.checked) return;
      const value = Number((row.querySelector('[name$="-expected_amount"]')?.value || '0').replaceAll(',', ''));
      if (Number.isFinite(value)) sum += value;
    });
    const output = section.querySelector('[data-subsidy-total]');
    if (output) output.textContent = sum.toLocaleString('zh-TW', {maximumFractionDigits: 2});
  };
  section.addEventListener('input', refreshTotal); section.addEventListener('change', refreshTotal); refreshTotal();
  section.querySelector("[data-add-form]")?.addEventListener("click", () => {
    const index = Number(total.value);
    const fragment = template.content.cloneNode(true);
    fragment.querySelectorAll("[name],[id],[for]").forEach(element => {
      for (const attribute of ["name", "id", "for"]) {
        if (element.hasAttribute(attribute)) {
          element.setAttribute(attribute, element.getAttribute(attribute).replaceAll("__prefix__", String(index)));
        }
      }
    });
    list.append(fragment);
    total.value = index + 1;
    section.querySelector("[data-subsidy-empty]")?.setAttribute("hidden", "");
    list.lastElementChild?.querySelector("input:not([type=hidden]), select")?.focus({preventScroll: true});
    refreshTotal();
  });
  // T-216：狀態下拉是「未申請」時紅底，切到已申請恢復原樣（初始 class 由伺服器輸出）。
  list.addEventListener("change", event => {
    if (event.target.matches("select[data-subsidy-status]")) {
      event.target.classList.toggle("is-unsubmitted", event.target.value === "not_submitted");
    }
  });
  list.addEventListener("change", event => {
    if (!event.target.matches("input[name$='-DELETE']")) return;
    event.target.closest("[data-form-row]")?.classList.toggle("is-deleted", event.target.checked);
  });
});
