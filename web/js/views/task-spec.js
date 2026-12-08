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
import { ensureCss, field } from '../ui.js';
import { createAttachPicker } from '../attach-picker.js';
import { specModel } from './task-plan-model.js';

/** Стили панели — отдельным файлом (ensureCss дедуплицирует по href). */
export const SPEC_CSS = 'css/task-spec.css';

/** Подсказки кнопок: что будет после нажатия (правило «без тупиков»). */
export const SPEC_HINTS = {
  approve: 'Согласовать ТЗ и план: работа начнётся по пунктам-критериям, руководитель раздаст её исполнителям.',
  reopen: 'Вернуть ТЗ и план в обсуждение: пункты снова можно править, работа по ним приостанавливается.',
  comment: 'Замечание уходит руководителю одним сообщением. Если оно шире ТЗ, он допишет ТЗ новой версией и скажет об этом.',
  // Волна 34 (Д79): у поля своя роль. Идеи и доработки по результату — в Своде,
  // здесь только правка пунктов и согласование. Подпись «куда уйдёт» — эта строка.
  field: 'Здесь только правка пунктов ТЗ и плана. Идеи и доработки по результату — в Своде.',
  fieldPlaceholder: 'Что поправить в пунктах ТЗ и плана — текстом или диктовкой…',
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

/** Подписи вида открытого пункта: что именно ждёт человека. */
export const OPEN_KIND_RU = {
  question: 'вопрос', decision: 'решение', item: 'пункт ТЗ', spec_item: 'пункт ТЗ',
  step: 'шаг', card: 'работа', result: 'результат',
};

/**
 * Что мешает согласовать ТЗ и план (K3 волны 34): `spec.open_items`,
 * `spec.can_approve`, `spec.block_reason`. Старый сервер этих полей не присылает —
 * тогда согласование доступно, как раньше (новое поле необязательное).
 *
 * `summary` — сводное `detail.spec`: в моке (и на старом сервере) поля K3 есть
 * только там, а полное `GET .../spec` их ещё не знает. Полное ТЗ главнее, но
 * если в нём полей K3 нет — берём сводку, чтобы поведение не зависело от того,
 * каким маршрутом пришли данные.
 *
 * @param {object|null} spec `detail.spec` или полный ответ `GET .../spec`
 * @param {object|null} [summary] сводное поле `detail.spec`
 * @returns {{openItems:Array<{id:string,kind:string,kindLabel:string,title:string,anchor:string}>,
 *   canApprove:boolean, blockReason:string, present:boolean}}
 */
export function approveState(spec, summary) {
  const full = parseApprove(spec);
  const sum = parseApprove(summary);
  if (!full.present) return sum;
  if (!full.hasGate && sum.present) return sum;
  return full;
}

/** Разбор одного источника полей K3 (полное ТЗ или сводка). */
function parseApprove(spec) {
  const box = spec && typeof spec === 'object' ? spec : null;
  const p = box && box.spec && typeof box.spec === 'object' ? box.spec : box;
  const empty = { openItems: [], canApprove: false, blockReason: '', present: false, hasGate: false };
  if (!p || !p.state || String(p.state) === 'none') return empty;
  const openItems = (Array.isArray(p.open_items) ? p.open_items : [])
    .filter((it) => it && typeof it === 'object')
    .map((it, i) => {
      const kind = String(it.kind || '').trim();
      // Якорь в K3 — объект `{kind, id, title}`; старый мок мог отдать строку.
      const rawAnchor = it.anchor && typeof it.anchor === 'object' ? it.anchor : null;
      const anchorId = rawAnchor ? txt(rawAnchor.id, 80) : txt(it.anchor, 80);
      return {
        id: txt(it.id, 60) || 'o' + (i + 1),
        kind,
        kindLabel: OPEN_KIND_RU[kind] || 'пункт',
        title: txt(it.title, 200) || 'Пункт ' + (i + 1),
        // Якорь ведёт к строке пункта ТЗ и подсвечивает её.
        anchor: anchorId || txt(it.id, 60),
      };
    });
  const hasGate = Array.isArray(p.open_items)
    || Object.prototype.hasOwnProperty.call(p, 'can_approve');
  const canApprove = p.can_approve === undefined || p.can_approve === null
    ? true
    : p.can_approve !== false;
  return {
    openItems,
    canApprove,
    blockReason: txt(p.block_reason, 300),
    present: true,
    hasGate,
  };
}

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
  // Волна 34 (K3): что мешает согласованию — открытые пункты и причина.
  let approve = approveState(detail.spec);
  let loading = !initial.detailed;
  let failText = '';

  const top = h('div', { class: 'task-spec', 'data-spec-state': model.state });
  const bottom = h('div', { class: 'task-spec task-spec--discuss' });
  // W34-F (P3-2): свои кнопки блока ТЗ — «Согласовать» живёт ЗДЕСЬ, а не
  // отдельной строкой над блоком. Узел постоянный: paint() его не теряет.
  const actions = h('div', { class: 'task-spec__actions' });

  function paint() {
    top.setAttribute('data-spec-state', model.state);
    top.replaceChildren();
    top.appendChild(leadParagraph(model));
    // W34-C1 (Д77 б): «руководитель объявил ТЗ vN, но файл остался vM» — видимая
    // плашка, а не тишина: без неё человек считает, что правка учтена.
    if (model.outOfSync) top.appendChild(outOfSyncBlock(model));
    top.appendChild(actions);
    // Волна 34 (Д80): пока есть открытые пункты, «Согласовать» не врёт —
    // рядом стоит счётчик «осталось N» и сами пункты со ссылками.
    // W35-C (Д85): строка «Что будет результатом» входит в этот список — без
    // неё отчёт спросит человека, что считать результатом.
    const openItems = effectiveOpenItems();
    if (model.known && (openItems.length || (!approve.canApprove && approve.blockReason))) {
      top.appendChild(openItemsBlock(openItems));
    }

    if (model.detailed) {
      top.appendChild(goalBlock(model));
      if (!model.simple && model.results.length) top.appendChild(resultsBlock(model));
      if (model.items.length || model.result.present || model.resultMissing) {
        top.appendChild(itemsBlock(model));
      }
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

  /* ── открытые пункты перед согласованием (Д80) ─────────────────────── */

  /** Вступительная строка — тем же текстом, что и раньше, но своим узлом. */
  function leadParagraph(m) {
    return h('p', { class: 'task-spec__lead' }, leadText(m));
  }

  /**
   * Д77 б: руководитель объявил новую версию ТЗ, а блока `tz` не прислал.
   * Плашка говорит расхождение словами («объявил v3, файл остался v1») и что
   * делать, — молчание здесь и было дефектом.
   */
  function outOfSyncBlock(m) {
    const text = String(m.outOfSyncReason || '').trim()
      || ('Руководитель объявил ТЗ v' + (m.leadDeclaredVersion || '?')
        + ', но файл остался v' + (m.version || 0));
    return h('div', { class: 'task-spec__notice', role: 'status', 'data-out-of-sync': '1' },
      icon('warning', { size: 13 }),
      h('span', { class: 'task-spec__notice-text' }, ' ' + text + '. '),
      h('span', { class: 'task-spec__notice-why small' },
        'Правка не попала в ТЗ. Напишите руководителю в ленте задачи — новую версию он '
        + 'пришлёт блоком ТЗ.'));
  }

  /**
   * D77 (P2): пункт плана живёт в сворачиваемом блоке «ТЗ и план» с ленивой
   * сборкой. Ссылка «Перед согласованием» обязана привести человека к пункту,
   * даже если блок свёрнут: раскрываем его тем же кликом, что и человек.
   * @returns {boolean} был ли блок свёрнут и раскрыт
   */
  function revealPlanSection() {
    const doc = globalThis.document;
    if (!doc || typeof doc.querySelector !== 'function') return false;
    const sec = doc.querySelector('[data-section="plan"]');
    if (!sec || !sec.classList || !sec.classList.contains('is-collapsed')) return false;
    const toggle = sec.querySelector ? sec.querySelector('.sec__toggle') : null;
    if (toggle && typeof toggle.click === 'function') { toggle.click(); return true; }
    return false;
  }

  /**
   * Прокрутить к пункту и подсветить его. Якорь — id пункта плана
   * (`data-plan-item`), пункта ТЗ (`data-spec-item`), другого блока
   * (`data-anchor`) или обычный id. Кнопка ищет цель В МОМЕНТ нажатия —
   * пункт мог переехать после обновления, а блок — свернуться.
   */
  function focusAnchor(anchor) {
    const id = String(anchor || '').trim();
    const doc = globalThis.document;
    if (!id || !doc || typeof doc.querySelector !== 'function') return false;
    const safe = id.replace(/["\\]/g, '\\$&');

    // W34-G1 (P2): пункт плана помечен `data-plan-item`, а не `data-spec-item`.
    // Без этого селектора ссылка молча ничего не делала (дефект QA P2-1).
    const selectors = ['[data-plan-item="' + safe + '"]', '[data-spec-item="' + safe + '"]',
      '[data-anchor="' + safe + '"]', '#' + safe];
    const find = () => {
      for (const sel of selectors) {
        try { const hit = doc.querySelector(sel); if (hit) return hit; } catch { /* плохой селектор */ }
      }
      return null;
    };
    let host = find();
    if (!host) {
      // Блок «ТЗ и план» свёрнут — содержимого в DOM ещё нет. Раскрываем и ищем снова.
      if (revealPlanSection()) host = find();
    }
    if (!host || typeof host.scrollIntoView !== 'function') return false;
    try { host.scrollIntoView({ behavior: 'smooth', block: 'center' }); } catch { /* без плавности */ }
    try { host.classList.add('is-flash'); } catch { /* нет классов */ }
    setTimeout(() => { try { host.classList.remove('is-flash'); } catch { /* узел уже другой */ } }, 1400);
    return true;
  }

  /**
   * Открытые пункты + строка результата (Д85). Если сервер не прислал результат
   * отдельным открытым пунктом, клиент добавляет его сам: согласование без
   * определения результата — та же дыра, из-за которой отчёт спрашивает заново.
   */
  function effectiveOpenItems() {
    const list = approve.openItems.slice();
    if (!model.resultMissing || model.result.present) return list;
    const rid = model.result.id || 'result';
    const already = list.some((it) => it.kind === 'result' || it.anchor === rid
      || String(it.anchor || '').startsWith('result'));
    if (!already) {
      list.unshift({
        id: rid,
        kind: 'result',
        kindLabel: OPEN_KIND_RU.result,
        title: 'Что будет результатом — не указано',
        anchor: rid,
      });
    }
    return list;
  }

  /** Список «что ещё ждёт ответа» перед согласованием: счётчик, пункты, причина. */
  function openItemsBlock(items) {
    const n = items.length;
    const box = h('div', {
      class: 'task-spec__open',
      'data-open-items': String(n),
      'data-can-approve': approve.canApprove ? 'true' : 'false',
    });
    const cap = h('div', { class: 'task-spec__cap-row' },
      h('span', { class: 'task-spec__cap' }, 'Перед согласованием'),
      n ? h('span', { class: 'chip chip--warn', 'data-open-count': String(n) },
        'осталось ' + n) : null);
    box.appendChild(cap);
    if (n) {
      box.appendChild(h('p', { class: 'task-spec__open-hint small muted' },
        'Ответьте на эти пункты или попросите поправить ТЗ — тогда согласование откроется.'));
      box.appendChild(h('ol', { class: 'task-spec__open-list' }, items.map((it) => h('li', {
        class: 'task-spec__open-item', 'data-open-id': it.id,
      }, h('button', {
        type: 'button', class: 'task-spec__open-link', 'data-action': 'open-item',
        'data-anchor-id': it.anchor,
        title: 'Прокрутить к пункту и подсветить его',
        onclick: () => { focusAnchor(it.anchor || it.id); },
      }, icon('arrow-down', { size: 11 }),
        h('span', { class: 'task-spec__open-kind small muted' }, it.kindLabel + ': '),
        h('span', null, it.title))))));
    }
    if (approve.blockReason) {
      box.appendChild(h('p', { class: 'task-spec__open-why small', role: 'note' },
        approve.blockReason));
    }
    return box;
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
    const rows = [];
    if (m.result.present || m.resultMissing) rows.push(resultRow(m));
    rows.push(...m.items.map((it, i) => itemRow(it, i)));
    box.appendChild(h('ol', { class: 'task-spec__item-list' }, rows));
    return box;
  }

  /**
   * Отдельная строка «Что будет результатом» (Д85): тип + что + файл. Живёт в
   * списке пунктов, поэтому «Перед согласованием» ведёт к ней якорем, а правка
   * идёт тем же полем и той же кнопкой «Согласовать».
   */
  function resultRow(m) {
    const r = m.result;
    const missing = !r.present;
    const row = h('li', {
      class: 'task-spec__item task-spec__item--result' + (missing ? ' is-missing' : ''),
      'data-spec-item': r.id || 'result', 'data-result-row': '1', 'data-result-missing': missing ? '1' : '0',
    });
    const head = h('div', { class: 'task-spec__item-head' },
      h('span', { class: 'task-spec__result-label' }, 'Что будет результатом'),
      h('div', { class: 'task-spec__item-text' },
        h('span', { class: 'task-spec__result-kind' }, missing ? 'не указано' : r.kindLabel),
        !missing && r.what ? h('span', { class: 'task-spec__result-what' }, ' — ' + r.what) : null),
      missing
        ? h('span', { class: 'chip chip--warn task-spec__item-status', 'data-result-status': 'missing' },
          'не указано')
        : (r.statusLabel
          ? h('span', {
            class: 'chip chip--' + r.statusTone + ' task-spec__item-status',
            'data-result-status': r.status,
            title: 'Состояние строки результата: ' + r.statusLabel,
          }, r.statusLabel)
          : null));
    row.appendChild(head);

    const meta = h('div', { class: 'task-spec__item-meta small' });
    if (!missing && r.path) {
      meta.appendChild(h('span', { class: 'task-spec__where', title: r.path },
        'файл результата: ' + r.path));
    }
    if (missing) {
      meta.appendChild(h('span', { class: 'task-spec__result-hint', 'data-result-hint': '1' },
        'Не указано, что будет результатом — отчёт спросит вас'));
    }
    if (meta.childNodes.length) row.appendChild(meta);
    return row;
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
    // Волна 34 (Д79): у поля своя роль — только правка пунктов и согласование.
    // Идеи и доработки по результату живут в Своде, и подпись говорит это прямо.
    bottom.appendChild(h('div', { class: 'task-spec__cap' }, 'Правка пунктов ТЗ и плана'));
    bottom.appendChild(h('p', { class: 'task-spec__discuss-hint small muted' }, SPEC_HINTS.comment));

    const ta = h('textarea', {
      class: 'textarea task-spec__input', rows: 3,
      placeholder: SPEC_HINTS.fieldPlaceholder,
      'aria-label': 'Замечание к пунктам ТЗ и плана',
      // Общий helper поля (D1) читает `data-field-hint`; подпись видна и без него.
      'data-field-hint': SPEC_HINTS.field,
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

    // Общий helper поля (D1): подпись «куда уйдёт» приходит параметром `hint`,
    // своих копий обёртки здесь нет.
    const fieldBox = field({ control: ta, hint: SPEC_HINTS.field });
    fieldBox.classList.add('task-spec__field');
    bottom.appendChild(fieldBox);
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
      // Волна 34 (K3): полное ТЗ несёт open_items/can_approve/block_reason;
      // если в нём их ещё нет — берём сводку детали (мок C1 кладёт их туда).
      const nextApprove = approveState(res, detail.spec);
      if (nextApprove.present) approve = nextApprove;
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

  return { top, bottom, actions, model: () => model, approve: () => approve, reload: load };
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
