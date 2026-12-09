/**
 * w36-p3-reaction.test.mjs — K1 волны 36 (Д91): видимая реакция руководителя.
 *
 * Проверяем на нейтральных фикстурах (кофейня/химчистка/перевозки):
 *   * под сообщением — цепочка «получено → читает → учтено в версии N»;
 *   * итог руководителя, сохранённые файлы/навыки и вопросы — только из данных;
 *   * нет реакции или state:"none" — слот пустой, обычная доставка не тронута;
 *   * вопросы попадают в блок «Нужно ваше решение» правой колонки;
 *   * «видено» хранится в localStorage по last_reaction_at, точка на вкладке
 *     гаснет, когда цепочка отрисована.
 *
 * DOM — tests/mini-dom.mjs; сети и моделей нет.
 */

import test from 'node:test';
import assert from 'node:assert/strict';

import { installMiniDom, resetMiniDom, textOf } from './mini-dom.mjs';

installMiniDom();

const M = await import('../web/js/views/w36-reaction.js');

const ITEM = {
  id: 'sf_2',
  at: 1796748033,
  author: 'mikhail',
  author_kind: 'mikhail',
  text: 'Замечания по доставке кофейни',
  reaction: {
    state: 'accounted',
    version: 30,
    card_id: 't_cafe_read_1',
    at: 1796748236,
    summary: 'Прочитал замечания по доставке и принял их как основу новой версии.',
    questions: [{ text: 'стоимость доставки партии — 50 или 55 R$' }],
    artifacts: [{ path: 'skill:delivery-check', label: 'навык delivery-check' }],
  },
};

test('K1: модель реакции — шаги, версия, итог, вопросы, файлы', () => {
  const model = M.reactionModel(ITEM.reaction);
  assert.ok(model, 'реакция разобрана');
  assert.equal(model.state, 'accounted');
  assert.equal(model.version, 30);
  assert.deepEqual(model.steps.map((s) => s.label),
    ['получено', 'читает', 'учтено в версии 30']);
  assert.match(model.summary, /Прочитал замечания/);
  assert.equal(model.questions.length, 1);
  assert.match(model.questions[0].text, /50 или 55 R\$/);
  assert.equal(model.artifacts[0].label, 'навык delivery-check');
});

test('K1: нет реакции / state none — ничего не выдумываем', () => {
  assert.equal(M.reactionModel(null), null);
  assert.equal(M.reactionModel({}), null);
  assert.equal(M.reactionModel({ state: 'none' }), null);
  assert.equal(M.reactionModel({ state: 'что-то' }), null);
  resetMiniDom();
  const slot = globalThis.document.createElement('div');
  assert.equal(M.fillReactionSlot(slot, { id: 'x', reaction: { state: 'none' } }), null);
  assert.equal(textOf(slot), '', 'слот пустой — обычная доставка остаётся как была');
});

test('K1: цепочка, итог, вопрос и сохранённый навык видны под сообщением', () => {
  resetMiniDom();
  const node = M.reactionBlock(ITEM.reaction);
  assert.ok(node);
  const text = textOf(node);
  assert.match(text, /получено/);
  assert.match(text, /читает/);
  assert.match(text, /учтено в версии 30/);
  assert.match(text, /Итог руководителя/);
  assert.match(text, /Прочитал замечания по доставке/);
  assert.match(text, /Вопрос к вам/);
  assert.match(text, /50 или 55 R\$/);
  assert.match(text, /Сохранено/);
  assert.match(text, /навык delivery-check/);
  assert.equal(node.getAttribute('data-w36-state'), 'accounted');
  assert.ok(node.querySelector('[data-step="accounted"]'));
});

test('K1: состояния reading и needs_you показывают свой шаг', () => {
  const reading = M.reactionModel({ state: 'reading', at: 10 });
  assert.equal(reading.steps[1].mark, 'current');
  const needs = M.reactionModel({ state: 'needs_you', at: 10, questions: [{ text: 'какой маршрут?' }] });
  assert.equal(needs.steps[2].key, 'needs_you');
  assert.equal(needs.steps[2].mark, 'current');
  assert.match(textOf(M.reactionBlock({ state: 'needs_you', at: 10,
    questions: [{ text: 'какой маршрут?' }] })), /нужен ваш ответ/);
});

test('K1: «видено» по last_reaction_at — точка гаснет, когда диалог раскрыт', () => {
  resetMiniDom();
  M.resetReactionStore();
  const room = 'cafe-w36-seen';
  const rid = 't_cafe_seen';
  const detail = { last_reaction_at: 1796748236 };
  assert.equal(M.noteReactionDetail(room, rid, detail), true);
  assert.equal(M.reactionUnread(room, rid), true, 'новый ответ ещё не видели');

  // Отрисовка цепочки сама по себе не отмечает «прочитано»: свёрнутый диалог
  // держит ленту в DOM, но человек её не видит.
  const slot = globalThis.document.createElement('div');
  const node = M.fillReactionSlot(slot, ITEM, { roomId: room, rid });
  assert.ok(node);
  assert.equal(M.reactionUnread(room, rid), true);

  // Свёрнутый блок — отметки нет; раскрытый — ответ увиден и точка гаснет.
  assert.equal(M.markReactionSeenIfOpen(room, rid, detail, false), false);
  assert.equal(M.reactionUnread(room, rid), true);
  assert.equal(M.markReactionSeenIfOpen(room, rid, detail, true), true);
  assert.equal(M.reactionUnread(room, rid), false);
  assert.equal(M.markReactionSeen(room, rid, 1796748236), false, 'повторная отметка не нужна');
});

test('K1: блок «Нужно ваше решение» — вопросы из реакции, без своих полей', () => {
  resetMiniDom();
  const detail = {
    id: 't_laundry_1',
    thread: [{
      id: 'sf_laundry_1', at: 1796748033, author_kind: 'mikhail',
      reaction: { state: 'needs_you', at: 1796748236,
        questions: [{ text: 'забирать химчистку по адресу А или Б?' },
          { text: 'считать доставку за наш счёт?' }] },
    }, {
      id: 'agent_1', at: 1796748034, author: 'team-ops', author_kind: 'agent', reaction: { state: 'none' },
    }],
  };
  const card = M.reactionQuestionsCard(detail);
  assert.ok(card);
  const text = textOf(card);
  assert.match(text, /Нужно ваше решение/);
  assert.match(text, /забирать химчистку по адресу А или Б\?/);
  assert.match(text, /считать доставку за наш счёт\?/);
  assert.equal(card.querySelectorAll('textarea').length, 0);
  assert.equal(card.querySelectorAll('input').length, 0);
  assert.equal(M.reactionQuestionsCard({ thread: [] }), null);
});

test('K1: вопросы собираются только у сообщений человека, новые — первыми', () => {
  const detail = {
    thread: [
      { id: 'a', at: 1, author: 'team-ops', author_kind: 'agent', reaction: { state: 'needs_you', questions: [{ text: 'не мой' }] } },
      { id: 'b', at: 2, author_kind: 'mikhail', reaction: { state: 'needs_you', questions: [{ text: 'вопрос 1' }] } },
      { id: 'c', at: 3, author_kind: 'mikhail', reaction: { state: 'accounted', questions: [{ text: 'вопрос 2' }, { text: 'Вопрос 2' }] } },
    ],
  };
  const qs = M.reactionQuestions(detail);
  assert.deepEqual(qs.map((q) => q.text), ['вопрос 2', 'вопрос 1']);
  assert.deepEqual(qs.map((q) => q.messageId), ['c', 'b']);
});
