/* 共用側邊明細（T-363，從 T-334 原廠代墊的 createDrawer 抽出）：桌機從右側滑出、手機從底部升起。
   - 觸發：<a href="完整頁" data-drawer-open="明細片段網址" data-drawer-title="標題">；沒有 JavaScript 時照 href 換頁，
     按著 Ctrl／⌘／Shift 或中鍵也照常開新分頁。表格列加 data-drawer-row，點列上非互動處＝點列裡的觸發連結。
   - 頂端：標題、「開完整頁 →」（帶同樣的篩選條件；片段根元素有 data-drawer-full 時改用它）與 ×。
   - Esc、×、點明細外關閉，焦點回到觸發的元素；載入失敗時提供「再試一次」與「改開完整頁」。
   - 原廠代墊（manufacturer-advance.js）用 SideDrawer.create() 建自己的一份，同一時間只開一份。 */
(() => {
  "use strict";

  /** 觸發元素 → 開啟參數；純計算，node 測試直接呼叫。 */
  function openerOptions(opener) {
    const data = opener.dataset || {};
    return {
      url: data.drawerOpen || "",
      title: data.drawerTitle || opener.getAttribute?.("aria-label") || (opener.textContent || "").trim(),
      eyebrow: data.drawerEyebrow || "",
      fullUrl: data.drawerFull || opener.getAttribute?.("href") || "",
    };
  }

  /** 點擊是否該交給側邊明細：有修飾鍵或非左鍵時讓瀏覽器照常處理（開新分頁）。 */
  function isPlainClick(event) {
    return !(event.defaultPrevented || event.button > 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey);
  }

  const INTERACTIVE = "a, button, input, label, select, textarea, summary, [role='button']";

  const api = {openerOptions, isPlainClick, INTERACTIVE};
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
    return;
  }

  const instances = new Set();

  function make(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  }

  /**
   * 建一份側邊明細。options：id、eyebrow、title、closeLabel、deniedText、fullLabel（失敗時的連結字）、
   * onClose(state)、findTrigger(trigger)（觸發元素被換掉時找回新的那個）。
   */
  function create(options = {}) {
    const id = options.id || `side-drawer-${instances.size + 1}`;
    const scrim = make("div", "side-drawer-scrim");
    scrim.hidden = true;
    const element = make("aside", `side-drawer${options.className ? ` ${options.className}` : ""}`);
    element.setAttribute("role", "dialog");
    element.setAttribute("aria-modal", "false");
    element.setAttribute("aria-labelledby", `${id}-title`);
    element.setAttribute("inert", "");
    element.dataset.sideDrawer = id;
    const head = make("header", "side-drawer__head");
    const heading = make("div", "side-drawer__heading");
    const eyebrow = make("p", "side-drawer__eyebrow", options.eyebrow || "");
    eyebrow.hidden = !options.eyebrow;
    const title = make("h2", "side-drawer__title", options.title || "明細");
    title.id = `${id}-title`;
    title.tabIndex = -1;
    const full = make("a", "side-drawer__full", "開完整頁 →");
    full.hidden = true;
    heading.append(eyebrow, title, full);
    const closeButton = make("button", "side-drawer__close", "×");
    closeButton.type = "button";
    closeButton.setAttribute("aria-label", options.closeLabel || "關閉明細");
    head.append(heading, closeButton);
    const body = make("div", "side-drawer__body");
    element.append(head, body);
    document.body.append(scrim, element);
    const state = {element, scrim, body, title, opened: false, dirty: false, trigger: null, card: null, url: "",
      openerSelector: options.openerSelector || ""};

    function setFull(url) {
      full.hidden = !url;
      if (url) full.href = url;
      else full.removeAttribute("href");
    }

    async function load(url) {
      state.url = url;
      element.setAttribute("aria-busy", "true");
      element.dataset.state = "loading";
      const skeleton = make("ul", "side-drawer__skeleton");
      skeleton.setAttribute("aria-hidden", "true");
      for (let index = 0; index < 4; index += 1) {
        const row = make("li");
        row.append(make("span"), make("span"));
        skeleton.append(row);
      }
      body.replaceChildren(skeleton);
      try {
        const response = await fetch(url, {credentials: "same-origin", headers: {"X-Requested-With": "XMLHttpRequest"}});
        if (!response.ok) throw Object.assign(new Error("http"), {status: response.status});
        body.innerHTML = await response.text();
        element.dataset.state = "ready";
        // 片段自己知道完整頁（例如原廠代墊切了篩選）：以片段的為準。
        const declared = body.querySelector("[data-drawer-full]")?.dataset.drawerFull;
        if (declared) setFull(declared);
      } catch (error) {
        element.dataset.state = "error";
        const box = make("div", "side-drawer__notice");
        box.setAttribute("role", "alert");
        const denied = error.status === 403 || error.status === 404;
        box.append(make("p", "", denied ? (options.deniedText || "沒有查看這份明細的權限。") : "明細沒有載入成功。"));
        const actions = make("p", "side-drawer__actions");
        if (!denied) {
          const retry = make("button", "button ghost small", "再試一次");
          retry.type = "button";
          retry.addEventListener("click", () => load(url));
          actions.append(retry);
        }
        if (full.href) {
          const fallback = make("a", "", options.fullLabel || "改開完整頁");
          fallback.href = full.href;
          actions.append(fallback);
        }
        box.append(actions);
        body.replaceChildren(box);
      } finally {
        element.removeAttribute("aria-busy");
      }
    }

    state.load = load;
    state.setFull = setFull;
    state.open = (trigger, url, {title: text, eyebrow: eyebrowText, fullUrl} = {}) => {
      instances.forEach((other) => { if (other !== state && other.opened) other.close({restoreFocus: false}); });
      state.trigger = trigger;
      if (text) title.textContent = text;
      if (eyebrowText !== undefined) {
        eyebrow.textContent = eyebrowText;
        eyebrow.hidden = !eyebrowText;
      }
      setFull(fullUrl || "");
      if (!state.opened) {
        element.removeAttribute("inert");
        element.classList.add("is-open");
        scrim.hidden = false;
        state.opened = true;
      }
      load(url);
      title.focus({preventScroll: true});
    };
    state.close = ({restoreFocus = true} = {}) => {
      if (!state.opened) return;
      state.opened = false;
      element.classList.remove("is-open");
      element.setAttribute("inert", "");
      scrim.hidden = true;
      options.onClose?.(state);
      state.dirty = false;
      if (restoreFocus) {
        const target = state.trigger?.isConnected ? state.trigger : options.findTrigger?.(state.trigger);
        target?.focus({preventScroll: true});
      }
    };
    closeButton.addEventListener("click", () => state.close());
    scrim.addEventListener("click", () => state.close());
    instances.add(state);
    return state;
  }

  // 點到明細外（桌機）：關閉，不搶焦點。觸發元素與明細內的換內容會先 preventDefault，這裡就略過。
  document.addEventListener("click", (event) => {
    if (event.defaultPrevented) return;
    // 用事件當下的路徑判斷：按下的按鈕若在處理時被換掉（例如「復原」），仍算在明細裡。
    const path = event.composedPath ? event.composedPath() : [event.target];
    if (path.some((node) => node?.tagName === "DIALOG")) return;
    instances.forEach((state) => {
      if (!state.opened || path.includes(state.element)) return;
      // 點的是這一份的觸發元素：交給觸發處理（換內容），不先關掉。
      if (state.openerSelector && event.target.closest?.(state.openerSelector)) return;
      state.close({restoreFocus: false});
    });
  });

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    if (document.querySelector("dialog[open]")) return; // 先關明細裡開的視窗（例如登記原廠撥款）
    instances.forEach((state) => { if (state.opened) state.close(); });
  });

  // ── 通用觸發：data-drawer-open ────────────────────────────────────────
  let shared = null;

  document.addEventListener("click", (event) => {
    if (!isPlainClick(event)) return;
    let opener = event.target.closest?.("[data-drawer-open]");
    if (!opener) {
      // 整列可點：點到列上的勾選框、按鈕、連結時交給它們自己。
      const row = event.target.closest?.("[data-drawer-row]");
      if (!row || event.target.closest(INTERACTIVE)) return;
      opener = row.querySelector("[data-drawer-open]");
      if (!opener) return;
    }
    event.preventDefault();
    shared = shared || create({
      id: "side-drawer-shared",
      openerSelector: "[data-drawer-open], [data-drawer-row]",
      findTrigger: (trigger) => (trigger ? document.querySelector(`[data-drawer-open="${CSS.escape(trigger.dataset.drawerOpen || "")}"]`) : null),
    });
    const settings = openerOptions(opener);
    shared.open(opener, settings.url, settings);
  });

  window.SideDrawer = {...api, create};
})();
