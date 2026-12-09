// T-506：已簽文件的快照列印頁。取回簽署當下凍結的快照（同源、帶登入），只在瀏覽器端組合：
// 依勾選的聯別留下 <article>、多份接在一起放進 iframe srcdoc；按「列印」只印 iframe 裡的文件，不印工具列。
// 伺服器不重新產生、不改快照。內嵌樣式不同的（跨 CSS 改版才簽第二份）不合併，各自一個框和一個列印按鈕。
(() => {
  "use strict";

  // main 底下依序是：具名頁面的 <style>（訂購單每聯一個）與 <article>；只留勾選的聯別（keep 空＝全留）和它前面的樣式。
  const pickNodes = (children, keep) => {
    const nodes = [];
    let pending = [];
    Array.from(children).forEach((node) => {
      if (node.tagName === "STYLE") { pending.push(node); return; }
      if (node.tagName !== "ARTICLE") return;
      const kept = !keep.length || keep.some((key) => node.classList.contains(`order-doc--${key}`));
      if (kept) nodes.push(...pending, node);
      pending = [];
    });
    return nodes;
  };

  // 依內嵌樣式分組（照第一次出現的順序），同一組維持勾選的順序；樣式相同就全部放進同一個列印框。
  const groupByStyle = (parts) => {
    const groups = [];
    parts.forEach((part) => {
      let group = groups.find((item) => item.style === part.style);
      if (!group) { group = { style: part.style, nodes: [], labels: [] }; groups.push(group); }
      group.nodes.push(...part.nodes);
      group.labels.push(part.label);
    });
    return groups;
  };

  // T-508：快照只記字型家族名（存檔 HTML 不引用外部資源）；列印框另外連結文件字型的 @font-face，和網頁、存檔 PDF 用同一份字型。
  const fontsLink = (href) => (href
    ? `<link rel="stylesheet" href="${String(href).replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;")}">`
    : "");

  const documentHtml = (group, title, fontsHref) => [
    '<!DOCTYPE html><html lang="zh-Hant"><head><meta charset="utf-8">',
    `<title>${String(title).replace(/&/g, "&amp;").replace(/</g, "&lt;")}</title>${fontsLink(fontsHref)}<style>${group.style}</style></head>`,
    '<body class="order-doc-print order-doc-print--screen"><main class="order-doc-stack">',
    group.nodes.map((node) => node.outerHTML).join(""),
    "</main></body></html>",
  ].join("");

  const api = { pickNodes, groupByStyle, documentHtml };
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
    return;
  }

  const root = document.querySelector("[data-signed-print]");
  const data = document.getElementById("signed-print-sources");
  if (!root || !data) return;
  const sources = JSON.parse(data.textContent);
  const status = root.querySelector("[data-signed-print-status]");
  const framesHolder = root.querySelector("[data-signed-print-frames]");
  const firstButton = document.querySelector("[data-signed-print-button]");
  const fontsHref = root.dataset.fontsHref || "";
  const parser = new DOMParser();

  const blankStyle = () => {
    const template = document.getElementById("signed-print-blank-style");
    const style = template && template.content.querySelector("style");
    return style ? style.textContent : "";
  };

  const loadSnapshot = async (source) => {
    const response = await fetch(source.url, { credentials: "same-origin", cache: "no-store" });
    if (!response.ok) throw new Error(`${source.label}：${response.status}`);
    const doc = parser.parseFromString(await response.text(), "text/html");
    const style = doc.head.querySelector("style");
    const main = doc.querySelector("main");
    if (!style || !main) throw new Error(`${source.label}：內容不完整`);
    return { style: style.textContent, nodes: pickNodes(main.children, source.keep || []), label: source.label };
  };

  const loadBlank = (source) => {
    const template = document.getElementById(`signed-print-blank-${source.index}`);
    const holder = document.createElement("div");
    holder.append(template.content.cloneNode(true));
    return { style: blankStyle(), nodes: pickNodes(holder.children, []), label: source.label };
  };

  // 高度跟著文件內容撐開，框本身不捲動。
  const fit = (frame) => {
    const doc = frame.contentDocument;
    if (doc && doc.documentElement) frame.style.height = `${doc.documentElement.scrollHeight}px`;
  };

  // 框內的文件字型下載完才叫出列印（字型換上後高度可能改變，順便重新撐開）。
  const frameFontsReady = (frame) => {
    const fonts = frame.contentDocument && frame.contentDocument.fonts;
    return fonts ? fonts.ready : Promise.resolve();
  };

  const printFrame = (frame) => frameFontsReady(frame).then(() => {
    fit(frame);
    frame.contentWindow.focus();
    frame.contentWindow.print();
  });

  const render = (groups) => {
    framesHolder.replaceChildren();
    const frames = groups.map((group, index) => {
      const frame = document.createElement("iframe");
      // 不給 allow-scripts：快照裡本來就沒有 script，框內也不能執行任何東西；allow-modals 才叫得出列印視窗。
      frame.setAttribute("sandbox", "allow-same-origin allow-modals");
      frame.className = "signed-print__frame";
      frame.title = groups.length > 1 ? `第 ${index + 1} 份：${group.labels.join("、")}` : "已簽署文件";
      frame.addEventListener("load", () => {
        fit(frame);
        frameFontsReady(frame).then(() => fit(frame));
      });
      frame.srcdoc = documentHtml(group, document.title, fontsHref);
      if (groups.length > 1) {
        const heading = document.createElement("h2");
        heading.className = "signed-print__group";
        heading.textContent = `第 ${index + 1} 份：${group.labels.join("、")}（簽署時的版面不同，需分開列印）`;
        framesHolder.append(heading);
      }
      framesHolder.append(frame);
      return frame;
    });
    window.addEventListener("resize", () => frames.forEach(fit));
    firstButton.disabled = false;
    firstButton.addEventListener("click", () => printFrame(frames[0]));
    if (frames.length > 1) {
      firstButton.textContent = "列印第 1 份";
      let previous = firstButton;
      frames.slice(1).forEach((frame, offset) => {
        const button = firstButton.cloneNode(false);
        button.textContent = `列印第 ${offset + 2} 份`;
        button.addEventListener("click", () => printFrame(frame));
        previous.after(button);
        previous = button;
      });
    }
    status.textContent = groups.length > 1
      ? "簽署時的版面不同，已分成幾份，請逐一按列印。"
      : "文件已就緒，按「列印」。";
    status.classList.add("is-ready");
  };

  (async () => {
    try {
      const parts = await Promise.all(sources.map((source) => (
        source.kind === "snapshot" ? loadSnapshot(source) : Promise.resolve(loadBlank(source))
      )));
      const groups = groupByStyle(parts);
      if (!groups.length) {
        status.textContent = "沒有可以列印的文件。";
        return;
      }
      render(groups);
    } catch (error) {
      status.textContent = `簽署文件載入失敗（${error.message}），請重新整理頁面再試一次；持續發生請通知系統管理員。`;
      status.classList.add("is-error");
    }
  })();
})();
