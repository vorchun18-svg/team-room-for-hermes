/**
 * w35-fix2-client.test.mjs — доводчик клиента волны 35.
 *
 *   * на узком экране у отчёта есть свёрнутое «Содержание» (details/summary,
 *     кнопка не ниже 44 px по CSS) — каждый пункт прокручивает к разделу и НЕ
 *     меняет адрес тем же обработчиком, что и широкое оглавление (Д84);
 *   * плашка «Построен по» показывает мелкую пометку, только когда сервер
 *     прислал `built_from.clean = false`; поля нет — метки нет;
 *   * в видимых строках словаря интерфейса нет слова «запрос» (только «задача»).
 *
 * DOM — tests/mini-dom.mjs. Ширины и раскрытие details проверяются в Chromium
 * на копии данных (см. docs/status/w35-fix2.md).
 */

import test from 'node:test';
import assert from 'node:assert/strict';

import { installMiniDom, resetMiniDom, findAll } from './mini-dom.mjs';

installMiniDom();
globalThis.Node = (await import('./mini-dom.mjs')).MiniEl;
globalThis.location = { hash: '#/room/cafe/request/t_cafe0001' };

const { renderReport } = await import('../web/js/report/index.js');
const { renderReportEmbed } = await import('../web/js/views/report-embed.js');
const { sourceOf } = await import('../web/js/views/report-result.js');
const RU = await import('../web/js/text-ru.js');

const tick = (ms = 40) => new Promise((r) => setTimeout(r, ms));

function fire(report, type, target, extra = {}) {
  const ev = { target, ...extra };
  ev.preventDefault = () => { ev.defaultPrevented = true; ev.prevented = (ev.prevented || 0) + 1; };
  report.dispatch(type, ev);
  return ev;
}

const SPEC = {
  title: 'Отчёт по результату',
  blocks: [
    { type: 'heading', level: 2, text: 'Первый раздел' },
    { type: 'heading', level: 2, text: 'Второй раздел' },
    { type: 'heading', level: 2, text: 'Третий раздел' },
  ],
};

function mountReport(spec = SPEC) {
  const host = document.createElement('div');
  document.body.appendChild(host);
  renderReport(host, spec);
  const report = host.querySelector('.report');
  assert.ok(report, 'отчёт отрисован');
  return { host, report };
}

test('W35-fix2: свёрнутое «Содержание» есть и каждый пункт не меняет адрес', () => {
  const { report } = mountReport();
  const compact = report.querySelector('.report__toc-compact');
  assert.ok(compact, 'блок «Содержание» есть в отчёте');
  assert.equal(compact.localName, 'details', 'это свёрнутый details, а не ещё одно оглавление');
  const summary = compact.querySelector('summary');
  assert.ok(summary, 'у блока есть кнопка-summary');
  assert.equal(summary.className, 'report__toc-compact__btn');
  assert.match(String(summary.textContent), /Содержание/);

  const links = compact.querySelectorAll('a');
  assert.equal(links.length, 3, 'в «Содержании» те же три пункта');
  links.forEach((link, i) => {
    const id = 'rb-sec-' + i;
    const section = report.querySelector('#' + id);
    assert.ok(section, 'секция ' + id + ' есть');
    assert.equal(link.getAttribute('href'), '#' + id);
    const before = globalThis.location.hash;
    const ev = fire(report, 'click', link);
    assert.equal(ev.prevented, 1, 'переход по якорю отменён');
    assert.equal(globalThis.location.hash, before, 'адрес не изменился');
    assert.equal(section.scrolledIntoView, true, 'секция прокручена');
    assert.equal(document.activeElement, section, 'фокус на секции');
  });
});

test('W35-fix2: один заголовок — «Содержание» не показываем (нечего открывать)', () => {
  const { report } = mountReport({
    title: 'Короткий отчёт',
    blocks: [{ type: 'heading', level: 2, text: 'Единственный раздел' }],
  });
  assert.equal(report.querySelector('.report__toc-compact'), null);
});

function readyPayload(extra = {}) {
  return {
    state: 'ready',
    source: { kind: 'file', label: 'Меню кофейни', path: 'C:/RoomData/materials/menu.md' },
    report: {
      id: 'r-cafe', title: 'Отчёт по задаче: меню кофейни',
      tabs: [{ title: 'Что получилось', blocks: [{ type: 'text', md: 'Меню собрано.' }] }],
      built_from: {
        kind: 'file', label: 'Меню кофейни', path: 'C:/RoomData/materials/menu.md',
        hash: 'abc', clean: false,
      },
    },
    question: null, why: '', explain: '',
    ...extra,
  };
}

function makeApi(payload) {
  const list = Array.isArray(payload) ? payload : [payload];
  let i = 0;
  return {
    get: async () => list[Math.min(i++, list.length - 1)],
    post: async () => ({}),
  };
}

/** Кнопка по data-action — та же находка, что в w35-c-report.test.mjs. */
function buttonByAction(root, action) {
  return findAll(root, 'button').find((el) => el.getAttribute('data-action') === action) || null;
}

test('W35-fix2: built_from.clean=false даёт мелкую пометку о черновике', async () => {
  resetMiniDom();
  const el = renderReportEmbed({ id: 't_cafe0001', room: 'cafe' }, {
    api: makeApi(readyPayload()), room: { id: 'cafe' }, toast: () => {}, renderKit: () => {},
  });
  await tick();
  const note = el.querySelector('[data-report-draft]');
  assert.ok(note, 'пометка о черновых заметках показана');
  assert.match(String(note.textContent), /черновые пометки/i);
  assert.match(String(note.textContent), /можно выбрать другой результат/);
});

test('W35-fix2: нет поля clean — нет метки; clean=true — тоже нет', async () => {
  for (const clean of [undefined, true]) {
    resetMiniDom();
    const p = readyPayload();
    if (clean === undefined) delete p.report.built_from.clean;
    else p.report.built_from.clean = true;
    const el = renderReportEmbed({ id: 't_cafe0002', room: 'cafe' }, {
      api: makeApi(p), room: { id: 'cafe' }, toast: () => {}, renderKit: () => {},
    });
    await tick();
    assert.equal(el.querySelector('[data-report-draft]'), null,
      'метки нет при clean=' + String(clean));
  }
});

test('W35-fix2: sourceOf берёт clean из built_from, не теряя остальное', () => {
  const p = readyPayload();
  const src = sourceOf(p);
  assert.equal(src.clean, false);
  assert.equal(src.label, 'Меню кофейни');
  assert.equal(src.kind, 'file');
  assert.equal(sourceOf({ source: { kind: 'spec', label: 'Строка ТЗ' }, report: null }).clean, null);
  assert.equal(sourceOf({ source: { kind: 'spec', label: 'Строка ТЗ', clean: true },
    report: { built_from: { clean: false } } }).clean, true, 'выбранный источник главнее');
});

test('W35-fix2: в видимых строках интерфейса нет слова «запрос»', () => {
  const bad = [];
  const walk = (value, path) => {
    if (typeof value === 'string') {
      if (/запрос/i.test(value)) bad.push(path + ': ' + value.slice(0, 90));
      return;
    }
    if (Array.isArray(value)) { value.forEach((v, i) => walk(v, path + '[' + i + ']')); return; }
    if (value && typeof value === 'object') {
      for (const [k, v] of Object.entries(value)) walk(v, path + '.' + k);
    }
  };
  for (const [name, value] of Object.entries(RU)) walk(value, name);
  assert.deepEqual(bad, [], 'видимые строки говорят «задача», а не «запрос»');
});

test('W35-fix2: после ответа карточка-вопрос не остаётся (дубль вопроса)', async () => {
  resetMiniDom();
  const ask = {
    state: 'ask', source: null, report: null,
    question: {
      text: 'Что считать результатом этой задачи?',
      hint: 'Отчёт строится по результату, а не по ходу работы.',
      candidates: [{ kind: 'spec', label: 'Строка ТЗ', path: null }],
    },
    why: '', explain: '',
  };
  const ready = readyPayload({ source: { kind: 'spec', label: 'Строка ТЗ', path: null } });
  ready.report.built_from = { kind: 'spec', label: 'Строка ТЗ', path: null, hash: 'x' };
  const api = makeApi([ask, ready]);
  const el = renderReportEmbed({ id: 't_w35fix_ask', room: 'cafe' }, {
    api, room: { id: 'cafe' }, toast: () => {}, renderKit: () => {},
  });
  await tick();
  assert.ok(el.querySelector('.rp-pick[data-report-ask="1"]'), 'вопрос показан');
  const ta = el.querySelector('.rp-pick__input');
  ta.value = 'Меню кофейни и план закупок';
  ta.dispatch('input');
  buttonByAction(el, 'report-send-answer').click();
  await tick(160);
  assert.equal(el.querySelector('.rp-pick[data-report-ask="1"]'), null,
    'после ответа карточка-вопрос не дублируется под отчётом');
  assert.ok(el.querySelector('[data-report-source]'), 'отчёт показан');
});

test('W35-fix2: «Содержание» не рисуется для отчёта без заголовков', () => {
  const { report } = mountReport({ title: 'Пусто', blocks: [] });
  assert.equal(findAll(report, '.report__toc-compact').length, 0);
});
