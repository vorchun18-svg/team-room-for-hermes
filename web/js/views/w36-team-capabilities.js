/**
 * w36-team-capabilities.js — K3 волны 36 (Д90): экран «Команда → возможности».
 *
 * ТОЛЬКО ЧТЕНИЕ. По каждому участнику комнаты показывает то, что уже настроено в
 * его профиле Hermes: субагенты включены или выключены, модель, лимит и причину
 * выключения. Своих настроек комната не заводит и ничего не переключает —
 * на экране прямо сказано: «Настраивается в профиле Hermes, здесь только показано».
 *
 * Данные — `GET /api/team/capabilities[?room=<id>]` (контракт K3, сервер P2):
 * `{members:[{profile,label,subagents:{enabled,model,provider,limit,reason}}]}`.
 * Старый сервер маршрута не знает — блока просто нет (ошибка не показывается).
 *
 * Модуль без побочных эффектов при импорте: проверяется node --test на
 * нейтральных фикстурах (cafe / laundry / freight).
 */

import { h } from '../util.js';
import { icon } from '../icons.js';
import { ensureCss } from '../ui.js';

/** Стили K3 — отдельным файлом. */
export const W36_TEAM_CSS = 'css/w36-team.css';

/** Подпись-предупреждение: здесь ничего не настраивается. */
export const CAPABILITIES_NOTE = 'Настраивается в профиле Hermes, здесь только показано.';

function text(value) {
  return String(value === null || value === undefined ? '' : value).trim();
}

/**
 * Нормализовать ответ `/api/team/capabilities`.
 * @param {object|null} data
 * @returns {{profile:string,label:string,enabled:boolean,model:string,provider:string,
 *   limit:number|null,reason:string}[]}
 */
export function capabilitiesModel(data) {
  const members = data && Array.isArray(data.members) ? data.members : [];
  const out = [];
  for (const raw of members) {
    if (!raw || typeof raw !== 'object' || !text(raw.profile)) continue;
    const sub = raw.subagents && typeof raw.subagents === 'object' ? raw.subagents : {};
    const limitRaw = sub.limit;
    const limitNum = limitRaw === null || limitRaw === undefined || limitRaw === ''
      ? null : Number(limitRaw);
    // 1.15.3: готовность навыков (`readiness {ok, missing}`) — старый сервер
    // поля не знает: тогда готовность не показываем и не считаем проблемой.
    const rd = raw.readiness && typeof raw.readiness === 'object' ? raw.readiness : null;
    const missing = rd && Array.isArray(rd.missing)
      ? rd.missing.map((x) => text(x)).filter(Boolean) : [];
    out.push({
      profile: text(raw.profile),
      label: text(raw.label) || text(raw.profile),
      enabled: sub.enabled === true,
      model: text(sub.model),
      provider: text(sub.provider),
      limit: Number.isFinite(limitNum) ? Math.trunc(limitNum) : null,
      reason: text(sub.reason),
      readiness: rd ? {
        ok: rd.ok === true,
        missing,
        message: text(rd.message)
          || (missing.includes('sdlc-review')
            ? 'нет навыка sdlc-review: карточки на проверке будут валиться' : ''),
        how_to_fix: text(rd.how_to_fix),
      } : null,
    });
  }
  // Включённые — выше: это то, что человек чаще всего ищет.
  return out.sort((a, b) => Number(b.enabled) - Number(a.enabled));
}

function limitText(member) {
  if (member.limit === null) return member.enabled ? 'по умолчанию (Hermes)' : '—';
  if (member.limit === 0) return '0 — запуск запрещён';
  return String(member.limit) + ' одновременно';
}

function memberRow(member) {
  const stateChip = h('span', {
    class: 'chip ' + (member.enabled ? 'chip--ok' : 'chip--muted') + ' w36-caps__state',
    'data-enabled': member.enabled ? 'true' : 'false',
  }, icon(member.enabled ? 'check' : 'circle-slash', { size: 10 }),
  h('span', null, member.enabled ? 'субагенты включены' : 'субагенты выключены'));
  const modelLine = h('span', { class: 'w36-caps__fact', 'data-fact': 'model' },
    h('span', { class: 'w36-caps__fact-label' }, 'модель: '),
    h('span', { class: 'mono small', title: member.provider ? 'провайдер: ' + member.provider : null },
      member.model || (member.enabled ? 'не указана' : '—')),
    member.provider ? h('span', { class: 'small muted' }, ' · ' + member.provider) : null);
  const limitLine = h('span', { class: 'w36-caps__fact', 'data-fact': 'limit' },
    h('span', { class: 'w36-caps__fact-label' }, 'лимит: '),
    h('span', { class: 'small' }, limitText(member)));
  const warning = member.readiness && !member.readiness.ok
    ? h('div', {
      class: 'w36-caps__warning small', 'data-readiness': 'fail',
      'data-missing': (member.readiness.missing || []).join(','),
      title: member.readiness.message || 'исполнитель не готов к запуску карточек',
    },
    icon('warning', { size: 11 }),
    h('span', null, member.readiness.message
      || ('нет навыка ' + ((member.readiness.missing || []).join(', ') || '?')
        + ': карточки не запустятся')),
    member.readiness.how_to_fix
      ? h('span', { class: 'w36-caps__fix', 'data-fix': '1' }, member.readiness.how_to_fix)
      : null)
    : null;
  return h('div', {
    class: 'w36-caps__row' + (member.enabled ? ' is-on' : ' is-off')
      + (member.readiness && !member.readiness.ok ? ' is-not-ready' : ''),
    'data-profile': member.profile,
    'data-readiness': member.readiness ? (member.readiness.ok ? 'ok' : 'fail') : '',
  },
  h('div', { class: 'w36-caps__who' },
    h('div', { class: 'w36-caps__name' }, member.label),
    h('div', { class: 'w36-caps__profile mono small muted', title: 'Профиль Hermes' }, member.profile)),
  stateChip,
  h('div', { class: 'w36-caps__facts' }, modelLine, limitLine,
    member.readiness ? h('span', {
      class: 'w36-caps__fact w36-caps__ready',
      'data-fact': 'readiness',
      'data-ok': member.readiness.ok ? 'true' : 'false',
    },
    h('span', { class: 'w36-caps__fact-label' }, 'навыки: '),
    h('span', { class: 'small' }, member.readiness.ok
      ? 'в порядке' : ('не хватает: ' + (member.readiness.missing || []).join(', ')))) : null),
  member.reason
    ? h('div', { class: 'w36-caps__reason small', 'data-reason': '1' },
      icon('info', { size: 11 }), h('span', null, 'причина: ' + member.reason))
    : null,
  warning);
}

/**
 * Собрать блок «Возможности участников» (только чтение, без кнопок).
 * @param {object|null} data ответ `/api/team/capabilities`
 * @returns {HTMLElement|null}
 */
export function capabilitiesBlock(data) {
  const members = capabilitiesModel(data);
  if (!members.length) return null;
  ensureCss(W36_TEAM_CSS);
  const on = members.filter((m) => m.enabled).length;
  return h('section', {
    class: 'card w36-caps', 'data-w36-capabilities': String(members.length),
    'aria-label': 'Возможности участников',
  },
  h('div', { class: 'card__head w36-caps__head' },
    h('div', { class: 'card__title' }, 'Возможности участников'),
    h('span', { class: 'chip chip--muted w36-caps__sum tnum' },
      'субагенты: ' + on + ' из ' + members.length)),
  h('p', { class: 'card__sub small muted w36-caps__note' },
    icon('info', { size: 11 }), h('span', null, CAPABILITIES_NOTE)),
  h('div', { class: 'card__body w36-caps__body' }, members.map(memberRow)));
}

/**
 * Загрузить и нарисовать блок в контейнере вкладки «Команда». Ошибка/старый
 * сервер — контейнер остаётся пустым, экран комнаты не ломается.
 *
 * @param {HTMLElement|null} host
 * @param {{api?:object, roomId?:string}} opts
 * @returns {Promise<HTMLElement|null>}
 */
export async function mountTeamCapabilities(host, opts = {}) {
  if (!host) return null;
  const api = opts.api || null;
  const roomId = text(opts.roomId);
  if (!api || typeof api.get !== 'function') return null;
  const url = '/api/team/capabilities' + (roomId ? '?room=' + encodeURIComponent(roomId) : '');
  try {
    const data = await api.get(url);
    const block = capabilitiesBlock(data);
    if (typeof host.replaceChildren === 'function') {
      if (block) host.replaceChildren(block); else host.replaceChildren();
    } else { host.textContent = ''; if (block) host.appendChild(block); }
    return block;
  } catch {
    if (typeof host.replaceChildren === 'function') host.replaceChildren();
    else host.textContent = '';
    return null;
  }
}

export default {
  W36_TEAM_CSS, CAPABILITIES_NOTE, capabilitiesModel, capabilitiesBlock, mountTeamCapabilities,
};
