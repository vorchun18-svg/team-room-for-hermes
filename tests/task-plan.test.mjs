/**
 * task-plan.test.mjs — пакет C1 волны 32: блок «План» страницы задачи.
 *
 * Проверяем то, что видит человек (Д36, Д45, Д43, Д40):
 *   * блок — общий сворачиваемый (`section-collapse`), с итогом «согласовано N из M»;
 *   * четыре ответа по пункту уходят действиями контракта B1 и без пустого текста
 *     не уходят вовсе (вместо молчания — понятное сообщение);
 *   * «Согласовать план» при спорных пунктах сначала спрашивает, потом шлёт
 *     `allow_disputed: true`;
 *   * ветки — «Да / Нет / Свой вариант» → `branch_decide`;
 *   * неизвестное состояние — без кнопок и вне счётчиков (правило волны 32);
 *   * в видимом тексте нет слова «запрос» (только «задача»).
 *
 * DOM — мини-DOM (`tests/mini-dom.mjs`), браузер не нужен.
 */
import test from 'node:test';
import assert from 'node:assert/strict';

import { installMiniDom, resetMiniDom, byData, byClass, textOf, tick } from './mini-dom.mjs';

installMiniDom();

const { planModel, planSummaryChips, packageModel } = await import('../web/js/views/task-plan-model.js');
const { buildTaskPlan } = await import('../web/js/views/task-plan.js');

/* ─────────────────────────────────────────────────────────── фикстура */

/** План песочницы: кофейня и химчистка, ничего настоящего. */
function planFixture(extra = {}) {
  return Object.assign({
    state: 'draft',
    version: 2,
    items: [
      { id: 'p1', text: 'Сверить остатки кофейни с заказами', kind: 'step', status: 'agreed',
        needs_material: false, thread: [{ at: 0, by: 'вы', kind: 'agree', text: '' }] },
      { id: 'p2', text: 'Собрать расхождения по доставке', kind: 'step', status: 'proposed',
        needs_material: false, thread: [] },
      { id: 'p3', text: 'Срок — неделя, не три дня', kind: 'decision', status: 'disputed',
        needs_material: true,
        thread: [{ at: 0, by: 'вы', kind: 'disagree', text: 'Три дня реально', attachments: [] }] },
    ],
    branches: [
      { id: 'b1', title: 'Остатки — отдельной подзадачей', status: 'proposed', custom_text: '', task_id: '' },
      { id: 'b2', title: 'Доставка — второй подзадачей', status: 'accepted', custom_text: '', task_id: 't_1000b002' },
    ],
  }, extra);
}

/** Собрать блок с подставным клиентом приложения. */
function build(plan, opts = {}) {
  resetMiniDom();
  const posts = [];
  const toasts = [];
  const api = {
    post: async (path, body) => { posts.push({ path, body }); return { ok: true }; },
    get: async () => opts.package || { state: 'none', files: [] },
    fileUrl: (p) => '/api/file?path=' + encodeURIComponent(String(p)),
  };
  const el = buildTaskPlan({
    detail: { id: 't_9f3c2a10', plan },
    roomId: 'cafe',
    requestId: 't_9f3c2a10',
    api,
    toast: (msg, kind) => toasts.push({ msg, kind }),
    refresh: async () => {},
    rooms: [{ id: 'cafe', title: 'Кофейня' }, { id: 'laundry', title: 'Химчистка' }],
    confirm: typeof opts.confirm === 'function' ? opts.confirm : async () => false,
  });
  if (el) {
    // Блок ленивый: содержимое собирается при раскрытии. Раскрываем, если свёрнут.
    const body = byClass(el, 'sec__body')[0];
    if (body && body.hasAttribute('hidden')) byClass(el, 'sec__toggle')[0].dispatch('click');
  }
  return { el, posts, toasts, api };
}

/** Найти поле ввода внутри конкретного блока ответа. */
function inputIn(host) {
  return byClass(host, 'task-plan__input')[0];
}

/* ───────────────────────────────────────────────────────── 1. модель */

test('плана нет — блока нет (состояние none — норма, а не тупик)', () => {
  assert.equal(planModel(null).present, false);
  assert.equal(planModel({ state: 'none' }).present, false);
  assert.equal(build({ state: 'none' }).el, null);
});

test('неизвестное состояние — без кнопок, без счётчиков, с причиной', () => {
  const plan = planFixture({ state: 'frozen_by_future_server' });
  const m = planModel(plan);
  assert.equal(m.present, true);
  assert.equal(m.known, false);
  assert.equal(m.canApprove, false, 'согласовывать нечего — состояние не наше');
  assert.equal(m.canReopen, false);
  assert.deepEqual(planSummaryChips(plan), [], 'неизвестное — вне счётчиков');
  const { el } = build(plan);
  assert.equal(byData(el, 'data-action').length, 0, 'ни одной кнопки действия');
  assert.match(textOf(el), /не знает/, 'причина названа человеческим текстом');
});

test('итог считается по пунктам: согласовано N из M и спорные', () => {
  const m = planModel(planFixture());
  assert.equal(m.total, 3);
  assert.equal(m.agreed, 1);
  assert.equal(m.disputed, 1);
  assert.equal(m.needsMaterial, 1);
  assert.equal(m.canApprove, true);
  const chips = planSummaryChips(planFixture()).map((c) => c.text);
  assert.deepEqual(chips, ['согласовано 1 из 3', 'спорных: 1', 'нужен материал: 1']);
});

test('числа сервера — источник правды, даже если пункты ещё не пришли', () => {
  const m = planModel({ state: 'draft', version: 5, total: 9, agreed: 4, items: [] });
  assert.equal(m.total, 9);
  assert.equal(m.agreed, 4);
  assert.equal(m.canApprove, false, 'пустой план согласовывать нечего');
});

/* ───────────────────────────────────────────── 2. вид и сворачивание */

test('блок — общий сворачиваемый компонент со своим заголовком и запоминанием', () => {
  const { el } = build(planFixture());
  assert.ok(el.classList.contains('sec'), 'тот же компонент, что у остальных блоков');
  assert.equal(el.getAttribute('data-section'), 'plan');
  const toggle = byClass(el, 'sec__toggle')[0];
  assert.equal(toggle.getAttribute('aria-expanded'), 'true', 'есть что решать — открыт');
  assert.match(textOf(byClass(el, 'sec__title')[0]), /^План$/);
});

test('в видимом тексте нет слова «запрос» — только «задача»', () => {
  const { el } = build(planFixture({ state: 'approved' }), {
    package: { state: 'built', files: [{ name: 'План.md', path: 'data/plan/plan.md' }] },
  });
  const visible = textOf(el);
  assert.doesNotMatch(visible, /запрос/i);
  assert.doesNotMatch(visible.replace(/задач[аиуе]?/gi, ''), /запрос/i);
});

/* ───────────────────────────────────────── 3. ответы по пункту */

test('«Согласен» отправляет plan_item/agree и не ждёт перерисовки', async () => {
  const { el, posts, toasts } = build(planFixture());
  const agree = byData(el, 'data-action', 'plan-item-agree')[0];
  assert.ok(agree, 'кнопка есть у каждого пункта');
  agree.dispatch('click');
  await tick();
  assert.equal(posts.length, 1);
  assert.equal(posts[0].path, '/api/requests/t_9f3c2a10/actions');
  assert.deepEqual(posts[0].body, { action: 'plan_item', item_id: 'p1', response: 'agree' });
  assert.match(toasts[0].msg, /Пункт согласован/);
});

test('«Не согласен»: пустое поле не отправляется, с текстом — уходит', async () => {
  const { el, posts, toasts } = build(planFixture());
  const open = byData(el, 'data-action', 'plan-item-disagree')[0];
  const form = open.parentNode;
  open.dispatch('click');
  assert.equal(form.hasAttribute('hidden'), false, 'поле раскрылось после нажатия');

  const input = inputIn(form);
  const send = byData(form, 'data-action', 'plan-item-disagree-send')[0];
  send.dispatch('click');
  await tick();
  assert.equal(posts.length, 0, 'пустой ответ не уходит молча в никуда');
  assert.match(toasts[0].msg, /Напишите пояснение/);

  input.value = 'Три дня реально, поставка уже в пути';
  send.dispatch('click');
  await tick();
  assert.equal(posts.length, 1);
  assert.deepEqual(posts[0].body, {
    action: 'plan_item', item_id: 'p1', response: 'disagree',
    text: 'Три дня реально, поставка уже в пути',
  });
});

test('«Нужен материал» без файла и текста не уходит; с путём файла — уходит вложениями', async () => {
  const { el, posts, toasts } = build(planFixture());
  const open = byData(el, 'data-action', 'plan-item-material')[0];
  const form = open.parentNode;
  open.dispatch('click');
  const send = byData(form, 'data-action', 'plan-item-material-send')[0];
  send.dispatch('click');
  await tick();
  assert.equal(posts.length, 0);
  assert.match(toasts[0].msg, /Прикрепите файл/);

  // Механизм вложений — общий компонент: поле пути даёт готовые пути.
  const pathInput = byClass(form, 'attach-row__input')[0] || byClass(form, 'path')[0];
  assert.ok(pathInput, 'в форме есть общее поле «Путь»');
  pathInput.value = 'C:/Проекты/Кофейня/остатки.xlsx';
  const addBtn = form.querySelectorAll('button').find((b) => textOf(b) === 'Прикрепить путь');
  assert.ok(addBtn, 'кнопка «Прикрепить путь» из общего компонента');
  addBtn.dispatch('click');
  await tick();
  send.dispatch('click');
  await tick();
  const sent = posts.filter((p) => (p.body || {}).action === 'plan_item');
  assert.equal(sent.length, 1, 'одно действие на одно нажатие');
  assert.equal(sent[0].body.response, 'material');
  assert.deepEqual(sent[0].body.attachments, ['C:/Проекты/Кофейня/остатки.xlsx']);
});

test('P1: итог и «Согласовать план» не прячутся при сворачивании, блок открыт', async () => {
  // Все пункты уже согласованы, но план ещё не утверждён: решать есть что
  // (нажать «Согласовать план»), значит блок обязан быть развёрнут.
  const plan = planFixture({
    items: planFixture().items.map((it) => Object.assign({}, it, { status: 'agreed', needs_material: false })),
    branches: [],
  });
  const { el, posts } = build(plan);
  assert.equal(el.getAttribute('data-open'), '1', 'есть что решать — блок развёрнут по умолчанию');

  const approve = byData(el, 'data-action', 'plan-approve')[0];
  assert.ok(approve, 'кнопка согласования есть');
  const inBody = (node, bodyEl) => {
    for (let p = node; p; p = p.parentNode) if (p === bodyEl) return true;
    return false;
  };
  const bodyEl = byClass(el, 'sec__body')[0];
  assert.ok(bodyEl, 'у блока есть сворачиваемое тело');
  assert.equal(inBody(approve, bodyEl), false, 'кнопка — вне сворачиваемого тела');

  // Сворачиваем блок: итог и кнопка остаются видны (тело скрыто, кнопка — нет).
  const toggle = byClass(el, 'sec__toggle')[0];
  toggle.dispatch('click');
  assert.equal(el.getAttribute('data-open'), '0');
  assert.equal(bodyEl.hasAttribute('hidden'), true);
  assert.equal(approve.hasAttribute('hidden'), false, 'кнопка не спрятана вместе с телом');

  // Нажатие после сворачивания отправляет ровно одно действие (без спорных —
  // без подтверждения) и переживает две перерисовки (повторный клик не дублирует).
  approve.dispatch('click');
  await tick();
  await tick();
  assert.deepEqual(posts[0].body, { action: 'plan_approve' });
});

/* ─────────────────────────────────────── 4. согласование плана */

test('«Согласовать план» при спорных пунктах: отказ — ничего не ушло', async () => {
  const { el, posts } = build(planFixture(), { confirm: async () => false });
  byData(el, 'data-action', 'plan-approve')[0].dispatch('click');
  await tick();
  await tick();
  assert.equal(posts.length, 0, 'без подтверждения спорный план не согласуется');
});

test('«Согласовать план» при подтверждении шлёт allow_disputed', async () => {
  let asked = null;
  const { el, posts } = build(planFixture(), {
    confirm: async (o) => { asked = o; return true; },
  });
  byData(el, 'data-action', 'plan-approve')[0].dispatch('click');
  await tick();
  await tick();
  assert.ok(asked, 'подтверждение спросили');
  assert.match(String(asked.text), /Спорных: 1 из 3/);
  assert.equal(posts.length, 1);
  assert.deepEqual(posts[0].body, { action: 'plan_approve', allow_disputed: true });
});

test('без спорных пунктов согласование уходит без подтверждения', async () => {
  const plan = planFixture({ items: planFixture().items.filter((it) => it.status !== 'disputed') });
  let asked = 0;
  const { el, posts } = build(plan, { confirm: async () => { asked += 1; return true; } });
  byData(el, 'data-action', 'plan-approve')[0].dispatch('click');
  await tick();
  await tick();
  assert.equal(asked, 0);
  assert.deepEqual(posts[0].body, { action: 'plan_approve' });
});

test('согласованный план: «Вернуть в доработку» шлёт plan_reopen', async () => {
  const { el, posts } = build(planFixture({ state: 'approved' }));
  const reopen = byData(el, 'data-action', 'plan-reopen')[0];
  assert.ok(reopen, 'у согласованного плана есть возврат');
  reopen.dispatch('click');
  await tick();
  assert.deepEqual(posts[0].body, { action: 'plan_reopen' });
});

/* ───────────────────────────────────────────── 5. ветки работы */

test('ветки: «Да» и «Нет» уходят branch_decide, решённая ветка кнопок не имеет', async () => {
  const { el, posts } = build(planFixture());
  const yes = byData(el, 'data-action', 'plan-branch-yes')[0];
  yes.dispatch('click');
  await tick();
  assert.deepEqual(posts[0].body, { action: 'branch_decide', branch_id: 'b1', decision: 'yes' });

  const rows = byData(el, 'data-plan-branch');
  assert.equal(rows.length, 2);
  const decided = rows.find((r) => r.getAttribute('data-plan-branch') === 'b2');
  assert.equal(decided.getAttribute('data-branch-decision'), 'yes', 'принятая ветка — «да»');
  assert.equal(byData(decided, 'data-action').length, 0, 'решённую ветку не переспрашиваем');
});

test('ветка «Свой вариант»: текст обязателен и уходит custom', async () => {
  const { el, posts, toasts } = build(planFixture());
  const open = byData(el, 'data-action', 'plan-branch-custom')[0];
  const form = open.parentNode;
  open.dispatch('click');
  const send = byData(form, 'data-action', 'plan-branch-custom-send')[0];
  send.dispatch('click');
  await tick();
  assert.equal(posts.length, 0);
  assert.match(toasts[0].msg, /Напишите свой вариант/);

  inputIn(form).value = 'Доставку отдать химчистке, остатки — кофейне';
  send.dispatch('click');
  await tick();
  assert.equal(posts[0].body.decision, 'custom');
  assert.match(posts[0].body.text, /химчистке/);
});

/* ───────────────────────────────────── 6. пакет и передача (Д40) */

test('согласованный план: пакет собирается, файлы — ссылки, передача в комнату', async () => {
  const { el, posts } = build(planFixture({ state: 'approved' }), {
    package: { state: 'built', files: [{ name: 'Утверждённый план.md', path: 'data/plan/p.md' }] },
  });
  await tick();
  const links = byClass(el, 'task-plan__file-link');
  assert.equal(links.length, 1);
  assert.match(String(links[0].getAttribute('href')), /^\/api\/file\?path=/);
  assert.match(textOf(el), /Утверждённый пакет/);

  const handover = byData(el, 'data-action', 'plan-package-handover')[0];
  assert.ok(handover, 'кнопка «Передать в комнату…» есть');
  // Комната «Кофейня» — своя: в списке только другие.
  const select = byClass(el, 'task-plan__room')[0];
  select.value = 'laundry';
  handover.dispatch('click');
  await tick();
  const sent = posts.find((p) => p.body.action === 'package_handover');
  assert.deepEqual(sent.body, { action: 'package_handover', room_id: 'laundry' });
});

test('пакета нет — «Собрать пакет» вместо пустых ссылок', async () => {
  const { el } = build(planFixture({ state: 'approved' }), { package: { state: 'none', files: [] } });
  await tick();
  assert.equal(byClass(el, 'task-plan__file-link').length, 0);
  assert.ok(byData(el, 'data-action', 'plan-package-build')[0], 'кнопка сборки — не тупик');
});

test('передача пакета видна из пакета — переживает перерисовку страницы', async () => {
  const { el } = build(planFixture({ state: 'handed_over' }), {
    package: {
      state: 'handed_over',
      files: { approved: 'data/plan/p.md', journal: 'data/plan/j.md' },
      handovers: [{ room_id: 'laundry', task_id: 't_1000c003' }],
    },
  });
  await tick();
  const lines = byClass(el, 'task-plan__handover-done');
  assert.equal(lines.length, 1, 'строка «передано в комнату …» из пакета, а не из памяти узла');
  assert.match(textOf(lines[0]), /Химчистка/);
  const link = byClass(el, 'task-plan__handover-done')[0].querySelector('a');
  assert.match(String(link.getAttribute('href')), /t_1000c003/,
    'ссылка на задачу целевой комнаты');
  // Переданный план открыт: итог не прячется за стрелку.
  assert.equal(el.getAttribute('data-open'), '1');
});

test('модель пакета терпима к форме ответа и не рисует пустых ссылок', () => {
  assert.equal(packageModel(null).present, false);
  assert.equal(packageModel({ state: 'built', files: [] }).files.length, 0);
  assert.deepEqual(packageModel({ approved: { files: [{ name: 'План.md', path: 'data/p.md' }] } }).files,
    [{ name: 'План.md', path: 'data/p.md' }]);
});
