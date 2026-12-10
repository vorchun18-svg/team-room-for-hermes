/**
 * w37-svod-vers.test.mjs — Д94 (волна 37): строка версий свода.
 *
 * Проверяем поведение, а не картинку:
 *  - окно из трёх версий, «последние три» по умолчанию;
 *  - выбранная версия всегда внутри окна;
 *  - «в начало / назад / вперёд / к последней» ведут выбор;
 *  - на краях кнопки выключены;
 *  - стрелки ← → и Home/End листают ВСЕ версии, а не три видимые;
 *  - подпись «версия N из M» и счётчики «раньше: K / позже: L»;
 *  - на 30 версиях в «Ещё ▾» нет второго списка версий.
 *
 * Запуск: node --test tests/w37-svod-vers.test.mjs
 */

import test from 'node:test';
import assert from 'node:assert/strict';

import { installFakeDom, FakeElement } from './fake-dom.mjs';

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

function classesOf(node) {
  return String((node && node.getAttribute && node.getAttribute('class')) || '').split(/\s+/);
}

if (typeof PROTO.querySelectorAll !== 'function') {
  PROTO.querySelectorAll = function querySelectorAll(selector) {
    const sel = String(selector).trim();
    const parts = sel.split(/\s+/);
    const matchOne = (node) => {
      const last = parts[parts.length - 1];
      const attr = /^\[([\w-]+)(?:="([^"]*)")?\]$/.exec(last);
      if (attr) {
        const value = node.getAttribute ? node.getAttribute(attr[1]) : null;
        if (value === null || value === undefined) return false;
        return attr[2] === undefined ? true : String(value) === attr[2];
      }
      if (last.startsWith('.')) return classesOf(node).includes(last.slice(1));
      return String(node.localName || '').toLowerCase() === last.toLowerCase();
    };
    return findAll(this, matchOne);
  };
}
if (typeof PROTO.querySelector !== 'function') {
  PROTO.querySelector = function querySelector(selector) {
    const list = this.querySelectorAll(selector);
    return list.length ? list[0] : null;
  };
}
if (typeof PROTO.click !== 'function') {
  PROTO.click = function click() { if (typeof this.dispatch === 'function') this.dispatch('click'); };
}

function byClass(root, cls) {
  return findAll(root, (n) => classesOf(n).includes(cls));
}
function textOf(node) {
  if (!node) return '';
  if (node.nodeType === 3) return String(node.data || '');
  return (node.childNodes || []).map(textOf).join('');
}

/* ── данные ─────────────────────────────────────────────────────────────── */

function detailWith(versions, live) {
  return {
    id: 't_7a30b1c9',
    synthesis: {
      state: 'ready',
      version: versions[versions.length - 1],
      text_md: 'Свод',
      history: versions.map((v) => ({ version: v, text_md: 'Свод ' + v })),
      live: live || null,
    },
  };
}

const THIRTY = Array.from({ length: 30 }, (_, i) => i + 1);

/* ── 1. модель окна ─────────────────────────────────────────────────────── */

test('Д94: по умолчанию видны последние три, остальные — счётчиками', async () => {
  const { versionWindow } = await import('../web/js/shell-svod-bar.js');
  const w = versionWindow(THIRTY, 0);
  assert.equal(w.total, 30);
  assert.deepEqual(w.visible, [28, 29, 30]);
  assert.equal(w.posText, 'версия 30 из 30');
  assert.equal(w.sideText, 'раньше: 27 / позже: 0');
  assert.equal(w.canNext, false, 'дальше последней некуда');
  assert.equal(w.canPrev, true);
});

test('Д94: выбранная версия всегда внутри окна', async () => {
  const { versionWindow } = await import('../web/js/shell-svod-bar.js');
  assert.deepEqual(versionWindow(THIRTY, 1).visible, [1, 2, 3]);
  assert.deepEqual(versionWindow(THIRTY, 2).visible, [1, 2, 3]);
  assert.deepEqual(versionWindow(THIRTY, 15).visible, [13, 14, 15]);
  assert.deepEqual(versionWindow(THIRTY, 29).visible, [27, 28, 29]);
  assert.deepEqual(versionWindow(THIRTY, 30).visible, [28, 29, 30]);
  const mid = versionWindow(THIRTY, 15);
  assert.equal(mid.before, 12);
  assert.equal(mid.after, 15);
  assert.equal(mid.posText, 'версия 15 из 30');
  assert.equal(mid.sideText, 'раньше: 12 / позже: 15');
});

test('Д94: две версии, пропуски в номерах и пустой список', async () => {
  const { versionWindow } = await import('../web/js/shell-svod-bar.js');
  assert.deepEqual(versionWindow([4, 5], 5).visible, [4, 5]);
  assert.deepEqual(versionWindow([1, 2, 5, 9], 5).visible, [1, 2, 5]);
  assert.deepEqual(versionWindow([], 0).visible, []);
  assert.deepEqual(versionWindow(THIRTY, 777).visible, [28, 29, 30], 'чужой номер — последняя');
});

/* ── 2. разметка строки ─────────────────────────────────────────────────── */

test('Д94: строка версий — три чипа, четыре кнопки и подписи', async () => {
  const { buildSvodBar } = await import('../web/js/shell-svod-bar.js');
  const host = buildSvodBar({
    getDetail: () => detailWith(THIRTY, { state: 'fresh', text: 'Свод актуален' }),
    getVersion: () => 0,
    onVersion: () => {},
  });
  const vers = byClass(host, 'req-bar__vers')[0];
  assert.ok(vers, 'строка версий есть');
  assert.deepEqual(byClass(vers, 'segmented__btn').map(textOf), ['v28', 'v29', 'v30']);
  assert.equal(textOf(byClass(vers, 'req-bar__vers-pos')[0]), 'версия 30 из 30');
  assert.equal(textOf(byClass(vers, 'req-bar__vers-side')[0]), 'раньше: 27 / позже: 0');
  for (const kind of ['first', 'prev', 'next', 'last']) {
    assert.equal(vers.querySelectorAll('[data-vers="' + kind + '"]').length, 1, kind);
  }
  assert.equal(vers.getAttribute('data-key'), 'svod-vers', 'фокус возвращается после перерисовки');
  assert.equal(vers.getAttribute('data-keep'), 'svod-vers');
  assert.match(vers.getAttribute('aria-label'), /версия 30 из 30/);
  assert.equal(byClass(host, 'req-bar__vers-item').length, 0, 'в меню «Ещё ▾» нет списка версий');
});

test('Д94: кнопки листания ведут выбор на соседнюю версию', async () => {
  const { buildSvodBar } = await import('../web/js/shell-svod-bar.js');
  const picked = [];
  const make = (cur) => buildSvodBar({
    getDetail: () => detailWith(THIRTY),
    getVersion: () => cur,
    onVersion: (n) => picked.push(n),
  });
  let vers = byClass(make(15), 'req-bar__vers')[0];
  vers.querySelector('[data-vers="prev"]').click();
  vers.querySelector('[data-vers="next"]').click();
  vers.querySelector('[data-vers="first"]').click();
  vers.querySelector('[data-vers="last"]').click();
  assert.deepEqual(picked, [14, 16, 1, 30]);

  // На краях кнопки выключены и выбор не двигается.
  const edge = byClass(make(30), 'req-bar__vers')[0];
  assert.equal(edge.querySelector('[data-vers="next"]').hasAttribute('disabled'), true);
  assert.equal(edge.querySelector('[data-vers="last"]').hasAttribute('disabled'), true);
  const start = byClass(make(1), 'req-bar__vers')[0];
  assert.equal(start.querySelector('[data-vers="first"]').hasAttribute('disabled'), true);
  assert.equal(start.querySelector('[data-vers="prev"]').hasAttribute('disabled'), true);
});

test('Д94: стрелки и Home/End листают все версии', async () => {
  const { buildSvodBar } = await import('../web/js/shell-svod-bar.js');
  const picked = [];
  const host = buildSvodBar({
    getDetail: () => detailWith(THIRTY),
    getVersion: () => 15,
    onVersion: (n) => picked.push(n),
  });
  const vers = byClass(host, 'req-bar__vers')[0];
  const key = (k) => {
    let prevented = false;
    vers.dispatch('keydown', {
      key: k, target: vers,
      preventDefault() { prevented = true; },
      stopPropagation() {},
    });
    return prevented;
  };
  assert.equal(key('ArrowLeft'), true);
  assert.equal(key('ArrowRight'), true);
  assert.equal(key('Home'), true);
  assert.equal(key('End'), true);
  assert.deepEqual(picked, [14, 16, 1, 30]);
  assert.equal(key('ArrowUp'), false, 'чужие клавиши не трогаем');
});
