/**
 * w36-p3-spec.test.mjs — K2 волны 36 (Д89): «Что изменилось в ТЗ».
 *
 * Проверяем на нейтральных фикстурах (кафе / химчистка / перевозки):
 *   * блок «Что изменилось в ТЗ (версия A → B)» стоит вверху блока ТЗ;
 *   * только изменённые пункты, пара «было → стало» с подсветкой даже одного знака;
 *   * пометки «добавлен»/«удалён», причина и «Без изменений: N — читать не нужно»;
 *   * кнопка «к этому пункту» ставит метку K4 через message-point.js;
 *   * «Подтвердить изменения» — существующая кнопка `spec_approve`, без дублей.
 *
 * DOM — tests/mini-dom.mjs; сети и моделей нет.
 */

import test from 'node:test';
import assert from 'node:assert/strict';

import { installMiniDom, resetMiniDom, findAll, textOf } from './mini-dom.mjs';

installMiniDom();

const S = await import('../web/js/views/w36-spec-changes.js');
const { buildSpecPanel } = await import('../web/js/views/task-spec.js');
const { buildTaskPlan } = await import('../web/js/views/task-plan.js');
const { getAnchor, clearAnchor } = await import('../web/js/views/message-point.js');

const tick = (ms = 60) => new Promise((r) => setTimeout(r, ms));

const CHANGES = {
  from_version: 1,
  to_version: 2,
  unchanged_count: 2,
  items: [
    {
      id: 'i1', kind: 'changed', title: 'Срок доставки',
      before: 'Срок доставки — 5 дней', after: 'Срок доставки — 6 дней',
      reason: 'перевозчик перенёс окно выдачи',
      anchor: { kind: 'spec', ref: 'i1', label: 'ТЗ, пункт 1: срок доставки' },
    },
    {
      id: 'i2', kind: 'added', title: 'Маркировка',
      before: '', after: 'Каждая коробка с маркировкой заказа',
      reason: '', anchor: { kind: 'spec', ref: 'i2', label: 'ТЗ, пункт 2: маркировка' },
    },
    {
      id: 'old-i3', kind: 'removed', title: 'Старый склад',
      before: 'Склад на улице А', after: '', reason: 'склад переехал',
      anchor: { kind: 'spec', ref: 'old-i3', label: 'ТЗ, старый пункт 3' },
    },
  ],
};

const SPEC = {
  state: 'discussing',
  version: 2,
  title: 'ТЗ: доставка кофейни и химчистки',
  goal: 'Свести заказы кафе и химчистки за неделю',
  results: ['Список заказов', 'Смета доставки'],
  items: [
    { id: 'i1', text: 'Срок доставки — 6 дней', status: 'open' },
    { id: 'i2', text: 'Каждая коробка с маркировкой заказа', status: 'open' },
    { id: 'i3', text: 'Смета перевозки', status: 'open' },
  ],
  open_items: [],
  can_approve: true,
  block_reason: '',
  final_check: { state: 'none', items: [] },
  history: [],
  changes: CHANGES,
};

function makeApi(spec) {
  return {
    get: async (url) => (String(url).endsWith('/spec') ? { spec } : {}),
    post: async () => ({}),
  };
}

test('K2: модель изменений — версии, неизменные пункты, виды', () => {
  const model = S.changesModel({ spec: SPEC });
  assert.ok(model);
  assert.equal(model.from, 1);
  assert.equal(model.to, 2);
  assert.equal(model.unchanged, 2);
  assert.equal(model.items.length, 3);
  assert.deepEqual(model.items.map((i) => i.kind), ['changed', 'added', 'removed']);
  assert.equal(S.changesModel({ spec: { ...SPEC, changes: null } }), null);
  assert.equal(S.changesModel({ spec: { ...SPEC, changes: { items: [] } } }), null);
});

test('K2: разница видна даже в одном знаке — «5» и «6» получают свои узлы', () => {
  const parts = S.splitDiff('Срок доставки — 5 дней', 'Срок доставки — 6 дней');
  const beforeChanged = parts.before.filter((p) => p.changed).map((p) => p.text).join('');
  const afterChanged = parts.after.filter((p) => p.changed).map((p) => p.text).join('');
  assert.match(beforeChanged, /5/);
  assert.match(afterChanged, /6/);
  assert.ok(parts.before.some((p) => !p.changed && /Срок доставки/.test(p.text)),
    'неизменная часть остаётся обычным текстом');
});

test('K2: блок стоит вверху ТЗ и показывает только изменения', async () => {
  resetMiniDom();
  const panel = buildSpecPanel({
    detail: { id: 't_laundry_spec', spec: SPEC },
    requestId: 't_laundry_spec', api: makeApi(SPEC), toast: () => {},
  });
  assert.ok(panel);
  await tick();

  const block = panel.top.querySelector('.w36-changes');
  assert.ok(block, 'блок «что изменилось» отрисован');
  const text = textOf(block);
  assert.match(text, /Что изменилось в ТЗ \(версия 1 → 2\)/);
  assert.match(text, /изменён/);
  assert.match(text, /добавлен/);
  assert.match(text, /удалён/);
  assert.match(text, /было:/);
  assert.match(text, /стало:/);
  assert.match(text, /Причина: перевозчик перенёс окно выдачи/);
  assert.match(text, /Без изменений: 2 пункта — читать их не нужно/);
  assert.match(text, /Каждая коробка с маркировкой заказа/);
  assert.match(text, /Склад на улице А/);

  // Блок поднят выше полного перечня пунктов: человек читает правки первым.
  const kids = panel.top.children.map((n) => n.className);
  const atChanges = kids.findIndex((c) => String(c).includes('w36-changes') || String(c).includes('changes-slot'));
  const atGoal = kids.findIndex((c) => String(c).includes('task-spec__goal'));
  assert.ok(atChanges >= 0 && atGoal > atChanges, 'изменения выше цели и пунктов: ' + kids.join(' | '));
  assert.ok(panel.top.querySelector('.task-spec__changes-slot'), 'слот P1 на месте');
});

test('K2: подсветка изменённых пунктов и кнопка «к этому пункту»', async () => {
  resetMiniDom();
  clearAnchor();
  const panel = buildSpecPanel({
    detail: { id: 't_cafe_spec', spec: SPEC },
    requestId: 't_cafe_spec', api: makeApi(SPEC), toast: () => {},
  });
  await tick();

  const changed = panel.top.querySelector('[data-spec-item="i1"]');
  const added = panel.top.querySelector('[data-spec-item="i2"]');
  assert.ok(changed.classList.contains('w36-item--changed'), 'изменённый пункт подсвечен');
  assert.ok(added.classList.contains('w36-item--added'), 'добавленный пункт подсвечен');
  assert.ok(panel.top.querySelectorAll('.w36-diff__del').length > 0, '«было» выделено');
  assert.ok(panel.top.querySelectorAll('.w36-diff__ins').length > 0, '«стало» выделено');

  const points = findAll(panel.top, '[data-action="point-anchor"]');
  const mine = points.find((b) => b.getAttribute('data-anchor-ref') === 'i1');
  assert.ok(mine, 'у изменённого пункта есть «к этому пункту»');
  mine.click();
  const anchor = getAnchor();
  assert.equal(anchor.kind, 'spec');
  assert.equal(anchor.ref, 'i1');
  assert.match(anchor.label, /срок доставки/i);
});

test('K2: «Подтвердить изменения» — одна существующая кнопка spec_approve', async () => {
  resetMiniDom();
  const detail = { id: 't_freight_spec', status: 'working', spec: SPEC };
  const section = buildTaskPlan({
    detail, roomId: 'freight', requestId: 't_freight_spec', api: makeApi(SPEC), toast: () => {},
  });
  assert.ok(section);
  await tick();
  const buttons = findAll(section, '[data-action="spec-approve"]');
  assert.equal(buttons.length, 1, 'кнопка одна, без дублей');
  assert.match(textOf(buttons[0]), /Подтвердить изменения/);
  assert.match(buttons[0].getAttribute('title'), /прежнее согласование/i);
});

test('K2: без изменений — нет блока и обычная подпись «Согласовать»', async () => {
  resetMiniDom();
  const plain = { ...SPEC, changes: null };
  const panel = buildSpecPanel({
    detail: { id: 't_cafe_plain', spec: plain },
    requestId: 't_cafe_plain', api: makeApi(plain), toast: () => {},
  });
  await tick();
  assert.equal(panel.top.querySelector('.w36-changes'), null);
  assert.equal(textOf(panel.top.querySelector('[data-w36-spec-changes]')), '');

  const section = buildTaskPlan({
    detail: { id: 't_cafe_plain', spec: plain }, roomId: 'cafe',
    requestId: 't_cafe_plain', api: makeApi(plain), toast: () => {},
  });
  await tick();
  const btn = section.querySelector('[data-action="spec-approve"]');
  assert.match(textOf(btn), /Согласовать ТЗ и план/);
});
