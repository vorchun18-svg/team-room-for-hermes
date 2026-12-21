/**
 * project.js — экран «Проект целиком» (Д100, волна 38, пакет P3).
 *
 * Первый экран проекта: за 10 секунд видно дерево задач, статус каждой,
 * исполнителя, результат (файл/коммит), блокировку и кто её снимает, этап
 * проекта, долю готовности и «что ждёт вас». Открывается из задачи и с доски:
 * `#/room/<room>/project/<rootId>`.
 *
 * Данные: GET /api/requests/<rootId> (K2: `subtasks`, `subtasks_summary`,
 * `lead_summary`; K7: `execution`; K1: `stage`/`stage_reason`; K5:
 * `needs_you_items`; K3: `questions_open`).
 */

import { h, timeAgo } from '../util.js';
import { icon } from '../icons.js';
import { ensureCss, skeleton } from '../ui.js';
import { personName, profileName } from './request-util.js';
import {
  projectModel, subtaskBadge, executionModel, W38_STAGE_TONE,
  execStatusLabel, execStatusTone,
} from './w38-model.js';
// Волна 41 (41.1): «Что сделано» — сворачиваемый блок (как остальные блоки задачи).
import { createSection } from './section-collapse.js';

const enc = (s) => encodeURIComponent(String(s == null ? '' : s));

/** Адрес экрана «Проект целиком». */
export function projectHref(roomId, rootId) {
  const id = String(rootId || '').trim();
  if (!id) return '';
  return '#/room/' + enc(roomId || '') + '/project/' + enc(id);
}

/** Адрес задачи комнаты. */
export function taskLink(roomId, taskId) {
  return '#/room/' + enc(roomId || '') + '/request/' + enc(taskId || '');
}

/**
 * Строка «Руководитель: разбил на N подзадач, собрано M» + переход на экран
 * проекта. `null`, если подзадач нет и сервер не прислал `lead_summary`.
 */
export function buildLeadSummaryBlock(detail, opts = {}) {
  const d = detail && typeof detail === 'object' ? detail : {};
  const o = opts || {};
  const pm = projectModel(d);
  const text = pm.lead.text;
  const total = pm.counts.total;
  if (!text && !total) return null;
  ensureCss('css/w38.css');
  const roomId = String(o.roomId || d.room || '');
  const href = projectHref(roomId, d.id || o.requestId || '');
  return h('div', {
    class: 'w38-lead-row row row--between row--wrap row--tight',
    'data-lead-summary': '1',
  },
  h('span', { class: 'w38-proj__lead', 'data-lead-text': '1' },
    text || ('Руководитель: разбил на ' + total + ' подзадач, собрано ' + pm.counts.done)),
  href ? h('a', {
    class: 'btn btn--secondary btn--sm w38-proj-link', href,
    title: 'Открыть экран «Проект целиком»: дерево подзадач, статусы, результаты',
  }, icon('type-hierarchy', { size: 12 }), 'Проект целиком') : null);
}

const EXEC_DONE = new Set(['done', 'done_system', 'accepted', 'archived']);

/**
 * Ранг строки «Что сделано»: 0 — требует внимания (стоит, ошибка, ждёт вас),
 * 1 — в работе/на проверке, 2 — новая, 3 — готово. Готовое всегда в конце.
 * @param {string} status
 * @returns {number}
 */
export function execAttentionRank(status) {
  const s = String(status || '').trim().toLowerCase();
  if (['blocked', 'failed', 'needs_you', 'rate_limited'].includes(s)) return 0;
  if (['working', 'running', 'claimed', 'review', 'reviewing', 'synthesizing'].includes(s)) return 1;
  if (EXEC_DONE.has(s)) return 3;
  return 2;
}

/** Строки «Что сделано» для раскрытия: сначала не готовое/требующее внимания, потом готовое. */
export function executionRows(items) {
  const list = Array.isArray(items) ? items.filter(Boolean) : [];
  return list
    .map((item, index) => ({ item, index, rank: execAttentionRank(item.status) }))
    .sort((a, b) => (a.rank - b.rank) || (a.index - b.index))
    .map((x) => x.item);
}

/**
 * Одна строка-итог свёрнутого блока: «Сделано N из M · последнее: …».
 * «Последнее» — последняя готовая работа (или последняя в списке, если готовых нет).
 * @param {object} exec результат executionModel
 * @returns {string}
 */
export function executionSummary(exec) {
  const e = exec && typeof exec === 'object' ? exec : {};
  const items = Array.isArray(e.items) ? e.items.filter(Boolean) : [];
  const total = Number(e.total) || 0;
  const done = Number(e.done) || 0;
  const doneList = items.filter((x) => EXEC_DONE.has(String(x.status || '').trim().toLowerCase()));
  const last = doneList.length ? doneList[doneList.length - 1] : (items[items.length - 1] || null);
  if (!last) return 'Сделано ' + done + ' из ' + total;
  const title = String(last.title || '').replace(/\s+/g, ' ').trim();
  const result = String(last.result_short || '').replace(/\s+/g, ' ').trim();
  const what = title && result ? title + ' — ' + result : (title || result);
  const short = what.length > 80 ? what.slice(0, 79).trimEnd() + '…' : what;
  return 'Сделано ' + done + ' из ' + total + (short ? ' · последнее: ' + short : '');
}

/** Одна строка списка «Что сделано». */
function execRow(item) {
  return h('div', {
    class: 'w38-exec__row', 'data-exec-item': item.id,
    'data-exec-attention': execAttentionRank(item.status) < 3 ? '1' : null,
  },
  h('span', { class: 'w38-exec__name' }, item.title),
  item.assignee ? h('span', { class: 'w38-exec__who' }, personName(item.assignee) || item.assignee) : null,
  item.status ? h('span', {
    class: 'chip chip--' + execStatusTone(item.status), 'data-exec-status': item.status,
  }, execStatusLabel(item.status)) : null,
  (item.result_short || item.commit || item.file)
    ? h('span', { class: 'w38-exec__res' },
      [item.result_short, item.commit ? 'коммит ' + item.commit : '', item.file].filter(Boolean).join(' · '))
    : null);
}

/**
 * Блок «Что сделано» из карточек исполнения (K7).
 *
 * Волна 41 (41.1): блок сворачиваемый, по умолчанию СВЁРНУТ — в свёрнутом виде
 * одна строка-итог «Сделано N из M · последнее: …». При раскрытии сначала идёт
 * то, что не готово/требует внимания, потом готовое. Раскрытость помнит
 * `createSection` (localStorage по id задачи), как у остальных блоков.
 */
export function buildExecutionBlock(execution, detail = null, opts = {}) {
  const exec = executionModel(execution, detail);
  if (exec.empty) return null;
  ensureCss('css/w38.css');
  const o = opts && typeof opts === 'object' ? opts : {};
  const requestId = String(o.requestId || (detail && detail.id) || '');
  const summaryText = executionSummary(exec);
  const tone = (exec.total > 0 && exec.done >= exec.total && !exec.blocked) ? 'ok' : 'muted';
  const sec = createSection({
    key: 'done',
    requestId,
    title: 'Что сделано',
    hint: 'Что уже готово по задаче: сначала то, что требует внимания',
    className: 'w38-exec',
    defaultOpen: false,
    attrs: { 'data-execution': String(exec.total) },
    summary: [{ text: summaryText, tone }],
    content: () => h('div', { class: 'w38-exec__list' },
      executionRows(exec.items).map(execRow)),
  });
  return sec.element;
}

function subtaskRow(row, roomId, total = 0) {
  const href = taskLink(roomId, row.id);
  const cls = ['w38-sub'];
  if (row.blocked) cls.push('w38-sub--blocked');
  else if (['done', 'done_system', 'accepted', 'archived'].includes(String(row.stage || '').toLowerCase())) cls.push('w38-sub--done');
  const badge = total > 0
    ? { text: 'подзадача ' + row.index + ' из ' + Math.max(total, row.index) }
    : null;
  return h('article', { class: cls, 'data-subtask': row.id },
    h('div', { class: 'w38-sub__top' },
      h('a', { class: 'w38-sub__title', href, title: 'Открыть подзадачу' }, row.title),
      h('span', { class: 'chip chip--' + (W38_STAGE_TONE[row.stage] || 'muted') + ' w38-kid' },
        row.stageLabel || row.stage || ''),
      badge ? h('span', { class: 'chip chip--outline w38-kid' }, badge.text) : null),
    h('div', { class: 'w38-sub__meta' },
      row.assignee ? h('span', { class: 'w38-sub__item' }, icon('person', { size: 11 }), ' ' + (profileName(row.assignee) || personName(row.assignee) || row.assignee)) : null,
      row.updated_at ? h('span', { class: 'w38-sub__item' }, 'обновлено ' + timeAgo(row.updated_at)) : null,
      row.deps.length ? h('span', { class: 'w38-sub__item' }, 'зависит от: ' + row.deps.join(', ')) : null),
    row.result ? h('div', { class: 'w38-sub__result', 'data-result-short': '1' }, 'Результат: ' + row.result) : null,
    row.blocked
      ? h('div', { class: 'w38-sub__blocked', 'data-blocked': row.blocked.kind || 'needs_input' },
        'Стоит: ' + row.blocked.reason
        + ' · снимает: ' + (row.blocked.who_unblocks === 'owner' ? 'вы (владелец)' : (row.blocked.who_unblocks || 'вы (владелец)')))
      : null);
}

/** Собрать экран проекта в готовый DOM (без сети; данные уже пришли). */
export function renderProjectView(detail, opts = {}) {
  const d = detail && typeof detail === 'object' ? detail : {};
  const o = opts || {};
  ensureCss('css/w38.css');
  const roomId = String(o.roomId || d.room || '');
  const pm = projectModel(d);
  const rootId = String(d.id || o.requestId || '');
  const wrap = h('div', { class: 'view__inner w38-proj', 'data-project-view': '1' });

  const back = h('a', {
    class: 'btn btn--ghost btn--sm', href: taskLink(roomId, rootId),
    title: 'Вернуться к задаче проекта',
  }, icon('arrow-left', { size: 12 }), 'К задаче');

  const refreshBtn = h('button', {
    class: 'btn btn--secondary btn--sm', type: 'button',
    title: 'Перечитать проект',
    onclick: () => { if (typeof o.onRefresh === 'function') o.onRefresh(); },
  }, icon('refresh', { size: 12 }), 'Обновить');

  let stageChip = null;
  if (pm.stageInfo) {
    const phases = Array.isArray(pm.stageInfo.phases) ? pm.stageInfo.phases : [];
    const cur = phases.find((p) => p && String(p.id || '') === String(pm.stageInfo.current || '')) || null;
    const stageTitle = (cur && cur.title) || pm.stageInfo.title || pm.stageInfo.current;
    if (stageTitle) stageChip = h('span', { class: 'chip chip--muted', title: 'Этап проекта' }, 'этап: ' + String(stageTitle));
  }
  const head = h('header', { class: 'w38-proj__head' },
    h('div', { class: 'w38-proj__titlebox' },
      h('p', { class: 'w38-proj__kicker small muted' }, 'Проект целиком'),
      h('h1', { class: 'w38-proj__title' }, pm.title),
      h('div', { class: 'w38-proj__meta' },
        rootId ? h('span', { class: 'chip chip--outline tnum', title: 'Корневая задача' }, rootId) : null,
        stageChip)),
    h('div', { class: 'w38-proj__acts' }, back, refreshBtn));

  const statusRow = h('div', { class: 'w38-proj__status-row' },
    h('span', {
      class: 'chip chip--' + (W38_STAGE_TONE[pm.stage] || 'muted'),
      'data-project-stage': pm.stage,
      title: 'Статус проекта по жизненному циклу (K1)',
    }, pm.stageLabel),
    h('span', { class: 'w38-proj__reason', 'data-stage-reason': '1' }, pm.stageReason || ''),
    h('span', { class: 'chip chip--muted tnum', title: 'Доля готовности по подзадачам' },
      pm.percent + '%'));

  const leadText = pm.lead.text || ('Руководитель: разбил на ' + pm.counts.total + ' подзадач, собрано ' + pm.counts.done);
  const summary = h('div', { class: 'w38-proj__summary-row' },
    h('span', { class: 'chip chip--muted tnum' }, 'всего: ' + pm.counts.total),
    h('span', { class: 'chip chip--ok tnum' }, 'собрано: ' + pm.counts.done),
    h('span', { class: 'chip chip--info tnum' }, 'в работе: ' + pm.counts.working),
    h('span', { class: 'chip chip--warn tnum' }, 'стоит: ' + pm.counts.blocked),
    h('span', { class: 'chip chip--muted tnum' }, 'новых: ' + pm.counts.new));
  const bar = h('div', { class: 'w38-proj__bar', role: 'progressbar', 'aria-valuenow': String(pm.percent),
    'aria-valuemin': '0', 'aria-valuemax': '100', 'aria-label': 'Готовность проекта' },
  h('span', { class: 'w38-proj__bar-fill', style: 'width:' + pm.percent + '%' }));

  const overview = h('section', { class: 'card w38-proj__card' },
    h('div', { class: 'w38-proj__lead', 'data-lead-text': '1' }, leadText),
    h('div', { style: 'margin:8px 0' }, bar),
    summary);

  const treeBox = h('section', { class: 'card w38-proj__card', 'data-project-tree': String(pm.rows.length) },
    h('div', { class: 'section-header row row--between' },
      h('div', { class: 'row row--tight' },
        h('h2', { class: 'section-header__title' }, 'Дерево задач'),
        h('span', { class: 'chip chip--muted tnum' }, String(pm.rows.length)))));
  if (pm.rows.length) {
    const tree = h('div', { class: 'w38-proj__tree' }, pm.rows.map((row) => subtaskRow(row, roomId, pm.rows.length)));
    treeBox.appendChild(tree);
  } else {
    treeBox.appendChild(h('p', { class: 'w38-proj__empty' },
      'Подзадач пока нет — руководитель ещё не разбил проект на задачи.'));
  }

  const waitingBox = h('section', { class: 'card w38-proj__card', 'data-project-waiting': String(pm.waiting.length) },
    h('div', { class: 'section-header row row--between' },
      h('h2', { class: 'section-header__title' }, 'Вопросы и одобрения'),
      pm.waiting.length ? h('span', { class: 'chip chip--warn tnum' }, 'Вопросы и одобрения: ' + pm.waiting.length) : null));
  if (pm.waiting.length) {
    const list = h('div', { class: 'w38-wait' }, pm.waiting.map((it) => h('div', {
      class: 'w38-wait__row', 'data-wait-kind': it.kind, 'data-card-id': it.card_id || '',
    },
    h('span', { class: 'w38-wait__kind' }, it.kind === 'question' ? 'вопрос'
      : it.kind === 'limit' ? 'лимит' : it.kind === 'blocked' ? 'блокировка' : 'действие'),
    h('span', { class: 'w38-wait__title' }, it.title),
    it.detail ? h('span', { class: 'w38-wait__detail' }, it.detail) : null,
    it.card_id ? h('a', { class: 'btn btn--ghost btn--sm', href: taskLink(roomId, it.card_id) }, 'Открыть') : null)));
    waitingBox.appendChild(list);
  } else {
    waitingBox.appendChild(h('p', { class: 'w38-proj__empty' },
      'Сейчас от вас ничего не нужно — команда продолжает работу.'));
  }

  const execBlock = buildExecutionBlock(d.execution || null, d);

  const left = h('div', { class: 'w38-proj__tree-col' }, treeBox);
  const right = h('div', { class: 'w38-proj__side-col' }, waitingBox, execBlock);
  const grid = h('div', { class: 'w38-proj__grid' }, left, right);

  wrap.append(head, statusRow, overview, grid);
  return wrap;
}

/**
 * Экран «Проект целиком» как вьюха роутера (`views/project.js`).
 * @param {HTMLElement} el
 * @param {object} ctx
 */
export async function mount(el, ctx = {}) {
  ensureCss('css/w38.css');
  const roomId = String((ctx.route && ctx.route.roomId) || (ctx.room && ctx.room.id) || '');
  const rid = String((ctx.route && ctx.route.id) || (ctx.params && ctx.params.id) || '');
  const api = ctx.api || null;
  const toast = typeof ctx.toast === 'function' ? ctx.toast : () => {};
  const root = h('div', { class: 'w38-proj-host' });
  el.replaceChildren(root);
  let disposed = false;
  let timer = null;
  let shown = null;            // последняя полученная деталь (для 304)

  function paint(detail, error) {
    root.replaceChildren();
    if (error && !detail) {
      root.appendChild(h('div', { class: 'card' },
        h('div', { class: 'empty' },
          h('div', { class: 'empty__title' }, 'Проект не открылся'),
          h('p', { class: 'empty__text' }, String(error.message || error)),
          h('div', { class: 'row' },
            h('a', { class: 'btn btn--secondary', href: taskLink(roomId, rid) }, 'К задаче'),
            h('button', { class: 'btn btn--primary', type: 'button', onclick: () => load() }, 'Повторить')))));
      return;
    }
    if (!detail) {
      root.appendChild(h('div', { class: 'view__inner' }, skeleton(6)));
      return;
    }
    const elView = renderProjectView(detail, { roomId, requestId: rid, onRefresh: () => load(true) });
    root.appendChild(elView);
  }

  async function load(force) {
    if (disposed) return;
    if (!rid) { paint(null, new Error('В адресе нет задачи проекта')); return; }
    try {
      // Условный GET — только когда уже есть что показывать (повторный опрос).
      // Первый заход после страницы задачи получал 304 по общему ETag и навсегда
      // оставался скелетоном (критик-фикс: экран «Проект целиком» не открывался).
      const opts = (!force && shown) ? { etag: true } : undefined;
      const detail = await api.get('/api/requests/' + enc(rid), opts);
      if (detail && detail.notModified) return;
      if (disposed) return;
      shown = detail || null;
      paint(shown, null);
    } catch (err) {
      if (disposed) return;
      if (err && err.notModified) return;
      paint(null, err);
      if (force) toast((err && err.message) || 'Не удалось прочитать проект', 'danger');
    }
  }

  paint(null, null);
  await load();
  if (!disposed) {
    timer = setInterval(() => { load(); }, 10000);
  }
  return {
    unmount() {
      disposed = true;
      if (timer) { clearInterval(timer); timer = null; }
    },
  };
}

export default { mount, renderProjectView, projectHref, taskLink, buildLeadSummaryBlock, buildExecutionBlock,
  executionRows, executionSummary, execAttentionRank };