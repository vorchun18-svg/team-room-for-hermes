/**
 * message-point.js — ОДНО поле «Сообщение по задаче» и метка «к этому пункту»
 * (волна 36, пакет P1; контракт K4).
 *
 * Что здесь и почему отдельным модулем
 * ------------------------------------
 * 1. На странице задачи есть ровно одно поле для слов человеку — внизу страницы.
 *    Замечание к ТЗ и плану, замечание к своду и «написать руководителю» больше
 *    не отдельные поля: всё уходит ОДНИМ сообщением по всей задаче
 *    (`POST /api/requests/<rid>/messages`).
 * 2. Необязательная метка «к этому пункту» ставится кнопкой ВНУТРИ блока
 *    (ТЗ, свод, план) и живёт здесь, в памяти страницы. Поле сообщения читает
 *    её при отправке: `anchor: {kind: "spec"|"svod"|"plan", ref, label}`.
 * 3. Кнопка «к этому пункту» никогда не открывает отдельное окно: она только
 *    запоминает метку и переводит курсор в единственное поле сообщения.
 *
 * Сети модуль не знает, DOM строит через общий `h()`.
 */

import { h } from '../util.js';

/** Подпись единственного поля — один источник для поля, подсказок и тестов. */
export const MESSAGE_LABEL = 'Сообщение по задаче';
/** Зачем поле и куда уйдёт текст — видимая подпись под полем. */
export const MESSAGE_HINT = 'Сообщение уйдёт руководителю комнаты по всей задаче. '
  + 'Он сам решит, какие части затронуты — ТЗ, свод, отдельный пункт или всё.';
/** Текст кнопки-метки внутри пункта. */
export const POINT_LABEL = 'к этому пункту';
/** Допустимые виды метки по контракту K4. */
export const ANCHOR_KINDS = ['spec', 'svod', 'plan'];

function tidy(value, max) {
  const text = String(value === null || value === undefined ? '' : value).replace(/\s+/g, ' ').trim();
  return text.length > max ? text.slice(0, max - 1).trimEnd() + '…' : text;
}

/**
 * Привести метку к контракту K4 или вернуть null.
 * Невалидную метку на сервер не отправляем: сервер ответит 400.
 * @param {object|null} anchor
 * @returns {{kind:string, ref:string, label:string}|null}
 */
export function normalizeAnchor(anchor) {
  if (!anchor || typeof anchor !== 'object') return null;
  const kind = String(anchor.kind || '').trim().toLowerCase();
  if (!ANCHOR_KINDS.includes(kind)) return null;
  // Старые вызовы картины присылали `id`/`title` — принимаем и их.
  const ref = tidy(anchor.ref !== undefined ? anchor.ref : anchor.id, 200);
  const label = tidy(anchor.label !== undefined ? anchor.label : anchor.title, 200);
  if (!ref || !label) return null;
  return { kind, ref, label };
}

let current = null;
const listeners = new Set();

function emit() {
  for (const fn of Array.from(listeners)) {
    try { fn(current); } catch (err) { console.warn('[сообщение] подписчик', err); }
  }
}

/** Поставить (или снять) метку. Возвращает нормализованную метку. */
export function setAnchor(anchor) {
  const next = normalizeAnchor(anchor);
  if (JSON.stringify(next) === JSON.stringify(current)) return current;
  current = next;
  emit();
  return current;
}

/** Текущая метка или null. */
export function getAnchor() {
  return current;
}

/** Снять метку (после отправки или уходом со страницы). */
export function clearAnchor() {
  return setAnchor(null);
}

/**
 * Подписка на смену метки.
 * @param {Function} fn
 * @returns {Function} отписка
 */
export function subscribeAnchor(fn) {
  if (typeof fn !== 'function') return () => {};
  listeners.add(fn);
  return () => listeners.delete(fn);
}

/** Подпись метки для чипа над полем. */
export function anchorText(anchor) {
  const a = normalizeAnchor(anchor);
  return a ? 'к пункту: ' + a.label : '';
}

/**
 * Найти единственное поле сообщения на странице, прокрутить к нему и поставить
 * курсор. Ищем В МОМЕНТ нажатия: страница перерисовывается по опросу.
 * @param {Document} [doc]
 * @returns {boolean} нашли ли поле
 */
export function focusMessage(doc) {
  const d = doc || globalThis.document;
  if (!d || typeof d.querySelector !== 'function') return false;
  let field = null;
  try { field = d.querySelector('[data-reply-bar] textarea'); } catch { field = null; }
  if (!field) {
    try { field = d.querySelector('#req-reply-text'); } catch { field = null; }
  }
  if (!field) return false;
  try {
    if (typeof field.scrollIntoView === 'function') {
      field.scrollIntoView({ block: 'center', behavior: 'smooth' });
    }
  } catch { /* без плавной прокрутки */ }
  try { field.focus({ preventScroll: true }); } catch {
    try { field.focus(); } catch { /* поле без фокуса, но оно на экране */ }
  }
  return true;
}

/**
 * Кнопка «к этому пункту» внутри блока. Никаких окон: ставит метку и уводит
 * курсор в единственное поле сообщения.
 *
 * @param {{kind:string, ref:string, label:string, title?:string, className?:string}} opts
 * @returns {HTMLElement|null}
 */
export function pointButton(opts = {}) {
  const anchor = normalizeAnchor({
    kind: opts.kind, ref: opts.ref, label: opts.label,
  });
  if (!anchor) return null;
  const title = opts.title
    || 'Метка «к этому пункту»: сообщение по задаче уйдёт руководителю с пометкой об этом пункте';
  const btn = h('button', {
    type: 'button',
    class: 'btn btn--link btn--sm message-point' + (opts.className ? ' ' + opts.className : ''),
    'data-action': 'point-anchor',
    'data-anchor-kind': anchor.kind,
    'data-anchor-ref': anchor.ref,
    'data-anchor-label': anchor.label,
    title,
    'aria-label': POINT_LABEL + ': ' + anchor.label,
  }, POINT_LABEL);
  btn.addEventListener('click', (ev) => {
    if (ev && typeof ev.preventDefault === 'function') ev.preventDefault();
    setAnchor(anchor);
    focusMessage();
  });
  return btn;
}

export default {
  MESSAGE_LABEL, MESSAGE_HINT, POINT_LABEL, ANCHOR_KINDS,
  normalizeAnchor, setAnchor, getAnchor, clearAnchor, subscribeAnchor,
  anchorText, focusMessage, pointButton,
};
