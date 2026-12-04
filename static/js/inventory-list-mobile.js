// 車輛庫存手機版（T-434，T-404 B-12 使用者 2026-12-04 選 A）：比照全部訂單（T-252）的「更多」選單、篩選底部面板、
// 套用中的篩選小標籤，以及兩段說明收成一行「ⓘ」。全部訂單的 order-list-filters.js 寫死訂單欄位，這裡另寫一份，不動它。
// 篩選仍是同一張 GET 表單，按「套用」才查（11-27 規則）；電腦版這些按鈕不顯示，選單、面板、說明以 display: contents 攤開。
(() => {
  const mobile = window.matchMedia("(max-width: 860px)");

  // ---- 更多 ----
  const hero = document.querySelector("[data-inventory-list-hero]");
  const moreToggle = hero?.querySelector("[data-inventory-more-toggle]");
  const menu = hero?.querySelector("#inventory-more-actions");
  if (hero && moreToggle && menu) {
    const items = () => [...menu.querySelectorAll("a[href]")];
    const setOpen = (open, { focus = false } = {}) => {
      hero.classList.toggle("is-actions-open", open);
      moreToggle.setAttribute("aria-expanded", String(open));
      if (open && focus) items()[0]?.focus();
    };
    moreToggle.addEventListener("click", () => setOpen(!hero.classList.contains("is-actions-open"), { focus: true }));
    document.addEventListener("click", (event) => {
      if (hero.classList.contains("is-actions-open") && !hero.contains(event.target)) setOpen(false);
    });
    hero.addEventListener("keydown", (event) => {
      if (!hero.classList.contains("is-actions-open")) return;
      if (event.key === "Escape") { setOpen(false); moreToggle.focus(); return; }
      if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
      const list = items();
      const index = list.indexOf(document.activeElement);
      event.preventDefault();
      list[(index + (event.key === "ArrowDown" ? 1 : list.length - 1)) % list.length]?.focus();
    });
    menu.addEventListener("focusout", (event) => {
      if (mobile.matches && !hero.contains(event.relatedTarget)) setOpen(false);
    });
    mobile.addEventListener("change", () => setOpen(false));
  }

  // ---- 分頁小標籤：目前分頁捲進可視範圍（只橫向捲動標籤列，不捲動整頁；電腦版放得下，不動）----
  const tabs = document.querySelector(".inventory-list-tabs");
  const currentTab = tabs?.querySelector('[aria-current="page"]');
  if (tabs && currentTab && tabs.scrollWidth > tabs.clientWidth + 1) {
    const offset = currentTab.getBoundingClientRect().left - tabs.getBoundingClientRect().left;
    tabs.scrollLeft += Math.max(0, offset - (tabs.clientWidth - currentTab.offsetWidth) / 2);
  }

  // ---- ⓘ 說明 ----
  const help = document.querySelector("[data-inventory-help]");
  const helpToggle = help?.querySelector("[data-inventory-help-toggle]");
  if (help && helpToggle) {
    helpToggle.addEventListener("click", () => {
      const open = !help.classList.contains("is-open");
      help.classList.toggle("is-open", open);
      helpToggle.setAttribute("aria-expanded", String(open));
    });
  }

  // ---- 篩選面板與小標籤 ----
  const sheet = document.querySelector("[data-inventory-filter-sheet]");
  const form = sheet?.closest("form");
  const opener = form?.querySelector("[data-inventory-filter-open]");
  if (!form || !sheet || !opener || typeof sheet.showModal !== "function") return;
  const count = opener.querySelector("[data-inventory-filter-count]");
  const chips = form.querySelector("[data-inventory-filter-chips]");
  const fields = () => [...sheet.querySelectorAll("select[name]")];
  const values = (select) => [...select.selectedOptions].map((option) => option.value).filter(Boolean);
  const setValues = (select, list) => {
    [...select.options].forEach((option) => { option.selected = list.includes(option.value); });
    // 可打字搜尋的下拉（searchable-select.js）收到 change 才會重畫框內已選的名稱。
    select.dispatchEvent(new Event("change", { bubbles: true }));
  };
  const labelOf = (select) => form.querySelector(`label[for="${select.id}"]`)?.textContent.trim() || select.name;
  // 選項後面的台數（「SYM（12）」「本店（全部，5）」）不放進小標籤。
  const optionText = (option) => option.textContent.trim().replace(/（\d+）$/, "").replace(/，\d+）$/, "）");

  // 以頁面載入時（＝已套用）的值為準；面板裡改了但還沒按「套用」的不算。
  const applied = new Map(fields().map((select) => [select, values(select)]));
  const active = () => fields().filter((select) => applied.get(select)?.length);

  const renderChips = () => {
    const list = active();
    // 數字做成小徽章（不用「（2）」）：320 寬時按鈕才不會把搜尋框擠到放不下提示字。
    count.textContent = list.length ? String(list.length) : "";
    opener.setAttribute("aria-label", list.length ? `篩選，已套用 ${list.length} 項` : "篩選");
    chips.replaceChildren();
    chips.hidden = !list.length;
    list.forEach((select) => {
      const names = [...select.options].filter((option) => applied.get(select).includes(option.value)).map(optionText);
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "inventory-filter-chip";
      chip.dataset.clearFilter = select.name;
      const text = `${labelOf(select)}：${names.join("、")}`;
      chip.setAttribute("aria-label", `移除篩選 ${text}`);
      const label = document.createElement("span");
      label.className = "inventory-filter-chip__text";
      label.textContent = text;
      const x = document.createElement("span");
      x.className = "inventory-filter-chip__x";
      x.setAttribute("aria-hidden", "true");
      x.textContent = "×";
      chip.append(label, x);
      chips.append(chip);
    });
    if (list.length) {
      const clear = document.createElement("button");
      clear.type = "button";
      clear.className = "inventory-filter-chips__clear";
      clear.dataset.clearFilter = "*";
      clear.textContent = "全部清除";
      chips.append(clear);
    }
  };
  const submit = () => (form.requestSubmit ? form.requestSubmit() : form.submit());
  chips.addEventListener("click", (event) => {
    const target = event.target.closest("[data-clear-filter]");
    if (!target) return;
    const list = target.dataset.clearFilter === "*" ? active() : fields().filter((select) => select.name === target.dataset.clearFilter);
    list.forEach((select) => setValues(select, []));
    submit();
  });

  // 打開時記下目前的值；沒按「套用」就關掉，欄位回到原本的值，畫面與網址一致。
  // 打開時焦點放在關閉鈕：放在可打字的下拉會直接彈出手機鍵盤，擋住半個面板。
  let snapshot = null;
  const open = () => {
    snapshot = new Map(fields().map((select) => [select, values(select)]));
    sheet.showModal();
    document.documentElement.classList.add("has-inventory-filter-open");
    opener.setAttribute("aria-expanded", "true");
    sheet.querySelector("[data-inventory-filter-close]")?.focus();
  };
  const dismiss = () => {
    if (snapshot) snapshot.forEach((list, select) => { if (values(select).join() !== list.join()) setValues(select, list); });
    snapshot = null;
    if (sheet.open) sheet.close();
    opener.focus({ preventScroll: true });
  };
  sheet.addEventListener("close", () => {
    document.documentElement.classList.remove("has-inventory-filter-open");
    opener.setAttribute("aria-expanded", "false");
  });
  opener.setAttribute("aria-expanded", "false");
  opener.addEventListener("click", open);
  sheet.querySelector("[data-inventory-filter-close]")?.addEventListener("click", dismiss);
  sheet.addEventListener("cancel", (event) => { event.preventDefault(); dismiss(); });
  sheet.addEventListener("click", (event) => { if (event.target === sheet) dismiss(); });
  // 清除只清面板裡的欄位，焦點留在「清除」上（不跳進搜尋框，手機不會彈出鍵盤）；要按「套用」才查。
  sheet.querySelector("[data-inventory-filter-clear]")?.addEventListener("click", () => {
    fields().forEach((select) => { if (values(select).length) setValues(select, []); });
  });
  form.addEventListener("submit", () => { snapshot = null; if (sheet.open) sheet.close(); });
  mobile.addEventListener("change", () => { if (!mobile.matches && sheet.open) dismiss(); });
  renderChips();
})();
