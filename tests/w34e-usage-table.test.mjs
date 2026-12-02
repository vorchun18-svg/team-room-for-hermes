/**
 * w34e-usage-table.test.mjs — расход задачи таблицей (W34-E, дефект Д75).
 *
 * Что проверяем:
 *  - числа и доли читаются по-человечески: «1 035 000», «486 тыс.», «$4.33», «87 %»;
 *  - таблица строится по `usage.by_model` (K1): строка — модель, колонки —
 *    вызовы/вход/выход/кэш/стоимость/доля, есть итоговая строка;
 *  - плашка «не на той модели» считается ТОЛЬКО по `wrong_model` с
 *    `verdict ≠ label_only`; расхождения в написании в счётчик не входят,
 *    но честно названы числом;
 *  - нет новых полей (старая задача) — блок не строится, колонка показывает
 *    прежнюю строку расхода (запасной путь `usage-line.js`);
 *  - CSS: узкая панель превращает колонки в карточки, горизонтальной прокрутки нет.
 */

import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

import { installFakeDom, uninstallFakeDom, FakeElement } from './fake-dom.mjs';
import {
  formatInt, formatShort, formatCost, formatShare, usageModel, wrongModelModel,
  buildUsageTable, mountUsageTable, COLUMNS,
} from '../web/js/views/usage-table.js';

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = join(HERE, '..');
const read = (rel) => readFileSync(join(ROOT, rel), 'utf8');

/* ── мини-DOM: поиск по классу и текст узла ─────────────────────────────── */

function installHelpers() {
  const P = FakeElement.prototype;
  if (typeof P.querySelector !== 'function') {
    P.querySelector = function querySelector(selector) {
      const sel = String(selector);
      const found = sel.startsWith('.') ? byClass(this, sel.slice(1))
        : findAll(this, (n) => String(n.localName) === sel.toLowerCase());
      return found.length ? found[0] : null;
    };
  }
  if (typeof P.querySelectorAll !== 'function') {
    P.querySelectorAll = function querySelectorAll(selector) {
      const sel = String(selector);
      return sel.startsWith('.') ? byClass(this, sel.slice(1))
        : findAll(this, (n) => String(n.localName) === sel.toLowerCase());
    };
  }
  if (typeof P.replaceChild !== 'function') {
    P.replaceChild = function replaceChild(node, old) {
      const i = this.childNodes.indexOf(old);
      if (i >= 0) { node.parentNode = this; old.parentNode = null; this.childNodes[i] = node; }
      return old;
    };
  }
  if (typeof P.removeChild !== 'function') {
    P.removeChild = function removeChild(node) {
      const i = this.childNodes.indexOf(node);
      if (i >= 0) { this.childNodes.splice(i, 1); node.parentNode = null; }
      return node;
    };
  }
}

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

function byClass(root, cls) {
  return findAll(root, (n) => String(n.getAttribute('class') || '').split(/\s+/).includes(cls));
}

function text(node) {
  if (!node) return '';
  if (node.nodeType === 3) return String(node.data || '');
  return (node.childNodes || []).map(text).join('');
}

/* ── данные контракта K1 (нейтральные, как в tools/mock_w34usage.py) ─────── */

const USAGE = {
  by_model: [
    {
      provider: 'ollama-cloud', model: 'deepseek-v4.1-flash', label: 'DeepSeek 4.1 Flash',
      reasoning: 'высокое', calls: 448, input_tokens: 486300, output_tokens: 168900,
      cache_read_tokens: 210400, cache_write_tokens: 32700, cost_usd: 3.21, share: 0.868,
    },
    {
      provider: 'anthropic', model: 'claude-sonnet-4.5', label: 'Claude Sonnet 4.5',
      reasoning: 'среднее', calls: 96, input_tokens: 52800, output_tokens: 21450,
      cache_read_tokens: 0, cache_write_tokens: 0, cost_usd: 0.98, share: 0.072,
    },
    {
      provider: 'local', model: 'qwen3-coder:32b', label: 'Qwen3 Coder 32B',
      reasoning: 'обычное', calls: 130, input_tokens: 41200, output_tokens: 21250,
      cache_read_tokens: 0, cache_write_tokens: 0, cost_usd: 0.14, share: 0.06,
    },
  ],
  total: {
    calls: 674, input_tokens: 580300, output_tokens: 211600,
    cache_read_tokens: 210400, cache_write_tokens: 32700, cost_usd: 4.33,
  },
  by_card: [
    { card_id: 'k-2101', title: 'Сверка заявок кофейни', profile: 'middle', model: 'deepseek-v4.1-flash', calls: 62, tokens: 141200, cost_usd: 0.52 },
    { card_id: 'k-2102', title: 'План загрузки склада', profile: 'middle', model: 'deepseek-v4.1-flash', calls: 58, tokens: 128600, cost_usd: 0.47 },
    { card_id: 'k-2103', title: 'Окна доставки', profile: 'senior', model: 'deepseek-v4.1-flash', calls: 54, tokens: 119400, cost_usd: 0.44 },
    { card_id: 'k-2104', title: 'Выдача готового белья', profile: 'middle', model: 'deepseek-v4.1-flash', calls: 51, tokens: 110800, cost_usd: 0.41 },
    { card_id: 'k-2105', title: 'Ночная смена химчистки', profile: 'senior', model: 'claude-sonnet-4.5', calls: 22, tokens: 98400, cost_usd: 0.38 },
    { card_id: 'k-2106', title: 'Список заявок на неделю', profile: 'junior', model: 'deepseek-v4.1-flash', calls: 47, tokens: 96200, cost_usd: 0.36 },
    { card_id: 'k-2107', title: 'Сверка остатков', profile: 'junior', model: 'qwen3-coder:32b', calls: 44, tokens: 88700, cost_usd: 0.33 },
    { card_id: 'k-2108', title: 'Сообщения клиентам', profile: 'junior', model: 'deepseek-v4.1-flash', calls: 39, tokens: 80100, cost_usd: 0.29 },
    { card_id: 'k-2109', title: 'Маршруты грузоперевозок', profile: 'middle', model: 'deepseek-v4.1-flash', calls: 36, tokens: 74600, cost_usd: 0.27 },
    { card_id: 'k-2110', title: 'Итоговая сверка по пунктам', profile: 'senior', model: 'claude-sonnet-4.5', calls: 18, tokens: 68300, cost_usd: 0.24 },
    { card_id: 'k-2111', title: 'Одиннадцатая карточка — в топ не входит', profile: 'junior', model: 'deepseek-v4.1-flash', calls: 5, tokens: 9000, cost_usd: 0.02 },
  ],
};

function wrongItem(index, verdict, tokens, cost) {
  const models = {
    wrong: { provider: 'anthropic', model: 'claude-sonnet-4.5' },
    restart_waste: { provider: 'ollama-cloud', model: 'deepseek-v4.1-flash:1017' },
    label_only: { provider: 'ollama-cloud', model: 'DeepSeek-V4.1-Flash' },
  };
  return {
    card_id: 'k-' + (2200 + index),
    title: 'Карточка ' + String(index),
    profile: ['junior', 'middle', 'senior'][index % 3],
    expected: { provider: 'ollama-cloud', model: 'deepseek-v4.1-flash:1017', reasoning: 'высокое' },
    actual: models[verdict],
    calls: 3,
    tokens,
    cost_usd: cost,
    at: 1764700000 + index * 60,
    verdict,
    reason: verdict === 'label_only' ? 'суффикс версии :1017 — то же имя' : 'карточка шла на чужой модели',
  };
}

const WRONG = {
  count: 9,
  tokens: 128400,
  cost_usd: 0.93,
  text: 'Карточек не на той модели: 9 — потеряно 128 400 токенов (≈ $0.93).',
  items: [
    wrongItem(1, 'wrong', 32400, 0.31),
    wrongItem(2, 'wrong', 18900, 0.14),
    wrongItem(3, 'wrong', 12300, 0.09),
    wrongItem(4, 'wrong', 9800, 0.05),
    wrongItem(5, 'wrong', 7600, 0.03),
    wrongItem(6, 'restart_waste', 22100, 0.18),
    wrongItem(7, 'restart_waste', 11400, 0.07),
    wrongItem(8, 'restart_waste', 8200, 0.04),
    wrongItem(9, 'restart_waste', 5700, 0.02),
    wrongItem(10, 'label_only', 3200, 0.02),
    wrongItem(11, 'label_only', 2400, 0.01),
    wrongItem(12, 'label_only', 2100, 0.01),
    wrongItem(13, 'label_only', 1900, 0.01),
    wrongItem(14, 'label_only', 1200, 0.01),
    wrongItem(15, 'label_only', 900, 0.01),
  ],
};

/* ── тесты ─────────────────────────────────────────────────────────────── */

test.beforeEach(() => {
  installFakeDom();
  installHelpers();
});

test.afterEach(() => { uninstallFakeDom(); });

test('числа: тысячи, короткие токены, стоимость и доля', () => {
  assert.equal(formatInt(1035000), '1 035 000');
  assert.equal(formatInt(674), '674');
  assert.equal(formatShort(486300), '486 тыс.');
  assert.equal(formatShort(74250), '74,3 тыс.');
  assert.equal(formatShort(620), '620');
  assert.equal(formatCost(4.33), '$4.33');
  assert.equal(formatCost(0), '—');
  assert.equal(formatShare(0.868), '87 %');
  assert.equal(formatShare(0.004), '1 %');
  assert.equal(formatShare(0), '0 %');
});

test('usageModel: строки моделей, итог сервера, топ-10 карточек', () => {
  const data = usageModel(USAGE);
  assert.equal(data.rows.length, 3);
  assert.equal(data.rows[0].label, 'DeepSeek 4.1 Flash');
  assert.equal(data.rows[0].cache_tokens, 243100);
  assert.equal(data.total.calls, 674);
  assert.equal(data.total.cost_usd, 4.33);
  assert.equal(data.mismatch, false);
  assert.equal(data.empty, false);
  assert.equal(data.cards.length, 10, 'топ-10, одиннадцатая отброшена');
  assert.equal(data.cards[0].card_id, 'k-2101');
  assert.equal(data.cards[9].card_id, 'k-2110');
});

test('usageModel: нет итога — складываем строки; расхождение помечено', () => {
  const noTotal = usageModel({ by_model: USAGE.by_model });
  assert.equal(noTotal.total.calls, 674);
  assert.equal(noTotal.total.input_tokens, 580300);
  const broken = usageModel(Object.assign({}, USAGE, {
    total: Object.assign({}, USAGE.total, { calls: 700 }),
  }));
  assert.equal(broken.mismatch, true, 'сумма строк ≠ итог — это видно, а не скрыто');
});

test('usageModel: нет доли от сервера — считаем по токенам сами', () => {
  const bare = usageModel({
    by_model: USAGE.by_model.map((row) => Object.assign({}, row, { share: 0 })),
    total: USAGE.total,
  });
  const sum = bare.rows.reduce((acc, row) => acc + row.share, 0);
  assert.ok(Math.abs(sum - 1) < 0.001, 'доли строк складываются в единицу');
  assert.ok(bare.rows[0].share > 0.8);
});

test('wrongModelModel: label_only не входит в счётчик', () => {
  const wrong = wrongModelModel(WRONG);
  assert.equal(wrong.count, 9);
  assert.equal(wrong.tokens, 128400);
  assert.equal(wrong.labelsOnly, 6);
  assert.equal(wrong.items.length, 15, 'в списке все расхождения');
  // Сервер может завысить счётчик — считаем по правилу контракта, а не по числу.
  const inflated = wrongModelModel(Object.assign({}, WRONG, { count: 15 }));
  assert.equal(inflated.count, 9);
  // Одни расхождения в написании — плашки нет.
  const onlyLabels = wrongModelModel({
    count: 0, tokens: 0, cost_usd: 0,
    items: WRONG.items.filter((item) => item.verdict === 'label_only'),
  });
  assert.equal(onlyLabels.count, 0);
});

test('таблица: колонки, строка модели, итог, крупные числа', () => {
  const node = buildUsageTable({ usage: USAGE, wrongModel: WRONG, rid: 't_a1b2c3d4' });
  assert.ok(node, 'блок построен');
  assert.equal(node.getAttribute('data-usage-table'), 't_a1b2c3d4');

  const table = node.querySelector('table');
  assert.ok(table, 'таблица есть');
  const heads = findAll(node, (n) => n.localName === 'th' && n.getAttribute('scope') === 'col');
  assert.deepEqual(heads.map(text), COLUMNS.map((col) => col.label));
  assert.deepEqual(heads.map(text), ['Модель', 'Вызовы', 'Вход', 'Выход', 'Кэш', 'Стоимость', 'Доля']);

  const rows = byClass(node, 'usage-tbl__row');
  assert.equal(rows.length, 4, '3 модели + итог');
  const first = text(rows[0]);
  assert.match(first, /DeepSeek 4\.1 Flash/);
  assert.match(first, /ollama-cloud/);
  assert.match(first, /рассуждение: высокое/);
  assert.match(first, /448/);
  assert.match(first, /486 тыс\./);
  assert.match(first, /169 тыс\./);
  assert.match(first, /243 тыс\./);
  assert.match(first, /\$3\.21/);
  assert.match(first, /87 %/);

  const total = text(rows[3]);
  assert.match(total, /Итого/);
  assert.match(total, /674/);
  assert.match(total, /\$4\.33/);

  const stats = node.querySelector('.usage-tbl__stats');
  const statPairs = byClass(stats, 'usage-tbl__stat').map((stat) => [
    text(stat.querySelector('.usage-tbl__stat-value')),
    text(stat.querySelector('.usage-tbl__stat-label')),
  ]);
  assert.deepEqual(statPairs, [
    ['674', 'вызова'],
    ['1 035 000', 'токенов'],
    ['$4.33', 'стоимость'],
  ]);
});

test('таблица: у ячеек есть подпись для узкой панели', () => {
  const node = buildUsageTable({ usage: USAGE, wrongModel: WRONG, rid: 't_a1b2c3d4' });
  const cells = byClass(node, 'usage-tbl__cell');
  assert.ok(cells.length >= 6 * 4, 'по шесть числовых ячеек на строку (модель — заголовок строки)');
  for (const c of cells) assert.ok(c.getAttribute('data-label'), 'каждая ячейка знает свою подпись');
});

test('плашка расхождений: карточки, а не сессии; «перезапуск» назван по смыслу', () => {
  const node = buildUsageTable({ usage: USAGE, wrongModel: WRONG, rid: 't_a1b2c3d4' });
  const wrong = node.querySelector('.usage-tbl__wrong');
  assert.ok(wrong, 'плашка есть');
  assert.equal(wrong.getAttribute('data-wrong-model'), '9');
  assert.equal(wrong.getAttribute('data-wrong-tokens'), '128400');
  const summary = text(wrong.querySelector('.usage-tbl__wrong-sum'));
  assert.match(summary, /Карточек с потерянным расходом: 9/);
  assert.match(summary, /потеряно 128 400 токенов/);
  assert.doesNotMatch(summary, /15/, 'число с label_only в плашку не попадает');
  const breakdown = text(wrong.querySelector('.usage-tbl__wrong-breakdown'));
  assert.match(breakdown, /не на той модели: 5/);
  assert.match(breakdown, /перезапуски: 4 — токены ушли дважды/);
  assert.doesNotMatch(breakdown, /перезапуски[^·]*не на той модели/, 'перезапуск не выдан за чужую модель');

  const rows = byClass(wrong, 'usage-tbl__wrong-row');
  assert.equal(rows.length, 9, 'в раскрытом списке — только карточки в счётчике');
  assert.equal(byClass(wrong, 'usage-tbl__wrong-row--wrong').length, 5);
  assert.equal(byClass(wrong, 'usage-tbl__wrong-row--restart_waste').length, 4);
  assert.equal(byClass(wrong, 'usage-tbl__wrong-row--label_only').length, 0);
  assert.match(text(wrong.querySelector('.usage-tbl__wrong-note')), /Ещё 6 расхождений только в написании/);
});

test('одна карточка с 4 сессиями — это 1 карточка, число = wrong_model.count сервера', () => {
  // Проба критика C-19: 1 карточка, 3 перезапуска + 1 «чужая модель»,
  // сервер count=1, tokens=45 761 491. Старый клиент печатал «4».
  const items = [
    wrongItem(1, 'wrong', 30000000, 0.12),
    wrongItem(1, 'restart_waste', 5000000, 0.02),
    wrongItem(1, 'restart_waste', 6000000, 0.03),
    wrongItem(1, 'restart_waste', 4761491, 0.02),
  ];
  const server = { count: 1, tokens: 45761491, cost_usd: 0.19, wrong: 1, restart_cards: 1,
    restarts_tokens: 15761491, items };
  const wrong = wrongModelModel(server);
  assert.equal(wrong.count, 1, 'одна карточка, а не четыре сессии');
  const node = buildUsageTable({ usage: USAGE, wrongModel: server, rid: 't_probe' });
  const panel = node.querySelector('.usage-tbl__wrong');
  assert.equal(panel.getAttribute('data-wrong-model'), '1');
  assert.match(text(panel.querySelector('.usage-tbl__wrong-sum')), /Карточек с потерянным расходом: 1/);
  assert.equal(byClass(panel, 'usage-tbl__wrong-row').length, 1, 'в списке одна карточка');
  assert.match(text(panel.querySelector('.usage-tbl__wrong-sessions')), /сессий: 4/);
});

test('плашки нет, если настоящих расхождений нет', () => {
  const node = buildUsageTable({
    usage: USAGE,
    wrongModel: { count: 0, tokens: 0, cost_usd: 0, items: [] },
    rid: 't_9f3c2a10',
  });
  assert.equal(node.querySelector('.usage-tbl__wrong'), null);
});

test('нет новых полей (старая задача) — блок не строится, ошибок нет', () => {
  assert.equal(buildUsageTable({ usage: null, rid: 't_old' }), null);
  assert.equal(buildUsageTable({ rid: 't_old' }), null);
  const parent = new FakeElement('div');
  assert.equal(mountUsageTable(parent, { rid: 't_old' }), null);
  assert.equal(parent.childNodes.length, 0);
});

test('mountUsageTable: повторный вызов заменяет блок, а не дублирует', () => {
  const parent = new FakeElement('div');
  const first = mountUsageTable(parent, { usage: USAGE, wrongModel: WRONG, rid: 't_a1b2c3d4' });
  const second = mountUsageTable(parent, { usage: USAGE, wrongModel: WRONG, rid: 't_a1b2c3d4' });
  assert.equal(parent.childNodes.filter((n) => n.nodeType === 1).length, 1);
  assert.notEqual(first, second);
});

test('пустые данные: честная строка «расхода нет», без таблицы', () => {
  const node = buildUsageTable({ usage: { by_model: [], total: { calls: 0 }, by_card: [] }, rid: 't_new' });
  assert.ok(node);
  assert.equal(node.querySelector('table'), null);
  assert.match(text(node), /расхода нет/);
});

test('CSS: узкая панель — карточки, горизонтальной прокрутки нет', () => {
  const css = read('web/css/usage.css');
  assert.match(css, /@container usage \(max-width: 359px\)/);
  assert.match(css, /content: attr\(data-label\)/);
  assert.match(css, /table-layout: fixed/);
  assert.doesNotMatch(css, /overflow-x:\s*(auto|scroll)/);
  assert.doesNotMatch(css, /white-space:\s*nowrap;[^}]*\n[^}]*\.usage-tbl__name/, 'имя модели переносится');
});

test('швы: колонка берёт таблицу из детали, старый путь остаётся запасным', () => {
  const aside = read('web/js/views/request-aside.js');
  assert.match(aside, /R\.detail\.usage/);
  assert.match(aside, /mountUsageTable\(/);
  assert.match(aside, /import\('\.\/usage-line\.js'\)/, 'без новых полей — прежняя строка');
  const page = read('web/js/views/request.js');
  assert.match(page, /'stage', 'synthesis', 'status', 'archived', 'usage', 'wrong_model'/);
});

test('колонка задачи: с полями K1 — таблица, без полей — прежний вид без ошибок', async () => {
  const P = FakeElement.prototype;
  if (typeof P.append !== 'function') {
    P.append = function append(...nodes) {
      for (const node of nodes) if (node && typeof node.nodeType === 'number') this.appendChild(node);
    };
  }
  globalThis.localStorage = {
    getItem: () => null, setItem: () => {}, removeItem: () => {},
  };
  const { createAside } = await import('../web/js/views/request-aside.js');
  const makeAside = (detail) => createAside({
    ctx: { api: null, toast() {}, navigate() {}, room: { id: 'cafe' } },
    rid: detail.id,
    keepValues: new Map(),
    refresh: async () => {},
    get roomId() { return 'cafe'; },
    get detail() { return detail; },
  }).buildAside();

  const fresh = makeAside({
    id: 't_a1b2c3d4', next_steps: [], open_questions: [], decisions: [], future_questions: [],
    usage: USAGE, wrong_model: WRONG,
  });
  assert.ok(fresh.querySelector('.usage-tbl'), 'новые поля — таблица в колонке');
  assert.equal(fresh.querySelector('.usage-tbl').getAttribute('data-usage-table'), 't_a1b2c3d4');

  const old = makeAside({
    id: 't_old', next_steps: [], open_questions: [], decisions: [], future_questions: [],
  });
  assert.equal(old.querySelector('.usage-tbl'), null, 'старая задача — прежний вид');
  assert.ok(old.querySelector('.req-aside__scope'), 'колонка собралась целиком');
  delete globalThis.localStorage;
});

test('в видимом тексте блока нет слова «запрос»', () => {
  const src = read('web/js/views/usage-table.js');
  // Комментарии не считаем: берём строковые литералы одного файла.
  const literals = src.match(/'[^'\n]*'/g) || [];
  const bad = literals.filter((s) => /запрос/i.test(s));
  assert.deepEqual(bad, []);
});
