/**
 * w38-item-detail.js — описания пунктов по важности и режим «один пункт» (1.18.0, часть E).
 *
 * * routine — заголовок и одна строка «зачем» (≤ 140 знаков);
 * * medium — три короткие строки (что / зачем / что будет);
 * * important и critical — те же три строки + кнопка «Подробно»;
 * * «Подробно» открывается НЕ окном поверх страницы, а полноширинной панелью
 *   «один пункт»: большой заголовок, три строки, детали (что затронуто, файлы,
 *   проверки, откуда), варианты (рекомендуемый выделен), кнопки
 *   «Согласен / Не согласен / Комментарий / Надиктовать», «Предыдущий / Следующий»
 *   и «Назад к списку»;
 * * для critical — блок части D: что именно / зачем / сохранено ли (автопроверка
 *   копии, «копии не нашёл» красным) / что будет, если не удалять / обратимо ли;
 * * локальные счётчики использования (localStorage, никуда не уходят): какие
 *   пункты раскрывали, сколько раз нажали «Подробно», согласия без чтения < 2 с.
 */

import { h } from '../util.js';
import { icon } from '../icons.js';

export const USAGE_KEY = 'teamroom.usage.w40';
export const FAST_CONSENT_MS = 2000;
export const DETAIL_LEVELS = ['important', 'critical'];

/** Безопасный текст: null/undefined/boolean не попадают в DOM. */
export function safeText(value) {
  if (value === null || value === undefined || value === true || value === false) return '';
  const text = String(value);
  return text === 'null' || text === 'undefined' ? '' : text;
}

/** Уровень важности пункта (с вложенного question/raw). */
export function levelOf(item) {
  const raw = rawOf(item);
  const imp = raw.importance && typeof raw.importance === 'object' ? raw.importance : {};
  return String(imp.level || raw.level || 'medium');
}

export function rawOf(item) {
  if (!item || typeof item !== 'object') return {};
  if (item.kind === 'question' && item.question && typeof item.question === 'object') return item.question;
  if (item.raw && typeof item.raw === 'object' && !item.importance) return item.raw;
  return item;
}

/** Нужен ли режим «один пункт» и кнопка «Подробно» (только important/critical). */
export function isDetailMode(item) {
  const raw = rawOf(item);
  if (raw.detail_mode === true) return true;
  if (raw.description_plain && raw.description_plain.detail_mode) return true;
  return DETAIL_LEVELS.includes(levelOf(raw));
}

/** Три строки описания: из description_plain / lines / explain, иначе из полей пункта. */
export function itemLines(item) {
  const raw = rawOf(item);
  const plain = raw.description_plain && typeof raw.description_plain === 'object'
    ? raw.description_plain : null;
  if (plain && Array.isArray(plain.lines) && plain.lines.length) {
    return plain.lines.map((row) => ({ key: String(row.key || ''), label: String(row.label || ''), text: safeText(row.text) }))
      .filter((row) => row.text);
  }
  if (Array.isArray(raw.lines) && raw.lines.length) {
    return raw.lines.map((row) => ({ key: String(row.key || ''), label: String(row.label || ''), text: safeText(row.text) }))
      .filter((row) => row.text);
  }
  const ex = raw.explain && typeof raw.explain === 'object' ? raw.explain : {};
  const what = safeText(ex.what || raw.what || raw.title || raw.text || raw.description);
  const why = safeText(ex.why || raw.why);
  const consequence = safeText(ex.consequence || raw.consequence);
  const level = levelOf(raw);
  if (level === 'routine') return why ? [{ key: 'why', label: 'Зачем', text: why }] : [];
  const out = [];
  if (what) out.push({ key: 'what', label: 'Что', text: what });
  if (why) out.push({ key: 'why', label: 'Зачем', text: why });
  if (consequence) out.push({ key: 'consequence', label: 'Что будет', text: consequence });
  return out;
}

/** Детали для режима «один пункт»: что затронуто, файлы, проверки, откуда. */
export function itemDetails(item) {
  const raw = rawOf(item);
  const plain = raw.description_plain && typeof raw.description_plain === 'object' ? raw.description_plain : {};
  const d = plain.details && typeof plain.details === 'object' ? plain.details : {};
  return {
    affected: Array.isArray(d.affected) ? d.affected.map(safeText).filter(Boolean) : [],
    checks: Array.isArray(d.checks) ? d.checks.map(safeText).filter(Boolean) : [],
    source: safeText(d.source || raw.source || ''),
    kindLabel: safeText(d.kind_label || ''),
    what: safeText(d.what || raw.what || raw.text),
    why: safeText(d.why || raw.why),
    consequence: safeText(d.consequence || raw.consequence),
  };
}

/** Варианты пункта: рекомендуемый выделен. */
export function itemOptions(item) {
  const raw = rawOf(item);
  const plain = raw.description_plain && typeof raw.description_plain === 'object' ? raw.description_plain : {};
  const list = Array.isArray(plain.options) && plain.options.length ? plain.options : (
    Array.isArray(raw.options) ? raw.options : (
      Array.isArray(raw.proposed_answers) ? raw.proposed_answers : []));
  const recommendation = safeText(raw.recommendation || plain.recommendation);
  return list.filter((o) => o && typeof o === 'object').map((o) => {
    const label = safeText(o.label || o.text || o.title);
    const recommended = Boolean(o.recommended) || (label && recommendation && label.toLowerCase() === recommendation.toLowerCase());
    return { id: safeText(o.id), label, recommended, why: safeText(o.why) };
  }).filter((o) => o.label);
}

/** Блок опасного действия (часть D) из `critical_plain` или description_plain.critical. */
export function criticalInfo(item) {
  const raw = rawOf(item);
  const plain = raw.description_plain && typeof raw.description_plain === 'object' ? raw.description_plain : {};
  const crit = raw.critical_plain || plain.critical;
  return crit && typeof crit === 'object' ? crit : null;
}

/** Кнопка «Согласен» заблокирована, если автопроверка копии для critical не прошла. */
export function consentDisabled(item) {
  if (rawOf(item).consent_disabled === true) return true;
  const crit = criticalInfo(item);
  return Boolean(crit && crit.consent_disabled);
}

/** Собрать блок «опасное действие» понятным языком. */
export function criticalNode(item) {
  const crit = criticalInfo(item);
  if (!crit) return null;
  const ok = Boolean(crit.saved && crit.saved.ok);
  const box = h('div', { class: 'w38-crit ' + (ok ? 'w38-crit--ok' : 'w38-crit--danger'),
    'data-critical': '1', 'data-saved': ok ? '1' : '0' });
  box.appendChild(h('div', { class: 'w38-crit__head' }, icon(ok ? 'pass' : 'warning', { size: 14 }),
    h('span', { class: 'w38-crit__label' }, ok ? 'Копия проверена: ' + safeText(crit.saved.text) : 'копии не нашёл')));
  const rows = [
    ['Что именно', crit.what],
    ['Зачем', crit.why],
    ['Сохранено ли', ok ? (crit.saved && crit.saved.text) || 'сохранено' : (crit.saved && crit.saved.text) || 'НЕ нашёл копии'],
    ['Если не удалять', crit.if_not],
    ['Обратимо ли', crit.reversible_text || (crit.reversible ? 'да, можно вернуть' : 'нет, вернуть будет нельзя')],
  ];
  for (const [label, text] of rows) {
    const value = safeText(text);
    if (!value) continue;
    box.appendChild(h('div', { class: 'w38-crit__row', 'data-crit-row': label },
      h('span', { class: 'w38-crit__k' }, label + ': '), h('span', { class: 'w38-crit__v' }, value)));
  }
  if (!ok) {
    box.appendChild(h('div', { class: 'w38-crit__offer', 'data-critical-offer': '1' },
      'Согласие отключено, пока нет копии. Сначала сохранить: сделайте копию или коммит, затем вернитесь.'));
    box.appendChild(h('button', {
      type: 'button', class: 'btn btn--secondary btn--sm w38-crit__save', 'data-action': 'save-first',
      title: 'Сначала сохранить — согласие появится после проверки копии',
    }, icon('save', { size: 12 }), 'Сначала сохранить'));
  }
  return box;
}

/* ───────────────── локальные счётчики использования (наружу не уходят) ── */

function storage() {
  try {
    if (typeof localStorage !== 'undefined') return localStorage;
  } catch { /* приватный режим */ }
  return null;
}

export function readCounters() {
  const ls = storage();
  if (!ls) return { expands: 0, items: {}, consents: 0, fastConsents: 0 };
  try {
    const raw = JSON.parse(ls.getItem(USAGE_KEY) || '{}');
    if (!raw || typeof raw !== 'object') return { expands: 0, items: {}, consents: 0, fastConsents: 0 };
    return {
      expands: Number(raw.expands) || 0,
      items: raw.items && typeof raw.items === 'object' ? raw.items : {},
      consents: Number(raw.consents) || 0,
      fastConsents: Number(raw.fastConsents) || 0,
    };
  } catch {
    return { expands: 0, items: {}, consents: 0, fastConsents: 0 };
  }
}

export function writeCounters(data) {
  const ls = storage();
  if (!ls) return data;
  try { ls.setItem(USAGE_KEY, JSON.stringify(data)); } catch { /* переполнение — не беда */ }
  return data;
}

/** Отметить раскрытие «Подробно» (какой пункт, сколько раз). */
export function noteExpand(item) {
  const raw = rawOf(item);
  const id = safeText(raw.id || raw.card_id || raw.text || 'item').slice(0, 80);
  const data = readCounters();
  data.expands += 1;
  data.items[id] = (Number(data.items[id]) || 0) + 1;
  return writeCounters(data);
}

/** Отметить согласие; слишком быстрое (< 2 с) считается «без чтения». */
export function noteConsent(item, readMs) {
  const raw = rawOf(item);
  const id = safeText(raw.id || raw.card_id || raw.text || 'item').slice(0, 80);
  const data = readCounters();
  data.consents += 1;
  if (Number(readMs) >= 0 && Number(readMs) < FAST_CONSENT_MS) data.fastConsents += 1;
  data.items[id] = data.items[id] || 0;
  return writeCounters(data);
}

/* ─────────────────────────────── панель «один пункт» ───────────────────── */

/**
 * Полноширинная панель «один пункт» (не окно поверх страницы).
 *
 * @param {object} item элемент списка ожиданий
 * @param {object} deps {index,total,onPrev,onNext,onBack,onAgree,onDisagree,
 *                       onComment,onDictate,cardNode,requestId}
 * @returns {HTMLElement}
 */
export function buildOneItemPanel(item, deps = {}) {
  const o = deps || {};
  const raw = rawOf(item);
  const level = levelOf(raw);
  const title = safeText(raw.title || raw.text || raw.description || raw.label || 'Пункт');
  const lines = itemLines(item);
  const details = itemDetails(item);
  const options = itemOptions(item);
  const crit = criticalNode(item);
  const panel = h('section', {
    class: 'w38-one', 'data-one-item': '1', 'data-level': level,
    'data-one-index': String(o.index || 0), 'data-one-total': String(o.total || 1),
    'aria-label': 'Один пункт: ' + title,
  });
  panel.appendChild(h('div', { class: 'w38-one__top' },
    h('button', {
      type: 'button', class: 'btn btn--ghost btn--sm w38-one__back', 'data-action': 'one-back',
      onclick: () => { if (typeof o.onBack === 'function') o.onBack(); },
    }, icon('arrow-left', { size: 12 }), 'Назад к списку'),
    h('span', { class: 'w38-one__counter' },
      'Пункт ' + (Number(o.index || 0) + 1) + ' из ' + (Number(o.total) || 1))));
  panel.appendChild(h('h2', { class: 'w38-one__title' }, title));
  const linesBox = h('div', { class: 'w38-one__lines' });
  for (const row of lines) {
    linesBox.appendChild(h('div', { class: 'w38-one__line', 'data-line': row.key },
      h('span', { class: 'w38-one__k' }, (row.label || '') + ': '),
      h('span', { class: 'w38-one__v' }, row.text)));
  }
  if (lines.length) panel.appendChild(linesBox);
  if (crit) panel.appendChild(crit);

  const det = h('div', { class: 'w38-one__details' });
  const add = (label, value) => {
    const text = safeText(value);
    if (text) det.appendChild(h('div', { class: 'w38-one__drow' },
      h('span', { class: 'w38-one__dk' }, label + ': '), h('span', { class: 'w38-one__dv' }, text)));
  };
  add('Что затронуто', details.what);
  add('Откуда', details.source);
  if (details.affected.length) add('Файлы и карточки', details.affected.join('; '));
  if (details.checks.length) add('Проверки', details.checks.join('; '));
  if (details.affected.length || details.checks.length || details.source || details.what) {
    panel.appendChild(det);
  }

  if (options.length) {
    const opts = h('div', { class: 'w38-one__options', role: 'group', 'aria-label': 'Варианты' });
    for (const opt of options) {
      opts.appendChild(h('button', {
        type: 'button',
        class: 'btn btn--sm w38-one__opt ' + (opt.recommended ? 'btn--primary w38-one__opt--rec' : 'btn--secondary'),
        'data-option-id': opt.id, 'data-recommended': opt.recommended ? '1' : '0',
        title: opt.why || (opt.recommended ? 'Рекомендуемый вариант' : 'Выбрать этот вариант'),
        onclick: () => { if (typeof o.onAgree === 'function') o.onAgree(opt); },
      }, opt.label + (opt.recommended ? ' · рекомендуется' : '')));
    }
    panel.appendChild(opts);
  }

  if (o.cardNode && typeof o.cardNode.nodeType === 'number') {
    const body = h('div', { class: 'w38-one__body' }, o.cardNode);
    panel.appendChild(body);
  }

  const disabled = consentDisabled(item);
  const isOff = (el) => Boolean(el && (el.disabled || (typeof el.hasAttribute === 'function' && el.hasAttribute('disabled'))));
  const acts = h('div', { class: 'w38-one__acts' });
  const agree = h('button', {
    type: 'button', class: 'btn btn--primary btn--sm', 'data-action': 'one-agree',
    disabled: disabled, title: disabled ? 'Копии нет — согласие отключено' : 'Согласиться с пунктом',
    onclick: () => { if (!isOff(agree) && typeof o.onAgree === 'function') o.onAgree(null); },
  }, icon('check', { size: 12 }), 'Согласен');
  const disagree = h('button', {
    type: 'button', class: 'btn btn--secondary btn--sm', 'data-action': 'one-disagree',
    disabled: disabled,
    onclick: () => { if (!isOff(disagree) && typeof o.onDisagree === 'function') o.onDisagree(); },
  }, 'Не согласен');
  const comment = h('button', {
    type: 'button', class: 'btn btn--secondary btn--sm', 'data-action': 'one-comment',
    onclick: () => { if (typeof o.onComment === 'function') o.onComment(); },
  }, icon('comment', { size: 12 }), 'Комментарий');
  const dictate = h('button', {
    type: 'button', class: 'btn btn--ghost btn--sm', 'data-action': 'one-dictate',
    title: 'Надиктовать ответ голосом',
    onclick: () => { if (typeof o.onDictate === 'function') o.onDictate(); },
  }, icon('mic', { size: 12 }), 'Надиктовать');
  acts.append(agree, disagree, comment, dictate);
  panel.appendChild(acts);

  const nav = h('div', { class: 'w38-one__nav' });
  const prev = h('button', {
    type: 'button', class: 'btn btn--secondary btn--sm', 'data-action': 'one-prev',
    disabled: Number(o.index || 0) <= 0,
    onclick: () => { if (!prev.disabled && typeof o.onPrev === 'function') o.onPrev(); },
  }, icon('arrow-left', { size: 12 }), 'Предыдущий пункт');
  const next = h('button', {
    type: 'button', class: 'btn btn--secondary btn--sm', 'data-action': 'one-next',
    disabled: Number(o.index || 0) >= (Number(o.total || 1) - 1),
    onclick: () => { if (!next.disabled && typeof o.onNext === 'function') o.onNext(); },
  }, 'Следующий пункт', icon('arrow-right', { size: 12 }));
  nav.append(prev, next);
  panel.appendChild(nav);
  return panel;
}

/** Кнопка «Подробно» — только для important/critical (для остальных null). */
export function detailButton(item, onOpen) {
  if (!isDetailMode(item)) return null;
  return h('button', {
    type: 'button', class: 'btn btn--ghost btn--sm w38-detail-btn', 'data-action': 'item-detail',
    title: 'Открыть этот пункт целиком: три строки, детали, варианты и кнопки решения',
    onclick: () => { if (typeof onOpen === 'function') onOpen(); },
  }, icon('book', { size: 12 }), 'Подробно');
}

export default {
  USAGE_KEY, FAST_CONSENT_MS, DETAIL_LEVELS, safeText, levelOf, rawOf, isDetailMode,
  itemLines, itemDetails, itemOptions, criticalInfo, consentDisabled, criticalNode,
  readCounters, writeCounters, noteExpand, noteConsent, buildOneItemPanel, detailButton,
};
