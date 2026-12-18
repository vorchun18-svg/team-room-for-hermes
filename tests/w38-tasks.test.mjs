/**
 * w38-tasks.test.mjs — волна 38 (Д115, Д110, Д106, Д100): подзадачи на доске,
 * в списке и в карточке родителя.
 *
 *   • рабочая подзадача — полноценная карточка: видна и открывается с доски;
 *   • значок «подзадача N из M», служебные карточки скрыты всегда;
 *   • фильтр «С подзадачами / Только родительские»;
 *   • бейдж «Ждёт вас: N» и причина «В работе» (`stage_reason`);
 *   • у родителя — список подзадач (исполнитель, результат, блокировка,
 *     переход), ссылка «Проект целиком», крошка «Часть проекта: <родитель>».
 *
 *   node --test tests/w38-tasks.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert/strict';

import { installMiniDom, resetMiniDom, DOC, byData, byClass, textOf } from './mini-dom.mjs';
installMiniDom();

const {
  normalizeTask, normalizeTasks, boardColumns, boardSummary,
} = await import('../web/js/views/tasks-model.js');
const { renderBoard, renderList } = await import('../web/js/views/tasks-board.js');
const { filterTasksByKids, subtaskBadge, waitingText } = await import('../web/js/views/w38-model.js');
const { buildProjectBlock, buildParentNote } = await import('../web/js/views/proposal-card.js');
const { h } = await import('../web/js/util.js');

const NOW = new Date(2026, 11, 17, 12, 0, 0).getTime();
const NOW_S = Math.floor(NOW / 1000);

const raw = (over = {}) => Object.assign({
  id: 't_root', title: 'Проект', column: 'working', assignee: 'team-director',
  steps_done: 1, steps_total: 5, waiting_you: 4, waiting_count: 4,
  needs_you: { count: 4, blocking: true }, kind: 'root',
  children_count: 2, children_done: 1, children_blocked: 1,
  stage_reason: 'в работе 1 из 2 подзадач; ждёт вашего ответа: 1',
  updated_at: NOW_S - 300,
}, over);

const TASKS = normalizeTasks([
  raw(),
  raw({ id: 't_sub1', title: 'Рецепт кофе', parent_id: 't_root', kind: 'subtask',
    subtask_index: 1, subtask_total: 2, children_count: 0,
    stage_reason: 'работа идёт', column: 'working' }),
  raw({ id: 't_sub2', title: 'Упаковка', parent_id: 't_root', kind: 'subtask',
    subtask_index: 2, subtask_total: 2, children_count: 0,
    stage_reason: 'ждёт вашего ответа: 1', column: 'review', waiting_count: 1, waiting_you: 1 }),
  raw({ id: 't_service', title: 'Обновление свода', parent_id: 't_root', kind: 'service',
    children_count: 0, column: 'working', waiting_count: 0, waiting_you: 0 }),
]);

test('normalizeTask хранит поля подзадач, причину и бейдж', () => {
  const t = normalizeTask(raw());
  assert.equal(t.kind, 'root');
  assert.equal(t.children_done, 1);
  assert.equal(t.children_blocked, 1);
  assert.equal(t.stage_reason, 'в работе 1 из 2 подзадач; ждёт вашего ответа: 1');
  assert.equal(waitingText(t.waiting_count), 'Вопросы и одобрения: 4');
  const sub = normalizeTask({ id: 's', parent_id: 'r', stage: 'working' });
  assert.equal(sub.kind, 'subtask');
  assert.equal(sub.parent_id, 'r');
});

test('служебные карточки скрыты всегда; фильтр «только родительские» прячет подзадачи', () => {
  const all = filterTasksByKids(TASKS, 'all');
  assert.deepEqual(all.map((t) => t.id), ['t_root', 't_sub1', 't_sub2']);
  const roots = filterTasksByKids(TASKS, 'roots');
  assert.deepEqual(roots.map((t) => t.id), ['t_root']);
  assert.deepEqual(boardColumns(TASKS, { kidsFilter: 'roots' }).flatMap((c) => c.items.map((t) => t.id)), ['t_root']);
  assert.equal(boardSummary(TASKS).total, 3, 'служебная не считается задачей доски');
});

test('доска: подзадачи видны, открываются с доски и помечены «подзадача N из M»', () => {
  resetMiniDom();
  const opened = [];
  const board = renderBoard(TASKS, { roomId: 'cafe', nowMs: NOW, onCreate() {}, onOpen: (t) => opened.push(t.id) });
  const text = textOf(board);
  assert.match(text, /подзадача 1 из 2/);
  assert.match(text, /подзадача 2 из 2/);
  assert.doesNotMatch(text, /Обновление свода/);
  const subCard = byData(board, 'data-task', 't_sub1')[0];
  assert.ok(subCard, 'карточка подзадачи есть на доске');
  assert.equal(byClass(subCard, 'w38-kid').length, 1);
  subCard.dispatch('click', { preventDefault() {}, stopPropagation() {} });
  assert.deepEqual(opened, ['t_sub1'], 'клик по подзадаче открывает её');
  // Причина «В работе» видна на карточке.
  const rootCard = byData(board, 'data-task', 't_root')[0];
  assert.match(textOf(byClass(rootCard, 'tasks-card__reason')[0]), /в работе 1 из 2 подзадач/);
  // Ссылка «Проект целиком» у родителя.
  const projLink = byClass(rootCard, 'tasks-card__proj-link')[0];
  assert.equal(projLink.getAttribute('href'), '#/room/cafe/project/t_root');
  // Прогресс подзадач на карточке родителя.
  assert.match(textOf(rootCard), /1\/2/);
});

test('доска: фильтр «только родительские» оставляет родителя', () => {
  resetMiniDom();
  const board = renderBoard(TASKS, { roomId: 'cafe', nowMs: NOW, kidsFilter: 'roots', onCreate() {} });
  assert.ok(byData(board, 'data-task', 't_root')[0]);
  assert.equal(byData(board, 'data-task', 't_sub1').length, 0);
  assert.equal(byData(board, 'data-task', 't_sub2').length, 0);
  assert.doesNotMatch(textOf(board), /подзадача 1 из 2/);
});

test('доска: бейдж «Вопросы и одобрения: N» на карточке (видимый текст)', () => {
  resetMiniDom();
  const board = renderBoard(TASKS, { roomId: 'cafe', nowMs: NOW, onCreate() {} });
  const rootCard = byData(board, 'data-task', 't_root')[0];
  assert.match(textOf(rootCard), /Вопросы и одобрения: 4/);
  const badge = byClass(rootCard, 'tasks-card__badge')[0];
  assert.equal(badge.getAttribute('data-wait-badge'), '4');
});

test('список: подзадачи на месте, «Вопросы и одобрения: N» и причина статуса', () => {
  resetMiniDom();
  const list = renderList(TASKS, { roomId: 'cafe', nowMs: NOW, onCreate() {} });
  assert.equal(byData(list, 'data-task').length, 3);
  const subRow = byData(list, 'data-task', 't_sub2')[0];
  assert.match(textOf(subRow), /подзадача 2 из 2/);
  assert.equal(subRow.getAttribute('data-kind'), 'subtask');
  const subRow1 = byData(list, 'data-task', 't_sub1')[0];
  assert.match(textOf(subRow1), /Вопросы и одобрения: 4/);
  const rootRow = byData(list, 'data-task', 't_root')[0];
  assert.match(textOf(rootRow), /в работе 1 из 2 подзадач/);
  assert.equal(byClass(rootRow, 'btn').some((a) => a.getAttribute('href') === '#/room/cafe/project/t_root'), true);
});

test('карточка родителя: подзадачи с исполнителем, результатом, блокировкой и переходом', () => {
  resetMiniDom();
  const detailSubtasks = [
    { id: 't_b38a0002', title: 'Рецепт', assignee: 'team-analyst', status: 'done', stage: 'done', result_short: 'Утверждён', deps: [] },
    { id: 't_b38a0003', title: 'Упаковка', assignee: 'team-ops', status: 'blocked', stage: 'blocked',
      blocked: { kind: 'needs_input', reason: 'нужно «Да»', who_unblocks: 'owner' }, deps: [] },
  ];
  const block = buildProjectBlock({ project: { children: [] }, subtasks: detailSubtasks,
    roomId: 'cafe', requestId: 't_b38a0001' });
  assert.ok(block);
  assert.equal(block.getAttribute('data-project-children'), '2');
  const text = textOf(block);
  assert.match(text, /собрано 1 из 2/);
  assert.match(text, /Руководитель: разбил на 2 подзадач, собрано 1/);
  assert.match(text, /Руководитель|Упаковка/);
  assert.match(text, /стоит: нужно «Да»/);
  assert.match(text, /Анна|операции/);
  const links = byClass(block, 'proposal-project__link');
  assert.deepEqual(links.map((a) => a.getAttribute('href')),
    ['#/room/cafe/request/t_b38a0002', '#/room/cafe/request/t_b38a0003']);
  const all = byClass(block, 'proposal-project__all')[0];
  assert.equal(all.getAttribute('href'), '#/room/cafe/project/t_b38a0001');
});

test('крошка подзадачи: «Часть проекта: <название родителя>» со ссылкой', () => {
  resetMiniDom();
  const note = buildParentNote({ parent_id: 't_b38a0001', parentTitle: 'Запуск холодного кофе', roomId: 'cafe' });
  assert.ok(note);
  assert.match(textOf(note), /Часть проекта: Запуск холодного кофе/);
  const link = byClass(note, 'proposal-parent__link')[0];
  assert.equal(link.getAttribute('href'), '#/room/cafe/request/t_b38a0001');
});
