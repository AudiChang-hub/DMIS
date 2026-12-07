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

  const api = {methodsFor, dropBlocked};
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.DmisPaymentMethods = api;
})(globalThis);
