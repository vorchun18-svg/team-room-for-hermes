/**
 * w38-model.test.mjs — волна 38 (P3): чистые правила контрактов K1–K7.
 *
 * Проверяет без браузера:
 *   • «Ждёт вас: N» и приоритет источников числа;
 *   • причину статуса «В работе» (`stage_reason`);
 *   • подзадачи: значок «подзадача N из M», фильтр служебных/родительских,
 *     сводку, долю готовности, «Руководитель: разбил на N подзадач, собрано M»;
 *   • вопросы K3: сортировку (блокирующие первыми), автозакрытые,
 *     «похоже, ответ уже дан — закрыть?», привязки;
 *   • K5: плашки лимитов и действий владельцу (включая разбор дерева);
 *   • K4: прерванную работу; K7: исполнение.
 *
 *   node --test tests/w38-model.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert/strict';

import {
  waitingCount, waitingCountAll, waitingText, stageText, stageReasonOf,
  subtaskBadge, filterTasksByKids, subtaskSummary, projectPercent, leadSummary,
  isProjectRoot, questionsModel, closedAutoLine, needsItemsOf, limitExplain,
  executionModel, interruptedOf, projectModel, newQuestionIds,
} from '../web/js/views/w38-model.js';

const DETAIL = {
  id: 't_b38a0001', room: 'cafe', title: 'Запуск холодного кофе',
  board_column: 'working', stage_reason: 'в работе 1 из 5 подзадач; ждёт вашего ответа: 1',
  kind: 'root', assignee: 'team-director',
  subtasks_summary: { total: 5, done: 1, working: 1, blocked: 2, new: 1 },
  subtasks: [
    { id: 't_b38a0002', title: 'Рецепт', assignee: 'team-analyst', status: 'done', stage: 'done', result_short: 'Утверждён', commit: 'a1b2c3d', deps: [] },
    { id: 't_b38a0003', title: 'Упаковка', assignee: 'team-ops', status: 'blocked', stage: 'blocked', blocked: { kind: 'needs_input', reason: 'нужно «Да» в UAC', who_unblocks: 'owner' }, deps: ['t_b38a0002'] },
    { id: 't_b38a0004', title: 'Себестоимость', assignee: 'team-cfo', status: 'working', stage: 'working', deps: [] },
    { id: 't_b38a0005', title: 'Лимиты', assignee: 'team-tester', status: 'blocked', stage: 'blocked', blocked: { kind: 'limit', reason: 'HTTP 402', who_unblocks: 'owner' }, deps: [] },
    { id: 't_b38a0006', title: 'Итог', assignee: 'team-director', status: 'new', stage: 'new', deps: [] },
  ],
  lead_summary: { split: 5, collected: 1 },
  questions_open: [
    { id: 'q1', text: 'Неблокирующий', blocking: false, options: [{ id: 'o1', label: 'Да', recommended: true }] },
    { id: 'q2', text: 'Блокирующий', blocking: true, why: 'Нужно для ленты', recommendation: 'Касса',
      options: [{ id: 'o2', label: 'Касса', recommended: true }, { id: 'o3', label: 'QR' }],
      linked: [{ agent: 'team-analyst', card_id: 't_b38a0002' }], asks_count: 2,
      suggest_close: { message_id: 'm_42', excerpt: 'берём кассу' } },
  ],
  questions_closed_auto: [
    { id: 'qo', text: 'Старый вопрос', reason: 'ответ уже дан', closed_by: { message_id: 'm_40', at: 1796001000, excerpt: 'не ставим' } },
  ],
  questions_summary: { open: 2, blocking: 1, auto_closed: 1, linked_duplicates: 2 },
  needs_you_items: [
    { id: 'lim1', kind: 'limit', title: 'Тестер остановлен: кончился лимит провайдера OpenRouter', profile: 'team-tester', provider: 'OpenRouter', model: 'openai/gpt-4.1-mini', card_id: 't_b38a0005', change_model: true },
    { id: 'act1', kind: 'action', title: 'Подтвердить UAC', instruction: 'Нажмите «Да»', who: 'owner', card_id: 't_b38a0003', done_button: true },
  ],
  execution: { total: 5, done: 1, working: 1, blocked: 2, items: [
    { id: 't_b38a0002', title: 'Рецепт', assignee: 'team-analyst', status: 'done', result_short: 'Утверждён', commit: 'a1b2c3d' },
  ] },
};

test('«Ждёт вас: N»: одно число из любого вида ответа', () => {
  assert.equal(waitingCount({ waiting_you: 4 }), 4);
  assert.equal(waitingCount({ waiting_count: 3 }), 3);
  assert.equal(waitingCount({ needs_you_count: { total: 5 } }), 5);
  assert.equal(waitingCount({ needs_you_count: { questions: 2, actions: 1, limits: 1 } }), 4);
  assert.equal(waitingCount({ needs_you_items: [{}, {}] }), 2);
  assert.equal(waitingCount({ open_questions: [{}] }), 1);
  assert.equal(waitingCount({ waiting_you: true, waiting_count: 2 }), 2);
  assert.equal(waitingText(4), 'Вопросы и одобрения: 4');
  assert.equal(waitingText(0), '');
  assert.equal(waitingCountAll(DETAIL), 4);
});

test('статус и причина «В работе» (K1)', () => {
  assert.equal(stageText({ board_column: 'working' }), 'В работе');
  assert.equal(stageText({ status: 'done' }), 'На проверке');
  assert.equal(stageReasonOf(DETAIL), 'в работе 1 из 5 подзадач; ждёт вашего ответа: 1');
  assert.equal(stageReasonOf({}), '');
});

test('подзадачи: сводка, доля, «разбил на N подзадач, собрано M» (K2/K7)', () => {
  const sum = subtaskSummary(DETAIL);
  assert.deepEqual(sum.counts, { total: 5, done: 1, working: 1, blocked: 2, new: 1 });
  assert.equal(projectPercent(DETAIL), 20);
  assert.deepEqual(leadSummary(DETAIL), { split: 5, collected: 1,
    text: 'Руководитель: разбил на 5 подзадач, собрано 1' });
  assert.equal(isProjectRoot(DETAIL), true);
  assert.equal(isProjectRoot({ id: 't_sub', parent_id: 't_b38a0001', kind: 'subtask' }), false);
});

test('значок «подзадача N из M» и фильтр доски (служебные скрыты всегда)', () => {
  const sub = { id: 't_b38a0003', parent_id: 't_b38a0001', kind: 'subtask', subtask_index: 2, subtask_total: 5 };
  assert.deepEqual(subtaskBadge(sub, []), { index: 2, total: 5, text: 'подзадача 2 из 5' });
  // Без серверных полей — по соседям с тем же родителем.
  const siblings = [
    { id: 't_a', parent_id: 'r', kind: 'subtask' },
    { id: 't_b', parent_id: 'r', kind: 'subtask' },
    { id: 'r', children_count: 2, kind: 'root' },
  ];
  assert.deepEqual(subtaskBadge(siblings[1], siblings), { index: 2, total: 2, text: 'подзадача 2 из 2' });
  assert.equal(subtaskBadge({ id: 'r', kind: 'root' }, siblings), null);

  const tasks = [
    { id: 'r', kind: 'root' },
    { id: 's1', kind: 'subtask', parent_id: 'r' },
    { id: 's2', kind: 'service', parent_id: 'r' },
  ];
  assert.deepEqual(filterTasksByKids(tasks, 'all').map((t) => t.id), ['r', 's1']);
  assert.deepEqual(filterTasksByKids(tasks, 'roots').map((t) => t.id), ['r']);
});

test('вопросы K3: блокирующие первыми, автозакрытые, подсказка закрыть', () => {
  const m = questionsModel(DETAIL);
  assert.deepEqual(m.open.map((q) => q.id), ['q2', 'q1']);
  assert.equal(m.open[0].recommendation, 'Касса');
  assert.equal(m.open[0].asks_count, 2);
  assert.equal(m.open[0].linked[0].agent, 'team-analyst');
  assert.equal(m.open[0].suggest_close.message_id, 'm_42');
  assert.equal(m.closedAuto.length, 1);
  assert.match(closedAutoLine(m.closedAuto[0]), /закрыт ответом от \d\d\.\d\d\.\d{4}/);
  assert.equal(m.summary.open, 2);
  assert.equal(m.summary.auto_closed, 1);
  assert.equal(m.summary.blocking, 1);
  assert.equal(m.hasNew, true);
  // старый ответ без questions_open читается из open_questions
  const legacy = questionsModel({ open_questions: [{ id: 'x', text: 'Старый', answered: false }] });
  assert.equal(legacy.open.length, 1);
  assert.equal(legacy.open[0].why, '');
});

test('что ждёт вас K5: лимит и действие, сбор из дерева', () => {
  const items = needsItemsOf(DETAIL);
  assert.equal(items.length, 2);
  assert.equal(items[0].kind, 'limit');
  assert.equal(items[0].change_model, true);
  assert.match(items[0].title, /остановлен: кончился лимит провайдера OpenRouter/);
  assert.match(limitExplain(items[0]), /кончился лимит/);
  assert.equal(items[1].kind, 'action');
  assert.equal(items[1].title, 'Подтвердить UAC');
  assert.equal(items[1].done_button, true);
  // старые данные: дерево работ без needs_you_items
  const derived = needsItemsOf({ tree: [
    { id: 't_1', title: 'Установка', status: 'blocked', assignee: 'team-ops', needs_human: true, block_reason: 'окно UAC' },
    { id: 't_2', title: 'Тест', status: 'blocked', assignee: 'team-tester', error: 'HTTP 402: Prompt tokens limit exceeded' },
  ] });
  assert.equal(derived.length, 2);
  assert.ok(derived.some((x) => x.kind === 'limit' && x.card_id === 't_2'));
  assert.ok(derived.some((x) => x.kind === 'action' && x.card_id === 't_1'));
});

test('исполнение K7, прерванная работа K4, новые вопросы для уведомления', () => {
  const ex = executionModel(DETAIL.execution);
  assert.equal(ex.total, 5);
  assert.equal(ex.done, 1);
  assert.equal(ex.blocked, 2);
  assert.equal(ex.items[0].commit, 'a1b2c3d');
  const inter = interruptedOf({ count: 1, items: [{ root_id: 'r', title: 'Проект', cards: [{ id: 't_1' }] }] }, 'r');
  assert.equal(inter.has, true);
  assert.equal(inter.count, 1);
  assert.equal(interruptedOf({ count: 0, items: [] }, 'r').has, false);

  const fresh = newQuestionIds(['q1'], [{ id: 'q1' }, { id: 'q2' }]);
  assert.deepEqual(fresh.fresh.map((q) => q.id), ['q2']);
  assert.equal(fresh.ids.size, 2);
  const model = projectModel(DETAIL);
  assert.equal(model.stageLabel, 'В работе');
  assert.equal(model.rows.length, 5);
  assert.ok(model.waiting.some((w) => w.kind === 'question'));
  assert.ok(model.waiting.some((w) => w.kind === 'limit'));
  assert.ok(model.waiting.some((w) => w.kind === 'action'));
  assert.ok(model.waiting.length >= 4);
});

test('форма настоящего сервера P1: blocked_waiting + limits, lead_summary строкой', () => {
  const real = {
    id: 't_1', board_column: 'working', stage_reason: 'ждёт вашего ответа: 2', waiting_you: 2,
    needs_you_count: { questions: 0, decisions: 0, approvals: 0, steps: 0, blocked: 2, total: 2 },
    blocked_waiting: [
      { id: 't_2', title: 'E-1 Окружение ПК: UAC', assignee: 'coder', kind: 'action',
        card_id: 't_2', instruction: 'Нужно окно UAC и перезагрузка', who: 'owner', done_button: true },
    ],
    limits: [
      { id: 'limit:t_3', kind: 'limit', card_id: 't_3', title: 'tester остановлен: кончился лимит провайдера OpenRouter',
        text: 'Смените модель участника', instruction: 'Смените модель участника', profile: 'tester',
        model: 'anthropic/claude-haiku-5.5', provider: 'OpenRouter', change_model: true },
    ],
    subtasks: [], subtasks_summary: { total: 0, done: 0, working: 0, blocked: 0, new: 0 },
    lead_summary: 'Руководитель: подзадач нет',
    execution: { total: 0, done: 0, working: 0, blocked: 0, items: [] },
    questions_open: [], questions_closed_auto: [],
    questions_summary: { open: 0, blocking: 0, auto_closed: 0, linked_duplicates: 0 },
  };
  const items = needsItemsOf(real);
  assert.equal(items.length, 2, 'оба списка сервера прочитаны');
  assert.ok(items.some((x) => x.kind === 'action' && x.title === 'E-1 Окружение ПК: UAC' && x.done_button));
  assert.ok(items.some((x) => x.kind === 'limit' && x.provider === 'OpenRouter' && x.change_model));
  assert.equal(waitingCountAll(real), 2);
  assert.equal(leadSummary(real).text, '', '«подзадач нет» не шумит на простой задаче');
  const withSubs = Object.assign({}, real, {
    subtasks: [{ id: 's', status: 'done', stage: 'done' }],
    subtasks_summary: { total: 1, done: 1, working: 0, blocked: 0, new: 0 },
    lead_summary: 'Руководитель: разбил на 1 подзадач, собрано 1',
  });
  assert.equal(leadSummary(withSubs).text, 'Руководитель: разбил на 1 подзадач, собрано 1');
  // K4: сервер считает count по карточкам; для задачи — только её карточки.
  const inter = interruptedOf({ count: 3, items: [
    { root_id: 'r1', title: 'A', cards: [{ id: 'c1' }, { id: 'c2' }] },
    { root_id: 'r2', title: 'B', cards: [{ id: 'c3' }] },
  ] }, 'r1');
  assert.equal(inter.count, 2, 'на странице задачи — её две карточки');
  assert.equal(interruptedOf({ count: 3, items: [{ root_id: 'r1', cards: [{ id: 'c1' }, { id: 'c2' }] },
    { root_id: 'r2', cards: [{ id: 'c3' }] }] }).count, 3, 'на доске комнаты — серверное число');
});
