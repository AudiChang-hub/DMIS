// 平板手寫簽名：指標事件繪製，送出前轉成 PNG 放入隱藏欄位。
// T-506：畫布至少 3 倍（最多 4 倍）像素，A4 上的簽名至少約 376 dpi；筆畫粗細以 CSS px 計，畫面與印出的粗細不變。
// 上限和伺服器 decode_signature 一致（長邊 12000、面積 16M 像素）：桌機寬簽名框（1300 多 CSS px）也維持 3 倍，
// 寬 4000 CSS px 以內都不會降到 3 倍以下。
const SIGNATURE_MAX_SIDE = 12000;
const SIGNATURE_MAX_PIXELS = 16000000;
const signatureCanvasRatio = (devicePixelRatio, cssWidth = 0, cssHeight = 0) => Math.min(
  Math.max(devicePixelRatio || 1, 3), 4,
  SIGNATURE_MAX_SIDE / Math.max(cssWidth, cssHeight, 1),
  Math.sqrt(SIGNATURE_MAX_PIXELS / Math.max(cssWidth * cssHeight, 1)));
if (typeof module !== "undefined" && module.exports) module.exports = { signatureCanvasRatio };

(() => {
  if (typeof document === "undefined") return;
  const pad = document.querySelector("[data-signature-pad]");
  const form = document.querySelector("[data-signing-form]");
  if (!pad || !form) return;
  const canvas = pad.querySelector("canvas");
  const hint = pad.querySelector("[data-signature-hint]");
  const value = form.querySelector("[data-signature-value]");
  const scaleField = form.querySelector("[data-signature-scale]");
  const context = canvas.getContext("2d");
  let drawing = false;
  let inked = false;
  let last = null;
  let ratio = 1;

  const resize = () => {
    const rect = canvas.getBoundingClientRect();
    ratio = signatureCanvasRatio(window.devicePixelRatio, rect.width, rect.height);
    canvas.width = Math.min(Math.round(rect.width * ratio), SIGNATURE_MAX_SIDE);
    canvas.height = Math.min(Math.round(rect.height * ratio), SIGNATURE_MAX_SIDE);
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    context.lineCap = "round";
    context.lineJoin = "round";
    context.strokeStyle = getComputedStyle(pad).color;
    context.lineWidth = 2.6;
    inked = false;
    hint.hidden = false;
    showOnDocuments("");
  };

  const point = (event) => {
    const rect = canvas.getBoundingClientRect();
    return { x: event.clientX - rect.left, y: event.clientY - rect.top };
  };

  canvas.addEventListener("pointerdown", (event) => {
    event.preventDefault();
    canvas.setPointerCapture(event.pointerId);
    drawing = true;
    last = point(event);
    context.beginPath();
    context.arc(last.x, last.y, context.lineWidth / 2, 0, Math.PI * 2);
    context.fillStyle = context.strokeStyle;
    context.fill();
    inked = true;
    hint.hidden = true;
  });
  canvas.addEventListener("pointermove", (event) => {
    if (!drawing) return;
    event.preventDefault();
    const events = event.getCoalescedEvents ? event.getCoalescedEvents() : [event];
    for (const item of events) {
      const next = point(item);
      context.beginPath();
      context.moveTo(last.x, last.y);
      context.lineTo(next.x, next.y);
      context.stroke();
      last = next;
    }
  });
  // T-489：放開筆就把目前的簽名帶到上方文件的簽名欄，客人簽完就看得到簽在文件上的樣子（送出前只是預覽）。
  const docSignatures = document.querySelectorAll("[data-doc-signature]");
  const showOnDocuments = (url) => {
    docSignatures.forEach((image) => {
      const hintText = image.parentElement.querySelector("[data-doc-signature-hint]");
      image.hidden = !url;
      if (url) image.src = url; else image.removeAttribute("src");
      if (hintText) hintText.hidden = Boolean(url);
    });
  };
  // 深色主題的筆跡是淺色；蓋到白色文件上要改成黑色（同伺服器存檔時的處理），只保留筆跡透明度。
  const inkOnPaper = () => {
    const copy = document.createElement("canvas");
    copy.width = canvas.width;
    copy.height = canvas.height;
    const copyContext = copy.getContext("2d");
    copyContext.drawImage(canvas, 0, 0);
    copyContext.globalCompositeOperation = "source-in";
    copyContext.fillStyle = "#000";
    copyContext.fillRect(0, 0, copy.width, copy.height);
    return copy.toDataURL("image/png");
  };
  const stop = () => {
    if (drawing && inked && docSignatures.length) showOnDocuments(inkOnPaper());
    drawing = false;
    last = null;
  };
  canvas.addEventListener("pointerup", stop);
  canvas.addEventListener("pointercancel", stop);

  form.querySelector("[data-signature-clear]").addEventListener("click", () => {
    context.clearRect(0, 0, canvas.width, canvas.height);
    inked = false;
    hint.hidden = false;
    showOnDocuments("");
  });

  form.addEventListener("submit", (event) => {
    // 「返回修改」等不需要簽名的按鈕直接送出。
    if (event.submitter && event.submitter.hasAttribute("data-signature-skip")) return;
    if (!inked) {
      event.preventDefault();
      hint.textContent = "請先在此簽名";
      pad.scrollIntoView({ behavior: "smooth", block: "center" });
      return;
    }
    value.value = canvas.toDataURL("image/png");
    // 伺服器依倍率換算「簽名太短」的門檻。
    if (scaleField) scaleField.value = String(ratio);
    form.querySelector("[data-signature-submit]").disabled = true;
  });

  // 旋轉或縮放會清空畫布，避免簽名被拉伸變形。
  let width = canvas.getBoundingClientRect().width;
  window.addEventListener("resize", () => {
    const next = canvas.getBoundingClientRect().width;
    if (Math.abs(next - width) > 1) { width = next; resize(); }
  });
  resize();
})();

// T-467：訂購單版本（新版／舊版）切換後直接重新載入預覽（GET，只讀）；沒有 JS 時按「換成這個版本」。
(() => {
  if (typeof document === "undefined") return;
  const versionForm = document.querySelector("[data-contract-version-form]");
  const picker = document.querySelector("[data-contract-version]");
  if (!versionForm || !picker) return;
  const apply = picker.querySelector("[data-contract-version-apply]");
  if (apply) apply.hidden = true;
  picker.querySelectorAll('input[type="radio"]').forEach((radio) => {
    radio.addEventListener("change", () => versionForm.requestSubmit());
  });
})();
