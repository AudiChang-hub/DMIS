// 右下角懸浮鈕（T-297）：長頁往下捲以後，不用捲回頂端就能「↑」回頂端或「← 來源頁」。
// 超過一個畫面高才出現、回到頂部附近（半個畫面內）才隱藏，中間維持原狀，不會在門檻邊閃爍。
// 遇到底部的固定列（手機主選單、黏在底部的儲存列等）就往上讓開，不蓋住它們；層級低於側邊目錄、彈窗與提示。
// 手機（≤860px，T-434／T-404 B-13，使用者 2026-12-04）：懸浮鈕會蓋住列表右側的金額與按鈕，改成依捲動方向出現——
// 往下捲（在讀列表）收起；往上捲超過一小段才浮出；停下 3 秒沒動作又收起；鍵盤焦點在鈕上時不收。
// 出現、收起的動畫沿用 CSS（減少動態時沒有動畫，直接出現／消失）。
// 電腦版（T-435，使用者 2026-12-06 選 A）：懸浮鈕也會蓋住表格最右欄的按鈕，改用和手機同一套規則；
// 電腦版另外加一條：滑鼠停在鈕上時不收（手機沒有滑鼠停留，照 T-434 不變）。
(() => {
  const dock = document.querySelector("[data-page-dock]");
  if (!dock) return;
  const topButton = dock.querySelector("[data-page-dock-top]");
  const spacer = document.querySelector("[data-page-dock-spacer]");
  const SHOW_AT = 1;
  const HIDE_BELOW = 0.5;
  const GAP = 12;
  const REVEAL_UP = 48;  // 往上累積捲超過這段才浮出，手指微動、滾輪輕碰不會閃出來
  const IDLE_MS = 3000;  // 停下這麼久沒捲動就收起
  let shown = false;
  let frame = 0;
  let lastY = window.scrollY || 0;
  let upTravel = 0;
  let idleTimer = 0;
  let hovering = false;

  const phone = window.matchMedia ? window.matchMedia("(max-width: 860px)") : null;
  const isPhone = () => Boolean(phone && phone.matches);
  const reduceMotion = () => Boolean(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  const focusInside = () => dock.contains(document.activeElement);
  const mouseOver = () => hovering && !isPhone();  // 電腦版：滑鼠停在鈕上
  const held = () => focusInside() || mouseOver();
  const clearIdle = () => {
    if (!idleTimer) return;
    window.clearTimeout(idleTimer);
    idleTimer = 0;
  };
  const armIdle = () => {
    clearIdle();
    idleTimer = window.setTimeout(() => {
      idleTimer = 0;
      if (!held()) setShown(false);
    }, IDLE_MS);
  };
  const pageStart = () => document.getElementById("main-content") || document.querySelector("main");

  // 會擋到懸浮鈕的元件：固定在畫面下半部的列、或黏在底部（sticky + bottom）的儲存列；
  // 半個畫面以上高的遮罩、抽屜不算（層級本來就比懸浮鈕高）。
  const pinnedAncestor = element => {
    for (let node = element; node && node !== document.body && node !== document.documentElement; node = node.parentElement) {
      const style = window.getComputedStyle(node);
      if (style.position === "fixed") return node;
      if (style.position === "sticky" && style.bottom !== "auto") return node;
    }
    return null;
  };
  const measureLift = () => {
    if (!document.elementsFromPoint) return;
    dock.style.setProperty("--page-dock-lift", "0px");
    const rect = dock.getBoundingClientRect();
    const viewport = window.innerHeight;
    const points = [];
    [rect.left + 2, rect.left + rect.width / 2, rect.right - 2].forEach(x => {
      [rect.top + 2, rect.bottom - 2].forEach(y => points.push([x, y]));
    });
    let lift = 0;
    const seen = new Set();
    points.forEach(([x, y]) => {
      document.elementsFromPoint(x, y).forEach(element => {
        if (dock.contains(element)) return;
        const pinned = pinnedAncestor(element);
        if (!pinned || seen.has(pinned) || dock.contains(pinned)) return;
        seen.add(pinned);
        const box = pinned.getBoundingClientRect();
        if (box.height >= viewport * 0.5 || box.bottom < viewport * 0.5) return;
        if (box.top < rect.bottom && box.bottom > rect.top) lift = Math.max(lift, rect.bottom - box.top + GAP);
      });
    });
    if (lift) dock.style.setProperty("--page-dock-lift", `${Math.round(lift)}px`);
  };

  const setShown = value => {
    if (value === shown) return;
    shown = value;
    if (!value) hovering = false;  // 收起時鈕不能點也不能停（pointer-events: none），舊的停留狀態不算
    if (value && spacer) spacer.hidden = false;
    // 鍵盤焦點在懸浮鈕上卻要隱藏時，先把焦點交給頁面開頭，不讓焦點掉到看不見的地方。
    if (!value && dock.contains(document.activeElement)) {
      const start = pageStart();
      if (start) start.focus({preventScroll: true});
    }
    dock.classList.toggle("is-shown", value);
  };
  const update = () => {
    frame = 0;
    const viewport = window.innerHeight || 0;
    const y = window.scrollY || 0;
    const delta = y - lastY;
    lastY = y;
    if (y <= viewport * HIDE_BELOW) {
      upTravel = 0;
      clearIdle();
      setShown(false);
    } else if (delta > 0) {
      upTravel = 0;
      if (!held()) {
        clearIdle();
        setShown(false);
      }
    } else if (delta < 0) {
      upTravel -= delta;
      if (shown || (upTravel >= REVEAL_UP && y > viewport * SHOW_AT)) {
        setShown(true);
        if (!held()) armIdle();
      }
    }
    // 顯示中卻沒在計時（例如在電腦寬度滑鼠停留時切到手機寬度），補上計時，停 3 秒照樣收起。
    if (shown && !idleTimer && !held()) armIdle();
    if (shown) measureLift();
  };
  const schedule = () => {
    if (!frame) frame = window.requestAnimationFrame(update);
  };

  if (topButton) {
    topButton.addEventListener("click", () => {
      // 全站 html 是 smooth；減少動態時要明確用 instant 才會直接跳到頂端。
      window.scrollTo({top: 0, behavior: reduceMotion() ? "instant" : "smooth"});
      const start = pageStart();
      if (start) start.focus({preventScroll: true});
    });
  }
  // 鍵盤焦點進到懸浮鈕就停止計時（不收）；離開後重新計時 3 秒（電腦版滑鼠還停在鈕上就等滑鼠移開）。
  window.addEventListener("focusin", event => {
    if (dock.contains(event.target)) clearIdle();
  });
  window.addEventListener("focusout", event => {
    if (!dock.contains(event.target) || dock.contains(event.relatedTarget)) return;
    if (shown && !mouseOver()) armIdle();
  });
  // 電腦版：滑鼠移到懸浮鈕上就停止計時（不收）；移開後重新計時 3 秒。只算滑鼠，觸控點一下不算停留。
  window.addEventListener("pointerover", event => {
    if (event.pointerType !== "mouse" || !dock.contains(event.target)) return;
    hovering = true;
    if (mouseOver()) clearIdle();
  });
  window.addEventListener("pointerout", event => {
    if (!hovering || !dock.contains(event.target) || dock.contains(event.relatedTarget)) return;
    const wasOver = mouseOver();
    hovering = false;
    if (wasOver && shown && !focusInside()) armIdle();
  });
  window.addEventListener("scroll", schedule, {passive: true});
  window.addEventListener("resize", schedule);
  update();
})();
