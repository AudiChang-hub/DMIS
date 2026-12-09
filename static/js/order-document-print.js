// T-489：網頁版訂購單／個資同意書的列印頁，工具列「列印」按鈕叫出瀏覽器列印。
(() => {
  const button = document.querySelector("[data-order-doc-print]");
  // T-508：文件字型下載完才叫出列印，避免印到退回字型的版面。
  const fontsReady = () => (document.fonts ? document.fonts.ready : Promise.resolve());
  if (button) button.addEventListener("click", () => fontsReady().then(() => window.print()));
})();
