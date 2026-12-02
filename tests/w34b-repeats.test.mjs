/**
 * w34b-repeats.test.mjs — пакет B волны 34 (Д78, K2): «Скрыто повторов: N».
 *
 * Проверяем поведением, а не текстом кода: вкладка «От вас нужно» получает от
 * сервера `questions_repeat {hidden_count, items}` и рисует СВЁРНУТУЮ строку с
 * раскрытием; повторов нет — строки нет. Сами повторные вопросы в списке
 * «Ждут вашего решения» не появляются (сервер отдаёт их только в этом блоке).
 *
 * Запуск: node --test tests/w34b-repeats.test.mjs
 */

import test from 'node:test';
import assert from 'node:assert/strict';

import { installFakeDom, FakeElement } from './fake-dom.mjs';

installFakeDom();
globalThis.document.addEventListener = () => {};
globalThis.document.removeEventListener = () => {};
globalThis.document.hidden = false;
globalThis.window = {
  addEventListener() {},
  removeEventListener() {},
  innerHeight: 900,
  innerWidth: 1440,
};

if (typeof FakeElement.prototype.append !== 'function') {
  FakeElement.prototype.append = function append(...nodes) {
    for (const node of nodes.flat()) {
      if (node === null || node === undefined || node === false || node === true) continue;
      this.appendChild(node);
    }
    return this;
  };
}
FakeElement.prototype.focus = function focus() {};
FakeElement.prototype.scrollIntoView = function scrollIntoView() {};
FakeElement.prototype.closest = function closest() { return null; };
FakeElement.prototype.querySelector = function querySelector() { return null; };
FakeElement.prototype.querySelectorAll = function querySelectorAll() { return []; };
FakeElement.prototype.remove = function remove() {
  if (this.parentNode && Array.isArray(this.parentNode.childNodes)) {
    const idx = this.parentNode.childNodes.indexOf(this);
    if (idx !== -1) this.parentNode.childNodes.splice(idx, 1);
  }
  this.parentNode = null;
};

const { mount } = await import('../web/js/views/backlog.js');

const tick = (ms = 0) => new Promise((resolve) => setTimeout(resolve, ms));

function findAll(root, predicate, out = []) {
  for (const child of root.childNodes || []) {
    if (child.nodeType !== 1) continue;
    if (predicate(child)) out.push(child);
    findAll(child, predicate, out);
  }
  return out;
}

function textOf(node) {
  let text = String(node.textContent || '');
  for (const child of node.childNodes || []) {
    if (child.nodeType === 1) text += textOf(child);
  }
  return text;
}

function viewWith(extra) {
  return {
    items: [{ id: 't_cafe:q_1', kind: 'open_question', text: 'Сроки поставки зерна?',
      status: 'open', source_request: 't_cafe' }],
    counts: { open: 1 },
    ...extra,
  };
}

async function mountBacklog(data) {
  const el = document.createElement('div');
  const ctx = {
    route: { roomId: 'cafe' },
    room: { id: 'cafe' },
    api: {
      async get(path) {
        if (String(path).endsWith('/backlog')) return data;
        if (String(path).includes('/requests')) return { items: [] };
        return {};
      },
      async post() { return { ok: true }; },
    },
    toast() {},
    navigate() {},
  };
  const view = await mount(el, ctx);
  await tick(10);
  return { el, view };
}

test('повторы: строка «Скрыто повторов» свёрнута и раскрывает темы', async () => {
  const { el, view } = await mountBacklog(viewWith({
    questions_repeat: {
      hidden_count: 2,
      items: [
        { id: 'q_a', text: 'Срок годности партии (дни)', answered_ref: 'q_old', answered_at: 1795450094 },
        { id: 'q_b', text: 'Канал связи (бот / QR / вручную)', answered_ref: 'q_old2', answered_at: 1795450100 },
      ],
    },
  }));
  const rows = findAll(el, (node) => node.getAttribute
    && node.getAttribute('data-repeat-questions') != null);
  assert.equal(rows.length, 1, 'строка повторов нарисована');
  assert.equal(rows[0].getAttribute('data-repeat-questions'), '2');
  const text = textOf(rows[0]);
  assert.match(text, /Скрыто повторов: 2/);
  assert.match(text, /Срок годности партии/);
  assert.match(text, /отвечено ранее: q_old/);
  assert.equal(rows[0].tagName.toLowerCase(), 'details', 'раскрытие — details/summary');
  // W34-G3 (P1-5): у каждого повтора — рабочая кнопка «Вернуть в список».
  const buttons = findAll(rows[0], (node) => node.getAttribute
    && node.getAttribute('data-act') === 'repeat-undo');
  assert.equal(buttons.length, 2, 'кнопка возврата у каждого повтора');
  assert.match(textOf(buttons[0]), /Вернуть в список/);
  if (view && typeof view.unmount === 'function') view.unmount();
});

test('повторов нет — строки нет (старый сервер)', async () => {
  const { el, view } = await mountBacklog(viewWith({}));
  const rows = findAll(el, (node) => node.getAttribute
    && node.getAttribute('data-repeat-questions') != null);
  assert.equal(rows.length, 0);
  if (view && typeof view.unmount === 'function') view.unmount();
});

test('повторные вопросы не попадают в «Ждут вашего решения»', async () => {
  const { el, view } = await mountBacklog(viewWith({
    questions_repeat: { hidden_count: 1, items: [{ id: 'q_a', text: 'Повтор темы', answered_ref: 'q_old' }] },
  }));
  const openRows = findAll(el, (node) => node.getAttribute && node.getAttribute('data-q-id'));
  assert.equal(openRows.some((node) => node.getAttribute('data-q-id') === 'q_a'), false);
  if (view && typeof view.unmount === 'function') view.unmount();
});

test('пустой список, но есть повторы — блок «Скрыто повторов» виден (P1-5)', async () => {
  // W34-G3: раньше пустой «От вас нужно» уходил в заглушку и блок повторов
  // не рисовался вовсе, хотя сервер отдавал hidden_count>0 (QA P1-5).
  const { el, view } = await mountBacklog({
    items: [],
    counts: { open: 0, total: 0 },
    questions_repeat: { hidden_count: 1, items: [{ id: 'q_a', text: 'Повтор темы', answered_ref: 'q_old' }] },
  });
  const rows = findAll(el, (node) => node.getAttribute
    && node.getAttribute('data-repeat-questions') != null);
  assert.equal(rows.length, 1, 'блок повторов нарисован и при пустом списке');
  assert.match(textOf(rows[0]), /Скрыто повторов: 1/);
  const buttons = findAll(rows[0], (node) => node.getAttribute
    && node.getAttribute('data-act') === 'repeat-undo');
  assert.equal(buttons.length, 1);
  if (view && typeof view.unmount === 'function') view.unmount();
});
