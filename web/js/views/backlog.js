/**
 * backlog.js — комната, вкладка «От вас нужно».
 *
 * Сверху вниз: «Ждут вашего решения» (blocked-карточки, вопросы, решения),
 * «Следующие шаги» (чекбокс, срок, .ics), «Будущие вопросы» и повестка на
 * 14 дней. Данные — только ctx.api; опрос каждые 5 с перерисовывает лишь
 * изменившиеся секции, поэтому набранный текст и открытые формы не теряются.
 */

import { h } from '../util.js';
import { icon } from '../icons.js';
import { poll as pollApi } from '../api.js';
import {
  ensureCss, emptyState, skeleton, errorBanner, sectionHeader,
  segmented, dueBadge, statusChip, lsGet, lsSet, confirmDialog,
} from '../ui.js';
import {
  partitionBacklog, blockedCards, inboxCount, inboxSummary, backlogQuestionId, systemPauses,
  groupSteps, buildAgenda, agendaRange, icsAllUrl,
  kindLabel, STEP_GROUP_MODES, filterByRequest,
  requestFilterMode, setRequestParam, REQUEST_FILTER_ALL, REQUEST_FILTER_ONE,
  // B-7 (фронт): близнецы, служебные вопросы, состояние из реестра ответов.
  questionIds, questionStateOf,
} from './backlog-model.js';
// W29-P2: кнопки заблокированной карточки — один список на все места экрана.
import { blockedCardActions, roomModels, roomPeople } from './request-reply.js';
import { buildQuestionForm } from './question-form.js';
import { skeletonCards, skeletonRows, showSkeletonAfter } from '../shell-skeleton.js';
import { setInboxCounts } from '../shell-inbox.js';
import { countText, COUNT_FORMS } from '../shell-labels.js';
import {
  STEP_HINT, SAVE_FAILED, ownerName, requestHref, sourceLink, ownerChip, icsLink,
  filterBar,
} from './backlog-parts.js';
import { openStepDialog } from './step-dialog.js';
// W22-AP2: «Разрешение» — отдельный вид элемента «От вас нужно».
import { approvalCard, collectApprovals } from './approvals.js';
// W20-FC §1.7 (F-2): предложение этапов — та же плашка/редактор, что на карте.
import {
  decidePhases, decisionToast, openPhasesEditor, phasesCountText, proposalErrorText,
} from './phases-editor.js';

const POLL_MS = 5000;

/**
 * Заголовок секции с числом, существительным и пояснением «что считается» (D18, B16).
 * @param {string} title
 * @param {number} n
 * @param {string[]} forms
 * @param {HTMLElement|null} [actions]
 * @param {string} [explain] что именно попадает в число
 */
function countHeader(title, n, forms, actions, explain) {
  const head = sectionHeader(title, { count: n, actions });
  const chip = head.querySelector('.section-header__count');
  if (chip) {
    const text = countText(n, forms);
    const hint = explain ? text + '. ' + explain : text;
    chip.title = hint;
    chip.setAttribute('aria-label', hint);
  }
  return head;
}

/**
 * @param {HTMLElement} el  контейнер вьюхи (#view)
 * @param {object} ctx  {route, api, store, navigate, toast, room}
 */
export async function mount(el, ctx) {
  ensureCss('css/view-backlog.css');
  ensureCss('css/view-backlog-extras.css');
  // Формы ответа и заглушки загрузки — общие с правой колонкой запроса (B15/B14).
  ensureCss('css/shell-titles.css');
  // W14-H §12: шаг — кликабельная строка и окно шага (стили общие со страницей запроса).
  ensureCss('css/view-steps.css');
  // W20-FC §1.7: строка «Руководитель предлагает этапы» и её решения.
  ensureCss('css/phases-editor.css');

  const roomId = String((ctx.route && ctx.route.roomId) || (ctx.room && ctx.room.id) || '');
  if (!roomId) {
    el.appendChild(h('div', { class: 'view__inner' },
      emptyState({ icon: 'error', title: 'Комната не выбрана', text: 'Откройте комнату в левой колонке.' })));
    return { unmount() {} };
  }

  const api = ctx.api;
  // W29-P2: модели и участники комнаты — для форм «Сменить модель…» и «Переназначить»
  // на заблокированных карточках. Читаем лениво, один раз; сбой не мешает.
  let roomInfo = null;
  let roomAsked = false;
  function roomData() {
    if (!roomAsked && api && typeof api.get === 'function') {
      roomAsked = true;
      try {
        Promise.resolve(api.get(`/api/rooms/${encodeURIComponent(roomId)}`))
          .then((data) => { roomInfo = data || null; })
          .catch(() => { roomInfo = null; });
      } catch { /* старый мост */ }
    }
    return roomInfo || {};
  }
  const toast = typeof ctx.toast === 'function' ? ctx.toast : () => {};
  const navigate = typeof ctx.navigate === 'function' ? ctx.navigate : (hash) => { location.hash = hash; };
  // ?request=<root_id> — вкладка открыта со страницы запроса: показываем только его дела.
  const requestFilter = String(
    (ctx.route && ctx.route.query && ctx.route.query.request)
    || (ctx.params && ctx.params.request)
    || '',
  ).trim();
  const backlogHash = `#/room/${encodeURIComponent(roomId)}/backlog`;

  const state = {
    error: null,
    offline: false,
    data: null,
    requests: [],
    blocked: [],
    // W29-P2 п.2: системные паузы сторожа (в счётчик «ждёт вас» не входят).
    pauses: [],
    // W22-AP2: запросы разрешений агентам (ждущие), из деталей запросов.
    approvals: [],
    needsKey: '',
    answered: new Set(),
    busy: new Set(),
    groupMode: lsGet('backlog.group', 'source') === 'due' ? 'due' : 'source',
    showClosed: !!lsGet('backlog.closed', false),
    requestFilter,
    // W20-FC §1.7: решение по предложению этапов идёт, кнопки не дёргаются дважды.
    proposalBusy: false,
  };
  const signatures = new Map();
  let disposed = false;
  let loadSeq = 0;
  let detailsAt = 0;
  let poller = null;
  const abort = new AbortController();

  /* ------------------------------------------------------------ каркас */

  const root = h('div', { class: 'view__inner backlog' });
  const errorHost = h('div', { class: 'backlog__error' });
  const filterHost = h('div', { class: 'backlog__filter-host' });
  const inboxHost = h('div', { class: 'backlog__section' });
  const stepsHost = h('div', { class: 'backlog__section' });
  const futureHost = h('div', { class: 'backlog__section' });
  const agendaHost = h('div', { class: 'backlog__section' });
  const closedHost = h('div', { class: 'backlog__section' });

  const closedLabel = h('span', {}, 'Показать закрытые');
  const closedToggle = h('label', { class: 'checkbox backlog__closed-toggle' },
    h('input', {
      type: 'checkbox',
      checked: state.showClosed,
      onchange: (ev) => {
        state.showClosed = !!(ev.target && ev.target.checked);
        lsSet('backlog.closed', state.showClosed);
        paintClosed();
      },
    }),
    closedLabel);

  const toolbar = h('div', { class: 'backlog__toolbar row row--between row--wrap' },
    h('div', { class: 'row row--wrap row--tight' },
      segmented({
        options: STEP_GROUP_MODES,
        value: state.groupMode,
        onchange: (value) => {
          state.groupMode = value === 'due' ? 'due' : 'source';
          lsSet('backlog.group', state.groupMode);
          paintSteps();
        },
      })),
    h('div', { class: 'row row--wrap row--tight' },
      closedToggle,
      h('a', {
        class: 'btn btn--secondary btn--sm',
        href: icsAllUrl(roomId),
        download: '',
        title: 'Файл календаря со всеми шагами и сроками — откроется в вашем календаре',
      }, icon('calendar', { size: 13 }), 'Скачать календарь (.ics)')));

  root.append(errorHost, filterHost, toolbar, inboxHost, stepsHost, futureHost, agendaHost, closedHost);
  el.appendChild(root);

  /* ------------------------------------------------------------ рендер */

  /** Все пункты бэклога комнаты. */
  function allItems() {
    return state.data && Array.isArray(state.data.items) ? state.data.items : [];
  }

  /** Ответили ли уже на этот вопрос (с учётом id-близнецов, B-7). */
  function isAnswered(item) {
    return questionIds(item).some((id) => state.answered.has(id));
  }

  /**
   * Отметить вопрос отвеченным СРАЗУ, не дожидаясь ответа сервера: строка
   * исчезает из «ждут вашего решения», бейдж вкладки и сайдбар пересчитаны
   * (B-7, фронт). Опрос потом подтвердит статус из реестра ответов.
   */
  function markAnswered(item) {
    for (const id of questionIds(item)) state.answered.add(id);
    for (const it of allItems()) {
      if (it && it.kind === 'open_question' && isAnswered(it)) it.status = 'done';
    }
    paintInbox();
  }

  /** Пункты с учётом фильтра «Только этот запрос». */
  function visibleItems() {
    return filterByRequest(allItems(), state.requestFilter);
  }

  /** Название запроса-фильтра (по реестру; иначе короткий id). */
  function filterTitle() {
    const rid = state.requestFilter;
    const found = (state.requests || []).find((r) => String(r && r.id) === rid);
    return String((found && found.title) || rid);
  }

  function setFilter(rid) {
    const hash = setRequestParam(backlogHash, rid);
    if (String(rid || '').trim()) navigate(hash);
    else navigate(backlogHash);
  }

  function buildFilterBar() {
    if (!state.requestFilter) return h('div', { class: 'backlog__filter', hidden: true });
    return filterBar({
      roomId,
      requestId: state.requestFilter,
      title: filterTitle(),
      onClear: () => setFilter(''),
    });
  }

  function paintFilter() {
    paint('filter', filterHost, buildFilterBar(), state.requestFilter + '#' + filterTitle());
  }

  function paint(key, host, node, signature) {
    if (disposed) return;
    if (signatures.get(key) === signature) return;
    signatures.set(key, signature);
    host.replaceChildren(node);
  }

  function sigOf(list, extra = '') {
    return (list || []).map((i) => [
      i.id || i.task_id, i.status, i.due || '', i.asked_request || '', i.updated_at || '', i.text,
    ].join('~')).join('|') + '#' + extra;
  }

  function inlineForm({ label, placeholder, submit, onSubmit, multiline = false }) {
    const input = multiline
      ? h('textarea', { class: 'textarea backlog__answer-input', rows: 2, placeholder, 'aria-label': label })
      : h('input', { class: 'input backlog__answer-input', type: 'text', placeholder, 'aria-label': label });
    const button = h('button', { class: 'btn btn--primary btn--sm', type: 'submit' }, submit);
    const form = h('form', {
      class: 'backlog__answer',
      onsubmit: async (ev) => {
        if (ev && typeof ev.preventDefault === 'function') ev.preventDefault();
        const text = String(input.value || '').trim();
        if (!text) {
          if (typeof input.focus === 'function') input.focus();
          return;
        }
        button.disabled = true;
        try {
          await onSubmit(text);
        } finally {
          button.disabled = false;
        }
      },
    }, input, button);
    return form;
  }

  function inboxRow({ kind, iconName, title, text, hint, source, due, actions, form }) {
    return h('div', { class: 'inbox-row inbox-row--' + kind },
      h('div', { class: 'inbox-row__icon' }, icon(iconName, { size: 15 })),
      h('div', { class: 'inbox-row__main' },
        h('div', { class: 'inbox-row__top' },
          h('span', { class: 'inbox-row__kind' }, title),
          dueBadge(due) || null,
          source),
        h('div', { class: 'inbox-row__text' }, text),
        hint ? h('div', { class: 'inbox-row__hint small muted' }, hint) : null,
        form),
      actions ? h('div', { class: 'inbox-row__actions' }, actions) : null);
  }

  function inboxGroup(title, rows) {
    if (!rows.length) return null;
    return h('div', { class: 'inbox-group' },
      h('div', { class: 'inbox-group__title small muted' }, title, h('span', { class: 'tnum' }, String(rows.length))),
      h('div', { class: 'inbox-list' }, rows));
  }

  /**
   * W20-FC §1.7: строка предложения этапов (`proposal_item` из API «От вас нужно»).
   * Это не запись бэклога — закрыть статусом её нельзя, только решением:
   * принять все, поправить в редакторе или отклонить. Полный набор с выбором
   * отдельных этапов — на карте проекта (плашка над «Где мы сейчас»).
   */
  async function decideProposal(action) {
    if (state.proposalBusy) return;
    if (action === 'reject') {
      const ok = await confirmDialog({
        title: 'Отклонить предложение этапов?',
        text: 'Этапы комнаты останутся как есть. Попросить этапы заново можно кнопкой '
          + '«Предложить этапы» на карте проекта.',
        confirmLabel: 'Отклонить',
        cancelLabel: 'Оставить',
        danger: true,
      });
      if (!ok) return;
    }
    state.proposalBusy = true;
    paintInbox();
    try {
      const res = await decidePhases({ api, roomId, action });
      toast(decisionToast(res), 'ok');
    } catch (err) {
      toast(proposalErrorText(err), 'danger');
    } finally {
      state.proposalBusy = false;
      await load({ silent: true });
    }
  }

  async function editProposal() {
    if (state.proposalBusy) return;
    const saved = await openPhasesEditor({ api, roomId, toast });
    if (saved) await load({ silent: true });
  }

  function proposalRow(item) {
    const busy = state.proposalBusy;
    const count = Number(item.count) || (Array.isArray(item.titles) ? item.titles.length : 0);
    return inboxRow({
      kind: 'phases',
      iconName: 'map',
      title: count ? 'Этапы проекта — ' + phasesCountText(count) : 'Этапы проекта',
      text: item.text,
      hint: item.why
        || 'Этапы допишутся в конец списка — ваши этапы и их порядок не изменятся.',
      source: h('a', {
        class: 'inbox-row__link small',
        href: `#/room/${encodeURIComponent(roomId)}/roadmap`,
        title: 'Открыть карту проекта: там можно принять отдельные этапы или поправить список',
      }, 'На карте проекта'),
      due: null,
      actions: h('div', { class: 'row row--tight row--wrap' },
        h('button', {
          class: 'btn btn--primary btn--sm', type: 'button', disabled: busy,
          onclick: () => decideProposal('accept'),
        }, icon('check-all', { size: 12 }), 'Принять все'),
        h('button', {
          class: 'btn btn--secondary btn--sm', type: 'button', disabled: busy,
          onclick: () => editProposal(),
        }, icon('edit', { size: 12 }), 'Изменить'),
        h('button', {
          class: 'btn btn--ghost btn--sm', type: 'button', disabled: busy,
          onclick: () => decideProposal('reject'),
        }, 'Отклонить')),
      form: null,
    });
  }

  /**
   * W29-P6: «Предлагаю собрать карту проекта» — пункт в «От вас нужно», когда у
   * комнаты есть завершённые запросы, а этапов нет. Кнопки: собрать (эвристика по
   * выполненным запросам, без запуска модели) и «Не сейчас» (отложить на две недели).
   */
  function roadmapOfferRow(item) {
    const busy = state.roadmapBusy;
    const build = async () => {
      if (state.roadmapBusy) return;
      state.roadmapBusy = true;
      try {
        const res = await api.post(`/api/rooms/${encodeURIComponent(roomId)}/phases/from-requests`, {});
        toast(String((res && res.message) || 'Этапы предложены'), 'ok');
      } catch (err) {
        toast('Этапы не собрались: ' + String((err && err.message) || 'сервер не ответил'), 'warn');
      } finally {
        state.roadmapBusy = false;
        load({ silent: true });
      }
    };
    const later = async () => {
      if (state.roadmapBusy) return;
      state.roadmapBusy = true;
      try {
        await api.post(`/api/rooms/${encodeURIComponent(roomId)}/results/offer`, { action: 'later' });
        toast('Отложено — вернусь к этому через две недели', 'info');
      } catch (err) {
        toast('Не удалось отложить: ' + String((err && err.message) || 'сервер не ответил'), 'warn');
      } finally {
        state.roadmapBusy = false;
        load({ silent: true });
      }
    };
    return inboxRow({
      kind: 'phases',
      iconName: 'map',
      title: 'Карта проекта не собрана',
      text: item.text,
      hint: item.why || 'Этапы соберу по названиям и итогам готовых задач — без запуска модели.',
      source: h('a', {
        class: 'inbox-row__link small',
        href: `#/room/${encodeURIComponent(roomId)}/roadmap`,
        title: 'Открыть карту проекта',
      }, 'Карта проекта'),
      due: null,
      actions: h('div', { class: 'row row--tight row--wrap' },
        h('button', {
          class: 'btn btn--primary btn--sm', type: 'button', disabled: busy,
          'data-act': 'build-roadmap', onclick: build,
        }, icon('map', { size: 12 }), 'Собрать карту'),
        h('button', {
          class: 'btn btn--ghost btn--sm', type: 'button', disabled: busy,
          'data-act': 'later-roadmap', onclick: later,
        }, 'Не сейчас')),
      form: null,
    });
  }

  /**
   * W22-AP2: решение по запросу разрешения прямо из «От вас нужно» —
   * то же действие `approval`, что на странице запроса. Строка убирается
   * сразу: ждущих разрешений по этому id больше нет.
   */
  async function decideApproval(a, decision) {
    const res = await api.post(`/api/requests/${encodeURIComponent(a.request_id)}/actions`, {
      action: 'approval', approval_id: String(a.id || ''), decision,
    });
    state.approvals = state.approvals.filter((x) => String(x.id) !== String(a.id));
    load({ silent: true });
    return res;
  }

  /**
   * P1-5: id задачи у хвоста закрытой задачи. Сервер отдаёт `source_request`
   * (`server/answers.py`), старые ответы — `request_id`; принимаем оба имени,
   * иначе кнопка «закрыть как неактуальные» навсегда выключена.
   */
  function leftoverRequestId(item) {
    return String((item && (item.source_request || item.request_id)) || '').trim();
  }

  /** W34-B (Д78, K2): «скрыто повторов: N» — с раскрытием списка тем. */
  function repeatsRow(info) {
    const count = Number(info && info.hidden_count) || 0;
    if (!count) return null;
    const items = Array.isArray(info && info.items) ? info.items.slice(0, 20) : [];
    // W34-G3 (P1-5): у каждого повтора видно, ЧЕЙ это ответ, и есть рабочая
    // кнопка «Вернуть в список» — человек решает, повтор это или нет.
    const unrepeat = async (it, btn) => {
      const raw = String((it && it.id) || '');
      const rid = String((it && it.request_id) || raw.split(':')[0] || '').trim();
      const qid = String((it && it.question_id) || raw.split(':')[1] || raw).trim();
      if (!rid || !qid) {
        toast('У повтора нет идентификатора задачи — вернуть нельзя', 'danger');
        return;
      }
      if (btn) btn.disabled = true;
      try {
        await api.post(`/api/requests/${encodeURIComponent(rid)}/actions`, {
          action: 'question_unrepeat', question_id: qid,
        });
        toast('Вопрос вернулся в список: это не повтор', 'ok');
      } catch (err) {
        toast(err && err.message ? err.message : 'Не удалось вернуть вопрос', 'danger');
      } finally {
        if (btn) btn.disabled = false;
        await load({ silent: true });
      }
    };
    return h('details', {
      class: 'backlog__repeats small muted', 'data-repeat-questions': String(count),
      title: 'Эти вопросы повторяют темы, на которые вы уже ответили. Ответ окончательный.',
    },
    h('summary', null, icon('info', { size: 12 }),
      h('span', null, ' Скрыто повторов: ' + count + ' — вы на это уже ответили')),
    items.length
      ? h('ul', { class: 'backlog__repeats-list' }, items.map((it) => {
        const ref = String((it && it.answered_ref) || '');
        return h('li', { 'data-repeat-id': String((it && it.id) || '') },
          h('span', null, String(it && it.text || '')),
          ref ? h('span', { class: 'muted' }, ' · отвечено ранее: ' + ref) : null,
          h('button', {
            type: 'button', class: 'btn btn--ghost btn--sm', 'data-act': 'repeat-undo',
            title: 'Это не повтор: вернуть вопрос в список открытых',
            onclick: (e) => unrepeat(it, e && e.currentTarget),
          }, 'Вернуть в список'));
      }))
      : null);
  }

  /**
   * Строка «из закрытых задач: N · закрыть как неактуальные» (Д58).
   *
   * Поле `closed_leftovers {count, items}` приходит от сервера (A1, Д58). Пока
   * его нет — строки нет: выдумывать число из файла комнаты нельзя.
   */
  function leftoversRow(leftovers) {
    const count = Number(leftovers && leftovers.count) || 0;
    const items = Array.isArray(leftovers && leftovers.items) ? leftovers.items : [];
    const closable = items.filter((it) => it && it.id && leftoverRequestId(it));
    const btn = h('button', {
      type: 'button',
      class: 'btn btn--ghost btn--sm backlog__leftovers-btn',
      'data-act': 'leftovers-close',
      disabled: closable.length ? null : true,
      title: closable.length
        ? 'Снять эти пункты как неактуальные: они уйдут из «От вас нужно» и из счётчиков'
        : 'Снимать нечего: пункты уйдут вместе с закрытой задачей',
    }, 'закрыть как неактуальные');
    btn.addEventListener('click', async () => {
      if (btn.disabled) return;
      btn.disabled = true;
      const kindOfItem = (it) => {
        const k = String(it.kind || '').toLowerCase();
        if (k.includes('decision')) return 'decision';
        if (k.includes('approval')) return 'approval';
        if (k.includes('step')) return 'step';
        return 'question';
      };
      let closed = 0;
      for (const it of closable) {
        try {
          await api.post(`/api/requests/${encodeURIComponent(leftoverRequestId(it))}/actions`, {
            action: 'dismiss',
            target: { kind: kindOfItem(it), id: String(it.id) },
            reason: 'задача закрыта',
          });
          closed += 1;
        } catch (err) { /* уже снят или задача закрыта — считаем ниже */ }
      }
      if (closed) toast('Снято как неактуальные: ' + closed, 'ok');
      else toast('Не удалось снять — обновите страницу и попробуйте ещё раз', 'warn');
      await load({ silent: true });
    });
    return h('div', {
      class: 'backlog__leftovers small', 'data-leftovers': String(count),
    },
    icon('archive', { size: 12 }),
    h('span', { class: 'backlog__leftovers-text' }, 'из закрытых задач: ' + count),
    closable.length ? h('span', { class: 'backlog__leftovers-dot', 'aria-hidden': 'true' }, '·') : null,
    btn);
  }

  function buildInbox() {
    const parts = partitionBacklog(visibleItems());
    const questions = parts.questions.filter((q) => !isAnswered(q));
    const decisions = parts.decisions.filter((d) => !state.answered.has(d.id));
    const blocked = state.blocked.filter((b) => !state.answered.has(b.task_id)
      && (!state.requestFilter || String(b.request_id) === state.requestFilter));
    // W29-P2 п.2: системные паузы сторожа — спокойным блоком внизу, не в числе.
    const pauses = (state.pauses || []).filter((p) => !state.answered.has(p.task_id)
      && (!state.requestFilter || String(p.request_id) === state.requestFilter));
    // W22-AP2: запросы разрешений по этому охвату (все / только этот запрос).
    const approvals = state.approvals.filter((a) => !state.requestFilter
      || String(a.request_id) === state.requestFilter);
    // Строка предложения этапов видна и считается: иначе «Ждут вашего решения»
    // показал бы «ничего не ждёт», хотя решение как раз ждёт.
    const proposalItem = state.data && state.data.proposal_item;
    const roadmapOffer = state.data && state.data.roadmap_offer;
    // Д58: хвосты закрытых задач — отдельной строкой, в общее число не входят.
    const leftovers = state.data && state.data.closed_leftovers;
    const leftoverCount = Number(leftovers && leftovers.count) || 0;
    // W34-G3 (P1-5): «Скрыто повторов» — та же цифра, что в детали задачи
    // (сервер складывает повторы задач комнаты тем же кодом `questions.shape`).
    const repeatSource = state.data && state.data.questions_repeat;
    const repeatItems = ((repeatSource && repeatSource.items) || []).filter((it) => !state.requestFilter
      || String(it.request_id) === state.requestFilter);
    const repeatInfo = repeatSource
      ? { hidden_count: state.requestFilter ? repeatItems.length : (Number(repeatSource.hidden_count) || 0),
        items: repeatItems }
      : null;
    const repeatCount = Number(repeatInfo && repeatInfo.hidden_count) || 0;
    const total = inboxCount({ questions, decisions, blocked, approvals })
      + (proposalItem ? 1 : 0) + (roadmapOffer ? 1 : 0);

    const rowsApprovals = approvals.map((a) => approvalCard(a, {
      roomId,
      requestHref: a.request_id ? requestHref(roomId, a.request_id) : '',
      toast,
      onDecide: (decision) => decideApproval(a, decision),
    }));

    const rowsBlocked = blocked.map((card) => inboxRow({
      kind: 'blocked',
      iconName: 'stop-circle',
      title: 'Заблокированная задача — ждёт вашего решения',
      text: card.text,
      hint: card.hint || null,
      source: sourceLink(roomId, card.request_id, card.request_title),
      // W29-P2: те же кнопки, что в правой колонке запроса и в нижней панели —
      // один список на все места. Раньше здесь было только поле ответа.
      actions: h('div', { class: 'row row--tight row--wrap' },
        statusChip('blocked'),
        blockedCardActions({
          card,
          requestId: card.request_id,
          api,
          toast,
          models: () => roomModels(roomData()),
          people: () => roomPeople(roomData()),
          onChange: () => { state.answered.add(card.task_id); load({ silent: true }); },
        })),
      form: null,
    }));

    /** Системная пауза сторожа: спокойная строка + «Снять паузу сейчас» (W29-P2 п.2). */
    const rowsPauses = pauses.map((p) => {
      const btn = h('button', {
        type: 'button', class: 'btn btn--ghost btn--sm', 'data-guard-resume': String(p.task_id || ''),
        title: 'Не ждать сторожа: снять паузу и вернуть карточку в очередь',
      }, icon('play', { size: 11 }), 'Снять паузу сейчас');
      btn.addEventListener('click', async () => {
        if (btn.disabled) return;
        btn.disabled = true;
        try {
          await api.post(`/api/requests/${encodeURIComponent(p.request_id)}/actions`,
            { action: 'card_resume', task_id: String(p.task_id || '') });
          toast('Пауза снята — задача продолжается', 'ok');
          await load({ silent: true });
        } catch (err) {
          toast((err && err.message) || 'Не удалось снять паузу', 'danger');
          btn.disabled = false;
        }
      });
      return inboxRow({
        kind: 'paused',
        iconName: 'shield',
        title: 'Контроль моделей — пауза снимется сама',
        text: p.text,
        hint: p.reason,
        source: sourceLink(roomId, p.request_id, p.request_title),
        actions: h('div', { class: 'row row--tight row--wrap' },
          h('span', { class: 'chip chip--muted' }, p.label || 'Снимаю автоматически'), btn),
        form: null,
      });
    });

    // B-7 (фронт): одна карточка на вопрос. Состояние — только из полей API
    // (`status`, `state_label`, `answer_state`), близнецы уже схлопнуты моделью.
    // W34 (C-13): отложенный вопрос («не знаю») остаётся здесь с явной пометкой
    // и двумя кнопками — «Ответить позже» и «Решить сейчас» (новых экранов нет).
    const postponedAction = async (item, body, okText) => {
      const qid = backlogQuestionId(item.id);
      const rid = String(item.source_request || '').trim();
      if (!qid || !rid) {
        toast('У вопроса нет идентификатора — ответить нельзя', 'danger');
        return;
      }
      try {
        await api.post(`/api/requests/${encodeURIComponent(rid)}/actions`, body);
        toast(okText, 'ok');
      } catch (err) {
        toast(err && err.message ? err.message : 'Не удалось выполнить действие', 'danger');
      } finally {
        await load({ silent: true });
      }
    };
    const rowsQuestions = questions.map((item) => {
      const st = questionStateOf(item);
      const qid = backlogQuestionId(item.id);
      const rid = String(item.source_request || '').trim();
      const postponed = st.state === 'postponed';
      const label = 'Ответ на вопрос: ' + String(item.text || '').slice(0, 80);
      const send = async (text, mode) => {
        if (!qid || !rid) {
          toast('У вопроса нет идентификатора — ответить нельзя', 'danger');
          return;
        }
        const explain = mode === 'explain';
        if (explain) {
          // Д59/B-44: пустое поле — стандартная просьба пояснить вопрос. Текст
          // добавляем только если человек его написал (сервер просьбу без текста
          // принимает — второго механизма не заводим).
          const body = { action: 'answer', question_id: qid, task_id: rid, need_explanation: true };
          if (text) body.text = text;
          try {
            await api.post(`/api/requests/${encodeURIComponent(rid)}/actions`, body);
            toast('Просьба отправлена — пояснение появится под вопросом', 'ok');
          } catch (err) {
            const raw = String((err && err.message) || '').trim();
            toast(/[А-Яа-яЁё]/.test(raw) ? raw : 'Не удалось отправить просьбу — попробуйте ещё раз', 'danger');
          } finally {
            await load({ silent: true });
          }
          return;
        }
        try {
          const res = await api.post(`/api/requests/${encodeURIComponent(rid)}/actions`,
            { action: 'answer', question_id: qid, task_id: rid, text });
          // W34 (C-13): «не знаю» — не ответ: вопрос отложен и ОСТАЁТСЯ в списке.
          // Решает сервер (`answer.state`), клиент не угадывает по словам.
          const state = String((res && res.answer && res.answer.state) || '');
          if (state === 'postponed') {
            toast('Вы ответили «не знаю» — вопрос отложен и остался в списке', 'ok');
          } else {
            // Сразу: карточка исчезает, счётчики вкладки и сайдбара пересчитаны —
            // без перезагрузки страницы и без ожидания опроса (B-7).
            markAnswered(item);
            toast('Ответ отправлен — вопрос убран из списка', 'ok');
          }
        } catch (err) {
          toast(err && err.message ? err.message : 'Не удалось отправить ответ', 'danger');
        } finally {
          await load({ silent: true });
        }
      };
      return inboxRow({
        kind: 'question',
        iconName: 'comment-draft',
        title: 'Вопрос к вам',
        text: item.text,
        hint: st.state === 'explanation'
          ? 'Руководитель пояснит вопрос — ответ можно будет дополнить'
          : null,
        source: sourceLink(roomId, item.source_request, item.source_title),
        due: item.due,
        actions: postponed
          ? h('div', { class: 'row row--tight row--wrap' },
            h('span', {
              class: 'qstate qstate--postponed',
              title: 'Вопрос отложен: ответ «не знаю» — не решение, он остаётся открытым',
            }, st.label),
            h('button', {
              type: 'button', class: 'btn btn--ghost btn--sm', 'data-action': 'question-later',
              title: 'Оставить вопрос отложенным — он вернётся позже, отвечать сейчас не нужно',
              onclick: () => postponedAction(item,
                { action: 'postpone', question_id: qid, hours: 24 },
                'Вопрос оставлен отложенным — вернётесь к нему позже'),
            }, icon('clock', { size: 11 }), 'Ответить позже'),
            h('button', {
              type: 'button', class: 'btn btn--primary btn--sm', 'data-action': 'question-solve',
              title: 'Вернуть вопрос в работу и ответить сейчас',
              onclick: () => postponedAction(item,
                { action: 'restore', target: { kind: 'question', id: qid } },
                'Вопрос снова ждёт вашего ответа'),
            }, 'Решить сейчас'))
          : h('span', {
            class: 'qstate qstate--' + st.state,
            title: 'Статус вопроса берётся из реестра ответов',
          }, st.label),
        form: postponed ? null : buildQuestionForm({
          question: { id: qid || item.id },
          label,
          waiting: st.state === 'explanation',
          keepKey: 'backlog-q:' + String(item.id || ''),
          onSubmit: (text) => send(text, 'answer'),
          onExplain: (text) => send(text, 'explain'),
        }),
      });
    });

    const rowsDecisions = decisions.map((item) => inboxRow({
      kind: 'decision',
      iconName: 'lightbulb',
      title: 'Предложенное решение',
      text: item.text,
      hint: null,
      source: sourceLink(roomId, item.source_request, item.source_title),
      due: item.due,
      actions: h('div', { class: 'row row--tight row--wrap' },
        h('button', {
          class: 'btn btn--primary btn--sm',
          type: 'button',
          disabled: state.busy.has(item.id),
          onclick: () => decide(item, 'done'),
        }, icon('check', { size: 12 }), 'Принять'),
        h('button', {
          class: 'btn btn--ghost btn--sm',
          type: 'button',
          disabled: state.busy.has(item.id),
          onclick: () => decide(item, 'dismissed'),
        }, 'Отклонить')),
      form: null,
    }));

    const groups = [
      inboxGroup('Этапы проекта', proposalItem ? [proposalRow(proposalItem)] : []),
      inboxGroup('Карта проекта', roadmapOffer ? [roadmapOfferRow(roadmapOffer)] : []),
      // W22-AP2: разрешения — первыми: без них участник стоит.
      inboxGroup('Разрешения', rowsApprovals),
      inboxGroup('Заблокированные задачи', rowsBlocked),
      inboxGroup('Вопросы', rowsQuestions),
      inboxGroup('Предложения решений', rowsDecisions),
      // W29-P2 п.2: системные паузы — внизу, спокойно, вне общего числа.
      pauses.length ? inboxGroup('Снимаю паузу автоматически', rowsPauses) : null,
    ].filter(Boolean);

    const stepsCount = partitionBacklog(visibleItems()).steps.length;
    const body = total === 0 && !pauses.length && !leftoverCount && !repeatCount
      ? emptyState({
        icon: 'pass-filled',
        title: 'Ничего не ждёт вашего решения',
        text: 'Команда работает сама. Здесь появятся блокировки, вопросы и предложенные решения — как только понадобится ваш ответ.',
        action: stepsCount
          ? { label: 'К следующим шагам', onclick: () => stepsHost.scrollIntoView({ behavior: 'smooth', block: 'start' }) }
          : null,
      })
      : h('div', null,
        // Д58: хвосты закрытых задач — до списка групп, спокойной строкой.
        leftoverCount ? leftoversRow(leftovers) : null,
        // W34-B (Д78, K2): повторы уже отвеченных тем — счётчик с раскрытием.
        repeatsRow(repeatInfo),
        // Одна общая подсказка на весь список вместо повтора ×N (B15).
        questions.length
          ? h('div', { class: 'qa-note small muted' }, icon('info', { size: 11 }),
            h('span', null, 'Ответьте на вопрос — строка исчезнет сразу.'
              + ' Не поняли вопрос? Нажмите «Мне нужно пояснение» —'
              + ' руководитель объяснит, что имеется в виду.'))
          : null,
        h('div', { class: 'inbox-groups' }, groups));

    const summary = inboxSummary({ questions, blocked, decisions, approvals });
    const scopeSwitch = state.requestFilter
      ? segmented({
        options: [
          { value: REQUEST_FILTER_ALL, label: 'Все' },
          { value: REQUEST_FILTER_ONE, label: 'Только эта задача' },
        ],
        value: requestFilterMode(state.requestFilter),
        onchange: (value) => setFilter(value === REQUEST_FILTER_ONE ? state.requestFilter : ''),
      })
      : null;
    const head = h('div', { class: 'backlog__card-head backlog__card-head--inbox' },
      countHeader('Ждут вашего решения', summary.total, COUNT_FORMS.case, total
        ? h('span', { class: 'chip chip--warn' }, icon('bell', { size: 11 }), 'нужен ответ')
        : null,
      'Считаются вопросы без вашего ответа, запросы разрешений агентам, заблокированные задачи и предложенные решения.'),
      summary.text ? h('div', { class: 'inbox__breakdown small muted' }, summary.text) : null,
      scopeSwitch);
    // Одно число для вкладки, сайдбара и заголовка окна (D4).
    setInboxCounts(roomId, { questions: summary.questions, blocked: summary.blocked,
      decisions: summary.decisions, approvals: summary.approvals });

    return h('section', { class: 'card card--flush backlog__card inbox' },
      head,
      h('div', { class: 'backlog__card-body' }, body));
  }

  function paintInbox() {
    const parts = partitionBacklog(visibleItems());
    const proposal = state.data && state.data.proposal_item;
    const signature = sigOf(parts.questions, 'q') + sigOf(parts.decisions, 'd')
      + sigOf(state.blocked, 'b') + sigOf(state.approvals, 'a')
      + sigOf(state.pauses || [], 'g')
      + [...state.answered].sort().join(',') + [...state.busy].sort().join(',')
      + '#' + parts.steps.length + '|p' + (proposal ? String(proposal.updated_at || proposal.count || 1) : '')
      + '|l' + String(((state.data || {}).closed_leftovers || {}).count || 0)
      + '|r' + String((((state.data || {}).questions_repeat) || {}).hidden_count || 0)
      + String(state.proposalBusy);
    paint('inbox', inboxHost, buildInbox(), signature);
  }

  /** Шаг «От вас нужно»: не чекбокс, а кликабельная строка — окно действий (W14-H §12). */
  function stepRow(item) {
    const busy = state.busy.has(item.id);
    const done = item.status === 'done';
    const statusRu = { open: 'предстоит', asked: 'в работе', done: 'сделано', dismissed: 'убран' };
    const open = h('div', {
      class: 'step-row__open',
      role: 'button',
      tabindex: '0',
      'aria-haspopup': 'dialog',
      'aria-label': 'Шаг: ' + item.text + ' — открыть окно шага',
      onclick: () => openStep(item),
      onkeydown: (ev) => {
        const key = ev && ev.key;
        if (key === 'Enter' || key === ' ' || key === 'Spacebar') {
          if (typeof ev.preventDefault === 'function') ev.preventDefault();
          openStep(item);
        }
      },
    },
    h('div', { class: 'step-row__body' },
      h('div', { class: 'step-row__text' }, item.text),
      h('div', { class: 'step-row__meta' },
        ownerChip(item.owner),
        item.due ? dueBadge(item.due) : null,
        h('span', { class: 'chip chip--' + (done ? 'ok' : item.status === 'asked' ? 'info' : 'muted') },
          statusRu[item.status] || 'предстоит'),
        sourceLink(roomId, item.source_request, item.source_title))));
    return h('div', { class: 'step-row' + (busy ? ' step-row--busy' : '') + (done ? ' step-row--done' : '') },
      open,
      h('div', { class: 'step-row__actions' },
        icsLink(roomId, item.id, 'В календарь: ' + item.text)));
  }

  /** Окно шага из «От вас нужно»: шаг лежит в запросе-источнике. */
  function openStep(item) {
    const rid = String(item.source_request || '').trim();
    const localId = String(item.id || '').includes(':') ? String(item.id).split(':').pop() : String(item.id || '');
    if (!rid) {
      toast('У шага нет задачи-источника — открыть окно нельзя', 'warn');
      return;
    }
    openStepDialog({
      requestId: rid,
      stepId: localId,
      room: null,
      roomId,
      api,
      toast,
      onDone: () => load({ silent: true }),
    });
  }

  function buildSteps() {
    const steps = partitionBacklog(visibleItems()).steps;
    const groups = groupSteps(steps, state.groupMode, new Date());
    const head = h('div', { class: 'backlog__card-head' },
      countHeader('Следующие шаги', steps.length, ['шаг', 'шага', 'шагов'], null,
        'Считаются незакрытые шаги команды: выполненные и убранные попадают в «Закрытые».'));

    let body;
    if (!steps.length) {
      body = emptyState({
        icon: 'checklist',
        title: 'Шагов пока нет',
        text: 'Когда команда закончит задачу, она предложит 3–7 конкретных следующих шагов — они появятся здесь.',
      });
    } else {
      body = h('div', { class: 'step-groups' }, groups.map((group) => h('div', { class: 'step-group' },
        h('div', { class: 'step-group__head' },
          state.groupMode === 'source'
            ? h('a', { class: 'step-group__title', href: group.request_id ? requestHref(roomId, group.request_id) : undefined, title: group.title },
              h('span', { class: 'truncate', title: group.title }, group.title))
            : h('span', { class: 'step-group__title' },
              group.tone === 'danger' ? icon('warning', { size: 12 }) : null,
              h('span', {}, group.title)),
          h('span', { class: 'chip chip--muted tnum' }, String(group.items.length)),
          group.due ? dueBadge(group.due) : null),
        h('div', { class: 'step-list' }, group.items.map(stepRow)))));
    }

    return h('section', { class: 'card card--flush backlog__card' },
      head,
      h('div', { class: 'backlog__card-body' },
        steps.length ? h('div', { class: 'backlog__hint small muted' }, icon('check', { size: 11 }), STEP_HINT) : null,
        body));
  }

  function paintSteps() {
    const steps = partitionBacklog(visibleItems()).steps;
    const signature = sigOf(steps) + '#' + state.groupMode + '#' + [...state.busy].sort().join(',');
    paint('steps', stepsHost, buildSteps(), signature);
    paintAgenda();
  }

  function futureCard(item) {
    const asked = item.status === 'asked';
    const askedRid = item.asked_request;
    return h('div', { class: 'future-card' + (asked ? ' future-card--asked' : '') },
      h('div', { class: 'future-card__main' },
        h('div', { class: 'future-card__text' }, item.text),
        h('div', { class: 'future-card__meta' },
          h('span', { class: 'chip chip--muted' }, kindLabel('future_question')),
          item.due ? dueBadge(item.due) : null,
          sourceLink(roomId, item.source_request, item.source_title),
          asked && askedRid
            ? h('a', { class: 'backlog__source', href: requestHref(roomId, askedRid) },
              icon('arrow-right', { size: 11 }), h('span', { class: 'truncate' }, 'Открыть задачу'))
            : null)),
      h('div', { class: 'future-card__actions' },
        asked
          ? h('span', { class: 'chip chip--info' }, icon('check', { size: 11 }), 'Задан')
          : h('button', {
            class: 'btn btn--secondary btn--sm',
            type: 'button',
            disabled: state.busy.has(item.id),
            onclick: () => askFuture(item),
          }, icon('send', { size: 12 }), 'Задать'),
        asked ? null : h('button', {
          class: 'btn btn--ghost btn--sm',
          type: 'button',
          disabled: state.busy.has(item.id),
          onclick: () => mutate(item.id, { status: 'dismissed' }, 'Вопрос отложен'),
        }, 'Отложить')));
  }

  function buildFuture() {
    const future = partitionBacklog(visibleItems()).future;
    const body = future.length
      ? h('div', { class: 'future-list' }, future.map(futureCard))
      : emptyState({
        icon: 'chat-sparkle',
        title: 'Будущих вопросов нет',
        text: 'Вопросы, которые пока не входят в текущую беседу, команда складывает сюда. Их можно задать одним нажатием.',
      });
    return h('section', { class: 'card card--flush backlog__card future' },
      h('div', { class: 'backlog__card-head' },
        countHeader('Будущие вопросы', future.length, COUNT_FORMS.question, null,
          'Считаются вопросы, которые команда отложила на потом: их можно задать или отложить ещё раз.')),
      h('div', { class: 'backlog__card-body' }, body));
  }

  function paintFuture() {
    const future = partitionBacklog(visibleItems()).future;
    paint('future', futureHost, buildFuture(), sigOf(future) + '#' + [...state.busy].sort().join(','));
  }

  function buildAgendaCard() {
    const steps = partitionBacklog(visibleItems()).steps;
    const agenda = buildAgenda(steps, new Date(), 14);
    const body = agenda.length
      ? h('div', { class: 'agenda' }, agenda.map((day) => h('div', {
        class: 'agenda-day' + (day.overdue ? ' agenda-day--overdue' : ''),
      },
      h('div', { class: 'agenda-day__head' },
        h('span', { class: 'agenda-day__date' }, day.title),
        day.overdue ? h('span', { class: 'chip chip--danger' }, icon('warning', { size: 10 }), 'просрочено') : null,
        h('span', { class: 'chip chip--muted tnum' }, String(day.items.length))),
      h('div', { class: 'agenda-day__items' }, day.items.map((item) => h('div', { class: 'agenda-item' },
        h('span', { class: 'agenda-item__dot' }),
        h('a', {
          class: 'agenda-item__text truncate' + (day.overdue ? ' agenda-item__text--overdue' : ''),
          href: item.source_request ? requestHref(roomId, item.source_request) : undefined,
          title: item.text,
        }, item.text),
        h('span', { class: 'agenda-item__owner small muted truncate', title: ownerName(item.owner) }, ownerName(item.owner))))))))
      : emptyState({
        icon: 'calendar',
        title: 'На две недели вперёд пусто',
        text: 'У шагов пока нет сроков. Поставьте дату у шага выше — он появится в повестке.',
      });

    return h('section', { class: 'card card--flush backlog__card agenda-card' },
      h('div', { class: 'backlog__card-head' },
        countHeader('Повестка', agenda.reduce((n, d) => n + d.items.length, 0), ['дела', 'дел', 'дел'], null,
          'Считаются шаги со сроком в ближайшие 14 дней, включая просроченные.'),
        h('span', { class: 'small muted' }, agendaRange(14))),
      h('div', { class: 'backlog__card-body' }, body));
  }

  function paintAgenda() {
    const steps = partitionBacklog(visibleItems()).steps;
    paint('agenda', agendaHost, buildAgendaCard(), sigOf(steps, 'agenda'));
  }

  function closedRow(item) {
    return h('div', { class: 'closed-row' },
      h('span', { class: 'closed-row__icon' }, icon(item.status === 'done' ? 'check' : 'circle-slash', { size: 13 })),
      h('div', { class: 'closed-row__body' },
        h('div', { class: 'closed-row__text' + (item.status === 'dismissed' ? ' muted' : '') }, item.text),
        h('div', { class: 'closed-row__meta' },
          h('span', { class: 'chip chip--muted' }, kindLabel(item.kind)),
          item.due ? dueBadge(item.due) : null,
          sourceLink(roomId, item.source_request, item.source_title))),
      h('span', { class: 'chip ' + (item.status === 'done' ? 'chip--ok' : 'chip--muted') },
        item.status === 'done' ? 'выполнено' : 'убрано'));
  }

  function buildClosed() {
    const closed = partitionBacklog(visibleItems()).closed;
    const body = closed.length
      ? h('div', { class: 'closed-list' }, closed.map(closedRow))
      : emptyState({ icon: 'archive', title: 'Закрытых элементов нет', text: 'Выполненные и убранные шаги будут копиться здесь.' });
    return h('section', { class: 'card card--flush backlog__card closed' },
      h('div', { class: 'backlog__card-head' },
        countHeader('Закрытые', closed.length, ['элемент', 'элемента', 'элементов'], null,
          'Считаются выполненные и убранные вами шаги, вопросы и решения.')),
      h('div', { class: 'backlog__card-body' }, body));
  }

  function paintClosed() {
    closedLabel.textContent = state.showClosed ? 'Скрыть закрытые' : 'Показать закрытые';
    closedHost.hidden = !state.showClosed;
    if (!state.showClosed) {
      paint('closed', closedHost, h('div'), 'hidden');
      return;
    }
    const closed = partitionBacklog(visibleItems()).closed;
    paint('closed', closedHost, buildClosed(), sigOf(closed, 'closed'));
  }

  function paintError() {
    if (state.error) {
      errorHost.replaceChildren(errorBanner(state.error, () => load({ silent: false })));
    } else if (state.offline) {
      errorHost.replaceChildren(h('div', { class: 'banner banner--warn', role: 'status' },
        icon('warning', { size: 14 }),
        h('span', { class: 'banner__text' }, 'Нет связи с приложением. Показываю последние известные данные.')));
    } else {
      errorHost.replaceChildren();
    }
  }

  function paintAll() {
    paintError();
    paintFilter();
    paintInbox();
    paintSteps();
    paintFuture();
    paintClosed();
  }

  /* ---------------------------------------------------------- действия */

  async function mutate(itemId, body, okMessage) {
    state.busy.add(itemId);
    paintAll();
    try {
      await api.post(`/api/rooms/${encodeURIComponent(roomId)}/backlog/${encodeURIComponent(itemId)}`, body);
      if (okMessage) toast(okMessage, 'ok');
    } catch (err) {
      // Технические подробности пользователю не показываем (WAVE8, Блок B).
      toast(SAVE_FAILED, 'danger');
    } finally {
      state.busy.delete(itemId);
      await load({ silent: true });
    }
  }

  async function decide(item, status) {
    await mutate(item.id, { status }, status === 'done' ? 'Решение принято' : 'Решение отклонено');
  }

  async function askFuture(item) {
    state.busy.add(item.id);
    paintFuture();
    try {
      const res = await api.post(`/api/rooms/${encodeURIComponent(roomId)}/backlog/${encodeURIComponent(item.id)}/ask`, {});
      const rootId = (res && (res.root_id || (res.request && res.request.id))) || null;
      toast('Задача создана', 'ok');
      if (rootId) navigate(requestHref(roomId, rootId));
      else ctx.refresh();
    } catch (err) {
      toast(err && err.message ? err.message : 'Не удалось создать задачу', 'danger');
    } finally {
      state.busy.delete(item.id);
      await load({ silent: true });
    }
  }

  /* ------------------------------------------------------------- загрузка */

  async function load({ silent = false } = {}) {
    if (disposed) return;
    const seq = ++loadSeq;
    // B14: заглушки в форме будущих карточек; появляются, только если ответ
    // задерживается (140 мс), и снимаются сразу, как пришли данные.
    let pending = [];
    if (!silent) {
      pending = [
        showSkeletonAfter(inboxHost, skeletonCards({ rows: 2, variant: 'question', lines: 2 })),
        showSkeletonAfter(stepsHost, skeletonRows(3)),
        showSkeletonAfter(futureHost, skeletonCards({ rows: 1, variant: 'card', lines: 1 })),
        showSkeletonAfter(agendaHost, skeletonRows(2)),
      ];
    }
    const dropSkeletons = () => {
      for (const s of pending) { try { s.cancel(); } catch { /* уже снят */ } }
      pending = [];
    };
    try {
      const data = await api.get(`/api/rooms/${encodeURIComponent(roomId)}/backlog`, { signal: abort.signal });
      let requests = state.requests;
      try {
        const list = await api.get(`/api/rooms/${encodeURIComponent(roomId)}/requests?limit=50`, { signal: abort.signal });
        requests = Array.isArray(list && list.items) ? list.items : [];
      } catch (err) {
        if (!silent || !state.requests.length) throw err;
      }

      const needsIds = requests
        .filter((s) => s && !s.archived && (s.needs_you || s.status === 'needs_you'))
        .map((s) => String(s.id));
      const key = needsIds.join(',');
      let blocked = state.blocked;
      let pauses = state.pauses || [];
      let approvals = state.approvals;
      if (key !== state.needsKey || (needsIds.length && Date.now() - detailsAt > 15000)) {
        detailsAt = Date.now();
        const details = [];
        for (const rid of needsIds) {
          try {
            details.push(await api.get(`/api/requests/${encodeURIComponent(rid)}`, { signal: abort.signal }));
          } catch { /* одна задача не должна ломать inbox */ }
        }
        blocked = blockedCards(details);
        // W29-P2 п.2: системные паузы сторожа — отдельно, в счётчик не входят.
        pauses = systemPauses(details);
        // W22-AP2: запросы разрешений — из тех же деталей (`detail.approvals`).
        approvals = collectApprovals(details);
      }
      if (disposed || seq !== loadSeq) return;

      state.data = data || { items: [], counts: {} };
      state.requests = requests;
      state.needsKey = key;
      state.blocked = blocked.filter((c) => !state.answered.has(c.task_id));
      state.pauses = pauses.filter((p) => !state.answered.has(p.task_id));
      state.approvals = approvals;
      state.error = null;
      state.offline = false;
      dropSkeletons();
      paintAll();
    } catch (err) {
      dropSkeletons();
      if (disposed || seq !== loadSeq || (err && err.name === 'AbortError')) return;
      if (!silent || !state.data) {
        state.error = err;
        paintError();
        if (!state.data) {
          inboxHost.replaceChildren();
          stepsHost.replaceChildren();
          futureHost.replaceChildren();
          agendaHost.replaceChildren();
          closedHost.replaceChildren();
        }
      } else {
        state.offline = true;
        paintError();
      }
    }
  }

  await load({ silent: false });

  poller = pollApi(() => load({ silent: true }), POLL_MS, {
    pauseHidden: true,
    immediate: false,
    onError: () => { /* ошибки уже показаны баннером */ },
  });

  return {
    unmount() {
      disposed = true;
      abort.abort();
      if (poller && typeof poller.stop === 'function') poller.stop();
      root.remove();
    },
  };
}
