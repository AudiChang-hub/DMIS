// 補助方案：同一互斥群組（例如環保局的新購／汰舊）只能勾一個；換油車／電動車時只顯示適用的方案。
(() => {
  const picker = document.querySelector("[data-subsidy-picker]");
  if (!picker) return;
  const labels = [...picker.querySelectorAll("label[data-subsidy-kind]")];
  picker.addEventListener("change", event => {
    const box = event.target;
    const group = box.closest("label")?.dataset.subsidyGroup;
    if (!box.checked || !group) return;
    labels.forEach(label => {
      const other = label.querySelector("input");
      if (other !== box && label.dataset.subsidyGroup === group) other.checked = false;
    });
  });
  const energy = document.getElementById("id_vehicle_energy_type");
  const applyKind = () => {
    if (!energy || !energy.value) return;
    const kind = energy.value === "gas" ? "gas" : "electric";
    labels.forEach(label => {
      const fits = !label.dataset.subsidyKind || label.dataset.subsidyKind === kind;
      label.hidden = !fits;
      if (!fits) label.querySelector("input").checked = false;
    });
  };
  energy?.addEventListener("change", applyKind);
  applyKind();
})();
// 補助「其他」：勾選才顯示名稱欄位；取消勾選清空，避免送出看不見的名稱。
(() => {
  const toggle = document.querySelector("[data-subsidy-other-toggle]");
  const box = document.querySelector("[data-subsidy-other]");
  if (!toggle || !box) return;
  const input = box.querySelector("input");
  toggle.addEventListener("change", () => {
    box.hidden = !toggle.checked;
    if (toggle.checked) input?.focus();
    else if (input) { input.value = ""; input.dispatchEvent(new Event("input", { bubbles: true })); }
  });
})();
(() => {
  const byId = id => document.getElementById(id);
  const orderFormConfig = JSON.parse(byId("order-form-config").textContent);
  const sourceType = byId("id_source_type");
  const ownerType = byId("id_owner_type");
  const paymentType = byId("id_payment_type");
  // 有沒有汰舊看補助方案是否勾到汰舊類（使用者 2026-10-22 T-80），不再有「是否有汰舊」選單與汰舊勾選。
  const tradeInChoices = [...document.querySelectorAll("[data-subsidy-trade-in] input")];
  const installmentInputs = [
    byId("id_installment_company"),
    byId("id_installment_periods"),
    byId("id_installment_opening_fee"),
    byId("id_installment_monthly"),
  ].filter(Boolean);
  const installmentPlanEndpoint = orderFormConfig.urls.installment_plan_options;
  const vehiclePriceEndpoint = orderFormConfig.urls.vehicle_price_options;
  const installmentPlanHint = byId("installment-plan-hint");
  const plateChoice = byId("id_plate_choice");
  const deliveryMethod = byId("id_delivery_method");
  const vehicleModel = byId("id_vehicle_model");
  const vehiclePrice = byId("id_vehicle_price");
  const vehiclePriceGuidanceTitle = byId("vehicle-price-guidance-title");
  const vehiclePriceGuidanceDetail = byId("vehicle-price-guidance-detail");
  const vehicleEnergyType = byId("id_vehicle_energy_type");
  const color = byId("id_color");
  const vehicleRateData = JSON.parse(byId("vehicle-rate-data").textContent);
  const accessoryProductData = JSON.parse(byId("accessory-product-data").textContent);
  const registrationDate = byId("id_registration_date");
  const insurancePeriod = byId("id_compulsory_insurance_period");
  const plateSelectionFee = byId("id_plate_selection_fee");
  const lienRegistrationFee = byId("id_lien_registration_fee");
  const calculatedRegistrationTotal = byId("id_registration_calculated_total");
  const actualPlateInsuranceFee = byId("id_plate_insurance_fee");
  // 牌險費留空＝照系統試算（使用者 2026-10-19）：試算值不填進欄位，送出時仍是空白。
  // 客人看得到建單畫面，欄位與訂金頁都不顯示試算金額（使用者 2026-10-20）；試算值只留給優惠前總價使用。
  function setPlateEstimate(value) {
    actualPlateInsuranceFee.dataset.estimate = value == null ? "" : String(value);
  }
  function plateEstimate() {
    const value = actualPlateInsuranceFee.dataset.estimate;
    return value ? Number(value) : null;
  }
  // 優惠前總價用：有填照填的，留空用試算值（訂金頁合計不含留空的牌險）。
  function plateAmountForTotals() {
    if (actualPlateInsuranceFee.value !== "") return Number(actualPlateInsuranceFee.value) || 0;
    const estimate = plateEstimate() || 0;
    // 配件贈送強制險（T-309）：牌險費留空時扣掉強制險，與伺服器 services/compulsory_gift.py 同一算法。
    // 這個值只用在建單精靈的優惠預覽，所以只在建單時扣。訂單頁沒有優惠預覽、用不到這個值：伺服器帶入的試算值
    // （data-estimate）在油車載入時會被 calculateRegistrationFee() 覆蓋成完整試算合計（沒扣強制險），不是扣過的值；
    // 訂單頁的牌險費由伺服器依配件重算（services/compulsory_gift.py refresh_auto_plate_fee）。
    if (!editingOrderId && compulsoryInsuranceGifted()) {
      return Math.max(estimate - (Number(byId("id_compulsory_insurance_fee")?.value) || 0), 0);
    }
    return estimate;
  }
  function compulsoryInsuranceGifted() {
    return [...document.querySelectorAll("[data-accessory-row]")].some(row => (
      !row.classList.contains("is-pending-delete")
      && Boolean(accessoryProductData[row.querySelector('[name$="-accessory_product"]')?.value]?.compulsory_insurance)
    ));
  }
  const gasCalculator = byId("gas-registration-calculator");
  const nonGasMessage = byId("non-gas-registration-message");
  const rateSummary = byId("registration-rate-summary");
  const idFront = byId("id_id_front");
  const idBack = byId("id_id_back");
  const ocrStatus = byId("ocr-status");
  const ocrStatusTitle = byId("ocr-status-title");
  const ocrMessage = byId("ocr-message");
  const ocrButton = byId("run-id-ocr");
  const ocrConfirmationFields = [
    ...document.querySelectorAll("[data-ocr-confirmation-fields]")
  ];
  const orderForm = byId("order-form");
  const draftId = byId("draft-id");
  const editingOrderId = byId("editing-order-id").value;
  const completedRegistrationInputs = [vehicleModel, registrationDate, insurancePeriod, plateSelectionFee, lienRegistrationFee];
  // 微電車一律三年（T-339）：舊單存的一年載入時會顯示三年，比對「計費條件有沒有改」時視同三年，保留完成時的牌險。
  const completedRegistrationBasis = orderForm.dataset.completedCorrection
    ? JSON.stringify(completedRegistrationInputs.map(input => (
      input === insurancePeriod && vehicleEnergyType.value === "micro_electric" ? "3" : input.value))) : null;
  const completedFeeFields = ["id_registration_plate_fee", "id_registration_license_fee", "id_registration_inspection_fee",
    "id_road_maintenance_fee", "id_license_tax_fee", "id_compulsory_insurance_fee", "id_registration_calculated_total"];
  const completedFeeValues = completedFeeFields.map(id => byId(id).value);
  const completedActualPlateFee = actualPlateInsuranceFee.value;
  const draftRevision = byId("draft-revision");
  const draftStatus = byId("draft-status");
  const draftStatusMessage = byId("draft-status-message");
  const draftDeleteForm = byId("draft-delete-form");
  // T-433 A-15：手機精靈另有頁底的「刪除這份草稿」；出現、停用與「刪除中…」都和操作列那顆一起處理，各自還原原本的字。
  const draftDeleteButtons = [...document.querySelectorAll(".draft-delete-button")];
  draftDeleteButtons.forEach(button => { button.dataset.label = button.textContent; });
  const editingPresence = byId("editing-presence");
  const validationSummary = byId("form-validation-summary");
  const collaborationStatus = byId("collaboration-status");
  const fieldVersionsInput = byId("field-versions");
  const conflictPanel = byId("field-conflict");
  const conflictMessage = byId("field-conflict-message");
  const progressLinks = [...document.querySelectorAll("#form-progress a")];
  const progressSections = progressLinks.map(link => byId(link.hash.slice(1)));
  let ocrRunning = false;
  let ocrRequestVersion = 0;
  let currentOcrJobId = null;
  let ocrPollTimer = null;
  let pendingOcrResult = null;
  let draftTimer = null;
  // 草稿存檔遇到系統更新中（502／503／504 沒有查修編號）或斷線時，比照訂單頁 T-461 每 15 秒自動補存（T-472）。
  let draftRetryTimer = null;
  const failureCopy = () => window.dmisFailure;
  // T-490：request-failure.js 在 base.html 是 defer，本檔是同步腳本、一執行就查適用售價；回應比 defer 腳本先到時
  // window.dmisFailure 還不存在。DOMContentLoaded 在所有 defer 腳本執行完才觸發，進頁就發的請求讀回應前先等它。
  const failureCopyReady = window.dmisFailure || document.readyState !== "loading"
    ? Promise.resolve()
    : new Promise(resolve => document.addEventListener("DOMContentLoaded", resolve, {once: true}));
  // T-397 A-16：還沒有草稿時，等使用者真的動手（打字、選取、按按鈕）才開始自動存；
  // 載入時程式帶入車價等值也會觸發 input／change（isTrusted 為 false），不該因此留下空草稿。
  let draftUserEdited = Boolean(draftId.value);
  ["input", "change", "click"].forEach(type => orderForm.addEventListener(type, event => {
    if (!event.isTrusted) return;
    if (type === "click" && !event.target.closest?.("button, [role='button'], [role='option']")) return;
    draftUserEdited = true;
  }, true));
  let draftSaving = false;
  let draftQueued = false;
  let currentPriceRecommendation = null;
  let vehiclePriceRequestController = null;
  let submittingOrder = false;
  let editFormDirty = false;
  let collaborationSocket = null;
  let collaborationReconnectTimer = null;
  let collaborationReconnectDelay = 1000;
  let collaborationPingTimer = null;
  let collaborationConflict = null;
  let applyingRemoteValue = false;
  const photoDirty = {id_front: false, id_back: false};
  const photoVersion = {id_front: 0, id_back: 0};
  // 證件裁切（T-190）：自動偵測結果留著給調整視窗的「自動偵測」直接用，不必再問伺服器。
  const autoCrop = {id_front: null, id_back: null};
  // T-194：已送出自動偵測的照片版本，同一張照片只偵測一次；換照片後舊結果作廢。
  const autoCropPending = {id_front: null, id_back: null};
  // T-198：證件規則（本國身分證／居留證）換了就作廢進行中的偵測；已存的自動參數重算後要存回。
  let cropRuleVersion = 0;
  const persistAutoCrop = {id_front: false, id_back: false};
  // 其他附件（存摺、舊車主證件、分期表、補充檔案）：選檔後只隨草稿上傳一次，存好就不再重送。
  const intakeFileVersion = new Map();
  const heldFileInputs = new Set();
  let resumingSubmit = false;
  const collaborativeFields = new Map();
  const collaborativeTimers = new Map();
  const remotePresences = new Map();
  const collaborationClientId = (
    sessionStorage.getItem("order-collaboration-client-id")
    || `${crypto.randomUUID?.() || Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`
  );
  sessionStorage.setItem("order-collaboration-client-id", collaborationClientId);
  let currentActiveSection = "source";
  const wizardStep = orderForm.querySelector("[name=_wizard_step]")?.value || "";

  function hasSelectedPhoto(input) {
    const clearButton = document.querySelector(`[data-clear-file="${input.id}"]`);
    return Boolean(input.files.length || clearButton?.dataset.existingPhoto === "1");
  }

  function hasIdentityValues() {
    return [
      byId("id_owner_name"),
      byId("id_owner_id_number"),
      byId("id_owner_birth_date"),
      byId("id_owner_address"),
    ].some(input => input?.value.trim());
  }

  function recordIdCheck(state, message = "") {
    const check = byId("id-check");
    if (!check) return;
    if (state === "review") {
      check.value = "passed";
      byId("id-check-error").value = "";
    } else if (state === "manual") {
      check.value = "failed";
      byId("id-check-error").value = message.replace(/\s*(可重新拍攝|請稍後重新辨識).*$/, "");
    } else if (["upload", "incomplete", "processing"].includes(state)) {
      check.value = "";
      byId("id-check-error").value = "";
    }
  }

  // 證件為選填（使用者 2026-10-14）：辨識有結果（通過、失敗或已載入資料）之前不能勾「已人工核對」，但不擋下一步。
  function updateVerifyLock(state) {
    const ready = !["local", "foreign"].includes(ownerType.value) || ["review", "manual", "existing"].includes(state);
    const verify = byId("id_id_verified");
    if (verify) {
      verify.disabled = !ready;
      if (!ready) verify.checked = false;
    }
    byId("id-verify-box")?.classList.toggle("is-locked", !ready);
    const hint = byId("id-verify-hint");
    if (hint) {
      hint.hidden = ready;
      hint.textContent = state === "processing" ? "證件辨識中，完成後才能勾選。" : "證件為選填；上傳正反面並辨識完成後才能勾選。";
    }
  }

  function setOcrState(state, options = {}) {
    recordIdCheck(state, options.message || "");
    updateVerifyLock(state);
    const supportsOcr = ["local", "foreign"].includes(ownerType.value);
    // 證件為選填：沒上傳也要能直接填寫；只有辨識中暫時收起，避免手填內容被辨識結果覆蓋。
    const revealFields = !supportsOcr || state !== "processing";
    ocrConfirmationFields.forEach(element => { element.hidden = !revealFields; });
    if (!supportsOcr) {
      ocrStatus.hidden = true;
      return;
    }

    const states = {
      upload: {
        className: "ocr-status waiting",
        title: ownerType.value === "foreign" ? "可上傳居留證正反面（選填）" : "可上傳身分證正反面（選填）",
        message: "上傳後會自動帶入下方資料；沒有證件也可以直接填寫。",
        button: "",
      },
      incomplete: {
        className: "ocr-status waiting",
        title: "還差一張證件照片",
        message: "正反面備齊後會自動開始辨識；也可以直接填寫下方欄位。",
        button: "",
      },
      processing: {
        className: "ocr-status loading",
        title: "正在辨識證件資料",
        message: "會先自動轉正、裁出卡片再辨識；完成後會通知您回來核對，可繼續填寫其他區塊。",
        button: "",
      },
      review: {
        className: options.warning ? "ocr-status warning" : "ocr-status success",
        title: "辨識完成，請核對資料",
        message: options.message || "請逐項對照證件照片，確認姓名、證號、生日與戶籍地址。",
        button: "重新辨識",
      },
      manual: {
        className: "ocr-status error",
        title: "無法完成自動辨識",
        message: options.message || "您可以重新拍攝，或直接人工填寫下方欄位。",
        button: "重新辨識",
      },
      existing: {
        className: "ocr-status success",
        title: "證件資料已載入",
        message: "請對照已保存的證件照片核對內容。",
        button: "",
      },
    };
    const config = states[state];
    ocrStatus.hidden = false;
    ocrStatus.className = config.className;
    ocrStatus.classList.toggle("is-floating-processing", state === "processing");
    ocrStatus.dataset.state = state;
    ocrStatusTitle.textContent = config.title;
    ocrMessage.textContent = config.message;
    ocrButton.hidden = !config.button;
    if (config.button) ocrButton.textContent = config.button;
  }

  function refreshOcrEntryState() {
    if (!["local", "foreign"].includes(ownerType.value)) {
      updateVerifyLock("existing");
      return;
    }
    if (ocrRunning || pendingOcrResult) return;
    if (hasIdentityValues()) {
      setOcrState("existing");
      return;
    }
    if (idFront.files.length && idBack.files.length) {
      runIdOcr();
      return;
    }
    const photoCount = Number(hasSelectedPhoto(idFront)) + Number(hasSelectedPhoto(idBack));
    if (photoCount === 2) {
      // 只剩已保存的照片時不自動送辨識（避免每次開頁都辨識一次）；需要時按「重新辨識」。
      setOcrState("manual", {message: "已保存的證件照片可按「重新辨識」再辨識一次；也可直接人工填寫下方欄位。"});
      return;
    }
    setOcrState(photoCount === 0 ? "upload" : "incomplete");
  }

  function setActiveSection(sectionId) {
    if (sectionId === currentActiveSection && document.querySelector("#form-progress a.active")) return;
    currentActiveSection = sectionId;
    progressLinks.forEach(link => {
      const active = link.hash === `#${sectionId}`;
      link.classList.toggle("active", active);
      if (active) {
        link.setAttribute("aria-current", "step");
        link.scrollIntoView({behavior: "smooth", block: "nearest", inline: "center"});
      } else {
        link.removeAttribute("aria-current");
      }
    });
  }

  let progressFrame = null;
  function updateActiveSection() {
    if (orderForm.hasAttribute('data-workspace-save') || !progressSections.length) return;
    progressFrame = null;
    const marker = Math.min(window.innerHeight * 0.32, 230);
    let activeSection = progressSections[0];
    for (const section of progressSections) {
      if (section.getBoundingClientRect().top <= marker) activeSection = section;
    }
    setActiveSection(activeSection.id);
  }

  window.addEventListener("scroll", () => {
    if (!progressFrame) progressFrame = requestAnimationFrame(updateActiveSection);
  }, {passive: true});
  progressLinks.forEach(link => {
    link.addEventListener("click", () => setActiveSection(link.hash.slice(1)));
  });
  updateActiveSection();

  // 網路平台訂單車款由平台收：不選付款方式、車價為 0（使用者 2026-10-15）。
  const isPlatformOrder = () => sourceType?.value === "platform";
  // 代交車、中獎車（T-320）：只能本店單、付款固定現金、車價 0（車價收入與車輛成本固定 0，不計業績）。
  const transactionType = byId("id_transaction_type");
  const isNonPerformance = () => ["proxy_delivery", "prize"].includes(transactionType?.value);
  // 中古車（T-443）：車型、車色改打字，只能本店單；選單車型、車色收起且不必填。
  const isUsedVehicle = () => transactionType?.value === "used";
  const noVehiclePrice = () => isPlatformOrder() || isNonPerformance();
  let sourceWasPlatform = noVehiclePrice();
  function syncUsedVehicleFields() {
    const used = isUsedVehicle();
    showConditional("used-vehicle", used);
    showConditional("new-vehicle", !used);
    // 中古車沒有汰舊與補助（T-443）：收起「汰舊與補助」並清掉已勾的補助，免得送出被擋。
    showConditional("subsidy", !used);
    document.querySelectorAll("[data-after-subsidy]").forEach(number => {
      if (!number.dataset.stepBase) number.dataset.stepBase = number.textContent.trim();
      const base = Number(number.dataset.stepBase);
      // 精靈一次只顯示一段，不用改號；其他頁面收起「汰舊與補助」時後面的段落往前補一號。
      const hidden = used && !document.querySelector("[data-wizard-panel]");
      number.textContent = String(hidden ? base - 1 : base);
    });
    // 中古車訂金也不能刷卡（T-464）：建單／精靈的訂金付款方式拿掉「刷卡」，原本選刷卡就改回「請選擇」；切回其他交易類型放回。
    const depositMethod = byId("id_deposit_method");
    if (DmisPaymentMethods.syncMethodSelect(depositMethod, {usedVehicle: used})) {
      depositMethod.dispatchEvent(new Event("change", {bubbles: true}));
    }
    if (used) {
      document.querySelectorAll('input[name="subsidy_programs"]:checked, #subsidy-other-toggle:checked').forEach(input => {
        input.checked = false;
        input.dispatchEvent(new Event("change", {bubbles: true}));
      });
      const other = byId("id_subsidy_other");
      if (other && other.value) { other.value = ""; other.dispatchEvent(new Event("input", {bubbles: true})); }
    }
    [vehicleModel, byId("id_color")].filter(Boolean).forEach(select => {
      if (!select.dataset.usedRequired) select.dataset.usedRequired = select.required ? "1" : "0";
      select.required = !used && select.dataset.usedRequired === "1";
    });
  }
  function lockStoreSource() {
    if (!sourceType) return;
    const locked = isNonPerformance() || isUsedVehicle();
    [...sourceType.options].forEach(option => { option.disabled = locked && option.value !== "store"; });
    if (locked && sourceType.value !== "store") {
      sourceType.value = "store";
      sourceType.dispatchEvent(new Event("change", {bubbles: true}));
    }
  }

  function showConditional(name, show) {
    document.querySelectorAll(`[data-conditional="${name}"]`).forEach(el => el.hidden = !show);
  }

  // 本店單選的是承辦人員，車行／網路平台才是來源名稱（使用者 2026-10-16）。
  function syncSourceCopy() {
    const source = byId("id_source");
    if (!source || !sourceType) return;
    const kind = sourceType.value === "store" ? "store" : "other";
    // 伺服器已依目前來源渲染（含站內文案設定），沒換類型就不覆寫。
    if (source.dataset.sourceCopyKind === kind) return;
    source.dataset.sourceCopyKind = kind;
    const label = source.closest("[data-field-container]")?.querySelector("label");
    const labelText = label && [...label.childNodes].find(node => node.nodeType === Node.TEXT_NODE);
    if (labelText) labelText.nodeValue = source.getAttribute(`data-${kind}-label`);
    const placeholder = source.getAttribute(`data-${kind}-placeholder`);
    source.dataset.searchPlaceholder = placeholder;
    const searchInput = byId("id_source-search");
    if (searchInput) searchInput.placeholder = placeholder;
    const help = byId("id_source_help");
    if (help) help.textContent = source.getAttribute(`data-${kind}-help`);
  }

  function numericValue(input) {
    return Number(input?.value || 0);
  }

  // 分期價格＝付款方式明細裡「分期」各筆的合計；舊單沒有明細時就是車價（同 SalesOrder.installment_split_amount）。
  function installmentPrice() {
    let rows = [];
    try { rows = JSON.parse(byId("id_payment_splits")?.value || "[]"); if (typeof rows === "string") rows = JSON.parse(rows); } catch (error) { rows = []; }
    if (!Array.isArray(rows) || !rows.length) return Number(vehiclePrice.value || 0);
    return rows.filter(row => row && row.method === "installment").reduce((sum, row) => sum + (Number(row.amount) || 0), 0);
  }
  const installmentPicker = DmisInstallmentPicker.create({
    endpoint: installmentPlanEndpoint, vehicleModel, paymentType,
    orderId: editingOrderId, hint: installmentPlanHint, installmentPrice,
    monthlyRequired: () => vehicleEnergyType.value === "micro_electric",  // T-521：微電車自訂分期每期金額必填、不帶預設
  });
  const loadInstallmentPlanOptions = options => installmentPicker.load(options);

  function formatMoney(value) {
    return `$${Number(value).toLocaleString("zh-TW", {maximumFractionDigits: 0})}`;
  }

  function updateVehiclePriceAdjustmentState() {
    // 成交價與建議不同時不再提示相差金額或要求原因（使用者 2026-10-21 T-39），只留標題。
    const entered = vehiclePrice.value === "" ? null : Number(vehiclePrice.value);
    const differs = currentPriceRecommendation !== null
      && entered !== null
      && entered !== Number(currentPriceRecommendation.price);
    vehiclePriceGuidanceDetail.hidden = differs;
    if (!differs && currentPriceRecommendation) {
      vehiclePriceGuidanceDetail.textContent = vehiclePrice.disabled ? "已套用車型售價；如需調整成交條件，請在備註說明，由店內人員核對。" : "已套用售價版本；成交價不同時直接修改即可。";
    }
  }

  async function loadVehiclePrice({force = false} = {}) {
    vehiclePriceRequestController?.abort();
    currentPriceRecommendation = null;
    if (noVehiclePrice()) {
      if (vehiclePrice.value !== "0") {
        vehiclePrice.value = "0";
        vehiclePrice.dispatchEvent(new Event("input", {bubbles: true}));
      }
      updateVehiclePriceAdjustmentState();
      return;
    }
    if (!vehicleModel.value) {
      vehiclePriceGuidanceTitle.textContent = "請先選擇車型";
      vehiclePriceGuidanceDetail.textContent = "選擇後會依付款方式帶入訂單日適用售價。";
      updateVehiclePriceAdjustmentState();
      return;
    }
    vehiclePriceGuidanceTitle.textContent = "正在確認適用售價…";
    vehiclePriceGuidanceDetail.textContent = "系統會依訂單日與付款方式選擇最新有效版本。";
    vehiclePriceRequestController = new AbortController();
    const {signal} = vehiclePriceRequestController;
    try {
      const params = new URLSearchParams({
        vehicle_model: vehicleModel.value,
        payment_type: paymentType.value,
      });
      if (editingOrderId) params.set("order_id", editingOrderId);
      const response = await fetch(`${vehiclePriceEndpoint}?${params}`, {signal});
      await failureCopyReady;
      if (signal.aborted) return;
      const data = await failureCopy().readJson(response);
      if (!response.ok) throw new Error(data.error || failureCopy().fromResponse(response, {what: "讀不到售價版本"}) || "無法讀取售價版本");
      if (!data.version || data.recommended_price === null) {
        vehiclePriceGuidanceTitle.textContent = "此車型目前沒有可帶入的售價";
        vehiclePriceGuidanceDetail.textContent = "請先至車型資料建立售價版本，或由人員直接輸入成交車價。";
        updateVehiclePriceAdjustmentState();
        return;
      }
      currentPriceRecommendation = {
        price: Number(data.recommended_price),
        label: data.recommended_label,
        version: data.version,
      };
      paymentSplits.applyRecommended(data.recommended_price, force);
      const registrationText = data.recommended_label === "分期總價"
        ? (data.version.suggested_price_includes_registration ? "，含牌險" : "，不含牌險")
        : "";
      const versionSource = data.version.is_snapshot
        ? `${data.version.effective_from} 訂單原始版本`
        : `${data.version.effective_from} 版本`;
      vehiclePriceGuidanceTitle.textContent = `已依 ${versionSource}帶入${data.recommended_label} ${formatMoney(data.recommended_price)}${registrationText}`;
      updateVehiclePriceAdjustmentState();
    } catch (error) {
      if (error.name === "AbortError") return;
      await failureCopyReady;
      vehiclePriceGuidanceTitle.textContent = "暫時無法讀取售價版本";
      const reason = failureCopy().fromError(error, {what: "讀不到售價版本"}) || error.message;
      vehiclePriceGuidanceDetail.textContent = /[。]$/.test(reason)
        ? `${reason}可先輸入車價，儲存前請再次確認。`
        : `${reason}；可先輸入車價，儲存前請再次確認。`;
    }
  }

  function roundHalfUp(value) {
    return Math.floor(value + 0.5);
  }

  function registrationRate(cc) {
    if (cc >= 51 && cc <= 125) return {code: "M2", label: "51～125 c.c.", road: 450};
    if (cc >= 126 && cc <= 250) return {code: "M3", label: "126～250 c.c.", road: 600};
    if (cc >= 251 && cc <= 500) return {code: "M4", label: "251～500 c.c.", road: 900};
    if (cc >= 501 && cc <= 600) return {code: "M5", label: "501～600 c.c.", road: 1200};
    return null;
  }

  function setCalculatedField(id, value) {
    const input = byId(id);
    if (input) input.value = value;
  }

  function filterVehicleModels() {
    const energyType = vehicleEnergyType.value;
    [...vehicleModel.options].forEach(option => {
      if (!option.value) return;
      const matches = vehicleRateData[option.value]?.energy_type === energyType;
      option.hidden = !matches;
      option.disabled = !matches;
    });
    if (
      vehicleModel.value
      && vehicleRateData[vehicleModel.value]?.energy_type !== energyType
    ) {
      vehicleModel.value = "";
      color.innerHTML = '<option value="">請先選擇車型</option>';
    }
  }

  function calculateRegistrationFee() {
    // 牌險明細一律由系統試算、只顯示試算合計（使用者 2026-10-21 T-38）。
    // 三年強制險只給電動類固定規則；油車公式只有一、兩年；微電車一定保三年（使用者 2026-10-15）。
    // 強制險期間看得到、可改（T-333）：電動類只列品牌固定規則有的年期，只有一種時顯示唯讀文字（order-insurance-period.js）。
    // 放在完成後修正的判斷之前：已交車的單載入時也要套用選項與唯讀顯示。
    window.DmisInsurancePeriod.apply(insurancePeriod, {
      energyType: vehicleEnergyType.value, periods: vehicleRateData[vehicleModel.value]?.insurance_periods,
      basis: `${vehicleEnergyType.value}:${vehicleModel.value}`, keepExisting: Boolean(editingOrderId),
      fixedInput: byId("id_compulsory_insurance_period_fixed"),
      label: document.querySelector("[data-insurance-period-label]"),
      note: document.querySelector("[data-insurance-period-note]"), completed: completedRegistrationBasis !== null,
    });
    if (completedRegistrationBasis !== null && completedRegistrationBasis === JSON.stringify(completedRegistrationInputs.map(input => input.value))) {
      const followedCalculation = actualPlateInsuranceFee.value === calculatedRegistrationTotal.value;
      completedFeeFields.forEach((id, index) => { byId(id).value = completedFeeValues[index]; });
      if (followedCalculation) actualPlateInsuranceFee.value = completedActualPlateFee;
      rateSummary.textContent = "完成後修正：保留原訂單牌險，變更計費條件才重新試算";
      return;
    }
    const modelData = vehicleRateData[vehicleModel.value];
    const energyType = vehicleEnergyType.value;
    const isGas = energyType === "gas";
    const isElectric = ["electric", "light_electric"].includes(energyType);
    const isMicroElectric = energyType === "micro_electric";
    const isSupported = isGas || isElectric || isMicroElectric;
    gasCalculator.hidden = !isSupported;
    nonGasMessage.hidden = isSupported;
    // 牌險費可留空＝照系統試算（使用者 2026-10-19）。
    actualPlateInsuranceFee.required = false;

    if (isMicroElectric) {
      rateSummary.textContent = "微電車強制險固定三年；品牌有固定牌險規則時儲存後帶入，沒有規則請依單據填寫實際牌險";
      return;
    }
    if (isElectric) {
      rateSummary.textContent = modelData?.electric_registration_class
        ? "電動車牌險依品牌、領牌級別與強制險年期的固定規則，儲存後直接帶入；領牌時再依領牌日確認"
        : "此電動車尚未設定輕型／重型領牌級別，請先至車型資料補齊";
      return;
    }
    if (!isGas) {
      rateSummary.textContent = energyType
        ? "此動力類型目前由人員輸入實際牌險合計"
        : "選擇動力類型與車型後自動試算";
      return;
    }
    const cc = Number(modelData?.displacement_cc || 0);
    const rate = registrationRate(cc);
    // 還沒有領牌日時依訂單日預估（使用者 2026-10-19），領牌時再依領牌日重算。
    const estimateDate = registrationDate.value || actualPlateInsuranceFee.dataset.estimateDate;
    const selectedDate = estimateDate ? new Date(`${estimateDate}T00:00:00`) : null;
    const period = Number(insurancePeriod.value || 1);
    const insuranceFee = cc <= 250
      ? (period === 2 ? 1200 : 658)
      : (period === 2 ? 1306 : 711);
    // 油車強制險只看排氣量與年期，未排領牌日也先帶入。
    if (rate && byId("id_compulsory_insurance_fee")) setCalculatedField("id_compulsory_insurance_fee", insuranceFee);
    if (!modelData || !rate || !selectedDate) {
      setPlateEstimate(null);
      rateSummary.textContent = modelData && !cc
        ? "此油車尚未設定排氣量，請先至資料維護區的車型資料設定"
        : "選擇已設定排氣量的油車後自動試算";
      return;
    }

    const month = selectedDate.getMonth() + 1;
    const day = Math.min(selectedDate.getDate(), 30);
    const standardDays = (12 - month) * 30 + (30 - day) + 1;
    const year = selectedDate.getFullYear();
    const endOfYear = new Date(`${year}-12-31T00:00:00`);
    const calendarDays = Math.round((endOfYear - selectedDate) / 86400000) + 1;
    const daysInYear = (
      new Date(`${year}-12-31T00:00:00`)
      - new Date(`${year}-01-01T00:00:00`)
    ) / 86400000 + 1;
    const annualTax = cc <= 150 ? 0 : cc <= 250 ? 800 : cc <= 500 ? 1620 : 2160;
    const roadFee = Math.floor(rate.road * standardDays / 360);
    const taxFee = roundHalfUp(annualTax * calendarDays / daysInYear);

    setCalculatedField("id_registration_plate_fee", cc >= 550 ? 400 : 300);
    setCalculatedField("id_registration_license_fee", 150);
    setCalculatedField("id_registration_inspection_fee", 200);
    setCalculatedField("id_road_maintenance_fee", roadFee);
    setCalculatedField("id_license_tax_fee", taxFee);
    setCalculatedField("id_compulsory_insurance_fee", insuranceFee);
    // 試算合計不含選號；牌險費留空就照這個金額收，有填金額照填的收。
    const total = (cc >= 550 ? 400 : 300)
      + 150 + 200 + roadFee + taxFee + insuranceFee;
    calculatedRegistrationTotal.value = total;
    setPlateEstimate(total);
    const basis = registrationDate.value ? "" : "｜依訂單日預估，領牌時重算";
    rateSummary.textContent = `${rate.label}｜實際排氣量 ${cc} c.c.｜養管費計費 ${standardDays} 天｜牌照稅計費 ${calendarDays} 天${basis}`;
  }

  function refresh() {
    showConditional("source", true);
    syncSourceCopy();
    showConditional("identity-upload", ["local", "foreign"].includes(ownerType.value));
    showConditional("corporate", ownerType.value === "corporate");
    document.querySelector(".owner-form-grid")?.classList.toggle(
      "is-nonlocal", ownerType.value === "corporate"
    );
    showConditional("foreign", ownerType.value === "foreign");
    const addressField = byId("id_owner_address")?.closest(".field");
    const addressTarget = document.querySelector(
      ownerType.value === "foreign"
        ? "[data-front-identity-fields]"
        : "[data-back-identity-fields]"
    );
    if (addressField && addressTarget && addressField.parentElement !== addressTarget) {
      addressTarget.appendChild(addressField);
    }
    const platform = noVehiclePrice();
    if (platform && paymentType.value !== "cash") {
      paymentType.value = "cash";
      installmentInputs.forEach(input => { input.value = ""; });
    }
    showConditional("not-platform", !platform);
    showConditional("platform-payment", isPlatformOrder());
    showConditional("non-performance", isNonPerformance());
    syncUsedVehicleFields();
    showConditional("installment", !platform && paymentType.value === "installment");
    const installmentRequired = !platform && paymentType.value === "installment";
    installmentInputs.forEach(input => { input.required = installmentRequired; });
    installmentPicker.syncRequired();
    showConditional("trade-in-owner", tradeInChoices.some(choice => choice.checked));
    showConditional("watch", plateChoice.value === "watch");
    // 只有「指定號碼」收選號費；一般領牌偏好、待確認、不選號都不顯示也不計（使用者 2026-10-17）。
    showConditional("plate-selection", plateChoice.value === "watch");
    showConditional("preference", plateChoice.value === "preference");
    // 送達地點建單時不必填（使用者 2026-10-20）：只在送至指定地點或託運時顯示，交車前再補。
    showConditional("delivery-destination", ["direct_delivery", "carrier"].includes(deliveryMethod.value));
    refreshOcrEntryState();
  }
  // 付款方式明細（使用者 2026-10-16）：可逐筆新增，車價＝各筆合計；計價基準：有分期＝分期、全刷卡＝刷卡、其餘＝現金。
  const paymentSplits = (() => {
    const root = byId("payment-splits");
    const store = byId("id_payment_splits");
    if (!root || !store) return {applyRecommended() {}};
    const list = root.querySelector("[data-payment-split-list]");
    const totalOutput = root.querySelector("[data-payment-split-total]");
    const addButton = root.querySelector("[data-payment-split-add]");
    const methods = JSON.parse(store.dataset.splitMethods || "[]");
    const labelOf = value => methods.find(method => method.value === value)?.label || value;
    const priceLocked = root.hasAttribute("data-price-locked");
    const hint = root.querySelector("[data-payment-splits-hint]");
    if (hint) hint.dataset.defaultHint = hint.textContent;
    // 微電車分期（T-521）：付款只有分期、金額大於售價時，車價維持售價，超出部分是分期公司代付的其他費用（例：牌險）。
    // 比對基準：既有訂單用開頁時存的車價（改過的成交價不會被開頁改掉），換車型或付款方式重新帶售價後改用售價；
    // 新單用售價版本，售價還沒讀到前先用頁面上的車價。
    const savedVehiclePrice = Number(vehiclePrice.value || 0) || 0;
    let microBase = editingOrderId && savedVehiclePrice > 0 ? savedVehiclePrice : null;
    let rows = [];
    try {
      rows = JSON.parse(store.value || "[]");
      if (typeof rows === "string") rows = JSON.parse(rows);  // 舊草稿可能被多編碼一次
    } catch (error) { rows = []; }
    rows = (Array.isArray(rows) ? rows : [])
      .filter(row => row && methods.some(method => method.value === row.method))
      .map(row => ({method: row.method, amount: row.amount === null || row.amount === undefined ? "" : String(row.amount)}));
    if (!rows.length) rows = [{method: paymentType.value || "cash", amount: vehiclePrice.value || ""}];
    const amountOf = row => (row.amount === "" ? null : Number(row.amount));
    const basisOf = () => rows.some(row => row.method === "installment")
      ? "installment"
      : (rows.every(row => row.method === "card") ? "card" : "cash");
    const installmentFilled = () => installmentInputs.some(input => input.value && Number(input.value) !== 0);
    const confirmDropInstallment = nextRows => {
      const dropping = rows.some(row => row.method === "installment") && !nextRows.some(row => row.method === "installment");
      return !dropping || !installmentFilled() || window.confirm(
        "移除分期後，將清除分期公司、期數、開辦費與每期金額。是否繼續？"
      );
    };
    function updateRemaining() {
      const recommended = currentPriceRecommendation ? Number(currentPriceRecommendation.price) : null;
      list.querySelectorAll("[data-payment-split-amount]").forEach((input, index) => {
        if (rows.length < 2 || recommended === null) { input.placeholder = "金額"; return; }
        const others = rows.reduce((sum, row, rowIndex) => sum + (rowIndex === index ? 0 : (amountOf(row) || 0)), 0);
        input.placeholder = `尚餘 ${formatMoney(Math.max(recommended - others, 0))}`;
      });
    }
    function write({notify = true} = {}) {
      store.value = JSON.stringify(rows.map(row => ({method: row.method, amount: amountOf(row)})));
      installmentPicker.syncCustomMonthly();
      if (noVehiclePrice()) return;
      const amounts = rows.map(amountOf);
      const total = amounts.includes(null) ? null : amounts.reduce((sum, value) => sum + value, 0);
      const micro = vehicleEnergyType?.value === "micro_electric";
      if (hint) hint.textContent = micro ? hint.dataset.microHint : hint.dataset.defaultHint;
      const systemPrice = microBase ?? (savedVehiclePrice > 0 ? savedVehiclePrice : null);
      const microOver = micro && rows.every(row => row.method === "installment")
        && total !== null && systemPrice !== null && total > systemPrice;
      totalOutput.textContent = total === null ? "—"
        : microOver ? `${formatMoney(systemPrice)}（分期另含車價以外費用 ${formatMoney(total - systemPrice)}）` : formatMoney(total);
      root.classList.toggle("payment-splits--multiple", rows.length > 1);
      const nextPrice = total === null ? "" : String(microOver ? systemPrice : total);
      if (vehiclePrice.value !== nextPrice) {
        vehiclePrice.value = nextPrice;
        if (notify) vehiclePrice.dispatchEvent(new Event("input", {bubbles: true}));
      }
      const basis = basisOf();
      if (paymentType.value !== basis) {
        paymentType.value = basis;
        if (notify) paymentType.dispatchEvent(new Event("change", {bubbles: true}));
      }
      updateRemaining();
    }
    function render() {
      list.replaceChildren(...rows.map((row, index) => {
        const item = document.createElement("li");
        item.className = "payment-split";
        item.dataset.method = row.method;
        const order = document.createElement("span");
        order.className = "payment-split__index";
        order.textContent = String(index + 1);
        order.setAttribute("aria-hidden", "true");
        const select = document.createElement("select");
        select.className = "form-control payment-split__method";
        select.setAttribute("aria-label", `第 ${index + 1} 筆付款方式`);
        // 中古車不列「刷卡」（T-443，order-payment-methods.js）；其他交易類型照完整清單。
        DmisPaymentMethods.methodsFor(methods, {usedVehicle: isUsedVehicle(), current: row.method})
          .forEach(method => select.add(new Option(method.label, method.value, false, method.value === row.method)));
        select.addEventListener("change", () => {
          const nextRows = rows.map((current, rowIndex) => (rowIndex === index ? {...current, method: select.value} : current));
          if (!confirmDropInstallment(nextRows)) { select.value = row.method; return; }
          row.method = select.value;
          item.dataset.method = row.method;
          amount.setAttribute("aria-label", `第 ${index + 1} 筆金額（${labelOf(row.method)}）`);
          write();
        });
        const money = document.createElement("label");
        money.className = "payment-split__amount";
        const currency = document.createElement("span");
        currency.textContent = "$";
        currency.setAttribute("aria-hidden", "true");
        const amount = document.createElement("input");
        Object.assign(amount, {type: "number", min: "0", step: "1", inputMode: "numeric", value: row.amount});
        amount.className = "form-control";
        amount.dataset.paymentSplitAmount = "";
        amount.required = rows.length > 1;
        amount.readOnly = priceLocked && rows.length === 1;
        amount.setAttribute("aria-label", `第 ${index + 1} 筆金額（${labelOf(row.method)}）`);
        amount.addEventListener("input", () => { row.amount = amount.value; write(); });
        money.append(currency, amount);
        const remove = document.createElement("button");
        remove.type = "button";
        remove.className = "payment-split__remove";
        remove.textContent = "移除";
        remove.setAttribute("aria-label", `移除第 ${index + 1} 筆付款方式`);
        remove.hidden = rows.length === 1;
        remove.addEventListener("click", () => {
          const nextRows = rows.filter((_row, rowIndex) => rowIndex !== index);
          if (!confirmDropInstallment(nextRows)) return;
          rows = nextRows;
          render();
          write();
          list.querySelector(".payment-split:last-child select")?.focus();
        });
        item.append(order, select, money, remove);
        return item;
      }));
      updateRemaining();
    }
    addButton?.addEventListener("click", () => {
      const used = new Set(rows.map(row => row.method));
      const next = DmisPaymentMethods.methodsFor(methods, {usedVehicle: isUsedVehicle()})
        .find(method => !used.has(method.value))?.value || "cash";
      rows.push({method: next, amount: ""});
      render();
      write();
      list.querySelector(".payment-split:last-child input")?.focus();
    });
    render();
    write({notify: false});
    return {
      applyRecommended(price, force) {
        if (force || !editingOrderId || microBase === null) microBase = Number(price);
        // 只有一筆時跟著售價走（預設現金帶現金價、改成分期帶分期價）；多筆由人工分配，不覆蓋。
        if (rows.length === 1 && (force || rows[0].amount === "")) {
          rows[0].amount = String(price);
          render();
        }
        write();
      },
      syncUsedVehicle() {
        // 切換成中古車：刷卡列改現金後重畫選單；切回其他交易類型只重畫（選單恢復「刷卡」）。
        const result = DmisPaymentMethods.dropBlocked(rows, {usedVehicle: isUsedVehicle()});
        rows = result.rows;
        render();
        if (result.changed) write();
      },
      resetToCash() {
        // 代交車、中獎車（T-320）：付款固定一筆現金、金額 0（後端同樣強制）。
        const hadInstallment = rows.some(row => row.method === "installment");
        rows = [{method: "cash", amount: "0"}];
        if (hadInstallment) installmentInputs.forEach(input => { input.value = ""; });
        render();
        write();
      },
    };
  })();
  // 計價基準（隱藏欄位）由付款明細推導；移除最後一筆分期前已在明細端確認過是否清除分期資料。
  paymentType.addEventListener("change", () => {
    if (paymentType.value !== "installment") {
      installmentInputs.forEach(input => { input.value = ""; });
    }
    refresh();
    loadVehiclePrice({force: true});
    if (paymentType.value === "installment") loadInstallmentPlanOptions();
  });
  [sourceType, ownerType, plateChoice, deliveryMethod, ...tradeInChoices].filter(Boolean)
    .forEach(el => el.addEventListener("change", refresh));
  sourceType?.addEventListener("change", () => {
    // 切入或切出網路平台時重新帶車價；店內／車行之間切換不覆蓋人工調整的車價。
    if (sourceWasPlatform && !noVehiclePrice() && vehiclePrice.value === "0") vehiclePrice.value = "";
    if (noVehiclePrice() !== sourceWasPlatform) loadVehiclePrice({force: true});
    sourceWasPlatform = noVehiclePrice();
  });
  // 切到代交車、中獎車：鎖定本店、改現金、車價 0；切回一般交易類型時重新帶車價（T-320）。
  transactionType?.addEventListener("change", () => {
    lockStoreSource();
    if (isNonPerformance()) {
      paymentSplits.resetToCash?.();
    }
    paymentSplits.syncUsedVehicle?.();
    refresh();
    if (sourceWasPlatform && !noVehiclePrice() && vehiclePrice.value === "0") vehiclePrice.value = "";
    if (noVehiclePrice() !== sourceWasPlatform) loadVehiclePrice({force: true});
    sourceWasPlatform = noVehiclePrice();
  });
  lockStoreSource();
  if (!vehicleEnergyType.value && vehicleModel.value) {
    vehicleEnergyType.value = vehicleRateData[vehicleModel.value]?.energy_type || "";
  }
  vehicleEnergyType.addEventListener("change", () => {
    filterVehicleModels();
    calculateRegistrationFee();
    loadVehiclePrice({force: true});
  });
  [vehicleModel, registrationDate, insurancePeriod, plateSelectionFee, lienRegistrationFee]
    .forEach(el => el.addEventListener("change", calculateRegistrationFee));
  [plateSelectionFee, lienRegistrationFee]
    .forEach(el => el.addEventListener("input", calculateRegistrationFee));
  filterVehicleModels();
  calculateRegistrationFee();
  refresh();

  let sourceRequestController = null;
  let colorRequestController = null;
  sourceType.addEventListener("change", async () => {
    const source = byId("id_source");
    sourceRequestController?.abort();
    const requestedType = sourceType.value;
    source.innerHTML = '<option value="">來源載入中…</option>';
    source.disabled = true;
    sourceRequestController = new AbortController();
    try {
      const response = await fetch(`${orderFormConfig.urls.sales_sources}?type=${requestedType}`, {signal: sourceRequestController.signal});
      if (!response.ok) throw new Error("來源載入失敗");
      const data = await response.json();
      if (sourceType.value !== requestedType) return;
      source.innerHTML = requestedType === "store"
        ? '<option value="">未指定本店承辦人員</option>'
        : '<option value="">請選擇來源名稱</option>';
      data.results.forEach(item => source.add(new Option(item.name, item.id)));
      source.disabled = false;
    } catch (error) {
      if (error.name === "AbortError") return;
      source.innerHTML = '<option value="">載入失敗，請重新選擇來源類型</option>';
      source.disabled = false;
    }
  });

  async function loadVehicleColors({preserveCurrent = false} = {}) {
    colorRequestController?.abort();
    const requestedModel = vehicleModel.value;
    const previousColor = preserveCurrent ? color.value : "";
    if (!requestedModel) {
      color.innerHTML = '<option value="">請先選擇車型</option>';
      color.disabled = true;
      return;
    }
    // 進頁核對已選車色時不停用、不清空（T-52）：伺服器已帶好選項，停用的欄位不會送出，
    // 精靈在其他步驟按「下一步」就會把草稿的車色洗掉，被退回「車款與車價」並跳到車色。
    const refreshing = Boolean(previousColor);
    if (!refreshing) {
      color.innerHTML = '<option value="">車色載入中…</option>';
      color.disabled = true;
    }
    colorRequestController = new AbortController();
    try {
      const response = await fetch(`${orderFormConfig.urls.vehicle_colors}?model=${requestedModel}`, {signal: colorRequestController.signal});
      if (!response.ok) throw new Error("車色載入失敗");
      const data = await response.json();
      if (vehicleModel.value !== requestedModel) return;
      color.innerHTML = '<option value="">請選擇車色</option>';
      data.results.forEach(item => color.add(new Option(item.name, item.id)));
      if (previousColor && data.results.some(item => String(item.id) === String(previousColor))) {
        color.value = previousColor;
      }
      color.disabled = data.results.length === 0;
      if (!data.results.length) {
        color.innerHTML = '<option value="">此車型尚未設定可用車色</option>';
      }
    } catch (error) {
      if (error.name === "AbortError" || refreshing) return;
      color.innerHTML = '<option value="">載入失敗，請重新選擇車型</option>';
      color.disabled = true;
    }
  }

  vehicleModel.addEventListener("change", async () => {
    calculateRegistrationFee();
    await loadVehiclePrice({force: true});
    await loadInstallmentPlanOptions({force: true});
    await loadVehicleColors();
  });
  loadVehicleColors({preserveCurrent: true});
  if (paymentType.value === "installment") loadInstallmentPlanOptions();
  vehiclePrice?.addEventListener("input", updateVehiclePriceAdjustmentState);
  loadVehiclePrice();

  async function runIdOcr() {
    if (ocrRunning || !["local", "foreign"].includes(ownerType.value)) return;
    // 沒有重新選檔的一面改用已保存的照片（T-190：調整裁切後重新辨識）。
    const source = photoSource();
    const ready = input => input.files.length || (source && hasSelectedPhoto(input));
    if (!ready(idFront) || !ready(idBack)) return;
    const requestVersion = ++ocrRequestVersion;
    const photoToken = `${Date.now()}-${photoVersion.id_front}-${photoVersion.id_back}`;
    ocrRunning = true;
    setOcrState("processing");
    const payload = new FormData();
    if (idFront.files.length) payload.append("front", idFront.files[0]);
    if (idBack.files.length) payload.append("back", idBack.files[0]);
    if (!idFront.files.length || !idBack.files.length) payload.append("source", source);
    if (cropInput("id_front").value) payload.append("front_crop", cropInput("id_front").value);
    if (cropInput("id_back").value) payload.append("back_crop", cropInput("id_back").value);
    payload.append(
      "document_type",
      ownerType.value === "foreign" ? "resident_certificate" : "national_id"
    );
    payload.append("photo_token", photoToken);
    try {
      const headers = {"X-CSRFToken": document.querySelector("[name=csrfmiddlewaretoken]").value};
      const response = window.dmisBusy
        ? await window.dmisBusy.upload(orderFormConfig.urls.id_card_ocr, payload, {headers})
        : await fetch(orderFormConfig.urls.id_card_ocr, {method: "POST", headers, body: payload});
      const data = await response.json().catch(() => ({ok: false, error: "辨識服務暫時無法使用。"}));
      if (requestVersion !== ocrRequestVersion) return;
      if (!response.ok || !data.ok) throw new Error(data.error || "無法排入辨識工作");
      currentOcrJobId = data.job_id;
      pollIdOcr(data.job_id, photoToken, requestVersion);
    } catch (error) {
      if (requestVersion !== ocrRequestVersion) return;
      ocrRunning = false;
      setOcrState("manual", {
        message: `${error.message} 可重新拍攝，或直接人工填寫下方欄位。`,
      });
    }
  }

  async function pollIdOcr(jobId, photoToken, requestVersion) {
    if (requestVersion !== ocrRequestVersion || jobId !== currentOcrJobId) return;
    try {
      const response = await fetch(`/api/id-card-ocr/${jobId}/`, {
        busy: false,
        headers: {"X-Requested-With": "XMLHttpRequest"},
      });
      const data = await response.json().catch(() => ({ok: false, error: "辨識服務暫時無法使用。"}));
      if (!response.ok || !data.ok) throw new Error(data.error || "無法取得辨識進度");
      if (data.photo_token !== photoToken) return;
      if (["queued", "running"].includes(data.status)) {
        ocrPollTimer = window.setTimeout(
          () => pollIdOcr(jobId, photoToken, requestVersion),
          2000
        );
        return;
      }
      ocrRunning = false;
      if (data.status === "succeeded") {
        pendingOcrResult = data;
        applyOcrResult();
        showOcrCompletedNotice();
      } else if (data.status === "failed") {
        setOcrState("manual", {
          message: `${data.error || "辨識失敗"} 可重新拍攝，或直接人工填寫下方欄位。`,
        });
      }
    } catch (error) {
      ocrRunning = false;
      setOcrState("manual", {
        message: `${error.message} 請稍後重新辨識，或直接人工填寫下方欄位。`,
      });
    }
  }

  function applyOcrResult() {
    if (!pendingOcrResult) return;
    applyOcrCrop(pendingOcrResult.crop || {});
    const fields = pendingOcrResult.fields || {};
    let retainedExistingValue = false;
    const mapping = {
      name: "id_owner_name",
      birth_date: "id_owner_birth_date",
      id_number: "id_owner_id_number",
      address: "id_owner_address",
    };
    Object.entries(mapping).forEach(([source, target]) => {
      if (!fields[source]) return;
      const input = byId(target);
      if (!input.value) {
        input.value = fields[source];
      } else if (input.value !== fields[source]) {
        retainedExistingValue = true;
      }
    });
    byId("id_id_verified").checked = false;
    const warnings = pendingOcrResult.warnings || [];
    setOcrState("review", {
      warning: Boolean(warnings.length || retainedExistingValue),
      message: retainedExistingValue
        ? "已保留原有資料，未自動覆蓋；請對照新照片逐項核對。"
        : warnings.length
        ? `已帶入辨識結果；${warnings.join(" ")} 請特別核對。`
        : "已自動帶入資料，請逐項對照照片後勾選「已人工核對證件」。",
    });
    pendingOcrResult = null;
    scheduleDraft();
  }

  function showOcrCompletedNotice() {
    const notice = document.createElement("div");
    notice.className = "ocr-completed-notice";
    notice.innerHTML = "<strong>證件辨識完成</strong><span>資料已帶入，請前往核對</span>";
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = "前往核對";
    button.addEventListener("click", () => {
      notice.remove();
      byId("owner").open = true;
      byId("owner").scrollIntoView({behavior: "smooth", block: "start"});
    });
    notice.append(button);
    document.body.append(notice);
    window.setTimeout(() => notice.remove(), 12000);
  }

  async function invalidateCurrentOcr() {
    window.clearTimeout(ocrPollTimer);
    if (!currentOcrJobId) return;
    const jobId = currentOcrJobId;
    currentOcrJobId = null;
    try {
      await fetch(`/api/id-card-ocr/${jobId}/invalidate/`, {
        method: "POST",
        headers: {"X-CSRFToken": document.querySelector("[name=csrfmiddlewaretoken]").value},
      });
    } catch (_) {}
  }

  // ---------- 證件裁切（T-190） ----------
  let idCardResizeTimer = null;

  function cropInput(fieldName) {
    return byId(`${fieldName.replace("_", "-")}-crop`);
  }

  function photoSource() {
    if (editingOrderId) return `order:${editingOrderId}`;
    return draftId.value ? `draft:${draftId.value}` : "";
  }

  function documentLabel() {
    return ownerType.value === "foreign" ? "居留證" : "身分證";
  }

  // T-413：伺服器上的證件照預覽在傳輸途中斷掉時，不能只留破圖。先自動重試一次（加時間參數避開快取），
  // 仍失敗就藏起破圖、顯示說明與「重新載入照片／查看原圖」。本機剛選的照片（blob）不需要重試。
  const photoRetried = {id_front: false, id_back: false};
  const photoErrorBox = fieldName => document.querySelector(`[data-photo-error="${fieldName}"]`);

  function hidePhotoError(fieldName) {
    const box = photoErrorBox(fieldName);
    if (box) box.hidden = true;
  }

  function photoRetryUrl(url) {
    return `${url}${url.includes("?") ? "&" : "?"}r=${Date.now()}`;
  }

  // 改成顯示伺服器上的照片（url 為空＝本機預覽或沒有照片，不重試）。原網址另外記住，重試不會累加參數。
  // T-423：url 是預覽縮圖（?size=view）；original 是「查看原圖」的網址，size 是原圖尺寸 [寬, 高]（裁切參數用）。
  // 沒給 original／size 時沿用頁面上原本的值（頁面載入時已由伺服器輸出）。
  function setServerPhoto(preview, url, original, size) {
    const fieldName = preview.dataset.photoPreview;
    photoRetried[fieldName] = false;
    hidePhotoError(fieldName);
    if (!url) {
      delete preview.dataset.photoSrc;
      delete preview.dataset.sourceWidth;
      delete preview.dataset.sourceHeight;
      return;
    }
    preview.dataset.photoSrc = url;
    if (original) photoErrorBox(fieldName)?.querySelector("[data-photo-original]")?.setAttribute("href", original);
    if (Array.isArray(size)) {
      preview.dataset.sourceWidth = String(size[0]);
      preview.dataset.sourceHeight = String(size[1]);
    } else if (size === null) {
      delete preview.dataset.sourceWidth;
      delete preview.dataset.sourceHeight;
    }
  }

  function photoLoadFailed(preview) {
    const fieldName = preview.dataset.photoPreview;
    const url = preview.dataset.photoSrc;
    if (!url || !preview.getAttribute("src")) return;
    if (!photoRetried[fieldName]) {
      photoRetried[fieldName] = true;
      preview.src = photoRetryUrl(url);
      return;
    }
    preview.hidden = true;
    const box = photoErrorBox(fieldName);
    if (box) box.hidden = false;
    renderIdCard(fieldName);
  }

  function reloadServerPhoto(fieldName) {
    const preview = document.querySelector(`[data-photo-preview="${fieldName}"]`);
    const url = preview?.dataset.photoSrc;
    if (!url) return;
    photoRetried[fieldName] = false;
    hidePhotoError(fieldName);
    // renderIdCard 以 !preview.hidden 判斷有沒有照片，要先顯示回來再載入。
    preview.hidden = false;
    preview.src = photoRetryUrl(url);
    renderIdCard(fieldName);
  }

  // 依裁切參數把照片畫成卡片；參數不屬於這張照片（尺寸不符）時顯示原圖。
  // 沒有已存參數就用自動偵測的結果；只上傳一面或重開草稿也會馬上偵測（T-194），辨識仍照原規則要兩面。
  function renderIdCard(fieldName) {
    const view = document.querySelector(`[data-id-crop-editor="${fieldName}"]`);
    const preview = document.querySelector(`[data-photo-preview="${fieldName}"]`);
    if (!view || !preview || !window.dmisIdCrop) return;
    const capture = view.closest(".capture-card");
    const show = ready => {
      view.hidden = !ready;
      capture.classList.toggle("has-card-view", ready);
    };
    const hasPhoto = !preview.hidden && Boolean(preview.getAttribute("src"))
      && ["local", "foreign"].includes(ownerType.value) && hasSelectedPhoto(byId(`id_${fieldName}`));
    const {params, detect} = window.dmisIdCrop.cardState({
      saved: cropInput(fieldName).value,
      auto: autoCrop[fieldName],
      hasPhoto,
      pending: autoCropPending[fieldName] === photoVersion[fieldName],
    });
    if (detect) ensureAutoCrop(fieldName);
    if (!params || !hasPhoto) return show(false);
    if (!preview.complete || !preview.naturalWidth) {
      show(false);
      preview.addEventListener("load", () => renderIdCard(fieldName), {once: true});
      return;
    }
    // T-423：預覽可能是縮圖，參數比對原圖尺寸（data-source-*）；角點是比例座標，直接畫在縮圖上即可。
    const source = window.dmisIdCrop.sourceSize(preview);
    if (params.src_w !== source.width || params.src_h !== source.height) return show(false);
    show(true);
    const canvas = view.querySelector("[data-id-card-canvas]");
    const ratio = window.devicePixelRatio || 1;
    const width = Math.max(1, Math.round((view.clientWidth || 320) * ratio));
    canvas.width = width;
    // T-262：只有自動偵測失敗、自動改用整張照片時，照原照片的比例與拍攝方向顯示；使用者選的轉向照樣保留（見 previewShape）。
    const {whole, params: drawParams} = window.dmisIdCrop.previewShape(params);
    canvas.style.aspectRatio = whole ? `${preview.naturalWidth} / ${preview.naturalHeight}` : "";
    canvas.height = whole ? Math.round(width * preview.naturalHeight / preview.naturalWidth) : Math.round(width * 54 / 85.6);
    if (!window.dmisIdCrop.renderCard(preview, drawParams, canvas) && window.dmisIdCrop.orientationPending(preview)) {
      // 照片方向還在確認（T-253）：確認後再畫，這段時間不顯示半成品。
      show(false);
      preview.addEventListener("dmis-orientation", () => renderIdCard(fieldName), {once: true});
      return;
    }
    const badge = view.querySelector("[data-id-card-badge]");
    badge.textContent = window.dmisIdCrop.describe(params);
    badge.classList.toggle("is-review", window.dmisIdCrop.needsReview(params));
  }

  function resetIdCrop(fieldName) {
    cropInput(fieldName).value = "";
    autoCrop[fieldName] = null;
    autoCropPending[fieldName] = null;
    persistAutoCrop[fieldName] = false;
    renderIdCard(fieldName);
  }

  function cropRuleFor(value) {
    return value === "foreign" ? "resident_certificate" : value === "local" ? "national_id" : "";
  }
  let cropRule = cropRuleFor(ownerType.value);

  // 本國↔居留者切換時，自動偵測的卡片用新規則重算；使用者手動調整（mode=manual）的不動。
  // 中間切到法人（不顯示證件）再切回來，也以上一個有證件的規則比較。
  function recropOnOwnerTypeChange() {
    const rule = cropRuleFor(ownerType.value);
    if (rule && cropRule && rule !== cropRule) {
      cropRuleVersion += 1;
      ["id_front", "id_back"].forEach(fieldName => {
        const plan = window.dmisIdCrop?.recropPlan(cropInput(fieldName).value);
        if (!plan || plan === "keep") return;
        autoCrop[fieldName] = null;
        autoCropPending[fieldName] = null;
        if (plan === "redetect-save") {
          persistAutoCrop[fieldName] = true;
          cropInput(fieldName).value = "";
        }
      });
    }
    if (rule) cropRule = rule;
    ["id_front", "id_back"].forEach(renderIdCard);
  }

  // 只顯示、不寫入：偵測結果放在 autoCrop，畫面看到卡片；存檔仍只在辨識帶回或使用者按「套用」時。
  async function ensureAutoCrop(fieldName) {
    const version = photoVersion[fieldName];
    const ruleVersion = cropRuleVersion;
    autoCropPending[fieldName] = version;
    try {
      const crop = await detectIdCrop(fieldName);
      if (photoVersion[fieldName] !== version || cropRuleVersion !== ruleVersion) return;
      autoCrop[fieldName] = crop;
      if (persistAutoCrop[fieldName]) {
        // 原本已存的是自動參數：用新規則重算的結果存回（訂單頁隨 change 自動儲存，建單頁排草稿儲存）。
        persistAutoCrop[fieldName] = false;
        setIdCrop(fieldName, crop);
        scheduleDraft();
        return;
      }
      renderIdCard(fieldName);
    } catch (_) {
      // 偵測失敗就維持顯示原圖，點圖片仍可手動調整；同一張照片不再重試（換照片才重來）。
    }
  }

  function setIdCrop(fieldName, params) {
    const input = cropInput(fieldName);
    const value = params ? JSON.stringify(params) : "";
    if (input.value === value) return renderIdCard(fieldName);
    input.value = value;
    // 訂單頁靠表單 change 事件自動儲存；建單頁另排草稿儲存。
    input.dispatchEvent(new Event("change", {bubbles: true}));
    renderIdCard(fieldName);
  }

  // 辨識結果帶回的裁切參數：自動偵測的另外留給調整視窗用。
  function applyOcrCrop(crop) {
    [["id_front", crop.front], ["id_back", crop.back]].forEach(([fieldName, params]) => {
      if (!params) return;
      if (params.mode !== "manual") autoCrop[fieldName] = params;
      setIdCrop(fieldName, params);
    });
  }

  async function detectIdCrop(fieldName) {
    const input = byId(`id_${fieldName}`);
    const payload = new FormData();
    payload.append("side", fieldName === "id_front" ? "front" : "back");
    payload.append("document_type", ownerType.value === "foreign" ? "resident_certificate" : "national_id");
    if (input.files.length) payload.append("image", input.files[0]);
    else payload.append("source", photoSource());
    const response = await fetch(orderFormConfig.urls.id_card_crop_detect, {
      method: "POST",
      busy: false,
      headers: {"X-CSRFToken": document.querySelector("[name=csrfmiddlewaretoken]").value},
      body: payload,
    });
    const data = await response.json().catch(() => ({ok: false}));
    if (!response.ok || !data.ok) throw new Error(data.error || "自動偵測失敗，請手動拖曳四角。");
    return data.crop;
  }

  function openIdCropEditor(fieldName, trigger) {
    const preview = document.querySelector(`[data-photo-preview="${fieldName}"]`);
    if (!window.dmisIdCrop || !preview?.getAttribute("src") || !preview.naturalWidth) return;
    const bothPhotos = hasSelectedPhoto(idFront) && hasSelectedPhoto(idBack);
    window.dmisIdCrop.open({
      image: preview,
      params: cropInput(fieldName).value,
      autoParams: autoCrop[fieldName],
      title: `調整${documentLabel()}${fieldName === "id_front" ? "正面" : "反面"}`,
      canRerun: ["local", "foreign"].includes(ownerType.value) && bothPhotos,
      returnFocus: trigger,
      detect: async () => {
        const version = photoVersion[fieldName];
        const crop = await detectIdCrop(fieldName);
        if (photoVersion[fieldName] === version) autoCrop[fieldName] = crop;
        return crop;
      },
      onApply: (params, {rerun}) => {
        setIdCrop(fieldName, params);
        scheduleDraft();
        if (!rerun) return;
        // 先作廢進行中的辨識，再用新的裁切重新辨識。
        invalidateCurrentOcr();
        ocrRequestVersion += 1;
        ocrRunning = false;
        pendingOcrResult = null;
        runIdOcr();
      },
    });
  }

  function refreshPhotoButtons() {
    document.querySelectorAll("[data-clear-file]").forEach(button => {
      button.hidden = (
        !byId(button.dataset.clearFile).files.length
        && button.dataset.existingPhoto !== "1"
      );
    });
  }

  function photoChanged(event) {
    photoVersion[event.target.name] += 1;
    photoDirty[event.target.name] = true;
    resetIdCrop(event.target.name);
    byId(`remove-${event.target.name.replaceAll("_", "-")}`).value = "0";
    event.target.closest(".capture-card")?.classList.remove("has-saved-photo");
    document.querySelector(`[data-saved-photo="${event.target.name}"]`)?.remove();
    const preview = document.querySelector(
      `[data-photo-preview="${event.target.name}"]`
    );
    if (preview && event.target.files[0]) {
      setServerPhoto(preview, "");
      preview.src = URL.createObjectURL(event.target.files[0]);
      preview.hidden = false;
      renderIdCard(event.target.name);
    }
    invalidateCurrentOcr();
    ocrRequestVersion += 1;
    ocrRunning = false;
    pendingOcrResult = null;
    refreshPhotoButtons();
    byId("id_id_verified").checked = false;
    refreshOcrEntryState();
    runIdOcr();
  }

  document.querySelectorAll("[data-clear-file]").forEach(button => {
    button.addEventListener("click", () => {
      const input = byId(button.dataset.clearFile);
      input.value = "";
      const fieldName = input.name;
      photoVersion[fieldName] += 1;
      photoDirty[fieldName] = false;
      resetIdCrop(fieldName);
      byId(`remove-${fieldName.replaceAll("_", "-")}`).value = "1";
      button.dataset.existingPhoto = "0";
      button.closest(".capture-card")?.classList.remove("has-saved-photo");
      document.querySelector(`[data-saved-photo="${fieldName}"]`)?.remove();
      const preview = document.querySelector(
        `[data-photo-preview="${fieldName}"]`
      );
      if (preview) {
        setServerPhoto(preview, "");
        preview.removeAttribute("src");
        preview.hidden = true;
      }
      invalidateCurrentOcr();
      ocrRequestVersion += 1;
      ocrRunning = false;
      pendingOcrResult = null;
      byId("id_id_verified").checked = false;
      refreshPhotoButtons();
      refreshOcrEntryState();
      scheduleDraft();
    });
  });
  document.querySelectorAll("[data-select-file]").forEach(button => {
    button.addEventListener("click", () => byId(button.dataset.selectFile).click());
  });
  idFront.addEventListener("change", photoChanged);
  idBack.addEventListener("change", photoChanged);
  // 點照片或卡片開調整視窗（T-190）；原圖用「查看原圖」另開。
  document.querySelectorAll("[data-photo-preview]").forEach(preview => {
    preview.addEventListener("click", () => openIdCropEditor(preview.dataset.photoPreview, preview));
    preview.addEventListener("error", () => photoLoadFailed(preview));
    preview.addEventListener("load", () => {
      if (preview.dataset.photoSrc) hidePhotoError(preview.dataset.photoPreview);
    });
    const src = preview.getAttribute("src");
    if (src) setServerPhoto(preview, src);
    // JS 綁定前就已經載入失敗（大圖傳輸中斷得早）：error 事件已經錯過，直接當成失敗處理。
    if (src && preview.complete && !preview.naturalWidth) photoLoadFailed(preview);
  });
  document.querySelectorAll("[data-photo-reload]").forEach(button => {
    button.addEventListener("click", () => reloadServerPhoto(button.dataset.photoReload));
  });
  document.querySelectorAll("[data-id-crop-editor]").forEach(button => {
    button.addEventListener("click", () => openIdCropEditor(button.dataset.idCropEditor, button));
  });
  ownerType.addEventListener("change", recropOnOwnerTypeChange);
  ["id_front", "id_back"].forEach(renderIdCard);
  window.addEventListener("resize", () => {
    clearTimeout(idCardResizeTimer);
    idCardResizeTimer = setTimeout(() => ["id_front", "id_back"].forEach(renderIdCard), 200);
  });
  ocrButton.addEventListener("click", () => {
    runIdOcr();
  });
  refreshPhotoButtons();
  refreshOcrEntryState();

  function refreshAccessoryRequired(row, changed = false) {
    if (row.classList.contains("is-pending-delete")) return;
    const productInput = row.querySelector('[name$="-accessory_product"]');
    const customInput = row.querySelector('[name$="-custom_name"]');
    if (customInput) {
      const customField = customInput.closest('[data-custom-accessory]');
      const other = customInput.type !== 'hidden' && productInput?.value === 'other';
      if (customField) customField.hidden = !other;
      customInput.required = other;
      if (changed && !other) customInput.value = '';
      // 「其他」配件沒有主檔售價：解除鎖定讓人填寫售價與工資；改回主檔配件時恢復鎖定。
      row.querySelectorAll('[data-price-locked]').forEach(input => {
        input.readOnly = !other;
        input.tabIndex = other ? 0 : -1;
      });
    }
    const hasProduct = Boolean(productInput?.value || row.querySelector('[name$="-custom_name"]')?.value.trim());
    row.classList.toggle("has-accessory-name", hasProduct);
    // 數量空白視為 1，只有類型必填。
    row.querySelectorAll('[name$="-line_type"]')
      .forEach(input => input.required = hasProduct);
    const product = accessoryProductData[productInput?.value];
    if (row.querySelector('[name$="-line_type"]').value === 'gift') {
      row.querySelector('[name$="-amount"]').value = 0;
      row.querySelector('[name$="-labor_fee"]').value = 0;
    }
    if (product) {
      const salePrice = row.querySelector('[name$="-amount"]');
      const laborFee = row.querySelector('[name$="-labor_fee"]');
      const gift = row.querySelector('[name$="-line_type"]').value === 'gift';
      if (salePrice && (changed || gift || salePrice.value === "")) salePrice.value = gift ? 0 : product.sale_price;
      if (laborFee && (changed || gift || laborFee.value === "")) laborFee.value = gift ? 0 : product.labor_fee;
    }
    // 配件金（T-305）：面額由主檔帶出，售價、工資、數量鎖住、不能贈送；換回一般配件時恢復原本的鎖定狀態。
    const credit = Boolean(product?.credit);
    row.classList.toggle("is-credit", credit);
    ["amount", "labor_fee", "quantity"].forEach(name => {
      const input = row.querySelector(`[name$="-${name}"]`);
      if (!input) return;
      if (credit) {
        input.readOnly = true;
        input.tabIndex = -1;
        input.dataset.creditLocked = "1";
      } else if (input.dataset.creditLocked) {
        delete input.dataset.creditLocked;
        if (input.dataset.compulsoryLocked) return;
        const locked = input.hasAttribute("data-price-locked") && productInput?.value !== "other";
        input.readOnly = locked;
        input.tabIndex = locked ? -1 : 0;
      }
    });
    const lineType = row.querySelector('[name$="-line_type"]');
    lineType.querySelectorAll('option[value="gift"]').forEach(option => option.disabled = credit);
    // 強制險（T-309）：只能贈送，售價、工資、數量鎖在 0／0／1；換回一般配件時恢復原本的鎖定狀態。
    const compulsory = Boolean(product?.compulsory_insurance);
    row.classList.toggle("is-compulsory-insurance", compulsory);
    ["amount", "labor_fee", "quantity"].forEach(name => {
      const input = row.querySelector(`[name$="-${name}"]`);
      if (!input) return;
      if (compulsory) {
        input.readOnly = true;
        input.tabIndex = -1;
        input.dataset.compulsoryLocked = "1";
      } else if (input.dataset.compulsoryLocked) {
        delete input.dataset.compulsoryLocked;
        if (input.dataset.creditLocked) return;
        const locked = input.hasAttribute("data-price-locked") && productInput?.value !== "other";
        input.readOnly = locked;
        input.tabIndex = locked ? -1 : 0;
      }
    });
    lineType.querySelectorAll('option:not([value="gift"])').forEach(option => option.disabled = compulsory);
    if (compulsory) {
      lineType.value = "gift";
      row.querySelector('[name$="-amount"]').value = 0;
      row.querySelector('[name$="-labor_fee"]').value = 0;
      row.querySelector('[name$="-quantity"]').value = 1;
    }
    if (credit) {
      lineType.value = "purchase";
      row.querySelector('[name$="-amount"]').value = product.sale_price;
      row.querySelector('[name$="-labor_fee"]').value = 0;
      row.querySelector('[name$="-quantity"]').value = 1;
    }
    const creditNote = row.querySelector("[data-accessory-credit-note]");
    if (creditNote) creditNote.hidden = !credit;
    const total = Number(row.querySelector('[name$="-amount"]').value || 0) + Number(row.querySelector('[name$="-labor_fee"]').value || 0);
    row.querySelector('[data-accessory-total]').textContent = total.toLocaleString('zh-TW');
    const quantity = Number(row.querySelector('[name$="-quantity"]').value || 0);
    // 數量 1 時本列合計就是單件總額，不再多一行（使用者 2026-10-21 T-50）。
    const quantityTotal = row.querySelector('[data-accessory-quantity-total]');
    quantityTotal.textContent = quantity === 1 ? "" : `本列 ×${quantity}＝$${(total * quantity).toLocaleString("zh-TW")}`;
    quantityTotal.hidden = quantity === 1;
  }

  // 選號與交車的文字框依內容長高（使用者 2026-10-21 T-58）；支援 field-sizing 的瀏覽器交給 CSS。
  if (!(window.CSS && CSS.supports("field-sizing", "content"))) {
    document.querySelectorAll(".delivery-layout textarea").forEach(area => {
      area.rows = 1;
      const fit = () => { if (!area.offsetParent) return; area.style.height = "auto"; area.style.height = `${area.scrollHeight + 2}px`; };
      area.addEventListener("input", fit);
      area.addEventListener("focus", fit);
      fit();
    });
  }

  // 先選類別再選名稱（使用者 2026-11-09 T-138）：名稱清單依類別分組（optgroup），選了類別就只留那一組。
  // iOS 不支援隱藏 option，所以把不符合的分組暫時拿掉、換類別時再放回。
  function filterAccessoryProducts(row) {
    const category = row.querySelector('[name$="-accessory_category"]');
    const product = row.querySelector('[name$="-accessory_product"]');
    if (!category || !product) return;
    row.accessoryGroups ||= Array.from(product.querySelectorAll('optgroup'));
    const label = category.value ? category.selectedOptions[0]?.textContent.trim() : '';
    const other = product.querySelector('option[value="other"]');
    const current = product.value;
    row.accessoryGroups.forEach(group => group.remove());
    row.accessoryGroups
      .filter(group => !label || group.label === label)
      .forEach(group => product.insertBefore(group, other));
    product.value = Array.from(product.options).some(option => option.value === current) ? current : '';
  }

  // 沒先選類別、直接選了名稱：類別跟著帶出來，下次打開這列就只看到同一類。
  function syncAccessoryCategory(row) {
    const category = row.querySelector('[name$="-accessory_category"]');
    const product = row.querySelector('[name$="-accessory_product"]');
    const group = product?.selectedOptions[0]?.parentElement;
    if (!category || category.value || group?.tagName !== 'OPTGROUP') return;
    const match = Array.from(category.options).find(option => option.value && option.textContent.trim() === group.label);
    if (match) { category.value = match.value; filterAccessoryProducts(row); }
  }

  // 訂單頁自動儲存把加購的新名稱加進主檔後（T-177）：名稱選單、預帶售價與「新增配件」的空白列都是載入頁面時產生的，
  // 照伺服器回傳的新名稱補進去，下一列不必重新整理就選得到。剛存的那一列維持「自行填寫名稱」，不改連主檔（10-15 規則）。
  // 一個配件可屬於多個類別（T-179）：放進每一個所屬分組，同一個值在各組各出現一次。
  function placeLearnedAccessory(groups, item, order) {
    (item.categories || ['未分類']).forEach(label => {
      let group = groups.find(candidate => candidate.label === label);
      if (group && Array.from(group.children).some(option => option.value === String(item.id))) return;
      if (!group) {
        const rank = name => { const index = order.indexOf(name); return index < 0 ? order.length : index; };
        group = document.createElement('optgroup');
        group.label = label;
        const at = groups.findIndex(candidate => rank(candidate.label) > rank(label));
        groups.splice(at < 0 ? groups.length : at, 0, group);
      }
      const next = Array.from(group.children).find(option => option.textContent.trim() > item.name);
      group.insertBefore(new Option(item.name, String(item.id)), next || null);
    });
  }

  function addLearnedAccessories(items, order) {
    items.forEach(item => {
      accessoryProductData[item.id] = {name: item.name, sale_price: item.sale_price, labor_fee: item.labor_fee};
    });
    const template = byId("empty-accessory")?.content.querySelector('[name$="-accessory_product"]');
    if (template) {
      const groups = Array.from(template.querySelectorAll('optgroup'));
      items.forEach(item => placeLearnedAccessory(groups, item, order));
      const other = template.querySelector('option[value="other"]');
      groups.forEach(group => template.insertBefore(group, other));
    }
    document.querySelectorAll("#accessory-forms [data-accessory-row]").forEach(row => {
      if (!row.accessoryGroups) return;
      items.forEach(item => placeLearnedAccessory(row.accessoryGroups, item, order));
      filterAccessoryProducts(row);
    });
  }
  orderForm.addEventListener('workspace-saved', event => {
    const items = event.detail?.accessory_products_added;
    if (items?.length) addLearnedAccessories(items, event.detail.accessory_category_order || []);
  });

  // 手機窄版（T-250）：類別或配件名稱太長、下拉框顯示不完時，在下拉下方補一行完整名稱；中、寬版由 CSS 隱藏。
  const accessoryNameMeasure = document.createElement("canvas").getContext("2d");
  function accessorySelectClipped(select) {
    const text = select?.selectedOptions[0]?.text.trim();
    if (!text || !select.clientWidth || !accessoryNameMeasure) return false;
    const style = getComputedStyle(select);
    accessoryNameMeasure.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
    const room = select.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
    return accessoryNameMeasure.measureText(text).width > room;
  }
  function refreshAccessoryFullName(row) {
    const caption = row.querySelector("[data-accessory-fullname]");
    if (!caption) return;
    const selects = [row.querySelector('[name$="-accessory_category"]'), row.querySelector('[name$="-accessory_product"]')];
    const names = selects.filter(select => select?.value && select.value !== "other")
      .map(select => select.selectedOptions[0]?.text.trim()).filter(Boolean);
    caption.textContent = names.join(" › ");
    caption.hidden = !names.length || !selects.some(accessorySelectClipped);
  }
  function refreshAccessoryFullNames() {
    document.querySelectorAll("#accessory-forms [data-accessory-row]").forEach(refreshAccessoryFullName);
  }
  if (window.ResizeObserver && byId("accessory-forms")) new ResizeObserver(refreshAccessoryFullNames).observe(byId("accessory-forms"));
  document.fonts?.ready.then(refreshAccessoryFullNames);

  function bindAccessoryRow(row) {
    row.addEventListener("change", () => refreshAccessoryFullName(row));
    const productInput = row.querySelector('[name$="-accessory_product"]');
    const categoryInput = row.querySelector('[name$="-accessory_category"]');
    categoryInput?.addEventListener("change", () => {
      const before = productInput?.value;
      filterAccessoryProducts(row);
      if (productInput && productInput.value !== before) refreshAccessoryRequired(row, true);
    });
    filterAccessoryProducts(row);
    productInput?.addEventListener("change", () => {
      syncAccessoryCategory(row);
      refreshAccessoryRequired(row, true);
      scheduleDraft();
      // T-479：訂單頁選「自行填寫名稱」且名稱空白：名稱欄標記「等輸入」並把游標移過去，自動存先不跳紅字；建單精靈不變。
      const custom = row.querySelector('[name$="-custom_name"]');
      if (orderForm.dataset.workspaceSave && productInput.value === "other" && custom && !custom.value.trim()) {
        custom.dataset.autosaveWaitInput = "";
        custom.focus({preventScroll: true});
      }
    });
    // 離開名稱欄就拿掉「等輸入」；還是空白時送一次 change，照常顯示「請填寫其他配件名稱」。
    row.querySelector('[name$="-custom_name"]')?.addEventListener("blur", event => {
      const custom = event.target;
      if (!custom.hasAttribute("data-autosave-wait-input")) return;
      delete custom.dataset.autosaveWaitInput;
      if (!custom.value.trim()) custom.dispatchEvent(new Event("change", {bubbles: true}));
    });
    row.querySelector('[name$="-line_type"]').addEventListener('change', () => { refreshAccessoryRequired(row, true); scheduleDraft(); });
    row.addEventListener('input', () => refreshAccessoryRequired(row));
    // 「其他」加購配件存檔時會自動加進配件主檔（2026-10-15）：打字途中不觸發自動儲存，離開欄位（change）才存，
    // 避免把打到一半的字加進清單（T-138）。
    row.querySelector('[name$="-custom_name"]')?.addEventListener('input', event => {
      event.stopPropagation();
      refreshAccessoryRequired(row);
    });
    // 備註需要時才展開；已有備註的列預設展開（使用者 2026-10-21 T-50）。
    const noteToggle = row.querySelector('[data-accessory-note-toggle]');
    const notePanel = row.querySelector('[data-accessory-note]');
    const noteInput = notePanel?.querySelector('[name$="-note"]');
    noteToggle?.addEventListener('click', () => {
      const open = notePanel.hidden;
      notePanel.hidden = !open;
      noteToggle.setAttribute('aria-expanded', String(open));
      if (open) noteInput?.focus();
    });
    noteInput?.addEventListener('input', () => noteToggle?.classList.toggle('has-note', Boolean(noteInput.value.trim())));
    refreshAccessoryRequired(row);
    refreshAccessoryFullName(row);
    bindRemoveRow(row);
  }

  document.querySelectorAll("[data-accessory-row]").forEach(bindAccessoryRow);

  function appendAccessoryRow(sync = true) {
    const total = byId("id_accessories-TOTAL_FORMS");
    const html = byId("empty-accessory").innerHTML.replaceAll("__prefix__", total.value);
    byId("accessory-forms").insertAdjacentHTML("beforeend", html);
    const row = byId("accessory-forms").lastElementChild;
    bindAccessoryRow(row);
    bindCollaborativeFields(row);
    total.value = Number(total.value) + 1;
    if (sync) {
      syncCollaborativeField(total, true);
      row.querySelectorAll("input, select, textarea").forEach(input => {
        if (isCollaborativeField(input)) syncCollaborativeField(input, true);
      });
      scheduleDraft();
    }
  }
  byId("add-accessory").addEventListener("click", () => appendAccessoryRow());

  function appendOtherFeeRow(sync = true) {
    const total = byId("id_other_fees-TOTAL_FORMS");
    const html = byId("empty-other-fee").innerHTML.replaceAll("__prefix__", total.value);
    byId("other-fee-forms").insertAdjacentHTML("beforeend", html);
    const row = byId("other-fee-forms").lastElementChild;
    bindOtherFeeRow(row);
    bindCollaborativeFields(row);
    total.value = Number(total.value) + 1;
    if (sync) {
      syncCollaborativeField(total, true);
      row.querySelectorAll("input, select, textarea").forEach(input => {
        if (isCollaborativeField(input)) syncCollaborativeField(input, true);
      });
      scheduleDraft();
    }
  }
  byId("add-other-fee").addEventListener("click", () => appendOtherFeeRow());

  function refreshOtherFeeRequired(row) {
    if (row.classList.contains("is-pending-delete")) return;
    const nameInput = row.querySelector('[name$="-name"]');
    const amountInput = row.querySelector('[name$="-amount"]');
    const hasName = Boolean(nameInput?.value.trim());
    const hasAmount = Boolean(amountInput?.value.trim());
    if (nameInput) nameInput.required = hasAmount;
    if (amountInput) amountInput.required = hasName;
  }

  function bindOtherFeeRow(row) {
    row.querySelectorAll('[name$="-name"], [name$="-amount"]').forEach(input => {
      input.addEventListener("input", () => refreshOtherFeeRequired(row));
    });
    refreshOtherFeeRequired(row);
    bindRemoveRow(row);
  }

  document.querySelectorAll(".other-fee-row").forEach(bindOtherFeeRow);

  function bindRemoveRow(row) {
    const button = row.querySelector("[data-remove-row]");
    if (!button || button.dataset.bound === "1") return;
    button.dataset.bound = "1";
    button.addEventListener("click", () => {
      const deleteInput = row.querySelector('[name$="-DELETE"]');
      const label = row.dataset.rowLabel || "項目";
      const hasSavedId = Boolean(row.querySelector('[name$="-id"]')?.value);
      if (hasSavedId && !confirm(`確定刪除這筆${label}嗎？儲存後將無法復原。`)) return;
      if (deleteInput) {
        deleteInput.checked = true;
        deleteInput.value = "on";
      }
      row.querySelectorAll("input, select, textarea").forEach(input => {
        if (!input.name.endsWith("-DELETE") && !input.name.endsWith("-id")) {
          input.required = false;
        }
      });
      row.classList.add("is-pending-delete");
      validationSummary.hidden = true;
      // 訂單頁按刪除就自動儲存，不必等下一次修改（表單外以 form 屬性併入的列由文件層轉給訂單表單）。
      deleteInput?.dispatchEvent(new Event("change", {bubbles: true}));
      scheduleDraft();
    });
  }

  function isCollaborativeField(input) {
    if (!input?.name || input.disabled) return false;
    if (input.type === "file" || input.type === "submit" || input.type === "button") return false;
    return ![
      "csrfmiddlewaretoken",
      "_draft_id",
      "_draft_revision",
      "_remove_id_front",
      "_remove_id_back",
      "id_front_crop",
      "id_back_crop",
      "_field_versions",
    ].includes(input.name);
  }

  function readCollaborativeValue(input) {
    if (input.type === "checkbox") return input.checked ? (input.value || "on") : "";
    return input.value;
  }

  function collaborativeKind(input) {
    if (input.tagName === "TEXTAREA") return "textarea";
    if (input.tagName === "SELECT" || input.type === "checkbox") return "choice";
    if (["text", "email", "tel", "search"].includes(input.type)) return "text";
    return "scalar";
  }

  function updateFieldVersionsInput() {
    const versions = {};
    collaborativeFields.forEach((state, fieldName) => {
      versions[fieldName] = state.version;
    });
    fieldVersionsInput.value = JSON.stringify(versions);
  }

  function sendCollaborationMessage(payload) {
    if (collaborationSocket?.readyState !== WebSocket.OPEN) return false;
    collaborationSocket.send(JSON.stringify(payload));
    return true;
  }

  function syncCollaborativeField(input, immediate = false) {
    if (!isCollaborativeField(input) || applyingRemoteValue) return;
    const fieldName = input.name;
    const send = () => {
      const state = collaborativeFields.get(fieldName) || {
        version: 0,
        value: readCollaborativeValue(input),
      };
      const value = readCollaborativeValue(input);
      state.localValue = value;
      collaborativeFields.set(fieldName, state);
      sendCollaborationMessage({
        type: "field.update",
        field: fieldName,
        value,
        base_value: state.value ?? "",
        base_version: state.version || 0,
        kind: collaborativeKind(input),
      });
    };
    clearTimeout(collaborativeTimers.get(fieldName));
    if (immediate || !["text", "textarea"].includes(collaborativeKind(input))) {
      send();
    } else {
      collaborativeTimers.set(fieldName, window.setTimeout(send, 300));
    }
  }

  function bindCollaborativeFields(root = document) {
    root.querySelectorAll("input, select, textarea").forEach(input => {
      if (!isCollaborativeField(input) || input.dataset.collaborationBound === "1") return;
      input.dataset.collaborationBound = "1";
      if (!collaborativeFields.has(input.name)) {
        collaborativeFields.set(input.name, {
          version: 0,
          value: readCollaborativeValue(input),
        });
      }
      input.addEventListener("focus", () => {
        sendCollaborationMessage({type: "presence.focus", field: input.name});
      });
      input.addEventListener("blur", () => {
        syncCollaborativeField(input, true);
        sendCollaborationMessage({type: "presence.blur", field: input.name});
      });
      input.addEventListener("input", () => syncCollaborativeField(input));
      input.addEventListener("change", () => syncCollaborativeField(input, true));
    });
    updateFieldVersionsInput();
  }

  function ensureRemoteFormsetField(fieldName) {
    if (fieldName === "accessories-TOTAL_FORMS") return;
    if (fieldName === "other_fees-TOTAL_FORMS") return;
    const accessoryMatch = fieldName.match(/^accessories-(\d+)-/);
    if (accessoryMatch) {
      while (Number(byId("id_accessories-TOTAL_FORMS").value) <= Number(accessoryMatch[1])) {
        appendAccessoryRow(false);
      }
    }
    const feeMatch = fieldName.match(/^other_fees-(\d+)-/);
    if (feeMatch) {
      while (Number(byId("id_other_fees-TOTAL_FORMS").value) <= Number(feeMatch[1])) {
        appendOtherFeeRow(false);
      }
    }
  }

  function writeCollaborativeValue(fieldName, value) {
    if (fieldName === "accessories-TOTAL_FORMS") {
      while (Number(byId("id_accessories-TOTAL_FORMS").value) < Number(value)) {
        appendAccessoryRow(false);
      }
    }
    if (fieldName === "other_fees-TOTAL_FORMS") {
      while (Number(byId("id_other_fees-TOTAL_FORMS").value) < Number(value)) {
        appendOtherFeeRow(false);
      }
    }
    ensureRemoteFormsetField(fieldName);
    const input = orderForm.elements.namedItem(fieldName);
    if (!input || input instanceof RadioNodeList) return;
    applyingRemoteValue = true;
    if (input.type === "checkbox") {
      input.checked = Boolean(value);
    } else {
      input.value = value ?? "";
    }
    input.dispatchEvent(new Event("change", {bubbles: true}));
    applyingRemoteValue = false;
  }

  function renderRemotePresences() {
    document.querySelectorAll(".field.remote-editing").forEach(field => {
      field.classList.remove("remote-editing");
      field.style.removeProperty("--editor-color");
      field.querySelector(".field-editor-badge")?.remove();
    });
    const byField = new Map();
    remotePresences.forEach(presence => {
      if (!byField.has(presence.field)) byField.set(presence.field, []);
      byField.get(presence.field).push(presence);
    });
    byField.forEach((presences, fieldName) => {
      ensureRemoteFormsetField(fieldName);
      const input = orderForm.elements.namedItem(fieldName);
      const field = input?.closest?.(".field");
      if (!field) return;
      field.classList.add("remote-editing");
      field.style.setProperty("--editor-color", presences[0].color);
      const badge = document.createElement("small");
      badge.className = "field-editor-badge";
      badge.textContent = `${presences.map(item => item.editing_by).join("、")} 正在編輯`;
      field.appendChild(badge);
    });
  }

  function handleCollaborationMessage(message) {
    if (message.type === "snapshot") {
      Object.entries(message.fields || {}).forEach(([fieldName, state]) => {
        const existing = collaborativeFields.get(fieldName);
        const input = orderForm.elements.namedItem(fieldName);
        if (
          existing?.localValue !== undefined
          && input
          && readCollaborativeValue(input) !== state.value
        ) {
          syncCollaborativeField(input, true);
          return;
        }
        collaborativeFields.set(fieldName, {
          version: state.version,
          value: state.value,
        });
        if (document.activeElement !== input) writeCollaborativeValue(fieldName, state.value);
      });
      collaborativeFields.forEach((state, fieldName) => {
        if (state.localValue === undefined || message.fields?.[fieldName]) return;
        const input = orderForm.elements.namedItem(fieldName);
        if (input) syncCollaborativeField(input, true);
      });
      (message.presences || []).forEach(presence => {
        remotePresences.set(presence.client_id, presence);
      });
      updateFieldVersionsInput();
      renderRemotePresences();
      return;
    }
    if (message.type === "presence.focus" && message.client_id !== collaborationClientId) {
      remotePresences.set(message.client_id, message);
      renderRemotePresences();
      return;
    }
    if (["presence.blur", "presence.leave"].includes(message.type)) {
      remotePresences.delete(message.client_id);
      renderRemotePresences();
      return;
    }
    if (message.type === "field.updated") {
      const current = collaborativeFields.get(message.field) || {};
      const input = orderForm.elements.namedItem(message.field);
      const inputValue = input ? readCollaborativeValue(input) : null;
      const isMine = message.client_id === collaborationClientId;
      const hasUnsavedLocalEdit = (
        input
        && document.activeElement === input
        && inputValue !== current.value
      );

      if (!isMine && hasUnsavedLocalEdit) {
        collaborationStatus.hidden = false;
        collaborationStatus.textContent = `${message.updated_by} 也修改了目前欄位，離開欄位時將進行合併檢查`;
        return;
      }

      current.version = message.version;
      current.value = message.value;
      delete current.localValue;
      collaborativeFields.set(message.field, current);
      if (!isMine || message.merged) {
        writeCollaborativeValue(message.field, message.value);
      } else if (input && inputValue !== message.value) {
        syncCollaborativeField(input, true);
      }
      updateFieldVersionsInput();
      collaborationStatus.hidden = false;
      collaborationStatus.textContent = message.merged
        ? `${message.updated_by} 的修改已安全合併`
        : `${message.updated_by} 已更新欄位`;
      window.setTimeout(() => collaborationStatus.hidden = true, 2500);
      return;
    }
    if (message.type === "field.conflict") {
      const input = orderForm.elements.namedItem(message.field);
      collaborationConflict = {...message, input};
      const label = input?.closest(".field")?.querySelector("label")?.textContent.trim() || message.field;
      conflictMessage.textContent = `${label}已由 ${message.updated_by || "其他人員"} 更新。請選擇要採用哪個內容。`;
      conflictPanel.hidden = false;
      collaborativeFields.set(message.field, {
        version: message.server_version,
        value: message.server_value,
        localValue: message.my_value,
      });
      updateFieldVersionsInput();
    }
  }

  function connectCollaboration() {
    if (orderFormConfig.reception_mode) return;
    if (!draftId.value || submittingOrder) return;
    if ([WebSocket.OPEN, WebSocket.CONNECTING].includes(collaborationSocket?.readyState)) return;
    clearTimeout(collaborationReconnectTimer);
    const protocol = location.protocol === "https:" ? "wss:" : "ws:";
    collaborationSocket = new WebSocket(
      `${protocol}//${location.host}/ws/orders/drafts/${draftId.value}/?${collaborationClientId}`,
    );
    collaborationSocket.addEventListener("open", () => {
      collaborationReconnectDelay = 1000;
      collaborationStatus.hidden = false;
      collaborationStatus.textContent = "即時共編已連線";
      clearInterval(collaborationPingTimer);
      collaborationPingTimer = window.setInterval(
        () => sendCollaborationMessage({type: "ping"}),
        20000,
      );
      window.setTimeout(() => collaborationStatus.hidden = true, 1800);
    });
    collaborationSocket.addEventListener("message", event => {
      handleCollaborationMessage(JSON.parse(event.data));
    });
    collaborationSocket.addEventListener("close", () => {
      clearInterval(collaborationPingTimer);
      remotePresences.clear();
      renderRemotePresences();
      if (submittingOrder) return;
      collaborationStatus.hidden = false;
      collaborationStatus.textContent = "即時共編連線中斷，正在重新連線…";
      collaborationReconnectTimer = window.setTimeout(
        connectCollaboration,
        collaborationReconnectDelay,
      );
      collaborationReconnectDelay = Math.min(collaborationReconnectDelay * 2, 15000);
    });
  }

  byId("accept-server-value").addEventListener("click", () => {
    if (!collaborationConflict) return;
    writeCollaborativeValue(
      collaborationConflict.field,
      collaborationConflict.server_value,
    );
    conflictPanel.hidden = true;
    collaborationConflict = null;
  });

  byId("keep-my-value").addEventListener("click", () => {
    if (!collaborationConflict) return;
    const conflict = collaborationConflict;
    sendCollaborationMessage({
      type: "field.update",
      field: conflict.field,
      value: conflict.my_value,
      base_value: conflict.server_value,
      base_version: conflict.server_version,
      kind: collaborativeKind(conflict.input),
      force: true,
    });
    conflictPanel.hidden = true;
    collaborationConflict = null;
  });

  function flushCollaborativeChanges() {
    collaborativeTimers.forEach((timer, fieldName) => {
      clearTimeout(timer);
      const input = orderForm.elements.namedItem(fieldName);
      if (input && !(input instanceof RadioNodeList)) {
        syncCollaborativeField(input, true);
      }
    });
    collaborativeTimers.clear();
    updateFieldVersionsInput();
  }

  function setDraftStatus(state, text) {
    draftStatus.className = `draft-status ${state}`;
    draftStatusMessage.textContent = text;
  }

  function enableDraftDelete(draftPk) {
    if (!draftDeleteForm || !draftDeleteButtons.length || !draftPk) return;
    draftDeleteForm.action = draftDeleteForm.dataset.deleteUrlTemplate.replace(
      "00000000-0000-0000-0000-000000000000",
      draftPk,
    );
    draftDeleteButtons.forEach(button => { button.hidden = false; });
  }

  draftDeleteForm?.addEventListener("submit", async event => {
    event.preventDefault();
    if (!confirm("確定刪除這份草稿及暫存的證件照片嗎？刪除後無法復原。")) return;
    draftDeleteButtons.forEach(button => {
      button.disabled = true;
      button.textContent = "刪除中…";
    });
    try {
      const response = await fetch(draftDeleteForm.action, {
        method: "POST",
        headers: {
          "Accept": "application/json",
          "X-CSRFToken": draftDeleteForm.querySelector("[name=csrfmiddlewaretoken]").value,
        },
      });
      const data = await failureCopy().readJson(response);
      if (!response.ok || !data.ok) {
        throw new Error(data.error
          || failureCopy().fromResponse(response, {what: "草稿沒有刪除", again: "再按一次也不會好"})
          || "目前無法刪除草稿，請重新整理頁面確認後再試一次。");
      }
      submittingOrder = true;
      location.assign(data.redirect_url);
    } catch (error) {
      draftDeleteButtons.forEach(button => {
        button.disabled = false;
        button.textContent = button.dataset.label;
      });
      setDraftStatus("error", failureCopy().fromError(error, {what: "草稿沒有刪除"}) || error.message);
    }
  });

  function setExclusiveEditingLocked(locked) {
    orderForm.classList.toggle("is-editing-locked", locked);
    // 以 form 屬性併入、放在表單外的欄位（例如其他費用）一併鎖定；頁底的刪除鈕（T-433）跟操作列那顆一起停用。
    new Set([...orderForm.querySelectorAll("input, select, textarea, button"), ...draftDeleteButtons, ...orderForm.elements]).forEach(control => {
      if (control.type === "hidden") return;
      if (locked) {
        if (control.disabled) control.dataset.wasDisabled = "1";
        control.disabled = true;
        control.dataset.lockDisabled = "1";
      } else if (control.dataset.lockDisabled === "1") {
        if (control.dataset.wasDisabled !== "1") control.disabled = false;
        delete control.dataset.lockDisabled;
        delete control.dataset.wasDisabled;
      }
    });
  }

  async function refreshDraftPresence() {
    if (editingOrderId && orderForm.hasAttribute("data-inline-order")) return;
    if (editingOrderId) {
      try {
        const response = await fetch(`/orders/${editingOrderId}/edit/presence/`, {
        busy: false,
          method: "POST",
          headers: {"X-CSRFToken": document.querySelector("[name=csrfmiddlewaretoken]").value},
        });
        const data = await response.json();
        if (!response.ok || !data.ok) return;
        editingPresence.hidden = false;
        editingPresence.className = data.mine
          ? "editing-presence mine"
          : "editing-presence warning";
        editingPresence.textContent = data.mine
          ? `目前由你（${data.editing_by}）編輯這筆訂單`
          : `${data.editing_by} 正在編輯這筆訂單，目前只能查看`;
        setExclusiveEditingLocked(!data.mine);
      } catch (error) {
        // 編輯狀態屬輔助提醒，版本檢查仍會防止覆蓋。
      }
      return;
    }
    if (!draftId.value) {
      editingPresence.hidden = true;
      return;
    }
    try {
      const response = await fetch(`/orders/drafts/${draftId.value}/presence/`, {
        busy: false,
        method: "POST",
        headers: {"X-CSRFToken": document.querySelector("[name=csrfmiddlewaretoken]").value},
      });
      const data = await response.json();
      if (!response.ok || !data.ok) return;
      editingPresence.hidden = false;
      editingPresence.className = data.mine
        ? "editing-presence mine"
        : "editing-presence warning";
      editingPresence.textContent = data.mine
        ? `目前由你（${data.editing_by}）編輯這筆草稿`
        : `${data.editing_by} 正在編輯這筆草稿，目前只能查看`;
      setExclusiveEditingLocked(!data.mine);
    } catch (error) {
      // 編輯狀態屬輔助提醒，連線短暫失敗時不阻擋填單。
    }
  }

  function showSavedPhoto(fieldName, url, original = url, size) {
    const input = byId(`id_${fieldName}`);
    const card = input.closest(".capture-card");
    const clearButton = card.querySelector("[data-clear-file]");
    let state = card.querySelector(`[data-saved-photo="${fieldName}"]`);
    const preview = card.querySelector(`[data-photo-preview="${fieldName}"]`);
    const sideLabel = fieldName === "id_front" ? "正面" : "反面";

    if (!url) {
      state?.remove();
      card.classList.remove("has-saved-photo");
      clearButton.dataset.existingPhoto = "0";
      if (preview) {
        setServerPhoto(preview, "");
        preview.removeAttribute("src");
        preview.hidden = true;
      }
      refreshPhotoButtons();
      return;
    }

    if (!state) {
      state = document.createElement("div");
      state.className = "saved-photo-state";
      state.dataset.savedPhoto = fieldName;
      state.innerHTML = `
        <span><strong>已暫存${sideLabel}照片</strong><small>${orderFormConfig.saved_photo_hint}</small></span>
        <a target="_blank">查看原圖</a>
        <button type="button">更換</button>
      `;
      state.querySelector("button").addEventListener("click", () => input.click());
      clearButton.before(state);
    }
    state.querySelector("a").href = original;
    if (preview) {
      setServerPhoto(preview, url, original, size);
      preview.src = url;
      preview.hidden = false;
      renderIdCard(fieldName);
    }
    card.classList.add("has-saved-photo");
    clearButton.dataset.existingPhoto = "1";
    refreshPhotoButtons();
  }

  function scheduleDraft() {
    if (editingOrderId || submittingOrder || !draftUserEdited) return;
    clearTimeout(draftTimer);
    setDraftStatus("pending", "尚有變更，將自動儲存…");
    draftTimer = window.setTimeout(saveDraft, 5000);
  }

  // 草稿存檔失敗的原因（T-472）：伺服器有寫原因就照用；5xx 依 T-461 分流成程式錯誤或系統更新中。
  function draftFailure(response, data) {
    const copy = failureCopy();
    const requestId = copy.requestIdOf(response);
    const found = copy.kind({status: response.status, requestId});
    if (found === "unavailable") {
      return Object.assign(new Error(copy.unavailableText({what: "草稿還沒存", auto: true})), {retry: true});
    }
    if (data.error) return new Error(data.error);
    if (found === "bug") return new Error(copy.bugText({what: "草稿沒有存進去", keep: true, note: "剛才填了什麼", requestId}));
    return new Error("草稿儲存失敗");
  }
  function retryDraftLater() {
    if (draftRetryTimer) return;
    draftRetryTimer = window.setTimeout(() => { draftRetryTimer = null; saveDraft(); }, failureCopy().RETRY_SECONDS * 1000);
  }
  window.addEventListener("online", () => {
    if (!draftRetryTimer) return;
    clearTimeout(draftRetryTimer);
    draftRetryTimer = null;
    saveDraft();
  });

  async function saveDraft() {
    if (editingOrderId) return;
    clearTimeout(draftTimer);
    clearTimeout(draftRetryTimer);
    draftRetryTimer = null;
    if (draftSaving) {
      draftQueued = true;
      return;
    }
    draftSaving = true;
    setDraftStatus("saving", "草稿儲存中…");
    const requestPhotoVersion = {...photoVersion};
    const requestPhotoDirty = {...photoDirty};
    const requestPhotoRemoved = {
      id_front: byId("remove-id-front").value === "1",
      id_back: byId("remove-id-back").value === "1",
    };
    const requestIntakeVersion = new Map(intakeFileVersion);
    const payload = new FormData(orderForm);
    if (!requestPhotoDirty.id_front) payload.delete("id_front");
    if (!requestPhotoDirty.id_back) payload.delete("id_back");
    orderForm.querySelectorAll('input[type="file"]').forEach(input => {
      if (!(input.name in photoDirty) && !intakeFileVersion.has(input.name)) payload.delete(input.name);
    });
    const hasFiles = [...payload.values()].some(value => value instanceof File && value.size > 0);
    if (hasFiles) setDraftStatus("saving", "附件上傳中…");
    try {
      const draftUrl = orderFormConfig.urls.draft_save;
      const headers = {"X-CSRFToken": document.querySelector("[name=csrfmiddlewaretoken]").value};
      // 有檔案時改用可回報進度的上傳，畫面顯示百分比；只有文字時維持背景儲存、不打擾。
      const response = hasFiles && window.dmisBusy
        ? await window.dmisBusy.upload(draftUrl, payload, {headers})
        : await fetch(draftUrl, {busy: false, method: "POST", headers, body: payload});
      const data = await failureCopy().readJson(response);
      if (!response.ok || !data.ok) throw draftFailure(response, data);
      draftId.value = data.id;
      draftRevision.value = data.revision;
      enableDraftDelete(data.id);
      ["id_front", "id_back"].forEach(fieldName => {
        if (photoVersion[fieldName] !== requestPhotoVersion[fieldName]) return;
        if (requestPhotoDirty[fieldName] || requestPhotoRemoved[fieldName]) {
          photoDirty[fieldName] = false;
          byId(`remove-${fieldName.replaceAll("_", "-")}`).value = "0";
        }
        showSavedPhoto(fieldName, data.photos[fieldName], data.photo_originals?.[fieldName], data.photo_sizes?.[fieldName]);
      });
      requestIntakeVersion.forEach((version, name) => {
        if (intakeFileVersion.get(name) === version) intakeFileVersion.delete(name);
      });
      history.replaceState(null, "", wizardStep ? `${data.edit_url}&step=${wizardStep}` : data.edit_url);
      setDraftStatus("saved", `草稿已儲存 ${data.updated_at}`);
      refreshDraftPresence();
      connectCollaboration();
      document.dispatchEvent(new CustomEvent("draft-saved", {detail: data}));
    } catch (error) {
      const offline = failureCopy().kind({error}) === "offline";
      setDraftStatus("error", offline ? failureCopy().offlineText({what: "草稿還沒存", auto: true}) : error.message);
      if (offline || error.retry) retryDraftLater();
    } finally {
      draftSaving = false;
      if (draftQueued) {
        draftQueued = false;
        saveDraft();
      }
      document.dispatchEvent(new CustomEvent("draft-save-finished"));
    }
  }

  orderForm.addEventListener("input", scheduleDraft);
  orderForm.addEventListener("change", scheduleDraft);
  orderForm.addEventListener("change", event => {
    const input = event.target;
    if (editingOrderId || !(input instanceof HTMLInputElement) || input.type !== "file" || input.name in photoDirty) return;
    intakeFileVersion.set(input.name, (intakeFileVersion.get(input.name) || 0) + 1);
    if (!input.files.length) return;
    // 選好檔案就開始上傳，填寫其他欄位時檔案已在背景傳送。
    clearTimeout(draftTimer);
    draftTimer = window.setTimeout(saveDraft, 300);
  });

  // 送出這一步前，尚未存進草稿的檔案先以草稿上傳（畫面顯示百分比）；已存好的檔案不再隨表單重送。
  function hasPendingUploads() {
    return Object.values(photoDirty).some(Boolean) || intakeFileVersion.size > 0;
  }
  function holdStoredFiles() {
    orderForm.querySelectorAll('input[type="file"]').forEach(input => {
      const pending = input.name in photoDirty ? photoDirty[input.name] : intakeFileVersion.has(input.name);
      if (pending || !input.files.length || input.disabled) return;
      input.disabled = true;
      heldFileInputs.add(input);
    });
  }
  function releaseStoredFiles() {
    heldFileInputs.forEach(input => { input.disabled = false; });
    heldFileInputs.clear();
  }
  async function flushDraftUploads() {
    for (let attempt = 0; attempt < 3 && hasPendingUploads(); attempt += 1) {
      while (draftSaving) await new Promise(resolve => document.addEventListener("draft-save-finished", resolve, {once: true}));
      if (hasPendingUploads()) await saveDraft();
    }
    return !hasPendingUploads();
  }
  window.addEventListener("submit", async event => {
    if (event.target !== orderForm || editingOrderId || resumingSubmit) return;
    if (!hasPendingUploads()) {
      holdStoredFiles();
      window.setTimeout(() => { if (event.defaultPrevented) releaseStoredFiles(); }, 0);
      return;
    }
    event.preventDefault();
    event.stopPropagation();
    clearTimeout(draftTimer);
    const submitter = event.submitter?.form === orderForm ? event.submitter : undefined;
    // 草稿上傳失敗時照舊連同檔案一起送出，不讓使用者卡住。
    if (await flushDraftUploads()) holdStoredFiles();
    resumingSubmit = true;
    try {
      orderForm.requestSubmit(submitter);
    } finally {
      resumingSubmit = false;
    }
  }, true);
  window.addEventListener("pageshow", releaseStoredFiles);
  if (editingOrderId) {
    orderForm.addEventListener("input", () => { editFormDirty = true; });
    orderForm.addEventListener("change", () => { editFormDirty = true; });
    document.querySelectorAll("[data-cancel-edit]").forEach(link => {
      link.addEventListener("click", event => {
        if (editFormDirty && !confirm("尚有未儲存的修改，確定要放棄並離開嗎？")) {
          event.preventDefault();
        }
      });
    });
    window.addEventListener("beforeunload", event => {
      if (!editFormDirty || submittingOrder) return;
      event.preventDefault();
      event.returnValue = "";
    });
  }
  function showValidationSummary(firstInvalid = null, {instant = false} = {}) {
    const invalidFields = [...orderForm.querySelectorAll(".has-error, :invalid")]
      .filter(node => !node.closest(".is-pending-delete") && !node.closest("[data-wizard-panel][hidden]"));
    const labels = [];
    invalidFields.forEach(node => {
      const field = node.classList.contains("field") ? node : node.closest(".field");
      const label = field?.querySelector("label")?.textContent
        ?.replace("必填", "").trim();
      if (label && !labels.includes(label)) labels.push(label);
      const section = node.closest("details.form-section");
      if (section) section.open = true;
    });
    if (!labels.length) return;
    const action = editingOrderId ? "儲存修改" : wizardStep ? "前往下一步" : "建立訂單";
    validationSummary.hidden = false;
    validationSummary.innerHTML = `
      <strong>目前無法${action}</strong>
      <span>請先處理：${labels.join("、")}。</span>
    `;
    const target = firstInvalid || invalidFields[0];
    window.setTimeout(() => {
      // 進頁就帶錯誤（伺服器退回某一步）時瞬間定位；全站 html 是 smooth，要明講 instant。
      target?.scrollIntoView({behavior: instant ? "instant" : "smooth", block: "center"});
      const control = target?.matches("input, select, textarea, button") ? target : target?.querySelector("input, select, textarea");
      // 可搜尋下拉的原生 select 藏在搜尋框後面，焦點給看得到、能打字的搜尋框。
      const visible = control?.matches(".searchable-select__native") ? byId(`${control.id}-search`) || control : control;
      visible?.focus({preventScroll: true});
    }, 80);
  }

  let invalidFocusPending = false;
  orderForm.addEventListener("invalid", event => {
    if (invalidFocusPending) return;
    invalidFocusPending = true;
    showValidationSummary(event.target);
    window.setTimeout(() => {
      invalidFocusPending = false;
    }, 120);
  }, true);
  orderForm.addEventListener("input", () => {
    validationSummary.hidden = true;
  });
  // 證件號碼即時檢查（UAT U-05，使用者 2026-11-03 選 A）：規則同 sales/services/identity_number.py，以伺服器為準。
  // 錯誤直接寫在欄位下方；setCustomValidity 讓「下一步」先擋下並捲到這一格。
  const ownerIdNumber = byId("id_owner_id_number");
  const TW_CITY_CODES = {A: 10, B: 11, C: 12, D: 13, E: 14, F: 15, G: 16, H: 17, I: 34, J: 18, K: 19, L: 20, M: 21,
    N: 22, O: 35, P: 23, Q: 24, R: 25, S: 26, T: 27, U: 28, V: 29, W: 32, X: 30, Y: 31, Z: 33};
  function ownerIdProblem(type, raw) {
    const value = (raw || "").trim().toUpperCase();
    if (!value) return "";
    if (type === "company") {
      return /^\d{8}$/.test(value) ? "" : "統一編號要 8 個數字，請對照公司資料重新輸入。如果車主是個人，請先把上方「車主類型」改掉。";
    }
    if (type === "foreign") {
      return /^[A-Z0-9]{6,20}$/.test(value) ? "" : "證件號碼只能有英文字母和數字，長度 6 到 20 碼，請對照居留證或護照重新輸入。";
    }
    if (!/^[A-Z][12]\d{8}$/.test(value)) {
      return "身分證字號格式不對：共 10 碼，第 1 碼是英文字母、第 2 碼是 1 或 2，後面 8 個數字。請對照證件重新輸入；外籍或公司請先把上方「車主類型」改掉。";
    }
    const code = TW_CITY_CODES[value[0]];
    const digits = [...value.slice(1)].map(Number);
    const total = Math.floor(code / 10) + (code % 10) * 9
      + digits.slice(0, 8).reduce((sum, digit, index) => sum + digit * (8 - index), 0) + digits[8];
    return total % 10 === 0 ? "" : "身分證字號的檢查碼對不上，應該有一碼打錯了，請對照證件逐碼重新輸入。";
  }
  // 既有訂單沿用原本的證號與車主類型時不檢查（與伺服器相同），舊資料不會卡住訂單頁的自動儲存。
  const savedOwnerId = [ownerIdNumber?.value.trim().toUpperCase(), ownerType?.value];
  function checkOwnerIdNumber(show) {
    if (!ownerIdNumber || ownerIdNumber.disabled || ownerIdNumber.readOnly) return;
    const unchanged = editingOrderId && ownerIdNumber.value.trim().toUpperCase() === savedOwnerId[0]
      && ownerType?.value === savedOwnerId[1];
    const problem = unchanged ? "" : ownerIdProblem(ownerType?.value, ownerIdNumber.value);
    ownerIdNumber.setCustomValidity(problem);
    const field = ownerIdNumber.closest("[data-field-container]");
    if (!field) return;
    let live = field.querySelector("[data-id-number-error]");
    if (!live) {
      live = document.createElement("small");
      live.className = "field-error";
      live.dataset.idNumberError = "";
      live.id = "id_owner_id_number_live_error";
      live.hidden = true;
      field.append(live);
    }
    // 伺服器退回的錯誤在使用者改過之後交給即時檢查，避免同一句出現兩次。
    if (show) byId("id_owner_id_number_errors")?.remove();
    const visible = Boolean(problem) && (show || !live.hidden);
    live.textContent = problem;
    live.hidden = !visible;
    field.classList.toggle("has-error", visible || Boolean(byId("id_owner_id_number_errors")));
    if (visible) ownerIdNumber.setAttribute("aria-describedby", live.id);
    ownerIdNumber.toggleAttribute("aria-invalid", visible);
  }
  if (ownerIdNumber) {
    ownerIdNumber.addEventListener("input", () => checkOwnerIdNumber(false));
    ownerIdNumber.addEventListener("change", () => checkOwnerIdNumber(true));
    ownerIdNumber.addEventListener("invalid", () => checkOwnerIdNumber(true));
    ownerType?.addEventListener("change", () => checkOwnerIdNumber(Boolean(ownerIdNumber.value.trim())));
    checkOwnerIdNumber(false);
  }
  // 訂金一律留空由人員填寫，不自動帶入（使用者 2026-10-10）；分期時提示配件加購金額供參考。
  const depositAmount = byId("id_deposit_amount");
  const depositHint = byId("deposit-hint");
  function accessoryPurchaseTotal() {
    // 配件金（T-305）只折配件、最多折到配件小計 0 元；與伺服器 services/accessory_credit.py 同一算法，規則值由主檔資料帶來。
    let subtotal = 0, priceOnly = 0;
    const credits = [];
    document.querySelectorAll("[data-accessory-row]").forEach(row => {
      if (row.classList.contains("is-pending-delete")) return;
      if (row.querySelector('[name$="-line_type"]')?.value === "gift") return;
      const productValue = row.querySelector('[name$="-accessory_product"]')?.value;
      const named = productValue || row.querySelector('[name$="-custom_name"]')?.value.trim();
      if (!named) return;
      const amount = Number(row.querySelector('[name$="-amount"]')?.value || 0);
      const product = accessoryProductData[productValue];
      if (product?.credit) {
        credits.push({face: -amount, coversLabor: product.covers_labor !== false});
        return;
      }
      const quantity = Number(row.querySelector('[name$="-quantity"]')?.value || 0);
      subtotal += (amount + Number(row.querySelector('[name$="-labor_fee"]')?.value || 0)) * quantity;
      priceOnly += amount * quantity;
    });
    let remaining = null, applied = 0;
    credits.forEach(credit => {
      if (remaining === null) remaining = Math.max(credit.coversLabor ? subtotal : priceOnly, 0);
      const use = Math.min(credit.face, remaining);
      remaining -= use;
      applied += use;
    });
    return subtotal - applied;
  }
  function otherFeeTotal() {
    return [...document.querySelectorAll("#other-fee-forms [data-dynamic-row]")].reduce((sum, row) => {
      if (row.classList.contains("is-pending-delete") || !row.querySelector('[name$="-name"]')?.value.trim()) return sum;
      return sum + (Number(row.querySelector('[name$="-amount"]')?.value || 0) || 0);
    }, 0);
  }
  // 分期公司負擔的車款＝付款明細裡分期那幾筆；沒有明細時視為整筆車價（與 SalesOrder.installment_split_amount 一致）。
  function installmentFinancedAmount() {
    let rows = [];
    try { rows = JSON.parse(byId("id_payment_splits")?.value || "[]"); if (typeof rows === "string") rows = JSON.parse(rows); } catch (error) { rows = []; }
    if (!Array.isArray(rows) || !rows.length) return Number(byId("id_vehicle_price")?.value || 0) || 0;
    return rows.reduce((sum, row) => sum + (row?.method === "installment" ? Number(row.amount || 0) || 0 : 0), 0);
  }
  function depositGuidance() {
    if (!depositHint || !depositAmount || depositAmount.disabled || editingOrderId) return;
    depositHint.textContent = paymentType.value === "installment"
      ? "分期：訂金從上面的「分期外應收」扣，依客人這次實際付的金額填寫；沒有收訂金請留空。"
      : "現金：請依客人這次實際要付的金額填寫；沒有收訂金請留空。";
  }
  paymentType.addEventListener("change", depositGuidance);
  depositGuidance();
  // 訂金頁的目前金額：車價＋牌險費＋（指定號碼的選號費）＋配件（只計加購），與總價試算同一組欄位。
  // 牌險費留空時寫「另計」、不列入合計，客人看不到也推算不出系統算出的金額（使用者 2026-10-20）。
  // 分期單改列「分期外應收」（UAT U-04）：客人自付的車款（多筆付款時）＋牌險費＋選號費＋配件＋開辦費＋其他費用，
  // 車價分期金額另列一行、不加進合計，與訂購單、交車對帳同一口徑（customer_receivable.installment_customer_part）。
  const intakeTotals = orderForm.querySelector("[data-intake-totals]");
  function updateIntakeTotals() {
    if (!intakeTotals) return;
    const amountOf = id => { const node = byId(id); return node && node.value !== "" ? Number(node.value) || 0 : null; };
    const installment = paymentType.value === "installment";
    // 選號費只在「指定號碼」且有填金額時列出，與 preDiscountTotal 的計算條件一致（使用者 2026-10-17）。
    const selection = plateChoice.value === "watch" ? amountOf("id_plate_selection_fee") : null;
    const showSelection = Boolean(selection);
    // 填 0 就照實顯示 0。分期單留空＝不向客人收（本店吸收，T-195），和填 0 一樣算 0、不寫「另計」。
    const typedPlate = amountOf("id_plate_insurance_fee");
    const platePending = typedPlate == null && !installment;
    const vehicle = amountOf("id_vehicle_price");
    // 微電車分期（T-521）：分期金額可大於車價，超出部分抵掉其他費用（自付車款為負，列「分期代付其他費用」）。
    const microInstallment = installment && vehicleEnergyType?.value === "micro_electric";
    const financed = installment
      ? (microInstallment ? installmentFinancedAmount() : Math.min(installmentFinancedAmount(), vehicle || 0)) : 0;
    const values = {
      vehicle: installment
        ? (microInstallment ? (vehicle || 0) - financed : Math.max((vehicle || 0) - financed, 0)) : vehicle,
      plate: typedPlate == null && installment ? 0 : typedPlate,
      accessories: accessoryPurchaseTotal(),
    };
    if (showSelection) values.selection = selection;
    if (installment) {
      values.opening = amountOf("id_installment_opening_fee") || 0;
      values.other = otherFeeTotal();
    }
    values.sum = Object.values(values).reduce((sum, value) => sum + (value || 0), 0);
    values.financed = financed;
    const shown = {
      vehicle: !installment || values.vehicle !== 0,
      selection: showSelection,
      opening: installment,
      other: installment && values.other > 0,
    };
    Object.entries(shown).forEach(([key, visible]) => {
      intakeTotals.querySelector(`[data-intake-total-cell="${key}"]`).hidden = !visible;
    });
    intakeTotals.querySelector("[data-intake-total-vehicle-label]").textContent = installment
      ? (values.vehicle < 0 ? "分期代付其他費用" : "自付車款") : "車價";
    // 第一個看得到的格子不放「＋」；欄數跟著格數走，超過三格時窄卡片改逐行明細（order-wizard.css）。
    const grid = intakeTotals.querySelector(".intake-totals__grid");
    const addends = [...grid.querySelectorAll(".intake-totals__cell:not(.intake-totals__cell--sum)")].filter(cell => !cell.hidden);
    addends.forEach((cell, index) => cell.classList.toggle("intake-totals__cell--plus", index > 0));
    grid.style.setProperty("--totals-cols", String(addends.length));
    grid.toggleAttribute("data-totals-wide", addends.length > 3);
    intakeTotals.querySelector("[data-intake-financed]").hidden = !installment;
    // 微電車分期只寫「分期」與金額，不寫由誰支付（T-521，使用者 2026-12-10）；一般車照舊。
    const financedLabel = intakeTotals.querySelector(".intake-totals__financed-label");
    const financedNote = intakeTotals.querySelector(".intake-totals__financed-note");
    if (financedLabel) {
      financedLabel.dataset.defaultText ??= financedLabel.textContent;
      financedLabel.textContent = microInstallment ? "分期" : financedLabel.dataset.defaultText;
    }
    if (financedNote) {
      financedNote.dataset.defaultText ??= financedNote.textContent;
      financedNote.textContent = microInstallment ? "不算在上面的合計" : financedNote.dataset.defaultText;
    }
    const sumLabel = installment ? "分期外應收" : showSelection ? "四項合計" : "三項合計";
    intakeTotals.querySelector("[data-intake-total-label]").textContent = platePending ? "合計（牌險另計）" : sumLabel;
    intakeTotals.querySelector("[data-intake-total-note-text]").textContent = installment
      ? "分期外應收＝客人自己要付的錢（訂金從這裡扣）。配件只計加購（不含贈品）；優惠另計，送出時依實際明細重新計算。"
      : "配件只計加購（不含贈品）；其他費用與優惠另計，送出時依實際明細重新計算。";
    intakeTotals.querySelector("[data-intake-plate-pending-note]").hidden = !platePending;
    intakeTotals.querySelectorAll("[data-intake-total]").forEach(node => {
      const value = values[node.dataset.intakeTotal];
      const pending = node.dataset.intakeTotal === "plate" && platePending;
      node.classList.toggle("is-pending", pending);
      node.textContent = pending ? "另計" : value == null ? "—" : `${Math.round(value).toLocaleString("zh-TW")} 元`;
    });
    // T-399 A-06（使用者 2026-12-03 選 A）：合計－已收訂金＝尾款，數字就是上面的合計與訂金欄；
    // 牌險照系統算時合計不含牌險、仍不顯示試算金額，兩個標籤都加「（牌險另計）」。多收時尾款停在 0（同伺服器）。
    const balanceBox = intakeTotals.querySelector("[data-intake-balance]");
    if (balanceBox) {
      const depositValue = Number(depositAmount?.value || 0) || 0;
      const yuan = value => `${Math.round(value).toLocaleString("zh-TW")} 元`;
      // 車行單的應收要扣傭金、建單前算不出來，先不列（待使用者決定）。
      balanceBox.hidden = vehicle == null || sourceType?.value === "dealer";
      balanceBox.querySelector("[data-intake-balance-sum-label]").textContent = platePending ? "合計（牌險另計）" : sumLabel;
      balanceBox.querySelector('[data-intake-balance="sum"]').textContent = yuan(values.sum);
      balanceBox.querySelector('[data-intake-balance="deposit"]').textContent = depositValue ? `−${yuan(depositValue)}` : yuan(0);
      balanceBox.querySelector("[data-intake-balance-label]").textContent = platePending ? "尾款（牌險另計）" : "尾款";
      balanceBox.querySelector('[data-intake-balance="balance"]').textContent = yuan(Math.max(values.sum - depositValue, 0));
    }
    // 分期單訂金超過分期外應收只提醒、不擋（UAT U-06 方案 A）；超過總價由伺服器擋下。牌險另計時合計不完整，不提醒。
    const depositField = depositAmount?.closest("[data-field-container]");
    if (depositField) {
      let overHint = depositField.querySelector("[data-deposit-over-hint]");
      if (!overHint) {
        overHint = document.createElement("small");
        overHint.className = "help-text";
        overHint.dataset.depositOverHint = "";
        overHint.setAttribute("role", "status");
        depositField.append(overHint);
      }
      const deposit = Number(depositAmount.value || 0) || 0;
      const over = installment && !platePending && deposit > values.sum;
      overHint.hidden = !over;
      overHint.textContent = over
        ? `訂金比分期外應收多 ${Math.round(deposit - values.sum).toLocaleString("zh-TW")} 元；多收的部分尾款會停在 0，請確認客人真的多付。`
        : "";
    }
  }
  orderForm.addEventListener("input", updateIntakeTotals);
  orderForm.addEventListener("change", updateIntakeTotals);
  updateIntakeTotals();
  // 總價優惠：即時試算優惠前／後總價（與後端 pre_discount_total 同一組項目），送出時由伺服器依實際明細重算。
  const discountBox = orderForm.querySelector("[data-intake-discount]");
  if (discountBox) {
    const money = value => `${Math.round(value).toLocaleString("zh-TW")} 元`;
    const numberOf = id => Number(byId(id)?.value || 0) || 0;
    const discountModes = [...discountBox.querySelectorAll('[name="intake_discount_mode"]')];
    const discountAmount = byId("id_intake_discount_amount");
    const discountRate = byId("id_intake_discount_rate");
    const preview = discountBox.querySelector("[data-discount-preview]");
    const beforeOutput = discountBox.querySelector("[data-discount-before]");
    const afterOutput = discountBox.querySelector("[data-discount-after]");
    const deltaOutput = discountBox.querySelector("[data-discount-delta]");
    const currentMode = () => discountModes.find(input => input.checked)?.value || "amount";
    function preDiscountTotal() {
      const installment = paymentType.value === "installment";
      const plateSelection = plateChoice.value === "watch" ? numberOf("id_plate_selection_fee") : 0;
      return numberOf("id_vehicle_price") + plateAmountForTotals()
        + plateSelection + numberOf("id_lien_registration_fee")
        + (installment ? numberOf("id_installment_opening_fee") : 0)
        + accessoryPurchaseTotal() + otherFeeTotal();
    }
    function rateLabel(rate) {
      return `${String(rate).replace(/\.?0+$/, "")} 折`;
    }
    function updateDiscountPreview() {
      const mode = currentMode();
      discountBox.querySelectorAll("[data-discount-panel]").forEach(panel => {
        const active = panel.dataset.discountPanel === mode;
        panel.hidden = !active;
        panel.querySelectorAll("input").forEach(input => { input.disabled = !active; });
      });
      const before = preDiscountTotal();
      const rate = Number(discountRate?.value || 0);
      const discount = mode === "rate"
        ? (rate > 0 && rate < 10 ? before - Math.round(before * rate / 10) : 0)
        : Number(discountAmount?.value || 0) || 0;
      const entered = mode === "rate" ? rate > 0 : discount > 0;
      const invalid = entered && (discount <= 0 || discount > before);
      beforeOutput.textContent = before > 0 ? money(before) : "—";
      afterOutput.textContent = before > 0 ? money(entered && !invalid ? before - discount : before) : "—";
      preview.classList.toggle("is-active", entered && !invalid);
      preview.classList.toggle("is-invalid", invalid);
      if (!entered) {
        deltaOutput.textContent = "尚未填寫優惠";
      } else if (invalid) {
        deltaOutput.textContent = "優惠須大於零，且不可超過優惠前總價";
      } else {
        deltaOutput.textContent = `優惠 −${money(discount)}${mode === "rate" ? `（${rateLabel(discountRate.value)}）` : ""}`;
      }
    }
    discountModes.forEach(input => input.addEventListener("change", () => {
      updateDiscountPreview();
      (input.value === "rate" ? discountRate : discountAmount)?.focus({preventScroll: true});
    }));
    orderForm.addEventListener("input", updateDiscountPreview);
    orderForm.addEventListener("change", updateDiscountPreview);
    updateDiscountPreview();
  }
  if (wizardStep) {
    // 只檢查目前這一步看得到的欄位；其他步驟的內容由伺服器在前往下一步與送出時驗證。
    orderForm.querySelector("[data-wizard-next]")?.addEventListener("click", event => {
      const panels = [...orderForm.querySelectorAll("[data-wizard-panel]:not([hidden])")];
      const invalid = panels.flatMap(panel => [...panel.querySelectorAll("input, select, textarea")])
        .find(node => !node.disabled && !node.closest("[hidden]") && !node.closest(".is-pending-delete") && !node.checkValidity());
      if (!invalid) return;
      event.preventDefault();
      invalid.reportValidity();
      showValidationSummary(invalid);
    });
    orderForm.addEventListener("keydown", event => {
      if (event.key === "Enter" && event.target.matches("input:not([type=submit]):not([type=button]):not([type=checkbox])")) {
        event.preventDefault();
      }
    });
    // 伺服器把「下一步」退回前面某一步時是直接回這一步的畫面，網址仍是原本那步；改成實際顯示的步驟，重新整理才不會跑掉。
    const pageUrl = new URL(window.location.href);
    if (pageUrl.searchParams.get("draft") && pageUrl.searchParams.get("step") !== wizardStep) {
      pageUrl.searchParams.set("step", wizardStep);
      history.replaceState(history.state, "", pageUrl);
    }
    // 換步後停在這一步區塊的頂端（T-52，比照訂單頁 order-workspace.js land()）：不帶到區塊裡的欄位。
    // 只處理從上一個步驟換過來的進頁；第一次從選車進來留在頁首，重新整理／返回交給瀏覽器還原；有錯誤時由 showValidationSummary 定位。
    const [navigation] = performance.getEntriesByType?.("navigation") || [];
    const cameFromStep = document.referrer && new URL(document.referrer, pageUrl).pathname === pageUrl.pathname;
    const stepPanel = orderForm.querySelector("[data-wizard-panel]:not([hidden])");
    if (cameFromStep && (navigation?.type || "navigate") === "navigate" && stepPanel
        && !orderForm.querySelector(".has-error") && !document.querySelector(".wizard-errors")) {
      const landOnStep = () => {
        const headerHeight = parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--app-header-height")) || 72;
        const top = Math.max(0, Math.round(window.scrollY + stepPanel.getBoundingClientRect().top - headerHeight - 16));
        const max = Math.max(0, document.documentElement.scrollHeight - window.innerHeight);
        window.scrollTo({top: Math.min(top, max), behavior: "instant"});
      };
      landOnStep();
      // 上方的編輯中提示、草稿狀態是進頁後才非同步出現，會把區塊往下推：使用者動手前跟著校正。
      // 從畫面真正開始繪製（第一次 ResizeObserver 回呼）起算 1.5 秒，換頁轉場或分頁在背景時不會提早結束。
      let settleTimer = null;
      const settle = new ResizeObserver(() => {
        landOnStep();
        settleTimer ??= window.setTimeout(stopSettling, 1500);
      });
      settle.observe(orderForm);
      function stopSettling() { settle.disconnect(); }
      ["wheel", "touchstart", "pointerdown", "keydown"].forEach(type => window.addEventListener(type, stopSettling, {once: true, passive: true}));
    }
  }
  orderForm.addEventListener("submit", () => {
    submittingOrder = true;
    clearTimeout(draftTimer);
  });
  orderForm.addEventListener('workspace-saved', () => { editFormDirty = false; });
  orderForm.addEventListener('workspace-save-finished', () => { submittingOrder = false; });
  if (orderForm.querySelector(".has-error")) showValidationSummary(null, {instant: true});
  refreshDraftPresence();
  window.setInterval(refreshDraftPresence, 30000);
  window.addEventListener("pagehide", () => {
    if (editingOrderId) {
      const payload = new FormData();
      payload.append("action", "release");
      payload.append(
        "csrfmiddlewaretoken",
        document.querySelector("[name=csrfmiddlewaretoken]").value,
      );
      navigator.sendBeacon(`/orders/${editingOrderId}/edit/presence/`, payload);
      return;
    }
    if (!draftId.value) return;
    const payload = new FormData();
    payload.append("action", "release");
    payload.append(
      "csrfmiddlewaretoken",
      document.querySelector("[name=csrfmiddlewaretoken]").value,
    );
    navigator.sendBeacon(`/orders/drafts/${draftId.value}/presence/`, payload);
  });
})();
