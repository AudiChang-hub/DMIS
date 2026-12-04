// 型錄手機版篩選面板（T-434，T-404 A-35 使用者 2026-12-04 選 A）：四個篩選收成「篩選車款」，點開從底部升起。
// 面板裡選了照舊自動更新結果（catalog-manage.js 在背景換結果區，11-27：型錄維持自動查），這裡不送出表單；
// 「看結果」、×、Esc、點面板外都只是關閉面板。有條件時按鈕寫「篩選車款・N」，「清除篩選」只在有條件時出現（樣式只在 ≤860px）。
// 電腦版按鈕與面板標頭、底部不顯示，面板以 display: contents 照舊攤開。
(() => {
  const form = document.querySelector("[data-catalog-filters]");
  const sheet = form?.querySelector("[data-catalog-filter-sheet]");
  const opener = form?.querySelector("[data-catalog-filter-open]");
  if (!form || !sheet || !opener) return;
  const mobile = window.matchMedia("(max-width: 860px)");
  const label = opener.querySelector("[data-catalog-filter-label]");
  const total = sheet.querySelector("[data-catalog-filter-total]");
  const results = document.querySelector("[data-catalog-results]");
  const NAMES = ["brand", "model_name", "model_number", "energy"];

  const sync = () => {
    const count = NAMES.filter((name) => form.elements[name]?.value).length;
    label.textContent = count ? `篩選車款・${count}` : "篩選車款";
    opener.setAttribute("aria-label", count ? `篩選車款，已選 ${count} 項` : "篩選車款");
    form.classList.toggle("has-catalog-filters", count > 0);
  };
  // 結果區換掉後（catalog-manage.js 只替換這一區），把面板底部的「共 N 款」對齊新結果。
  const syncTotal = () => {
    const value = results?.querySelector("[data-catalog-model-count]")?.getAttribute("data-catalog-model-count");
    if (total && value !== undefined && value !== null) total.textContent = `共 ${value} 款`;
  };
  form.addEventListener("change", sync);
  // 「清除篩選」由 catalog-manage.js 清空欄位並送出 change；等它做完再對齊。
  form.querySelector("[data-catalog-clear]")?.addEventListener("click", () => window.setTimeout(sync));
  if (results) new MutationObserver(syncTotal).observe(results, { childList: true });

  if (typeof sheet.showModal !== "function") { sync(); return; }
  const open = () => {
    sheet.showModal();
    document.documentElement.classList.add("has-catalog-filter-open");
    opener.setAttribute("aria-expanded", "true");
    // 焦點先放在關閉鈕：放在可打字的下拉會直接彈出手機鍵盤，擋住半個面板。
    sheet.querySelector("[data-catalog-filter-close]")?.focus();
  };
  const close = () => {
    if (sheet.open) sheet.close();
    opener.focus({ preventScroll: true });
  };
  sheet.addEventListener("close", () => {
    document.documentElement.classList.remove("has-catalog-filter-open");
    opener.setAttribute("aria-expanded", "false");
  });
  opener.setAttribute("aria-expanded", "false");
  opener.addEventListener("click", open);
  sheet.querySelector("[data-catalog-filter-close]")?.addEventListener("click", close);
  sheet.querySelector("[data-catalog-filter-done]")?.addEventListener("click", close);
  sheet.addEventListener("cancel", (event) => { event.preventDefault(); close(); });
  sheet.addEventListener("click", (event) => { if (event.target === sheet) close(); });
  mobile.addEventListener?.("change", () => { if (!mobile.matches && sheet.open) close(); });
  sync();
})();
