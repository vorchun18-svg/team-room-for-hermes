/**
 * inbox.js — прежний экран «Входящие» комнаты (W26, пакет D9).
 *
 * Волна 36 (P1, Д89): экран убран из интерфейса ПОЛНОСТЬЮ — нет вкладки,
 * ссылки, бейджа и нижней полосы быстрой записи. Старые данные и серверные
 * маршруты (`server/inbox.py`, `routes_inbox.py`, `inbox.json`) не удалены:
 * они нужны тестам и совместимости.
 *
 * Файл оставлен как безопасный адрес: если старый код всё же смонтирует этот
 * модуль, человек увидит экран комнаты, а не «Такой страницы нет».
 */

import { h } from '../util.js';

const enc = (s) => encodeURIComponent(String(s === null || s === undefined ? '' : s));

/** Адрес экрана комнаты: задачи. */
export function roomScreenHash(roomId) {
  const id = String(roomId || '').trim();
  return id ? '#/room/' + enc(id) + '/tasks' : '#/';
}

/**
 * Совместимое монтирование: сразу уводит на экран комнаты.
 * @param {HTMLElement} el
 * @param {{room?:object, route?:object, params?:object, navigate?:Function}} ctx
 */
export async function mount(el, ctx = {}) {
  const roomId = String((ctx.room && ctx.room.id) || (ctx.route && ctx.route.roomId)
    || (ctx.params && ctx.params.roomId) || '');
  const target = roomScreenHash(roomId);
  try {
    if (typeof ctx.navigate === 'function') ctx.navigate(target);
    else if (typeof location !== 'undefined') location.replace(target);
  } catch { /* адрес уже меняется */ }
  const note = h('div', { class: 'view__inner' },
    h('div', { class: 'card' },
      h('p', { class: 'small muted' }, 'Открываю экран комнаты…')));
  if (el && typeof el.appendChild === 'function') el.appendChild(note);
  return { unmount() { if (note.parentNode) note.parentNode.removeChild(note); } };
}

export default { mount, roomScreenHash };
