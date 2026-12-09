// 共用空狀態（T-480）：JS 產生的空狀態一律用 EmptyState.create()，複製 base.html 的 <template data-empty-state-template>，
// 和伺服器端 {% emptystate %} 同一份結構與樣式；文字一律用 textContent 填，不拼 HTML。
(() => {
  // heading：標題層級 2～4，0 表示用 <p>（放在沒有標題元素的區塊裡）；不給時沿用樣板的 h3（T-486）。
  function create({kind = "none", title, text = "", size = "", live = false, clear = null, action = null, heading = null, doc = document} = {}) {
    const source = doc.querySelector(`template[data-empty-state-template="${kind}"]`);
    if (!source) return null;
    const box = source.content.firstElementChild.cloneNode(true);
    if (size) box.classList.add(size);
    let titleNode = box.querySelector("[data-empty-title]");
    if (heading !== null && [0, 2, 3, 4].includes(heading)) {
      const swapped = doc.createElement(heading ? `h${heading}` : "p");
      swapped.className = titleNode.className;
      swapped.dataset.emptyTitle = "";
      titleNode.replaceWith(swapped);
      titleNode = swapped;
    }
    titleNode.textContent = title;
    const body = box.querySelector("[data-empty-text]");
    if (text) body.textContent = text; else body.remove();
    const actions = doc.createElement("div");
    actions.className = "empty-state__actions";
    // clear：{href, label} 換頁清除；{input, label} 清空頁面上的搜尋框。
    if (clear) {
      const control = doc.createElement(clear.href ? "a" : "button");
      control.className = "button ghost small";
      control.textContent = clear.label || "清除篩選";
      if (clear.href) { control.href = clear.href; control.dataset.emptyClear = ""; Object.assign(control.dataset, clear.data || {}); }
      else { control.type = "button"; control.dataset.emptyClearFor = clear.input; }
      actions.append(control);
    }
    if (action) {
      const link = doc.createElement("a");
      link.className = `button ${action.style || "secondary"} small`;
      link.href = action.href; link.textContent = action.label;
      actions.append(link);
    }
    if (actions.children.length) box.append(actions);
    if (live) { box.setAttribute("role", "status"); box.setAttribute("aria-live", "polite"); box.setAttribute("aria-atomic", "true"); }
    return box;
  }

  // 「清除搜尋」按鈕：清空指定的搜尋框、觸發 input 讓頁面原本的搜尋重算，焦點回到搜尋框。
  document.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-empty-clear-for]");
    if (!button) return;
    const input = document.querySelector(button.dataset.emptyClearFor);
    if (!input) return;
    input.value = "";
    input.dispatchEvent(new Event("input", {bubbles: true}));
    input.focus();
  });

  window.EmptyState = {create};
})();
