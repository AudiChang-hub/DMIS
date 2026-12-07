(() => {
  "use strict";
  const readerPages = document.querySelector("[data-reader-pages]");
  if (readerPages) {
    const mobile = window.matchMedia(document.querySelector('.report-sales-overview:not([data-reader-layout="sales_overview"])') ? "(max-width: 1100px)" : "(max-width: 800px)");
    const adaptPages = () => { readerPages.open = !mobile.matches; };
    adaptPages();
    mobile.addEventListener("change", adaptPages);
  }
  const editor = document.querySelector("[data-report-editor]");
  if (editor) {
    const container = editor.querySelector("[data-report-cards]");
    const total = editor.querySelector('[name="cards-TOTAL_FORMS"]');
    const status = editor.querySelector("[data-save-state]");
    const message = editor.querySelector("[data-card-message]");
    let dirty = editor.dataset.unsaved === "true";
    const markDirty = () => { dirty = true; status.textContent = "有尚未儲存的變更"; };
    const cards = () => [...container.querySelectorAll("[data-report-card]")].filter(card => !card.hidden);
    const update = () => cards().forEach((card, index, all) => {
      card.querySelector("[data-card-number]").textContent = String(index + 1);
      card.querySelector('[name$="-ORDER"]').value = String(index + 1);
      card.querySelector("[data-card-up]").disabled = index === 0;
      card.querySelector("[data-card-down]").disabled = index === all.length - 1;
      card.querySelector(".report-field--formula").hidden = card.querySelector('[name$="-metric"]').value !== "formula";
      ["series", "series_limit", "series_other", "series_sort", "additional_metrics"].forEach(name => {
        const field = card.querySelector(`[name$="-${name}"]`);
        if (field) {
          const chart = card.querySelector('[name$="-chart"]').value;
          field.disabled = name === "additional_metrics" ? chart !== "table" : name === "series" ? !["stacked", "table"].includes(chart) : chart !== "stacked";
          field.closest(".report-field").hidden = field.disabled;
        }
      });
      const kind = card.querySelector('[name$="-chart"]').value;
      for (const [name, supported] of Object.entries({show_legend:['donut','stacked'], palette:['bar','donut','stacked'], show_tooltip:['bar','donut','stacked','line','table'], cross_filter:['bar','donut','stacked','line','table']})) {
        const input = card.querySelector(`[name$="-${name}"]`);
        if (input) { input.disabled = !supported.includes(kind); input.closest('.report-field').hidden = input.disabled; }
      }
    });
    editor.addEventListener("input", event => { if (event.target.name) markDirty(); });
    editor.addEventListener("change", event => { if (event.target.name) { markDirty(); update(); } });
    editor.addEventListener("click", event => {
      const target = event.target.closest("button");
      if (!target) return;
      if (target.matches("[data-add-card]")) {
        const deleted = [...container.querySelectorAll("[data-report-card]")].find(card => card.hidden);
        if (cards().length >= 8) { message.textContent = "每份報表最多 8 張圖表。"; return; }
        const index = deleted ? Number(deleted.querySelector('[name$="-ORDER"]').name.split("-")[1]) : Number(total.value);
        const fragment = editor.querySelector("[data-card-template]").content.cloneNode(true);
        fragment.querySelectorAll("[name],[id],[for]").forEach(element => {
          ["name", "id", "for"].forEach(attr => {
            if (element.hasAttribute(attr)) element.setAttribute(attr, element.getAttribute(attr).replaceAll("__prefix__", String(index)));
          });
        });
        if (deleted) deleted.remove(); else total.value = String(index + 1);
        container.append(fragment);
        const added = cards().at(-1);
        added.querySelector('[name$="-title"]').value = "新圖表";
        added.querySelector('[name$="-limit"]').value = "20";
        update(); markDirty(); added.querySelector("input").focus();
        message.textContent = `目前 ${cards().length} 張圖表`;
      }
      const card = target.closest("[data-report-card]");
      if (!card) return;
      const visible = cards(); const index = visible.indexOf(card);
      if (target.matches("[data-card-delete]")) {
        if (visible.length === 1 && !editor.querySelector('[name="include_records"]')?.checked) { message.textContent = "至少須保留一張圖表，或啟用來源訂單明細表。"; return; }
        card.querySelector('[name$="-DELETE"]').checked = true;
        card.hidden = true;
        card.querySelectorAll("[required]").forEach(input => input.required = false);
      } else if (target.matches("[data-card-up]") && index > 0) {
        container.insertBefore(card, visible[index - 1]);
      } else if (target.matches("[data-card-down]") && index < visible.length - 1) {
        container.insertBefore(visible[index + 1], card);
      } else return;
      update(); markDirty();
    });
    editor.addEventListener("submit", () => { dirty = false; update(); });
    editor.addEventListener("report-layout-change", () => { update(); markDirty(); });
    window.addEventListener("beforeunload", event => { if (dirty) { event.preventDefault(); event.returnValue = ""; } });
    container.querySelectorAll('[name$="-DELETE"]:checked').forEach(input => {
      const removed = input.closest("[data-report-card]"); removed.hidden = true;
      removed.querySelectorAll("[required]").forEach(field => field.required = false);
    });
    update();
    if (dirty) markDirty();
  }
  // T-402 C-14：列印收進頁首「匯出」選單，連動篩選後整塊會換新，所以用委派。
  document.addEventListener("click", event => {
    if (!event.target.closest?.("[data-report-print]")) return;
    event.target.closest("[data-report-export-menu]")?.removeAttribute("open");
    window.print();
  });
  // 匯出選單：點外面或按 Esc 收合，焦點回到「匯出」。
  document.addEventListener("click", event => {
    for (const menu of document.querySelectorAll("[data-report-export-menu][open]")) if (!menu.contains(event.target) && !event.target.closest?.("dialog")) menu.removeAttribute("open");
  });
  document.addEventListener("keydown", event => {
    if (event.key !== "Escape") return;
    const menu = document.querySelector("[data-report-export-menu][open]");
    if (menu) { menu.removeAttribute("open"); menu.querySelector("summary")?.focus(); }
  });
  document.querySelector("[data-confirm-unpublish]")?.addEventListener("submit", event => {
    if (!window.confirm("確定取消發布？讀者將無法再查看此報表，草稿與歷史版本仍會保留。")) event.preventDefault();
  });
  renderReportLines(document);
})();
/* T-442：月份折線也有期間切換（report-range.js，與 T-441 熱度格同一套）：月份超過最短的期間時，圖上方出現切換鈕，
   電腦預設近 24 個月、手機近 6 個月（題 1），選擇在同一分頁記住。只畫這段期間的點（刻度跟著重算），點的提示占比改成占這段期間（reportRangeShare），
   下面的逐月數字表只列這段期間的月份（題 3），閱讀版型標題的「共 N 台」也跟著期間（題 2）。
   點上記著它是第幾列（data-point-index），initReportVisuals 依此接提示與連動；切換重畫後由 chart.reportLineWire 再接一次。
   沒有載入 report-range.js 的頁面（設計畫布）照舊畫全部。 */
function renderReportLines(root) {
  root.querySelectorAll('[data-chart="line"]').forEach(chart => {
    const all = [...chart.querySelectorAll("[data-point-value]")];
    const host = chart.querySelector("[data-line-chart]");
    if (!all.some(row => row.dataset.pointValue !== "" && Number.isFinite(Number(row.dataset.pointValue)))) return;
    const ranged = chart.dataset.dimension === "month" && typeof reportRangePlan === "function" && host;
    const key = ranged ? reportRangeKey(chart) : "";
    const plan = ranged ? reportRangePlan(window, reportRangeMonths(all.map(row => row.dataset.pointLabel)).length, key, "24") : {options: []};
    const pick = (value, redraw) => {
      const shown = reportRangePick(all, value, row => row.dataset.pointLabel), windowed = shown.length !== all.length;
      reportRangeShare(all, shown); chart.reportLineShown = shown;
      all.forEach(row => { row.hidden = windowed && !shown.includes(row); }); // 數字表只列這段期間
      if (windowed || redraw) reportRangeCardCount(chart, windowed ? shown.reduce((sum, row) => sum + (Number(row.dataset.pointCount) || 0), 0) : null);
      return shown;
    };
    if (!plan.options.length) { reportLineDraw(all, all, host); return; }
    reportLineDraw(all, pick(plan.initial), host);
    const redraw = value => {
      host.querySelector(":scope > svg")?.remove(); host.classList.remove("report-plot-scroll"); host.scrollLeft = 0;
      const svg = reportLineDraw(all, pick(value, true), host);
      if (svg) chart.reportLineWire?.(svg);
      chart.dispatchEvent(new CustomEvent("report-range-redraw", {bubbles: true}));
    };
    const bar = createReportRangeSwitch(document, {options: plan.options, value: plan.initial, key, onChange: redraw}).element;
    bar.classList.add("report-range--plot"); host.before(bar);
  });
}
/* 畫一張折線（rows 是要畫的列，all 是圖卡全部的列）；回傳 svg，沒有可畫的數值時不畫。
   T-442 題 4：卡片窄於 620px（手機、半寬卡片）時一律依卡片寬度 1:1 繪製（含按年、按日、沒有期間切換的折線），點少時字不會縮到看不清。 */
function reportLineDraw(all, rows, host) {
  const points = rows.map(row => row.dataset.pointValue === "" ? null : Number(row.dataset.pointValue));
  const valid = points.filter(value => value !== null && Number.isFinite(value));
  if (!valid.length) return null;
  const min = Math.min(0, ...valid), max = Math.max(1, ...valid), range = max - min;
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  // T-245：期數多到每點間距不足 16px 時改成 1:1 繪製並水平捲動，不把點擠在一起。
  const available = host?.clientWidth || 620, scale = Math.min(1, available / 620), step = 16;
  // 卡片放得下就撐滿卡片寬度，放不下才捲動。
  const dense = points.length > 1 && 550 / (points.length - 1) * scale < step;
  const narrow = Boolean(host?.clientWidth) && available < 620;
  const width = dense ? Math.max(70 + (points.length - 1) * step, Math.round(available)) : narrow ? Math.max(200, Math.floor(available)) : 620;
  const plotRight = width - 48;
  svg.setAttribute("viewBox", `0 0 ${width} 190`);
  if (dense || narrow) { svg.style.width = `${width}px`; svg.style.maxWidth = "none"; if (width > available) host?.classList.add("report-plot-scroll"); }
  const addLine = segment => {
    if (!segment.length) return;
    const path = document.createElementNS(svg.namespaceURI, "polyline");
    path.setAttribute("points", segment.join(" ")); path.setAttribute("fill", "none");
    path.setAttribute("stroke", "var(--chart-s1)"); path.setAttribute("stroke-width", "2.5"); path.setAttribute("stroke-linejoin", "round"); svg.append(path);
  };
  // T-182：淡色水平格線與刻度（0、中間、最大），折線不再懸空。
  [0, .5, 1].forEach(ratio => {
    const y = 155 - ratio * 130, grid = document.createElementNS(svg.namespaceURI, "line");
    for (const [key, value] of Object.entries({x1:22, x2:plotRight, y1:y, y2:y, class:ratio ? "report-plot-grid" : "report-plot-base"})) grid.setAttribute(key, String(value));
    const tick = document.createElementNS(svg.namespaceURI, "text");
    for (const [key, value] of Object.entries({x:plotRight + 4, y:y + 4, class:"report-plot-tick"})) tick.setAttribute(key, String(value));
    tick.textContent = Number(min + range * ratio).toLocaleString("zh-TW"); svg.append(grid, tick);
  });
  let segment = [];
  points.forEach((value, index) => {
    if (value === null || !Number.isFinite(value)) { addLine(segment); segment = []; return; }
    const x = 22 + index / Math.max(1, points.length - 1) * (plotRight - 22);
    const y = 155 - (value - min) / range * 130;
    segment.push(`${x},${y}`);
    const dot = document.createElementNS(svg.namespaceURI, "circle");
    dot.setAttribute("cx", String(x)); dot.setAttribute("cy", String(y)); dot.setAttribute("r", "4"); dot.setAttribute("data-point-index", String(all.indexOf(rows[index]))); dot.setAttribute("fill", "var(--chart-s1)"); dot.setAttribute("stroke", "var(--surface)"); dot.setAttribute("stroke-width", "2");
    const title = document.createElementNS(svg.namespaceURI, "title"); title.textContent = `${rows[index].dataset.pointLabel}: ${value}`;
    dot.append(title); svg.append(dot);
  });
  addLine(segment);
  const label = document.createElementNS(svg.namespaceURI, "text"); label.setAttribute("x", "20"); label.setAttribute("y", "183"); label.setAttribute("class", "report-plot-tick");
  const span = `${rows[0].dataset.pointLabel} → ${rows.at(-1).dataset.pointLabel}`, hint = "（逐群數值詳見下表）";
  // T-442 修正（375 寬被 SVG 切掉）：窄卡片 1:1 繪製後，期間說明一行放不下時拆成「起 → 迄」和「（逐群數值詳見下表）」兩行，
  // 放在 x 軸下方原本那一段（y 172／186，仍在 190 高的畫布內；CSS 固定 190px 高，不加高才不會整張縮小）；放得下（寬卡片、電腦版）照舊一行。
  // 字寬估法同 reportStackPlot（中文 13px、英數 7.5px，比實際 12px 字寬保守）。
  const textWidth = text => [...text].reduce((sum, ch) => sum + (ch.codePointAt(0) > 255 ? 13 : 7.5), 0);
  if (20 + textWidth(span + hint) > width - 4) {
    label.setAttribute("y", "172");
    [span, hint].forEach((text, line) => {
      const part = document.createElementNS(svg.namespaceURI, "tspan"); part.setAttribute("x", "20"); part.setAttribute("dy", line ? "14" : "0");
      part.textContent = text; label.append(part);
    });
  } else label.textContent = span + hint;
  svg.append(label);
  host?.append(svg);
  // 捲動時先停在最新一期（日期由早到晚排序時在右邊）。
  if (host?.classList.contains("report-plot-scroll") && rows[0].dataset.pointLabel < rows.at(-1).dataset.pointLabel) host.scrollLeft = host.scrollWidth;
  return svg;
}
