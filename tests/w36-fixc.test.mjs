/**
 * w36-fixc.test.mjs — доводка клиента волны 36 по отчёту критика.
 *
 * Проверяем на нейтральных фикстурах (кофейня / химчистка / перевозки):
 *   * K1 `kind`: «ask» — вопрос человеку, «note» — просто сообщение руководителя;
 *     нет kind (старый сервер) — считаем ask; заметки не попадают в правую
 *     колонку «Нужно ваше решение» (P2-8);
 *   * машинный JSON в тексте вопроса (тройные кавычки или `{ "…`) обрезается
 *     до метки — защита от старого сервера (P1-2, клиент);
 *   * состояние `received` честно говорит «Получено, ответа пока нет», без
 *     «ответ N дн назад» и без чужого «Итога руководителя» (P2-1);
 *   * бейдж изменений ТЗ считает виды раздельно, нули не показывает (P2-7);
 *   * незнакомый вид изменения (`moved`) пропускается без ошибки, версия в
 *     заголовке и остальные пункты рисуются.
 *
 * DOM — tests/mini-dom.mjs; сети и моделей нет.
 */

import test from 'node:test';
import assert from 'node:assert/strict';

import { installMiniDom, resetMiniDom, textOf } from './mini-dom.mjs';

installMiniDom();

const R = await import('../web/js/views/w36-reaction.js');
const S = await import('../web/js/views/w36-spec-changes.js');
const { buildSpecPanel } = await import('../web/js/views/task-spec.js');

const tick = (ms = 60) => new Promise((r) => setTimeout(r, ms));

const ASK = { text: 'Забирать химчистку по адресу А или Б?', kind: 'ask' };
const NOTE = { text: 'Курьер кофейни приедет в 15:00.', kind: 'note' };

test('K1 kind: ask по умолчанию, note — отдельно, старый сервер считается ask', () => {
  const model = R.reactionModel({
    state: 'accounted', version: 4, at: 1796748236,
    questions: [ASK, NOTE, { text: 'Считать доставку за наш счёт?' }],
  });
  assert.ok(model);
  assert.equal(model.questions.length, 3, 'все пункты сохранены');
  assert.deepEqual(model.asks.map((q) => q.text),
    [ASK.text, 'Считать доставку за наш счёт?']);
  assert.deepEqual(model.asks.map((q) => q.kind), ['ask', 'ask']);
  assert.deepEqual(model.notes.map((q) => q.text), [NOTE.text]);
  assert.equal(model.notes[0].kind, 'note');
});

test('K1: машинный JSON в вопросе обрезается до метки (старый сервер)', () => {
  const dirty = 'Атлас пересверяет по ТЗ v2 — прежняя сверка устарела. '
    + '```json {"tz": {"title": "Платформа", "goal": "Единая платформа"}}';
  const clean = R.cleanQuestionText(dirty);
  assert.match(clean, /Атлас пересверяет/);
  assert.ok(!clean.includes('```'), 'тройные кавычки срезаны: ' + clean);
  assert.ok(!clean.includes('{'), 'фигурная скобка JSON срезана: ' + clean);

  // Фигурная скобка JSON без тройных кавычек — тоже граница текста.
  assert.equal(R.cleanQuestionText('Проверьте цену {"набор": 4} и всё'),
    'Проверьте цену');
  // Тройные двойные кавычки — тоже машинная метка.
  assert.equal(R.cleanQuestionText('Задание: """json {"a": 1}"""'),
    'Задание');
  // Обычный вопрос не меняется.
  assert.equal(R.cleanQuestionText('Когда приедет курьер?'),
    'Когда приедет курьер?');

  const model = R.reactionModel({ state: 'needs_you', at: 5, questions: [{ text: dirty }] });
  assert.ok(!model.asks[0].text.includes('{'));
  const card = R.reactionQuestionsCard({ thread: [{
    id: 'sf_cafe_json', at: 5, author_kind: 'mikhail',
    reaction: { state: 'needs_you', at: 5, questions: [{ text: dirty }] },
  }] });
  assert.ok(card);
  assert.ok(!textOf(card).includes('{'), 'в правой колонке нет JSON');
});

test('K1: note показывается под сообщением, но не в «Нужно ваше решение»', () => {
  resetMiniDom();
  const reaction = {
    state: 'accounted', version: 7, at: 1796748236,
    summary: 'Замечания по химчистке учтены в своде.',
    questions: [ASK, NOTE],
  };
  const detail = { thread: [{
    id: 'sf_laundry_1', at: 1796748000, author_kind: 'mikhail', reaction,
  }] };

  const card = R.reactionQuestionsCard(detail);
  assert.ok(card);
  const cardText = textOf(card);
  assert.match(cardText, /Забирать химчистку/);
  assert.ok(!cardText.includes(NOTE.text), 'заметка не попала в правую колонку');

  const block = R.reactionBlock(reaction);
  const blockText = textOf(block);
  assert.match(blockText, /Руководитель также сообщил/);
  assert.match(blockText, new RegExp(NOTE.text.replace(/[.?]/g, '\\$&')));
  assert.match(blockText, /Вопрос к вам/);
  assert.match(blockText, /Забирать химчистку/);
  const questionsBox = block.querySelector('.w36-reaction__questions');
  assert.ok(questionsBox);
  assert.ok(!textOf(questionsBox).includes(NOTE.text),
    'заметка не лежит в блоке вопросов');
  assert.ok(block.querySelector('.w36-reaction__notes'), 'у заметки свой спокойный блок');
});

test('K1 received: «Получено, ответа пока нет», без ложного времени и итога', () => {
  resetMiniDom();
  const reaction = {
    state: 'received', at: 1796748236,
    summary: 'Старый сервер ошибочно приложил чужой итог карточки.',
    questions: [{ text: 'Когда будет доставка?' }],
  };
  const text = textOf(R.reactionBlock(reaction));
  assert.match(text, /Получено, ответа пока нет/);
  assert.doesNotMatch(text, /ответ\s+\d+\s+дн/, 'нет «ответ N дн назад»: ' + text);
  assert.doesNotMatch(text, /Итог руководителя/, 'итога нет — заголовка нет');
  assert.ok(!text.includes('чужой итог карточки'), 'чужой итог не показан как ответ');
  assert.match(text, /получено/);

  // Без итога — то же честное поведение.
  const plain = textOf(R.reactionBlock({ state: 'received', at: 1796748236 }));
  assert.match(plain, /Получено, ответа пока нет/);
  assert.doesNotMatch(plain, /Итог руководителя/);
});

const CHANGED = {
  id: 'i1', kind: 'changed', title: 'Срок доставки',
  before: 'Срок доставки — 5 дней', after: 'Срок доставки — 6 дней',
  reason: '', anchor: { kind: 'spec', ref: 'i1', label: 'ТЗ, пункт 1' },
};
const ADDED = {
  id: 'i2', kind: 'added', title: 'Маркировка',
  before: '', after: 'Коробка с маркировкой заказа', reason: '',
  anchor: { kind: 'spec', ref: 'i2', label: 'ТЗ, пункт 2' },
};
const ADDED2 = {
  id: 'i3', kind: 'added', title: 'Адрес склада',
  before: '', after: 'Склад на улице В', reason: '',
  anchor: { kind: 'spec', ref: 'i3', label: 'ТЗ, пункт 3' },
};
const REMOVED = {
  id: 'old-i4', kind: 'removed', title: 'Старый склад',
  before: 'Склад на улице А', after: '', reason: '',
  anchor: { kind: 'spec', ref: 'old-i4', label: 'ТЗ, старый пункт 4' },
};

test('K2: бейдж считает виды раздельно и не показывает нули', () => {
  const changes = {
    from_version: 1, to_version: 2, unchanged_count: 2,
    items: [CHANGED, ADDED, ADDED2, REMOVED],
  };
  const model = S.changesModel({ spec: { changes } });
  assert.ok(model);
  assert.deepEqual(S.changeCounts(model), { changed: 1, added: 2, removed: 1 });
  assert.equal(S.changeCountLabel(model), 'изменено: 1, добавлено: 2, удалено: 1');

  resetMiniDom();
  const slot = globalThis.document.createElement('div');
  const box = S.fillSpecChanges(slot, changes);
  assert.ok(box);
  const text = textOf(box);
  assert.match(text, /изменено: 1, добавлено: 2, удалено: 1/);
  assert.equal(box.getAttribute('data-changed'), '1');
  assert.equal(box.getAttribute('data-added'), '2');
  assert.equal(box.getAttribute('data-removed'), '1');

  // Только добавленные: «изменено: 0» и «удалено: 0» не печатаются.
  const onlyAdded = S.fillSpecChanges(globalThis.document.createElement('div'),
    { items: [ADDED] });
  const onlyText = textOf(onlyAdded);
  assert.match(onlyText, /добавлено: 1/);
  assert.doesNotMatch(onlyText, /изменено:/);
  assert.doesNotMatch(onlyText, /удалено:/);
});

test('K2: незнакомый вид moved пропускается, рендер и версия не ломаются', () => {
  const moved = {
    id: 'm1', kind: 'moved', title: 'Перестановка пунктов',
    before: 'Второй пункт.', after: 'Второй пункт.', reason: '',
    anchor: { kind: 'spec', ref: 'm1', label: 'ТЗ, пункт 2' },
  };
  const changes = {
    from_version: 1, to_version: 2, unchanged_count: 1,
    items: [CHANGED, moved, ADDED],
  };
  const model = S.changesModel(changes);
  assert.ok(model);
  assert.equal(model.items.length, 2, 'moved не стал пунктом изменений');
  assert.deepEqual(model.items.map((it) => it.kind), ['changed', 'added']);
  assert.equal(S.approveLabel(changes), S.APPROVE_LABEL, 'кнопка согласования на месте');

  resetMiniDom();
  const slot = globalThis.document.createElement('div');
  let box = null;
  assert.doesNotThrow(() => { box = S.fillSpecChanges(slot, changes); });
  assert.ok(box);
  const text = textOf(box);
  assert.match(text, /Что изменилось в ТЗ \(версия 1 → 2\)/);
  assert.match(text, /изменено: 1, добавлено: 1/);
  assert.ok(!text.includes('Перестановка пунктов'), 'незнакомый пункт пропущен');
});

test('K2: пункт без kind считается изменённым (совместимость)', () => {
  const model = S.changesModel({
    items: [{ id: 'i9', title: 'Без вида', before: 'Было', after: 'Стало' }],
  });
  assert.ok(model);
  assert.equal(model.items.length, 1);
  assert.equal(model.items[0].kind, 'changed');
  assert.equal(S.changeCountLabel(model), 'изменено: 1');
});

test('K2: живой блок ТЗ с moved рисуется без ошибки, версия в заголовке на месте', async () => {
  resetMiniDom();
  const moved = {
    id: 'm1', kind: 'moved', title: 'Перестановка пунктов',
    before: 'Второй пункт.', after: 'Второй пункт.', reason: '',
  };
  const changes = {
    from_version: 1, to_version: 2, unchanged_count: 1,
    items: [CHANGED, moved, ADDED],
  };
  const spec = {
    state: 'discussing', version: 2, title: 'ТЗ: доставка кофейни',
    goal: 'Свести заказы кафе и химчистки за неделю',
    results: ['Список заказов', 'Смета доставки'],
    items: [
      { id: 'i1', text: 'Срок доставки — 6 дней', status: 'open' },
      { id: 'i2', text: 'Коробка с маркировкой заказа', status: 'open' },
    ],
    open_items: [], can_approve: true, block_reason: '',
    final_check: { state: 'none', items: [] }, history: [],
    changes,
  };
  const api = { get: async () => ({ spec }), post: async () => ({}) };
  const panel = buildSpecPanel({
    detail: { id: 't_freight_moved', spec },
    requestId: 't_freight_moved', api, toast: () => {},
  });
  assert.ok(panel);
  await tick();
  const block = panel.top.querySelector('.w36-changes');
  assert.ok(block, 'блок изменений собран');
  const text = textOf(block);
  assert.match(text, /Что изменилось в ТЗ \(версия 1 → 2\)/);
  assert.match(text, /изменено: 1, добавлено: 1/);
  assert.ok(!text.includes('Перестановка пунктов'));
  assert.ok(panel.top.querySelectorAll('.w36-diff__del').length > 0, 'зачёркивание на месте');
  assert.ok(panel.top.querySelectorAll('.w36-diff__ins').length > 0, 'подчёркивание на месте');
});
