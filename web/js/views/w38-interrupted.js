/**
 * w38-interrupted.js — баннер «Работа прервалась: N» и кнопка «Продолжить
 * работу» (Д113, контракт K4).
 *
 * Данные: GET /api/rooms/<room>/interrupted →
 *   {count, items:[{root_id,title,cards:[{id,assignee,status,reason,
 *    last_heartbeat_at,pid_dead}],since}]}.
 * Действие: POST /api/requests/<rid>/resume — только по кнопке, ничего не
 * запускается автоматически.
 */

import { h, timeAgo } from '../util.js';
import { icon } from '../icons.js';
import { ensureCss } from '../ui.js';
import { interruptedOf } from './w38-model.js';

const enc = (s) => encodeURIComponent(String(s == null ? '' : s));

/** Прочитать прерванную работу комнаты (тихо: нет ручки — пустой ответ). */
export async function fetchInterrupted(api, roomId) {
  if (!api || typeof api.get !== 'function' || !roomId) return { count: 0, items: [] };
  try {
    const data = await api.get('/api/rooms/' + enc(roomId) + '/interrupted');
    if (data && typeof data === 'object') return data;
  } catch { /* старый сервер/мок без ручки — баннера нет */ }
  return { count: 0, items: [] };
}

export function resumePath(requestId) {
  return '/api/requests/' + enc(requestId) + '/resume';
}

/**
 * Баннер прерванной работы. На странице задачи передавайте `requestId`, чтобы
 * показывать только её карточки (и корень, и подзадачи).
 *
 * @returns {HTMLElement|null}
 */
export function buildInterruptedBanner(opts = {}) {
  const o = opts || {};
  const view = interruptedOf(o.payload, o.requestId || '');
  if (!view.has) return null;
  ensureCss('css/w38.css');
  const api = o.api || null;
  const toast = typeof o.toast === 'function' ? o.toast : () => {};
  const refresh = typeof o.refresh === 'function' ? o.refresh : () => Promise.resolve();

  const count = view.count || view.items.length;
  const list = h('ul', { class: 'w38-interrupted__list' });
  for (const item of view.items) {
    for (const card of (Array.isArray(item.cards) ? item.cards : [])) {
      const who = card.assignee ? ' · исполнитель ' + String(card.assignee) : '';
      const why = card.reason ? ' · ' + String(card.reason) : '';
      list.appendChild(h('li', { class: 'w38-interrupted__item' },
        String(card.id || '') + who + why));
    }
  }

  const box = h('section', {
    class: 'w38-interrupted', role: 'status', 'data-interrupted': String(count),
    'aria-label': 'Работа прервалась',
  });
  box.appendChild(h('div', { class: 'w38-interrupted__head' },
    icon('warning', { size: 15 }),
    h('h2', { class: 'w38-interrupted__title' }, 'Работа прервалась: ' + count)));
  box.appendChild(h('div', { class: 'w38-interrupted__text' },
    'Воркеры не отвечают или компьютер был выключен. Работа сама не запустится — '
    + 'нажмите «Продолжить работу», карточки вернутся в очередь без повтора уже сделанного.'));
  if (view.items.some((it) => Array.isArray(it.cards) && it.cards.length)) box.appendChild(list);

  const targetId = String(o.requestId || (view.items[0] && view.items[0].root_id) || '');
  if (targetId) {
    const btn = h('button', {
      type: 'button', class: 'btn btn--primary btn--sm', 'data-action': 'resume-work',
      title: 'Возобновить прерванные карточки: без дублей сделанного, только по вашей кнопке',
    }, icon('play', { size: 12 }), 'Продолжить работу');
    btn.addEventListener('click', async () => {
      if (btn.disabled) return;
      if (!api || typeof api.post !== 'function') {
        toast('Нет связи с приложением — продолжить нельзя', 'danger');
        return;
      }
      btn.disabled = true;
      try {
        const res = await api.post(resumePath(targetId), {});
        const n = Array.isArray(res && res.resumed) ? res.resumed.length
          : (Number(res && res.resumed !== undefined ? res.resumed : (res && res.count)) || 0);
        const count = n || Number(res && res.count) || 0;
        toast(count ? 'Работа продолжена: карточек в очереди ' + count : 'Работа продолжена', 'ok');
        await refresh({ force: true, quiet: true });
      } catch (err) {
        toast((err && err.message) || 'Не удалось продолжить работу', 'danger');
        btn.disabled = false;
      }
    });
    box.appendChild(h('div', { class: 'w38-need__acts' }, btn));
  }
  return box;
}

/** Короткая строка для списка комнат/доски: «Работа прервалась: N». */
export function interruptedSummaryLine(payload) {
  const p = payload && typeof payload === 'object' ? payload : {};
  const n = Math.max(0, Number(p.count) || (Array.isArray(p.items) ? p.items.length : 0) || 0);
  if (!n) return '';
  return 'Работа прервалась: ' + n;
}

export default { fetchInterrupted, buildInterruptedBanner, interruptedSummaryLine, resumePath };
