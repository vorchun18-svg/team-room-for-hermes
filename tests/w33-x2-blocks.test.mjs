/**
 * w33-x2-blocks.test.mjs — пакет X2 волны 33: точечное обновление страницы задачи (Д63).
 *
 * Что проверяем:
 *   * отпечаток блока считается по данным и не зависит от порядка ключей;
 *   * опрос с теми же данными → 0 пересобранных блоков, узлы те же;
 *   * изменился один блок → пересобран только он, карта/план остались те же;
 *   * блок, которого нет по данным (`null`), не запоминается: появится — соберётся;
 *   * request.js действительно строит карту, «ТЗ и план» и свод через отпечатки
 *     и сбрасывает кэш при выходе со страницы.
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

import { installMiniDom, resetMiniDom, DOC, byClass } from './mini-dom.mjs';

installMiniDom();

const { createBlockCache, blockSignature } = await import('../web/js/views/request-block-cache.js');
const { applyLivePatch } = await import('../web/js/live-patch.js');
const { h } = await import('../web/js/util.js');

const read = (rel) => readFileSync(new URL('../' + rel, import.meta.url), 'utf8');

/* ─────────────────────────────────────────────────── 1. отпечаток данных */

test('отпечаток блока не зависит от порядка ключей и пропускает undefined', () => {
  const a = blockSignature({ id: 't_1', tree: [{ id: 'n1', status: 'open' }], extra: undefined });
  const b = blockSignature({ tree: [{ status: 'open', id: 'n1' }], id: 't_1' });
  assert.equal(a, b);
  assert.notEqual(a, blockSignature({ id: 't_1', tree: [] }));
});

/* ─────────────────────────────────────────── 2. опрос с теми же данными */

function buildPage(detail, cache, calls) {
  const root = DOC.createElement('div');
  root.className = 'req';
  const map = cache.slot('map', [detail.id, detail.tree], () => {
    calls.map += 1;
    return h('div', { class: 'task-map', 'data-block': 'map' }, 'узлов: ' + detail.tree.length);
  });
  const svod = cache.slot('svod', [detail.synthesis, detail.status], () => {
    calls.svod += 1;
    return h('div', { class: 'req-answer', 'data-block': 'svod' }, detail.synthesis.text_md);
  });
  root.append(map, svod);
  return root;
}

/** Один опрос: собрать страницу и сверить с живой (как render() в request.js). */
function poll(live, detail, cache, calls) {
  return applyLivePatch(live, buildPage(detail, cache, calls));
}

function sample(extra = {}) {
  return {
    id: 't_1000a001',
    status: 'working',
    synthesis: { text_md: 'Собрано: три котировки и смета.' },
    tree: [{ id: 'n1', status: 'done' }, { id: 'n2', status: 'open' }],
    ...extra,
  };
}

test('тот же ответ опроса: ни один блок не пересобран, узлы те же', () => {
  const cache = createBlockCache();
  const calls = { map: 0, svod: 0 };
  // Живой корень страницы — как  в request.js: сверка идёт страница-в-страницу.


  const page = buildPage(sample(), cache, calls);
  const mapBefore = byClass(page, 'task-map')[0];
  const svodBefore = byClass(page, 'req-answer')[0];

  const st = poll(page, sample(), cache, calls);
  assert.equal(calls.map, 1, 'карта собрана один раз');
  assert.equal(calls.svod, 1, 'свод собран один раз');
  assert.equal(st.replaced, 0, 'ни одного пересоздания узлов');

  poll(page, sample(), cache, calls);
  assert.equal(calls.map, 1, 'после второго опроса карта не пересобиралась');
  assert.equal(calls.svod, 1, 'после второго опроса свод не пересобирался');
  assert.equal(byClass(page, 'task-map')[0], mapBefore, 'узел карты тот же (масштаб цел)');
  assert.equal(byClass(page, 'req-answer')[0], svodBefore, 'узел свода тот же (поле ввода цело)');
  assert.deepEqual(cache.changes(), [], 'пересобранных блоков нет');
});

test('изменился один блок: пересобран только он, карта не тронута', () => {
  const cache = createBlockCache();
  const calls = { map: 0, svod: 0 };
  // Живой корень страницы — как  в request.js: сверка идёт страница-в-страницу.

  const page = buildPage(sample(), cache, calls);
  const mapBefore = byClass(page, 'task-map')[0];

  // Сервер отдал новый свод; дерево и карта те же.
  const changed = sample({ synthesis: { text_md: 'Собрано: котировки, смета и договор.' } });
  poll(page, changed, cache, calls);

  assert.equal(calls.svod, 2, 'свод пересобран — данные изменились');
  assert.equal(calls.map, 1, 'карта не пересобиралась');
  assert.equal(byClass(page, 'task-map')[0], mapBefore, 'узел карты сохранён');
  assert.deepEqual(cache.changes(), ['svod'], 'пересобран ровно один блок');
  assert.match(byClass(page, 'req-answer')[0].textContent, /договор/);
});

/* ─────────────────────────────────────────── 3. блок, которого ещё нет */

test('нет данных — блок не запоминается; данные появились — собирается', () => {
  const cache = createBlockCache();
  const calls = { report: 0 };
  const first = cache.take('report', [null], () => { calls.report += 1; return null; });
  assert.equal(first, null);
  assert.equal(cache.size(), 0, 'пустой блок в кэше не держим');

  const el = cache.take('report', ['есть'], () => { calls.report += 1; return h('div', { class: 'rep' }); });
  assert.ok(el);
  assert.equal(calls.report, 2);
});

test('сброс кэша: другая задача начинает с чистого листа', () => {
  const cache = createBlockCache();
  const calls = { map: 0, svod: 0 };
  buildPage(sample(), cache, calls);
  cache.reset();
  assert.equal(cache.size(), 0);
  buildPage(sample({ id: 't_2000b002' }), cache, calls);
  assert.equal(calls.map, 2, 'после сброса карта собрана заново');
});

/* ───────────────────────────────────── 4. страница задачи использует кэш */

test('request.js: карта, план/ТЗ и свод строятся по отпечатку, кэш сбрасывается', () => {
  const js = read('web/js/views/request.js');
  assert.match(js, /createBlockCache\(/);
  assert.match(js, /block\('map'/, 'карта — через отпечаток');
  assert.match(js, /block\('plan'/, '«ТЗ и план» — через отпечаток');
  assert.match(js, /block\('svod'/, 'свод — через отпечаток');
  assert.match(js, /blocks\.reset\(\)/, 'при выходе кэш сбрасывается');
  assert.match(js, /POLL_ACTIVE = 5000/, 'опрос остаётся 5 с');
  // Механизм сохранения фокуса и прокрутки при правке страницы не отключён.
  assert.match(js, /applyLivePatch\(root, next/);
  assert.match(js, /captureSnapshot\(root, document\)/);
});

resetMiniDom();
