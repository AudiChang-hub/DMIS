const {test} = require('node:test');
const assert = require('node:assert/strict');
const {homography, warpPixels, parse, describe, fullParams} = require('../../static/js/id-crop-editor.js');

// 4×2 的原圖：左半紅、右半藍（RGBA）。
function source() {
  const pixels = new Uint8ClampedArray(4 * 2 * 4);
  for (let y = 0; y < 2; y += 1) for (let x = 0; x < 4; x += 1) {
    const o = (y * 4 + x) * 4;
    pixels.set(x < 2 ? [255, 0, 0, 255] : [0, 0, 255, 255], o);
  }
  return pixels;
}
const full = turn => ({v: 1, corners: [[0, 0], [1, 0], [1, 1], [0, 1]], turn, src_w: 4, src_h: 2, mode: 'manual', by_ocr: false});
const pixelAt = (pixels, width, x, y) => Array.from(pixels.slice((y * width + x) * 4, (y * width + x) * 4 + 3));

test('homography 把四角對到指定位置', () => {
  const h = homography([[0, 0], [10, 0], [10, 10], [0, 10]], [[5, 5], [25, 5], [25, 15], [5, 15]]);
  const map = (u, v) => { const w = h[6] * u + h[7] * v + 1; return [(h[0] * u + h[1] * v + h[2]) / w, (h[3] * u + h[4] * v + h[5]) / w]; };
  assert.deepEqual(map(10, 10).map(Math.round), [25, 15]);
  assert.deepEqual(map(5, 5).map(Math.round), [15, 10]);
  assert.equal(homography([[0, 0], [0, 0], [0, 0], [0, 0]], [[0, 0], [1, 0], [1, 1], [0, 1]]), null);
});

test('turn 決定哪一邊是上緣：0 原樣、2 上下顛倒', () => {
  const upright = warpPixels(source(), 4, 2, full(0), 8, 4);
  assert.deepEqual(pixelAt(upright, 8, 0, 0), [255, 0, 0]);
  assert.deepEqual(pixelAt(upright, 8, 7, 3), [0, 0, 255]);
  const flipped = warpPixels(source(), 4, 2, full(2), 8, 4);
  assert.deepEqual(pixelAt(flipped, 8, 0, 0), [0, 0, 255]);
  assert.deepEqual(pixelAt(flipped, 8, 7, 3), [255, 0, 0]);
});

test('turn 1：原圖右邊成為上緣（向左轉 90°）', () => {
  const turned = warpPixels(source(), 4, 2, full(1), 8, 4);
  // 上緣是原圖右邊（藍）、下緣是原圖左邊（紅）。
  assert.deepEqual(pixelAt(turned, 8, 4, 0), [0, 0, 255]);
  assert.deepEqual(pixelAt(turned, 8, 4, 3), [255, 0, 0]);
});

test('parse 只接受第 1 版、四個角的參數', () => {
  assert.equal(parse(''), null);
  assert.equal(parse('not json'), null);
  assert.equal(parse('{"v":2,"corners":[[0,0],[1,0],[1,1],[0,1]]}'), null);
  assert.equal(parse(JSON.stringify(full(0))).turn, 0);
});

test('卡片標示與整張圖片的預設方向', () => {
  assert.equal(describe({mode: 'auto', turn: 2}), '已自動轉正 180°');
  assert.equal(describe({mode: 'auto', turn: 3}), '已自動轉正 90°');
  assert.equal(describe({mode: 'auto', turn: 0}), '已自動裁切');
  assert.equal(describe({mode: 'manual', turn: 1}), '已手動調整');
  assert.equal(describe({mode: 'full', turn: 0}), '使用整張圖片');
  assert.equal(fullParams({naturalWidth: 600, naturalHeight: 900}).turn, 3);
  assert.equal(fullParams({naturalWidth: 900, naturalHeight: 600}).turn, 0);
});

// T-194：只上傳一面、或重開沒有裁切參數的草稿時，要馬上自動偵測並顯示卡片，不必等兩面都上傳。
test('卡片參數：已存的優先，沒有就用自動偵測；有照片又沒參數時要自動偵測', () => {
  const {cardState} = require('../../static/js/id-crop-editor.js');
  const saved = JSON.stringify({...full(1), mode: 'manual'});
  const auto = {...full(0), mode: 'auto'};
  assert.deepEqual(cardState({saved: '', auto: null, hasPhoto: true, pending: false}), {params: null, detect: true});
  assert.deepEqual(cardState({saved: '', auto, hasPhoto: true, pending: false}), {params: auto, detect: false});
  assert.equal(cardState({saved, auto, hasPhoto: true, pending: false}).params.mode, 'manual');
  assert.deepEqual(cardState({saved: '', auto: null, hasPhoto: false, pending: false}), {params: null, detect: false});
  assert.deepEqual(cardState({saved: '', auto: null, hasPhoto: true, pending: true}), {params: null, detect: false});
});

// T-198：車主類型在本國與居留者之間切換時，手動調整的保留；自動偵測的重算（已存的重算後存回）。
test('換證件規則時：手動保留、自動已存的重算並存回、只顯示的重算', () => {
  const {recropPlan} = require('../../static/js/id-crop-editor.js');
  assert.equal(recropPlan(JSON.stringify({...full(1), mode: 'manual'})), 'keep');
  assert.equal(recropPlan(JSON.stringify({...full(0), mode: 'auto'})), 'redetect-save');
  assert.equal(recropPlan(JSON.stringify({...full(0), mode: 'full'})), 'redetect-save');
  assert.equal(recropPlan(''), 'redetect');
});

// T-200：沒把握的卡片標「建議確認裁切」；手動調整後不再提醒。
test('建議確認裁切：needs_review 且非手動才標', () => {
  const {needsReview, describe: label} = require('../../static/js/id-crop-editor.js');
  assert.equal(needsReview({...full(0), mode: 'auto', needs_review: true}), true);
  assert.equal(label({...full(0), mode: 'auto', needs_review: true}), '建議確認裁切');
  assert.equal(needsReview({...full(0), mode: 'full', needs_review: true}), true);
  assert.equal(needsReview({...full(0), mode: 'manual', needs_review: true}), false);
  assert.equal(needsReview({...full(0), mode: 'auto', needs_review: false}), false);
  assert.equal(label({...full(2), mode: 'auto', needs_review: false}), '已自動轉正 180°');
});

// T-491：調整視窗的「裁切後預覽」模糊。
test('預覽 canvas 寬度用內容寬（不含 1px 邊框）乘螢幕倍率，畫素和畫面 1:1', () => {
  const {previewCanvasWidth} = require('../../static/js/id-crop-editor.js');
  const preview = {clientWidth: 393, getBoundingClientRect: () => ({width: 395})};
  assert.equal(previewCanvasWidth(preview, 1), 393);
  assert.equal(previewCanvasWidth(preview, 1.25), 491);
  assert.equal(previewCanvasWidth({clientWidth: 0, getBoundingClientRect: () => ({width: 0})}, 2), 1);
});

test('輸出比來源小很多時先用高品質縮圖預縮一層再取樣；接近原尺寸時直接取樣', () => {
  const made = [];
  const fakeCanvas = () => {
    const canvas = {width: 0, height: 0};
    canvas.getContext = () => {
      const context = {
        drawImage(source) { canvas.drawnFrom = source; canvas.smoothing = context.imageSmoothingQuality; },
        // 原圖快照讀回 128，預縮層讀回 77：輸出是 77 就表示取樣用的是預縮層。
        getImageData: (x, y, width, height) => ({data: new Uint8ClampedArray(width * height * 4).fill(canvas.drawnFrom?.getContext ? 77 : 128)}),
        createImageData: (width, height) => ({data: new Uint8ClampedArray(width * height * 4)}),
        putImageData(output) { canvas.output = output.data; },
        setTransform() {},
      };
      return context;
    };
    made.push(canvas);
    return canvas;
  };
  const previous = global.document;
  global.document = {createElement: () => fakeCanvas()};
  try {
    const {renderCard} = require('../../static/js/id-crop-editor.js');
    const whole = {v: 1, corners: [[0, 0], [1, 0], [1, 1], [0, 1]], turn: 0};

    const small = Object.assign(fakeCanvas(), {width: 100, height: 63});
    const before = made.length;
    assert.equal(renderCard({naturalWidth: 800, naturalHeight: 600, complete: true, currentSrc: 'https://example.test/a'}, whole, small), true);
    const level = made.slice(before).find(canvas => canvas.drawnFrom?.getContext);
    assert.ok(level, '應建立預縮層');
    assert.equal(level.width, 200);  // 輸出 100 ÷ 卡片 800 × 2 倍超取樣
    assert.equal(level.height, 150);
    assert.equal(level.smoothing, 'high');
    assert.equal(small.output[0], 77);

    const large = Object.assign(fakeCanvas(), {width: 700, height: 441});
    const count = made.length;
    assert.equal(renderCard({naturalWidth: 800, naturalHeight: 600, complete: true, currentSrc: 'https://example.test/b'}, whole, large), true);
    assert.equal(made.length - count, 1);  // 只有原圖快照，沒有預縮層
    assert.equal(large.output[0], 128);
  } finally {
    global.document = previous;
  }
});
