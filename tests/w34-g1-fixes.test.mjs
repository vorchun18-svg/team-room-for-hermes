/**
 * w34-g1-fixes.test.mjs — доводчик G1 волны 34.
 *
 * Проверяем то, что видел QA:
 *  1. P1-1: блок страницы с постоянным ключом (`data-key`) не «съедается»
 *     соседями, когда между перерисовками появляется новый блок без ключа.
 *     Именно это ломало «Свод»: `live-patch` сопоставлял `<section>` по тегу и
 *     позиции, и очередной появившийся блок сдвигал все следующие.
 *  2. P2: ссылка «Перед согласованием» находит пункт плана (`data-plan-item`),
 *     прокручивает и подсвечивает его; свёрнутый блок «ТЗ и план» раскрывается.
 */
import test from 'node:test';
import assert from 'node:assert/strict';

import {
  installMiniDom, resetMiniDom, byClass, findAll, tick, DOC, MiniEl,
} from './mini-dom.mjs';

installMiniDom();

const { applyLivePatch } = await import('../web/js/live-patch.js');
const { buildSpecPanel } = await import('../web/js/views/task-spec.js');

/* ─────────────────────────────────────────────── P1-1: ключи блоков */

test('live-patch: новый блок без ключа не подменяет соседний блок с ключом', () => {
  const root = new MiniEl('div');
  const main = new MiniEl('div');
  main.setAttribute('class', 'req__main');
  root.appendChild(main);

  const ask = new MiniEl('section');
  ask.setAttribute('data-key', 'blk-ask');
  ask.setAttribute('class', 'sec req-ask');
  ask.appendChild(new MiniEl('h2'));
  const plan = new MiniEl('section');
  plan.setAttribute('data-key', 'blk-plan');
  plan.setAttribute('class', 'card sec task-plan-sec');
  plan.appendChild(new MiniEl('h2'));
  const svod = new MiniEl('section');
  svod.setAttribute('data-key', 'blk-fold-svod');
  svod.setAttribute('class', 'sec req-fold req-fold--svod');
  svod.appendChild(new MiniEl('h2'));
  const critic = new MiniEl('section');
  critic.setAttribute('data-key', 'blk-fold-critic');
  critic.setAttribute('class', 'sec req-fold req-fold--critic');
  critic.appendChild(new MiniEl('h2'));
  for (const node of [ask, plan, svod, critic]) main.appendChild(node);

  // Новая страница: между планом и сводом появился блок БЕЗ ключа — ровно то,
  // что делает «Предложенная карта», когда план комнаты приходит позже.
  const next = new MiniEl('div');
  const nextMain = new MiniEl('div');
  nextMain.setAttribute('class', 'req__main');
  next.appendChild(nextMain);
  const mk = (tag, key, cls) => {
    const el = new MiniEl(tag);
    if (key) el.setAttribute('data-key', key);
    el.setAttribute('class', cls);
    el.appendChild(new MiniEl('h2'));
    return el;
  };
  const nextAsk = mk('section', 'blk-ask', 'sec req-ask');
  const nextPlan = mk('section', 'blk-plan', 'card sec task-plan-sec');
  const extra = mk('section', null, 'card plan-card');
  const nextSvod = mk('section', 'blk-fold-svod', 'sec req-fold req-fold--svod');
  const nextCritic = mk('section', 'blk-fold-critic', 'sec req-fold req-fold--critic');
  for (const node of [nextAsk, nextPlan, extra, nextSvod, nextCritic]) nextMain.appendChild(node);

  applyLivePatch(root, next, { restore: false, doc: DOC });

  const folds = findAll(main, '.req-fold--svod');
  assert.equal(folds.length, 1, 'свод на месте ровно один');
  assert.equal(folds[0], svod, 'живой узел свода сохранён (состояние внутри не потеряно)');
  assert.equal(findAll(main, '.req-fold--critic')[0], critic, 'критик не сдвинулся');
  assert.equal(findAll(main, '.plan-card').length, 1, 'новый блок добавлен');
  assert.equal(main.childNodes.length, 5, 'порядок блоков — как в новой сборке');
});

test('live-patch: без ключа старое поведение ломается (страховка теста)', () => {
  // Тот же сценарий, но у блоков нет `data-key`: сверка по тегу сдвигает узлы.
  // Тест фиксирует, ПОЧЕМУ ключ обязателен, и не даёт «починить» его случайно.
  const root = new MiniEl('div');
  root.appendChild(new MiniEl('section'));
  const a = new MiniEl('section'); a.setAttribute('class', 'svod');
  root.appendChild(a);
  const next = new MiniEl('div');
  const extra = new MiniEl('section'); extra.setAttribute('class', 'later');
  const b = new MiniEl('section'); b.setAttribute('class', 'changed-svod');
  next.appendChild(extra); next.appendChild(b);
  applyLivePatch(root, next, { restore: false, doc: DOC });
  assert.equal(findAll(root, '.svod').length, 0, 'без ключа «свод» теряет свой класс');
});

/* ─────────────────────────────────── P2: якорь пункта плана */

function specWithOpen() {
  return {
    state: 'discussing',
    version: 2,
    title: 'Поставщики упаковки',
    goal: 'Выбрать поставщика по цене и сроку.',
    results: [],
    items: [{ id: 's1', text: 'Собрать котировки', status: 'open', where: '' }],
    open_items: [{ id: 'o1', kind: 'plan', title: 'Глеб: свод v15', anchor: 'p1' }],
    can_approve: false,
    block_reason: 'открытых пунктов — 1',
    history: [],
    final_check: { state: 'none' },
  };
}

function buildPanel() {
  resetMiniDom();
  const api = {
    get: async (path) => (String(path).endsWith('/spec') ? { spec: specWithOpen() } : {}),
    post: async () => ({ ok: true }),
  };
  const panel = buildSpecPanel({
    detail: { id: 't_9f3c2a10', spec: specWithOpen() },
    requestId: 't_9f3c2a10',
    api,
  });
  assert.ok(panel, 'панель ТЗ собралась');
  DOC.body.appendChild(panel.top);
  return panel;
}

function planItem(id) {
  const li = new MiniEl('li');
  li.setAttribute('data-plan-item', id);
  li.setAttribute('class', 'task-plan__item');
  return li;
}

test('focusAnchor: ссылка «Перед согласованием» находит пункт плана, прокручивает и подсвечивает', async () => {
  buildPanel();
  await tick();
  const link = byClass(DOC.body, 'task-spec__open-link')[0];
  assert.ok(link, 'ссылка открытого пункта есть');
  const li = planItem('p1');
  DOC.body.appendChild(li);

  link.click();

  assert.equal(li.scrolledIntoView, true, 'страница прокручена к пункту');
  assert.equal(li.classList.contains('is-flash'), true, 'пункт подсвечен');
});

test('focusAnchor: свёрнутый блок «ТЗ и план» раскрывается перед поиском пункта', async () => {
  buildPanel();
  await tick();
  const link = byClass(DOC.body, 'task-spec__open-link')[0];
  assert.ok(link);

  // Блок плана свёрнут; пункта в DOM ещё нет — как у настоящего lazy-аккордеона.
  const sec = new MiniEl('section');
  sec.setAttribute('data-section', 'plan');
  sec.setAttribute('class', 'card sec task-plan-sec is-collapsed');
  const toggle = new MiniEl('button');
  toggle.setAttribute('class', 'sec__toggle');
  toggle.addEventListener('click', () => {
    sec.classList.remove('is-collapsed');
    DOC.body.appendChild(planItem('p1'));
  });
  sec.appendChild(toggle);
  DOC.body.appendChild(sec);

  link.click();
  const li = findAll(DOC.body, '[data-plan-item="p1"]')[0];
  assert.ok(li, 'пункт появился после раскрытия блока');
  assert.equal(sec.classList.contains('is-collapsed'), false, 'блок раскрыт кликом ссылки');
  assert.equal(li.classList.contains('is-flash'), true, 'пункт подсвечен после раскрытия');
});
