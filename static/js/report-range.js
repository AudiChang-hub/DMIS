/* T-441 報表時間序列圖的期間切換（近 12 個月／近 24 個月／全部）：選項、期間狀態與切換鈕，各圖共用同一套。
   車行／平台每月熱度格（report-heat.js）、T-442 的月份堆疊圖（report-interactions.js）與折線（reporting.js）共用這裡，不另寫一份。
   - 選項：月份超過 12 個才有切換；只列比全部月份少的期間，最後一個一律是「全部」。
   - 狀態：同一個分頁記住（sessionStorage，和月份圖切換鈕 report-month-switch.js 一樣），點圖連動換新圖卡後維持，
     重新打開回到預設。鍵＝`report-range:<網址路徑>:<圖卡名稱>`，每張圖各記各的；不寫進網址。
   - 切換鈕：外觀比照月份圖切換鈕（.report-chart-switch__tabs），語意是按鈕組（role=group＋aria-pressed），切的是期間不是分頁。
   - 捲到最新：全站 html 是 smooth 捲動，這裡明確用 instant，不播動畫。 */
const REPORT_RANGES = [
  {value: '6', months: 6, label: '近 6 個月'},
  {value: '12', months: 12, label: '近 12 個月'},
  {value: '24', months: 24, label: '近 24 個月'},
  {value: 'all', months: 0, label: '全部'},
];
/* 手機（767px 以下）與電腦各一組期間：電腦「近 12／近 24／全部」預設近 12；手機「近 6／近 12／全部」預設近 6。
   記住的期間不在目前這組裡（例如手機記到近 6 後換成電腦寬度）就回到這組的預設。 */
const REPORT_RANGE_MOBILE_QUERY = '(max-width: 767px)';
const REPORT_RANGE_PROFILES = {
  desktop: {mobile: false, choices: ['12', '24', 'all'], fallback: '12'},
  mobile: {mobile: true, choices: ['6', '12', 'all'], fallback: '6'},
};
const reportRangeChoice = new Map();

function reportRangeProfile(win) {
  let mobile = false;
  try { mobile = Boolean(win?.matchMedia?.(REPORT_RANGE_MOBILE_QUERY)?.matches); } catch (error) { mobile = false; }
  return REPORT_RANGE_PROFILES[mobile ? 'mobile' : 'desktop'];
}
/* count 個月份可以選哪些期間（choices 是這組的期間，預設電腦那組）；比最短的期間還少時回傳空陣列（不顯示切換鈕）。 */
function reportRangeOptions(count, choices = REPORT_RANGE_PROFILES.desktop.choices) {
  const shorter = REPORT_RANGES.filter(range => range.months && choices.includes(range.value) && count > range.months);
  return shorter.length ? [...shorter, REPORT_RANGES[REPORT_RANGES.length - 1]] : [];
}
/* items 由舊到新排好；回傳這個期間內的部分（最新的 N 個）。不到 N 個或「全部」就原樣回傳。 */
function reportRangeWindow(items, value) {
  const range = REPORT_RANGES.find(item => item.value === value);
  return range?.months && items.length > range.months ? items.slice(-range.months) : items;
}
/* sessionStorage 鍵：同一頁每張圖各記各的；name 不給就用圖卡標題（h2）。 */
function reportRangeKey(chart, name) {
  const path = chart.ownerDocument?.defaultView?.location?.pathname || '';
  return `report-range:${path}:${name ?? (chart.querySelector('h2')?.textContent.trim() || '')}`;
}
/* 開圖時用哪個期間：本分頁記住的選擇優先，其次 defaultRange，都不在選項裡就是「全部」。 */
function reportRangeInitial(key, options, defaultRange = 'all') {
  let stored = reportRangeChoice.get(key) || '';
  if (!stored) { try { stored = globalThis.sessionStorage?.getItem(key) || ''; } catch (error) { stored = ''; } }
  if (options.some(option => option.value === stored)) return stored;
  return options.some(option => option.value === defaultRange) ? defaultRange : 'all';
}
function reportRangeRemember(key, value) {
  reportRangeChoice.set(key, value);
  try { globalThis.sessionStorage?.setItem(key, value); } catch (error) { /* 記不住就下次回到預設 */ }
}
/* 期間切換鈕。選了就記住並呼叫 onChange(value)；目前選到的不再觸發。回傳 {element, value()}。 */
function createReportRangeSwitch(doc, {options, value, key, onChange, label = '顯示期間'}) {
  const bar = doc.createElement('div'); bar.className = 'report-range';
  const group = doc.createElement('div'); group.className = 'report-range__group';
  group.setAttribute('role', 'group'); group.setAttribute('aria-label', label);
  let current = value;
  const buttons = options.map(option => {
    const button = doc.createElement('button');
    button.type = 'button'; button.textContent = option.label;
    button.setAttribute('data-report-range', option.value);
    button.setAttribute('aria-pressed', String(option.value === current));
    return button;
  });
  buttons.forEach(button => button.addEventListener('click', () => {
    const next = button.getAttribute('data-report-range');
    if (next === current) return;
    current = next;
    buttons.forEach(item => item.setAttribute('aria-pressed', String(item === button)));
    if (key) reportRangeRemember(key, next);
    onChange?.(next);
  }));
  group.append(...buttons); bar.append(group);
  return {element: bar, value: () => current};
}
/* T-442 月份堆疊圖、折線：資料一列一期，順序依圖卡排序（常是由近到遠），可能夾著沒有日期的列（例如未領牌）。
   reportRangeMonths：有日期的月份（YYYY/MM），由舊到新、不重複。
   reportRangePick：只留期間內最新 N 個月的列，順序不變、沒有日期的列不算在期間內；「全部」或月份不比 N 多時原樣回傳（和原本一樣）。
   reportRangePlan：這張圖的選項與開圖期間；電腦預設 defaultRange（堆疊圖、折線傳 '24'，T-442 題 1），手機（767px 以下）一律用手機那組的預設（近 6 個月），同熱度格。
   電腦預設的期間不在選項裡（例如只有 20 個月，沒有「近 24」）時就是「全部」。 */
const REPORT_RANGE_MONTH = /^\d{4}[/-]\d{2}$/;
function reportRangeMonths(labels) {
  return [...new Set(labels.map(label => String(label ?? '').trim()).filter(label => REPORT_RANGE_MONTH.test(label)))].sort();
}
function reportRangePick(items, value, labelOf) {
  const months = reportRangeMonths(items.map(labelOf));
  const shown = reportRangeWindow(months, value);
  if (shown.length === months.length) return items;
  const keep = new Set(shown);
  return items.filter(item => keep.has(String(labelOf(item) ?? '').trim()));
}
function reportRangePlan(win, count, key, defaultRange = '12') {
  const profile = reportRangeProfile(win);
  const options = reportRangeOptions(count, profile.choices);
  return {options, initial: reportRangeInitial(key, options, profile.mobile ? profile.fallback : defaultRange)};
}
/* 折線點的提示占比（T-442，使用者 T-441 決定「占比跟著期間重算」）：shown 比 rows 少時，每一點改成占這段期間合計、範圍寫「這 N 個月」；
   回到全部時還原伺服器給的占比與範圍。伺服器沒給占比（例如平均車價）的列不動。 */
function reportRangeShare(rows, shown) {
  const windowed = shown.length !== rows.length;
  const total = shown.reduce((sum, row) => sum + Math.max(0, Number(row.dataset.pointValue) || 0), 0);
  const scope = `這 ${reportRangeMonths(shown.map(row => row.dataset.pointLabel)).length} 個月`;
  rows.forEach(row => {
    const original = row.reportRangeOriginal || {percentage: row.dataset.pointPercentage, scope: row.dataset.pointScope};
    if (original.percentage === undefined || original.percentage === '') return;
    row.reportRangeOriginal = original;
    if (windowed && total > 0 && shown.includes(row)) {
      row.dataset.pointPercentage = String(Math.max(0, Number(row.dataset.pointValue) || 0) / total * 100);
      row.dataset.pointScope = scope;
      return;
    }
    row.dataset.pointPercentage = original.percentage;
    if (original.scope === undefined) delete row.dataset.pointScope; else row.dataset.pointScope = original.scope;
  });
}
/* T-442 題 2（使用者：選的期間不同，數字就會不同）：圖卡標題下的「共 N 台」跟著所選期間；count 給 null（全部）時還原伺服器原本的字。
   熱度格、月份堆疊圖、折線共用。匯出與看訂單的範圍不變（仍是篩選條件）。 */
function reportRangeCardCount(chart, count) {
  const node = chart.querySelector('.report-card-count');
  if (!node) return;
  if (node.dataset.rangeOriginal === undefined) node.dataset.rangeOriginal = node.textContent;
  node.textContent = count === null || count === undefined ? node.dataset.rangeOriginal : `共 ${Number(count).toLocaleString('zh-TW')} 台`;
}
/* 期間說明：「目前顯示 2025/01–2026/12，共 24 個月」。 */
function reportRangeCaption(labels) {
  const months = reportRangeMonths(labels);
  return months.length ? `目前顯示 ${months[0]}–${months[months.length - 1]}，共 ${months.length} 個月` : '';
}
/* 橫向捲動區捲到最右（最新的月份）。 */
function reportScrollToEnd(scroll) {
  const left = Math.max(0, (scroll.scrollWidth || 0) - (scroll.clientWidth || 0));
  if (typeof scroll.scrollTo === 'function') scroll.scrollTo({left, behavior: 'instant'});
  else scroll.scrollLeft = left;
}

if (typeof module !== 'undefined' && module.exports) module.exports = {REPORT_RANGES, REPORT_RANGE_MOBILE_QUERY, REPORT_RANGE_PROFILES, reportRangeProfile,
  reportRangeOptions, reportRangeWindow, reportRangeKey, reportRangeInitial, reportRangeRemember, createReportRangeSwitch, reportScrollToEnd,
  reportRangeMonths, reportRangePick, reportRangePlan, reportRangeShare, reportRangeCardCount, reportRangeCaption};
