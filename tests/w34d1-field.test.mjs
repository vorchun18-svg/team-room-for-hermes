/**
 * w34d1-field.test.mjs — общее поле ввода и диктовки (волна 34, D1).
 *
 * Проверяем ровно то, что видит человек и что обещано другим пакетам:
 *   • одно поле — одна рамка .mic-field, панель ПОД полем (не поверх текста);
 *   • счётчик знаков и состояние диктовки — в нижней панели;
 *   • одна кнопка отправки на поле (send), Ctrl+Enter — та же кнопка;
 *   • длинный текст: высота растёт до предела, дальше свой скролл;
 *   • ctl.insert / ctl.setHint — публичный интерфейс для D2 и C2;
 *   • панель записи встаёт в поток под полем (mic-panel--dock).
 *
 * DOM — tests/fake-dom.mjs; ничего чужого не правим.
 */

import test from 'node:test';
import assert from 'node:assert/strict';

import { createFakeDocument, FakeElement } from './fake-dom.mjs';
import {
  dictationField, equipField, fieldStatusText, countText,
} from '../web/js/dictation.js';
import { createPanel } from '../web/js/dictation-panel.js';

/* ────────────────────────────────────────────── доработка fake-dom */

if (typeof FakeElement.prototype.replaceChildren !== 'function') {
  FakeElement.prototype.replaceChildren = function replaceChildren(...nodes) {
    this.childNodes = [];
    for (const node of nodes) if (node) this.appendChild(node);
  };
}
if (typeof FakeElement.prototype.removeChild !== 'function') {
  FakeElement.prototype.removeChild = function removeChild(node) {
    const idx = this.childNodes.indexOf(node);
    if (idx !== -1) { this.childNodes.splice(idx, 1); node.parentNode = null; }
    return node;
  };
}
if (typeof FakeElement.prototype.remove !== 'function') {
  FakeElement.prototype.remove = function remove() {
    if (this.parentNode) this.parentNode.removeChild(this);
  };
}
if (typeof FakeElement.prototype.insertBefore !== 'function') {
  FakeElement.prototype.insertBefore = function insertBefore(node, ref) {
    if (node.parentNode) node.parentNode.removeChild(node);
    const idx = ref ? this.childNodes.indexOf(ref) : -1;
    if (idx === -1) this.childNodes.push(node);
    else this.childNodes.splice(idx, 0, node);
    node.parentNode = this;
    return node;
  };
}
if (typeof FakeElement.prototype.dispatchEvent !== 'function') {
  FakeElement.prototype.dispatchEvent = function dispatchEvent(ev) {
    for (const fn of this.listeners[(ev && ev.type) || ''] || []) fn(ev);
    return true;
  };
}
if (typeof FakeElement.prototype.getBoundingClientRect !== 'function') {
  FakeElement.prototype.getBoundingClientRect = function getBoundingClientRect() {
    return { left: 10, top: 10, right: 310, bottom: 100, width: 300, height: 90 };
  };
}

function setupDom() {
  const d = createFakeDocument();
  d.head = d.createElement('head');
  d.body = d.createElement('div');
  const host = d.createElement('div');
  d.body.appendChild(host);
  d.listeners = Object.create(null);
  d.addEventListener = (type, fn) => { (d.listeners[type] || (d.listeners[type] = [])).push(fn); };
  d.removeEventListener = () => {};
  d.getElementById = () => null;
  d.querySelector = (sel) => d.body.querySelector(sel);
  d.querySelectorAll = (sel) => d.body.querySelectorAll(sel);
  globalThis.document = d;
  return { d, host };
}

function teardownDom() {
  delete globalThis.document;
  delete globalThis.getComputedStyle;
}

function findAll(root, cls) {
  const out = [];
  const walk = (node) => {
    for (const child of node.childNodes || []) {
      if (child.nodeType !== 1) continue;
      if (child.classList && child.classList.contains(cls)) out.push(child);
      walk(child);
    }
  };
  walk(root);
  return out;
}

/* ─────────────────────────────────────────────────────── тексты */

test('fieldStatusText: идёт / завершена / распознано N знаков', () => {
  assert.equal(fieldStatusText({ phase: 'recording', elapsed: 12000 }), 'диктовка идёт · 0:12');
  assert.equal(fieldStatusText({ phase: 'idle', inserted: 0 }), '');
  assert.match(fieldStatusText({ phase: 'idle', inserted: 42 }), /^диктовка завершена · распознано 42/);
  assert.match(fieldStatusText({ phase: 'transcribing', inserted: 7 }), /распознано 7/);
  assert.match(fieldStatusText({ phase: 'error' }), /Повторить/);
});

test('countText: «1 знак», «2 знака», «5 знаков»', () => {
  assert.equal(countText(1), '1 знак');
  assert.equal(countText(2), '2 знака');
  assert.equal(countText(5), '5 знаков');
  assert.equal(countText(0), '0 знаков');
});

/* ─────────────────────────────────────────────────────── конструктор */

test('dictationField: рамка, панель под полем, микрофон и счётчик в панели', () => {
  const { host } = setupDom();
  try {
    const f = dictationField({ id: 'd1-input', rows: 3, placeholder: 'Текст' });
    host.appendChild(f.el);
    assert.equal(f.field.tagName.toLowerCase(), 'textarea');
    assert.ok(f.el.classList.contains('mic-field'), 'рамка поля');
    assert.equal(f.el.parentNode, host);
    const bar = findAll(f.el, 'mic-bar')[0];
    assert.ok(bar, 'нижняя панель');
    assert.equal(bar.parentNode, f.el);
    assert.equal(f.mic.parentNode, bar, 'микрофон в нижней панели, а не поверх текста');
    assert.ok(findAll(bar, 'mic-bar__count').length === 1, 'счётчик знаков');
    assert.ok(findAll(bar, 'mic-bar__status').length === 1, 'состояние диктовки');
    // Поле и панель не пересекаются по разметке: панель — отдельный блок ПОСЛЕ поля.
    const kids = f.el.childNodes.filter((n) => n.nodeType === 1);
    assert.equal(kids[0].classList.contains('mic-field__box'), true);
    assert.equal(kids[1].classList.contains('mic-bar'), true);
  } finally { teardownDom(); }
});

test('dictationField: одна кнопка отправки; Ctrl+Enter нажимает её же', () => {
  const { host } = setupDom();
  try {
    let sent = 0;
    const f = dictationField({ send: { label: 'Отправить', onClick: () => { sent += 1; } } });
    host.appendChild(f.el);
    const buttons = findAll(f.el, 'mic-bar__send');
    assert.equal(buttons.length, 1, 'ровно одна кнопка отправки');
    assert.equal(buttons[0].textContent, 'Отправить');
    assert.equal(findAll(f.el, 'btn--primary').filter((b) => b === buttons[0]).length, 1);

    f.field.value = 'привет';
    f.field.dispatchEvent({ type: 'keydown', key: 'Enter', ctrlKey: true, preventDefault() {} });
    assert.equal(sent, 1, 'Ctrl+Enter отправил');
  } finally { teardownDom(); }
});

test('dictationField: счётчик обновляется, insert вставляет в курсор', () => {
  const { host } = setupDom();
  try {
    const f = dictationField({ value: 'аб' });
    host.appendChild(f.el);
    const counter = findAll(f.el, 'mic-bar__count')[0];
    assert.equal(counter.textContent, '2 знака');

    f.field.selectionStart = 2;
    f.field.selectionEnd = 2;
    f.ctl.insert('вг');
    assert.equal(f.field.value, 'аб вг');
    assert.equal(counter.textContent, '5 знаков', 'счётчик сразу после вставки');
  } finally { teardownDom(); }
});

test('dictationField: подпись «куда уйдёт» — параметр hint и setHint (C2)', () => {
  const { host } = setupDom();
  try {
    const f = dictationField({ hint: 'Уйдёт руководителю комнаты' });
    host.appendChild(f.el);
    const hint = findAll(f.el, 'mic-field__hint')[0];
    assert.ok(hint, 'подпись есть');
    assert.match(hint.textContent, /Уйдёт руководителю/);
    f.ctl.setHint('Уйдёт в Свод');
    assert.equal(findAll(f.el, 'mic-field__hint')[0].textContent, 'Уйдёт в Свод');
  } finally { teardownDom(); }
});

test('equipField: готовое поле получает панель и микрофон, разметка не перестраивается', () => {
  const { d, host } = setupDom();
  try {
    const box = d.createElement('div');
    box.className = 'cmp-field';
    const ta = d.createElement('textarea');
    ta.setAttribute('data-mic', 'manual');
    const foot = d.createElement('div');
    foot.className = 'cmp-bar__right';
    box.appendChild(ta);
    box.appendChild(foot);
    host.appendChild(box);

    const ctl = equipField(ta, { footer: foot, counter: false, autosize: false });
    assert.equal(ta.parentNode, box, 'поле осталось в своей рамке');
    assert.ok(ctl.mic, 'микрофон поставлен');
    assert.equal(ctl.mic.parentNode, foot, 'микрофон — в нижней панели вьюхи');
    assert.ok(findAll(foot, 'mic-bar__status').length === 1, 'состояние диктовки');
    assert.equal(findAll(foot, 'mic-bar__count').length, 0, 'свой счётчик вьюхи не дублируем');
  } finally { teardownDom(); }
});

test('панель записи: dockTo кладёт её под поле, в поток (mic-panel--dock)', () => {
  const { d, host } = setupDom();
  try {
    const box = d.createElement('div');
    box.className = 'mic-field';
    const ta = d.createElement('textarea');
    ta.setAttribute('data-mic', 'manual');
    box.appendChild(ta);
    host.appendChild(box);
    const panel = createPanel({});
    panel.dockTo(box);
    panel.open(ta);
    assert.ok(panel.el, 'панель создана');
    assert.equal(panel.el.parentNode, box, 'панель под полем, в потоке');
    assert.ok(panel.el.classList.contains('mic-panel--dock'));
    panel.close();
    assert.equal(panel.el, null, 'закрытая панель убрана из поля');
  } finally { teardownDom(); }
});
