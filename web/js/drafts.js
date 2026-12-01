/**
 * drafts.js — черновики полей в браузере: «ничего не теряется» (дефект 52).
 *
 * Зачем: человек печатает ответ в задаче, окно перезагружается (обновление
 * Hermes, сбой страницы) — и набранное исчезает. Теперь текст поля живёт в
 * localStorage и после перезагрузки предлагается кнопкой «Продолжить»; «Убрать»
 * убирает черновик навсегда.
 *
 * Что считается черновиком: текст в `textarea` и `input` (text/search/url/email),
 * у которых есть устойчивый ключ — `data-draft-key`, `id`, `name` или `aria-label`.
 * Пароли, файлы, скрытые поля и поля панели диктовки не сохраняются.
 *
 * Границы: модуль не знает про API; ключ включает адрес страницы, поэтому
 * черновик возвращается на том же месте. Живёт 72 часа, не больше 40 записей.
 *
 * Публично: DRAFTS_KEY, DRAFT_TTL_MS, fieldKey, draftId, readDrafts,
 *           writeDrafts, saveDraft, dropDraft, listFor, installDrafts
 */

import { h } from './util.js';

export const DRAFTS_KEY = 'teamroom.drafts.v1';
export const DRAFT_TTL_MS = 72 * 60 * 60 * 1000;
export const DRAFT_MAX = 40;
export const DRAFT_FIELD_MAX = 4000;
export const DRAFT_LABEL_MAX = 60;
const SAVE_DEBOUNCE_MS = 400;
const CHECK_DEBOUNCE_MS = 250;

const SKIP_TYPES = new Set(['password', 'file', 'hidden', 'checkbox', 'radio',
                           'submit', 'button', 'reset', 'image', 'color', 'range']);
const KEY_RE = /^[^|]{1,120}$/;

/** Устойчивый ключ поля ('' — поле не запоминаем). */
export function fieldKey(el) {
  if (!el || typeof el.getAttribute !== 'function') return '';
  if (String(el.getAttribute('data-draft') || '') === 'off') return '';
  if (el.readOnly || el.disabled) return '';
  const tag = String(el.tagName || '').toLowerCase();
  const type = String(el.getAttribute('type') || (tag === 'input' ? 'text' : '')).toLowerCase();
  if (tag === 'input' && SKIP_TYPES.has(type)) return '';
  if (tag !== 'textarea' && tag !== 'input') return '';
  if (typeof el.closest === 'function' && el.closest('.mic-panel')) return '';
  const raw = String(el.getAttribute('data-draft-key') || el.id || el.name
    || el.getAttribute('aria-label') || '').trim();
  if (!raw || !KEY_RE.test(raw)) return '';
  return raw.slice(0, 100);
}

/** Подпись поля для строки «продолжить?» — короткая и понятная. */
export function fieldLabel(el) {
  if (!el || typeof el.getAttribute !== 'function') return '';
  const raw = String(el.getAttribute('data-draft-key') || el.getAttribute('placeholder')
    || el.getAttribute('aria-label') || '').trim();
  return raw.slice(0, DRAFT_LABEL_MAX);
}

/** Идентификатор черновика: адрес страницы + ключ поля. */
export function draftId(hash, key) {
  const where = String(hash || '').trim().slice(0, 400);
  return where + '|' + String(key || '').trim().slice(0, 100);
}

function cleanValue(value) {
  const text = String(value === null || value === undefined ? '' : value);
  return text.slice(0, DRAFT_FIELD_MAX);
}

/** Все черновики (свежие первыми), битые и просроченные выброшены. */
export function readDrafts(storage, now = Date.now()) {
  if (!storage) return [];
  let data = null;
  try { data = JSON.parse(String(storage.getItem(DRAFTS_KEY) || '[]')); } catch { return []; }
  if (!Array.isArray(data)) return [];
  const out = [];
  for (const item of data) {
    if (!item || typeof item !== 'object') continue;
    const id = String(item.id || '');
    const value = cleanValue(item.value);
    if (!id || !value.trim()) continue;
    const at = Number(item.at) || 0;
    if (at && now - at > DRAFT_TTL_MS) continue;
    out.push({ id, hash: String(item.hash || ''), sel: String(item.sel || ''),
               label: String(item.label || '').slice(0, DRAFT_LABEL_MAX),
               value, at });
  }
  out.sort((a, b) => b.at - a.at);
  return out.slice(0, DRAFT_MAX);
}

/** Записать весь список (ошибка хранилища не ломает страницу). */
export function writeDrafts(storage, items) {
  if (!storage) return false;
  try {
    storage.setItem(DRAFTS_KEY, JSON.stringify((items || []).slice(0, DRAFT_MAX)));
    return true;
  } catch { return false; }
}

/**
 * Сохранить (или убрать) черновик поля. Пустой текст = черновика нет.
 * @returns {Array} новый список
 */
export function saveDraft(storage, { hash = '', sel = '', label = '', value = '' } = {}, now = Date.now()) {
  const key = String(sel || '').trim();
  if (!key) return readDrafts(storage, now);
  const id = draftId(hash, key);
  const items = readDrafts(storage, now).filter((item) => item.id !== id);
  const text = cleanValue(value);
  if (!text.trim()) { writeDrafts(storage, items); return items; }
  items.unshift({ id, hash: String(hash || ''), sel: key, label: String(label || '').slice(0, DRAFT_LABEL_MAX),
                  value: text, at: now });
  const kept = items.slice(0, DRAFT_MAX);
  writeDrafts(storage, kept);
  return kept;
}

/** Убрать черновик по идентификатору. */
export function dropDraft(storage, id, now = Date.now()) {
  const items = readDrafts(storage, now).filter((item) => item.id !== String(id || ''));
  writeDrafts(storage, items);
  return items;
}

/** Черновики этого места (страницы), свежие первыми. */
export function listFor(storage, hash, now = Date.now()) {
  const where = String(hash || '').trim();
  return readDrafts(storage, now).filter((item) => item.hash === where);
}

/* ─────────────────────────────────────────────────────── живая установка */

function safeStorage(win) {
  try {
    const store = win && win.localStorage;
    if (!store) return null;
    const probe = DRAFTS_KEY + '.probe';
    store.setItem(probe, '1');
    store.removeItem(probe);
    return store;
  } catch { return null; }
}

/** Поле по селектору черновика: сначала data-draft-key, потом id/name. */
function findField(doc, sel) {
  if (!doc || !sel) return null;
  try {
    const first = doc.querySelector('[data-draft-key="' + String(sel).replace(/["\\]/g, '\\$&') + '"]');
    if (first) return first;
  } catch { /* селектор мог не сработать */ }
  try {
    return doc.getElementById ? doc.getElementById(sel) : null;
  } catch { return null; }
}

/**
 * Подключить черновики к странице.
 * @param {{doc?:Document, win?:Window, storage?:Storage, hashOf?:Function,
 *          toast?:Function, now?:Function}} [env]
 * @returns {{disconnect: Function, check: Function, saveNow: Function, bar: Function}}
 */
export function installDrafts(env = {}) {
  const win = env.win || (typeof window !== 'undefined' ? window : null);
  const doc = env.doc || (typeof document !== 'undefined' ? document : null);
  const storage = env.storage !== undefined ? env.storage : safeStorage(win);
  const now = typeof env.now === 'function' ? env.now : () => Date.now();
  const hashOf = typeof env.hashOf === 'function' ? env.hashOf
    : () => String((win && win.location && win.location.hash) || '');

  const listeners = [];
  const timers = new Map();
  let bar = null;
  let barHost = null;
  let checkTimer = null;
  let offered = null;           // [{id, sel, label, value}]

  function bind(target, name, fn, opts) {
    try { target && target.addEventListener && target.addEventListener(name, fn, opts); } catch { /* нет цели */ }
    listeners.push([target, name, fn, opts]);
  }

  function scheduleSave(el) {
    const key = fieldKey(el);
    if (!key) return;
    const handle = timers.get(key);
    if (handle) clearTimeout(handle);
    timers.set(key, setTimeout(() => {
      timers.delete(key);
      if (el.isConnected === false) return;          // поле ушло со страницы
      saveDraft(storage, {
        hash: hashOf(), sel: key, label: fieldLabel(el), value: String(el.value || ''),
      }, now());
    }, SAVE_DEBOUNCE_MS));
  }

  function onInput(ev) {
    const el = ev && ev.target;
    if (!el) return;
    scheduleSave(el);
  }

  /** Отправка формы: черновик её полей больше не нужен. */
  function onSubmit(ev) {
    const form = ev && ev.target;
    if (!form || typeof form.querySelectorAll !== 'function') return;
    const hash = hashOf();
    for (const el of Array.from(form.querySelectorAll('textarea, input'))) {
      const key = fieldKey(el);
      if (key) dropDraft(storage, draftId(hash, key), now());
    }
    hideBar();
  }

  /** Заполнить поле черновиком и сказать странице, что значение изменилось. */
  function applyDraft(item) {
    const el = findField(doc, item.sel);
    if (!el) return false;
    if (typeof el.focus === 'function') { try { el.focus(); } catch { /* не критично */ } }
    el.value = item.value;
    try {
      const EventCtor = (win && win.Event) || globalThis.Event;
      if (typeof EventCtor === 'function') el.dispatchEvent(new EventCtor('input', { bubbles: true }));
    } catch { /* старый webview */ }
    dropDraft(storage, item.id, now());
    return true;
  }

  function hideBar() {
    if (bar && bar.parentNode) bar.parentNode.removeChild(bar);
    bar = null;
    offered = null;
  }

  function showBar(items) {
    if (!doc || !doc.body) return;
    offered = items;
    if (bar) hideBar();
    const first = items[0];
    const text = items.length === 1
      ? 'Есть недописанный текст' + (first.label ? ' — ' + first.label : '') + '. Продолжить?'
      : 'Есть недописанные тексты: ' + items.length + '. Продолжить?';
    const yes = h('button', {
      type: 'button', class: 'btn btn--sm btn--primary', 'data-drafts-continue': 'true',
      onclick: () => {
        let restored = 0;
        for (const item of (offered || [])) if (applyDraft(item)) restored += 1;
        hideBar();
        if (!restored && typeof env.toast === 'function') {
          env.toast('Поле уже ушло со страницы — черновик остался до следующего раза.');
        }
      },
    }, 'Продолжить');
    const no = h('button', {
      type: 'button', class: 'btn btn--sm btn--ghost', 'data-drafts-dismiss': 'true',
      onclick: () => {
        for (const item of (offered || [])) dropDraft(storage, item.id, now());
        hideBar();
      },
    }, 'Убрать');
    bar = h('div', { class: 'drafts-bar', role: 'status', 'data-drafts-bar': 'true' },
      h('span', { class: 'drafts-bar__text' }, text), h('span', { class: 'drafts-bar__actions' }, yes, no));
    barHost = doc.body;
    barHost.appendChild(bar);
  }

  /**
   * Предложить «продолжить», если для этого места есть черновик, а поля пусты.
   * Вызывается при старте и после каждой отрисовки маршрута.
   */
  function check() {
    const hash = hashOf();
    const items = listFor(storage, hash, now())
      .filter((item) => {
        const el = findField(doc, item.sel);
        if (!el) return false;                       // поля нет — черновик не теряем
        const current = String(el.value === null || el.value === undefined ? '' : el.value);
        if (current.trim()) {                        // человек уже пишет сам
          if (current === item.value) dropDraft(storage, item.id, now());
          return false;
        }
        return true;
      });
    if (!items.length) { hideBar(); return 0; }
    // Уже предложено то же самое — не перерисовываем строку каждые 250 мс.
    if (offered && bar && offered.length === items.length
      && offered.every((item, index) => item.id === items[index].id)) return items.length;
    showBar(items);
    return items.length;
  }

  function scheduleCheck() {
    if (checkTimer) return;
    checkTimer = setTimeout(() => { checkTimer = null; check(); }, CHECK_DEBOUNCE_MS);
  }

  /** Сохранить всё, что набрано прямо сейчас (уход со страницы). */
  function saveNow() {
    if (!doc || typeof doc.querySelectorAll !== 'function') return 0;
    let saved = 0;
    const hash = hashOf();
    for (const el of Array.from(doc.querySelectorAll('textarea, input'))) {
      const key = fieldKey(el);
      if (!key) continue;
      const value = String(el.value || '');
      if (!value.trim()) continue;
      saveDraft(storage, { hash, sel: key, label: fieldLabel(el), value }, now());
      saved += 1;
    }
    return saved;
  }

  bind(doc, 'input', onInput, true);
  bind(doc, 'change', onInput, true);
  bind(doc, 'submit', onSubmit, true);
  bind(win, 'hashchange', scheduleCheck);
  bind(win, 'pagehide', () => { saveNow(); });
  bind(doc, 'visibilitychange', () => {
    if (doc && String(doc.visibilityState) === 'hidden') saveNow();
  });
  // Страница дорисовывается после маршрута — черновик предлагаем чуть позже.
  scheduleCheck();

  return {
    check,
    saveNow,
    bar: () => bar,
    disconnect() {
      for (const [target, name, fn, opts] of listeners.splice(0)) {
        try { target && target.removeEventListener && target.removeEventListener(name, fn, opts); } catch { /* уже снят */ }
      }
      for (const handle of timers.values()) clearTimeout(handle);
      timers.clear();
      if (checkTimer) { clearTimeout(checkTimer); checkTimer = null; }
      hideBar();
    },
  };
}

export default {
  DRAFTS_KEY, DRAFT_TTL_MS, fieldKey, fieldLabel, draftId, readDrafts, writeDrafts,
  saveDraft, dropDraft, listFor, installDrafts,
};
