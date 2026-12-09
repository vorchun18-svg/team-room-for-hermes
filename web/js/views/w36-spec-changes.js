/**
 * w36-spec-changes.js — K2 волны 36 (Д89): «Что изменилось в ТЗ».
 *
 * Человек не перечитывает ТЗ целиком и не ищет перестановку запятой: в блоке ТЗ
 * сверху показываются ТОЛЬКО изменённые пункты — пара «было → стало» с
 * подсветкой отличающихся слов и знаков, причина (если руководитель её указал),
 * отдельные пометки «добавлено» и «удалено». Ниже — строка «без изменений: N
 * пунктов — читать их не нужно».
 *
 * Данные — только `spec.changes` контракта K2 (сервер P2): ничего не считаем по
 * догадке, версия 1 → `changes: null` → блока нет. Кнопка «Подтвердить изменения»
 * — СУЩЕСТВУЮЩЕЕ действие `spec_approve`: модуль только подсказывает подпись
 * (`approveLabel`), новых действий не вводит. «К этому пункту» — готовый
 * `pointButton` из `message-point.js` (K4, `setAnchor`).
 *
 * Разница слов — общий `svod-diff.js` (LCS по словам), поэтому видна даже правка
 * одного знака: неизменная часть остаётся обычным текстом, изменённая — цветом и
 * подчёркиванием/зачёркиванием.
 *
 * Модуль без побочных эффектов при импорте: проверяется node --test.
 */

import { h } from '../util.js';
import { icon } from '../icons.js';
import { ensureCss } from '../ui.js';
import { diffWords, plural } from '../svod-diff.js';
import { pointButton } from './message-point.js';

/** Стили K2 — отдельным файлом. */
export const W36_SPEC_CSS = 'css/w36-spec.css';

/** Заголовок блока — один источник для вида и тестов. */
export const CHANGES_TITLE = 'Что изменилось в ТЗ';
/** Подпись существующей кнопки `spec_approve`, когда есть изменения. */
export const APPROVE_LABEL = 'Подтвердить изменения';

/** Пометки видов изменений. */
export const KIND_RU = {
  changed: { label: 'изменён', tone: 'warn', icon: 'edit' },
  added: { label: 'добавлен', tone: 'ok', icon: 'add' },
  removed: { label: 'удалён', tone: 'danger', icon: 'trash' },
};

/** Виды изменений контракта K2. Незнакомый вид (например `moved`) — пропуск. */
export const CHANGE_KINDS = ['changed', 'added', 'removed'];

function text(value) {
  return String(value === null || value === undefined ? '' : value).trim();
}

function num(value) {
  const n = Number(value);
  return Number.isFinite(n) && n > 0 ? Math.trunc(n) : 0;
}

/** Достать блок `changes` из `detail.spec`, ответа `GET .../spec` или самого spec. */
function changesRaw(input) {
  const box = input && typeof input === 'object' ? input : null;
  if (!box) return null;
  const spec = box.spec && typeof box.spec === 'object' ? box.spec : box;
  const changes = spec && spec.changes && typeof spec.changes === 'object'
    && !Array.isArray(spec.changes) ? spec.changes : null;
  if (changes) return changes;
  // Модуль принимает и сам блок изменений (`detail.spec.changes`) — так его
  // передаёт блок ТЗ, чтобы не разворачивать обёртку обратно.
  if (Array.isArray(box.items) || box.from_version !== undefined || box.to_version !== undefined) {
    return box;
  }
  return null;
}

/**
 * Нормализованный вид `spec.changes`.
 * @param {object|null} input `detail.spec`, ответ `GET .../spec` или сам spec
 * @returns {{from:number,to:number,unchanged:number,items:Array}|null}
 */
export function changesModel(input) {
  const raw = changesRaw(input);
  if (!raw) return null;
  const items = (Array.isArray(raw.items) ? raw.items : [])
    .filter((it) => it && typeof it === 'object')
    .map((it, i) => {
      // Нет вида — совместимость: считаем «изменён». Незнакомый вид (сервер
      // новее клиента, например `moved`) — пункт пропускаем без ошибки.
      const rawKind = text(it.kind);
      const kind = rawKind || 'changed';
      if (!CHANGE_KINDS.includes(kind)) return null;
      const anchor = it.anchor && typeof it.anchor === 'object' ? it.anchor : null;
      return {
        id: text(it.id) || 'c' + (i + 1),
        kind,
        title: text(it.title),
        before: String(it.before === null || it.before === undefined ? '' : it.before),
        after: String(it.after === null || it.after === undefined ? '' : it.after),
        reason: text(it.reason),
        anchor: {
          kind: 'spec',
          ref: text(anchor && (anchor.ref || anchor.id)) || text(it.id),
          label: text(anchor && (anchor.label || anchor.title)),
        },
      };
    })
    .filter((it) => it && (it.kind !== 'changed' || it.before.trim() || it.after.trim()));
  // Изменений нет — блока тоже нет (нечего показывать и подтверждать).
  if (!items.length) return null;
  return {
    from: num(raw.from_version),
    to: num(raw.to_version),
    unchanged: Math.max(0, Number(raw.unchanged_count) || 0),
    items,
  };
}

/** Есть ли что подтверждать: изменения пришли и в них есть пункты. */
export function hasSpecChanges(input) {
  const model = changesModel(input);
  return Boolean(model && model.items.length);
}

/**
 * Сколько пунктов каждого вида. Бейдж «изменено: 15» раньше считал и
 * добавленные; теперь виды считаются раздельно (P2-7).
 * @param {{items:Array}|null} model
 * @returns {{changed:number,added:number,removed:number}}
 */
export function changeCounts(model) {
  const out = { changed: 0, added: 0, removed: 0 };
  const items = model && Array.isArray(model.items) ? model.items : [];
  for (const item of items) {
    if (item && Object.prototype.hasOwnProperty.call(out, item.kind)) out[item.kind] += 1;
  }
  return out;
}

/** Подпись бейджа: «изменено: 6, добавлено: 9» — нули не показываются. */
export function changeCountLabel(model) {
  const counts = changeCounts(model);
  const parts = [];
  if (counts.changed) parts.push('изменено: ' + counts.changed);
  if (counts.added) parts.push('добавлено: ' + counts.added);
  if (counts.removed) parts.push('удалено: ' + counts.removed);
  return parts.join(', ');
}

/** Подпись существующей кнопки `spec_approve` при наличии изменений (иначе ''). */
export function approveLabel(input) {
  return hasSpecChanges(input) ? APPROVE_LABEL : '';
}

/**
 * Разложить пару «было/стало» на куски: неизменное — обычный текст, изменённое —
 * `<del>` (было) и `<ins>` (стало). Даже разница в одном знаке получает свой узел.
 * @param {string} before
 * @param {string} after
 * @returns {{before:Array<{text:string,changed:boolean}>,after:Array<{text:string,changed:boolean}>}}
 */
export function splitDiff(before, after) {
  const ops = diffWords(before, after);
  const out = { before: [], after: [] };
  const push = (side, part) => {
    if (!part.text) return;
    const last = side[side.length - 1];
    if (last && last.changed === part.changed) last.text += part.text;
    else side.push({ text: part.text, changed: part.changed });
  };
  for (const op of ops) {
    if (op.kind === 'same') {
      push(out.before, { text: op.text, changed: false });
      push(out.after, { text: op.text, changed: false });
    } else if (op.kind === 'del') {
      push(out.before, { text: op.text, changed: true });
    } else if (op.kind === 'add') {
      push(out.after, { text: op.text, changed: true });
    }
  }
  return out;
}

function partsNode(parts, tag, cls) {
  return h('span', { class: 'w36-change__text' }, parts.map((part) => (
    part.changed ? h(tag, { class: cls }, part.text) : h('span', { class: 'w36-change__same' }, part.text)
  )));
}

function sideRow(label, parts, tag, cls) {
  return h('div', { class: 'w36-change__side' },
    h('span', { class: 'w36-change__label' }, label),
    partsNode(parts, tag, cls));
}

function anchorOf(item) {
  const a = item.anchor || {};
  return {
    kind: 'spec',
    ref: a.ref || item.id,
    label: a.label || ('ТЗ, пункт: ' + (item.title || item.id)),
  };
}

function changeRow(item, index) {
  const meta = KIND_RU[item.kind] || KIND_RU.changed;
  const row = h('li', {
    class: 'w36-change w36-change--' + item.kind,
    'data-w36-change': item.id, 'data-kind': item.kind,
  });
  row.appendChild(h('div', { class: 'w36-change__head' },
    h('span', { class: 'chip chip--' + meta.tone + ' w36-change__kind' },
      icon(meta.icon, { size: 10 }), h('span', null, meta.label)),
    h('span', { class: 'w36-change__title' }, item.title || 'Пункт ' + (index + 1))));
  const parts = splitDiff(item.before, item.after);
  if (item.kind === 'added') {
    row.appendChild(sideRow('добавлено:', parts.after, 'ins', 'w36-diff__ins'));
  } else if (item.kind === 'removed') {
    row.appendChild(sideRow('удалено:', parts.before, 'del', 'w36-diff__del'));
  } else {
    row.appendChild(sideRow('было:', parts.before, 'del', 'w36-diff__del'));
    row.appendChild(sideRow('стало:', parts.after, 'ins', 'w36-diff__ins'));
  }
  if (item.reason) {
    row.appendChild(h('div', { class: 'w36-change__reason' },
      icon('info', { size: 11 }), h('span', null, 'Причина: ' + item.reason)));
  }
  const point = pointButton({
    ...anchorOf(item),
    title: 'Поставить метку «к этому пункту» и перейти к «Сообщению по задаче»',
    className: 'w36-change__point',
  });
  if (point) row.appendChild(h('div', { class: 'w36-change__actions' }, point));
  return row;
}

function markItems(root, model) {
  if (!root || typeof root.querySelectorAll !== 'function') return;
  for (const item of model.items) {
    if (!item.id || item.kind === 'removed') continue;
    const safe = String(item.id).replace(/["\\]/g, '\\$&');
    let rows = [];
    try { rows = Array.from(root.querySelectorAll('[data-spec-item="' + safe + '"]')); } catch { rows = []; }
    for (const row of rows) {
      try {
        row.classList.add('w36-item--' + item.kind);
      } catch { /* узел без классов — пропускаем */ }
    }
  }
}

/**
 * Нарисовать блок изменений в слоте P1 (`.task-spec__changes-slot`).
 *
 * @param {HTMLElement|null} slot пустой слот в блоке ТЗ
 * @param {object|null} input `detail.spec` / ответ `GET .../spec` / сам spec
 * @param {{root?: HTMLElement}} [opts] `root` — где искать строки пунктов для подсветки
 * @returns {HTMLElement|null} блок или null, если изменений нет
 */
export function fillSpecChanges(slot, input, opts = {}) {
  if (!slot) return null;
  const model = changesModel(input);
  const clear = () => {
    if (typeof slot.replaceChildren === 'function') slot.replaceChildren();
    else slot.textContent = '';
  };
  if (!model || !model.items.length) {
    clear();
    slot.setAttribute('data-w36-changes', 'none');
    return null;
  }
  ensureCss(W36_SPEC_CSS);
  const versionText = model.from && model.to
    ? ' (версия ' + model.from + ' → ' + model.to + ')'
    : (model.to ? ' (версия ' + model.to + ')' : '');
  // P2-7: «изменено» — только действительно изменённые. Добавленные и удалённые
  // считаются отдельно; нулевые виды не показываются.
  const counts = changeCounts(model);
  const box = h('section', {
    class: 'w36-changes', 'data-w36-changes': String(model.items.length),
    'data-changed': String(counts.changed), 'data-added': String(counts.added),
    'data-removed': String(counts.removed),
    'aria-label': CHANGES_TITLE + versionText,
  },
  h('div', { class: 'w36-changes__head' },
    h('h4', { class: 'w36-changes__title' }, CHANGES_TITLE + versionText),
    h('span', { class: 'chip chip--warn w36-changes__count' },
      changeCountLabel(model))),
  h('p', { class: 'w36-changes__hint small muted' },
    'Показаны только изменённые пункты. Красное — было, зелёное подчёркнуто — стало.'),
  h('ol', { class: 'w36-changes__list' }, model.items.map(changeRow)));
  if (model.unchanged > 0) {
    const n = model.unchanged;
    box.appendChild(h('p', { class: 'w36-changes__same small muted', 'data-w36-unchanged': String(n) },
      'Без изменений: ' + n + ' ' + plural(n, 'пункт', 'пункта', 'пунктов')
      + ' — читать их не нужно.'));
  }
  markItems(opts && opts.root, model);
  if (typeof slot.replaceChildren === 'function') slot.replaceChildren(box);
  else { slot.textContent = ''; slot.appendChild(box); }
  // «Вверху блока ТЗ» (заказ K2): слот P1 стоит после списка пунктов, поэтому
  // непустой блок поднимается выше — сразу после вступления и кнопок, до полного
  // перечня пунктов. Пустой слот остаётся на своём месте и ничего не рисует.
  const parent = slot.parentNode;
  if (parent && parent.classList && parent.classList.contains('task-spec')) {
    let anchor = null;
    try {
      anchor = parent.querySelector('.task-spec__open')
        || parent.querySelector('.task-spec__goal')
        || parent.querySelector('.task-spec__criteria');
    } catch { anchor = null; }
    if (anchor && anchor.parentNode === parent) parent.insertBefore(slot, anchor);
  }
  return box;
}

export default {
  W36_SPEC_CSS, CHANGES_TITLE, APPROVE_LABEL, KIND_RU, CHANGE_KINDS,
  changesModel, hasSpecChanges, changeCounts, changeCountLabel, approveLabel, splitDiff,
  fillSpecChanges,
};
