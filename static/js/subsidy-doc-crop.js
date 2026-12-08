// 補助文件裁切／旋轉（T-451，使用者 2026-12-08 選 B 案）：點「調整裁切／旋轉」→ 載入原圖（?size=view，長邊 2000）
// → 開共用調整視窗（id-crop-editor.js 的 dmisIdCrop.open）→ POST 存參數 → 原地換上這張文件（inplace-regions.js）。
// 舊車主身分證用證件模式（85.6×54、可自動偵測、可「套用並重新辨識」），其他文件用文件模式（自由比例）。原檔不改。
(() => {
  "use strict";

  // 按鈕的 data-* → 調整視窗的設定（不含圖片與回呼），抽出來方便測試。
  function editorOptions(data) {
    const kind = data.cropKind === "document" ? "document" : "card";
    const label = data.cropLabel || "文件";
    return {
      kind,
      params: data.cropParams || null,
      // 證件沒存過參數時，把畫面上的自動偵測結果一起帶去；文件模式不自動偵測。
      autoParams: kind === "card" ? (data.cropAuto || null) : null,
      title: `調整${label}`,
      canRerun: kind === "card" && data.cropRerun === "1",
    };
  }

  if (typeof module !== "undefined" && module.exports) module.exports = {editorOptions};
  if (typeof document === "undefined") return;

  const csrf = () => document.querySelector("[name=csrfmiddlewaretoken]")?.value || "";
  const toast = (level, text) => (window.DMISInplace?.toast ? window.DMISInplace.toast(level, text) : window.alert(text));

  const loadImage = (src, width, height) => new Promise((resolve, reject) => {
    const image = new Image();
    // 載入的是縮圖，裁切參數的 src_w／src_h 要用原圖（已轉正）的尺寸（同 T-423）。
    if (width && height) {
      image.dataset.sourceWidth = width;
      image.dataset.sourceHeight = height;
    }
    image.onload = () => resolve(image);
    image.onerror = () => reject(new Error("讀不到原始照片，請重新整理後再試。"));
    image.src = src;
  });

  async function post(url, fields) {
    const payload = new FormData();
    Object.entries(fields).forEach(([name, value]) => payload.append(name, value));
    const response = await fetch(url, {
      method: "POST", body: payload, credentials: "same-origin",
      headers: {"X-CSRFToken": csrf(), "X-Requested-With": "XMLHttpRequest"},
    });
    const data = await response.json().catch(() => ({ok: false}));
    if (!response.ok || !data.ok) throw new Error(data.error || "儲存失敗，請再試一次。");
    return data;
  }

  function busy(button, on) {
    button.classList.toggle("is-busy", on);
    button.setAttribute("aria-busy", on ? "true" : "false");
    button.disabled = on;
  }

  async function open(button) {
    if (!window.dmisIdCrop || button.disabled) return;
    const data = button.dataset;
    const url = data.cropSaveUrl;
    busy(button, true);
    let image;
    try {
      image = await loadImage(data.cropSrc, data.sourceWidth, data.sourceHeight);
    } catch (error) {
      toast("error", error.message);
      return;
    } finally {
      busy(button, false);
    }
    const options = editorOptions(data);
    window.dmisIdCrop.open({
      ...options,
      image,
      returnFocus: button,
      detect: options.kind === "card" ? async () => (await post(url, {detect: "1"})).crop : null,
      onApply: async (params, {rerun}) => {
        busy(button, true);
        try {
          const result = await post(url, {crop: JSON.stringify(params), rerun: rerun && options.canRerun ? "1" : ""});
          if (result.reload && window.DMISInplace?.reloadInPlace) {
            // 重新辨識可能帶入舊車主姓名、證號或出現「辨識結果與目前資料不同」：整頁更新並回到原位置，訊息由伺服器帶。
            window.DMISInplace.reloadInPlace(button);
            return;
          }
          if (window.DMISInplace?.refresh) await window.DMISInplace.refresh(window.location.href, {source: button});
          else window.location.reload();
          toast("success", result.message || "已套用裁切。");
        } catch (error) {
          if (button.isConnected) busy(button, false);
          toast("error", error.message);
        }
      },
    });
  }

  document.addEventListener("click", event => {
    const button = event.target.closest?.("[data-doc-crop]");
    if (button) open(button);
  });
})();
