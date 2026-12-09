/**
 * quick-capture.js — прежняя нижняя полоса «Быстрая запись» (W26, D9).
 *
 * Волна 36 (P1, Д89): полоса «Надиктовать» и копилка записей «Входящие» убраны
 * из интерфейса ПОЛНОСТЬЮ. Внутри задачи слова человеку идут в единственное
 * поле «Сообщение по задаче»; на экране комнаты вне задачи ввод — «Новая
 * задача». Складировать текст «на потом» больше негде и не нужно.
 *
 * Файл оставлен ради старых вызовов и тестов: `installQuickCapture` теперь
 * собирает НЕВИДИМУЮ пустую полосу и ничего не отправляет. Серверные маршруты
 * `/api/rooms/<id>/inbox` и данные `inbox.json` не удалены (совместимость).
 *
 * Публично: installQuickCapture, captureBadge, captureCount, markDictated
 */

import { h } from './util.js';

/** Последнее известное число записей — всегда 0: копилки в интерфейсе нет. */
export function captureCount() {
  return 0;
}

/** Бейдж вкладки — всегда скрытый узел (вкладки «Входящие» больше нет). */
export function captureBadge(roomId) {
  return h('span', {
    class: 'tab__count count-pill hidden',
    'data-capture-badge': 'true',
    'data-room': String(roomId || ''),
    hidden: true,
  });
}

/** Совместимость: пометка «источник — диктовка» больше никуда не идёт. */
export function markDictated(state) {
  if (state && typeof state === 'object') state.dictated = true;
  return state;
}

/**
 * Совместимая пустышка полосы: не видна, ничего не отправляет.
 * @returns {{sync:Function, destroy:Function, submit:Function, focus:Function,
 *            state:object, bar:HTMLElement, field:HTMLElement}}
 */
export function installQuickCapture() {
  const field = h('textarea', { class: 'hidden', hidden: true, 'aria-hidden': 'true' });
  const bar = h('div', { class: 'capture hidden', hidden: true, 'aria-hidden': 'true', 'data-capture': '' },
    field);
  const state = { roomId: '', dictated: false, busy: false, error: '' };
  return {
    sync() {},
    destroy() { if (bar.parentNode) bar.parentNode.removeChild(bar); },
    submit: async () => false,
    focus() {},
    state,
    bar,
    field,
  };
}

export default installQuickCapture;
