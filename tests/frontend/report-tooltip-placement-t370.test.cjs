// T-370：浮動框（T-367 起列出全部型號，會變高）不可蓋住游標，否則點長條會點到浮動框，連動要點好幾下才生效。
const test = require('node:test');
const assert = require('node:assert/strict');
const {reportTooltipPlacement} = require('../../static/js/report-interactions.js');

const covers = (place, size, x, y) => {
  const height = Math.min(size.height, place.maxHeight ?? Infinity);
  return x >= place.left && x <= place.left + size.width && y >= place.top && y <= place.top + height;
};

// 數字取自本機重現（1440×900，虛構資料 20 個型號）：2.47.2 在這兩根長條，點擊落在浮動框上。
for (const [label, x, y, height] of [['2026/11（最右一根）', 1342, 431, 488], ['2026/07（最高一根）', 1134, 431, 648]]) {
  test(`桌面 1440：滑到 ${label}，浮動框不蓋住游標`, () => {
    const size = {width: 410, height};
    const place = reportTooltipPlacement({x, y, ...size, viewWidth: 1440, viewHeight: 900});
    assert.equal(covers(place, size, x, y), false, JSON.stringify(place));
    assert.ok(place.left >= 8 && place.left + size.width <= 1440 - 8, '浮動框留在畫面內');
    assert.ok(place.top >= 8 && place.top + Math.min(height, place.maxHeight ?? Infinity) <= 900 - 8, '浮動框留在畫面內');
  });
}

test('左側有空間的長條：位置維持原本的游標右下方', () => {
  assert.deepEqual(reportTooltipPlacement({x: 199, y: 431, width: 410, height: 360, viewWidth: 1440, viewHeight: 900}),
    {left: 211, top: 445, maxHeight: null});
});

test('手機 375：浮動框整寬，改放游標上方或下方並限制高度，不蓋住游標', () => {
  for (const y of [120, 300, 450, 700]) {
    for (const height of [200, 500, 788]) {
      const size = {width: 351, height};
      const place = reportTooltipPlacement({x: 300, y, ...size, viewWidth: 375, viewHeight: 812});
      assert.equal(covers(place, size, 300, y), false, `y=${y} height=${height} ${JSON.stringify(place)}`);
      assert.ok(place.top >= 8 && place.top + Math.min(height, place.maxHeight ?? Infinity) <= 812 - 8);
    }
  }
});

// 滑鼠按下時長條先取得焦點，focus 沒有游標座標；浮動框要避開整根長條，放開滑鼠時才不會落在浮動框上。
const overlaps = (place, size, box) => {
  const height = Math.min(size.height, place.maxHeight ?? Infinity);
  return place.left < box.right && place.left + size.width > box.left && place.top < box.bottom && place.top + height > box.top;
};
for (const [label, view, box, size] of [
  ['手機 375 橫條（重現時 2026/11 那一列）', [375, 812], {left: 16, right: 359, top: 392, bottom: 420}, {width: 351, height: 398}],
  ['桌面 1440 直條（最右一根）', [1440, 900], {left: 1316, right: 1368, top: 240, bottom: 498}, {width: 410, height: 488}],
  ['桌面 1440 直條（最左一根）', [1440, 900], {left: 173, right: 225, top: 240, bottom: 498}, {width: 410, height: 360}],
]) {
  test(`聚焦 ${label}：浮動框不壓在長條上`, () => {
    const place = reportTooltipPlacement({x: (box.left + box.right) / 2, y: box.top, ...size, viewWidth: view[0], viewHeight: view[1], avoid: box});
    assert.equal(overlaps(place, size, box), false, JSON.stringify(place));
    assert.ok(place.top >= 8 && place.top + Math.min(size.height, place.maxHeight ?? Infinity) <= view[1] - 8);
  });
}

// 使用者視窗（約 1862×940）以真實滑鼠重現：移到 2026/11 → 按下 → 放開。
// 2.47.1：滑過去時卡片在游標下方沒擋到，但按下時聚焦把卡片移到長條頂端（top 323）蓋住游標，放開落在卡片上，第一下不連動。
// 2.47.2：卡片變高，滑過去就被推到游標上（top 444）。兩條路徑都要避開。
test('使用者視窗 1862：滑過去與按下聚焦，卡片都不擋住 2026/11 長條上的游標', () => {
  const view = {viewWidth: 1862, viewHeight: 940}, bar = {left: 1611, right: 1671, top: 309, bottom: 567};
  for (const height of [387, 488]) {
    const size = {width: 410, height};
    const hover = reportTooltipPlacement({x: 1641, y: 540, ...size, ...view});
    assert.equal(covers(hover, size, 1641, 540), false, `滑過去 h=${height} ${JSON.stringify(hover)}`);
    const focus = reportTooltipPlacement({x: 1641, y: bar.top, ...size, ...view, avoid: bar});
    assert.equal(overlaps(focus, size, bar), false, `按下聚焦 h=${height} ${JSON.stringify(focus)}`);
  }
});

test('任何游標位置與浮動框大小：都不蓋住游標、不超出畫面', () => {
  for (const [viewWidth, viewHeight, width] of [[1440, 900, 410], [1024, 700, 410], [375, 812, 351]]) {
    for (let x = 8; x <= viewWidth - 8; x += 37) {
      for (let y = 30; y <= viewHeight - 30; y += 41) {
        for (const height of [80, 320, viewHeight - 24]) {
          const size = {width, height};
          const place = reportTooltipPlacement({x, y, ...size, viewWidth, viewHeight});
          assert.equal(covers(place, size, x, y), false, `${viewWidth}×${viewHeight} x=${x} y=${y} h=${height}`);
          assert.ok(place.left >= 8 && place.top >= 8);
          assert.ok(place.top + Math.min(height, place.maxHeight ?? Infinity) <= viewHeight - 8);
        }
      }
    }
  }
});
