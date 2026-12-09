/**
 * w32-c2-client.test.mjs — пакет C2 волны 32: кнопки и мелочи.
 *
 * Проверяем поведение, а не разметку:
 *  - Д56: «Доработать» в шапке свода нажимает кнопку карточки, найденную В
 *    МОМЕНТ нажатия в живой странице (прежняя ссылка на страницу устарела),
 *    а когда кнопки нет — говорит об этом словами (тост «недоступна»);
 *  - Д59: «Мне нужно пояснение» при пустом поле отправляет стандартную просьбу
 *    без текста; пустой ОТВЕТ по-прежнему не отправляется; после просьбы метка
 *    «ждёт пояснения» и кнопка неактивна;
 *  - Д49: `copyText` при отказе Clipboard API кладёт запасное поле В ДИАЛОГ
 *    (а не в инертный `document.body`) и убирает его после копирования.
 *
 * Запуск: node --test tests/w32-c2-client.test.mjs
 */

import test from 'node:test';
import assert from 'node:assert/strict';

import { installFakeDom, uninstallFakeDom, FakeElement } from './fake-dom.mjs';

installFakeDom();

/* ── мини-DOM: то, чего не хватает в fake-dom.mjs ──────────────────────── */

const PROTO = FakeElement.prototype;

function findAll(root, pred) {
  const out = [];
  const walk = (node) => {
    if (!node || typeof node !== 'object') return;
    if (node.nodeType === 1 && pred(node)) out.push(node);
    for (const child of node.childNodes || []) walk(child);
  };
  walk(root);
  return out;
}

if (typeof PROTO.querySelectorAll !== 'function') {
  PROTO.querySelectorAll = function querySelectorAll(selector) {
    const sel = String(selector).trim();
    // Поддержка того, что нужно тесту: «тег», «.класс», «[attr="v"]» и их пара.
    const parts = sel.split(/\s+/);
    const matchOne = (node) => {
      const last = parts[parts.length - 1];
      const attr = /^\[([\w-]+)(?:="([^"]*)")?\]$/.exec(last);
      if (attr) {
        const value = node.getAttribute ? node.getAttribute(attr[1]) : null;
        if (value === null || value === undefined) return false;
        return attr[2] === undefined ? true : String(value) === attr[2];
      }
      if (last.startsWith('.')) {
        const cls = String(node.getAttribute && node.getAttribute('class') || '').split(/\s+/);
        return cls.includes(last.slice(1));
      }
      return String(node.localName || '').toLowerCase() === last.toLowerCase();
    };
    const all = findAll(this, matchOne);
    if (parts.length === 1) return all;
    // Составной селектор: предок задаётся прежними частями.
    return all.filter((node) => {
      let parent = node.parentNode;
      let need = parts.length - 2;
      while (parent && need >= 0) {
        const part = parts[need];
        if (part.startsWith('.')) {
          const cls = String(parent.getAttribute && parent.getAttribute('class') || '').split(/\s+/);
          if (cls.includes(part.slice(1))) need -= 1;
        }
        parent = parent.parentNode;
      }
      return need < 0;
    });
  };
}

if (typeof PROTO.querySelector !== 'function') {
  PROTO.querySelector = function querySelector(selector) {
    const list = this.querySelectorAll(selector);
    return list.length ? list[0] : null;
  };
}

if (typeof PROTO.removeChild !== 'function') {
  PROTO.removeChild = function removeChild(node) {
    const list = this.childNodes || [];
    const idx = list.indexOf(node);
    if (idx >= 0) list.splice(idx, 1);
    node.parentNode = null;
    return node;
  };
}

if (typeof PROTO.closest !== 'function') {
  PROTO.closest = function closest(selector) {
    const sel = String(selector).trim();
    const check = (node) => {
      if (sel.startsWith('.')) {
        const cls = String(node.getAttribute && node.getAttribute('class') || '').split(/\s+/);
        return cls.includes(sel.slice(1));
      }
      return String(node.localName || '').toLowerCase() === sel.toLowerCase();
    };
    let cur = this;
    while (cur && cur.nodeType === 1) {
      if (check(cur)) return cur;
      cur = cur.parentNode;
    }
    return null;
  };
}

if (!('isConnected' in PROTO)) {
  Object.defineProperty(PROTO, 'isConnected', {
    configurable: true,
    get() {
      let cur = this;
      while (cur) {
        if (cur === globalThis.document || cur === globalThis.document.documentElement) return true;
        cur = cur.parentNode;
      }
      return false;
    },
  });
}

if (typeof PROTO.focus !== 'function') PROTO.focus = function focus() { this.focused = true; };
// Как в браузере: `click()` — это событие «щелчок» для наших обработчиков.
if (typeof PROTO.click !== 'function') {
  PROTO.click = function click() { if (typeof this.dispatch === 'function') this.dispatch('click'); };
}
// Мини-DOM не умеет выделение текста — для запасного пути копирования хватит отметки.
if (typeof PROTO.select !== 'function') PROTO.select = function select() { this.selected = true; };
if (typeof PROTO.setSelectionRange !== 'function') {
  PROTO.setSelectionRange = function setSelectionRange(from, to) { this.range = [from, to]; };
}
if (typeof PROTO.scrollIntoView !== 'function') PROTO.scrollIntoView = function scrollIntoView() {};
if (typeof PROTO.remove !== 'function') {
  PROTO.remove = function remove() {
    if (this.parentNode && typeof this.parentNode.removeChild === 'function') {
      this.parentNode.removeChild(this);
    }
  };
}

/** Корень документа для тестов: `body`, которого у мини-DOM нет. */
function bodyRoot() {
  if (!globalThis.document.body) {
    const body = new FakeElement('body');
    globalThis.document.body = body;
    globalThis.document.documentElement = body;
  }
  return globalThis.document.body;
}

function attach(node) {
  bodyRoot().appendChild(node);
  return node;
}

function textOf(node) {
  if (!node) return '';
  if (node.nodeType === 3) return String(node.data || '');
  return (node.childNodes || []).map(textOf).join('');
}

/* ── Д56: кнопка карточки ищется в момент нажатия ──────────────────────── */

const DETAIL = {
  id: 't_root1',
  synthesis: {
    state: 'ready',
    version: 2,
    history: [{ version: 1, kind: 'initial' }, { version: 2, kind: 'revise' }],
    live: { state: 'fresh', text: 'Свод актуален' },
  },
};

test('Д56/Д68 → W36: «Сообщение» ведёт в единственное поле живой страницы', async () => {
  const { buildSvodBar } = await import('../web/js/shell-svod-bar.js');
  const { h } = await import('../web/js/util.js');
  const toast = [];
  let liveFocus = 0;
  let staleFocus = 0;

  // Прежняя страница: её корень уже не в документе (так и было в дефекте).
  const stalePage = h('div', { class: 'req' });
  const staleField = h('textarea', { class: 'svod-disc__text' });
  staleField.focus = () => { staleFocus += 1; };
  stalePage.appendChild(h('div', { class: 'svod-disc' }, staleField));

  // Живая страница: единственное поле «Сообщение по задаче» внизу.
  const page = attach(h('div', { class: 'req' }));
  const liveField = h('textarea', { id: 'req-reply-text' });
  liveField.focus = () => { liveFocus += 1; };
  page.appendChild(h('div', { class: 'req-reply', 'data-reply-bar': '1' }, liveField));
  // В этом мини-DOM селектор по id не поддержан — отдаём поле явно.
  globalThis.document.querySelector = (sel) => (String(sel).includes('req-reply-text') ? liveField : null);

  const bar = buildSvodBar({
    ctx: { toast: (text, kind) => toast.push([text, kind]) },
    rid: 't_root1',
    getDetail: () => DETAIL,
    root: stalePage,
  });
  page.appendChild(bar);

  // W33-C2 → W36-P1: кнопка «Замечания» стала «Сообщение», своего поля у свода нет.
  assert.equal(bar.querySelectorAll('[data-bar="revise"]').length, 0, 'кнопки «Доработать» нет');
  const discuss = bar.querySelectorAll('[data-bar="discuss"]')[0];
  assert.ok(discuss, 'в панели есть «Сообщение»');
  assert.match(discuss.textContent, /Сообщение/);
  discuss.dispatch('click');
  assert.equal(staleFocus, 0, 'поле прежней страницы не тронуто');
  assert.equal(liveFocus, 1, 'фокус ушёл в единственное поле сообщения');
  assert.equal(toast.length, 0);
});

test('Д56: нет кнопки карточки — человек видит сообщение, а не тишину', async () => {
  const { buildSvodBar } = await import('../web/js/shell-svod-bar.js');
  const { h } = await import('../web/js/util.js');
  const toast = [];
  const page = attach(h('div', { class: 'req' }));
  const bar = buildSvodBar({
    ctx: { toast: (text, kind) => toast.push([text, kind]) },
    rid: 't_root1',
    getDetail: () => DETAIL,
    root: page,
  });
  page.appendChild(bar);

  bar.querySelectorAll('[data-bar="copy"]')[0].dispatch('click');
  assert.equal(toast.length, 1, 'сообщение показано один раз');
  assert.match(String(toast[0][0]), /недоступна/);
  assert.match(String(toast[0][0]), /Копировать/);
  assert.equal(toast[0][1], 'warn');
});

/* ── Д59: просьба о пояснении без текста ───────────────────────────────── */

test('Д59: «Мне нужно пояснение» с пустым полем отправляет просьбу без текста', async () => {
  const { buildQuestionForm } = await import('../web/js/views/question-form.js');
  const calls = [];
  const form = attach(buildQuestionForm({
    question: { id: 'q_1', text: 'На какой склад оформляем первую партию?' },
    onSubmit: (text, mode) => calls.push(['answer', text, mode]),
    onExplain: (text, mode) => calls.push(['explain', text, mode]),
  }));
  const explain = form.querySelectorAll('[data-action="need-explanation"]')[0];
  explain.dispatch('click');
  await new Promise((r) => setTimeout(r, 0));
  assert.deepEqual(calls, [['explain', '', 'explain']], 'просьба ушла без текста');
  const hint = form.querySelectorAll('.qa-form__hint')[0];
  assert.match(textOf(hint), /Пояснение запрошено/);
  assert.equal(form.getAttribute('data-waiting'), '1', 'состояние записано в форме');
  assert.equal(explain.getAttribute('disabled') !== null, true, 'второй раз не нажимается');
});

test('Д59: пустой ответ не отправляется, подсказка объясняет почему', async () => {
  const { buildQuestionForm } = await import('../web/js/views/question-form.js');
  const calls = [];
  const form = attach(buildQuestionForm({
    question: { id: 'q_1', text: 'Сколько дней держим запас?' },
    onSubmit: (text, mode) => calls.push([text, mode]),
    onExplain: () => calls.push(['explain']),
  }));
  form.querySelectorAll('[data-action="answer"]')[0].dispatch('click');
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(calls.length, 0, 'пустой ответ не ушёл');
  const hint = form.querySelectorAll('.qa-form__hint')[0];
  assert.match(textOf(hint), /Напишите ответ/);
});

test('Д59: после просьбы — метка «ждёт пояснения», кнопка неактивна', async () => {
  const { buildQuestionForm } = await import('../web/js/views/question-form.js');
  const form = attach(buildQuestionForm({
    question: { id: 'q_1', text: 'На какой склад оформляем первую партию?' },
    waiting: true,
    onSubmit: () => {},
    onExplain: () => {},
  }));
  const explain = form.querySelectorAll('[data-action="need-explanation"]')[0];
  assert.equal(explain.getAttribute('disabled') !== null, true);
  assert.equal(textOf(explain), 'Ждёт пояснения');
  const hint = form.querySelectorAll('.qa-form__hint')[0];
  assert.match(textOf(hint), /Пояснение запрошено/);
});

/* ── Д49: запасное поле копирования — в диалоге, а не в инертном body ──── */

test('Д49: при отказе Clipboard API поле копирования живёт в диалоге и убирается', async () => {
  const { copyText } = await import('../web/js/views/attach-preview.js');
  const { h } = await import('../web/js/util.js');
  const dlg = attach(h('dialog', { class: 'ap-dialog' }));
  const inside = h('div', {});
  dlg.appendChild(inside);

  const seen = { host: null, copied: false };
  Object.defineProperty(globalThis, 'navigator', {
    configurable: true,
    value: { clipboard: { writeText: async () => { throw new Error('NotAllowedError'); } } },
  });
  globalThis.document.execCommand = (cmd) => {
    seen.copied = cmd === 'copy';
    const area = findAll(dlg, (n) => String(n.localName) === 'textarea')[0] || null;
    seen.host = area ? area.parentNode : null;
    return true;
  };

  const ok = await copyText('Текст расшифровки', inside);
  assert.equal(ok, true, 'запасной путь отчитался об успехе');
  assert.equal(seen.copied, true);
  assert.equal(seen.host, dlg, 'поле вставлено в диалог, а не в document.body');
  const left = findAll(dlg, (n) => String(n.localName) === 'textarea');
  assert.equal(left.length, 0, 'после копирования поле убрано');
  delete globalThis.document.execCommand;
});

test('Д49: пустой текст не считается скопированным', async () => {
  const { copyText } = await import('../web/js/views/attach-preview.js');
  assert.equal(await copyText(''), false);
});

test.after(() => {
  try { delete globalThis.document.execCommand; } catch { /* ignore */ }
  uninstallFakeDom();
});
