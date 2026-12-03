// T-402 C-08：首頁「本月至今」摘要卡在頁面出來後才載入，營運總表重算時首頁不用等。
(function () {
  "use strict";
  var card = document.querySelector("[data-home-month]");
  if (!card) return;
  var status = card.querySelector("[data-home-month-status]");
  fetch(card.getAttribute("data-home-month"), { credentials: "same-origin", headers: { "X-Requested-With": "fetch" } })
    .then(function (response) {
      if (!response.ok) throw new Error(String(response.status));
      return response.text();
    })
    .then(function (html) {
      card.innerHTML = html;
      card.setAttribute("aria-busy", "false");
    })
    .catch(function () {
      card.setAttribute("aria-busy", "false");
      card.classList.add("is-error");
      if (status) status.textContent = "本月數字暫時載入不了，請到營運總表查看。";
    });
})();
