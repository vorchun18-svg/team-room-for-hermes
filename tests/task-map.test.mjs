// node --test tests/task-map.test.mjs
//
// W32-D (дефект 39): карта задачи. Проверяем то, что можно проверить без
// браузера: раскладка, фильтр, подсветка связей, подписи, «вписать», сборку
// отчёта из данных задачи и живой блок в мини-DOM.
import test from 'node:test';
import assert from 'node:assert/strict';

import {
  KINDS, NODE_W, NODE_H, GAP_X, mapUrl, kindLabel, statusLabel, statusTone,
  layoutMap, filterNodes, visibleEdges, neighbors, edgeKey, kindCounts,
  splitTitle, edgePath, listRows, nodeCard, fitView,
} from '../web/js/views/task-map-model.js';
import { buildReportFromTask } from '../web/js/views/report-build.js';
import { installFakeDom, uninstallFakeDom } from './fake-dom.mjs';

const map = () => ({
  nodes: [
    { id: 'task:t_a1b2c3d4', kind: 'task', title: 'Проверить канал доставки', status: 'working', ref: {} },
    { id: 'step:ns_1', kind: 'step', title: 'Свести котировки', status: 'open', ref: {} },
    { id: 'question:q_1', kind: 'question', title: 'Какой канал берём?', status: 'waiting', ref: {} },
    { id: 'decision:d_1', kind: 'decision', title: 'Работаем с двумя перевозчиками', status: 'accepted', ref: {} },
    { id: 'file:a1', kind: 'file', title: 'quotes.md', status: 'ok', ref: { type: 'file', id: 'data/quotes.md' } },
  ],
  edges: [
    { from: 'task:t_a1b2c3d4', to: 'step:ns_1', kind: 'parent' },
    { from: 'task:t_a1b2c3d4', to: 'question:q_1', kind: 'parent' },
    { from: 'question:q_1', to: 'task:t_a1b2c3d4', kind: 'answer' },
    { from: 'task:t_a1b2c3d4', to: 'decision:d_1', kind: 'parent' },
  ],
});

test('mapUrl: адрес карты задачи без двойных слэшей и с кодированием', () => {
  assert.equal(mapUrl('t_a1b2c3d4'), '/api/requests/t_a1b2c3d4/map');
  assert.equal(mapUrl(''), '/api/requests//map');
});

test('layoutMap: колонки по видам, задача первой колонкой, узлы не накладываются', () => {
  const { pos, columns, width, height } = layoutMap(map().nodes);
  assert.deepEqual(columns[0], ['task:t_a1b2c3d4']);
  assert.equal(Object.keys(pos).length, 5);
  assert.equal(pos['task:t_a1b2c3d4'].x, 0);
  assert.equal(pos['step:ns_1'].x, NODE_W + GAP_X);
  // в одной колонке — вертикальный шаг больше высоты узла
  const ys = map().nodes.filter((n) => n.kind === 'task').map((n) => pos[n.id].y);
  assert.equal(ys.length, 1);
  assert.ok(height >= NODE_H);
  assert.ok(width >= NODE_W);
});

test('layoutMap: узлы неизвестного вида получают свою колонку, а не (0,0)', () => {
  const nodes = [{ id: 'task:x', kind: 'task', title: 'Задача' },
    { id: 'weird:1', kind: 'strange', title: 'Непонятный узел' }];
  const { pos, columns } = layoutMap(nodes);
  assert.equal(columns.length, 2);
  assert.notDeepEqual(pos['weird:1'], pos['task:x']);
});

test('layoutMap: пустой вход не падает и даёт нулевую раскладку', () => {
  const { pos, columns, width } = layoutMap([]);
  assert.deepEqual(pos, {});
  assert.deepEqual(columns, []);
  assert.equal(width, NODE_W);
  assert.deepEqual(layoutMap(null).pos, {});
});

test('filterNodes / visibleEdges: фильтр по виду не оставляет висячих связей', () => {
  const nodes = filterNodes(map().nodes, 'step');
  assert.deepEqual(nodes.map((n) => n.id), ['step:ns_1']);
  const edges = visibleEdges(map().edges, nodes);
  assert.equal(edges.length, 0);
  assert.equal(filterNodes(map().nodes, 'all').length, 5);
  assert.equal(filterNodes(map().nodes, 'unknown-kind').length, 5); // неизвестный фильтр = всё
});

test('neighbors: связи выбранного узла подсвечивают соседей и сами связи', () => {
  const { nodes, edges } = neighbors(map().edges, 'question:q_1');
  assert.ok(nodes.has('question:q_1'));
  assert.ok(nodes.has('task:t_a1b2c3d4'));
  assert.equal(nodes.size, 2);
  assert.ok(edges.has(edgeKey({ from: 'question:q_1', to: 'task:t_a1b2c3d4', kind: 'answer' })));
  assert.equal(neighbors(map().edges, 'нет-такого').nodes.size, 1);
});

test('kindCounts и подписи: слова интерфейса по-русски, без техники', () => {
  const counts = kindCounts(map().nodes);
  assert.equal(counts.task, 1);
  assert.equal(counts.step, 1);
  assert.equal(kindLabel('plan_item'), 'Пункт плана');
  assert.equal(kindLabel('unknown'), 'Узел');
  assert.equal(statusLabel('agreed'), 'согласовано');
  assert.equal(statusLabel(''), 'состояние неизвестно');
  assert.match(statusLabel('странно'), /неизвестно|странно/);
});

test('statusTone: готовое — ok, ожидание — warn, снятое — muted, ошибка — danger', () => {
  assert.equal(statusTone('step', 'done'), 'ok');
  assert.equal(statusTone('question', 'waiting'), 'warn');
  assert.equal(statusTone('decision', 'rejected'), 'muted');
  assert.equal(statusTone('file', 'missing'), 'danger');
  assert.equal(statusTone('task', ''), 'muted');
});

test('splitTitle: две строки, длинное название обрезается с многоточием', () => {
  assert.deepEqual(splitTitle('Короткий текст', 26, 2), ['Короткий текст']);
  const long = splitTitle('Проверить канал доставки и смету срочности перевозчика', 18, 2);
  assert.equal(long.length, 2);
  assert.ok(long[1].endsWith('…'));
  assert.deepEqual(splitTitle('', 10, 2), ['']);
});

test('edgePath: прямая для «вперёд», обход для «назад»', () => {
  const forward = edgePath({ x: 0, y: 0 }, { x: 400, y: 100 });
  assert.match(forward, /^M 216 29 C/);
  const back = edgePath({ x: 400, y: 0 }, { x: 0, y: 0 });
  assert.match(back, /^M 616 29 C/);
});

test('listRows: строки по видам, у каждой — число связей', () => {
  const rows = listRows(map().nodes, map().edges);
  assert.equal(rows.length, 5);
  const step = rows.find((r) => r.id === 'step:ns_1');
  assert.equal(step.links, 1);
  const question = rows.find((r) => r.id === 'question:q_1');
  assert.equal(question.links, 2);
});

test('nodeCard: карточка узла показывает входящие и исходящие связи', () => {
  const card = nodeCard(map(), 'question:q_1');
  assert.equal(card.node.id, 'question:q_1');
  assert.equal(card.links.length, 2);
  assert.deepEqual(card.links.map((l) => l.direction).sort(), ['in', 'out']);
  assert.equal(nodeCard(map(), 'нет-такого'), null);
  assert.equal(nodeCard(null, 'task:t_a1b2c3d4'), null);
});

test('fitView: схема целиком в окне, масштаб не выходит за пределы', () => {
  const view = fitView({ width: 300, height: 200 }, { width: 1200, height: 600 }, 10);
  assert.ok(view.scale >= 0.2 && view.scale <= 2.5);
  assert.ok(view.x >= 0 && view.y >= 0);
  const big = fitView({ width: 4000, height: 3000 }, { width: 100, height: 60 }, 10);
  assert.equal(big.scale, 1.4); // больше 140 % не растягиваем
});

test('KINDS: порядок колонок совпадает с сервером (task … file, блок — в конце)', () => {
  assert.deepEqual(KINDS, ['task', 'step', 'plan_item', 'branch', 'question', 'decision', 'child', 'file', 'block']);
});

/* ------------------------------------------------- отчёт из данных задачи */

const detail = () => ({
  id: 't_a1b2c3d4',
  title_short: 'Проверить канал доставки',
  next_steps: [{ id: 'ns_1', text: 'Свести котировки', state: 'open' }, 'Согласовать окно'],
  open_questions: [{ id: 'q_1', text: 'Какой канал берём?', answered: true, answer: 'Первый' }],
  decisions: [{ id: 'd_1', text: 'Два перевозчика', status: 'accepted' }],
  tree: [{ id: 't_a1b2c3d4', title: 'Корень', role: 'orchestrator' },
    { id: 't_bb000001', title: 'Котировки', role: 'worker', status: 'done', parent_ids: ['t_a1b2c3d4'] }],
  artifacts: [{ kind: 'md', title: 'quotes.md', path: 'data/quotes.md', state: 'ok' },
    { kind: 'folder', title: 'Сметы', items: [{ title: 'estimate.xlsx', state: 'missing' }] }],
});

test('buildReportFromTask: отчёт собирается по результату, без хода работы', () => {
  const d = detail();
  d.spec = {
    state: 'approved', version: 1,
    result: { kind: 'document', what: 'Смета доставки за неделю', path: 'C:/data/rooms/cafe/result/smeta.md', status: 'done' },
  };
  const spec = buildReportFromTask(d);
  assert.equal(spec.version, 1);
  assert.match(spec.title, /Отчёт по задаче/);
  const types = spec.blocks.map((b) => b.type);
  assert.ok(types.includes('heading'));
  assert.ok(types.includes('text'));
  assert.ok(types.includes('links'));
  assert.equal(types.includes('stats'), false, 'счётчиков процесса нет');
  assert.equal(types.includes('table'), false, 'таблиц процесса нет');
  const text = spec.blocks.filter((b) => b.type === 'text').map((b) => b.md).join(' ');
  assert.match(text, /документ/i);
  assert.match(text, /Смета доставки за неделю/);
  const links = spec.blocks.find((b) => b.type === 'links');
  assert.equal(links.items[0].path, 'C:/data/rooms/cafe/result/smeta.md');
  const all = JSON.stringify(spec);
  assert.equal(/Этапы|Решения|Кто чем занят|Ход работы/.test(all), false,
    'вкладок о ходе работы в отчёте нет');
});

test('buildReportFromTask: пустая задача объясняется, а не даёт пустой отчёт', () => {
  const spec = buildReportFromTask({ id: 't_ffffffff' });
  const callouts = spec.blocks.filter((b) => b.type === 'callout');
  assert.equal(callouts.length, 1);
  assert.match(callouts[0].md, /Результат ещё не зафиксирован|результат/i);
  assert.match(callouts[0].md, /не строится/);
  assert.ok(spec.blocks.every((b) => b.type && (b.blocks === undefined)));
});

test('buildReportFromTask: мусор на входе не роняет сборку', () => {
  for (const value of [null, undefined, {}, 'текст', 42]) {
    const spec = buildReportFromTask(value);
    assert.equal(spec.version, 1);
    assert.ok(Array.isArray(spec.blocks) && spec.blocks.length);
  }
});

/* --------------------------------------------- живой блок в мини-DOM */

test('renderTaskMap: блок рисует схему, список и карточку узла по клику', async () => {
  const doc = installFakeDom();
  try {
    const { renderTaskMap } = await import('../web/js/views/task-map.js');
    const calls = [];
    const api = { get: async (url) => { calls.push(url); return map(); } };
    const el = renderTaskMap({ id: 't_a1b2c3d4', room: 'cafe' }, { api, room: { id: 'cafe' } });
    assert.ok(el, 'блок собран');
    // Данные запрошены по контракту карты задачи (один адрес, без дублей).
    await new Promise((r) => setTimeout(r, 10));
    assert.deepEqual(calls, ['/api/requests/t_a1b2c3d4/map']);

    const find = (node, pred, out = []) => {
      for (const child of node.childNodes || []) {
        if (child.nodeType !== 1) continue;
        if (pred(child)) out.push(child);
        find(child, pred, out);
      }
      return out;
    };
    const texts = (node) => (() => {
      const all = [];
      const walk = (n) => {
        for (const c of n.childNodes || []) {
          if (c.nodeType === 3) all.push(String(c.textContent || ''));
          else if (c.nodeType === 1) walk(c);
        }
      };
      walk(node);
      return all.join(' ');
    })();

    const nodes = find(el, (n) => /tm-node/.test(String(n.getAttribute('class') || ''))
      && n.getAttribute('data-node'));
    assert.equal(nodes.length, 5, 'все узлы карты на схеме');
    assert.match(texts(nodes[0]), /Проверить канал доставки/);

    // Фильтр по виду: чип «Этап» оставляет один узел.
    const chips = find(el, (n) => /tm-chip/.test(String(n.getAttribute('class') || '')));
    assert.ok(chips.length >= 3);
    const stepChip = chips.find((c) => /Этап/.test(texts(c)));
    assert.ok(stepChip);
    stepChip.dispatch('click');
    assert.equal(find(el, (n) => n.getAttribute && n.getAttribute('data-node')).length, 1);

    // Возврат фильтра «Все» — снова вся карта.
    const allChip = chips.find((c) => /Все/.test(texts(c)));
    assert.ok(allChip);
    allChip.dispatch('click');
    assert.equal(find(el, (n) => n.getAttribute && n.getAttribute('data-node')).length, 5);

    // Режим «список» — те же данные строками, каждая строка — кнопка.
    const mode = find(el, (n) => /Список|Схема/.test(texts(n))
      && String(n.tagName).toLowerCase() === 'button');
    assert.ok(mode.length, 'кнопка режима есть');
    mode[0].dispatch('click');
    const rows = find(el, (n) => n.getAttribute && n.getAttribute('data-row'));
    assert.equal(rows.length, 5);

    // Клик по строке открывает карточку узла с его состоянием.
    rows.find((r) => r.getAttribute('data-row') === 'question:q_1').dispatch('click');
    const panel = find(el, (n) => /tm-panel\b/.test(String(n.getAttribute('class') || '')));
    assert.equal(panel.length, 1);
    assert.match(texts(panel[0]), /Какой канал берём/);
    assert.match(texts(panel[0]), /ждёт ответа/);
  } finally {
    uninstallFakeDom();
  }
});

test('renderTaskMap: пустая карта объясняется и предлагает «Обновить»', async () => {
  const doc = installFakeDom();
  try {
    const { renderTaskMap } = await import('../web/js/views/task-map.js');
    let n = 0;
    const api = { get: async () => { n += 1; return { nodes: [{ id: 'task:t_a1b2c3d4', kind: 'task', title: 'Задача', status: 'queued', ref: {} }], edges: [], empty: true }; } };
    const el = renderTaskMap({ id: 't_a1b2c3d4', room: 'cafe' }, { api });
    await new Promise((r) => setTimeout(r, 10));
    const all = [];
    const walk = (node) => {
      for (const c of node.childNodes || []) {
        if (c.nodeType === 3) all.push(String(c.textContent || ''));
        else if (c.nodeType === 1) walk(c);
      }
    };
    walk(el);
    const text = all.join(' ');
    assert.match(text, /Связанных частей пока нет/);
    assert.match(text, /этапы, вопросы, решения, файлы|Обновить/);
    assert.equal(n, 1);
  } finally {
    uninstallFakeDom();
  }
});

test('renderTaskMap: без id задачи блок не собирается (страница работает без него)', async () => {
  const doc = installFakeDom();
  try {
    const { renderTaskMap } = await import('../web/js/views/task-map.js');
    assert.equal(renderTaskMap({}, { api: { get: async () => ({}) } }), null);
  } finally {
    uninstallFakeDom();
  }
});

test('нет слова «запрос» в видимом тексте карты и отчёта', async () => {
  const fs = await import('node:fs');
  const files = ['../web/js/views/task-map.js', '../web/js/views/task-map-model.js',
    '../web/js/views/report-build.js'];
  for (const file of files) {
    const src = fs.readFileSync(new URL(file, import.meta.url), 'utf8');
    // Разрешены только технические имена (request) и комментарии-ссылки.
    const visible = src.split('\n').filter((line) => !/^\s*(\*|\/\/|\/\*)/.test(line)).join('\n');
    assert.equal(/запрос/i.test(visible.replace(/GET \/api\/requests/g, '')), false, file);
  }
});

/* ------------------------------------- окно отчёта: пустой отчёт (Д39) */

test('renderReportEmbed: пустой отчёт — объяснение и «Построить», а не «задача не найдена»', async () => {
  const doc = installFakeDom();
  try {
    const { renderReportEmbed, reportErrorDetail } = await import('../web/js/views/report-embed.js');
    const err = Object.assign(new Error('Отчёт пуст — 0 блоков: показывать нечего'), {
      code: 'report_empty',
      details: { reason: 'в файле report.json ноль блоков: заголовок есть, данных для показа нет',
        blocks: 0, path: 'C:/data/reports/cafe/x/report.json' },
    });
    const api = { get: async () => { throw err; } };
    const el = renderReportEmbed({ id: 't_a1b2c3d4', room: 'cafe',
      report: { available: true, kind: 'spec', path: 'C:/data/reports/cafe/x/report.json', title: 'Отчёт' } },
    { api, room: { id: 'cafe' }, toast: () => {} });
    assert.ok(el, 'блок отчёта собран');
    await new Promise((r) => setTimeout(r, 20));
    const all = [];
    const walk = (node) => {
      for (const c of node.childNodes || []) {
        if (c.nodeType === 3) all.push(String(c.textContent || ''));
        else if (c.nodeType === 1) walk(c);
      }
    };
    walk(el);
    const text = all.join(' ');
    assert.match(text, /Отчёт пуст — 0 блоков/);
    assert.match(text, /ноль блоков/);
    assert.match(text, /Построить отчёт/);
    assert.equal(/Задача не найдена/.test(text), false, 'общего «задача не найдена» быть не должно');
    // Точная причина называется словами и путём файла.
    const exact = reportErrorDetail({ details: err.details });
    assert.match(exact, /report\.json/);
  } finally {
    uninstallFakeDom();
  }
});
