/**
 * root-pause.js — кнопка «Пауза / Пуск» у задачи и статус «Пауза» в шапке (1.18.0, часть B).
 *
 * Одна кнопка: «Пауза» останавливает всю работу корня (карточки в работе встают
 * штатно, новые не создаются), «Пуск» возвращает остановленное в очередь.
 * Состояние хранит сервер (`detail.paused`), оно переживает перезапуск сервера.
 */

import { h } from '../util.js';
import { icon } from '../icons.js';

export const PAUSE_ACTION = 'pause_root';
export const START_ACTION = 'start_root';

export function pauseInfo(detail) {
  const d = detail && typeof detail === 'object' ? detail : {};
  const p = d.paused && typeof d.paused === 'object' ? d.paused : {};
  const paused = Boolean(p.paused || d.root_paused);
  return {
    paused,
    at: Number(p.at) || 0,
    reason: String(p.reason || ''),
    stopped: Array.isArray(p.stopped) ? p.stopped : [],
    action: paused ? START_ACTION : PAUSE_ACTION,
    label: paused ? 'Пуск' : 'Пауза',
    text: paused ? 'Пауза' : 'Работа идёт',
  };
}

export function pauseBody(detail) {
  const info = pauseInfo(detail);
  return { action: info.action };
}

/** Бейдж «Пауза» в шапке — только когда корень на паузе. */
export function pauseBadge(detail) {
  const info = pauseInfo(detail);
  if (!info.paused) return null;
  return h('span', {
    class: 'chip chip--warn req__pause-badge', 'data-paused': '1',
    title: 'Задача на паузе: новые карточки не создаются, работа остановлена. Снять — кнопкой «Пуск».',
  }, icon('debug-pause', { size: 11 }), 'Пауза');
}

/**
 * Кнопка «Пауза / Пуск». При нажатии шлёт действие штатным путём и обновляет страницу.
 * @param {object} detail деталь задачи
 * @param {{api:object,rid:string,refresh?:Function,toast?:Function}} deps
 */
export function pauseButton(detail, deps = {}) {
  const o = deps || {};
  const info = pauseInfo(detail);
  if (detail && detail.archived) return null;
  const btn = h('button', {
    type: 'button',
    class: 'btn btn--sm req__pause-btn ' + (info.paused ? 'btn--primary' : 'btn--secondary'),
    'data-action': info.paused ? 'root-start' : 'root-pause',
    'data-paused': info.paused ? '1' : '0',
    title: info.paused
      ? 'Вернуть остановленные карточки в очередь — работа продолжится'
      : 'Пауза всей задачи: карточки в работе встанут с сохранением прогресса, новые не создаются',
  }, icon(info.paused ? 'play' : 'debug-pause', { size: 12 }), info.label);
  btn.addEventListener('click', async () => {
    if (btn.disabled) return;
    btn.disabled = true;
    try {
      const res = await o.api.post('/api/requests/' + encodeURIComponent(String(o.rid || '')) + '/actions',
        pauseBody(detail));
      if (typeof o.toast === 'function') {
        o.toast((res && res.message) || (info.paused ? 'Работа продолжена' : 'Задача на паузе'), 'ok');
      }
      if (typeof o.refresh === 'function') await o.refresh({ force: true });
      if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function') {
        try { window.dispatchEvent(new CustomEvent('teamroom:request-changed', { detail: { id: String(o.rid || '') } })); } catch { /* ignore */ }
      }
    } catch (err) {
      if (typeof o.toast === 'function') {
        o.toast((err && err.message) || 'Не удалось изменить паузу задачи', 'danger');
      }
    } finally {
      btn.disabled = false;
    }
  });
  return btn;
}

export default { PAUSE_ACTION, START_ACTION, pauseInfo, pauseBody, pauseBadge, pauseButton };
