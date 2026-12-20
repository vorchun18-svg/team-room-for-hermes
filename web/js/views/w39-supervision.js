/**
 * w39-supervision.js — блок «Надзор руководителя» (1.16.0).
 *
 * Показывает в задаче: бейдж «надзор работает / надзор выключен», что заметил
 * надзор (остановившиеся карточки и класс причины), что сделал (перезапуск,
 * reclaim, копирование навыка, переназначение, пауза, пинок, карточка
 * руководителю), результат и что ждёт. Служебное, закрытое надзором, лежит
 * отдельной свёрнутой строкой с кнопкой «Вернуть» — в «Вопросы и одобрения»
 * оно не попадает.
 *
 * Чистые функции (`supervisionModel`, `supervisionRestoreBody`) проверяются
 * node-тестами без браузера.
 */

import { h } from '../util.js';
import { icon } from '../icons.js';
import { ensureCss } from '../ui.js';

const enc = (s) => encodeURIComponent(String(s == null ? '' : s));

/** Тело кнопки «Вернуть» у пункта, закрытого надзором. */
export function supervisionRestoreBody(entry) {
  const e = entry && typeof entry === 'object' ? entry : {};
  const kind = String(e.kind || '').trim();
  const id = String(e.id || e.card_id || '').trim();
  if (!kind || !id) return null;
  return { action: 'supervision_restore', kind, id };
}

/** Нормализованная модель блока надзора из `detail.supervision`. */
export function supervisionModel(detail) {
  const d = detail && typeof detail === 'object' ? detail : {};
  const raw = d.supervision && typeof d.supervision === 'object' ? d.supervision : null;
  if (!raw) {
    return { present: false, enabled: false, active: false, badge: 'надзор выключен',
      tone: 'muted', text: '', items: [], closed: [], summary: null, selfHeal: false };
  }
  const active = raw.active === true && raw.enabled !== false;
  const badge = String(raw.badge || (active ? 'надзор работает' : 'надзор выключен'));
  const items = (Array.isArray(raw.items) ? raw.items : []).filter((x) => x && typeof x === 'object')
    .map((x) => ({
      card_id: String(x.card_id || ''),
      title: String(x.title || ''),
      assignee: String(x.assignee || ''),
      kind: String(x.kind || ''),
      cause: String(x.cause || 'unknown'),
      cause_label: String(x.cause_label || ''),
      reason: String(x.reason || ''),
      action: String(x.action || 'none'),
      action_label: String(x.action_label || ''),
      result: String(x.result || ''),
      waiting: String(x.waiting || ''),
      attempts: Number(x.attempts || 0) || 0,
      card: String(x.card || ''),
      at: Number(x.at || 0) || 0,
    }));
  const closed = (Array.isArray(raw.closed) ? raw.closed : []).filter((x) => x && typeof x === 'object')
    .map((x) => ({
      key: String(x.key || ''),
      kind: String(x.kind || 'card'),
      id: String(x.id || x.card_id || ''),
      text: String(x.text || ''),
      reason: String(x.reason || ''),
      label: String(x.label || 'закрыто надзором'),
      actions: Array.isArray(x.actions) ? x.actions : [],
    }));
  const sum = raw.summary && typeof raw.summary === 'object' ? raw.summary : {};
  const summary = {
    noticed: Number(sum.noticed || 0) || 0,
    did: Number(sum.did || 0) || 0,
    result: String(sum.result || ''),
    waiting: String(sum.waiting || ''),
  };
  return {
    present: true,
    enabled: raw.enabled !== false,
    active,
    badge,
    tone: active ? 'ok' : 'muted',
    text: String(raw.text || ''),
    selfHeal: raw.self_heal !== false,
    items,
    closed,
    summary,
  };
}

/** Строка наблюдения: что заметил, что сделал, результат, что ждёт. */
function itemRow(item) {
  const lines = [];
  if (item.reason) {
    lines.push(h('div', { class: 'w39-sup__reason' }, 'Причина: ' + item.reason));
  }
  const facts = [];
  if (item.action_label) facts.push('Что сделал: ' + item.action_label + (item.result ? ' — ' + item.result : ''));
  else if (item.result) facts.push('Что сделал: ' + item.result);
  if (item.waiting) facts.push('Что ждёт: ' + item.waiting);
  if (facts.length) lines.push(h('div', { class: 'w39-sup__did' }, facts.join(' · ')));
  return h('li', { class: 'w39-sup__item', 'data-sup-item': item.card_id || item.cause || '' },
    h('div', { class: 'w39-sup__item-head' },
      h('span', { class: 'w39-sup__item-title' }, item.title || item.card_id || 'Карточка'),
      item.cause_label ? h('span', { class: 'w39-sup__cause' }, item.cause_label) : null,
      item.assignee ? h('span', { class: 'w39-sup__assignee' }, item.assignee) : null),
    ...lines);
}

/**
 * Собрать блок «Надзор руководителя». Возвращает элемент или null, если данных
 * надзора нет вовсе (старый сервер).
 */
export function buildSupervisionBlock(detail, deps = {}) {
  const d = detail && typeof detail === 'object' ? detail : {};
  const o = deps || {};
  ensureCss('css/w39-supervision.css');
  const model = supervisionModel(d);
  if (!model.present) return null;
  const rid = String(o.requestId || d.id || '');
  const api = o.api || null;
  const toast = typeof o.toast === 'function' ? o.toast : () => {};
  const refresh = typeof o.refresh === 'function' ? o.refresh : () => Promise.resolve();

  async function restore(entry, btn) {
    const body = supervisionRestoreBody(entry);
    if (!body || !api || typeof api.post !== 'function') return;
    if (btn) btn.disabled = true;
    try {
      await api.post('/api/requests/' + enc(rid) + '/actions', body);
      toast('Пункт возвращён — надзор больше его не закрывает', 'ok');
      await refresh({ force: true, quiet: true });
    } catch (err) {
      toast((err && err.message) || 'Не удалось вернуть пункт', 'danger');
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  const body = h('div', { class: 'w39-sup', 'data-supervision': model.active ? 'on' : 'off' });
  body.appendChild(h('div', { class: 'w39-sup__head' },
    h('span', { class: 'w39-sup__badge w39-sup__badge--' + model.tone, 'data-sup-badge': '1' },
      model.badge),
    model.selfHeal ? h('span', { class: 'w39-sup__hint' }, 'самолечение причин включено') : null));
  if (model.text) body.appendChild(h('div', { class: 'w39-sup__text' }, model.text));

  if (model.active) {
    const s = model.summary || {};
    const parts = [];
    if (s.noticed) parts.push('заметил: ' + s.noticed);
    if (s.did) parts.push('сделал: ' + s.did);
    body.appendChild(h('div', { class: 'w39-sup__summary', 'data-sup-summary': '1' },
      parts.length ? parts.join(' · ') : 'замечаний нет — всё идёт своим чередом'));
    if (s.result) body.appendChild(h('div', { class: 'w39-sup__line' }, 'Результат: ' + s.result));
    if (s.waiting) body.appendChild(h('div', { class: 'w39-sup__line' }, 'Что ждёт: ' + s.waiting));
    if (model.items.length) {
      const list = h('ul', { class: 'w39-sup__list' });
      for (const item of model.items) list.appendChild(itemRow(item));
      body.appendChild(list);
    } else if (!s.noticed) {
      body.appendChild(h('div', { class: 'w39-sup__empty' },
        'Наблюдает за подчинёнными: исполнители, критик, итоговая сверка. Остановок нет.'));
    }
  }

  if (model.closed.length) {
    const closed = h('div', { class: 'w39-sup__closed', 'data-sup-closed': '1' },
      h('div', { class: 'w39-sup__closed-title' }, 'Закрыто надзором: ' + model.closed.length));
    for (const entry of model.closed) {
      const btn = h('button', {
        class: 'btn btn--ghost btn--sm w39-sup__restore', type: 'button',
        'data-action': 'supervision_restore', 'data-sup-restore': entry.id,
        'data-kind': entry.kind,
      }, icon('history', { size: 12 }), 'Вернуть');
      btn.addEventListener('click', () => restore(entry, btn));
      closed.appendChild(h('div', { class: 'w39-sup__closed-row' },
        h('span', { class: 'w39-sup__closed-label' },
          (entry.label || 'закрыто надзором') + (entry.text ? ': ' + entry.text : '')),
        btn));
    }
    body.appendChild(closed);
  }
  return body;
}

export default { supervisionModel, supervisionRestoreBody, buildSupervisionBlock };
