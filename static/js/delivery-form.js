// 交車區塊會隨原地更新整塊換新（使用者 2026-10-22 T-92）：每張交車表單只綁一次，換新後再綁新的表單。
function bindDeliveryForms(scope = document) {
  const forms = Array.from(scope.querySelectorAll(".delivery-completion-form:not([data-delivery-bound])"));
  forms.forEach((form) => { form.dataset.deliveryBound = ""; });
  // 交車收尾款（使用者 2026-10-22 T-75）：應收大於 0 時，實收金額大於或等於應收才能按「收尾款並完成交車」；
  // 應收為 0 不卡。交車條件不符（原因清單有內容）時照舊停用。送出時後端再用同一規則驗證。
  forms.forEach((form) => {
    const fieldset = document.getElementById("delivery-balance");
    const amount = form.elements.namedItem("balance-received_amount");
    const button = form.querySelector('.delivery-completion-actions button[type="submit"]');
    if (!fieldset || !amount || !button) return;
    // 應收會隨收款列自動儲存更新（使用者 2026-11-05 p10），每次判斷都讀最新的 data-delivery-due。
    const dueNow = () => Number(fieldset.dataset.deliveryDue || 0);
    const hint = fieldset.querySelector("[data-balance-hint]");
    const blockers = form.querySelector("[data-delivery-blockers]");
    // 對帳單右欄（使用者 2026-10-22 T-76）：實收與尚差跟著輸入即時更新。
    const summary = fieldset.querySelector("[data-balance-summary]");
    const money = (value) => `$${Math.round(value).toLocaleString("zh-TW")}`;
    const syncSummary = () => {
      if (!summary) return;
      const due = dueNow();
      const received = Number(amount.value || 0);
      const filled = amount.value !== "";
      const gap = due - received;
      summary.dataset.state = !filled ? "empty" : gap > 0 ? "short" : "ok";
      summary.querySelector("[data-balance-received]").textContent = filled ? money(received) : "—";
      summary.querySelector("[data-balance-gap-label]").textContent = gap > 0 || !filled ? "尚差" : gap < 0 ? "多收" : "差額";
      summary.querySelector("[data-balance-gap]").textContent = money(Math.abs(filled ? gap : due));
      summary.querySelector("[data-balance-state]").textContent = !filled
        ? (due > 0 ? "填入實收金額，足額後即可收尾款並完成交車。" : "目前沒有應收尾款，不必填實收金額，可以直接完成交車。")
        : gap > 0 ? `還差 ${money(gap)}，補足後才能完成交車。` : "已足額，可以收尾款並完成交車。";
    };
    // 應收 0（含以下）時實收不必填（使用者 2026-11-13 T-156）：收款列存檔讓應收變 0 時，拿掉必填與「必填」字樣、換成免填提示；
    // 應收回到大於 0 時恢復。送出時後端以最新應收判斷，應收 0 不填實收也不記 0 元收款。
    const requiredMark = amount.labels?.[0]?.querySelector("em");
    const zeroHint = fieldset.querySelector("[data-balance-hint-zero]");
    // 實收不足時在按鈕旁直接寫原因（T-401 A-11）：還差多少、應收與目前填的實收；足額後恢復原本的說明。
    const copy = form.querySelector("[data-delivery-copy]");
    const shortBox = form.querySelector("[data-delivery-short]");
    const shortTitle = form.querySelector("[data-delivery-short-title]");
    const shortDetail = form.querySelector("[data-delivery-short-detail]");
    // 錨點跳轉會把焦點清掉：改成捲到實收欄並把游標放進去，沒有 JavaScript 時照常跳到尾款區。
    form.querySelector("[data-delivery-short-link]")?.addEventListener("click", (event) => {
      event.preventDefault();
      amount.scrollIntoView?.({block: "center"});
      amount.focus({preventScroll: true});
    });
    const syncShort = (due, short) => {
      if (!shortBox) return;
      shortBox.hidden = !short;
      if (copy) copy.hidden = short;
      if (!short) return;
      const filled = amount.value !== "";
      const received = Number(amount.value || 0);
      if (shortTitle) shortTitle.textContent = filled ? `還差 ${money(due - received)}，補足後才能完成交車` : `先填實收金額（應收 ${money(due)}）`;
      if (shortDetail) shortDetail.textContent = filled ? `應收 ${money(due)}、實收目前填 ${money(received)}。` : "實收足額後才能收尾款並完成交車。";
    };
    const sync = () => {
      syncSummary();
      const due = dueNow();
      amount.required = due > 0;
      if (requiredMark) requiredMark.hidden = due <= 0;
      if (hint) hint.hidden = due <= 0;
      if (zeroHint) zeroHint.hidden = due > 0;
      const short = due > 0 && !(Number(amount.value || 0) >= due);
      button.dataset.balanceShort = short ? "1" : "";
      const blocked = Boolean(blockers && !blockers.hidden);
      button.disabled = short || blocked;
      button.setAttribute("aria-disabled", String(button.disabled));
      hint?.classList.toggle("is-warning", short && amount.value !== "");
      syncShort(due, short);
    };
    amount.addEventListener("input", sync);
    amount.addEventListener("change", sync);
    fieldset.addEventListener("delivery:due", sync);
    new MutationObserver(sync).observe(blockers || button, {attributes: true, attributeFilter: ["hidden"]});
    sync();
  });

  // 交付核對四項可一次全部勾選；再按一次取消，方便發現漏看時重來。
  forms.forEach((form) => {
    const button = form.querySelector("[data-delivery-check-all]");
    const count = form.querySelector("[data-delivery-checklist-count]");
    const checks = ["condition_checked", "documents_checked", "keys_checked", "accessories_checked", "vehicle_control_checked"]
      .map((name) => form.querySelector(`[name="${name}"]`))
      .filter(Boolean);
    if (!button || !checks.length) return;

    const sync = () => {
      const done = checks.filter((input) => input.checked).length;
      const all = done === checks.length;
      button.textContent = all ? "取消全部勾選" : "全部已核對";
      button.setAttribute("aria-pressed", String(all));
      if (count) count.textContent = `已核對 ${done}／${checks.length} 項`;
    };

    button.addEventListener("click", () => {
      const target = !checks.every((input) => input.checked);
      checks.forEach((input) => {
        input.checked = target;
        input.dispatchEvent(new Event("change", {bubbles: true}));
      });
    });
    checks.forEach((input) => input.addEventListener("change", sync));
    sync();
  });

  forms.forEach((form) => {
    const conditionInputs = Array.from(
      form.querySelectorAll('[name="vehicle_condition_note"]')
    );
    const damageDetails = form.querySelector("[data-delivery-damage-details]");
    if (!conditionInputs.length || !damageDetails) return;

    const syncDamageDetails = () => {
      const selected = conditionInputs.find((input) => input.checked);
      damageDetails.hidden = selected?.value !== "發現刮傷或損壞";
    };

    conditionInputs.forEach((input) => {
      input.addEventListener("change", syncDamageDetails);
    });
    syncDamageDetails();
  });
}

document.addEventListener("DOMContentLoaded", () => bindDeliveryForms());
document.addEventListener("inplace:updated", (event) => event.detail.regions.forEach((region) => bindDeliveryForms(region)));
