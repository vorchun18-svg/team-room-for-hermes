/**
 * w34c2-ui.test.mjs — клиент волны 34, пакет C2 (Д77, Д79, Д80).
 *
 * Что проверяем:
 *  * статус доставки сообщения (K3): все шесть состояний словами по-русски,
 *    счётчик знаков, срез «передано N из M», причина «не учтено»;
 *  * индикатор обработки: цепочка «принято → руководитель работает → готово (vN)»,
 *    шаги, время ожидания, сбой и незнакомое состояние без выдумок;
 *  * «Согласовать» при открытых пунктах: список со ссылками-якорями, счётчик
 *    «осталось N», причина запрета; старый сервер без полей K3 работает как раньше;
 *  * подпись владельца: по умолчанию «Вы», из `viewer.name`, внутренний id `mikhail`
 *    не меняется; в видимом тексте `web/js` нет слова «Михаил».
 */

import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join, relative } from 'node:path';

import { installMiniDom, resetMiniDom, DOC } from './mini-dom.mjs';

installMiniDom();

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = join(HERE, '..');

const thread = await import('../web/js/views/request-thread.js');
const badge = await import('../web/js/views/activity-badge.js');
const specPanel = await import('../web/js/views/task-spec.js');
const owner = await import('../web/js/participant-label.js');

const { deliveryModel, charsLabel, roleLabel } = thread;
const { activityModel, chainOf, elapsedLabel, progressText } = badge;
const { approveState } = specPanel;

/* ─────────────────────────── доставка ввода (K3) ───────────────────────── */

test('delivery: шесть состояний K3 — понятными словами, без кодов', () => {
  const cases = {
    sent: /Передано руководителю/,
    received: /Руководитель прочитал/,
    working: /В работе/,
    accounted: /Учтено в версии 4/,
    not_accounted: /Не учтено/,
    failed: /Не дошло/,
  };
  for (const [state, re] of Object.entries(cases)) {
    const m = deliveryModel({
      state, chars: 120, chars_delivered: 120, truncated: false, card_id: 'c1',
      version_accounted: 4, reason: state === 'not_accounted' ? 'свод не менялся' : '', at: 1,
    });
    assert.equal(m.present, true, state);
    assert.equal(m.state, state);
    assert.match(m.label, re, state);
    assert.ok(m.tone, 'у состояния есть тон');
  }
});

test('delivery: длина, срез и причина отказа', () => {
  const cut = deliveryModel({ state: 'failed', chars: 5200, chars_delivered: 4000, truncated: true, reason: 'карточка упала' });
  assert.equal(cut.truncated, true);
  assert.equal(cut.chars, 5200);
  assert.equal(cut.charsDelivered, 4000);
  assert.equal(cut.reason, 'карточка упала');

  const plain = deliveryModel({ state: 'accounted', chars: 7, chars_delivered: 7, version_accounted: 3 });
  assert.equal(plain.truncated, false);
  assert.equal(plain.version, 3);
});

test('delivery: старая подпись сервера (text, волна 20) не переписывается', () => {
  const old = deliveryModel({ state: 'applied', text: 'Учтено в версии 4', version: 4 });
  assert.equal(old.label, 'Учтено в версии 4');
  assert.equal(old.cls, 'applied');
  const declined = deliveryModel({ state: 'declined', text: 'Не учтено — автообновление выключено' });
  assert.equal(declined.label, 'Не учтено — автообновление выключено');
  assert.equal(declined.cls, 'declined');
});

test('delivery: нет поля — нет подписи (старое сообщение)', () => {
  assert.equal(deliveryModel(null).present, false);
  assert.equal(deliveryModel({}).present, false);
});

test('счётчик знаков: правильная форма слова', () => {
  assert.equal(charsLabel(1), '1 знак');
  assert.equal(charsLabel(3), '3 знака');
  assert.equal(charsLabel(5), '5 знаков');
  assert.equal(charsLabel(11), '11 знаков');
  assert.equal(charsLabel(21), '21 знак');
  assert.equal(charsLabel(0), '');
});

/* ───────────────────────── индикатор обработки (K3) ────────────────────── */

test('activity: работа — цепочка, шаги и время', () => {
  const m = activityModel({
    state: 'working', label: 'Руководитель разбирает сообщение',
    steps_total: 5, steps_done: 2, since: 1_000_000, cards: [{ id: 'c1', title: 'Свод', status: 'running' }],
  }, { version: 3, now: 1_000_125 });
  assert.equal(m.present, true);
  assert.equal(m.state, 'working');
  const chain = m.chain.map((s) => s.state);
  assert.deepEqual(chain, ['done', 'current', 'todo']);
  assert.equal(m.chain[2].label, 'готово (v3)');
  assert.match(progressText(m, 1_000_125), /шаг 2 из 5/);
  assert.match(progressText(m, 1_000_125), /идёт 2 мин/);
});

test('activity: свободно — готово (vN) текущим шагом', () => {
  const m = activityModel({ state: 'idle', label: 'Работа не идёт', steps_total: 4, steps_done: 4, since: 0 }, { version: 2 });
  assert.deepEqual(m.chain.map((s) => s.state), ['done', 'done', 'current']);
  assert.equal(m.chain[2].label, 'готово (v2)');
});

test('activity: ждёт человека — последний шаг ждёт, шаги не выдумываются', () => {
  const m = activityModel({ state: 'waiting_human', label: 'Ждёт вашего ответа', steps_total: 4, steps_done: 2, since: 1 });
  assert.deepEqual(m.chain.map((s) => s.state), ['done', 'done', 'wait']);
  assert.equal(m.chain[2].label, 'ждёт вашего ответа');
  assert.equal(m.failed, false);
});

test('activity: сбой — явная ошибка, незнакомое состояние — без цепочки', () => {
  const failed = activityModel({ state: 'failed', label: 'Работа остановилась: нет модели' });
  assert.equal(failed.failed, true);
  assert.equal(failed.tone, 'danger');
  const unknown = activityModel({ state: 'teleporting', label: '' });
  assert.equal(unknown.known, false);
  assert.deepEqual(unknown.chain, []);
  assert.match(unknown.label, /неизвестно/i);
});

test('activity: нет данных — плашки нет (старая задача)', () => {
  assert.equal(activityModel(null).present, false);
  assert.equal(badge.activityBadge(null), null);
});

test('elapsedLabel: минуты и часы по-русски', () => {
  assert.equal(elapsedLabel(100, 130), 'меньше минуты');
  assert.equal(elapsedLabel(100, 220), '2 мин');
  assert.equal(elapsedLabel(0, 500), '');
  assert.equal(elapsedLabel(1, 3901), '1 ч 5 мин');
  assert.equal(elapsedLabel(1, 1 + 26 * 86400), '26 дней');
  assert.equal(elapsedLabel(1, 1 + 2 * 86400), '2 дня');
});

/* ─────────────── «Согласовать» при открытых пунктах (K3, Д80) ──────────── */

test('approveState: открытые пункты с якорями и счётчик', () => {
  const a = approveState({
    spec: {
      state: 'discussing', version: 2,
      open_items: [
        { id: 's3', kind: 'spec_item', title: 'Указать срок поставки', anchor: { kind: 'spec_item', id: 's3', title: 'Указать срок поставки' } },
        { id: 'q7', kind: 'question', title: 'Забирать самим?', anchor: { kind: 'question', id: 'q7' } },
      ],
      can_approve: false,
      block_reason: 'Пока не отвечено: 2 пункта.',
    },
  });
  assert.equal(a.present, true);
  assert.equal(a.canApprove, false);
  assert.equal(a.openItems.length, 2);
  assert.equal(a.openItems[0].anchor, 's3');
  assert.equal(a.openItems[0].kindLabel, 'пункт ТЗ');
  assert.equal(a.openItems[1].kindLabel, 'вопрос');
  assert.match(a.blockReason, /2 пункта/);
});

test('approveState: полей K3 нет — согласование доступно, как раньше', () => {
  const old = approveState({ spec: { state: 'draft', version: 1 } });
  assert.equal(old.present, true);
  assert.equal(old.canApprove, true);
  assert.equal(old.openItems.length, 0);
  assert.equal(old.blockReason, '');
});

test('approveState: полное ТЗ без K3 — берём сводку детали', () => {
  const full = { spec: { state: 'discussing', version: 2, items: [] } };
  const summary = { state: 'discussing', version: 2, open_items: [{ id: 's1', kind: 'spec_item', title: 'Срок' }], can_approve: false, block_reason: 'Осталось 1' };
  const a = approveState(full, summary);
  assert.equal(a.canApprove, false);
  assert.equal(a.openItems.length, 1);
  assert.equal(a.openItems[0].anchor, 's1');
});

test('approveState: открытые без can_approve — кнопку не блокируем молча', () => {
  const a = approveState({ spec: { state: 'discussing', version: 1, open_items: [{ id: 'x', title: 'Пункт' }] } });
  assert.equal(a.canApprove, true, 'без явного запрета согласование не выключается');
  assert.equal(a.openItems.length, 1);
});

test('approveState: ТЗ нет вовсе — состояния нет', () => {
  assert.equal(approveState(null).present, false);
  assert.equal(approveState({ spec: { state: 'none' } }).present, false);
});

/* ───────────────────────── подпись владельца (K3, Д79) ─────────────────── */

test('подпись владельца: по умолчанию «Вы», из viewer.name, id не меняется', () => {
  owner.resetOwnerName();
  assert.equal(owner.getOwnerName(), 'Вы');
  assert.equal(roleLabel({ author: 'mikhail', author_kind: 'mikhail' }), 'Вы');
  assert.equal(owner.OWNER_ID, 'mikhail');

  owner.applyViewer({ viewer: { id: 'mikhail', name: 'Анна' } });
  assert.equal(owner.getOwnerName(), 'Анна');
  assert.equal(roleLabel({ author: 'mikhail' }), 'Анна');
  assert.equal(owner.ownerNameOf('mikhail'), 'Анна');
  assert.equal(owner.ownerNameOf('team-ops', 'операции'), 'операции');

  // Внутренний id остаётся mikhail, даже если сервер пришлёт другое имя/id.
  owner.applyViewer({ viewer: { id: 'owner', name: '  ' } });
  assert.equal(owner.getOwnerName(), 'Анна', 'пустое имя не затирает подпись');
  owner.resetOwnerName();
  assert.equal(owner.getOwnerName(), 'Вы');
});

/* ─────────────── отрисовка в DOM: статусы и «Показать полностью» ────────── */

function makeCtx() {
  const calls = [];
  return {
    calls,
    room: { id: 'cafe', title: 'Кофейня', members: [] },
    toast: () => {},
    api: {
      post: async (url, body) => { calls.push({ url, body }); return { message: null, thread: null }; },
      get: async () => ({}),
    },
  };
}

test('DOM: статус доставки, знаки и «Показать полностью» у длинного сообщения', () => {
  resetMiniDom();
  const long = 'Подробности по поставке: '.repeat(40);
  const detail = {
    id: 't_root1', status: 'done', thread: [{
      id: 'c1', at: 1793160000, author_kind: 'mikhail', author: 'mikhail', author_label: '',
      kind: 'message', text: long,
      delivery: { state: 'accounted', chars: long.length, chars_delivered: long.length, version_accounted: 4 },
    }],
  };
  const host = DOC.createElement('div');
  DOC.body.appendChild(host);
  const ctl = thread.mountThread(host, makeCtx(), { roomId: 'cafe', rid: 't_root1', detail });
  ctl.expand();
  const chip = host.querySelector('.thr-msg__delivery');
  assert.ok(chip, 'подпись доставки есть');
  assert.equal(chip.getAttribute('data-delivery'), 'accounted');
  assert.match(chip.textContent, /Учтено в версии 4/);
  assert.match(host.querySelector('.thr-msg__chars').textContent, /знаков$/);
  const more = host.querySelector('.thr-msg__more');
  assert.ok(more, 'длинное сообщение предлагает раскрытие');
  assert.equal(more.textContent, 'Показать полностью');
  assert.ok(host.querySelector('.thr-msg__text').classList.contains('is-clamped'));
  more.dispatch('click');
  assert.ok(!host.querySelector('.thr-msg__text').classList.contains('is-clamped'),
    'после нажатия текст раскрыт целиком');
  assert.equal(host.querySelector('.thr-msg__more').textContent, 'Свернуть');
  ctl.destroy();
});

test('DOM: плашка обработки — цепочка и счётчик шагов', () => {
  const el = badge.activityBadge({
    state: 'working', label: 'Руководитель работает', steps_total: 4, steps_done: 1,
    since: Math.floor(Date.now() / 1000) - 60, cards: [],
  }, { version: 2 });
  assert.ok(el);
  assert.equal(el.getAttribute('data-activity-state'), 'working');
  const chain = el.querySelectorAll('.req-act__step');
  assert.equal(chain.length, 3);
  assert.match(el.textContent, /готово \(v2\)/);
  assert.ok(el.querySelector('.req-act__bar'));
});

/* ───────────── тест-сканер: «Михаил» в видимом тексте нет ──────────────── */

function jsFiles(dir, out = []) {
  for (const name of readdirSync(dir)) {
    const full = join(dir, name);
    const st = statSync(full);
    if (st.isDirectory()) jsFiles(full, out);
    else if (name.endsWith('.js')) out.push(full);
  }
  return out;
}

/**
 * Видимые строковые литералы файла: комментарии вырезаны (в них слово может
 * стоять как история решения), остальное — то, что человек читает на экране.
 */
function stringLiterals(src) {
  const out = [];
  // Блочные комментарии целиком.
  const clean = String(src).replace(/\/\*[\s\S]*?\*\//g, '');
  for (const rawLine of clean.split(/\r?\n/)) {
    // Строчный комментарий: `//` в начале строки или после пробела/скобки —
    // адреса `https://` не трогаем.
    const line = rawLine.replace(/(^|[\s({[,;:=!?&|])\/\/.*$/, '$1');
    const re = /(['"`])((?:\\.|(?!\1)[^\\])*?)\1/g;
    let m;
    while ((m = re.exec(line)) !== null) out.push(m[2]);
  }
  return out;
}

test('в видимом тексте web/js нет слова «Михаил»', () => {
  const bad = [];
  for (const file of jsFiles(join(ROOT, 'web', 'js'))) {
    for (const text of stringLiterals(readFileSync(file, 'utf8'))) {
      if (/Михаил/.test(text)) bad.push(relative(ROOT, file) + ': ' + text.slice(0, 60));
    }
  }
  assert.deepEqual(bad, [], 'подпись берётся из viewer.name, а не из слова «Михаил»');
});

test('подписи/заголовки серверного вывода не называют владельца по имени', () => {
  // Сканер расширен на сервер: `author_label`, `title`, `label`, `message`,
  // `reason` попадают в интерфейс как есть. Служебные метки (`NOTE_MARK`,
  // `ACK_MARK`) и старый заголовок карточек — данные для разбора, не подпись.
  const src = readFileSync(join(ROOT, 'server', 'thread.py'), 'utf8');
  const bad = [];
  for (const line of src.split(/\r?\n/)) {
    const m = line.match(/^\s*["']?(author_label|title|label|message|reason)["']?\s*:\s*["'`]([^"'`]*Михаил[^"'`]*)["'`]/);
    if (m) bad.push(line.trim().slice(0, 90));
  }
  assert.deepEqual(bad, [], 'видимые строки сервера — без имени владельца');
});

test('видимые тексты экспорта и календаря не называют владельца по имени', () => {
  for (const file of ['server/export.py', 'server/ics.py']) {
    const src = readFileSync(join(ROOT, file), 'utf8');
    assert.ok(!/["']Михаил["']/.test(src), file + ': подпись — из настройки владельца');
  }
});
