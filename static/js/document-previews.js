(() => {
  const blobs = new Set();
  // T-470：放大的圖同一頁只下載一次。第一次 fetch 成 blob 留到離開頁面，之後再放大直接用（原檔是 no-store，瀏覽器不會替我們留）。
  const zoomed = new Map();
  const once = url => {
    if (url.startsWith('blob:')) return Promise.resolve(url);
    if (!zoomed.has(url)) {
      zoomed.set(url, fetch(url, {credentials: 'same-origin'})
        .then(response => { if (!response.ok) throw new Error(String(response.status)); return response.blob(); })
        .then(blob => { const local = URL.createObjectURL(blob); blobs.add(local); return local; })
        .catch(() => { zoomed.delete(url); return url; }));
    }
    return zoomed.get(url);
  };
  // original：T-470 放大先看長邊 2000 的版本，旁邊的「查看原圖」在同一個視窗換成原檔（也只下載一次）；Ctrl／⌘ 點擊另開分頁。
  const show = (url, name, pdf, original) => {
    const dialog = document.createElement('dialog'); dialog.className = 'document-preview-dialog';
    const bar = document.createElement('div'); bar.className = 'document-preview-dialog__bar';
    const close = document.createElement('button'); close.type = 'button'; close.textContent = '關閉預覽'; close.className = 'button ghost';
    const content = document.createElement(pdf ? 'iframe' : 'img'); content.title = name; content.alt = name;
    const load = src => { content.setAttribute('aria-busy', 'true'); once(src).then(local => { content.src = local; content.removeAttribute('aria-busy'); }); };
    if (pdf) content.src = url; else load(url);
    bar.append(close);
    if (original) {
      const full = document.createElement('a'); full.href = original; full.target = '_blank'; full.rel = 'noopener';
      full.className = 'button ghost'; full.textContent = '查看原圖';
      full.addEventListener('click', event => {
        if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        event.preventDefault(); load(original); content.alt = `${name}（原圖）`; full.remove(); close.focus();
      });
      bar.append(full);
    }
    close.addEventListener('click', () => dialog.close()); dialog.addEventListener('close', () => dialog.remove());
    dialog.append(bar, content); document.body.append(dialog); dialog.showModal(); close.focus();
  };
  const scan = () => document.querySelectorAll('a[data-preview-name]:not([data-preview-ready])').forEach(link => {
    link.dataset.previewReady = '1'; const url = new URL(link.href, location.href);
    if (url.origin !== location.origin) return;
    const name = link.dataset.previewName || link.textContent; const pdf = /\.pdf$/i.test(name);
    const image = /\.(jpe?g|png|webp)$/i.test(name);
    if (!pdf && !image) { link.classList.add('document-file-tile'); return; }
    url.searchParams.set('preview', '1');
    // 替換後網址不變，瀏覽器會沿用同頁已載入的舊縮圖（T-128）；用存檔名當版本，換檔就換網址。
    // T-470：只取檔名，不同分頁（有的給完整路徑、有的只給檔名）的同一個檔才會是同一個網址，不重複下載。
    if (link.dataset.previewName) url.searchParams.set('v', link.dataset.previewName.split('/').pop());
    const button = document.createElement('button'); button.type = 'button'; button.className = 'document-thumbnail'; button.setAttribute('aria-label', `放大 ${name}`);
    if (image) {
      // T-450：縮圖格只要小圖，向伺服器要 ?size=thumb（長邊 640）；「下載檔案」照舊是原檔。
      // T-470：裁切圖（card=1）也加 size=thumb；已指定 size 的連結維持原本網址。
      const thumb = new URL(url.href);
      if (!thumb.searchParams.has('size')) thumb.searchParams.set('size', 'thumb');
      const img = document.createElement('img'); img.src = thumb.href; img.alt = name; img.loading = 'lazy'; button.append(img);
    }
    else {
      // 可解析的 PDF 才預覽；伺服器標示無法預覽時改成說明，只留下載。
      const frame = document.createElement('iframe'); frame.title = `${name} 第一頁`; frame.loading = 'lazy'; frame.tabIndex = -1; button.append(frame);
      const load = () => { frame.src = `${url.href}#toolbar=0&navpanes=0`; };
      fetch(url.href, {method: 'HEAD', credentials: 'same-origin'}).then(response => {
        if (response.headers.get('X-Document-Preview') !== 'unavailable') { load(); return; }
        const note = document.createElement('span'); note.className = 'document-thumbnail is-unavailable'; note.textContent = '此 PDF 無法預覽，請下載開啟';
        button.replaceWith(note);
      }).catch(load);
    }
    // T-470：放大先看長邊 2000 的版本（裁切圖就是整張裁切圖），「查看原圖」是不帶 card／size 的原檔。
    const zoom = new URL(url.href); const original = new URL(url.href);
    if (image && !zoom.searchParams.has('card') && !zoom.searchParams.has('size')) zoom.searchParams.set('size', 'view');
    ['card', 'c', 'size'].forEach(key => original.searchParams.delete(key));
    button.addEventListener('click', () => show(pdf ? url.href : zoom.href, name, pdf, image ? original.href : ''));
    const card = document.createElement('div'); card.className = 'document-card';
    const title = document.createElement('span'); title.className = 'document-card-title'; title.textContent = link.dataset.previewLabel || link.textContent;
    link.before(card); card.append(title, button, link);
    link.textContent = '下載檔案'; link.className = 'document-download'; link.setAttribute('download', name);
    link.removeAttribute('target');
  });
  scan(); new MutationObserver(scan).observe(document.body, {childList: true, subtree: true});
  document.querySelectorAll('input[type="file"]').forEach(input => {
    // 建單精靈改用 intake-upload.js 的附件卡（T-128），只剩舊車主證件與存摺沿用本機預覽。
    if (input.matches('[data-intake-upload-input]') || !['old_id_front', 'old_id_back', 'old_bankbook'].includes(input.name)) return;
    const previews = document.createElement('div'); previews.className = 'document-card-list upload-previews'; input.after(previews);
    let urls = [];
    input.addEventListener('change', () => {
      urls.forEach(url => { URL.revokeObjectURL(url); blobs.delete(url); }); urls = []; previews.replaceChildren();
      Array.from(input.files || []).forEach(file => {
        const pdf = file.type === 'application/pdf';
        if (!pdf && !['image/jpeg', 'image/png', 'image/webp'].includes(file.type)) return;
        const url = URL.createObjectURL(file); urls.push(url); blobs.add(url);
        const card = document.createElement('div'); card.className = 'document-card';
        const title = document.createElement('span'); title.className = 'document-card-title'; title.textContent = file.name;
        const button = document.createElement('button'); button.type = 'button'; button.className = 'document-thumbnail'; button.setAttribute('aria-label', `預覽 ${file.name}`);
        const content = document.createElement(pdf ? 'iframe' : 'img'); content.src = url; content.alt = file.name; content.title = file.name; content.tabIndex = -1;
        button.append(content); button.addEventListener('click', () => show(url, file.name, pdf));
        const hint = document.createElement('small'); hint.textContent = '預覽，尚未儲存'; card.append(title, button, hint); previews.append(card);
      });
    });
  });
  window.addEventListener('pagehide', () => blobs.forEach(url => URL.revokeObjectURL(url)));
})();
