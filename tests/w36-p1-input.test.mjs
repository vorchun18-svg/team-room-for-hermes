/**
 * w36-p1-input.test.mjs — пакет P1 волны 36: один ввод, метка K4, без «Входящих».
 *
 * Что проверяется:
 *  1) «Входящие» убраны из вкладок и словаря; старый адрес `#/room/<id>/inbox`
 *     перенаправляется на экран комнаты (router.parseHash → redirect);
 *  2) единственное поле «Сообщение по задаче» отправляет POST /messages с
 *     необязательной меткой anchor {kind, ref, label} — контракт K4;
 *  3) кнопка «к этому пункту» есть в блоках ТЗ, свода и плана, ставит метку и
 *     ведёт курсор в единственное поле — без отдельного окна;
 *  4) интерфейс больше не вызывает spec_comment и svod_feedback;
 *  5) «Быстрая запись» не устанавливается в каркасе, а её модуль стал пустышкой.
 */

import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

import { installMiniDom, resetMiniDom, byClass, byData, tick } from './mini-dom.mjs';

installMiniDom();

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = join(HERE, '..');

const { parseHash, TABS, TAB_IDS } = await import('../web/js/router.js');
const { TAB_TITLES } = await import('../web/js/text-ru.js');
const {
  normalizeAnchor, setAnchor, getAnchor, clearAnchor, subscribeAnchor,
  anchorText, pointButton, MESSAGE_LABEL,
} = await import('../web/js/views/message-point.js');
const { messageBody, replyPlan, REPLY_LABEL, REPLY_HINT } = await import('../web/js/views/request-reply.js');
const { buildSpecPanel, SPEC_HINTS } = await import('../web/js/views/task-spec.js');
const { buildPicture } = await import('../web/js/views/svod-picture.js');
const { mount: mountInbox, roomScreenHash } = await import('../web/js/views/inbox.js');
const { installQuickCapture, captureBadge, captureCount } = await import('../web/js/quick-capture.js');

function uiFiles(dir = join(ROOT, 'web', 'js'), out = []) {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) uiFiles(p, out);
    else if (name.endsWith('.js')) out.push(p);
  }
  return out;
}

function source(rel) { return readFileSync(join(ROOT, rel), 'utf8'); }

/* ───────────────────────────── «Входящие» убраны ───────────────────────── */

test('вкладки «Входящие» больше нет, а старый адрес ведёт в комнату', () => {
  assert.equal(TAB_IDS.includes('inbox'), false, 'вкладки inbox нет в TABS');
  assert.equal(TABS.some((t) => t.id === 'inbox'), false);
  assert.equal(Object.prototype.hasOwnProperty.call(TAB_TITLES, 'inbox'), false,
    'подписи «Входящие» нет в словаре');

  const route = parseHash('#/room/cafe/inbox');
  assert.equal(route.name, 'room');
  assert.equal(route.view, 'tasks-board');
  assert.equal(route.tab, 'tasks');
  assert.equal(route.redirect, '#/room/cafe/tasks', 'без «Такой страницы нет»');
  // Более длинный старый адрес и общий #/inbox тоже не оставляют человека на «нет страницы».
  assert.equal(parseHash('#/room/cafe/request/t_1/inbox').redirect, '#/room/cafe/tasks');
  assert.equal(parseHash('#/inbox').redirect, '#/');
});

test('модуль старого экрана уводит на задачи комнаты, а не в пустоту', async () => {
  resetMiniDom();
  const { h } = await import('../web/js/util.js');
  const el = h('div');
  const seen = [];
  const inst = await mountInbox(el, { room: { id: 'cafe' }, navigate: (hash) => seen.push(hash) });
  assert.deepEqual(seen, ['#/room/cafe/tasks']);
  assert.equal(roomScreenHash('cafe'), '#/room/cafe/tasks');
  assert.doesNotMatch(el.textContent, /Входящ/);
  inst.unmount();
});

/* ───────────────────────── одно поле и метка K4 ─────────────────────────── */

test('сообщение уходит POST /api/requests/<rid>/messages с меткой K4', () => {
  const anchor = { kind: 'spec', ref: 'i1', label: 'ТЗ, пункт 1: позвонить' };
  assert.equal(REPLY_LABEL, 'Сообщение по задаче');
  assert.match(REPLY_HINT, /по всей задаче/);
  assert.deepEqual(messageBody('t_9', { text: 'проверь цифры', anchor }),
    { text: 'проверь цифры', anchor });
  const plan = replyPlan('t_9', { text: 'делай по варианту 2', taskIds: ['t_a'], anchor });
  assert.equal(plan.length, 2);
  assert.equal(plan[0].path, '/api/requests/t_9/messages');
  assert.deepEqual(plan[0].body.anchor, anchor);
  assert.equal(plan[1].path, '/api/requests/t_9/actions');
  assert.equal(plan[1].body.action, 'unblock');
  // Невалидная метка не уходит на сервер: он ответил бы 400.
  assert.equal(messageBody('t_9', { text: 'x', anchor: { kind: 'other', ref: '1', label: 'x' } }).anchor,
    undefined);
});

test('метка ставится, показывается и снимается; невалидная не принимается', () => {
  clearAnchor();
  const seen = [];
  const off = subscribeAnchor((a) => seen.push(a));
  assert.equal(normalizeAnchor({ kind: 'svg', ref: '1', label: 'x' }), null);
  assert.equal(normalizeAnchor({ kind: 'svod', ref: '', label: 'x' }), null);
  assert.equal(setAnchor({ kind: 'svod', id: 'b1', title: 'Склад' }).kind, 'svod');
  assert.equal(getAnchor().ref, 'b1');
  assert.equal(anchorText(getAnchor()), 'к пункту: Склад');
  clearAnchor();
  assert.equal(getAnchor(), null);
  assert.equal(seen.length, 2, 'подписчик узнал о метке и её снятии');
  off();
});

test('кнопка «к этому пункту» ставит метку и ведёт в единственное поле', async () => {
  resetMiniDom();
  const { h } = await import('../web/js/util.js');
  const field = h('textarea', { id: 'req-reply-text' });
  document.body.appendChild(field);
  clearAnchor();
  const btn = pointButton({ kind: 'plan', ref: 'p2', label: 'План, пункт 2: склад' });
  document.body.appendChild(btn);
  assert.equal(btn.getAttribute('data-action'), 'point-anchor');
  assert.match(btn.textContent, /к этому пункту/);
  btn.click();
  assert.deepEqual(getAnchor(), { kind: 'plan', ref: 'p2', label: 'План, пункт 2: склад' });
  assert.equal(document.activeElement, field, 'курсор в поле «Сообщение по задаче»');
});

/* ─────────────────────── «к этому пункту» в блоках ─────────────────────── */

const DETAIL = {
  id: 't_w36p1', room: 'cafe',
  spec: {
    state: 'discussing', version: 2, title: 'Позвонить в кофейню', goal: 'Собрать заказ',
    results: ['Подтверждённый заказ'], items: [
      { id: 'i1', text: 'Позвонить и уточнить объём', status: 'open' },
      { id: 'i2', text: 'Сверить цену набора', status: 'open' },
    ],
    history: [],
  },
  picture: {
    present: true, version: 3, result_kind: 'document', labels: { block: 'направление' },
    headline: 'Два направления', blocks: [
      { id: 'b1', title: 'Приём заказов', status: 'done' },
      { id: 'b2', title: 'Доставка', status: 'open' },
    ], edges: [{ from: 'b1', to: 'b2' }], decisions: [], key_files: [],
  },
};

test('в блоке ТЗ нет своего поля, зато у каждого пункта есть метка K4', async () => {
  resetMiniDom();
  const panel = buildSpecPanel({ detail: DETAIL, requestId: DETAIL.id });
  assert.ok(panel, 'панель ТЗ собрана');
  assert.equal(byClass(panel.top, 'task-spec__input').length, 0, 'поля замечаний больше нет');
  assert.equal(panel.bottom.querySelector('textarea'), null, 'внизу ТЗ поля тоже нет');
  assert.match(panel.bottom.textContent, /Сообщение по задаче/);
  const points = byData(panel.top, 'data-action', 'point-anchor');
  assert.equal(points.length, 2, 'по кнопке на каждый пункт');
  assert.ok(points.every((b) => b.getAttribute('data-anchor-kind') === 'spec'));
  assert.match(points[0].getAttribute('data-anchor-label'), /ТЗ, пункт 1/);
  points[1].click();
  assert.deepEqual(getAnchor(), {
    kind: 'spec', ref: 'i2', label: 'ТЗ, пункт 2: Сверить цену набора',
  });
  assert.match(SPEC_HINTS.comment, /к этому пункту/);
});

test('в блоке свода кнопка «к этому пункту» есть у каждого блока картины', () => {
  clearAnchor();
  const view = buildPicture({ detail: DETAIL, onAnchor: () => {} });
  assert.ok(view);
  const points = byData(view.element, 'data-action', 'point-anchor');
  assert.equal(points.length, 2);
  assert.ok(points.every((b) => b.getAttribute('data-anchor-kind') === 'svod'));
  points[0].click();
  assert.equal(getAnchor().kind, 'svod');
  assert.equal(getAnchor().ref, 'b1');
  assert.match(getAnchor().label, /Свод, направление «Приём заказов»/);
});

/* ───────────────── интерфейс не зовёт старые действия ─────────────────── */

test('в web/js нет вызовов spec_comment и svod_feedback', () => {
  const bad = [];
  for (const p of uiFiles()) {
    const src = readFileSync(p, 'utf8');
    if (/action\s*:\s*['"]spec_comment['"]/.test(src)) bad.push([p, 'spec_comment']);
    if (/action\s*:\s*['"]svod_feedback['"]/.test(src)) bad.push([p, 'svod_feedback']);
  }
  assert.deepEqual(bad, [], 'старые действия остались: ' + JSON.stringify(bad));
});

/* ───────────────────────── «Быстрая запись» убрана ─────────────────────── */

test('полоса быстрой записи не видна и ничего не отправляет', async () => {
  resetMiniDom();
  const cap = installQuickCapture();
  cap.sync({ name: 'room', roomId: 'cafe' });
  assert.ok(cap.bar.hasAttribute('hidden'), 'полоса скрыта');
  assert.equal(await cap.submit(), false);
  assert.equal(captureCount('cafe'), 0);
  assert.ok(captureBadge('cafe').hasAttribute('hidden'));
  const src = source('web/js/app.js');
  assert.doesNotMatch(src, /installQuickCapture|captureBadge/, 'каркас не ставит полосу');
});

test('на экране комнаты ввод называется «Новая задача» и говорит, что создастся', () => {
  const composer = source('web/js/views/composer.js');
  assert.match(composer, /'Новая задача'/);
  assert.match(composer, /Создастся новая задача/);
  const board = source('web/js/views/tasks-board.js');
  assert.match(board, /'Новая задача'/);
  assert.doesNotMatch(composer, /aria-label': 'Текст задачи'/);
});

/* ───────────────────────── микрофон у названия (Д87) ──────────────────── */

test('скрытое поле названия не получает микрофон, пока правка не включена', async () => {
  const auto = await import('../web/js/dictation-auto.js');
  const { h } = await import('../web/js/util.js');
  resetMiniDom();
  const hidden = h('input', { type: 'text', hidden: true });
  document.body.appendChild(hidden);
  assert.equal(auto.eligible(hidden), false, 'скрытое поле не оборачивается');
  hidden.removeAttribute('hidden');
  assert.equal(auto.eligible(hidden), true, 'видимое поле — можно');
});

test('CSS прячет рамку микрофона, пока поле скрыто', () => {
  const css = source('web/css/dictation.css');
  assert.match(css, /\.mic-field:has\(> \.mic-field__box > input\[hidden\]\)/);
  assert.match(css, /\.mic-field:has\(> \.mic-field__box > textarea\[hidden\]\)/);
});

/* ───────────── одно поле сообщения: у диалога своего ввода нет ───────────── */

test('диалог по задаче не рисует второе поле рядом с «Сообщением по задаче»', () => {
  const page = source('web/js/views/request.js');
  assert.match(page, /composer:\s*false/,
    'страница задачи отдаёт диалогу composer:false — поле одно, внизу');
  const thread = source('web/js/views/request-thread.js');
  assert.match(thread, /const withComposer = o\.composer !== false/);
  assert.match(thread, /Сообщение — в поле «Сообщение по задаче»/,
    'в диалоге остаётся строка-указатель на единственное поле');
  assert.match(thread, /\[data-reply-bar\] textarea/,
    'фокус из меню ведёт в единственное поле, а не в отсоединённый композер');
});

