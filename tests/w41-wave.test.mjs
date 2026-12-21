/**
 * w41-wave.test.mjs — волна 41 (1.19.0): «Что сделано» ниже описания и свёрнуто,
 * «Расход» с «Всего / Работа / Фон / Потери» виден на реальном ответе сервера,
 * версия клиентских ассетов в адресе меняется вместе с VERSION.
 *
 *   node --test tests/w41-wave.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import { installMiniDom, resetMiniDom, DOC, byClass, byData, textOf, tick } from './mini-dom.mjs';

installMiniDom();

const { createAnswer } = await import('../web/js/views/request-answer.js');
const {
  buildExecutionBlock, executionRows, executionSummary, execAttentionRank,
} = await import('../web/js/views/project.js');
const { sectionDefaults } = await import('../web/js/views/section-collapse.js');
const { createAside } = await import('../web/js/views/request-aside.js');
const { assetHref, ensureCss } = await import('../web/js/ui.js');

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const FIXTURE = JSON.parse(readFileSync(join(ROOT, 'fixtures', 'w38_project.json'), 'utf8'));
const USAGE_FIXTURE = JSON.parse(readFileSync(join(ROOT, 'fixtures', 'usage_split3_live.json'), 'utf8'));

function findAll(root, pred) {
  const out = [];
  const walk = (n) => {
    if (!n) return;
    if (n.nodeType === 1 && pred(n)) out.push(n);
    for (const c of n.childNodes || []) walk(c);
  };
  walk(root);
  return out;
}
const byAttr = (root, name, value) => findAll(root, (n) => Boolean(n.getAttribute)
  && n.getAttribute(name) !== null && (value === undefined || n.getAttribute(name) === value));

/* ── A: «Что сделано» — ниже описания, свёрнуто, внимание первым ────────── */

test('«Что сделано»: одна строка-итог, по умолчанию свёрнуто, строки не строятся', () => {
  resetMiniDom();
  const rid = 't_w41_done_collapsed';
  const node = buildExecutionBlock(FIXTURE.execution, FIXTURE, { requestId: rid });
  assert.ok(node);
  assert.equal(node.getAttribute('data-section'), 'done');
  assert.equal(node.getAttribute('data-open'), '0');
  assert.equal(node.getAttribute('data-execution'), '5');
  const text = textOf(node);
  assert.match(text, /Что сделано/);
  assert.match(text, /Сделано 1 из 5 · последнее: Выбрать рецепт холодного кофе и пропорции — Рецепт на 300 мл утверждён/);
  assert.equal(byClass(node, 'w38-exec__row').length, 0, 'строки не строятся до раскрытия');
  const body = byClass(node, 'sec__body')[0];
  assert.ok(body && body.hasAttribute('hidden'), 'тело скрыто');
  assert.equal(sectionDefaults({ status: 'done' }).done, false, 'умолчание — свёрнуто');
});

test('«Что сделано»: при раскрытии сначала не готовое/внимание, потом готовое', () => {
  resetMiniDom();
  const rid = 't_w41_done_order';
  const node = buildExecutionBlock(FIXTURE.execution, FIXTURE, { requestId: rid });
  const btn = byClass(node, 'sec__toggle')[0];
  btn.dispatch('click');
  assert.equal(node.getAttribute('data-open'), '1');
  const rows = byClass(node, 'w38-exec__row');
  assert.equal(rows.length, 5);
  const ids = rows.map((r) => r.getAttribute('data-exec-item'));
  assert.deepEqual(ids, ['t_b38a0003', 't_b38a0005', 't_b38a0004', 't_b38a0006', 't_b38a0002']);
  const ranks = rows.map((r) => {
    const chip = byAttr(r, 'data-exec-status')[0];
    return execAttentionRank(chip && chip.getAttribute('data-exec-status'));
  });
  assert.deepEqual(ranks, [0, 0, 1, 2, 3]);
  assert.equal(rows[0].getAttribute('data-exec-attention'), '1');
  assert.equal(rows[rows.length - 1].getAttribute('data-exec-attention'), null);
  assert.match(textOf(rows[0]), /Стоит/);
});

test('«Что сделано»: выбор человека запоминается (localStorage, как у остальных блоков)', () => {
  resetMiniDom();
  const rid = 't_w41_done_memory';
  try { localStorage.removeItem('teamroom.sections.' + rid); } catch { /* ignore */ }
  const first = buildExecutionBlock(FIXTURE.execution, FIXTURE, { requestId: rid });
  byClass(first, 'sec__toggle')[0].dispatch('click');
  assert.equal(first.getAttribute('data-open'), '1');
  const saved = localStorage.getItem('teamroom.sections.' + rid) || '';
  assert.match(saved, /"done":true/);
  const second = buildExecutionBlock(FIXTURE.execution, FIXTURE, { requestId: rid });
  assert.equal(second.getAttribute('data-open'), '1', 'раскрытость пережила пересборку');
});

test('строка-итог: «Сделано N из M · последнее: …» и без готовых — последняя в списке', () => {
  const noDone = executionSummary({
    total: 2, done: 0,
    items: [{ title: 'Первая', status: 'working' }, { title: 'Вторая', status: 'blocked' }],
  });
  assert.equal(noDone, 'Сделано 0 из 2 · последнее: Вторая');
  const onlyDone = executionSummary({
    total: 2, done: 2,
    items: [
      { title: 'Старая', status: 'done', result_short: 'готово' },
      { title: 'Новая', status: 'accepted', result_short: 'принято' },
    ],
  });
  assert.equal(onlyDone, 'Сделано 2 из 2 · последнее: Новая — принято');
  assert.deepEqual(executionRows([
    { id: 'a', status: 'done' }, { id: 'b', status: 'failed' }, { id: 'c', status: 'working' },
  ]).map((x) => x.id), ['b', 'c', 'a']);
});

test('свод: «Что сделано» стоит НИЖЕ описательной части (тела свода)', () => {
  resetMiniDom();
  const detail = {
    id: 't_w41_place',
    room: 'cafe',
    status: 'done',
    open_questions: [], next_steps: [], decisions: [], tree: [],
    answers: { summary: {} },
    synthesis: {
      state: 'ready', version: 1, at: 1700000000,
      text_md: '## Коротко\n\nГотово: линия запущена.\n\n## Что важно\n\nОтчёт собран, сроки соблюдены.',
      author: 'team-director',
    },
    execution: FIXTURE.execution,
  };
  const R = {
    ctx: { api: { async post() { return { ok: true }; }, async get() { return {}; } }, toast() {}, room: { id: 'cafe' }, navigate() {} },
    rid: detail.id, roomId: 'cafe', state: { version: null },
    get detail() { return detail; }, async refresh() {}, render() {}, cloneRequest() {},
  };
  const { buildAnswer } = createAnswer(R);
  const card = buildAnswer();
  const bodyIdx = card.childNodes.findIndex((n) => n && n.nodeType === 1 && String(n.getAttribute('class') || '').includes('req-answer__body'));
  const execIdx = card.childNodes.findIndex((n) => n && n.nodeType === 1 && n.getAttribute('data-section') === 'done');
  assert.ok(bodyIdx >= 0, 'тело свода на месте');
  assert.ok(execIdx >= 0, 'блок «Что сделано» на месте');
  assert.ok(execIdx > bodyIdx, '«Что сделано» ниже описания');
  const exec = card.childNodes[execIdx];
  assert.equal(exec.getAttribute('data-open'), '0', 'свёрнут по умолчанию');
  assert.match(textOf(exec), /Сделано 1 из 5 · последнее: /);
  assert.doesNotMatch(textOf(card), /\bnull\b|\bundefined\b/);
});

/* ── B: «Расход» на реальном ответе сервера (split3) ────────────────────── */

test('«Расход»: на реальном ответе сервера с split3 блок «Всего / Работа / Фон / Потери» виден в DOM', () => {
  resetMiniDom();
  const detail = USAGE_FIXTURE;
  assert.ok(detail.usage && detail.usage.split3, 'в фикстуре есть split3 из ответа сервера');
  const R = {
    ctx: { api: { async get() { return {}; }, async post() { return { ok: true }; } }, toast() {}, room: { id: detail.room } },
    rid: detail.id, roomId: detail.room, detail,
    async refresh() {}, render() {},
  };
  const { buildAside } = createAside(R);
  const aside = buildAside();
  const spend = byAttr(aside, 'data-spend3')[0];
  assert.ok(spend, 'блок разбивки расхода есть в DOM');
  assert.equal(spend.hasAttribute('hidden'), false, 'блок не скрыт');
  assert.equal(spend.getAttribute('data-spend3'), '1');
  const txt = textOf(spend);
  assert.match(txt, /Всего: 460 349 764 токена · \$46\.16/);
  assert.match(txt, /Работа/);
  assert.match(txt, /Фон/);
  assert.match(txt, /Потери/);
  assert.match(txt, /28 %/);
  assert.match(txt, /64 %/);
  assert.match(txt, /8 %/);
  const rows = byAttr(spend, 'data-spend-row');
  assert.deepEqual(rows.map((r) => r.getAttribute('data-spend-row')), ['work', 'background', 'losses']);
  const table = byAttr(aside, 'data-usage-table')[0];
  assert.ok(table, 'таблица расхода собрана');
  assert.match(textOf(table), /Расход/);
  assert.doesNotMatch(textOf(aside), /\bnull\b|\bundefined\b/);
  assert.doesNotMatch(textOf(aside), /запрос/i);
});

/* ── B: версия клиентских ассетов в адресе ───────────────────────────────── */

test('адрес ассета получает ?v=<версия> из метки сервера; без метки — как был', () => {
  resetMiniDom();
  assert.equal(assetHref('css/w38.css'), 'css/w38.css');
  const meta = DOC.createElement('meta');
  meta.setAttribute('name', 'asset-version');
  meta.setAttribute('content', '1.19.0');
  DOC.body.appendChild(meta);
  try {
    assert.equal(assetHref('css/w38.css'), 'css/w38.css?v=1.19.0');
    assert.equal(assetHref('js/views/usage-table.js'), 'js/views/usage-table.js?v=1.19.0');
    assert.equal(assetHref('https://example.test/x.js'), 'https://example.test/x.js');
    assert.equal(assetHref('css/x.css?v=old'), 'css/x.css?v=old');
  } finally {
    DOC.body.removeChild(meta);
  }
});

test('ensureCss подключает стиль с версией в адресе', async () => {
  resetMiniDom();
  const head = DOC.createElement('head');
  DOC.head = head;
  const meta = DOC.createElement('meta');
  meta.setAttribute('name', 'asset-version');
  meta.setAttribute('content', '1.19.0');
  DOC.body.appendChild(meta);
  try {
    const ready = ensureCss('css/w41-probe.css');
    const link = findAll(head, (n) => n.localName === 'link')[0];
    assert.ok(link, 'ссылка на стиль добавлена');
    assert.equal(link.getAttribute('href'), 'css/w41-probe.css?v=1.19.0');
    link.dispatch('load');
    await ready;
  } finally {
    delete DOC.head;
    DOC.body.removeChild(meta);
  }
});
