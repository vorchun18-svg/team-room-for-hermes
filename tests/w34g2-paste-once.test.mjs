/**
 * w34g2-paste-once.test.mjs — доводчик G2 (волна 34): P1-3 и P1-4.
 *
 * Что проверяем:
 *  • вставка ставится на КОНКРЕТНОЕ поле, а не на общую оболочку;
 *  • повторная установка (сколько бы перерисовок ни было) обработчиков не плодит;
 *  • одно событие вставки обрабатывается РОВНО ОДИН РАЗ, даже если в ветке
 *    события оказалось несколько обработчиков (1 вставка = 1 POST);
 *  • поле, оборудованное БЕЗ api (автоподстановка D1), позже получает api и
 *    скрепку — вставка начинает работать (P1-3: «нет связи» больше нет);
 *  • destroy снимает обработчик и метку, повторная установка работает;
 *  • каждое textarea в web/js закрыто общим helper-ом или явным исключением
 *    с причиной (статический список — новые файлы падают).
 *
 * DOM — мини из `fake-dom.mjs`; физический буфер Windows не проверяется
 * (имитация ClipboardEvent, как в w34d2-paste.test.mjs).
 */
import test from 'node:test';
import assert from 'node:assert/strict';

import { FakeElement, createFakeDocument } from './fake-dom.mjs';

function installDom() {
  const doc = createFakeDocument();
  doc.body = new FakeElement('body');
  doc.documentElement = new FakeElement('html');
  doc.head = null;
  doc.activeElement = null;
  doc.hidden = false;
  doc.listeners = Object.create(null);
  doc.addEventListener = (type, fn) => { (doc.listeners[type] || (doc.listeners[type] = [])).push(fn); };
  doc.removeEventListener = () => {};
  doc.querySelector = () => null;
  doc.querySelectorAll = () => [];
  globalThis.document = doc;
  globalThis.window = {
    innerHeight: 900, innerWidth: 1440,
    listeners: Object.create(null),
    addEventListener(type, fn) { (this.listeners[type] || (this.listeners[type] = [])).push(fn); },
    removeEventListener() {},
  };
  const store = new Map();
  globalThis.localStorage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => { store.set(k, String(v)); },
    removeItem: (k) => { store.delete(k); },
    clear: () => store.clear(),
  };
  try { globalThis.navigator = { mediaDevices: null, userAgent: 'node-test' }; } catch { /* только чтение */ }
  return doc;
}
installDom();

const PASTE = await import('../web/js/paste-attach.js');

const PNG_BYTES = Uint8Array.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);

function file(name = 'image.png', type = 'image/png') {
  return {
    name, type, size: PNG_BYTES.length,
    arrayBuffer: async () => PNG_BYTES.buffer.slice(PNG_BYTES.byteOffset, PNG_BYTES.byteOffset + PNG_BYTES.byteLength),
  };
}

function clipboard(files) {
  return {
    items: files.map((f) => ({ kind: 'file', type: f.type, getAsFile: () => f })),
    files,
    getData: () => '',
  };
}

function pasteEvent(files) {
  return {
    clipboardData: clipboard(files),
    defaultPrevented: false,
    preventDefault() { this.defaultPrevented = true; },
  };
}

function makeCtl(overrides = {}) {
  const calls = [];
  const added = [];
  const toasts = [];
  const picker = {
    items: () => added.slice(),
    addUploaded(items) { added.push(...items); return items; },
  };
  const api = {
    calls,
    async post(path, body) {
      calls.push({ path, body });
      return {
        ok: true, path: 'C:/data/attachments/cafe/2026-12-02/скриншот-1.png',
        name: 'скриншот-1.png', size: 8, mime: body.mime || 'image/png',
        kind: String(body.mime || '').startsWith('image/') ? 'image' : 'file',
      };
    },
  };
  return {
    calls, added, toasts, picker,
    ctl: Object.assign({
      api, picker, room: 'cafe', rid: 't_demo',
      toast: (text, kind) => toasts.push({ text, kind }),
    }, overrides),
  };
}

function field() { return new FakeElement('textarea'); }
async function tick() { await new Promise((r) => setTimeout(r, 0)); }

/** Оболочка с одним полем (как .mic-field в жизни). */
function wrap(area) {
  const box = new FakeElement('div');
  box.setAttribute('class', 'mic-field');
  box.appendChild(area);
  return box;
}

test('P1-4: установка на оболочку ставится на само поле — общая оболочка не плодит обработчики', () => {
  const area = field();
  const box = wrap(area);
  const { ctl } = makeCtl();
  const byBox = PASTE.installPasteAttach(box, ctl);
  const byField = PASTE.installPasteAttach(area, ctl);
  assert.equal(byBox, byField, 'оболочка и поле — один обработчик');
  assert.equal((area.listeners.paste || []).length, 1, 'обработчик на самом поле');
  assert.equal((box.listeners.paste || []).length, 0, 'на общей оболочке обработчика нет');
});

test('P1-4: пять перерисовок поля — всё равно один обработчик и один POST на вставку', async () => {
  const outer = new FakeElement('div');            // живёт всю страницу
  const { ctl, calls } = makeCtl();
  let area = null;
  for (let i = 0; i < 5; i += 1) {
    const box = new FakeElement('div');
    box.setAttribute('class', 'mic-field');
    area = field();
    box.appendChild(area);
    outer.appendChild(box);
    PASTE.installPasteAttach(box, ctl);            // «перерисовка»: новый DOM, установка снова
  }
  assert.equal((area.listeners.paste || []).length, 1, 'одно поле — один обработчик');
  const ev = pasteEvent([file()]);
  for (const fn of area.listeners.paste) fn(ev);
  await tick(); await tick();
  assert.equal(calls.length, 1, 'одна вставка — ровно один POST');
});

test('P1-4: одно событие и два обработчика в ветке — ровно один POST', async () => {
  // Два поля в разных оболочках: так моделируем «старую» и «новую» установку,
  // которые обе оказались в пути события (общий предок слушал вставку).
  const a1 = field();
  const a2 = field();
  const { ctl, calls } = makeCtl();
  const h1 = PASTE.installPasteAttach(a1, ctl);
  const h2 = PASTE.installPasteAttach(a2, ctl);
  assert.notEqual(h1, h2);
  const ev = pasteEvent([file()]);
  assert.equal(h1.paste(ev), true);
  assert.equal(h2.paste(ev), false, 'второй обработчик видит, что событие уже обработано');
  await tick(); await tick();
  assert.equal(calls.length, 1, 'одна вставка — один POST, а не два');
});

test('P1-3: поле без api получает api позже — вставка начинает работать (1 POST)', async () => {
  const area = field();
  const box = wrap(area);
  // Первая установка — автоподстановка D1: поля, скрепки и api ещё нет.
  const first = PASTE.installPasteAttach(area, { el: box });
  const before = pasteEvent([file()]);
  first.paste(before);
  await tick(); await tick();
  // Без api нет и загрузки: поле честно называет причину, а не молчит.
  assert.match(first.statusEl.textContent, /Нет связи|Не понял, в какую комнату/,
    'без api честно называет причину');

  // Вьюха дооборудовала поле: api и скрепка появились.
  const { ctl, calls, added } = makeCtl();
  const second = PASTE.installPasteAttach(box, Object.assign({ el: box }, ctl));
  assert.equal(first, second, 'тот же обработчик, а не второй');
  const ev = pasteEvent([file()]);
  second.paste(ev);
  await tick(); await tick();
  assert.equal(calls.length, 1, 'после появления api — 1 POST');
  assert.equal(added.length, 1, 'чип появился');
});

test('P1-4: destroy снимает обработчик и метку; новая установка снова работает', async () => {
  const area = field();
  const box = wrap(area);
  const { ctl, calls } = makeCtl();
  const h = PASTE.installPasteAttach(area, Object.assign({ el: box }, ctl));
  assert.equal(area.getAttribute('data-paste-attach'), '1');
  h.destroy();
  assert.equal((area.listeners.paste || []).length, 0, 'обработчик снят');
  assert.equal(area.getAttribute('data-paste-attach'), null, 'метка снята');
  h.paste(pasteEvent([file()]));       // старый обработчик больше не должен грузить
  const again = PASTE.installPasteAttach(area, Object.assign({ el: box }, ctl));
  assert.notEqual(again, h, 'после destroy ставится новый обработчик');
  again.paste(pasteEvent([file()]));
  await tick(); await tick();
  assert.equal(calls.length, 1, 'сработала только новая установка');
});

test('P1-4: обработчик на предке переиспользуется, а не дублируется', () => {
  // Старая установка на общий контейнер с ДВУМЯ полями (так ставил сторож D2):
  // конкретное поле не выбрать — обработчик остаётся на контейнере.
  const outer = new FakeElement('div');
  const a1 = field();
  const a2 = field();
  outer.appendChild(a1);
  outer.appendChild(a2);
  const { ctl } = makeCtl();
  const onOuter = PASTE.installPasteAttach(outer, ctl);
  assert.equal(onOuter.field, outer, 'контейнер с двумя полями — обработчик на контейнере');
  const onField = PASTE.installPasteAttach(a1, ctl);     // новая установка — на конкретное поле
  assert.equal(onField, onOuter, 'второй обработчик в той же ветке не ставится');
  assert.equal((a1.listeners.paste || []).length, 0, 'лишнего слушателя на поле нет');
});

test('все textarea в web/js: общий helper или явное исключение с причиной', async () => {
  const { readFileSync, readdirSync } = await import('node:fs');
  const { fileURLToPath } = await import('node:url');
  const { dirname, join } = await import('node:path');
  const root = join(dirname(fileURLToPath(import.meta.url)), '..', 'web', 'js');
  const files = [];
  const walk = (dir) => {
    for (const name of readdirSync(dir, { withFileTypes: true })) {
      const path = join(dir, name.name);
      if (name.isDirectory()) { walk(path); continue; }
      if (name.name.endsWith('.js')) files.push(path);
    }
  };
  walk(root);
  const rel = (p) => p.replace(root, '').replace(/\\/g, '/').replace(/^\//, '');

  // Файлы, которые строят поле через общий компонент ЯВНО.
  const HELPER = new Set([
    'dictation.js',                    // сам компонент (dictationField/equipField/decorateField)
    'views/composer.js',              // equipField
    'views/request-reply.js',         // equipField
    'views/request-thread.js',        // equipField (W34-G2: поле «Диалог по задаче»)
    'views/report-embed.js',          // equipField (W35-C: поле «что считать результатом»)
  ]);
  // Поля, которые получают .mic-field/микрофон автоподстановкой D1 при появлении.
  const AUTO = new Set([
    'agent-notes-ui.js', 'ui.js',
    'views/backlog.js', 'views/decision-dialog.js', 'views/delo.js', 'views/duty-wizard.js',
    'views/inbox.js', 'views/plan-streams.js', 'views/proposal-card.js', 'views/question-form.js',
    'views/recipes.js', 'views/request-answer.js', 'views/request-aside.js', 'views/rooms.js',
    'views/step-dialog.js', 'views/svod-discuss.js', 'views/task-map.js', 'views/task-plan.js',
    'views/task-spec.js',
  ]);
  // Явные исключения — с причиной (одно правило: причина в списке, а не в коде).
  const EXCEPTIONS = new Map([
    ['attach-picker.js', 'поле ПУТИ к файлу (data-mic=off): диктовать путь бессмысленно'],
    ['report/blocks.js', 'скрытый textarea только для execCommand(copy), человеку не виден'],
    ['views/attach-preview.js', 'readonly textarea для копирования, aria-hidden'],
    ['views/settings-dictation.js', 'JSON для копирования, не поле ввода'],
    ['notes-editor.js', 'окно «Особенности»: микрофон ставится явно createMic, data-mic=manual'],
    ['quick-capture.js', 'полоса быстрой записи: своя кнопка «Записать», микрофон createMic'],
  ]);

  const offenders = [];
  for (const path of files) {
    const text = readFileSync(path, 'utf8');
    if (!/h\(\s*['"]textarea['"]/.test(text)) continue;
    const name = rel(path);
    if (HELPER.has(name) || AUTO.has(name) || EXCEPTIONS.has(name)) continue;
    offenders.push(name);
  }
  assert.deepEqual(offenders, [],
    'новое textarea без общего helper-а — добавьте файл в HELPER/AUTO или в EXCEPTIONS с причиной');
  // Списки не должны «протухать»: каждый файл из них действительно строит textarea.
  const building = new Set(files
    .filter((p) => /h\(\s*['"]textarea['"]/.test(readFileSync(p, 'utf8')))
    .map(rel));
  for (const name of [...HELPER, ...AUTO, ...EXCEPTIONS.keys()]) {
    assert.ok(building.has(name), 'в списке лишний файл без textarea: ' + name);
  }
  for (const [name, why] of EXCEPTIONS) {
    assert.ok(String(why).length > 10, 'у исключения должна быть причина: ' + name);
  }
});
