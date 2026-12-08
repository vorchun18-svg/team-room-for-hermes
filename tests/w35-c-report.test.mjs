/**
 * w35-c-report.test.mjs — экран отчёта по результату (Д85, волна 35).
 *
 * Проверяем то, что видит человек:
 *   * плашка «Построен по: …» и путь источника;
 *   * «Это не тот результат» → кандидаты → report_set_source → перерисовка;
 *   * state=ask — вопрос «Что считать результатом» с кандидатами и полем;
 *   * процессные вкладки не рисуются, даже если пришли от старого сервера;
 *   * state=none и ошибка — понятный русский текст, а не «такой страницы нет».
 *
 * DOM — tests/mini-dom.mjs; рендерер reportkit подменён `ctx.renderKit`, чтобы
 * тест проверял именно спецификацию, которую получает отрисовка.
 */

import test from 'node:test';
import assert from 'node:assert/strict';

import { installMiniDom, resetMiniDom, findAll } from './mini-dom.mjs';

installMiniDom();

const { h } = await import('../web/js/util.js');
const { renderReportEmbed } = await import('../web/js/views/report-embed.js');

const tick = (ms = 40) => new Promise((r) => setTimeout(r, ms));

function elements(root) {
  return findAll(root, '*');
}

function buttonByText(root, text) {
  return elements(root).find((el) => el.localName === 'button'
    && String(el.textContent || '').includes(text)) || null;
}

function buttonByAction(root, action) {
  return elements(root).find((el) => el.localName === 'button'
    && el.getAttribute('data-action') === action) || null;
}

/** API-заглушка: GET отдаёт сценарии по порядку, POST пишет вызовы. */
function makeApi(scenarios, posts = []) {
  let i = 0;
  return {
    posts,
    get: async () => scenarios[Math.min(i++, scenarios.length - 1)],
    post: async (url, body) => { posts.push({ url, body }); return {}; },
  };
}

/** Рендерер-заглушка: пишет в DOM заголовки вкладок, которые ему дали. */
function makeRenderer(seen) {
  return (holder, spec) => {
    seen.push(spec);
    for (const block of spec.blocks || []) {
      for (const tab of block.tabs || []) {
        holder.appendChild(h('div', { class: 'tab-title' }, tab.title));
      }
    }
  };
}

const READY = {
  state: 'ready',
  source: { kind: 'file', label: 'Смета доставки', path: 'C:/data/rooms/cafe/result/smeta.md' },
  report: {
    id: 'r-smeta', title: 'Отчёт по задаче: смета доставки',
    tabs: [
      { title: 'Что получилось', blocks: [{ type: 'text', md: 'Доставка посчитана.' }] },
      { title: 'Решения', blocks: [{ type: 'text', md: 'Два перевозчика.' }] },
      { title: 'Этапы', blocks: [{ type: 'text', md: 'Этап 1.' }] },
      { title: 'Кто чем занят', blocks: [{ type: 'text', md: 'Бухгалтер.' }] },
      { title: 'Вопросы', blocks: [{ type: 'text', md: 'Вопрос про скидку.' }] },
      { title: 'Ход работы', blocks: [{ type: 'text', md: 'Совещание.' }] },
      { title: 'Файлы-процесс', blocks: [{ type: 'text', md: 'Логи.' }] },
    ],
  },
  question: null,
  why: '',
  explain: '',
};

test('W35-C: плашка «Построен по» и только вкладки результата', async () => {
  resetMiniDom();
  const api = makeApi([READY]);
  const seen = [];
  const el = renderReportEmbed({ id: 't_w35c_ready', room: 'cafe' }, {
    api, room: { id: 'cafe' }, toast: () => {}, renderKit: makeRenderer(seen),
  });
  assert.ok(el, 'блок отчёта собран');
  await tick();

  const text = String(el.textContent);
  assert.match(text, /Построен по/);
  assert.match(text, /Смета доставки/);
  assert.match(text, /smeta\.md/, 'путь источника виден мелко');
  assert.match(text, /отчёт о результате задачи, а не о ходе работы/i);
  assert.equal(/запрос/i.test(text), false, 'слова «запрос» в видимом тексте нет');
  assert.equal(/Такой страницы нет/.test(text), false);

  assert.equal(seen.length, 1, 'рендерер получил одну спецификацию');
  const tabs = seen[0].blocks.flatMap((b) => b.tabs || []);
  assert.deepEqual(tabs.map((t) => t.title), ['Что получилось'],
    'процессные вкладки вычищены до отрисовки');
  assert.equal((text.match(/Ход работы/g) || []).length, 1,
    '«Ход работы» встречается только в объяснении, а не как вкладка');
});

test('W35-C: «Это не тот результат» → кандидат → report_set_source → перерисовка', async () => {
  resetMiniDom();
  const next = {
    ...READY,
    state: 'ready',
    source: { kind: 'spec', label: 'Строка ТЗ', path: null },
    report: { ...READY.report, title: 'Отчёт по строке ТЗ' },
  };
  const api = makeApi([READY, next]);
  const seen = [];
  const el = renderReportEmbed({
    id: 't_w35c_source', room: 'cafe',
    picture: { key_files: [{ kind: 'file', title: 'Смета доставки', path: 'C:/data/rooms/cafe/result/smeta.md' }] },
  }, { api, room: { id: 'cafe' }, toast: () => {}, renderKit: makeRenderer(seen) });
  await tick();

  const open = buttonByAction(el, 'report-not-this');
  assert.ok(open, 'кнопка «Это не тот результат» есть');
  open.click();
  await tick(10);

  const text = String(el.textContent);
  assert.match(text, /Что считать результатом/);
  assert.match(text, /Строка ТЗ/);
  assert.match(text, /Итоговый свод/);
  assert.match(text, /Смета доставки/, 'файл из «Картины результата» — кандидат');
  assert.ok(el.querySelector('.rp-pick__input'), 'поле «что считать» есть');

  const cand = elements(el).find((n) => n.classList.contains('rp-pick__item')
    && n.getAttribute('data-path') === 'C:/data/rooms/cafe/result/smeta.md');
  assert.ok(cand, 'кандидат-файл отрисован');
  cand.click();
  buttonByAction(el, 'report-rebuild').click();
  await tick(120);

  assert.equal(api.posts.length, 1, 'ушло одно действие');
  assert.equal(api.posts[0].body.action, 'report_set_source');
  assert.equal(api.posts[0].body.kind, 'file');
  assert.equal(api.posts[0].body.path, 'C:/data/rooms/cafe/result/smeta.md');

  const after = String(el.textContent);
  assert.match(after, /Отчёт по строке ТЗ/, 'отчёт перерисован после выбора');
  const bar = el.querySelector('[data-report-source]');
  assert.ok(bar, 'плашка источника на месте');
});

test('W35-C: state=ask — вопрос, кандидаты и общее поле с диктовкой', async () => {
  resetMiniDom();
  const ask = {
    state: 'ask',
    source: null,
    report: null,
    question: {
      text: 'В ТЗ не указано, что будет результатом.',
      candidates: [
        { kind: 'spec', label: 'Строка ТЗ', path: null },
        { kind: 'file', label: 'Смета доставки', path: 'C:/data/rooms/cafe/result/smeta.md' },
      ],
    },
    why: '', explain: '',
  };
  const ready = { ...READY, source: { kind: 'spec', label: 'Строка ТЗ', path: null } };
  const api = makeApi([ask, ready]);
  const seen = [];
  const el = renderReportEmbed({ id: 't_w35c_ask', room: 'cafe' }, {
    api, room: { id: 'cafe' }, toast: () => {}, renderKit: makeRenderer(seen),
  });
  await tick();

  const text = String(el.textContent);
  assert.match(text, /Что считать результатом этой задачи\?/);
  assert.match(text, /Смета доставки/);
  const ta = el.querySelector('.rp-pick__input');
  assert.ok(ta, 'поле «Написать, что считать результатом» есть');
  assert.equal(ta.getAttribute('data-field-hint'), 'Своими словами: что должно получиться. Текст станет источником отчёта.');
  assert.ok(buttonByText(el, 'Построить отчёт'), 'кнопка «Построить отчёт» есть');

  ta.value = 'Смета доставки за неделю, с двумя маршрутами';
  ta.dispatch('input');
  buttonByAction(el, 'report-send-answer').click();
  await tick(120);

  assert.equal(api.posts.length, 1);
  assert.equal(api.posts[0].body.action, 'report_ask_answer');
  assert.equal(api.posts[0].body.text, 'Смета доставки за неделю, с двумя маршрутами');

  const after = String(el.textContent);
  assert.match(after, /Построен по/, 'после ответа показан отчёт по результату');
  assert.match(after, /Строка ТЗ/);
});

test('W35-C: состояние none — объяснение и «Построить отчёт», без «страницы нет»', async () => {
  resetMiniDom();
  const api = makeApi([{ state: 'none', source: null, report: null, question: null, why: 'Результата ещё нет.', explain: '' }]);
  const el = renderReportEmbed({ id: 't_w35c_none', room: 'cafe' }, {
    api, room: { id: 'cafe' }, toast: () => {}, renderKit: () => {},
  });
  await tick();
  const text = String(el.textContent);
  assert.match(text, /Отчёта по результату пока нет/);
  assert.match(text, /Построить отчёт/);
  assert.equal(/Такой страницы нет/.test(text), false);
});

test('W35-C: ошибка загрузки — понятный текст, а не «страницы нет»', async () => {
  resetMiniDom();
  const api = {
    get: async () => { throw Object.assign(new Error('Сервер не ответил'), { code: 'engine_error' }); },
    post: async () => ({}),
  };
  const el = renderReportEmbed({ id: 't_w35c_err', room: 'cafe' }, {
    api, room: { id: 'cafe' }, toast: () => {}, renderKit: () => {},
  });
  await tick();
  const text = String(el.textContent);
  assert.match(text, /не загрузился/);
  assert.equal(/Такой страницы нет/.test(text), false);
});

test('W35-C: отчёт только про процесс — словами и «Построить отчёт»', async () => {
  resetMiniDom();
  const process = {
    ...READY,
    report: {
      ...READY.report,
      tabs: [
        { title: 'Решения', blocks: [{ type: 'text', md: 'x' }] },
        { title: 'Ход работы', blocks: [{ type: 'text', md: 'y' }] },
      ],
    },
  };
  const api = makeApi([process]);
  const seen = [];
  const el = renderReportEmbed({ id: 't_w35c_process', room: 'cafe' }, {
    api, room: { id: 'cafe' }, toast: () => {}, renderKit: makeRenderer(seen),
  });
  await tick();
  const text = String(el.textContent);
  assert.match(text, /В прежнем отчёте был только ход работы/);
  assert.match(text, /Построить отчёт/);
  assert.equal(seen.length, 0, 'рендерер не вызывался: рисовать нечего');
});
