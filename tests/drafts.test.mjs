/**
 * drafts.test.mjs — черновики полей: «ничего не теряется» (дефект 52).
 *
 * Проверяем: какое поле запоминается (и какое нельзя), что набранное переживает
 * перезагрузку и предлагается кнопкой «Продолжить», «Убрать» убирает навсегда,
 * пустой текст черновика не заводит, старые записи не мешают.
 *
 * DOM — минимальный tests/fake-dom.mjs.
 */

import test from 'node:test';
import assert from 'node:assert/strict';

import { createFakeDocument, FakeElement } from './fake-dom.mjs';
import {
  fieldKey, fieldLabel, draftId, readDrafts, writeDrafts, saveDraft, dropDraft,
  listFor, installDrafts, DRAFTS_KEY, DRAFT_MAX, DRAFT_FIELD_MAX,
} from '../web/js/drafts.js';

/* ────────────────────────────────────────────── доработка fake-dom */

if (typeof FakeElement.prototype.replaceChildren !== 'function') {
  FakeElement.prototype.replaceChildren = function replaceChildren(...nodes) {
    this.childNodes = [];
    for (const node of nodes) if (node) this.appendChild(node);
  };
}
if (typeof FakeElement.prototype.remove !== 'function') {
  FakeElement.prototype.remove = function remove() {
    if (this.parentNode) this.parentNode.removeChild(this);
  };
}
if (typeof FakeElement.prototype.removeChild !== 'function') {
  FakeElement.prototype.removeChild = function removeChild(node) {
    const idx = this.childNodes.indexOf(node);
    if (idx !== -1) { this.childNodes.splice(idx, 1); node.parentNode = null; }
    return node;
  };
}
if (typeof FakeElement.prototype.dispatchEvent !== 'function') {
  FakeElement.prototype.dispatchEvent = function dispatchEvent(ev) {
    for (const fn of this.listeners[(ev && ev.type) || ''] || []) fn(ev);
    return true;
  };
}
function matches(el, selector) {
  const s = String(selector).trim();
  if (!s) return false;
  const tag = String(el.tagName || '').toLowerCase();
  if (s.startsWith('.')) return String(el.className).split(/\s+/).includes(s.slice(1));
  if (s.startsWith('[')) {
    const m = /^\[([\w-]+)(?:=["']?([^"'\]]*)["']?)?\]$/.exec(s);
    if (!m) return false;
    return m[2] === undefined ? el.hasAttribute(m[1]) : el.getAttribute(m[1]) === m[2];
  }
  return tag === s.toLowerCase();
}
if (typeof FakeElement.prototype.querySelectorAll !== 'function') {
  FakeElement.prototype.querySelectorAll = function querySelectorAll(selector) {
    const parts = String(selector).split(',').map((x) => x.trim()).filter(Boolean);
    const out = [];
    const walk = (node) => {
      for (const child of node.childNodes || []) {
        if (child.nodeType !== 1) continue;
        if (parts.some((p) => matches(child, p))) out.push(child);
        walk(child);
      }
    };
    walk(this);
    return out;
  };
}
if (typeof FakeElement.prototype.querySelector !== 'function') {
  FakeElement.prototype.querySelector = function querySelector(selector) {
    return this.querySelectorAll(selector)[0] || null;
  };
}
if (typeof FakeElement.prototype.closest !== 'function') {
  FakeElement.prototype.closest = function closest(selector) {
    const parts = String(selector).split(',').map((x) => x.trim()).filter(Boolean);
    let node = this;
    while (node && node.nodeType === 1) {
      if (parts.some((p) => matches(node, p))) return node;
      node = node.parentNode;
    }
    return null;
  };
}
if (typeof globalThis.Event !== 'function') {
  globalThis.Event = class Event {
    constructor(type, opts) { this.type = String(type); Object.assign(this, opts || {}); }
  };
}

/* ────────────────────────────────────────────────────── стенд */

function fakeStorage() {
  const data = new Map();
  return {
    getItem: (key) => (data.has(key) ? data.get(key) : null),
    setItem: (key, value) => { data.set(String(key), String(value)); },
    removeItem: (key) => { data.delete(String(key)); },
    raw: data,
  };
}

function setupDom() {
  const d = createFakeDocument();
  d.head = d.createElement('head');
  d.body = d.createElement('div');
  d.listeners = Object.create(null);
  d.addEventListener = (type, fn) => { (d.listeners[type] || (d.listeners[type] = [])).push(fn); };
  d.removeEventListener = (type, fn) => {
    const arr = d.listeners[type] || [];
    const i = arr.indexOf(fn);
    if (i !== -1) arr.splice(i, 1);
  };
  d.dispatch = (type, ev) => { for (const fn of d.listeners[type] || []) fn(ev || { type }); };
  d.querySelectorAll = (sel) => d.body.querySelectorAll(sel);
  d.querySelector = (sel) => d.body.querySelector(sel);
  d.getElementById = (id) => d.body.querySelectorAll('[id]')
    .find((el) => el.getAttribute('id') === id) || null;
  globalThis.document = d;          // util.h() рисует через глобальный документ
  return d;
}

function field(d, tag, attrs, value = '') {
  const el = d.createElement(tag);
  for (const [name, val] of Object.entries(attrs)) el.setAttribute(name, val);
  el.value = value;
  el.focus = () => {};
  return el;
}

/* ───────────────────────────────────────────── 1. какое поле помним */

test('ключ поля: id, data-draft-key, aria-label; пароли и служебные — никогда', () => {
  const d = setupDom();
  const byId = field(d, 'textarea', { id: 'answer-7' });
  assert.equal(fieldKey(byId), 'answer-7');

  const byKey = field(d, 'textarea', { 'data-draft-key': 'reply:room/cafe' });
  assert.equal(fieldKey(byKey), 'reply:room/cafe');

  const byAria = field(d, 'input', { 'aria-label': 'Название задачи' });
  assert.equal(fieldKey(byAria), 'Название задачи');
  assert.equal(fieldLabel(byAria), 'Название задачи');

  assert.equal(fieldKey(field(d, 'input', { type: 'password', id: 'pwd' })), '', 'пароль не сохраняем');
  assert.equal(fieldKey(field(d, 'input', { type: 'file', id: 'f' })), '', 'файл не сохраняем');
  assert.equal(fieldKey(field(d, 'input', { type: 'hidden', id: 'h' })), '');
  const off = field(d, 'textarea', { id: 'note', 'data-draft': 'off' });
  assert.equal(fieldKey(off), '', 'поле можно явно исключить');
  assert.equal(fieldKey(field(d, 'textarea', {})), '', 'без ключа не запоминаем');
  assert.equal(fieldKey(field(d, 'div', { id: 'x' })), '', 'не поле ввода');
});

/* ───────────────────────────────────── 2. хранилище черновиков */

test('черновик: сохранить, прочитать по месту, убрать; пустой текст не заводит', () => {
  const store = fakeStorage();
  const hash = '#/room/cafe/request/t_9f3c2a10';
  saveDraft(store, { hash, sel: 'answer-7', label: 'Ответ', value: 'половина ответа' }, 1000);
  const items = listFor(store, hash, 2000);
  assert.equal(items.length, 1);
  assert.equal(items[0].value, 'половина ответа');
  assert.equal(items[0].label, 'Ответ');
  assert.equal(items[0].id, draftId(hash, 'answer-7'));

  // Другое место — не смешивается.
  assert.deepEqual(listFor(store, '#/today', 2000), []);

  // Пустой текст = черновика нет.
  saveDraft(store, { hash, sel: 'answer-7', value: '   ' }, 3000);
  assert.deepEqual(listFor(store, hash, 4000), []);

  saveDraft(store, { hash, sel: 'answer-7', value: 'снова текст' }, 5000);
  dropDraft(store, draftId(hash, 'answer-7'), 6000);
  assert.deepEqual(listFor(store, hash, 7000), []);
});

test('черновик: просроченный не всплывает, длина и число записей ограничены', () => {
  const store = fakeStorage();
  const now = 100 * 24 * 60 * 60 * 1000;
  const old = now - 73 * 60 * 60 * 1000;         // старше трёх суток
  writeDrafts(store, [{ id: 'a|1', hash: 'a', sel: '1', value: 'старое', at: old }]);
  assert.deepEqual(readDrafts(store, now), [], 'старше 72 ч — не предлагаем');

  saveDraft(store, { hash: '#/x', sel: 'big', value: 'я'.repeat(DRAFT_FIELD_MAX + 500) }, now);
  assert.equal(readDrafts(store, now)[0].value.length, DRAFT_FIELD_MAX, 'текст обрезан по пределу');

  for (let i = 0; i < DRAFT_MAX + 6; i += 1) {
    saveDraft(store, { hash: '#/x', sel: 'f' + i, value: 'текст ' + i }, now + i);
  }
  assert.equal(readDrafts(store, now + 100).length, DRAFT_MAX, 'не больше ' + DRAFT_MAX + ' записей');
  assert.ok(!JSON.stringify(store.raw.get(DRAFTS_KEY)).includes('текст 0'), 'старые вытеснены');
});

/* ─────────────────────────── 3. «продолжить» после перезагрузки */

test('после перезагрузки черновик предлагают кнопкой «Продолжить»', async () => {
  const d = setupDom();
  const store = fakeStorage();
  const hash = '#/room/cafe/request/t_9f3c2a10';
  const el = field(d, 'textarea', { id: 'answer-7', 'data-draft-key': 'answer-7' });
  d.body.appendChild(el);

  // «До перезагрузки» человек набрал половину ответа.
  saveDraft(store, { hash, sel: 'answer-7', label: 'Ответ', value: 'Половина ответа' }, Date.now());

  const win = { location: { hash }, localStorage: store };
  const drafts = installDrafts({ doc: d, win, storage: store, hashOf: () => hash });
  drafts.check();
  const bar = drafts.bar();
  assert.ok(bar, 'строка «продолжить?» появилась');
  assert.ok(String(bar.textContent).includes('недописанный текст'), String(bar.textContent));

  const yes = bar.querySelector('[data-drafts-continue]');
  assert.ok(yes, 'кнопка «Продолжить»');
  yes.dispatch('click', { type: 'click', preventDefault() {}, stopPropagation() {} });
  assert.equal(el.value, 'Половина ответа', 'текст вернулся в поле');
  assert.equal(drafts.bar(), null, 'строка убрана');
  assert.deepEqual(listFor(store, hash), [], 'черновик больше не висит');
  drafts.disconnect();
});

test('«Убрать» удаляет черновик навсегда, запись со страницы не возвращается', async () => {
  const d = setupDom();
  const store = fakeStorage();
  const hash = '#/room/laundry/tasks';
  const el = field(d, 'textarea', { id: 'note-1' });
  d.body.appendChild(el);
  saveDraft(store, { hash, sel: 'note-1', value: 'ненужный черновик' }, Date.now());

  const win = { location: { hash }, localStorage: store };
  const drafts = installDrafts({ doc: d, win, storage: store, hashOf: () => hash });
  drafts.check();
  const bar = drafts.bar();
  assert.ok(bar);
  bar.querySelector('[data-drafts-dismiss]')
    .dispatch('click', { type: 'click', preventDefault() {}, stopPropagation() {} });
  assert.equal(drafts.bar(), null);
  assert.deepEqual(listFor(store, hash), [], 'черновик убран');
  drafts.check();
  assert.equal(drafts.bar(), null, 'и больше не предлагается');
  assert.equal(el.value, '', 'поле не заполнялось');
  drafts.disconnect();
});

test('набранное сохраняется на вводе и при уходе со страницы', async () => {
  const d = setupDom();
  const store = fakeStorage();
  const hash = '#/room/freight/tasks';
  const el = field(d, 'textarea', { id: 'answer-9' });
  d.body.appendChild(el);
  const win = { location: { hash }, localStorage: store };
  const drafts = installDrafts({ doc: d, win, storage: store, hashOf: () => hash });

  el.value = 'строка в процессе';
  d.dispatch('input', { type: 'input', target: el });
  drafts.saveNow();
  const saved = listFor(store, hash);
  assert.equal(saved.length, 1, 'набранное сохранено');
  assert.equal(saved[0].value, 'строка в процессе');
  drafts.disconnect();
});
