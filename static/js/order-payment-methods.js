/* 付款方式明細可選的方式（T-443）：中古車不能刷卡，選單不列「刷卡」（後端 SalesOrderForm 同樣擋）。
   已存的舊資料剛好是刷卡時，那一列保留原值，不在載入時悄悄改掉；切換成中古車時才把刷卡列改成現金。
   其他交易類型照原本的完整清單。 */
(function (root) {
  const USED_BLOCKED = new Set(['card']);

  function methodsFor(methods, {usedVehicle = false, current = ''} = {}) {
    if (!usedVehicle) return methods;
    return methods.filter(method => !USED_BLOCKED.has(method.value) || method.value === current);
  }

  function dropBlocked(rows, {usedVehicle = false} = {}) {
    if (!usedVehicle) return {rows, changed: false};
    let changed = false;
    const next = rows.map(row => {
      if (!USED_BLOCKED.has(row.method)) return row;
      changed = true;
      return {...row, method: 'cash'};
    });
    return {rows: next, changed};
  }

  // 伺服器產生的單一選單（建單／精靈的訂金付款方式，T-464）：中古車拿掉「刷卡」選項，切回其他交易類型放回原位。
  // 原本選刷卡時改回「請選擇」（空值）；回傳值有沒有被改，呼叫端據此通知其他程式。
  const originals = new WeakMap();
  function syncMethodSelect(select, {usedVehicle = false} = {}) {
    if (!select) return false;
    if (!originals.has(select)) originals.set(select, [...select.options]);
    const all = originals.get(select);
    const keep = all.filter(option => !usedVehicle || !USED_BLOCKED.has(option.value));
    const current = select.value;
    const unchanged = keep.length === select.options.length && keep.every((option, index) => select.options[index] === option);
    if (!unchanged) select.replaceChildren(...keep);
    const next = keep.some(option => option.value === current) ? current : '';
    select.value = next;
    return next !== current;
  }

  const api = {methodsFor, dropBlocked, syncMethodSelect};
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.DmisPaymentMethods = api;
})(globalThis);
