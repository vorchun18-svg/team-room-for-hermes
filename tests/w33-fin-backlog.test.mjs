/**
 * w33-fin-backlog.test.mjs — P1-5: кнопка «закрыть как неактуальные» работает.
 *
 * Сервер отдаёт у хвоста закрытой задачи `source_request` (`server/answers.py`),
 * а не `request_id`. Проверяем поведением: кнопка активна, нажатие шлёт
 * `dismiss` в задачу ИЗ `source_request`; старое имя `request_id` тоже
 * понимается (совместимость).
 *
 * Запуск: node --test tests/w33-fin-backlog.test.mjs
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
  FakeElement.prototype.append = function append(... nodes) {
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

const BACKLOG = {
  items: [],
  counts: {},
  closed_leftovers: {
    count: 2,
    items: [
      { id: 'dec_1', kind: 'decision', source_request: 't_root_cafe', text: 'Склад на месяц' },
      { id: 'q_2', kind: 'question', request_id: 't_old_cafe', text: 'Сроки поставки' },
    ],
  },
};

test('«закрыть как неактуальные» активна и уходит в задачу из source_request', async () => {
  const posted = [];
  const el = document.createElement('div');
  const ctx = {
    route: { roomId: 'cafe' },
    room: { id: 'cafe' },
    api: {
      async get(path) {
        if (String(path).endsWith('/backlog')) return BACKLOG;
        if (String(path).includes('/requests')) return { items: [] };
        return {};
      },
      async post(path, body) {
        posted.push({ path, body });
        return { ok: true };
      },
    },
    toast() {},
    navigate() {},
  };
  const view = await mount(el, ctx);
  await tick(10);

  const buttons = findAll(el, (node) => node.getAttribute
    && node.getAttribute('data-act') === 'leftovers-close');
  assert.equal(buttons.length, 1, 'строка хвостов нарисована');
  const btn = buttons[0];
  assert.equal(btn.hasAttribute('disabled'), false, 'кнопка не выключена при source_request');
  assert.equal(btn.getAttribute('disabled'), null);

  btn.dispatch('click');
  await tick(10);

  assert.equal(posted.length, 2, 'сняты оба хвоста');
  assert.deepEqual(posted.map((call) => call.path), [
    '/api/requests/t_root_cafe/actions',
    '/api/requests/t_old_cafe/actions',
  ]);
  assert.equal(posted[0].body.action, 'dismiss');
  assert.deepEqual(posted[0].body.target, { kind: 'decision', id: 'dec_1' });
  assert.deepEqual(posted[1].body.target, { kind: 'question', id: 'q_2' });
  if (view && typeof view.unmount === 'function') view.unmount();
});

test('без source_request/request_id кнопка выключена (снимать нечего)', async () => {
  const posted = [];
  const el = document.createElement('div');
  const data = { items: [], counts: {}, closed_leftovers: { count: 1, items: [{ id: 'x1' }] } };
  const ctx = {
    route: { roomId: 'laundry' },
    room: { id: 'laundry' },
    api: {
      async get(path) {
        if (String(path).endsWith('/backlog')) return data;
        if (String(path).includes('/requests')) return { items: [] };
        return {};
      },
      async post(path, body) { posted.push({ path, body }); return { ok: true }; },
    },
    toast() {},
    navigate() {},
  };
  const view = await mount(el, ctx);
  await tick(10);
  const btn = findAll(el, (node) => node.getAttribute
    && node.getAttribute('data-act') === 'leftovers-close')[0];
  assert.ok(btn);
  assert.equal(btn.hasAttribute('disabled'), true, 'снимать нечего — кнопка выключена');
  btn.disabled = true;                       // как в браузере после атрибута disabled
  btn.dispatch('click');
  await tick(5);
  assert.equal(posted.length, 0, 'выключенная кнопка ничего не шлёт');
  if (view && typeof view.unmount === 'function') view.unmount();
});
