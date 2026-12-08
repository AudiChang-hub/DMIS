// T-451 補助文件裁切：共用調整視窗新增「文件模式」（自由比例），證件模式（新車主、套表預覽）完全不變。
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const editor = require('../../static/js/id-crop-editor.js');
const {editorOptions} = require('../../static/js/subsidy-doc-crop.js');

const full = turn => ({v: 1, corners: [[0, 0], [1, 0], [1, 1], [0, 1]], turn, src_w: 700, src_h: 900, mode: 'manual', by_ocr: false});

test('文件模式的長寬比依四角與上緣計算（與伺服器 document_size 相同）', () => {
  assert.equal(editor.documentAspect(full(0), 700, 900), 700 / 900);
  // 上緣換到右邊（轉 90°）：寬高對調
  assert.equal(editor.documentAspect(full(1), 700, 900), 900 / 700);
  assert.equal(editor.documentAspect(full(2), 700, 900), 700 / 900);
  const quad = {...full(0), corners: [[0.1, 0.1], [0.5, 0.1], [0.5, 0.9], [0.1, 0.9]]};
  assert.ok(Math.abs(editor.documentAspect(quad, 1000, 1000) - 0.5) < 1e-9);
  // 參數或尺寸缺漏時退回證件比例，不會除以 0
  assert.equal(editor.documentAspect(null, 700, 900), 85.6 / 54);
  assert.equal(editor.documentAspect(full(0), 0, 900), 85.6 / 54);
});

test('證件模式的說明文字和改版前一字不差；未指定或其他值都當證件', () => {
  assert.deepEqual(editor.modeText('card'), {
    hint: '拖曳四個角對齊卡片邊緣；標「上緣」的那一邊會成為卡片上方。',
    output: '輸出為身分證實際比例 85.6 × 54 mm',
  });
  assert.deepEqual(editor.modeText(undefined), editor.modeText('card'));
  assert.deepEqual(editor.modeText('other'), editor.modeText('card'));
  assert.match(editor.modeText('document').output, /自動計算/);
});

test('守門：證件比例、預設整張方向與既有匯出不變', () => {
  const source = fs.readFileSync(path.join(__dirname, '../../static/js/id-crop-editor.js'), 'utf8');
  assert.match(source, /const CARD_RATIO = 85\.6 \/ 54;/);
  // 證件模式整張圖片：直拍照片仍轉成橫式（turn 3）
  assert.equal(editor.fullParams({naturalWidth: 600, naturalHeight: 900}).turn, 3);
  for (const name of ['open', 'renderCard', 'parse', 'describe', 'fullParams', 'sourceSize', 'cardState', 'recropPlan', 'needsReview', 'previewShape']) {
    assert.equal(typeof editor[name], 'function', name);
  }
  // 新車主（order-form.js）與套表預覽（form-print-id-copy.js）不傳 kind，就是證件模式
  for (const file of ['order-form.js', 'form-print-id-copy.js']) {
    const text = fs.readFileSync(path.join(__dirname, '../../static/js', file), 'utf8');
    assert.doesNotMatch(text, /kind:\s*["']document["']/, file);
  }
});

test('按鈕資料轉成調整視窗設定：舊車主身分證可重新辨識，文件模式不自動偵測', () => {
  const card = editorOptions({cropKind: 'card', cropLabel: '舊車主身分證正面', cropParams: '', cropAuto: '{"v":1}', cropRerun: '1'});
  assert.deepEqual(card, {kind: 'card', params: null, autoParams: '{"v":1}', title: '調整舊車主身分證正面', canRerun: true});
  const doc = editorOptions({cropKind: 'document', cropLabel: '舊車主存摺封面', cropParams: '{"v":1}', cropAuto: '{"v":1}', cropRerun: '1'});
  assert.deepEqual(doc, {kind: 'document', params: '{"v":1}', autoParams: null, title: '調整舊車主存摺封面', canRerun: false});
  const intake = editorOptions({cropKind: 'card', cropLabel: '舊車主證件正面', cropRerun: '0'});
  assert.equal(intake.canRerun, false);
  assert.equal(editorOptions({}).kind, 'card');
});
