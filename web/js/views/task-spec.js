/**
 * task-spec.js — «ТЗ и план» страницы задачи (волна 33, пакет C1; Д66, Д67).
 *
 * Один блок на месте «Плана» волны 32: руководитель в начале составляет ТЗ
 * (цель, результаты, пункты-критерии готовности) и план «кто что»; человек
 * обсуждает и одобряет их одним решением. K1 (`docs/WAVE33-RULES.md`):
 *
 *   GET  /api/requests/<id>/spec → {spec: {state: none|draft|discussing|approved,
 *        version, title, goal, results[], items[{id,text,status,where,updated_at}],
 *        text_md, history[{version,at,reason,added[]}], approved_at,
 *        final_check{state,at,passed,total,items[{id,verdict,where,note}]}}}
 *   POST /api/requests/<id>/actions:
 *        spec_comment {text, attachments?} — одно сообщение руководителю;
 *        spec_approve — то же, что plan_approve (ТЗ и план — одна сущность);
 *        spec_reopen.
 *
 * Что видит человек:
 *   * цель (для простой задачи — одна строка цели, без пунктов);
 *   * результаты;
 *   * пункты-критерии со статусами и отметками итоговой сверки (✓ / ✗ /
 *     частично) и «где лежит»;
 *   * итоговую сверку критика по пунктам;
 *   * историю версий: «добавлено по вашему замечанию…»;
 *   * «Обсудить» — поле + диктовка (общий `dictation-auto`) + вложения (общий
 *     `attach-picker.js`), отправка одним сообщением `spec_comment`.
 *
 * Все возможности плана волны 32 остаются в `task-plan.js`; этот модуль только
 * дополняет блок сверху и снизу. Нет данных (`state: none`) — панели нет:
 * старые задачи выглядят как раньше, без ошибки.
 *
 * Сети модуль не знает: `api` приходит из страницы, тесты подставляют свой.
 */

import { h, timeAgo } from '../util.js';
import { icon } from '../icons.js';
import { ensureCss } from '../ui.js';
import { createAttachPicker } from '../attach-picker.js';
import { specModel } from './task-plan-model.js';

/** Стили панели — отдельным файлом (ensureCss дедуплицирует по href). */
export const SPEC_CSS = 'css/task-spec.css';

/** Подсказки кнопок: что будет после нажатия (правило «без тупиков»). */
export const SPEC_HINTS = {
  approve: 'Согласовать ТЗ и план: работа начнётся по пунктам-критериям, руководитель раздаст её исполнителям.',
  reopen: 'Вернуть ТЗ и план в обсуждение: пункты снова можно править, работа по ним приостанавливается.',
  comment: 'Замечание уходит руководителю одним сообщением. Если оно шире ТЗ, он допишет ТЗ новой версией и скажет об этом.',
};

/**
 * Черновики замечаний по задачам. Переживают пересборку блока при обновлении
 * страницы (опрос раз в 5 с): набранный текст не исчезает, пока его не
 * отправили. Ключ — id задачи, чтобы два блока не путались.
 */
const DRAFTS = new Map();

/* ───────────────────────────────────────────────────────────── помощники */

function txt(value, limit) {
  const s = String(value === null || value === undefined ? '' : value).trim();
  if (!s) return '';
  return limit && s.length > limit ? s.slice(0, limit) + '…' : s;
}

/** Итог сверки одним словом для строки пункта. */
function verdictMetaOf(verdict) {
  const key = String((verdict && verdict.verdict) || '');
  if (key === 'ok') return { key, label: 'сверка: выполнено', tone: 'ok', icon: 'check' };
  if (key === 'no') return { key, label: 'сверка: не выполнено', tone: 'danger', icon: 'close' };
  if (key === 'partial') return { key, label: 'сверка: частично', tone: 'warn', icon: 'circle-outline' };
  return null;
}

/* ─────────────────────────────────────────────────────────────────── вид */

/**
 * Собрать панель «ТЗ и план».
 *
 * @param {object} opts
 * @param {object} opts.detail ответ `GET /api/requests/<id>` (поле `spec`)
 * @param {string} opts.requestId id задачи (адрес API)
 * @param {object} [opts.api] `ctx.api`
 * @param {Function} [opts.toast]
 * @param {Function} [opts.refresh] перечитать страницу
 * @returns {{top:HTMLElement, bottom:HTMLElement, model:Function, reload:Function}|null}
 *   `top` — ТЗ (ставится первым в блоке), `bottom` — обсуждение (в конце);
 *   `null`, если ТЗ нет вовсе (старая задача).
 */
export function buildSpecPanel(opts = {}) {
  const o = opts || {};
  const detail = o.detail && typeof o.detail === 'object' ? o.detail : {};
  const initial = specModel(detail.spec);
  if (!initial.present) return null;

  const api = o.api || null;
  const toast = typeof o.toast === 'function' ? o.toast : () => {};
  const refresh = typeof o.refresh === 'function' ? o.refresh : null;
  const requestId = txt(o.requestId, 40);
  if (!requestId) return null;

  ensureCss(SPEC_CSS);

  const base = '/api/requests/' + encodeURIComponent(requestId);
  let model = initial;
  let loading = !initial.detailed;
  let failText = '';

  const top = h('div', { class: 'task-spec', 'data-spec-state': model.state });
  const bottom = h('div', { class: 'task-spec task-spec--discuss' });

  function paint() {
    top.setAttribute('data-spec-state', model.state);
    top.replaceChildren();
    top.appendChild(h('p', { class: 'task-spec__lead' }, leadText(model)));

    if (model.detailed) {
      top.appendChild(goalBlock(model));
      if (!model.simple && model.results.length) top.appendChild(resultsBlock(model));
      if (!model.simple && model.items.length) top.appendChild(itemsBlock(model));
      // Простая задача — одна строка цели: сверку и историю не показываем,
      // пока их нет по смыслу (нет пунктов и версий).
      if (!model.simple && model.finalCheck.present
        && (model.finalCheck.known || model.finalCheck.items.length)) {
        top.appendChild(checkBlock(model));
      }
      if (model.history.length) top.appendChild(historyBlock(model));
    } else if (loading) {
      top.appendChild(h('div', { class: 'task-spec__load small muted' }, 'Загружаю ТЗ и план…'));
    }
    if (failText) {
      top.appendChild(h('div', { class: 'task-spec__err small', role: 'status' },
        failText + ' Показано краткое: версия ' + model.version
          + (model.total ? ' · пунктов: ' + model.total : '') + '.'));
    }
  }

  /* ── цель, результаты, пункты ───────────────────────────────────────── */

  function goalBlock(m) {
    const box = h('div', { class: 'task-spec__goal' + (m.simple ? ' task-spec__goal--simple' : '') });
    box.appendChild(h('div', { class: 'task-spec__cap' }, 'Цель'));
    box.appendChild(h('p', { class: 'task-spec__goal-text' },
      m.goal || (m.title ? m.title : 'Цель руководитель ещё не прислал.')));
    return box;
  }

  function resultsBlock(m) {
    const box = h('div', { class: 'task-spec__results' });
    box.appendChild(h('div', { class: 'task-spec__cap' }, 'Что должно получиться'));
    box.appendChild(h('ul', { class: 'task-spec__result-list' },
      m.results.map((r) => h('li', { class: 'task-spec__result' }, icon('check', { size: 11 }), ' ' + r))));
    return box;
  }

  function itemsBlock(m) {
    const done = m.items.filter((it) => it.status === 'done').length;
    const box = h('div', { class: 'task-spec__criteria', 'data-spec-items': String(m.items.length) });
    const cap = h('div', { class: 'task-spec__cap-row' },
      h('span', { class: 'task-spec__cap' }, 'Пункты-критерии готовности'));
    if (m.known) {
      cap.appendChild(h('span', {
        class: done >= m.items.length ? 'chip chip--ok' : 'chip chip--muted',
        'data-spec-done': String(done) + '/' + String(m.items.length),
      }, 'выполнено ' + done + ' из ' + m.items.length));
    }
    box.appendChild(cap);
    box.appendChild(h('ol', { class: 'task-spec__item-list' }, m.items.map((it, i) => itemRow(it, i))));
    return box;
  }

  function itemRow(it, i) {
    const row = h('li', {
      class: 'task-spec__item task-spec__item--' + it.status,
      'data-spec-item': it.id, 'data-item-status': it.status,
    });
    const head = h('div', { class: 'task-spec__item-head' },
      h('span', { class: 'task-spec__num', 'aria-hidden': 'true' }, String(i + 1) + '.'),
      h('div', { class: 'task-spec__item-text' }, it.text),
      h('span', {
        class: 'chip chip--' + it.statusTone + ' task-spec__item-status',
        'data-spec-status': it.status,
        title: 'Состояние пункта: ' + it.statusLabel,
      }, it.statusLabel));
    row.appendChild(head);

    const v = verdictMetaOf(it.verdict);
    const meta = h('div', { class: 'task-spec__item-meta small' });
    if (v) {
      meta.appendChild(h('span', {
        class: 'chip chip--' + v.tone + ' task-spec__verdict',
        'data-spec-verdict': v.key,
        title: 'Итоговая сверка критика по этому пункту',
      }, icon(v.icon, { size: 11 }), ' ' + v.label));
    }
    if (it.where || (v && v.key === 'no')) {
      meta.appendChild(h('span', { class: 'task-spec__where' },
        'где лежит: ' + (it.where || 'критик не нашёл результата')));
    }
    if (it.updatedAt) meta.appendChild(h('span', { class: 'task-spec__when' }, '· ' + timeAgo(it.updatedAt)));
    if (meta.childNodes.length) row.appendChild(meta);
    return row;
  }

  /* ── итоговая сверка с ТЗ ───────────────────────────────────────────── */

  function checkBlock(m) {
    const fc = m.finalCheck;
    const box = h('div', { class: 'task-spec__check', 'data-final-check': fc.state });
    const cap = h('div', { class: 'task-spec__cap-row' },
      h('span', { class: 'task-spec__cap' }, 'Итоговая сверка с ТЗ'));
    if (fc.known) {
      cap.appendChild(h('span', { class: 'chip chip--' + fc.tone },
        fc.label + (fc.total ? ' · ' + fc.passed + ' из ' + fc.total : '')));
    }
    box.appendChild(cap);
    if (fc.known && fc.at) {
      box.appendChild(h('div', { class: 'task-spec__check-at small muted' }, 'проверено ' + timeAgo(fc.at)));
    }
    if (fc.items.length) {
      const byId = Object.create(null);
      for (const it of m.items) byId[it.id] = it.text;
      box.appendChild(h('ol', { class: 'task-spec__check-list' }, fc.items.map((v) => {
        const meta = verdictMetaOf({ verdict: v.verdict });
        const row = h('li', { class: 'task-spec__check-row', 'data-check-item': v.id, 'data-verdict': v.verdict });
        row.appendChild(h('span', { class: 'chip chip--' + v.verdictTone + ' task-spec__check-mark' },
          meta ? icon(meta.icon, { size: 11 }) : icon('circle-outline', { size: 11 }), ' ' + v.verdictLabel));
        row.appendChild(h('span', { class: 'task-spec__check-text' }, v.text || byId[v.id] || v.id));
        if (v.where) row.appendChild(h('span', { class: 'task-spec__where small' }, 'где лежит: ' + v.where));
        if (v.note) row.appendChild(h('span', { class: 'task-spec__note small muted' }, v.note));
        return row;
      })));
    }
    return box;
  }

  /* ── история версий — «добавлено по вашему замечанию…» ──────────────── */

  function historyBlock(m) {
    const box = h('div', { class: 'task-spec__history', 'data-spec-history': String(m.history.length) });
    box.appendChild(h('div', { class: 'task-spec__cap' }, 'История версий'));
    const byId = Object.create(null);
    for (const it of m.items) byId[it.id] = it.text;
    const rows = m.history.slice().sort((a, b) => b.version - a.version).slice(0, 6);
    box.appendChild(h('ol', { class: 'task-spec__history-list' }, rows.map((v) => {
      const row = h('li', { class: 'task-spec__history-row', 'data-history-version': String(v.version) });
      row.appendChild(h('span', { class: 'task-spec__history-ver' }, 'Версия ' + v.version));
      if (v.at) row.appendChild(h('span', { class: 'task-spec__when small muted' }, ' · ' + timeAgo(v.at)));
      if (v.reason) {
        row.appendChild(h('span', { class: 'task-spec__history-reason' },
          ' — добавлено по вашему замечанию: «' + v.reason + '»'));
      }
      const added = v.added.map((id) => byId[id]).filter(Boolean);
      if (added.length) {
        row.appendChild(h('div', { class: 'task-spec__history-added small muted' },
          'новые пункты: ' + added.join('; ')));
      }
      return row;
    })));
    return box;
  }

  /* ── «Обсудить ТЗ и план»: поле + диктовка + вложения ───────────────── */

  function discussion() {
    // Неизвестное состояние — без кнопок: отправлять некуда, сервер такого не знает.
    if (!model.known) return;
    bottom.appendChild(h('div', { class: 'task-spec__cap' }, 'Обсудить ТЗ и план'));
    bottom.appendChild(h('p', { class: 'task-spec__discuss-hint small muted' }, SPEC_HINTS.comment));

    const ta = h('textarea', {
      class: 'textarea task-spec__input', rows: 3,
      placeholder: 'Что поправить в ТЗ и плане — текстом или диктовкой…',
      'aria-label': 'Замечание к ТЗ и плану',
    });
    // Набранное не теряется при пересборке блока (опрос страницы раз в 5 с).
    ta.value = DRAFTS.get(requestId) || '';
    ta.addEventListener('input', () => {
      const value = String(ta.value || '');
      if (value) DRAFTS.set(requestId, value);
      else DRAFTS.delete(requestId);
    });
    const picker = createAttachPicker({
      api, toast, prefix: 'spec-attach', title: 'Файл к замечанию по ТЗ',
      label: 'Прикрепить', buttonClass: 'btn btn--ghost btn--sm', rowOnAdd: false,
    });
    const sendBtn = h('button', {
      type: 'button', class: 'btn btn--primary btn--sm task-spec__send',
      'data-action': 'spec-comment-send', title: SPEC_HINTS.comment,
    }, icon('send', { size: 11 }), 'Отправить');
    const errLine = h('div', { class: 'task-spec__send-err small hidden', role: 'alert' });

    const setErr = (text) => {
      errLine.textContent = text || '';
      if (text) errLine.classList.remove('hidden');
      else errLine.classList.add('hidden');
    };

    async function submit() {
      const text = String(ta.value || '').trim();
      const files = picker.goodPaths();
      if (!text && !files.length) {
        setErr('Напишите замечание или приложите файл — пустое сообщение отправить нельзя.');
        try { ta.focus({ preventScroll: true }); } catch { /* старый браузер */ }
        toast('Напишите замечание — пустое сообщение отправить нельзя', 'warn');
        return;
      }
      const blocked = picker.blocked();
      if (blocked) {
        setErr('Файл «' + txt(blocked.name || blocked.path, 120) + '» прикрепить нельзя: причина видна на его чипе.');
        return;
      }
      if (!api || typeof api.post !== 'function') {
        setErr('Нет связи с приложением — замечание не отправлено.');
        return;
      }
      if (sendBtn.disabled) return;
      sendBtn.disabled = true;
      setErr('');
      try {
        const body = { action: 'spec_comment' };
        if (text) body.text = text;
        if (files.length) body.attachments = files;
        await api.post(base + '/actions', body);
        ta.value = '';
        DRAFTS.delete(requestId);
        picker.clear();
        toast('Замечание отправлено руководителю — ответ придёт новой версией ТЗ и плана', 'ok');
        if (refresh) await refresh({ force: true });
      } catch (err) {
        setErr((err && err.message) || 'Не удалось отправить — попробуйте ещё раз');
        toast((err && err.message) || 'Не удалось отправить — попробуйте ещё раз', 'danger');
        sendBtn.disabled = false;
      }
    }

    sendBtn.addEventListener('click', submit);
    ta.addEventListener('keydown', (ev) => {
      if (ev && ev.key === 'Enter' && (ev.ctrlKey || ev.metaKey)) { ev.preventDefault(); submit(); }
    });

    bottom.appendChild(h('div', { class: 'task-spec__field' }, ta));
    bottom.appendChild(h('div', { class: 'task-spec__attach-row' },
      picker.button, picker.chipsHost, picker.row));
    bottom.appendChild(h('div', { class: 'task-spec__send-row' }, sendBtn));
    bottom.appendChild(errLine);
  }

  /* ── загрузка полного ТЗ (в детали — только сводка K1) ──────────────── */

  async function load() {
    if (!api || typeof api.get !== 'function') {
      loading = false;
      paint();
      return;
    }
    try {
      const res = await api.get(base + '/spec');
      const full = specModel(res);
      if (full.present) model = full;
      loading = false;
      paint();
    } catch (err) {
      loading = false;
      failText = 'Полное ТЗ не загрузилось: ' + ((err && err.message) || 'нет связи') + '.';
      paint();
    }
  }

  paint();
  discussion();
  load();

  return { top, bottom, model: () => model, reload: load };
}

/** Вступительная строка — по состоянию, человеческим языком. */
function leadText(m) {
  if (!m.known) {
    return 'Состояние ТЗ эта версия приложения не знает: решения по ТЗ здесь нет, счётчиков нет. '
      + 'Обновите страницу позже — состояние покажет сервер.';
  }
  if (m.state === 'approved') {
    return 'ТЗ и план согласованы. Работа идёт по пунктам-критериям ниже; итоговую сверку делает критик.';
  }
  if (m.state === 'discussing') {
    return 'ТЗ и план обсуждаются: замечание ниже уходит руководителю одним сообщением, ответ — новой версией.';
  }
  if (m.simple) {
    return 'Руководитель составил короткое ТЗ: цель одной строкой. Для несложной задачи этого достаточно — '
      + 'согласуйте, и работа начнётся.';
  }
  return 'Руководитель составил ТЗ и план. Проверьте цель, результаты и пункты-критерии: '
    + 'исполнители начнут после вашего согласования.';
}

export default { buildSpecPanel, SPEC_CSS, SPEC_HINTS };
