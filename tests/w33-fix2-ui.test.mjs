/**
 * w33-fix2-ui.test.mjs — доводчик волны 33: P2-1 и P2-2 из отчёта QA.
 *
 * P2-1. Точка «есть новая реакция» стояла на вкладке «От вас нужно» с классом
 *       `tab__count` — то есть ИЗОБРАЖАЛА счётчик вкладки, и число дел
 *       (`count-pill--you`) с экрана пропадало. Теперь точка стоит рядом, а
 *       число дел остаётся: число на вкладке = числу дел в задаче.
 * P2-2. «Превратить файл в отчёт» жила только в ветке «отчёта ещё нет».
 *       Теперь у готового отчёта есть «Дополнить файлом», а неудачный импорт
 *       не стирает уже построенный отчёт.
 *
 * DOM — мини-DOM из tests/fake-dom.mjs, браузер не нужен; модель не вызывается.
 */

import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

import { installFakeDom, uninstallFakeDom } from './fake-dom.mjs';

const ROOT = new URL('../', import.meta.url);
const read = (rel) => readFileSync(new URL(rel, ROOT), 'utf8');

/** Все элементы поддерева (без текстовых узлов). */
function elements(node) {
  const out = [];
  const walk = (n) => {
    for (const child of n.childNodes || []) {
      if (child.nodeType !== 1) continue;
      out.push(child);
      walk(child);
    }
  };
  walk(node);
  return out;
}

function buttonByText(node, text) {
  return elements(node).find((el) => String(el.tagName).toLowerCase() === 'button'
    && String(el.textContent || '').includes(text)) || null;
}

const tick = (ms = 40) => new Promise((r) => setTimeout(r, ms));

/* ─────────────────────────────── P2-1: число на вкладке «От вас нужно» */

test('P2-1: метка реакции — точка рядом с числом, а не вместо числа', async () => {
  installFakeDom();
  try {
    const reaction = await import('../web/js/views/reaction-notice.js');
    const { h } = await import('../web/js/util.js');
    reaction.resetReactionState();
    reaction.ingestSummary({
      rooms: [{
        id: 'cafe',
        reactions_unseen: 2,
        last_reaction_at: 1762800300,
        reactions: { t_a1b2c3d4: { count: 2, last_at: 1762800300 } },
      }],
    });

    const dot = reaction.reactionTabBadge('cafe');
    assert.ok(dot, 'есть новые реакции — метка построена');
    assert.equal(dot.classList.contains('tab__count'), false,
      'точка не выдаёт себя за счётчик вкладки');
    assert.ok(dot.classList.contains('reaction-badge--dot'), 'это по-прежнему точка');
    assert.equal(dot.textContent, '', 'число реакций на вкладке не печатается');

    // Вкладка собрана так же, как в app.js: подпись, число дел, метка реакции.
    const pill = h('span', { class: 'tab__count count-pill count-pill--you' }, '1');
    const tab = h('a', { class: 'tab', href: '#/room/cafe/backlog' },
      'От вас нужно', pill, dot);

    const counters = elements(tab).filter((el) => el.classList.contains('tab__count'));
    assert.equal(counters.length, 1, 'на вкладке ровно один счётчик');
    assert.equal(counters[0].textContent, '1', 'число на вкладке = числу дел, ждущих вас');
    assert.ok(elements(tab).includes(dot), 'точка осталась рядом с числом');
    assert.match(String(tab.textContent), /От вас нужно\s*1/, 'человек видит «От вас нужно 1»');
  } finally {
    uninstallFakeDom();
  }
});

test('P2-1: в разметке шапки число дел строится до метки реакции', () => {
  const app = read('web/js/app.js');
  const pill = app.indexOf('count-pill count-pill--you');
  const badge = app.indexOf('reactionTabBadge(room.id)');
  assert.ok(pill > 0 && badge > pill, 'сначала число дел, затем точка реакции');
  // Счётчик вкладки — единственный владелец класса tab__count в шапке.
  assert.equal((app.match(/'tab__count /g) || []).length, 2,
    'tab__count ставится только двум числам вкладки (есть данные / нет данных)');
  const notice = read('web/js/views/reaction-notice.js');
  assert.ok(!/className = 'tab__count/.test(notice),
    'метка реакции больше не перезаписывает className общего узла .tab__count');
});

test('P2-1: точка видима без класса tab__count (свой размер и display)', () => {
  const css = read('web/css/reaction-notice.css');
  assert.match(css, /\.reaction-badge--dot \{[^}]*display: inline-block;/,
    'точка получает display сама, а не от .tab__count');
  assert.match(css, /\.reaction-badge--dot \{[^}]*width: 8px; height: 8px;/);
});

/* ─────────────────── P2-2: «Дополнить файлом» у готового отчёта */

const READY = {
  state: 'ready',
  source: { kind: 'spec', label: 'Строка ТЗ', path: null },
  report: {
    kind: 'html',
    title: 'Отчёт «План запуска»',
    source: 'built',
    path: 'C:/teamroom/rooms/cafe/reports/plan.html',
    url: 'file:///C:/teamroom/rooms/cafe/reports/plan.html',
  },
};

test('P2-2 (W35): у готового отчёта есть плашка «Построен по» и «Это не тот результат»', async () => {
  installFakeDom();
  try {
    const { renderReportEmbed } = await import('../web/js/views/report-embed.js');
    const api = {
      get: async () => READY,
      post: async () => ({}),
    };
    const el = renderReportEmbed({ id: 't_a1b2c3d4', room: 'cafe' },
      { api, room: { id: 'cafe' }, toast: () => {} });
    assert.ok(el, 'блок отчёта собран');
    await tick();

    const text = String(el.textContent);
    assert.match(text, /Отчёт «План запуска»/, 'готовый отчёт показан');
    const frame = elements(el).find((n) => String(n.tagName).toLowerCase() === 'iframe');
    assert.ok(frame, 'отчёт рисуется');
    assert.match(text, /Построен по/, 'плашка источника на месте');
    assert.match(text, /Строка ТЗ/, 'источник назван');
    assert.ok(buttonByText(el, 'Это не тот результат'), 'кнопка «Это не тот результат» есть');
    assert.equal(buttonByText(el, 'Дополнить файлом'), null,
      'старого импорта файла в отчёте по результату нет');
  } finally {
    uninstallFakeDom();
  }
});

test('P2-2 (W35): сбой выбора источника не стирает уже построенный отчёт', async () => {
  installFakeDom();
  try {
    const { renderReportEmbed } = await import('../web/js/views/report-embed.js');
    const api = {
      get: async () => READY,
      post: async () => { throw Object.assign(new Error('Сервер не принял источник'), { code: 'bad_request' }); },
    };
    const el = renderReportEmbed({ id: 't_a1b2c3d4', room: 'cafe' },
      { api, room: { id: 'cafe' }, toast: () => {} });
    await tick();
    const open = elements(el).find((n) => n.getAttribute('data-action') === 'report-not-this');
    assert.ok(open, 'кнопка выбора другого источника есть');
    open.dispatch('click');
    await tick(20);
    const cand = elements(el).find((n) => String(n.getAttribute('class') || '').includes('rp-pick__item'));
    assert.ok(cand, 'кандидат отрисован');
    cand.dispatch('click');
    const rebuild = elements(el).find((n) => n.getAttribute('data-action') === 'report-rebuild');
    assert.ok(rebuild, 'кнопка пересборки есть');
    rebuild.dispatch('click');
    await tick(80);

    const text = String(el.textContent);
    assert.match(text, /Отчёт «План запуска»/, 'прежний отчёт остался на экране');
    assert.ok(elements(el).some((n) => String(n.tagName).toLowerCase() === 'iframe'),
      'отчёт не исчез');
    assert.match(text, /Сервер не принял источник/, 'причина сбоя названа словами');
  } finally {
    uninstallFakeDom();
  }
});

test('P2-2 (W35): пока отчёта нет — «Построить отчёт», без старого импорта', async () => {
  installFakeDom();
  try {
    const { renderReportEmbed } = await import('../web/js/views/report-embed.js');
    const api = {
      get: async () => ({ state: 'none', can_build: true, explain: 'Отчёт соберётся по результату.' }),
      post: async () => ({}),
    };
    const el = renderReportEmbed({ id: 't_b2c3d4e5', room: 'cafe' },
      { api, room: { id: 'cafe' }, toast: () => {} });
    await tick();
    const text = String(el.textContent);
    assert.match(text, /Отчёта по результату пока нет/);
    assert.ok(buttonByText(el, 'Построить отчёт'), 'кнопка сборки на месте');
    assert.equal(buttonByText(el, 'Превратить файл в отчёт'), null,
      'старого импорта файла больше нет');
  } finally {
    uninstallFakeDom();
  }
});

/* ───────────────────────── P3-1: сценарий приёмки не зовёт несуществующую кнопку */

test('P3-1: сценарий говорит «поле «Обсудить ТЗ и план»», а не «нажмите «Обсудить»»', () => {
  const doc = read('docs/LIVE-ACCEPTANCE-W33.md');
  assert.ok(!/нажмите «Обсудить»/.test(doc), 'мёртвой кнопки в сценарии нет');
  assert.match(doc, /поле «Обсудить ТЗ и план»/);
});
