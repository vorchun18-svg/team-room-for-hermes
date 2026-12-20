/**
 * usage-table.js — расход задачи таблицей (W34-E, дефект Д75).
 *
 * Михаил видел сплошную строку «674 вызовов / 1 035 000 токенов (база …),
 * модели…, по карточкам $4.33…» — читать невозможно. Здесь тот же расход, но
 * структурой: строка таблицы на модель, колонки «вызовы / вход / выход / кэш /
 * стоимость / доля», итоговая строка, топ-10 карточек и отдельная плашка
 * «не на той модели» — только по `wrong_model` (расхождения в написании
 * `label_only` в счётчик НЕ входят).
 *
 * Источник цифр — контракт K1 волны 34: поля `usage` и `wrong_model` в детали
 * задачи. Клиент ничего не складывает сам (кроме итоговой проверки): сумма
 * строк и итог обязаны совпадать, иначе показывается честная пометка.
 *
 * Нет полей (старая задача) — модуль возвращает `null`, и колонка показывает
 * прежнюю строку расхода (`usage-line.js`) — старые задачи открываются как
 * раньше, без ошибок.
 */

import { h } from '../util.js';

/**
 * Именительный падеж по числу — локально, чтобы «674 вызова» и «1 035 000
 * токенов» стояли рядом с числом в одном месте (в `countNoun` число уже внутри).
 * @param {number} n
 * @param {string[]} forms [one, few, many]
 * @returns {string}
 */
function noun(n, forms) {
  const i = Math.abs(Math.trunc(Number(n) || 0));
  const mod10 = i % 10;
  const mod100 = i % 100;
  if (mod100 >= 11 && mod100 <= 14) return forms[2];
  if (mod10 === 1) return forms[0];
  if (mod10 >= 2 && mod10 <= 4) return forms[1];
  return forms[2];
}

/** Подписи вердиктов контракта K1 — словами человека. */
export const VERDICT_RU = {
  wrong: 'не на той модели',
  restart_waste: 'перезапуск',
  label_only: 'только написание',
};

/** Колонки таблицы: ключ поля и подпись. */
export const COLUMNS = [
  { key: 'model', label: 'Модель', align: 'left' },
  { key: 'calls', label: 'Вызовы', align: 'right' },
  { key: 'input_tokens', label: 'Вход', align: 'right' },
  { key: 'output_tokens', label: 'Выход', align: 'right' },
  { key: 'cache_tokens', label: 'Кэш', align: 'right' },
  { key: 'cost_usd', label: 'Стоимость', align: 'right' },
  { key: 'share', label: 'Доля', align: 'right' },
];

function num(value) {
  const n = Number(value);
  return Number.isFinite(n) ? n : 0;
}

/**
 * Целое с разделителями тысяч: 1035000 → «1 035 000».
 * @param {number} value
 * @returns {string}
 */
export function formatInt(value) {
  const n = Math.round(num(value));
  return String(n).replace(/\B(?=(\d{3})+(?!\d))/g, ' ');
}

/**
 * Токены коротко: 486300 → «486 тыс.», 74250 → «74,3 тыс.», 620 → «620».
 * Полное число остаётся в подсказке ячейки.
 * @param {number} value
 * @returns {string}
 */
export function formatShort(value) {
  const n = Math.round(num(value));
  if (n >= 100000) return Math.round(n / 1000) + ' тыс.';
  if (n >= 10000) return (n / 1000).toFixed(1).replace('.', ',') + ' тыс.';
  return formatInt(n);
}

/**
 * Стоимость: 4.33 → «$4.33»; ноль и пусто — «—» (не «$0.00» в каждой строке).
 * @param {number} value
 * @returns {string}
 */
export function formatCost(value) {
  const n = Number(value);
  if (!Number.isFinite(n) || n <= 0) return '—';
  return '$' + (Math.round(n * 100) / 100).toFixed(2);
}

/**
 * Доля по токенам: 0.868 → «87 %».
 * @param {number} share
 * @returns {string}
 */
export function formatShare(share) {
  const n = Number(share);
  if (!Number.isFinite(n) || n <= 0) return '0 %';
  const pct = Math.round(n * 100);
  return (pct > 0 ? pct : 1) + ' %';
}

/** Токены строки = вход + выход + чтение кэша + запись кэша. */
function rowTokens(row) {
  return num(row.input_tokens) + num(row.output_tokens)
    + num(row.cache_read_tokens) + num(row.cache_write_tokens);
}

/**
 * Нормализованные данные таблицы: строки моделей, итог, топ-10 карточек.
 *
 * `usage.total` — источник правды для итоговой строки; если сервер его не
 * прислал (старый сервер), итог складывается из строк. Расхождение суммы строк
 * с итогом отмечается флагом `mismatch` — цифры не «подгоняются» молча.
 *
 * @param {object} usage поле `usage` контракта K1
 * @returns {{rows: Array, total: object, cards: Array, mismatch: boolean, empty: boolean}|null}
 */
export function usageModel(usage) {
  if (!usage || typeof usage !== 'object') return null;
  const byModel = Array.isArray(usage.by_model) ? usage.by_model : [];
  const rows = byModel.filter((row) => row && typeof row === 'object').map((row) => {
    const input = num(row.input_tokens);
    const output = num(row.output_tokens);
    const cache = num(row.cache_read_tokens) + num(row.cache_write_tokens);
    return {
      provider: String(row.provider || ''),
      model: String(row.model || ''),
      label: String(row.label || row.model || '—'),
      reasoning: String(row.reasoning || ''),
      calls: num(row.calls),
      input_tokens: input,
      output_tokens: output,
      cache_tokens: cache,
      tokens: input + output + cache,
      cost_usd: num(row.cost_usd),
      share: num(row.share),
    };
  });
  const computed = rows.reduce((acc, row) => {
    acc.calls += row.calls;
    acc.input_tokens += row.input_tokens;
    acc.output_tokens += row.output_tokens;
    acc.cache_tokens += row.cache_tokens;
    acc.cost_usd += row.cost_usd;
    return acc;
  }, { calls: 0, input_tokens: 0, output_tokens: 0, cache_tokens: 0, cost_usd: 0 });
  // Доля — 0..1 по токенам (K1). Если сервер её не прислал, но токены есть,
  // считаем сами: колонка «Доля» не должна врать нулями у всех строк.
  if (!rows.some((row) => row.share > 0)) {
    const allTokens = rows.reduce((sum, row) => sum + row.tokens, 0);
    if (allTokens) rows.forEach((row) => { row.share = row.tokens / allTokens; });
  }

  const rawTotal = (usage.total && typeof usage.total === 'object') ? usage.total : null;
  const total = rawTotal
    ? {
      calls: num(rawTotal.calls),
      input_tokens: num(rawTotal.input_tokens),
      output_tokens: num(rawTotal.output_tokens),
      cache_tokens: num(rawTotal.cache_read_tokens) + num(rawTotal.cache_write_tokens),
      cost_usd: num(rawTotal.cost_usd),
    }
    : {
      calls: computed.calls,
      input_tokens: computed.input_tokens,
      output_tokens: computed.output_tokens,
      cache_tokens: computed.cache_tokens,
      cost_usd: Math.round(computed.cost_usd * 100) / 100,
    };
  const mismatch = Boolean(rawTotal) && (total.calls !== computed.calls
    || total.input_tokens !== computed.input_tokens
    || total.output_tokens !== computed.output_tokens
    || total.cache_tokens !== computed.cache_tokens);

  const cards = (Array.isArray(usage.by_card) ? usage.by_card : [])
    .filter((card) => card && typeof card === 'object')
    .map((card) => ({
      card_id: String(card.card_id || ''),
      title: String(card.title || card.card_id || ''),
      profile: String(card.profile || ''),
      model: String(card.model || ''),
      calls: num(card.calls),
      tokens: num(card.tokens),
      cost_usd: num(card.cost_usd),
    }))
    .sort((a, b) => b.cost_usd - a.cost_usd)
    .slice(0, 10);

  return {
    rows,
    total,
    cards,
    mismatch,
    empty: !rows.length && total.calls === 0,
  };
}

/**
 * Ключ карточки для счётчика: одна карточка — одно место, сколько бы сессий
 * (запусков) у неё ни было. `card_id` — главный; без него — название и профиль.
 * @param {object} item
 * @param {number} index
 * @returns {string}
 */
function cardKeyOf(item, index) {
  const id = String(item.card_id || '').trim();
  if (id) return id;
  const title = String(item.title || '').trim();
  const profile = String(item.profile || '').trim();
  if (title || profile) return title + '|' + profile;
  return '#' + String(index);
}

/**
 * Свернуть сессии в карточки: 3 перезапуска одной карточки — это ОДНА карточка,
 * а не три. Токены и стоимость складываются (при перезапуске они и правда ушли
 * дважды), вердикт карточки — худший из её сессий (`wrong` важнее перезапуска).
 * @param {Array} items
 * @returns {Array}
 */
export function cardGroups(items) {
  const map = new Map();
  (Array.isArray(items) ? items : []).forEach((item, index) => {
    if (!item || typeof item !== 'object') return;
    const key = cardKeyOf(item, index);
    let group = map.get(key);
    if (!group) {
      group = {
        key,
        card_id: String(item.card_id || ''),
        title: String(item.title || item.card_id || ''),
        profile: String(item.profile || ''),
        tokens: 0, cost_usd: 0, calls: 0, sessions: 0,
        verdicts: [], reason: '', expected: null, actual: null,
      };
      map.set(key, group);
    }
    group.sessions += 1;
    group.tokens += num(item.tokens);
    group.cost_usd += num(item.cost_usd);
    group.calls += num(item.calls);
    const verdict = String(item.verdict || 'wrong');
    if (!group.verdicts.includes(verdict)) group.verdicts.push(verdict);
    if (!group.reason && item.reason) group.reason = String(item.reason);
    if (!group.expected && item.expected) group.expected = item.expected;
    if (!group.actual && item.actual) group.actual = item.actual;
  });
  const groups = Array.from(map.values());
  for (const group of groups) {
    group.verdict = group.verdicts.includes('wrong') ? 'wrong'
      : (group.verdicts.includes('restart_waste') ? 'restart_waste' : (group.verdicts[0] || 'wrong'));
  }
  return groups;
}

/**
 * Плашка «не на той модели»: карточки, а не сессии.
 *
 * Источник числа — `wrong_model.count` сервера (K1: уникальные карточки с
 * вердиктом ≠ label_only). Список раскрытия — те же карточки, свёрнутые по
 * `card_id`: 3 перезапуска одной карточки не дают «4 карточки». Если ответ
 * старый/битый и сервер посчитал больше, чем есть карточек в списке, число не
 * может быть больше показанного — берём длину списка.
 *
 * @param {object} wrong поле `wrong_model` контракта K1
 * @returns {{count: number, tokens: number, cost_usd: number, items: Array,
 *   groups: Array, wrongCount: number, restartCount: number,
 *   restartsTokens: number, labelsOnly: number}|null}
 */
export function wrongModelModel(wrong) {
  if (!wrong || typeof wrong !== 'object') return null;
  const all = (Array.isArray(wrong.items) ? wrong.items : []).filter((item) => item && typeof item === 'object');
  const counted = all.filter((item) => String(item.verdict || '') !== 'label_only');
  const groups = cardGroups(counted);
  const labelsOnly = all.length ? all.length - counted.length : 0;
  const uniqueCount = groups.length;
  const serverCount = Math.trunc(num(wrong.count));
  const hasServerCount = wrong.count !== undefined && wrong.count !== null && Number.isFinite(Number(wrong.count));
  const count = hasServerCount
    ? (uniqueCount ? Math.min(serverCount, uniqueCount) : Math.max(0, serverCount))
    : uniqueCount;
  const tokens = (wrong.tokens !== undefined && wrong.tokens !== null)
    ? Math.max(0, num(wrong.tokens))
    : counted.reduce((sum, item) => sum + num(item.tokens), 0);
  const cost = (wrong.cost_usd !== undefined && wrong.cost_usd !== null)
    ? num(wrong.cost_usd)
    : counted.reduce((sum, item) => sum + num(item.cost_usd), 0);
  // Раскладка по смыслу: «не на той модели» и «перезапуск» — разные вещи.
  // Числа сервера (wrong/restart_cards), если есть; иначе — по карточкам списка.
  const wrongFromGroups = groups.filter((group) => group.verdict === 'wrong').length;
  const restartFromGroups = groups.filter((group) => group.verdict === 'restart_waste').length;
  const wrongCount = (wrong.wrong !== undefined && wrong.wrong !== null && Number.isFinite(Number(wrong.wrong)))
    ? Math.max(0, Math.trunc(num(wrong.wrong))) : wrongFromGroups;
  const restartCount = (wrong.restart_cards !== undefined && wrong.restart_cards !== null
    && Number.isFinite(Number(wrong.restart_cards)))
    ? Math.max(0, Math.trunc(num(wrong.restart_cards)))
    : ((wrong.restarts !== undefined && wrong.restarts !== null && Number.isFinite(Number(wrong.restarts)))
      ? Math.max(0, Math.trunc(num(wrong.restarts))) : restartFromGroups);
  const restartsTokens = (wrong.restarts_tokens !== undefined && wrong.restarts_tokens !== null)
    ? Math.max(0, num(wrong.restarts_tokens))
    : groups.filter((group) => group.verdict === 'restart_waste')
      .reduce((sum, group) => sum + group.tokens, 0);
  return {
    count,
    tokens,
    cost_usd: Math.round(cost * 100) / 100,
    items: all,
    groups,
    wrongCount,
    restartCount,
    restartsTokens,
    labelsOnly: all.length ? labelsOnly : Math.max(0, Math.trunc(num(wrong.label_only))),
  };
}

/** Мелкая строка параметров под названием модели: провайдер и режим рассуждения. */
function paramsLine(row) {
  const parts = [];
  if (row.provider) parts.push(row.provider);
  if (row.reasoning) parts.push('рассуждение: ' + row.reasoning);
  if (row.model && row.model !== row.label) parts.push(row.model);
  return parts.length
    ? h('span', { class: 'usage-tbl__params', title: parts.join(' · ') }, parts.join(' · '))
    : null;
}

/** Ячейка таблицы: подпись колонки дублируется в `data-label` для узкой панели. */
function cell(col, value, opts = {}) {
  return h('td', {
    class: 'usage-tbl__cell usage-tbl__cell--' + col.align,
    'data-label': col.label,
    title: opts.title || null,
  }, value);
}

/** Строка модели. */
function modelRow(row) {
  return h('tr', { class: 'usage-tbl__row', 'data-model': row.model || row.label },
    h('th', { scope: 'row', class: 'usage-tbl__model' },
      h('span', { class: 'usage-tbl__name', title: row.label }, row.label),
      paramsLine(row)),
    cell(COLUMNS[1], formatInt(row.calls)),
    cell(COLUMNS[2], formatShort(row.input_tokens), { title: formatInt(row.input_tokens) + ' токенов' }),
    cell(COLUMNS[3], formatShort(row.output_tokens), { title: formatInt(row.output_tokens) + ' токенов' }),
    cell(COLUMNS[4], formatShort(row.cache_tokens), { title: formatInt(row.cache_tokens) + ' токенов кэша' }),
    cell(COLUMNS[5], formatCost(row.cost_usd)),
    cell(COLUMNS[6], shareCell(row.share)));
}

/** Доля: полоска и проценты (в узкой панели полоска остаётся, текст — рядом). */
function shareCell(share) {
  const pct = Math.max(0, Math.min(1, num(share)));
  return h('span', { class: 'usage-tbl__share' },
    h('span', {
      class: 'usage-tbl__bar', 'aria-hidden': 'true',
      style: { '--share': String(pct) },
    }, h('span', { class: 'usage-tbl__bar-fill' })),
    h('span', { class: 'usage-tbl__share-text tnum' }, formatShare(pct)));
}

/** Итоговая строка: та же таблица, без модели. */
function totalRow(total) {
  return h('tfoot', { class: 'usage-tbl__foot' },
    h('tr', { class: 'usage-tbl__row usage-tbl__row--total' },
      h('th', { scope: 'row', class: 'usage-tbl__model' },
        h('span', { class: 'usage-tbl__name' }, 'Итого'),
        h('span', { class: 'usage-tbl__params' }, 'все строки таблицы')),
      cell(COLUMNS[1], formatInt(total.calls)),
      cell(COLUMNS[2], formatShort(total.input_tokens), { title: formatInt(total.input_tokens) + ' токенов' }),
      cell(COLUMNS[3], formatShort(total.output_tokens), { title: formatInt(total.output_tokens) + ' токенов' }),
      cell(COLUMNS[4], formatShort(total.cache_tokens), { title: formatInt(total.cache_tokens) + ' токенов кэша' }),
      cell(COLUMNS[5], formatCost(total.cost_usd)),
      cell(COLUMNS[6], shareCell(1))));
}

/** 1.18.0 (F): разбивка «Работа / Фон / Потери» из `usage.split3` (если сервер прислал). */
export function spend3Model(usage) {
  const u = usage && typeof usage === 'object' ? usage : {};
  const split = u.split3 && typeof u.split3 === 'object' ? u.split3 : null;
  if (!split) return null;
  const order = [['work', 'Работа'], ['background', 'Фон'], ['losses', 'Потери']];
  const rows = order.map(([key, label]) => {
    const row = split[key] && typeof split[key] === 'object' ? split[key] : {};
    return {
      key, label,
      tokens: Math.max(0, num(row.tokens)),
      cost_usd: num(row.cost_usd),
      share: Math.max(0, Math.min(1, num(row.share))),
      calls: num(row.calls),
    };
  });
  const total = u.split3_total && typeof u.split3_total === 'object' ? u.split3_total : {};
  const top = (Array.isArray(u.top_types) ? u.top_types : [])
    .filter((row) => row && typeof row === 'object').slice(0, 5)
    .map((row) => ({
      type: String(row.type || ''), label: String(row.label || row.type || 'Прочее'),
      cards: num(row.cards), runs: num(row.runs), tokens: num(row.tokens),
      cost_usd: num(row.cost_usd), share: num(row.share),
      loss_tokens: num(row.loss_tokens),
    }));
  return {
    rows,
    total: { tokens: num(total.tokens), cost_usd: num(total.cost_usd) },
    top,
    mismatch: Boolean(u.mismatch),
    mismatchText: String(u.mismatch_text || ''),
    levels: u.levels && typeof u.levels === 'object' ? u.levels : {},
  };
}

function spendBlock(spend) {
  if (!spend) return null;
  const box = h('div', { class: 'usage-tbl__spend', 'data-spend3': '1' });
  box.appendChild(h('div', { class: 'usage-tbl__spend-total', 'data-spend-total': '1' },
    'Всего: ' + formatInt(spend.total.tokens) + ' ' + noun(spend.total.tokens, ['токен', 'токена', 'токенов'])
    + ' · ' + formatCost(spend.total.cost_usd)));
  for (const row of spend.rows) {
    box.appendChild(h('div', { class: 'usage-tbl__spend-row usage-tbl__spend-row--' + row.key,
      'data-spend-row': row.key, 'data-tokens': String(row.tokens), 'data-cost': String(row.cost_usd) },
    h('span', { class: 'usage-tbl__spend-label' }, row.label),
    h('span', { class: 'usage-tbl__spend-nums tnum' },
      formatShort(row.tokens) + ' ток. · ' + formatCost(row.cost_usd) + ' · '
      + Math.round(row.share * 100) + ' %')));
  }
  const levels = spend.levels || {};
  const roomTotal = levels.room && levels.room.total ? levels.room.total : null;
  const boardTotal = levels.board && levels.board.total ? levels.board.total : null;
  if (roomTotal || boardTotal) {
    const parts = [];
    if (roomTotal) parts.push('комната: ' + formatShort(num(roomTotal.tokens)) + ' ток. · ' + formatCost(num(roomTotal.cost_usd)));
    if (boardTotal) parts.push('вся доска: ' + formatShort(num(boardTotal.tokens)) + ' ток. · ' + formatCost(num(boardTotal.cost_usd)));
    box.appendChild(h('div', { class: 'usage-tbl__spend-levels small muted', 'data-spend-levels': '1' }, parts.join(' · ')));
  }
  if (spend.mismatch) {
    box.appendChild(h('div', { class: 'usage-tbl__mismatch small muted' },
      spend.mismatchText || 'Работа + фон + потери не сходятся с итогом — показаны оба числа.'));
  }
  if (spend.top.length) {
    const details = h('details', { class: 'usage-tbl__top', 'data-top-types': String(spend.top.length) },
      h('summary', { class: 'usage-tbl__top-sum' }, 'Что тратит больше всего'));
    const body = h('div', { class: 'usage-tbl__top-body' });
    for (const row of spend.top) {
      body.appendChild(h('div', { class: 'usage-tbl__top-row', 'data-type': row.type },
        h('span', { class: 'usage-tbl__top-label' }, row.label),
        h('span', { class: 'usage-tbl__top-nums tnum' },
          formatInt(Math.round(row.cards)) + ' карт. · ' + formatShort(row.tokens) + ' ток. · ' + formatCost(row.cost_usd))));
    }
    details.appendChild(body);
    box.appendChild(details);
  }
  return box;
}

/** Три крупных числа над таблицей: вызовы, токены, стоимость. */
function statsLine(data) {
  const tokens = data.total.input_tokens + data.total.output_tokens + data.total.cache_tokens;
  const item = (value, label) => h('div', { class: 'usage-tbl__stat' },
    h('span', { class: 'usage-tbl__stat-value tnum' }, value),
    h('span', { class: 'usage-tbl__stat-label' }, label));
  return h('div', { class: 'usage-tbl__stats' },
    item(formatInt(data.total.calls), noun(data.total.calls, ['вызов', 'вызова', 'вызовов'])),
    item(formatInt(tokens), noun(tokens, ['токен', 'токена', 'токенов'])),
    item(formatCost(data.total.cost_usd), 'стоимость'));
}

/** Топ-10 карточек по стоимости — свёрнутым списком. */
function cardsBlock(cards) {
  if (!cards.length) return null;
  const rows = cards.map((card) => {
    const meta = [card.profile, card.model, formatInt(card.calls) + ' ' + noun(card.calls, ['вызов', 'вызова', 'вызовов'])]
      .filter(Boolean).join(' · ');
    return h('div', { class: 'usage-tbl__card-row', 'data-card': card.card_id },
      h('div', { class: 'usage-tbl__card-main' },
        h('span', { class: 'usage-tbl__card-title', title: card.title }, card.title),
        h('span', { class: 'usage-tbl__params', title: meta }, meta)),
      h('div', { class: 'usage-tbl__card-nums' },
        h('span', { class: 'usage-tbl__card-tokens tnum', title: 'Токенов в карточке' }, formatShort(card.tokens)),
        h('span', { class: 'usage-tbl__card-cost tnum' }, formatCost(card.cost_usd))));
  });
  return h('details', { class: 'usage-tbl__cards', 'data-usage-cards': String(cards.length) },
    h('summary', { class: 'usage-tbl__cards-sum' },
      h('span', null, 'По карточкам: топ-' + String(cards.length) + ' по стоимости'),
      h('span', { class: 'chip chip--muted tnum' }, formatCost(cards.reduce((s, c) => s + c.cost_usd, 0)))),
    h('div', { class: 'usage-tbl__cards-body' }, rows));
}

/** Одна карточка «не на той модели» / «перезапуск» в раскрытом списке. */
function wrongRow(item) {
  const verdict = String(item.verdict || 'wrong');
  const expected = item.expected || {};
  const actual = item.actual || {};
  const expectedName = String(expected.model || '');
  const actualName = String(actual.model || '');
  const modelLine = verdict === 'wrong'
    ? 'ожидалась ' + (expectedName || '—') + (expected.reasoning ? ' (' + expected.reasoning + ')' : '')
      + ' → шло ' + (actualName || '—')
    : (actualName || expectedName || '—') + ' · ' + (verdict === 'restart_waste'
      ? 'перезапуск, токены ушли дважды' : 'расхождение только в написании');
  const sessions = num(item.sessions);
  return h('div', {
    class: 'usage-tbl__wrong-row usage-tbl__wrong-row--' + verdict,
    'data-card': String(item.card_id || ''), 'data-verdict': verdict,
    'data-sessions': sessions ? String(sessions) : null,
  },
  h('div', { class: 'usage-tbl__wrong-top' },
    h('span', { class: 'chip usage-tbl__verdict usage-tbl__verdict--' + verdict },
      VERDICT_RU[verdict] || 'расхождение'),
    h('span', { class: 'usage-tbl__wrong-title' }, String(item.title || item.card_id || '')),
    verdict === 'label_only' ? h('span', { class: 'usage-tbl__wrong-notcount small muted' }, 'не в счётчике') : null,
    sessions > 1 ? h('span', { class: 'usage-tbl__wrong-sessions small muted' },
      'сессий: ' + String(sessions)) : null),
  h('div', { class: 'usage-tbl__params' }, modelLine),
  h('div', { class: 'usage-tbl__wrong-nums small muted' },
    [String(item.profile || ''), formatInt(item.tokens) + ' токенов',
      formatCost(item.cost_usd),
      item.calls ? formatInt(item.calls) + ' ' + noun(item.calls, ['вызов', 'вызова', 'вызовов']) : '']
      .filter(Boolean).join(' · ')),
  item.reason ? h('div', { class: 'usage-tbl__wrong-reason small muted' }, String(item.reason)) : null);
}

/**
 * Плашка расхождений. Считает КАРТОЧКИ (уникальные `card_id`), а не сессии:
 * число равно `wrong_model.count` сервера. «Не на той модели» и «перезапуск,
 * токены ушли дважды» названы по отдельности — это разные вещи.
 */
function wrongBlock(wrong) {
  if (!wrong || !wrong.count) return null;
  const counted = wrong.groups || [];
  const labelsOnly = wrong.items.filter((item) => String(item.verdict || '') === 'label_only');
  const parts = [];
  if (wrong.wrongCount) parts.push('не на той модели: ' + String(wrong.wrongCount));
  if (wrong.restartCount) {
    parts.push('перезапуски: ' + String(wrong.restartCount) + ' — токены ушли дважды'
      + (wrong.restartsTokens ? ' (' + formatInt(wrong.restartsTokens) + ')' : ''));
  }
  return h('details', {
    class: 'usage-tbl__wrong', 'data-wrong-model': String(wrong.count),
    'data-wrong-tokens': String(wrong.tokens),
  },
  h('summary', { class: 'usage-tbl__wrong-sum' },
    h('span', { class: 'usage-tbl__wrong-icon', 'aria-hidden': 'true' }, '!'),
    h('span', { class: 'usage-tbl__wrong-text' },
      h('span', { class: 'usage-tbl__wrong-main' },
        'Карточек с потерянным расходом: ' + String(wrong.count)
        + ' — потеряно ' + formatInt(wrong.tokens) + ' токенов'),
      parts.length ? h('span', { class: 'usage-tbl__wrong-breakdown small muted' }, parts.join(' · ')) : null),
    h('span', { class: 'usage-tbl__wrong-cost tnum' }, formatCost(wrong.cost_usd))),
  h('div', { class: 'usage-tbl__wrong-body' },
    counted.map(wrongRow),
    labelsOnly.length
      ? h('div', { class: 'usage-tbl__wrong-note small muted' },
        'Ещё ' + String(labelsOnly.length) + ' '
        + noun(labelsOnly.length, ['расхождение', 'расхождения', 'расхождений'])
        + ' только в написании модели — в счётчик не входят.')
      : null));
}

/**
 * Собрать блок расхода задачи.
 *
 * @param {{usage: object, wrongModel?: object, rid?: string}} opts
 * @returns {HTMLElement|null} null — новых полей нет (старая задача)
 */
export function buildUsageTable(opts = {}) {
  const data = usageModel(opts.usage);
  if (!data) return null;
  const wrong = wrongModelModel(opts.wrongModel);
  const section = h('section', {
    class: 'card req-side usage-tbl', 'data-usage-table': String(opts.rid || ''),
    'aria-label': 'Расход по этой задаче',
  });
  section.appendChild(h('div', { class: 'usage-tbl__head' },
    h('h2', { class: 'usage-tbl__title' }, 'Расход'),
    h('span', { class: 'usage-tbl__note small muted', title: 'Цифры — из одного счётчика сервера' },
      'по моделям и карточкам')));
  if (data.empty) {
    section.appendChild(h('div', { class: 'usage-tbl__empty small muted' },
      'Карточки ещё не запускались — расхода нет.'));
    return section;
  }
  section.appendChild(statsLine(data));
  // 1.18.0 (F): сверху — общая цифра «Всего» и разбивка работа / фон / потери.
  const spend = spend3Model(opts.usage);
  if (spend) section.appendChild(spendBlock(spend));
  if (data.mismatch) {
    section.appendChild(h('div', { class: 'usage-tbl__mismatch small muted' },
      'Сумма строк расходится с итогом сервера — показаны оба числа, ничего не скрыто.'));
  }
  const table = h('table', { class: 'usage-tbl__table' },
    h('colgroup', null,
      COLUMNS.map((col) => h('col', { class: 'usage-tbl__col usage-tbl__col--' + col.key }))),
    h('thead', { class: 'usage-tbl__thead' },
      h('tr', null, COLUMNS.map((col) => h('th', {
        scope: 'col', class: 'usage-tbl__th usage-tbl__th--' + col.align,
      }, col.label)))),
    h('tbody', null, data.rows.map(modelRow)),
    totalRow(data.total));
  section.appendChild(h('div', { class: 'usage-tbl__table-wrap' }, table));
  const cards = cardsBlock(data.cards);
  if (cards) section.appendChild(cards);
  const wrongNode = wrongBlock(wrong);
  if (wrongNode) section.appendChild(wrongNode);
  return section;
}

/**
 * Поставить блок расхода в колонку задачи. Повторный вызов ничего не дублирует.
 *
 * @param {HTMLElement} parent
 * @param {{usage: object, wrongModel?: object, rid?: string}} opts
 * @returns {HTMLElement|null} null — новых полей нет, колонка покажет старый путь
 */
export function mountUsageTable(parent, opts = {}) {
  const node = buildUsageTable(opts);
  if (!node || !parent) return null;
  const rid = String(opts.rid || '');
  // Ищем прошлый блок обходом детей: `querySelector` с селектором по атрибуту
  // есть не в каждом мини-DOM, а страница не должна получить два блока.
  let old = null;
  if (rid) {
    for (const child of Array.from(parent.childNodes || [])) {
      if (child && child.nodeType === 1 && child.getAttribute
        && child.getAttribute('data-usage-table') === rid) { old = child; break; }
    }
  }
  if (old) {
    if (typeof parent.replaceChild === 'function') parent.replaceChild(node, old);
    else { parent.removeChild(old); parent.appendChild(node); }
  } else {
    parent.appendChild(node);
  }
  return node;
}

export default {
  VERDICT_RU, COLUMNS, formatInt, formatShort, formatCost, formatShare,
  usageModel, cardGroups, wrongModelModel, spend3Model, buildUsageTable, mountUsageTable,
};
