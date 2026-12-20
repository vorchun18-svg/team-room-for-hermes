/**
 * views/decision-trust.js — шкала доверия руководителю в «Настройках комнаты» (1.17.0).
 *
 * Пять уровней: 0 «Всё решаю я» … 4 «Всё, кроме необратимого». Необратимое
 * (critical) всегда остаётся у владельца — это пол безопасности.
 * Числа «что попадёт к вам / что решит руководитель» приходят с сервера
 * (`GET /api/rooms/{id}/decision-trust`), клиент их не пересчитывает.
 *
 *   mountTrustPanel(host, { api, toast, store, navigate }, roomId, { onChange })
 */
import { h } from '../util.js';
import { icon } from '../icons.js';
import { ensureCss } from '../ui.js';

export const TRUST_LEVELS = [
  { level: 0, label: 'Всё решаю я',
    hint: 'Руководитель только предлагает — любой пункт ждёт вашего решения.' },
  { level: 1, label: 'Простое решает руководитель',
    hint: 'Рутина (слияния, проверки, карточки, переименования) решается сама; среднее, важное и необратимое — у вас.' },
  { level: 2, label: 'Простое и среднее',
    hint: 'Рутина и обратимые выборы решаются сами; важное и необратимое — у вас.' },
  { level: 3, label: 'Всё, кроме важного и необратимого',
    hint: 'Всё обратимое решается само; важное (цели, деньги, внешние контакты) и необратимое — у вас.' },
  { level: 4, label: 'Всё, кроме необратимого',
    hint: 'Руководитель решает и важное; необратимое (удаление, оплата, секреты, письма людям, публикация) — всегда у вас.' },
];

export const CRITERIA_RU = [
  { level: 'routine', label: 'простое',
    hint: 'Техническое и обратимое: слияния/PR и проверка CI, нарезка и создание карточек, запуск проверок и тестов, порядок шагов, переименования, пуш в приватный репозиторий после проверки секретов, выбор при готовой рекомендации.' },
  { level: 'medium', label: 'среднее',
    hint: 'Обратимые продуктовые и архитектурные выборы, правки ТЗ без смены цели, выбор между вариантами без рекомендации.' },
  { level: 'important', label: 'важное',
    hint: 'Бизнес-цели и объём работ, смена направления, траты денег и лимитов, внешние контакты и рассылки, юридическое и налоговое.' },
  { level: 'critical', label: 'необратимое',
    hint: 'Удаление данных/файлов/worktree/веток, force-push, публикация наружу, секреты и доступы, оплата, письма и сообщения людям, изменение профилей и конфигов Hermes. Всегда у владельца.' },
];

export function trustLevelOf(value) {
  const n = Number(value);
  return Number.isInteger(n) && n >= 0 && n <= 4 ? n : 2;
}

export function trustPatchBody(level) {
  return { decision_trust: trustLevelOf(level) };
}

export function trustPreviewRow(preview, level) {
  const p = preview && typeof preview === 'object' ? preview : {};
  const rows = Array.isArray(p.levels) ? p.levels : [];
  const lvl = trustLevelOf(level);
  return rows.find((r) => r && Number(r.level) === lvl) || null;
}

export function trustPreviewText(row) {
  const r = row && typeof row === 'object' ? row : {};
  return 'Решит руководитель: ' + Number(r.leader || 0)
    + ' · ждёт решения руководителя: ' + Number(r.queue || 0)
    + ' · останется вам: ' + Number(r.owner || 0);
}

function samplesNode(row) {
  const r = row && typeof row === 'object' ? row : {};
  const owner = Array.isArray(r.owner_samples) ? r.owner_samples.filter(Boolean) : [];
  const leader = Array.isArray(r.leader_samples) ? r.leader_samples.filter(Boolean) : [];
  if (!owner.length && !leader.length) return null;
  const box = h('div', { class: 'trust-scale__samples' });
  if (leader.length) {
    box.appendChild(h('div', { class: 'trust-scale__sample trust-scale__sample--leader' },
      'Решит руководитель, например: ' + leader.join('; ')));
  }
  if (owner.length) {
    box.appendChild(h('div', { class: 'trust-scale__sample trust-scale__sample--owner' },
      'Останется вам, например: ' + owner.join('; ')));
  }
  return box;
}

export function mountTrustPanel(host, ctx, roomId, opts = {}) {
  if (!host) return Promise.resolve(null);
  ensureCss('css/w38.css');
  const api = ctx && ctx.api ? ctx.api : null;
  const toast = ctx && typeof ctx.toast === 'function' ? ctx.toast : () => {};
  const onChange = typeof opts.onChange === 'function' ? opts.onChange : () => {};
  let state = { level: trustLevelOf(opts.level), data: null };
  host.replaceChildren();
  host.appendChild(h('div', { class: 'roomdlg__hint' }, 'Загружаю шкалу доверия…'));

  async function load() {
    if (!api || typeof api.get !== 'function') return;
    try {
      const data = await api.get('/api/rooms/' + encodeURIComponent(roomId) + '/decision-trust');
      state.data = data || null;
      state.level = trustLevelOf((data && data.level) !== undefined ? data.level : state.level);
      onChange(state.level);
      render();
    } catch (err) {
      host.replaceChildren();
      host.appendChild(h('div', { class: 'roomdlg__hint' },
        (err && err.message) || 'Не удалось загрузить шкалу доверия — попробуйте ещё раз'));
    }
  }

  function render() {
    const data = state.data || {};
    const preview = data.preview || {};
    const wrap = h('div', { class: 'trust-scale', 'data-trust-scale': '1' });
    wrap.appendChild(h('p', { class: 'roomdlg__hint' },
      'Сколько решений руководитель принимает сам, от вашего имени. '
      + 'Необратимое (удаление, оплата, секреты, письма людям, публикация, конфиги Hermes) '
      + 'всегда остаётся у вас — на любом уровне.'));
    const list = h('div', { class: 'trust-scale__levels', role: 'radiogroup',
      'aria-label': 'Шкала доверия руководителю' });
    for (const item of TRUST_LEVELS) {
      const input = h('input', {
        type: 'radio', name: 'decision-trust-level', id: 'trust-level-' + item.level,
        value: String(item.level), 'data-action': 'trust-level',
        'data-trust-level': String(item.level),
      });
      input.checked = state.level === item.level;
      input.addEventListener('change', () => {
        if (!input.checked) return;
        state.level = item.level;
        onChange(state.level);
        render();
      });
      const row = trustPreviewRow(preview, item.level);
      const previewLine = row ? trustPreviewText(row) : '';
      const label = h('label', {
        class: 'trust-scale__level' + (state.level === item.level ? ' is-selected' : ''),
        for: input.id, 'data-trust-option': String(item.level),
      },
      input,
      h('span', { class: 'trust-scale__main' },
        h('span', { class: 'trust-scale__label' }, item.level + ' — ' + item.label),
        h('span', { class: 'trust-scale__hint' }, item.hint),
        previewLine
          ? h('span', { class: 'trust-scale__count', 'data-trust-preview': String(item.level) },
            previewLine)
          : null));
      list.appendChild(label);
    }
    wrap.appendChild(list);
    const selected = trustPreviewRow(preview, state.level);
    if (selected) {
      const now = h('div', { class: 'trust-scale__now', 'data-trust-selected': String(state.level) },
        h('strong', null, 'На открытых пунктах комнаты: ' + trustPreviewText(selected)),
        samplesNode(selected));
      wrap.appendChild(now);
    }
    const criteria = Array.isArray(data.criteria) && data.criteria.length
      ? data.criteria : CRITERIA_RU;
    const crit = h('div', { class: 'trust-scale__criteria', 'data-trust-criteria': '1' },
      h('div', { class: 'trust-scale__criteria-title' }, 'Критерии важности'),
      ...criteria.map((c) => h('div', { class: 'trust-scale__criterion', 'data-criteria-level': c.level },
        h('span', { class: 'w38-imp w38-imp--' + String(c.level || '') }, c.label || c.level),
        h('span', { class: 'trust-scale__criterion-text' }, c.hint || ''))));
    wrap.appendChild(crit);
    if (preview.note) {
      wrap.appendChild(h('p', { class: 'roomdlg__hint small muted' }, preview.note));
    }
    host.replaceChildren(wrap);
  }

  const ready = load();
  return Promise.resolve(ready).then(() => ({
    level: () => state.level,
    refresh: load,
  }));
}

export default { TRUST_LEVELS, CRITERIA_RU, trustLevelOf, trustPatchBody, trustPreviewRow,
  trustPreviewText, mountTrustPanel };
