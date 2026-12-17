/**
 * w38-deadends.test.mjs — «ждёт вас» на клиенте без тупиков (W38 фикс счётчиков).
 *
 * Принятая/архивная задача заморожена: сервер отдаёт needs_you_count=0,
 * blocked_waiting=[] и limits=[], а дерево ещё хранит узел status=blocked (это факт
 * доски). Модели не должны рисовать по нему пункт «ждёт вас» и мёртвую кнопку
 * «Сделано», иначе число и список расходятся (боевой случай [cafe] t_65238442).
 * Заблокированная подзадача проекта (K2) наоборот должна попадать в список из
 * blocked_waiting/subtasks даже вне дерева ([razrabotka] t_61c42d44).
 */

import test from 'node:test';
import assert from 'node:assert/strict';

const { needsItemsOf, waitingCountAll, projectModel } =
  await import('../web/js/views/w38-model.js');
const { blockedCards, systemPauses, inboxSummary } =
  await import('../web/js/views/backlog-model.js');

const TREE_BLOCKED = {
  id: 't_card', status: 'blocked', title: 'Итоговая сверка с ТЗ', needs_you: true,
  actions: [{ id: 'resume' }, { id: 'instruct' }],
};
const SUBTASK_BLOCKED = {
  id: 't_sub', title: '1.5 Копия вне C:', status: 'blocked',
  blocked: { kind: 'needs_input', reason: 'ждёт вашего ответа', who_unblocks: 'owner' },
};

test('замороженная задача: дерево/списки не дают пунктов «ждёт вас»', () => {
  const frozen = {
    id: 't_acc', accepted: true,
    tree: [TREE_BLOCKED],
    subtasks: [SUBTASK_BLOCKED],
    blocked_waiting: [{ id: 't_card', card_id: 't_card', kind: 'action', done_button: true }],
    limits: [{ id: 'limit:t_x', card_id: 't_x', kind: 'limit', change_model: true }],
    // даже если старый сервер не прислал needs_you_count, заморозка сильнее
  };
  assert.deepEqual(needsItemsOf(frozen), []);
  assert.equal(waitingCountAll(frozen), 0);
  assert.deepEqual(blockedCards([frozen]), []);
  assert.deepEqual(blockedCards([frozen], { includeSystem: true }), []);
  assert.deepEqual(systemPauses([frozen]), []);
  assert.deepEqual(projectModel(frozen).waiting.filter((w) => w.kind === 'blocked'), []);
  const sum = inboxSummary({
    questions: [], decisions: [], approvals: [],
    blocked: blockedCards([frozen]),
    counts: { questions: 0, decisions: 0, approvals: 0, steps: 0, blocked: 0 },
  });
  assert.equal(sum.total, 0);
  assert.equal(sum.blocked, 0);
});

test('архивная задача тоже заморожена', () => {
  const archived = {
    id: 't_arch', archived: true, tree: [TREE_BLOCKED], subtasks: [SUBTASK_BLOCKED],
    blocked_waiting: [{ id: 't_card', card_id: 't_card', kind: 'action', done_button: true }],
  };
  assert.deepEqual(needsItemsOf(archived), []);
  assert.equal(waitingCountAll(archived), 0);
  assert.deepEqual(blockedCards([archived]), []);
});

test('K2: blocked-подзадача-сирота видна в списке и «Сделано» без дерева', () => {
  const working = {
    id: 't_root', status: 'done',
    tree: [{ id: 't_root', status: 'done' }],
    subtasks: [SUBTASK_BLOCKED],
    blocked_waiting: [{ id: 't_sub', card_id: 't_sub', kind: 'action',
      title: '1.5 Копия вне C:', instruction: 'ждёт вашего ответа', who: 'owner',
      done_button: true }],
    needs_you_count: { questions: 0, decisions: 0, approvals: 0, steps: 0, blocked: 1, total: 1 },
  };
  const items = needsItemsOf(working);
  assert.equal(items.length, 1);
  assert.equal(items[0].kind, 'action');
  assert.equal(items[0].card_id, 't_sub');
  assert.equal(items[0].done_button, true);
  assert.equal(waitingCountAll(working), 1);
  assert.deepEqual(blockedCards([working]).map((c) => c.task_id), ['t_sub']);
  assert.ok(projectModel(working).waiting.some((w) => w.card_id === 't_sub'));
});

test('рабочая задача: дерево и подзадачи по-прежнему ждут человека', () => {
  const working = { id: 't_w', status: 'working', tree: [TREE_BLOCKED],
    subtasks: [SUBTASK_BLOCKED],
    blocked_waiting: [{ id: 't_sub', card_id: 't_sub', kind: 'action',
      title: '1.5 Копия вне C:', done_button: true }] };
  assert.equal(needsItemsOf(working).length, 2, 'действие из дерева и из blocked_waiting');
  assert.deepEqual(blockedCards([working]).map((c) => c.task_id), ['t_card', 't_sub']);
  assert.ok(projectModel(working).waiting.some((w) => w.card_id === 't_sub'));
});
