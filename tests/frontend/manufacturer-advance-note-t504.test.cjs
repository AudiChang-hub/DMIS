// T-504 原廠代墊備註自動儲存（static/js/manufacturer-advance.js createNoteSaver）：
// 打字停手才存（去抖動）、離開欄位立刻存、沒變不送、別處剛改過換成最新內容。
const test = require('node:test');
const assert = require('node:assert/strict');

const advance = require('../../static/js/manufacturer-advance.js');

function fakeClock() {
  let next = 1;
  const timers = new Map();
  return {
    schedule: (fn, ms) => { const id = next++; timers.set(id, {fn, ms}); return id; },
    cancel: (id) => { timers.delete(id); },
    pending: () => timers.size,
    async fire() {
      const due = [...timers.values()];
      timers.clear();
      due.forEach(({fn}) => fn());
      await new Promise((resolve) => setImmediate(resolve));
    },
  };
}

function setup({saved = '', respond} = {}) {
  const clock = fakeClock();
  const field = {value: saved};
  const sent = [];
  const replaced = [];
  const saver = advance.createNoteSaver({
    read: () => field.value,
    saved,
    delay: 800,
    schedule: clock.schedule,
    cancel: clock.cancel,
    send: async (note, expected) => {
      sent.push({note, expected});
      return respond ? respond(note, expected) : {ok: true, note};
    },
    replace: (note) => { replaced.push(note); field.value = note; },
  });
  return {clock, field, sent, replaced, saver};
}

test('連續打字只排一個計時器，停手後只送最後的內容一次', async () => {
  const {clock, field, sent, saver} = setup();
  for (const text of ['虛', '虛構', '虛構備註']) {
    field.value = text;
    saver.input();
  }
  assert.equal(clock.pending(), 1);
  assert.equal(sent.length, 0);
  await clock.fire();
  assert.deepEqual(sent, [{note: '虛構備註', expected: ''}]);
  assert.equal(saver.confirmed, '虛構備註');
});

test('離開欄位立刻送出並取消計時器', async () => {
  const {clock, field, sent, saver} = setup();
  field.value = '虛構備註';
  saver.input();
  await saver.flush();
  assert.equal(clock.pending(), 0);
  assert.equal(sent.length, 1);
});

test('內容和上次存好的一樣（只差頭尾空白）就不送', async () => {
  const {field, sent, saver} = setup({saved: '虛構備註'});
  field.value = '  虛構備註 ';
  assert.equal(await saver.flush(), null);
  assert.equal(sent.length, 0);
});

test('下一次送出帶上次存好的內容當 expected', async () => {
  const {field, sent, saver} = setup({saved: '舊內容'});
  field.value = '新內容';
  await saver.flush();
  field.value = '再改一次';
  await saver.flush();
  assert.deepEqual(sent.map((item) => item.expected), ['舊內容', '新內容']);
});

test('別處剛改過（conflict）：畫面換成最新內容、當成已存好的值，不再重送', async () => {
  const {field, sent, replaced, saver} = setup({respond: () => ({ok: false, conflict: true, note: '別處的最新內容'})});
  field.value = '我打的內容';
  await saver.flush();
  assert.deepEqual(replaced, ['別處的最新內容']);
  assert.equal(field.value, '別處的最新內容');
  assert.equal(saver.confirmed, '別處的最新內容');
  assert.equal(await saver.flush(), null);
  assert.equal(sent.length, 1);
});

test('存不成功（不是衝突）：保留打的字，下次再試', async () => {
  let fail = true;
  const {field, sent, saver} = setup({respond: (note) => (fail ? {ok: false} : {ok: true, note})});
  field.value = '虛構備註';
  await saver.flush();
  assert.equal(saver.confirmed, '');
  assert.equal(field.value, '虛構備註');
  fail = false;
  await saver.flush();
  assert.equal(sent.length, 2);
  assert.equal(saver.confirmed, '虛構備註');
});

test('送出途中又打字：等這次存完再補送最新內容', async () => {
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  const {field, sent, saver} = setup({respond: async (note) => { if (sent.length === 1) await gate; return {ok: true, note}; }});
  field.value = '第一版';
  const first = saver.flush();
  field.value = '第二版';
  saver.flush();
  release();
  await first;
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(sent.map((item) => item.note), ['第一版', '第二版']);
});

test('換行統一、去頭尾空白（與伺服器同一條）', () => {
  assert.equal(advance.normalizeNote('  第一行\r\n第二行\r '), '第一行\n第二行');
  assert.equal(advance.normalizeNote(null), '');
});
