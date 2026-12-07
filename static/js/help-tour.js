/* 首頁新手導覽（T-445）：伺服器決定要不要跑（非 admin 沒看過，或 ?tour=1），這支只負責畫面。
   - 原生 dialog.showModal()：背後畫面不能操作；Tab／Shift+Tab 在框內循環，Esc＝略過。
   - 看完或略過都 POST 到 help_seen 記成看過（換裝置不再跑）；關閉後焦點回到打開前的位置。
   - 每一步的目標在畫面上找不到（權限、手機／電腦選單不同）就跳過；全部找不到就不打開。 */
(() => {
  const data = document.getElementById("help-tour-data");
  const dialog = document.querySelector("[data-help-tour]");
  if (!data || !dialog || typeof dialog.showModal !== "function") return;
  let config;
  try {
    config = JSON.parse(data.textContent);
  } catch (error) {
    return;
  }
  const spot = dialog.querySelector("[data-help-tour-spot]");
  const card = dialog.querySelector("[data-help-tour-card]");
  const title = dialog.querySelector("[data-help-tour-title]");
  const text = dialog.querySelector("[data-help-tour-text]");
  const count = dialog.querySelector("[data-help-tour-count]");
  const dots = dialog.querySelector("[data-help-tour-dots]");
  const prev = dialog.querySelector("[data-help-tour-prev]");
  const next = dialog.querySelector("[data-help-tour-next]");
  const skip = dialog.querySelector("[data-help-tour-skip]");
  const GAP = 12;
  const EDGE = 16;
  const PAD = 6;
  let steps = [];
  let index = 0;
  let target = null;
  let returnFocus = null;
  let recorded = false;

  const visible = (el) => {
    if (!el) return false;
    const box = el.getBoundingClientRect();
    return box.width > 0 && box.height > 0 && getComputedStyle(el).visibility !== "hidden";
  };
  const find = (targets) => {
    for (const { sel, href } of targets || []) {
      for (const el of document.querySelectorAll(sel)) {
        if (href && el.getAttribute("href") !== href) continue;
        if (visible(el)) return el;
      }
    }
    return null;
  };
  const resolve = () => config.steps
    .map((step) => ({ ...step, el: find(step.desktop) || find(step.mobile) }))
    .filter((step) => step.el);

  const place = () => {
    if (!target) return;
    const box = target.getBoundingClientRect();
    const vw = document.documentElement.clientWidth;
    const vh = window.innerHeight;
    Object.assign(spot.style, {
      top: `${box.top - PAD}px`, left: `${box.left - PAD}px`,
      width: `${box.width + PAD * 2}px`, height: `${box.height + PAD * 2}px`,
    });
    const cw = card.offsetWidth;
    const ch = card.offsetHeight;
    const below = box.bottom + PAD + GAP;
    const above = box.top - PAD - GAP - ch;
    let top = below + ch <= vh - EDGE || above < EDGE ? below : above;
    top = Math.max(EDGE, Math.min(top, vh - ch - EDGE));
    let left = box.left + box.width / 2 - cw / 2;
    left = Math.max(EDGE, Math.min(left, vw - cw - EDGE));
    card.style.top = `${top}px`;
    card.style.left = `${left}px`;
  };

  const render = () => {
    const step = steps[index];
    target = step.el;
    target.scrollIntoView({ block: "nearest", inline: "nearest", behavior: "instant" });
    title.textContent = step.title;
    text.textContent = step.text;
    count.textContent = `第 ${index + 1}／${steps.length} 步`;
    dots.replaceChildren(...steps.map((_, i) => {
      const dot = document.createElement("li");
      if (i === index) dot.dataset.current = "";
      if (i < index) dot.dataset.done = "";
      return dot;
    }));
    prev.hidden = index === 0;
    next.textContent = index === steps.length - 1 ? "知道了" : "下一步";
    place();
  };

  const record = () => {
    if (recorded) return;
    recorded = true;
    const body = new URLSearchParams({ key: config.key });
    try {
      fetch(config.seenUrl, {
        method: "POST", body, credentials: "same-origin", keepalive: true,
        headers: { "X-CSRFToken": config.csrf, "X-Requested-With": "fetch" },
      }).catch(() => {});
    } catch (error) {
      /* 記不到就下次再跑一次，不影響畫面 */
    }
  };

  const close = () => {
    record();
    window.removeEventListener("resize", place);
    window.removeEventListener("scroll", place, true);
    if (dialog.open) dialog.close();
    if (config.forced && window.history.replaceState) {
      const url = new URL(window.location.href);
      url.searchParams.delete("tour");
      window.history.replaceState(window.history.state, "", url.pathname + url.search + url.hash);
    }
    const back = returnFocus && returnFocus !== document.body && document.contains(returnFocus) ? returnFocus : null;
    if (back) back.focus({ preventScroll: true });
  };

  const focusables = () => [...card.querySelectorAll("button:not([hidden])")];

  dialog.addEventListener("cancel", (event) => {  // Esc
    event.preventDefault();
    close();
  });
  dialog.addEventListener("keydown", (event) => {
    if (event.key !== "Tab") return;
    const items = focusables();
    if (!items.length) return;
    const first = items[0];
    const last = items[items.length - 1];
    if (event.shiftKey && (document.activeElement === first || !card.contains(document.activeElement))) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && (document.activeElement === last || !card.contains(document.activeElement))) {
      event.preventDefault();
      first.focus();
    }
  });
  skip.addEventListener("click", close);
  prev.addEventListener("click", () => {
    if (index > 0) { index -= 1; render(); next.focus(); }
  });
  next.addEventListener("click", () => {
    if (index < steps.length - 1) { index += 1; render(); next.focus(); } else { close(); }
  });

  const start = () => {
    steps = resolve();
    if (!steps.length) return;
    returnFocus = document.activeElement;
    index = 0;
    dialog.showModal();
    render();
    next.focus();
    window.addEventListener("resize", place);
    window.addEventListener("scroll", place, true);
  };

  if (document.readyState === "complete") start();
  else window.addEventListener("load", start, { once: true });
})();
