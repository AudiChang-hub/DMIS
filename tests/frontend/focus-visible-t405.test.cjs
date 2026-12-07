// T-405 9-11 U2：app.css 的 outline:none 不可再把鍵盤焦點藏起來；滑鼠點擊（:focus 但非 :focus-visible）照舊不出現外框。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');

const css = fs.readFileSync('static/css/app.css', 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');
const rules = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].map(([, selector, body]) => ({
  selectors: selector.trim().split(',').map((s) => s.trim()),
  body,
}));
const declared = (selector) => rules.filter((rule) => rule.selectors.includes(selector)).map((rule) => rule.body).join(';');

// 例外：官網比對卡片是 tabindex=-1 的程式落點、不在 Tab 順序裡；使用者決定落點一律不顯示外框（T-405 9-11）。
const ALLOWED_PLAIN_FOCUS = ['.official-row:focus'];

test('app.css 的 outline:none 只用在滑鼠或程式聚焦（:focus:not(:focus-visible)）', () => {
  const offenders = rules
    .filter((rule) => /(^|;)\s*outline\s*:\s*none\s*(;|$)/.test(rule.body))
    .flatMap((rule) => rule.selectors.filter((s) => !s.endsWith(':focus:not(:focus-visible)') && !ALLOWED_PLAIN_FOCUS.includes(s)));
  assert.deepEqual(offenders, []);
});

test('提示關閉鈕的鍵盤焦點用全站 --focus-ring 外框；官網比對卡片落點沒有外框', () => {
  assert.match(declared('.message-close:focus-visible'), /outline\s*:\s*3px solid var\(--focus-ring\)/);
  assert.match(declared('.official-row:focus'), /outline\s*:\s*none/);
});

test('證件裁切角點保留自己的焦點圈，並留透明外框給 Windows 高對比模式', () => {
  assert.match(declared('.id-crop-handle:focus-visible'), /outline\s*:\s*2px solid transparent/);
  assert.match(declared('.id-crop-handle:focus-visible::after'), /box-shadow\s*:[^;]*var\(--focus-ring\)/);
});

const hex = (value) => value.match(/#[0-9a-f]{6}\b/i)[0];
const luminance = (color) => {
  const [r, g, b] = [1, 3, 5].map((i) => parseInt(color.slice(i, i + 2), 16) / 255)
    .map((c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
};
const contrast = (a, b) => {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
};
const tokens = (body) => Object.fromEntries([...body.matchAll(/--([\w-]+)\s*:\s*(#[0-9a-f]{6})\b/gi)].map(([, k, v]) => [k, v]));

test('預設（淺色）與深色主題的焦點外框和底色對比至少 3:1', () => {
  const root = tokens(rules.find((rule) => rule.selectors.includes(':root') && /--focus-ring/.test(rule.body)).body);
  const dark = rules.filter((rule) => /--focus-ring/.test(rule.body) && rule.selectors.some((s) => /data-theme="(night-blue|system)"/.test(s)));
  assert.ok(dark.length >= 2, '找不到深色主題的 token');
  for (const theme of [root, ...dark.map((rule) => ({...root, ...tokens(rule.body)}))]) {
    for (const background of ['paper', 'surface', 'surface-tint']) {
      const ratio = contrast(hex(theme['focus-ring']), hex(theme[background]));
      assert.ok(ratio >= 3, `--focus-ring ${theme['focus-ring']} 對 --${background} ${theme[background]} 只有 ${ratio.toFixed(2)}:1`);
    }
  }
});
