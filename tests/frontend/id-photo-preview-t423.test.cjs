// T-423：證件預覽改載入縮圖後，裁切參數的 src_w／src_h 仍要是原圖尺寸。
// 預覽 <img> 帶 data-source-width/height（原圖轉正後的尺寸）；其他頁面沒帶就照舊用 naturalWidth/Height。
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {sourceSize, fullParams} = require('../../static/js/id-crop-editor.js');

const thumbnail = {naturalWidth: 1500, naturalHeight: 2000, dataset: {sourceWidth: '3000', sourceHeight: '4000'}};

test('有原圖尺寸時用原圖尺寸', () => {
  assert.deepEqual(sourceSize(thumbnail), {width: 3000, height: 4000});
});

test('沒有原圖尺寸（套表列印、證件影本、剛選的本機照片）照舊用 naturalWidth/Height', () => {
  assert.deepEqual(sourceSize({naturalWidth: 900, naturalHeight: 600}), {width: 900, height: 600});
  assert.deepEqual(sourceSize({naturalWidth: 900, naturalHeight: 600, dataset: {}}), {width: 900, height: 600});
  assert.deepEqual(sourceSize({naturalWidth: 900, naturalHeight: 600, dataset: {sourceWidth: 'x', sourceHeight: '0'}}), {width: 900, height: 600});
});

test('整張圖片的預設參數記原圖尺寸', () => {
  const params = fullParams(thumbnail);
  assert.equal(params.src_w, 3000);
  assert.equal(params.src_h, 4000);
  assert.equal(params.turn, 3);
});
