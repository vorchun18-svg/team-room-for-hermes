/**
 * task-spec.test.mjs — пакет C1 волны 33: единый блок «ТЗ и план» (K1, Д66, Д67).
 *
 * Проверяем то, что видит человек:
 *   * заголовок «ТЗ и план (версия N)» на месте «Плана»; все возможности плана
 *     волны 32 остались (пункты, ветки, пакет, «Вернуть»);
 *   * цель, результаты, пункты-критерии со статусами и отметками сверки
 *     (✓ / ✗ / частично) и «где лежит»; история версий «добавлено по вашему
 *     замечанию…»;
 *   * «Согласовать ТЗ и план» шлёт `spec_approve`, «Обсудить» — `spec_comment`
 *     с текстом и вложениями; пустое сообщение не уходит;
 *   * простая задача — одна строка цели без пунктов;
 *   * ТЗ нет (`state: none`) — прежний вид, без ошибки и без панели;
 *   * неизвестное состояние — без кнопок и вне счётчиков;
 *   * в видимом тексте нет слова «запрос» (только «задача»).
 *
 * DOM — мини-DOM (`tests/mini-dom.mjs`), браузер не нужен.
 */
import test from 'node:test';
import assert from 'node:assert/strict';

import { installMiniDom, resetMiniDom, byData, byClass, textOf, tick } from './mini-dom.mjs';

installMiniDom();

const { specModel, specSummaryChips } = await import('../web/js/views/task-plan-model.js');
const { buildTaskPlan } = await import('../web/js/views/task-plan.js');

/* ─────────────────────────────────────────────────────────── фикстуры */

/** ТЗ песочницы: кофейня и химчистка, ничего настоящего. */
function specFixture(extra = {}) {
  return Object.assign({
    state: 'discussing',
    version: 2,
    title: 'Упаковка: котировки у поставщиков',
    goal: 'Выбрать поставщика упаковки по цене за единицу и сроку поставки.',
    results: ['Таблица котировок по трём поставщикам', 'Выбранный поставщик и запасной вариант'],
    items: [
      { id: 's1', text: 'Собрать котировки у трёх поставщиков', status: 'done', where: 'файл «Котировки»' },
      { id: 's2', text: 'Сравнить цену за единицу', status: 'done', where: 'файл «Котировки», лист 2' },
      { id: 's3', text: 'Указать срок поставки', status: 'partial', where: 'колонка «срок»' },
      { id: 's4', text: 'Предложить запасной вариант', status: 'open', where: '' },
    ],
    history: [{ version: 2, at: 0, reason: 'добавьте запасной вариант', added: ['s4'] }],
    approved_at: 0,
    final_check: {
      state: 'partial', at: 0, passed: 2, total: 4,
      items: [
        { id: 's1', verdict: 'ok', where: 'файл «Котировки»', note: '' },
        { id: 's2', verdict: 'ok', where: 'файл «Котировки», лист 2', note: '' },
        { id: 's3', verdict: 'partial', where: 'колонка «срок»', note: 'срок у двух из трёх' },
        { id: 's4', verdict: 'no', where: '', note: 'запасного варианта нет' },
      ],
    },
  }, extra);
}

/** План волны 32 без спорных пунктов — согласование не спрашивает. */
function planFixture(extra = {}) {
  return Object.assign({
    state: 'draft', version: 1,
    items: [
      { id: 'p1', text: 'Сверить котировки с заказами', kind: 'step', status: 'proposed', thread: [] },
    ],
    branches: [],
  }, extra);
}

/**
 * Собрать блок: сводка ТЗ в детали + полное ТЗ из `api.get`.
 * `await tick()` — дождаться чтения `GET .../spec`.
 */
function build(opts = {}) {
  resetMiniDom();
  const posts = [];
  const toasts = [];
  const api = {
    post: async (path, body) => { posts.push({ path, body }); return { ok: true }; },
    get: async (path) => {
      if (String(path).endsWith('/spec')) {
        if (opts.specError) throw new Error(opts.specError);
        return { spec: opts.fullSpec || specFixture() };
      }
      return { state: 'none', files: [] };
    },
    fileUrl: (p) => '/api/file?path=' + encodeURIComponent(String(p)),
  };
  const detail = Object.assign({ id: 't_9f3c2a10' }, opts.detail || {});
  if (!('spec' in (opts.detail || {})) && opts.detail !== null) {
    detail.spec = opts.summary || { state: 'discussing', version: 2, passed: 2, total: 4 };
  }
  const el = buildTaskPlan({
    detail,
    roomId: 'cafe',
    requestId: 't_9f3c2a10',
    api,
    toast: (msg, kind) => toasts.push({ msg, kind }),
    refresh: async () => {},
    rooms: [{ id: 'cafe', title: 'Кофейня' }],
    confirm: async () => true,
  });
  if (el) {
    const body = byClass(el, 'sec__body')[0];
    if (body && body.hasAttribute('hidden')) byClass(el, 'sec__toggle')[0].dispatch('click');
  }
  return { el, posts, toasts, api };
}

/* ───────────────────────────────────────────────────────── 1. модель */

test('ТЗ нет — состояния none и null не роняют блок (старая задача)', () => {
  assert.equal(specModel(null).present, false);
  assert.equal(specModel({ state: 'none' }).present, false);
  assert.deepEqual(specSummaryChips({ state: 'none' }), []);
});

test('модель ТЗ: пункты, отметки сверки и история версий', () => {
  const m = specModel({ spec: specFixture() });
  assert.equal(m.present, true);
  assert.equal(m.known, true);
  assert.equal(m.version, 2);
  assert.equal(m.items.length, 4);
  assert.equal(m.items[0].verdict.verdict, 'ok');
  assert.equal(m.items[3].verdict.verdict, 'no');
  assert.equal(m.finalCheck.passed, 2);
  assert.equal(m.finalCheck.total, 4);
  assert.equal(m.history[0].added[0], 's4');
  assert.equal(m.canApprove, true);
  assert.equal(m.simple, false);
  const chips = specSummaryChips(specFixture()).map((c) => c.text);
  assert.deepEqual(chips, ['обсуждается', 'сверка: 2 из 4']);
});

test('модель ТЗ: простая задача — одна строка цели, неизвестное — вне счётчиков', () => {
  const simple = specModel({ state: 'draft', version: 1, goal: 'Выбрать канал продаж для пробной недели',
    results: [], items: [] });
  assert.equal(simple.simple, true);
  assert.equal(simple.canApprove, true, 'несложную задачу тоже можно согласовать');

  // Сводка детали (без пунктов) — тоже даёт версию, счёт и чипы заголовка.
  const summary = specModel({ state: 'discussing', version: 2, passed: 2, total: 4 });
  assert.equal(summary.detailed, false);
  assert.equal(summary.total, 4, 'счёт берётся из сводки, а не только из пунктов');
  assert.equal(summary.passed, 2);
  assert.deepEqual(specSummaryChips({ state: 'discussing', version: 2, passed: 2, total: 4 })
    .map((c) => c.text), ['обсуждается', 'сверка: 2 из 4']);

  const odd = specModel({ state: 'frozen_by_future_server', version: 7, passed: 3, total: 9 });
  assert.equal(odd.present, true);
  assert.equal(odd.known, false);
  assert.equal(odd.canApprove, false);
  assert.equal(odd.canReopen, false);
  assert.deepEqual(specSummaryChips({ state: 'frozen_by_future_server' }), []);
});

/* ───────────────────────────────────────────── 2. вид «ТЗ и план» */

test('заголовок «ТЗ и план (версия N)» и содержимое ТЗ на месте «Плана»', async () => {
  const { el } = build({ detail: { plan: planFixture() } });
  await tick();
  assert.equal(el.getAttribute('data-section'), 'plan', 'тот же блок и та же память сворачивания');
  const title = textOf(byClass(el, 'sec__title')[0]);
  assert.match(title, /^ТЗ и план \(версия 2\)$/);
  const visible = textOf(el);
  assert.match(visible, /Цель/);
  assert.match(visible, /Выбрать поставщика упаковки/);
  assert.match(visible, /Что должно получиться/);
  assert.match(visible, /Пункты-критерии готовности/);
  assert.match(visible, /где лежит: файл «Котировки»/);
  assert.match(visible, /добавлено по вашему замечанию: «добавьте запасной вариант»/);
  assert.match(visible, /План работы/, 'возможности плана сохранены и подписаны');
  assert.equal(byData(el, 'data-spec-item').length, 4);
  assert.equal(byData(el, 'data-spec-verdict').length, 4);
  assert.equal(byData(el, 'data-check-item').length, 4);
});

test('«Согласовать ТЗ и план» шлёт spec_approve (одно решение на обе части)', async () => {
  const { el, posts } = build({ detail: { plan: planFixture() } });
  await tick();
  const btn = byData(el, 'data-action', 'spec-approve')[0];
  assert.ok(btn, 'кнопка согласования есть');
  assert.match(textOf(btn), /Согласовать ТЗ и план/);
  // P3-2 волны 34: кнопка — СВОЯ у блока ТЗ, а не отдельной строкой над ним.
  assert.ok(byData(byClass(el, 'task-spec')[0], 'data-action', 'spec-approve')[0],
    '«Согласовать» внутри .task-spec');
  assert.equal(byData(byClass(el, 'task-plan__pin')[0], 'data-action', 'spec-approve').length, 0,
    'над блоком ТЗ своей копии кнопки нет');
  btn.dispatch('click');
  await tick();
  assert.equal(posts.length, 1);
  assert.equal(posts[0].body.action, 'spec_approve');
});

test('«Обсудить»: пустое не уходит, с текстом уходит spec_comment', async () => {
  const { el, posts, toasts } = build({ detail: { plan: planFixture() } });
  await tick();
  const ta = byClass(el, 'task-spec__input')[0];
  const send = byData(el, 'data-action', 'spec-comment-send')[0];
  assert.ok(ta && send, 'поле и кнопка на месте');
  send.dispatch('click');
  await tick();
  assert.equal(posts.length, 0, 'пустое сообщение не отправлено');
  assert.ok(toasts.some((t) => /Напишите замечание/.test(t.msg)));

  ta.value = 'Добавьте срок поставки для третьего поставщика';
  send.dispatch('click');
  await tick();
  assert.equal(posts.length, 1);
  assert.equal(posts[0].body.action, 'spec_comment');
  assert.equal(posts[0].body.text, 'Добавьте срок поставки для третьего поставщика');
  assert.equal(ta.value, '', 'поле очищено после отправки');
});

test('ТЗ нет, план есть — прежний «План» без панели ТЗ', async () => {
  const { el } = build({ detail: { plan: planFixture(), spec: { state: 'none', version: 0, passed: 0, total: 0 } } });
  await tick();
  assert.match(textOf(byClass(el, 'sec__title')[0]), /^План$/);
  assert.equal(byClass(el, 'task-spec').length, 0, 'панели ТЗ нет — не ошибка');
});

test('ТЗ есть, плана нет — блок живёт, план назван честно', async () => {
  const { el } = build({ detail: {} });
  await tick();
  assert.match(textOf(byClass(el, 'sec__title')[0]), /ТЗ и план \(версия 2\)/);
  assert.match(textOf(el), /План работы руководитель пришлёт вместе с ТЗ/);
  assert.ok(byData(el, 'data-action', 'spec-approve')[0], 'согласовать можно и без плана');
});

test('простая задача — одна строка цели, без пунктов и результатов', async () => {
  const full = { state: 'draft', version: 1, goal: 'Выбрать канал продаж для пробной недели',
    results: [], items: [], history: [], final_check: { state: 'none', passed: 0, total: 0, items: [] } };
  const { el } = build({
    summary: { state: 'draft', version: 1, passed: 0, total: 0 },
    fullSpec: full, detail: {},
  });
  await tick();
  const visible = textOf(el);
  assert.match(visible, /Выбрать канал продаж для пробной недели/);
  assert.equal(byClass(el, 'task-spec__item-list').length, 0);
  assert.equal(byClass(el, 'task-spec__result-list').length, 0);
  assert.equal(byClass(el, 'task-spec__check').length, 0, 'у простой задачи нет блока сверки');
  assert.equal(byClass(el, 'task-spec__goal--simple').length, 1);
});

test('неизвестное состояние ТЗ — без кнопок, без счётчиков, с причиной', async () => {
  const { el } = build({
    summary: { state: 'frozen_by_future_server', version: 7, passed: 3, total: 9 },
    fullSpec: { state: 'frozen_by_future_server', version: 7, goal: 'Цель', items: [], results: [] },
    detail: {},
  });
  await tick();
  assert.equal(byData(el, 'data-action').length, 0, 'ни одной кнопки действия');
  assert.equal(byData(el, 'data-spec-totals').length, 0, 'нет строки счётчиков');
  assert.match(textOf(el), /не знает/);
});

test('полное ТЗ не загрузилось — причина названа, блок не тупик', async () => {
  const { el } = build({ detail: { plan: planFixture() }, specError: 'нет связи' });
  await tick();
  assert.match(textOf(el), /Полное ТЗ не загрузилось: нет связи/);
  assert.ok(byData(el, 'data-action', 'spec-approve')[0], 'решение остаётся доступным');
});

test('в видимом тексте нет слова «запрос» — только «задача»', async () => {
  const { el } = build({ detail: { plan: planFixture() } });
  await tick();
  assert.doesNotMatch(textOf(el), /запрос/i);
});

test('ТЗ не обновилось: плашка «объявил v3, файл остался v1» (Д77 б)', async () => {
  const full = specFixture({ version: 1, out_of_sync: true, lead_declared_version: 3 });
  const { el } = build({
    summary: { state: 'discussing', version: 1, passed: 2, total: 4 },
    fullSpec: full,
  });
  await tick();
  assert.equal(byData(el, 'data-out-of-sync').length, 1, 'плашки о расхождении нет');
  assert.match(textOf(el), /объявил ТЗ v3/);
  assert.match(textOf(el), /файл остался v1/);
  assert.match(textOf(el), /Правка не попала в ТЗ/);
});

test('ТЗ в порядке — плашки о расхождении версий нет', async () => {
  const { el } = build({});
  await tick();
  assert.equal(byData(el, 'data-out-of-sync').length, 0);
});
