/**
 * svod-discuss.js — прежнее поле «замечание к своду» (волна 33, пакет C2).
 *
 * Волна 36 (P1, Д89): отдельного поля у свода больше НЕТ. Слова человеку —
 * ОДНО поле «Сообщение по задаче» внизу страницы; всё уходит руководителю по
 * всей задаче (`POST /api/requests/<rid>/messages`). Прежнее отдельное действие
 * свода интерфейс больше не вызывает (на сервере оно остаётся для совместимости).
 *
 * Файл оставлен ради старых вызовов и тестов: `createDiscuss` теперь возвращает
 * только строку-подсказку с кнопкой «к этому пункту» (метка K4), без поля,
 * без отправки и без отдельного окна.
 *
 * Публично: createDiscuss, DISCUSS_CSS
 */

import { h } from '../util.js';
import { ensureCss } from '../ui.js';
import { pointButton, focusMessage, getAnchor } from './message-point.js';

export const DISCUSS_CSS = 'css/svod-picture.css';
try { ensureCss(DISCUSS_CSS); } catch { /* страница без CSS — не беда */ }

/**
 * Строка «где слова по своду» + метка «к этому пункту». Поля ввода здесь нет.
 * @param {{ctx?: object, rid?: string, detail?: object}} opts
 * @returns {{element: HTMLElement, update: Function, setAnchor: Function,
 *            focus: Function, getAnchor: Function}}
 */
export function createDiscuss(opts = {}) {
  const o = opts || {};
  const rid = String(o.rid || '');
  const point = pointButton({ kind: 'svod', ref: 'svod', label: 'Свод целиком' });
  const element = h('div', { class: 'svod-disc svod-disc--point', 'data-svod-discuss': rid },
    h('p', { class: 'svod-disc__hint small muted' },
      'Слова по своду — в поле «Сообщение по задаче» внизу страницы: оно уходит руководителю '
      + 'по всей задаче; отдельного замечания к своду больше нет.'),
    point || null);
  return {
    element,
    getAnchor: () => getAnchor(),
    setAnchor: () => {},
    focus: () => { focusMessage(); },
    update: () => {},
  };
}

export default { createDiscuss, DISCUSS_CSS };
