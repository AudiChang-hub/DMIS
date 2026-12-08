(() => {
  "use strict";

  const toggleForms = (resource, pk) => Array.from(
    document.querySelectorAll("[data-active-quick-toggle]")
  ).filter((form) => (
    form.dataset.activeResource === resource && form.dataset.activePk === String(pk)
  ));

  const updateControl = (form, enabled) => {
    const button = form.querySelector("button[role='switch']");
    const stateInput = form.querySelector("input[name='active']");
    const label = button?.querySelector(".source-active-toggle__label");
    if (!button || !stateInput || !label) return;
    const itemName = form.dataset.activeName || "此項目";
    stateInput.value = enabled ? "0" : "1";
    button.classList.toggle("is-active", enabled);
    button.setAttribute("aria-checked", enabled ? "true" : "false");
    button.setAttribute("aria-label", `${enabled ? "停用" : "啟用"}${itemName}`);
    button.title = `點擊${enabled ? "停用" : "啟用"}`;
    label.textContent = enabled
      ? (form.dataset.enabledLabel || "啟用中")
      : (form.dataset.disabledLabel || "已停用");
    form.closest("tr, article")?.classList.toggle("is-inactive", !enabled);
  };

  // 依狀態分頁的列表：切換後先留在原位，提示重新整理後會移到另一個分頁。
  const markMovedTab = (form, enabled) => {
    const scope = form.closest("[data-status-tab]");
    if (!scope) return;
    const [activeLabel, inactiveLabel] = (scope.dataset.statusTabLabels || "啟用中,已停用").split(",");
    const moved = (scope.dataset.statusTab === "active") !== enabled;
    let note = form.parentElement.querySelector("[data-moved-tab-note]");
    if (!moved) {
      note?.remove();
      return;
    }
    if (!note) {
      note = document.createElement("small");
      note.className = "quick-toggle-moved-note";
      note.dataset.movedTabNote = "";
      note.setAttribute("role", "status");
      form.after(note);
    }
    note.textContent = `重新整理後移到「${enabled ? activeLabel : inactiveLabel}」`;
  };

  // 伺服器沒有回傳筆數時（T-209 各清單），頁籤筆數由前端各加減 1。
  const adjustStatusCounts = (enabled) => {
    const step = (key, delta) => {
      document.querySelectorAll(`[data-status-count="${key}"]`).forEach((node) => {
        const current = Number.parseInt(node.textContent, 10);
        if (!Number.isNaN(current)) node.textContent = Math.max(0, current + delta);
      });
    };
    step("active", enabled ? 1 : -1);
    step("inactive", enabled ? -1 : 1);
  };

  const submitToggle = async (form) => {
    const button = form.querySelector("button[role='switch']");
    const stateInput = form.querySelector("input[name='active']");
    if (!button || !stateInput || button.disabled) return;
    const previousEnabled = stateInput.value === "0";
    if (previousEnabled && form.dataset.confirmOff) {
      if (!window.confirm(form.dataset.confirmOff)) return;
    }

    const controller = new AbortController();
    const timeoutId = window.setTimeout(() => controller.abort(), 12000);
    button.disabled = true;
    button.setAttribute("aria-busy", "true");
    form.classList.add("is-updating");
    try {
      const response = await fetch(form.action, {
        method: "POST",
        body: new FormData(form),
        credentials: "same-origin",
        headers: { "X-Requested-With": "XMLHttpRequest" },
        signal: controller.signal,
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok || !payload.ok) {
        throw new Error(payload.message
          || window.dmisFailure?.fromResponse(response, {what: "使用狀態沒有更新"})
          || "無法更新使用狀態，請重新整理頁面確認後再試一次。");
      }
      toggleForms(payload.resource || form.dataset.activeResource, payload.pk || form.dataset.activePk)
        .forEach((relatedForm) => {
          updateControl(relatedForm, Boolean(payload.active));
          markMovedTab(relatedForm, Boolean(payload.active));
        });
      if (payload.status_counts) {
        Object.entries(payload.status_counts).forEach(([key, value]) => {
          document.querySelectorAll(`[data-status-count="${key}"]`).forEach((node) => {
            node.textContent = value;
          });
        });
      } else if (Boolean(payload.active) !== previousEnabled) {
        adjustStatusCounts(Boolean(payload.active));
      }
      window.dispatchEvent(new CustomEvent("activequicktoggle:changed", { detail: payload }));
    } catch (error) {
      updateControl(form, previousEnabled);
      const message = error.name === "AbortError"
        ? "更新等候逾時，已恢復原本狀態，請再試一次。"
        : (window.dmisFailure?.fromError(error, {what: "使用狀態沒有更新"}) || error.message || "無法更新使用狀態，請重新整理頁面確認後再試一次。");
      window.alert(message);
    } finally {
      window.clearTimeout(timeoutId);
      button.disabled = false;
      button.removeAttribute("aria-busy");
      form.classList.remove("is-updating");
    }
  };

  const resetPendingToggles = () => {
    document.querySelectorAll("[data-active-quick-toggle].is-updating").forEach((form) => {
      const button = form.querySelector("button[role='switch']");
      form.classList.remove("is-updating");
      form.removeAttribute("aria-busy");
      form.dataset.submitting = "false";
      if (!button) return;
      button.removeAttribute("aria-busy");
      button.classList.remove("is-submitting");
      button.removeAttribute("aria-disabled");
      button.disabled = false;
    });
  };

  document.addEventListener("click", (event) => {
    const button = event.target.closest(
      "[data-active-quick-toggle] button[role='switch']"
    );
    if (!button) return;
    event.preventDefault();
    submitToggle(button.form);
  });

  document.addEventListener("submit", (event) => {
    const form = event.target;
    if (!(form instanceof HTMLFormElement) || !form.matches("[data-active-quick-toggle]")) return;
    event.preventDefault();
    submitToggle(form);
  });
  window.addEventListener("pageshow", resetPendingToggles);
})();
