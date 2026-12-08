(() => {
  const show = (url, name, pdf) => {
    const dialog = document.createElement('dialog'); dialog.className = 'document-preview-dialog';
    const close = document.createElement('button'); close.type = 'button'; close.textContent = '關閉預覽'; close.className = 'button ghost';
    const content = document.createElement(pdf ? 'iframe' : 'img'); content.src = url; content.title = name; content.alt = name;
    close.addEventListener('click', () => dialog.close()); dialog.addEventListener('close', () => dialog.remove());
    dialog.append(close, content); document.body.append(dialog); dialog.showModal(); close.focus();
  };
  const scan = () => document.querySelectorAll('a[data-preview-name]:not([data-preview-ready])').forEach(link => {
    link.dataset.previewReady = '1'; const url = new URL(link.href, location.href);
    if (url.origin !== location.origin) return;
    const name = link.dataset.previewName || link.textContent; const pdf = /\.pdf$/i.test(name);
    const image = /\.(jpe?g|png|webp)$/i.test(name);
    if (!pdf && !image) { link.classList.add('document-file-tile'); return; }
    url.searchParams.set('preview', '1');
    // 替換後網址不變，瀏覽器會沿用同頁已載入的舊縮圖（T-128）；用存檔名當版本，換檔就換網址。
    if (link.dataset.previewName) url.searchParams.set('v', link.dataset.previewName);
    const button = document.createElement('button'); button.type = 'button'; button.className = 'document-thumbnail'; button.setAttribute('aria-label', `放大 ${name}`);
    if (image) {
      // T-450：縮圖格只要小圖，向伺服器要 ?size=thumb（長邊 640）；放大與「下載檔案」照舊是原檔。
      // 已指定 card=1／size=view 的連結（車主與證件、附件分頁）維持原本網址。
      const thumb = new URL(url.href);
      if (!thumb.searchParams.has('card') && !thumb.searchParams.has('size')) thumb.searchParams.set('size', 'thumb');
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
    button.addEventListener('click', () => show(url.href, name, pdf));
    const card = document.createElement('div'); card.className = 'document-card';
    const title = document.createElement('span'); title.className = 'document-card-title'; title.textContent = link.dataset.previewLabel || link.textContent;
    link.before(card); card.append(title, button, link);
    link.textContent = '下載檔案'; link.className = 'document-download'; link.setAttribute('download', name);
    link.removeAttribute('target');
  });
  scan(); new MutationObserver(scan).observe(document.body, {childList: true, subtree: true});
  const blobs = new Set();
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
