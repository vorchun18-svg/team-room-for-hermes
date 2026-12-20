/**
 * request.js — страница запроса #/room/<id>/request/<root>.
 *
 * Верх страницы: шапка, этапы, предупреждения, крупный ответ с версиями,
 * проверка критика, встроенный отчёт, дерево работ, артефакты, хронология.
 * Справа — «От вас нужно»: шаги, вопросы к Михаилу, решения, будущие вопросы, фаза.
 *
 * Файл — каркас (данные, опрос, действия, сборка страницы); шапка и меню — в
 * request-header.js, ответ и версии — в request-answer.js, колонка «От вас нужно» —
 * в request-aside.js, общие помощники — в request-util.js.
 *
 * Блоки (2)(3)(5)(7)(8)(9)(10) приходят из соседних модулей
 * (request-parts.js, report-embed.js) через динамический import: пока файла
 * нет, страница работает без них. Своих копий этих блоков здесь нет.
 *
 * Данные — только через ctx.api. Живое обновление: ETag + сравнение JSON,
 * полная перерисовка только при изменении данных, ввод и фокус сохраняются.
 */

import { h, fromCount } from '../util.js';
import { icon } from '../icons.js';
import { poll as apiPoll } from '../api.js';
import { applyLivePatch, captureSnapshot, isEditing, stateSignature } from '../live-patch.js';
import { skeleton, confirmDialog, ensureCss } from '../ui.js';
import { firstLine, synthesisOf, versionsOf, latestVersion, safePart, requestErrorBanner, errorToast } from './request-util.js';
import { ensureProfileDirectory, applyViewer } from '../participant-label.js';
import { createHeader } from './request-header.js';
import { createAnswer } from './request-answer.js';
import { createAside } from './request-aside.js';
// W30-C: «Предложение руководителя» (разовая/объёмная задача) и проект «задача → подзадачи».
import { buildProposalCard, buildProjectBlock, buildParentNote } from './proposal-card.js';
import { buildTaskPlan } from './task-plan.js';   // W32-C1: блок «План» задачи
// W29-P2 п.4: постоянное поле «Написать руководителю / дать указание» внизу запроса.
import { mountReplyBar } from './request-reply.js';
// W29-P2: сколько карточек стоит — тот же расчёт, что у колонки и вкладки.
import { blockedCards } from './backlog-model.js';
import { createApprovals } from './approvals.js';
// W26-D2: один стор запроса — «одно действие — везде» (основной блок, колонка, лист).
import { requestStoreFor } from './request-store.js';
// W28-D7: замки действий и предел ожидания — один общий модуль (store.js).
import { withTimeout, locked, lockTimeout } from '../store.js';
import { mountThread } from './request-thread.js';
import { mountWorklog } from './request-worklog.js';
import { createSection, sectionDefaults, setAllSections } from './section-collapse.js';
// W31-B2 (дефекты 25, 30): независимая прокрутка колонок и блок статуса в шапке.
import { installColumnScroll } from './column-scroll.js';
// W33-X2 (Д63): точечное обновление — у каждого блока свой отпечаток данных.
import { createBlockCache } from './request-block-cache.js';
import { buildStatusBlock, openQuestionsOf } from './request-status.js';
import { isBrief, buildPlanCard } from './plan-req.js';
import { briefCrumbItems, requestTitle } from '../scope.js';
// W25-L1 (R5 §7.6): липкая панель действий свода — одна строка 40 px вверху.
import { buildSvodBar } from '../shell-svod-bar.js';
// W25-L2 (R5 §7.4): «Фокус» — свой режим внутри страницы; (R5 §7.9) плотность.
import { installFocusMode, buildFocusBar } from '../focus-mode.js';
import { installDensity } from '../density.js';
import { isTypingTarget } from '../hotkeys.js';
// W27-E3: якорь шага `?step=ns_…` — раскрыть и подсветить шаг, к которому пришли.
import { focusStepWhenReady, stepFromRoute } from './step-focus.js';
// W30-E: «Результаты агентов» — кто что сделал, вывод, файл, что осталось.
import { renderAgentResults } from './agent-results.js';
// W36-P1: метка «к этому пункту» живёт в памяти страницы — при входе в задачу
// её нет, при уходе она тоже не должна переехать в следующую задачу.
import { clearAnchor } from './message-point.js';
// Волна 38 (пакет P3): вопросы в основном поле, проект целиком, прерванная работа.
import { buildQuestionsBlock } from './w38-questions.js';
import { fetchInterrupted, buildInterruptedBanner } from './w38-interrupted.js';
import { newQuestionIds, waitingCountAll, projectModel } from './w38-model.js';
import { reactionQuestionsCard } from './w36-reaction.js';
import { notifyQuestion } from '../shell-features.js';
// 1.16.0: «Надзор руководителя» — что заметил/сделал/ждёт, закрытое с «Вернуть».
import { buildSupervisionBlock, supervisionModel } from './w39-supervision.js';

const FINAL = new Set(['done', 'failed']);
// WAVE17-P4: опрос реже, чем раньше (было 2 с): 304 по ETag дешёвый, но и он
// не нужен чаще, чем человек читает экран. Завершённый запрос — совсем редко.
const POLL_ACTIVE = 5000;
const POLL_IDLE = 30000;
// Отложенное обновление: пока печатают/диктуют, проверяем не чаще раза в 0,7 с.
const DEFER_CHECK_MS = 700;

/**
 * Подпись данных для сравнения «изменилось ли что-то на экране».
 * Реализация — в live-patch.js (`stateSignature`): heartbeat не считается
 * изменением, иначе страница перерисовывалась бы каждую минуту впустую.
 */
const signatureOf = stateSignature;

/* ──────────────────────────────────────────────────────────────── mount */

export async function mount(el, ctx) {
  await ensureCss('css/view-request.css');
  // W25-L2: поведение блоков, плотность и «Фокус» (R5 §7.2, §7.4, §7.9).
  await ensureCss('css/view-blocks.css');
  // Стили диалога нужны до первой отрисовки: иначе лента и поле ввода
  // появляются без своих размеров и прыгают при подключении стилей.
  await ensureCss('css/view-thread.css');
  // Проектный режим: плашка «Предложенная карта», крошка брифа, кнопка папки.
  await ensureCss('css/plan-req.css');
  // Волна 38 (P3): вопросы в основном поле, проект целиком, плашки лимитов.
  await ensureCss('css/w38.css');

  const rid = String(ctx.route?.id || ctx.params?.id || '');
  let roomId = String(ctx.route?.roomId || ctx.room?.id || '');
  clearAnchor();

  const root = h('div', { class: 'req' });
  el.replaceChildren(root);

  let detail = null;
  let error = null;
  let lastSig = '';
  let lastFetchAt = 0;
  let busy = false;
  let disposed = false;
  let poller = null;
  let parts = null;
  let reportEmbed = null;
  let taskMapMod = null;
  let partsCheckedAt = 0;
  let backlog = null; // Map<item_id, BacklogItem> | null
  let threadCtl = null; // { update, focus, destroy } — блок «Диалог по задаче» (монтируется один раз)
  let worklogCtl = null; // { update, destroy } — блок «Ход работы» (тоже монтируется один раз)
  let replyCtl = null; // { element, setBlocked, destroy } — поле «дать указание» внизу
  let room = null; // деталь комнаты: project_dir, title (для кнопки папки и крошки)
  let plan = null; // карта проекта комнаты (GET /api/rooms/{r}/plan)
  let planError = null;
  let planAt = 0;
  let launching = false; // идёт «Запустить всё»
  let briefTitle = ''; // название брифа — для крошки под-задачи
  // Волна 38 (Д113): прерванная работа комнаты и уведомление о новом вопросе.
  let interrupted = null;
  const seenQuestionIds = new Set();
  let questionsInit = false;
  // Волна 34 (K3): настройку имени владельца спрашиваем один раз за визит.
  let ownerSynced = false;

  const state = { version: null, askOpen: false, pipeOpen: false };
  // W34-G1 (P1-1): «Свод готов, а на экране его нет» — одна повторная сборка и
  // явная плашка вместо молчания. Сбрасывается, как только блок снова виден.
  let svodMissingRetried = false;
  const keepValues = new Map(); // data-keep → введённый текст
  const listeners = [];

  /* ── W33-X2 (Д63): точечное обновление страницы по отпечаткам блоков ───────
   *
   * Опрос каждые 5 с не должен пересобирать карту, «ТЗ и план», свод и колонку,
   * если их данные не изменились: иначе карта теряет масштаб и выбранный узел,
   * свод мигает, а несохранённый ввод рискует курсором. `blocks.take` сравнивает
   * отпечаток ДАННЫХ блока и возвращает прежний узел, когда он тот же; новый
   * строится только для изменившегося блока. Сравнение по данным, а не по DOM:
   * подписи «5 минут назад» пересборкой не считаются.
   */
  const blocks = createBlockCache();
  /**
   * Узел блока по отпечатку данных: `block('map', [detail.id], () => …)`.
   *
   * W34-G1 (P1-1): у каждого блока страницы есть ПОСТОЯННЫЙ ключ (`data-key`).
   * Сверка `live-patch` сопоставляет узлы по ключу, а не только по тегу: без него
   * появление одного блока (например, «Предложенная карта» приходит позже плана)
   * сдвигало соседние `<section>` — и «Свод» подменялся чужим блоком и исчезал.
   * «Бирка» кэша получает тот же ключ, поэтому живой узел возвращается на место.
   */
  function block(key, signature, build) {
    const el = blocks.slot(key, signature, build);
    if (el && typeof el.setAttribute === 'function') {
      try { el.setAttribute('data-key', 'blk-' + String(key)); } catch { /* не элемент */ }
    }
    return el;
  }
  /**
   * Страховка: если «бирка» всё же осталась в дереве (узел переехал вместе с
   * предком), ставим на её место живой блок. Обычно сверка оставляет прежний
   * узел сама — этот шаг ничего не делает.
   */
  function hydrateBlocks() {
    if (!root || typeof root.querySelectorAll !== 'function') return 0;
    let placed = 0;
    for (const holder of Array.from(root.querySelectorAll('[data-block-holder]'))) {
      const key = holder.getAttribute('data-block-holder');
      const live = blocks.node(key);
      if (!live || live === holder) continue;
      const parent = holder.parentNode;
      if (!parent) continue;
      try {
        if (typeof parent.replaceChild === 'function') parent.replaceChild(live, holder);
        else { parent.removeChild(holder); parent.appendChild(live); }
        placed += 1;
      } catch { /* оставим как есть: блок вернётся следующим опросом */ }
    }
    return placed;
  }
  /** Отпечаток выбранных полей детали: чужие изменения блок не пересобирают. */
  function sliceSig(keys) {
    const out = {};
    for (const key of keys) out[key] = detail ? detail[key] : null;
    return out;
  }
  /** Отпечаток дерева задач: id, статус и вердикт — всё, что видно в блоках. */
  function treeSig() {
    const list = (detail && Array.isArray(detail.tree)) ? detail.tree : [];
    return list.map((n) => [String((n && n.id) || ''), String((n && n.status) || ''),
      String((n && n.verdict) || '')]);
  }

  /* ── W25-L2: режим вида, «Фокус», плотность (R5 §7.4, §7.7, §7.9) ─────────
   *
   * Всё это ЧИТАЕТ контракт L1 (`data-layout`, `data-density`, `data-focus` на
   * `#app`) и ничего в оболочке не переписывает. Режим нужен здесь, потому что
   * умолчания блоков зависят от ширины вида (R5 §7.2), а ширина меняется без
   * перезагрузки: блоки пересчитываются по событию `teamroom:layout`.
   */
  const appEl = (typeof document !== 'undefined' && document.getElementById) ? document.getElementById('app') : null;
  /** Текущий режим вида: единственный источник — `data-layout` (layout-mode.js). */
  function layoutMode() {
    const live = (typeof document !== 'undefined' && document.getElementById) ? document.getElementById('app') : null;
    return String((live && live.dataset && live.dataset.layout) || 'm');
  }
  const focus = installFocusMode({
    app: appEl,
    route: { name: 'request', roomId: roomId, id: rid },
  });
  const density = installDensity({ app: appEl });
  /** Блоки этой страницы: `key → api createSection` (пересчёт умолчаний). */
  const sections = new Map();
  // WAVE17-P4: обновление, отложенное на время набора текста или диктовки.
  let pendingRender = false;
  let deferTimer = null;
  let deferredSince = 0;

  /* ── модули-соседи ─────────────────────────────────────────── */

  async function importIfExists(rel) {
    try {
      return await import(new URL(rel, import.meta.url).href);
    } catch (err) {
      // Файла ещё нет — страница работает без этого блока.
      console.warn('[request] модуль недоступен:', rel, err);
      return null;
    }
  }

  async function ensureParts() {
    if (parts && reportEmbed && taskMapMod) return;
    const now = Date.now();
    if (partsCheckedAt && now - partsCheckedAt < 20000) return;
    partsCheckedAt = now;
    const [p, r, m] = await Promise.all([
      parts ? parts : importIfExists('./request-parts.js'),
      reportEmbed ? reportEmbed : importIfExists('./report-embed.js'),
      // W32-D: «Карта задачи» — свой модуль, страница работает и без него.
      taskMapMod ? taskMapMod : importIfExists('./task-map.js'),
    ]);
    if (p) parts = p;
    if (r) reportEmbed = r;
    if (m) taskMapMod = m;
  }

  /* ── данные ───────────────────────────────────────────────── */

  async function loadBacklog() {
    if (!roomId) return;
    try {
      const res = await ctx.api.get(`/api/rooms/${encodeURIComponent(roomId)}/backlog`);
      const items = Array.isArray(res?.items) ? res.items : [];
      backlog = new Map(items.map((i) => [String(i.id), i]));
    } catch {
      backlog = null;
    }
  }

  /** Деталь комнаты: нужна папка проекта и название для крошки. Один раз на страницу. */
  async function loadRoom() {
    if (room || !roomId) return;
    try {
      room = await ctx.api.get(`/api/rooms/${encodeURIComponent(roomId)}`);
    } catch {
      room = null; // живём без папки проекта: кнопку не покажем
    }
  }

  /**
   * Карта проекта комнаты. Нет карты — сервер отвечает `{plan:null}`,
   * это не ошибка: плашка скажет «карты пока нет».
   */
  async function loadPlan(opts = {}) {
    if (!roomId) return;
    const { force = false } = opts;
    // Опрос не должен дёргать файл плана чаще раза в 5 секунд.
    if (!force && planAt && Date.now() - planAt < 5000) return;
    planAt = Date.now();
    try {
      const res = await ctx.api.get(`/api/rooms/${encodeURIComponent(roomId)}/plan`);
      plan = res && res.plan ? res.plan : (res && Array.isArray(res.streams) ? res : null);
      planError = null;
    } catch (err) {
      planError = err;
    }
  }

  /**
   * `[` / `]` — предыдущий / следующий запрос в комнате (R5 §7.8).
   *
   * Список берём из данных комнаты (`GET /api/rooms/{id}` → `requests`), которые
   * страница и так загружает ради папки проекта: отдельного запроса клавиша не
   * делает. Порядок — как в комнате (свежие сверху); на границе списка не
   * перескакиваем: «предыдущий» с первого и «следующий» с последнего ничего не
   * делают, чтобы не уводить человека в неожиданный запрос.
   *
   * @param {number} delta −1 предыдущий, +1 следующий
   * @returns {boolean} был ли переход
   */
  function stepRequest(delta) {
    const list = Array.isArray(room && room.requests) ? room.requests : [];
    const ids = list.map((r) => String((r && (r.id || r.root_id)) || '')).filter(Boolean);
    if (!ids.length) return false;
    const i = ids.indexOf(String(rid));
    if (i < 0) return false;
    const next = ids[i + (Number(delta) < 0 ? -1 : 1)];
    if (!next || next === rid) return false;
    if (typeof ctx.navigate === 'function') {
      ctx.navigate(`#/room/${encodeURIComponent(roomId)}/request/${encodeURIComponent(next)}`);
      return true;
    }
    return false;
  }

  /** «Запустить всё»: очередь направлений, дальше их ведёт сервер. */
  async function launchAll() {
    if (launching || !roomId) return;
    launching = true;
    render();
    try {
      await ctx.api.post(`/api/rooms/${encodeURIComponent(roomId)}/plan/approve`, { streams: 'all' });
      ctx.toast('Направления запущены — пойдут по очереди', 'ok');
      await loadPlan({ force: true });
      await refresh({ force: true, quiet: true });
    } catch (err) {
      ctx.toast((err && err.message) || 'Не удалось запустить направления', 'danger');
    } finally {
      launching = false;
      render();
    }
  }

  /**
   * Волна 34 (K3): подпись владельца из `GET /api/settings/owner`.
   * Один раз за визит: необязательная настройка не должна стоить лишних запросов.
   */
  async function syncOwnerName() {
    ownerSynced = true;
    if (!ctx.api || typeof ctx.api.get !== 'function') return;
    try {
      const payload = await ctx.api.get('/api/settings/owner');
      if (payload && payload.viewer) { applyViewer(payload); render(); }
    } catch { /* старая версия сервера — остаёмся на «Вы» */ }
  }

  async function refresh(opts = {}) {
    if (disposed) return;
    const { force = false, initial = false, quiet = false, fromPoll = false } = opts;
    let res;
    try {
      res = await ctx.api.get(
        `/api/requests/${encodeURIComponent(rid)}`,
        // Без детали (первая отрисовка) условный GET недопустим: ETag мог
        // остаться от прошлого визита, а 304 не даёт тела для render().
        (force || initial || !detail) ? undefined : { etag: true },
      );
    } catch (err) {
      if (initial || !detail) { error = err; render(); }
      else if (!quiet) errorToast(ctx, err, 'Не удалось обновить задачу');
      return;
    }
    lastFetchAt = Date.now();
    if (!res || res.notModified) return;

    // Волна 34 (K3): подпись владельца — `viewer.name` с сервера, по умолчанию «Вы».
    // Внутренний id `mikhail` не меняется, меняется только то, что видит человек.
    // Применяем ДО сравнения отпечатка: смена имени — тоже изменение экрана.
    try { applyViewer(res); } catch { /* старая деталь без viewer */ }
    // Имени в самой детали может не быть (старый сервер) или ETag не изменился
    // при смене настройки — один раз за визит спрашиваем настройку отдельно.
    if (initial && !ownerSynced) syncOwnerName();

    const sig = signatureOf(res);
    if (sig === lastSig) return;
    lastSig = sig;
    const prev = detail;
    detail = res;
    // Волна 38 (Д110): новый вопрос — всплывающее уведомление (если разрешено).
    try {
      const qModel = newQuestionIds(Array.from(seenQuestionIds), Array.isArray(detail.questions_open) ? detail.questions_open : []);
      for (const id of qModel.ids) seenQuestionIds.add(id);
      if (questionsInit && qModel.fresh.length) {
        const first = qModel.fresh[0] || {};
        notifyQuestion(
          'Новый вопрос по задаче',
          (detail.title_short || detail.title || 'Задача') + ': '
            + String(first.text || 'Нужен ваш ответ').slice(0, 140));
      }
      questionsInit = true;
    } catch { /* уведомление не критично */ }
    // W26-D2: сервер — единственный источник истины; стор получает ту же деталь,
    // что и страница (без лишнего события: страница и так перерисовывается).
    try { store.setDetail(res, { source: 'page', quiet: true, force: false }); } catch { /* старый ответ */ }
    error = null;
    if (!roomId && detail.room) roomId = String(detail.room);

    // Пользователь листал последнюю версию — остаёмся на последней.
    const s = synthesisOf(detail);
    const latest = latestVersion(s);
    if (state.version == null || state.version > latest) state.version = null;
    if (prev && typeof state.version === 'number' && !versionsOf(s).some((v) => v.version === state.version)) {
      state.version = null;
    }

    if (initial || force) {
      await loadBacklog();
      await loadRoom();
      // Волна 38 (Д113): прерванная работа комнаты — фоном, страница не ждёт.
      Promise.resolve(fetchInterrupted(ctx.api, roomId)).then((inter) => {
        if (disposed) return;
        const changed = JSON.stringify(inter) !== JSON.stringify(interrupted);
        interrupted = inter;
        if (changed && inter && Number(inter.count) > 0) render({ deferIfEditing: true });
      }).catch(() => {});
      // WAVE13 §11: подписи участников в дереве и чипах — из общего справочника
      // (один запрос на страницу, из памяти; без него покажем роль, как раньше).
      await ensureProfileDirectory(ctx.api);
    }
    // Брифу нужна карта для плашки, направлению — для крошки «Бриф › Направление».
    if (isBrief(detail) || (detail && detail.plan_link)) await loadPlan({ force: initial || force });
    // Название брифа для крошки: сервер отдаёт только id брифа, название — из запроса.
    const briefRoot = (detail && detail.plan_link && (detail.plan_link.brief_root_id
      || (plan && plan.brief_root_id))) || '';
    if (briefRoot && !briefTitle) {
      requestTitle(ctx.api, briefRoot).then((title) => {
        if (title && title !== briefTitle && !disposed) { briefTitle = title; render(); }
      }).catch(() => { /* крошка останется без названия — это не мешает */ });
    }
    // Опрос не перебивает набор текста и диктовку: обновимся, когда закончат.
    render({ deferIfEditing: fromPoll });
  }

  async function tick() {
    if (disposed || busy) return;
    const before = Boolean(parts || reportEmbed);
    await ensureParts();
    if (!before && (parts || reportEmbed)) render({ deferIfEditing: true });
    const active = detail ? !FINAL.has(detail.status) : true;
    // Завершённый запрос нечего опрашивать каждые 5 секунд — реже.
    if (poller && typeof poller.setDelay === 'function') poller.setDelay(active ? POLL_ACTIVE : POLL_IDLE);
    if (!active && Date.now() - lastFetchAt < POLL_IDLE) return;
    await refresh({ quiet: true, fromPoll: true });
  }

  /* ── действия ─────────────────────────────────────────────── */

  async function runAction(action, body, opts = {}) {
    // W28-D7: busy не «глотает» нажатие молча и не остаётся поднятым навсегда.
    // Раньше нажатие при busy просто возвращало null (кнопка выглядела живой,
    // но не отвечала), а зависший запрос держал busy до перезагрузки страницы.
    if (busy) {
      ctx.toast('Предыдущее действие ещё выполняется — подождите пару секунд', 'warn');
      return null;
    }
    busy = true;
    try {
      const res = await withTimeout(
        ctx.api.post(`/api/requests/${encodeURIComponent(rid)}/actions`, { action, ...(body || {}) }),
        lockTimeout(), 'Действие по задаче');
      if (opts.toast) ctx.toast(opts.toast, opts.kind || 'ok');
      await refresh({ force: true });
      return res;
    } catch (err) {
      ctx.toast(err?.message || 'Действие не выполнено', 'danger');
      return null;
    } finally {
      busy = false;
    }
  }

  async function cloneRequest() {
    if (busy) { ctx.toast('Предыдущее действие ещё выполняется — подождите пару секунд', 'warn'); return; }
    busy = true;
    try {
      const res = await withTimeout(
        ctx.api.post(`/api/requests/${encodeURIComponent(rid)}/actions`, { action: 'clone' }),
        lockTimeout(), 'Копирование задачи');
      ctx.toast('Копия задачи создана', 'ok');
      if (res?.root_id) ctx.navigate(`#/room/${encodeURIComponent(roomId)}/request/${encodeURIComponent(res.root_id)}`);
      else await refresh({ force: true });
    } catch (err) {
      ctx.toast(err?.message || 'Не удалось клонировать задачу', 'danger');
    } finally {
      busy = false;
    }
  }

  async function decompose(btn) {
    const ok = await confirmDialog({
      title: 'Разложить задачу сейчас?',
      text: 'Это запустит модель-разборщика и потратит токены. Обычно руководитель комнаты разбирает задачу сам — действие нужно, только если работа не началась.',
      confirmLabel: 'Разложить',
      cancelLabel: 'Отмена',
    });
    if (!ok) return;
    // W28-D7: разблокировка под общим замком — иначе кнопка «Разложить» оставалась
    // выключенной, если запрос не ответил.
    await locked(btn, () => runAction('decompose', {},
      { toast: 'Разбор запущен — это может занять пару минут' }),
    { label: 'Разбор задачи' });
  }

  /**
   * W31-B2 (дефект 30): смена статуса задачи из окна задачи.
   *
   * То же действие, что у доски и перетаскивания (контракт волны 31):
   * `POST /api/requests/{id}/actions {action:'move', to, comment?, confirm?}`.
   * При открытых вопросах сервер отвечает `{needs_confirm:true, open_questions:N}` —
   * возвращаем ответ как есть, решение о подтверждении принимает блок статуса.
   *
   * @param {'new'|'working'|'review'|'done'} to
   * @param {{comment?: string, confirm?: boolean}} [opts]
   * @returns {Promise<object>} ответ сервера (`{ok}` / `{needs_confirm}`) или `{ok:false,message}`
   */
  async function moveTask(to, opts = {}) {
    const o = opts || {};
    const body = { action: 'move', to: String(to || '') };
    if (o.comment) body.comment = String(o.comment);
    if (o.confirm === true) body.confirm = true;
    try {
      const res = await withTimeout(
        ctx.api.post(`/api/requests/${encodeURIComponent(rid)}/actions`, body),
        lockTimeout(), 'Смена статуса задачи');
      if (res && res.needs_confirm) return res;
      const WORD = { working: 'Задача снова в работе', review: 'Задача на проверке', done: 'Задача принята' };
      if (typeof ctx.toast === 'function') ctx.toast(WORD[to] || 'Статус задачи изменён', 'ok');
      await refresh({ force: true });
      return res || { ok: true };
    } catch (err) {
      const details = (err && (err.details || err.detail)) || null;
      // 409 «есть открытые вопросы» — это не ошибка, а вопрос человеку.
      if (details && details.needs_confirm) return details;
      return { ok: false, message: (err && err.message) || 'Не удалось изменить статус задачи' };
    }
  }

  /* ── блоки страницы: шапка и меню, ответ, колонка «От вас нужно» ───────────── */
  // Общий контекст для модулей request-header/answer/aside: изменяемые
  // detail / roomId / backlog читаются через геттеры, остальное — стабильные ссылки.
  // W26-D2: стор создаётся ДО мест, которые его показывают: и основной блок, и
  // правая колонка получают один и тот же объект (`R.store`).
  const store = requestStoreFor(rid, {
    api: ctx && ctx.api,
    roomId,
    detail,
    refresh: (o) => refresh(o),
  });
  const R = {
    ctx, rid, root, state, keepValues, store,
    get roomId() { return roomId; },
    get detail() { return detail; },
    get backlog() { return backlog; },
    refresh, render, runAction, cloneRequest, decompose, moveTask,
    // «Добавить сообщение руководителю» из меню «Действия» — фокус в поле
    // «Сообщение по задаче» внизу страницы (волна 36: поле одно).
    focusThread() {
      try {
        if (threadCtl && typeof threadCtl.focus === 'function') threadCtl.focus();
      } catch (err) { console.warn('[request] диалог:', err); }
    },
  };
  const header = createHeader(R);
  const answer = createAnswer(R);
  const { buildAnswer } = answer;
  const { buildAside } = createAside(R);
  // W22-AP2: «Разрешения агентам» — блок под ответом руководителя.
  const approvalsUI = createApprovals(R);

  /* ── сборка страницы ──────────────────────────────────────── */

  /**
   * «Запрос» вверху страницы: сворачивается тем же общим компонентом (У-1),
   * что «Диалог», «Дерево работ» и «Артефакты» — одна стрелка, одно поведение.
   * По умолчанию свёрнут (как было); в заголовке — первая строка запроса.
   */
  function askBlock() {
    if (!detail.text) return null;
    const defaults = sectionDefaults(detail, { layout: layoutMode() });
    const sec = createSection({
      key: 'ask',
      requestId: rid,
      title: 'Задача',
      titleClass: 'req-ask__label',
      defaultOpen: defaults.ask,
      card: false,
      className: 'req-ask',
      content: () => h('div', { class: 'req-ask__text' }, detail.text),
    });
    sections.set('ask', sec);
    // Превью первой строки — как было: в заголовке, справа от подписи.
    sec.extra.appendChild(h('span', { class: 'req-ask__preview', title: firstLine(detail.text) }, firstLine(detail.text)));
    return sec.element;
  }

  /**
   * W25-L2: пересчитать умолчания блоков под текущую ширину вида (R5 §7.2, §7.7).
   *
   * Что делает: берёт режим из `data-layout` (единственный источник, L1), считает
   * умолчания одной функцией `sectionDefaults` и применяет их к блокам, где
   * человек ещё не выбирал сам. Плюс переставляет «Диалог» в лист снизу на
   * узком виде (`data-sheet`).
   *
   * «Состояние переживает смену ширины» (R5 §9 п. 18) — именно потому, что
   * `applyDefault` уважает явный выбор и ничего в него не пишет.
   *
   * @returns {{mode: string, changed: number}}
   */
  function applyLayout() {
    const mode = layoutMode();
    const s = synthesisOf(detail || {});
    const defaults = sectionDefaults(detail, { layout: mode, version: latestVersion(s) });
    let changed = 0;
    for (const [key, sec] of sections) {
      if (defaults[key] === undefined) continue;
      const before = sec.isOpen();
      const after = sec.applyDefault(defaults[key]);
      if (before !== after) changed += 1;
    }
    // «Диалог по запросу» на узком виде открывается листом снизу (R5 §7.2).
    const threadEl = (root.querySelector ? root.querySelector('.req-thread') : null);
    if (threadEl) {
      if (mode === 'm' || mode === 's' || mode === 'xs') threadEl.setAttribute('data-sheet', '1');
      else threadEl.removeAttribute('data-sheet');
    }
    return { mode, changed };
  }

  /**
   * Линейка этапов: у завершённых и упавших — одна тихая строка с раскрытием,
   * у идущих — развёрнута. Внутренний заголовок карточки скрыт (CSS).
   * @returns {HTMLElement|null}
   */
  function pipelineBlock() {
    const card = safePart('renderPipeline', parts?.renderPipeline, detail);
    if (!card) return null;

    const final = FINAL.has(String(detail.status || ''));
    const p = detail.progress || {};
    const total = Number(p.total || 0);
    const done = Number(p.done || 0);
    // Волна 38 (Д111): «Этапы» — тот же сворачиваемый блок с памятью состояния.
    const sec = createSection({
      key: 'pipeline',
      requestId: rid,
      title: 'Этапы',
      hint: 'Путь задачи: разбор → работа → критик → сводка → готово',
      defaultOpen: !final,
      card: false,
      className: 'req-fold req-fold--pipeline',
      attrs: { 'data-fold': 'pipeline', 'data-key': 'blk-fold-pipeline' },
      summary: total ? [{ text: fromCount(done, total, ['этап', 'этапа', 'этапов']), tone: done >= total ? 'ok' : 'muted' }] : [],
      content: () => [card],
    });
    sections.set('pipeline', sec);
    return sec.element;
  }

  /** Кнопки «Свернуть всё / Развернуть всё» — один общий механизм (Д111). */
  function foldControls() {
    const collapse = h('button', {
      class: 'btn btn--ghost btn--sm', type: 'button', 'data-action': 'collapse-all',
      title: 'Свернуть все блоки задачи — состояние запомнится',
    }, icon('chevron-up', { size: 12 }), 'Свернуть всё');
    const expand = h('button', {
      class: 'btn btn--ghost btn--sm', type: 'button', 'data-action': 'expand-all',
      title: 'Развернуть все блоки задачи — состояние запомнится',
    }, icon('chevron-down', { size: 12 }), 'Развернуть всё');
    collapse.addEventListener('click', () => { setAllSections(false, { requestId: rid }); });
    expand.addEventListener('click', () => { setAllSections(true, { requestId: rid }); });
    return h('div', { class: 'w38-folds', role: 'group', 'aria-label': 'Сворачивание блоков задачи' },
      h('span', { class: 'w38-folds__label' }, 'Блоки задачи'), collapse, expand);
  }

  /** Проблемы «Контроля модели»: есть ли что чинить (Д111 — без проблем свёрнут). */
  function modelGuardFacts(d) {
    const events = Array.isArray(d && d.model_guard) ? d.model_guard.filter(Boolean) : [];
    const bad = events.filter((ev) => !['fixed', 'resumed', 'model_changed'].includes(String(ev && ev.kind || '')));
    const fixed = events.filter((ev) => String(ev && ev.kind || '') === 'fixed').length;
    const chips = [];
    if (bad.length) chips.push({ text: 'требует внимания: ' + bad.length, tone: 'warn' });
    else if (events.length) chips.push({ text: 'без проблем', tone: 'ok' });
    if (fixed) chips.push({ text: 'исправлено: ' + fixed, tone: 'muted' });
    return { events, problems: bad.length, chips };
  }

  /**
   * Крошка под-запроса направления: `Комната › Бриф › Направление`.
   * `plan_link` приходит только у под-запросов проектного режима; название
   * брифа и его id — из карты комнаты (если сервер их прислал) или из ссылки.
   * @returns {HTMLElement|null}
   */
  function briefCrumbsBlock() {
    const link = detail && detail.plan_link;
    if (!link || typeof link !== 'object') return null;
    const items = briefCrumbItems({
      roomId,
      roomTitle: (room && (room.title || room.name)) || '',
      briefRootId: link.brief_root_id || (plan && plan.brief_root_id) || '',
      briefTitle: link.brief_title || briefTitle || (plan && plan.brief_title) || '',
      streamTitle: link.title,
    });
    if (!items.length) return null;

    const nav = h('nav', { class: 'req-scope-crumbs', 'aria-label': 'Где вы находитесь' });
    items.forEach((item, i) => {
      if (i) nav.appendChild(h('span', { class: 'req-scope-crumbs__sep', 'aria-hidden': 'true' }, '›'));
      if (item.href && !item.current) {
        nav.appendChild(h('a', { class: 'req-scope-crumbs__link', href: item.href, title: item.text }, item.text));
      } else {
        nav.appendChild(h('span', { 'aria-current': item.current ? 'page' : null }, item.text));
      }
    });
    return nav;
  }

  /**
   * Плашка «Предложенная карта» — только на странице брифа проекта.
   * До первой загрузки карты плашку не рисуем: иначе на секунду мелькает
   * «направлений ещё нет» у брифа, у которого карта уже есть.
   * @returns {HTMLElement|null}
   */
  function planBlock() {
    if (!detail || !isBrief(detail) || !planAt) return null;
    return buildPlanCard({
      plan,
      roomId,
      error: planError,
      launching,
      onLaunchAll: launchAll,
      onRetry: () => { loadPlan({ force: true }).then(() => render()); },
    });
  }

  /**
   * W29-P4: плашка архивного запроса. Экран в режиме чтения: работа остановлена,
   * действия, которые будят агентов, скрыты; единственное действие — «Вернуть».
   */
  function archiveBanner() {
    const btn = h('button', { class: 'btn btn--primary btn--sm', type: 'button' },
      icon('debug-restart', { size: 13 }), 'Вернуть из архива');
    btn.addEventListener('click', () => runAction('unarchive', {},
      { toast: 'Задача возвращена — она снова в списке задач' }));
    const listBtn = h('a', {
      class: 'btn btn--secondary btn--sm',
      href: `#/room/${encodeURIComponent(roomId)}/archive`,
    }, icon('archive', { size: 13 }), 'Все в архиве');
    return h('div', { class: 'banner req-archived-banner', role: 'status' },
      icon('archive', { size: 16 }),
      h('div', { class: 'banner__text' },
        h('div', { class: 'req-archived-banner__title' }, 'Задача в архиве — работа остановлена'),
        h('div', { class: 'small muted' },
          'Новые вопросы и обновления ответа не появляются, задачи не запускаются. ',
          'Ответ, решения и файлы сохранены. Вернуть можно в любой момент — модели при этом не запустятся.')),
      h('div', { class: 'req-archived-banner__actions' }, btn, listBtn));
  }

  /**
   * W31-B2 (дефект 26): единое сворачивание ВСЕХ блоков задачи.
   *
   * «Свод», «Разрешения агентам» и «Проверка критика» собирались без стрелки
   * (решение Михаила 11.11 «Свод всегда открыт» отменено дефектом 26). Здесь они
   * получают ТОТ ЖЕ компонент, что «Диалог», «Ход работы», «Дерево работ» и
   * «Файлы»: одна стрелка, `aria-expanded`, ленивая сборка и запоминание выбора
   * на задачу (`request-tree-state.js`). «Хронологию» не трогаем — так решено.
   *
   * Свою шапку блока при этом прячем (CSS `[data-fold] …__head`): два заголовка
   * «Свод» один под другим не нужны, а краткая суть (версия, счётчик, состояние
   * критика) переезжает в чипы общего заголовка.
   *
   * @param {HTMLElement|null} child готовый блок страницы (`.card …`)
   * @param {{key:string, title:string, hint?:string, summary?:Array, defaultOpen?:boolean,
   *          className?:string}} opts
   * @returns {HTMLElement|null}
   */
  function foldBlock(child, opts = {}) {
    if (!child) return null;
    const o = opts || {};
    const key = String(o.key || 'block');
    const defaults = sectionDefaults(detail, { layout: layoutMode() });
    const sec = createSection({
      key,
      requestId: rid,
      title: o.title || '',
      hint: o.hint || null,
      defaultOpen: o.defaultOpen === undefined ? defaults[key] === true : o.defaultOpen === true,
      card: false,
      className: 'req-fold req-fold--' + key + (o.className ? ' ' + o.className : ''),
      attrs: { 'data-fold': key, 'data-key': 'blk-fold-' + key },
      summary: o.summary || [],
      content: () => [child],
    });
    sections.set(key, sec);
    return sec.element;
  }

  /** Краткая суть «Проверки критика» одним чипом (состояние или вердикт). */
  function criticChip(detail) {
    const c = (detail && detail.critic && typeof detail.critic === 'object') ? detail.critic : null;
    if (!c) return [];
    const state = String(c.state || '');
    const VERDICT = { approve: 'одобрено', revise: 'на доработке', rethink: 'переделать', ship: 'можно отдавать' };
    const STATE = {
      waiting: 'ждёт проверки', reviewing: 'проверяет', revising: 'идёт доработка',
      approved: 'одобрено', issues: 'есть замечания', paused: 'на паузе',
      stopped: 'остановлена', failed: 'ошибка', idle: 'ждёт', off: 'выключена',
    };
    const tag = String(c.verdict || '');
    const text = STATE[state] || VERDICT[tag] || '';
    if (!text) return [];
    const tone = state === 'issues' || state === 'stopped' || state === 'failed' ? 'warn'
      : (state === 'approved' || tag === 'approve') ? 'ok' : 'muted';
    return [{ text, tone }];
  }

  /** Сколько разрешений ждёт решения — для чипа и умолчания блока. */
  function approvalsWaiting(detail) {
    const list = Array.isArray(detail && detail.approvals) ? detail.approvals : [];
    let n = 0;
    for (const a of list) {
      if (!a || typeof a !== 'object') continue;
      const state = String(a.state || 'pending');
      if ((state === 'pending' || state === '') && Array.isArray(a.actions) && a.actions.length) n += 1;
      else if ((state === 'pending' || state === '') && !a.actions) n += 1;
    }
    return n;
  }

  /**
   * W34-G1 (P1-1): свод обязателен, когда сервер говорит `synthesis.state=ready`.
   *
   * Почему проверка в DOM, а не по данным: блок могли съесть не данные, а сверка
   * страницы (так и случилось — «бирки» кэша без ключа сдвигали `<section>`).
   * Поэтому после каждой перерисовки смотрим, на месте ли `#answer`; если нет —
   * ОДИН раз пересобираем блок, а если и это не помогло, показываем человеку
   * явную плашку с кнопкой. Молча пропавший свод — дефект, а не «нет данных».
   *
   * @returns {boolean} виден ли свод (или он не требуется)
   */
  function ensureSvodShown() {
    const s = synthesisOf(detail || {});
    const ready = String(s && s.state || '') === 'ready'
      && Boolean(s.text_md || (versionsOf(s) || []).length > 1);
    if (!ready) { svodMissingRetried = false; return true; }
    const shown = root.querySelector('#answer') || root.querySelector('.req-fold--svod');
    if (shown) { svodMissingRetried = false; return true; }
    if (!svodMissingRetried) {
      svodMissingRetried = true;
      try { blocks.drop('svod'); } catch { /* кэш уже пуст */ }
      render();
      return false;
    }
    showSvodMissingNotice();
    return false;
  }

  /** Плашка «свод готов, но не показан» с повторной сборкой (P1-1). */
  function showSvodMissingNotice() {
    const main = root.querySelector ? root.querySelector('.req__main') : null;
    if (!main || main.querySelector('[data-svod-missing]')) return;
    const version = Number((synthesisOf(detail || {}) || {}).version) || 0;
    const retry = h('button', {
      class: 'btn btn--secondary btn--sm', type: 'button', 'data-action': 'svod-retry',
    }, 'Показать свод');
    retry.addEventListener('click', () => {
      svodMissingRetried = false;
      try { blocks.drop('svod'); } catch { /* кэш уже пуст */ }
      render();
      setTimeout(() => { try { ensureSvodShown(); } catch { /* покажем плашку */ } }, 0);
    });
    main.insertBefore(h('div', {
      class: 'banner banner--warn req-svod-missing', role: 'status', 'data-svod-missing': '1',
    },
    icon('warning', { size: 14 }),
    h('div', { class: 'banner__text' },
      h('div', null, 'Свод' + (version ? ' версии ' + version : '') + ' готов, но на странице его нет.'),
      h('div', { class: 'small muted' },
        'Данные не потеряны — это сбой показа. Нажмите кнопку: блок соберётся заново.')),
    retry), main.firstChild || null);
  }

  function buildPage() {
    if (!rid) {
      return h('div', { class: 'req' }, requestErrorBanner(new Error('В адресе нет идентификатора задачи'), null));
    }
    if (!detail) {
      if (error) {
        return h('div', { class: 'req' },
          h('div', { class: 'req__crumb' }, h('a', { href: `#/room/${encodeURIComponent(roomId)}/composer` }, icon('arrow-left', { size: 12 }), 'К задачам')),
          requestErrorBanner(error, () => refresh({ force: true, initial: true })));
      }
      return h('div', { class: 'req' },
        h('div', { class: 'req__head' },
          h('div', { class: 'skeleton skeleton--title' }),
          h('div', { class: 'skeleton skeleton--short' })),
        h('div', { class: 'card req-answer' }, skeleton(6)));
    }

   
    const page = h('div', { class: 'req' + (detail.archived ? ' req--archived' : '') });
    // Под-запрос направления: сначала путь «Комната › Бриф › Направление».
    const crumbs = briefCrumbsBlock();
    if (crumbs) page.append(crumbs);
    page.append(header.buildHeader());
    // W29-P4: архивный запрос — режим чтения. Плашка объясняет, что работа
    // остановлена, и даёт единственное действие — «Вернуть из архива».
    if (detail.archived) page.append(archiveBanner());
    // W25-L1 (R5 §7.6): одна строка действий свода, липнет к верху прокрутки.
    // W25.5: здесь же единственное место управления — переключатель версий и
    // пометка «актуально» (в карточке их больше нет). Кнопки панели нажимают
    // кнопки карточки свода (одна реализация действия), меню «Ещё ▾» — тот же
    // `exportGroup`, что и внизу карточки (волна 24).
    // Пока свода нет — панели нет: пустая строка не нужна.
    const svodBar = buildSvodBar({
      ctx,
      rid,
      getDetail: () => detail,
      root: page,
      getVersion: () => Number(state.version) || 0,
      onVersion: (n) => answer.setVersion(n),
      onRefresh: () => answer.refreshSvod(),
    });
    if (svodBar) page.append(svodBar);
    // W25-L2 (R5 §7.4): тонкая строка «Фокуса» — видна только при `data-focus="on"`.
    const focusBar = buildFocusBar({
      total: Array.isArray(detail.questions_open)
        ? detail.questions_open.filter((q) => q && typeof q === 'object').length
        : (Array.isArray(detail.open_questions) ? detail.open_questions : [])
          .filter((q) => q && !q.answered && !q.dismissed && !q.gate_hidden).length,
      onExit: () => { focus.off(); },
    });
    if (focusBar) page.append(focusBar);

    const pipeline = pipelineBlock();
    if (pipeline) page.append(pipeline);
    const warnings = safePart('renderWarnings', parts?.renderWarnings, detail);
    if (warnings) page.append(warnings);
    // Волна 38 (Д113): «Работа прервалась: N» — над основным полем, заметно.
    if (interrupted && Number(interrupted.count) > 0) {
      const banner = buildInterruptedBanner({
        payload: interrupted,
        requestId: rid,
        api: ctx.api,
        toast: ctx.toast,
        refresh: (opts) => refresh(opts || { force: true }),
      });
      if (banner) page.append(banner);
    }

   
    const main = h('div', { class: 'req__main', 'data-scroll-key': 'request-main' });
    // Волна 38 (Д111): «Свернуть всё / Развернуть всё» — одна строка над блоками.
    main.append(foldControls());
    // Волна 38 (Д101/Д110): вопросы и «что ждёт вас» — В ОСНОВНОМ поле, вверху,
    // крупно: вопрос, пояснение, варианты, рекомендация, кнопка. Автозакрытые —
    // отдельной строкой с «Вернуть»; лимиты и действия владельцу — плашками.
    const w38Top = block('w38-top', sliceSig([
      'questions_open', 'questions_closed_auto', 'questions_summary',
      'needs_you_items', 'needs_you_count', 'needs_you_blocked', 'blocked_waiting', 'limits',
      'decisions', 'next_steps', 'approvals', 'subtasks', 'accepted', 'archived', 'title',
    ]), () => buildQuestionsBlock(detail, {
      requestId: rid, roomId, api: ctx.api, toast: ctx.toast, refresh, keepValues, room,
    }));
    if (w38Top) main.append(w38Top);
    // W36-P3: вопросы руководителя из реакции на сообщения — тоже в основном поле.
    if (Array.isArray(detail.questions_open)) {
      const reactionQs = reactionQuestionsCard(detail);
      if (reactionQs) main.append(reactionQs);
    }
    const ask = block('ask', detail.text, askBlock);
    if (ask) main.append(ask);
    // W30-C: «Часть проекта: <родитель>» — сначала где мы, потом решение.
    const parentNote = buildParentNote({
      project: detail.project,
      parent_id: detail.parent_id,
      parent: detail.parent,
      parentTitle: (detail.parent && detail.parent.title) || detail.parent_title || '',
      roomId,
    });
    if (parentNote) main.append(parentNote);
    // W30-C: «Предложение руководителя» — решение человека до всего остального:
    // разовая задача («Согласен / Не согласен / Свой вариант») или ветки-подзадачи
    // с «Да / Нет / Свой вариант» и общими кнопками внизу.
    const proposalCard = block('proposal', detail.proposal, () => buildProposalCard({
      proposal: detail.proposal,
      roomId,
      requestId: rid,
      api: ctx && ctx.api,
      toast: ctx && ctx.toast,
      refresh: (opts) => refresh(opts),
      keepValues,
    }));
    if (proposalCard) main.append(proposalCard);
    // W32-C1: «План» задачи — сворачиваемый блок с пунктами и ветками; пока план
    // не согласован, работа не начинается (Д36, Д45, Д43, Д40).
    // W33-X2: отпечаток — план и ТЗ; смена только ленты или колонки блок не
    // пересобирает (иначе слетали раскрытые пункты и введённый текст).
    const taskPlan = block('plan', sliceSig(['plan', 'spec']), () => buildTaskPlan({
      detail, roomId, requestId: rid, api: ctx && ctx.api, toast: ctx && ctx.toast,
      refresh: (opts) => refresh(opts),
      rooms: (ctx && ctx.store && typeof ctx.store.get === 'function' && ctx.store.get('rooms')) || [],
    }));
    if (taskPlan) main.append(taskPlan);
    // W30-C: у родителя — блок «Подзадачи» (название, стадия, исполнитель,
    // результат, ссылка). Волна 38 (Д115): источник K2 — `detail.subtasks`.
    const projectBlock = block('project', [detail.project, detail.subtasks, detail.subtasks_summary],
      () => buildProjectBlock({
        project: detail.project, subtasks: detail.subtasks,
        subtasksSummary: detail.subtasks_summary, roomId, requestId: rid,
      }));
    if (projectBlock) {
      // Волна 38 (Д111): блок «Подзадачи» тоже сворачивается общим компонентом;
      // внутренняя шапка прячется CSS (ссылка «Проект целиком» есть в шапке задачи).
      const subN = Array.isArray(detail.subtasks) ? detail.subtasks.length : 0;
      const subDone = (detail.subtasks_summary && Number(detail.subtasks_summary.done)) || 0;
      const folded = foldBlock(projectBlock, {
        key: 'project', title: 'Подзадачи',
        hint: 'Задачи проекта: статус, исполнитель, результат и блокировки',
        defaultOpen: true,
        summary: subN ? [{ text: 'собрано ' + subDone + ' из ' + subN, tone: 'muted' }] : [],
      });
      main.append(folded || projectBlock);
    }
    // Бриф: карта направлений сразу под запросом, до ответа руководителя.
    const planCard = block('brief-plan', [plan, (planError && planError.message) || '', launching,
      planAt ? 1 : 0], planBlock);
    if (planCard) main.append(planCard);
    // W31-B2 (дефект 26): «Свод» сворачивается тем же общим заголовком, что и
    // остальные блоки. «Хронологию» не трогаем (решение в очереди).
    // W33-X2 (Д63): у свода свой отпечаток — текст свода, версия, состояние
    // критика, картина и замечания (пакеты C2/S2). Пока они те же, узел свода
    // не пересобирается: поле замечаний и выбранная версия остаются на месте.
    const answerCard = block('svod', [synthesisOf(detail || {}), detail.status, detail.critic,
      state.version, detail.picture, detail.spec, treeSig(),
      layoutMode()], buildAnswer);
    const svodBlock = foldBlock(answerCard, {
      key: 'svod',
      title: 'Свод',
      hint: 'Ответ команды: что сделано и что из этого следует',
      defaultOpen: true,
      summary: (synthesisOf(detail || {}).legacy ? [{ text: 'старый формат', tone: 'muted' }] : []),
    });
    if (svodBlock || answerCard) main.append(svodBlock || answerCard);
    // W30-E: «Результаты агентов» — сразу под «Сводом»: кто что изучил/сделал,
    // вывод 2–3 строки, файл с путём и «что осталось». Раньше это тонуло в ленте.
    // Раскрыто на широком виде; на узком — строка со счётчиками (выбор человека
    // помнит `createSection`).
    const agentResults = block('agent-results', [detail.agent_results, layoutMode()],
      () => safePart('renderAgentResults', renderAgentResults, detail, ctx, {
        room,
        roomId,
        defaultOpen: layoutMode() === 'xl' || layoutMode() === 'l',
      }));
    if (agentResults) main.append(agentResults);
    // W29-P4: у архивного запроса «Разрешения», «Контроль моделей», «Диалог»,
    // «Ход работы» и поле внизу не показываем: это действия, которые буждали бы
    // агентов. Чтение (ответ, дерево, файлы, хронология) остаётся.
    if (!detail.archived) {
      // W22-AP2: «Разрешения агентам» — сразу под ответом: участник упёрся в
      // запрет Hermes, и без решения человека работа стоит.
      const approvals = block('approvals', [detail.approvals, layoutMode()],
        () => approvalsUI.buildRequestBlock());
      if (approvals) {
        // W31-B2 (дефект 26): «Разрешения агентам» — тот же сворачиваемый заголовок.
        const waiting = approvalsWaiting(detail);
        const folded = foldBlock(approvals, {
          key: 'approvals',
          title: 'Разрешения агентам',
          hint: 'Участник упёрся в запрет Hermes — без вашего решения работа стоит',
          defaultOpen: waiting > 0,
          summary: waiting ? [{ text: 'ждут решения: ' + waiting, tone: 'warn' }] : [],
        });
        main.append(folded || approvals);
      }
      // W23-MG2: «Контроль моделей» — что сторож остановил или исправил по этой
      // карточке. Ставим сразу после разрешений: оба блока про вмешательство
      // приложения в работу команды, и оба видны до диалога.
      // Волна 38 (Д111): тот же сворачиваемый блок; без проблем — свёрнут.
      const guardFeed = block('model-guard', sliceSig(['model_guard']),
        () => safePart('renderModelGuard', parts?.renderModelGuard, detail, ctx));
      if (guardFeed) {
        const g = modelGuardFacts(detail);
        const folded = foldBlock(guardFeed, {
          key: 'model-guard', title: 'Контроль модели',
          hint: 'Что сторож остановил или исправил по этой задаче',
          defaultOpen: g.problems > 0,
          summary: g.chips,
        });
        main.append(folded || guardFeed);
      }

      // 1.16.0: «Надзор руководителя» — сворачиваемый блок: бейдж «надзор
      // работает/выключен», что заметил, что сделал, результат и что ждёт.
      // Служебное, закрытое надзором, лежит здесь же с кнопкой «Вернуть» и в
      // «Вопросы и одобрения» не попадает.
      const supervision = block('supervision', sliceSig(['supervision']),
        () => safePart('renderSupervision', buildSupervisionBlock, detail, {
          requestId: rid, api: ctx && ctx.api, toast: ctx && ctx.toast,
          refresh: (opts) => refresh(opts || { force: true }),
        }));
      if (supervision) {
        const supModel = supervisionModel(detail);
        const closedN = supModel.closed.length;
        const folded = foldBlock(supervision, {
          key: 'supervision', title: 'Надзор руководителя',
          hint: 'Что заметил надзор, что сделал, результат и что ждёт',
          defaultOpen: false,
          summary: [
            { text: supModel.badge, tone: supModel.tone },
            supModel.summary && supModel.summary.noticed
              ? { text: 'заметил: ' + supModel.summary.noticed, tone: 'warn' } : null,
            closedN ? { text: 'закрыто: ' + closedN, tone: 'muted' } : null,
          ].filter(Boolean),
        });
        main.append(folded || supervision);
      }

      // Диалог по запросу — прямо под ответом: уточнить, пока команда работает,
      // или спросить после ответа. W20-C1 (B-40): блок монтируется ОДИН раз (см.
      // ensureThread) и дальше только обновляет данные; здесь остаётся его место
      // на странице — с меткой «не пересобирать», чтобы правка страницы не
      // разлучала живое поле с живой кнопкой.
      main.append(h('div', { class: 'req-thread', 'data-keep-tree': '' }));
      // W20-FB: «Ход работы» — кто что делает прямо сейчас. Своё место-узел,
      // чтобы лента жила отдельно от перерисовок страницы (как диалог выше).
      main.append(h('div', { class: 'req-worklog', 'data-keep-tree': '' }));
    }

   
    const critic = block('critic', [detail.critic, detail.review, detail.status, layoutMode()],
      () => safePart('renderCritic', parts?.renderCritic, detail, ctx));
    if (critic) {
      // W31-B2 (дефект 26): «Проверка критика» — сворачивается как остальные;
      // состояние (или вердикт) остаётся видно в чипе заголовка.
      const folded = foldBlock(critic, {
        key: 'critic',
        title: 'Проверка критика',
        hint: 'Независимая проверка сводного ответа',
        defaultOpen: false,
        summary: criticChip(detail),
      });
      main.append(folded || critic);
    }
    // W32-D (дефект 39): «Карта задачи» — схема из данных задачи. Блок
    // собирается лениво (сворачиваемый, как остальные) и грузит карту только
    // при первом раскрытии: страница не ждёт лишнего обращения.
    // W33-X2 (Д63): карта держит масштаб, сдвиг и выбранный узел внутри своего
    // узла. Пока данные задачи те же, узел не пересобирается вовсе — карта не
    // мигает и не сбрасывается на каждом опросе.
    const mapCard = block('map', [detail.id, detail.room, detail.map, detail.picture,
      detail.tree, layoutMode()], () => safePart('renderTaskMap', taskMapMod?.renderTaskMap, detail, ctx));
    if (mapCard) {
      const folded = foldBlock(mapCard, {
        key: 'map',
        title: 'Карта задачи',
        hint: 'Этапы, вопросы, решения, файлы и связи — одной схемой',
        defaultOpen: layoutMode() === 'xl',
      });
      main.append(folded || mapCard);
    }
    // Волна 38 (Д111): «Интерактивный отчёт» сворачивается тем же компонентом.
    const report = block('report', [detail.id, detail.report],
      () => safePart('renderReportEmbed', reportEmbed?.renderReportEmbed, detail, ctx));
    if (report) {
      const folded = foldBlock(report, {
        key: 'report', title: 'Интерактивный отчёт',
        hint: 'Отчёт по результату задачи: собран из файла, ТЗ или свода',
        defaultOpen: false,
        summary: detail.report && (detail.report.title || detail.report.key)
          ? [{ text: 'отчёт есть', tone: 'ok' }] : [],
      });
      main.append(folded || report);
    }
    const tree = block('tree', detail.tree,
      () => safePart('renderTree', parts?.renderTree, detail, ctx, { onChanged: () => refresh({ force: true }) }));
    if (tree) main.append(tree);
    const artifacts = block('artifacts', [detail.artifacts, (room && room.project_dir) || ''],
      () => safePart('renderArtifacts', parts?.renderArtifacts, detail, ctx, { projectDir: (room && room.project_dir) || '' }));
    if (artifacts) main.append(artifacts);
    // Волна 38 (Д111): «Хронология» тоже сворачивается, счётчик — в заголовке.
    const timeline = block('timeline', detail.timeline,
      () => safePart('renderTimeline', parts?.renderTimeline, detail));
    if (timeline) {
      const nEvents = Array.isArray(detail.timeline) ? detail.timeline.length : 0;
      const folded = foldBlock(timeline, {
        key: 'timeline', title: 'Хронология',
        hint: 'Что происходило по задаче: ответы, карточки, файлы, решения',
        defaultOpen: false,
        summary: nEvents ? [{ text: 'событий: ' + nEvents, tone: 'muted' }] : [],
      });
      main.append(folded || timeline);
    }

  
    // W33-X2: колонка «От вас нужно» пересобирается только когда меняются её
    // данные (вопросы, решения, ответы, шаги), а не на каждое событие ленты.
    const aside = block('aside', sliceSig(['answers', 'decisions', 'future_questions', 'id',
      'needs_you_blocked', 'next_steps', 'open_questions', 'questions_summary', 'reaction',
      'questions_open', 'questions_closed_auto', 'questions_summary',
      'needs_you_items', 'blocked_waiting', 'limits',
      // Волна 36 (K1): новый ответ руководителя меняет блок «Нужно ваше решение».
      'last_reaction_at',
      'stage', 'synthesis', 'status', 'archived', 'usage', 'wrong_model']), buildAside);
    page.append(h('div', { class: 'req__grid' }, main, aside));
    // W29-P2 п.4: место постоянного поля внизу страницы. Узел живёт между
    // перерисовками (`data-keep-tree`), поэтому набранное не теряется.
    // W29-P4: у архивного запроса поля нет — писать руководителю нельзя.
    if (!detail.archived) page.append(h('div', { class: 'req-reply-slot', 'data-keep-tree': '' }));
    return page;
  }

  /**
   * Диалог по запросу: монтируется ОДИН раз за визит страницы, дальше только
   * обновляется (`update`) — W20-C1, B-40.
   *
   * Почему не пересобирать: живая кнопка «Отправить» и поле с набранным текстом
   * обязаны принадлежать одной сборке. Раньше блок собирался на каждый render, а
   * точечная правка страницы оставляла часть узлов от старой сборки — кнопка
   * новой сборки читала своё (не вставленное) поле и отвечала «Напишите сообщение».
   *
   * Место на странице помечено `data-keep-tree` (live-patch его не трогает),
   * поэтому узел переносится между перерисовками как есть.
   */
  function ensureThread() {
    const slot = root.querySelector ? root.querySelector('.req-thread') : null;
    if (!slot) return;
    if (!threadCtl) {
      threadCtl = mountThread(slot, ctx, {
        roomId,
        rid,
        detail,
        // Волна 36 (Д89): одно поле «Сообщение по задаче» — внизу страницы;
        // у диалога своего второго поля нет (только лента и строка-указатель).
        composer: false,
        onSent: () => refresh({ force: true, quiet: true }),
      });
      return;
    }
    const el = threadCtl.element;
    if (el && el.parentNode !== slot) slot.appendChild(el);
    if (typeof threadCtl.update === 'function') threadCtl.update(detail);
  }

  /**
   * Блок «Ход работы» (W20-FB): монтируется один раз за визит страницы, дальше
   * получает новые данные через `update(detail)` — статус запроса решает, как
   * часто опрашивать сервер (3 с в работе, 30 с после) и когда свернуть блок.
   * Место помечено `data-keep-tree`, поэтому live-patch его не заменяет: лента,
   * её прокрутка и раскрытые записи переживают перерисовку страницы.
   */
  function ensureWorklog() {
    const slot = root.querySelector ? root.querySelector('.req-worklog') : null;
    if (!slot) return;
    if (!worklogCtl) {
      worklogCtl = mountWorklog(slot, ctx, { roomId, rid, detail });
      return;
    }
    const el = worklogCtl.element;
    if (el && el.parentNode !== slot) slot.appendChild(el);
    if (typeof worklogCtl.update === 'function') worklogCtl.update(detail);
  }

  /**
   * Постоянное поле «Написать руководителю / дать указание» внизу страницы
   * (W29-P2 п.4). Монтируется один раз, дальше только обновляется: набранный
   * текст и микрофон принадлежат одной сборке, а данные меняются вокруг.
   */
  function ensureReply() {
    const slot = root.querySelector ? root.querySelector('.req-reply-slot') : null;
    if (!slot) return;
    if (!replyCtl) {
      replyCtl = mountReplyBar(slot, {
        api: ctx.api,
        requestId: rid,
        toast: typeof ctx.toast === 'function' ? ctx.toast : null,
        onDone: () => refresh({ force: true, quiet: true }),
      });
    } else if (replyCtl.element && replyCtl.element.parentNode !== slot) {
      slot.appendChild(replyCtl.element);
    }
    // Сколько карточек стоит: их ответ снимает паузу вместе с комментарием.
    let ids = [];
    try { ids = blockedCards([detail]).map((c) => c.task_id).filter(Boolean); } catch { ids = []; }
    if (replyCtl && typeof replyCtl.setBlocked === 'function') replyCtl.setBlocked(ids);
  }

  /**
   * Перерисовать страницу, сохранив состояние.
   *
   * WAVE17-P4: вместо `root.replaceChildren(...)` (снос всего дерева и сброс
   * прокрутки правой колонки и ленты) — точечная правка через live-patch.js:
   * одинаковые блоки остаются на месте, изменившиеся заменяются по одному.
   * Если человек печатает или диктует, обновление откладывается (`deferIfEditing`).
   */
  function render(opts = {}) {
    if (disposed) return;
    if (opts.deferIfEditing && isEditing(root)) {
      pendingRender = true;
      scheduleDeferredRender();
      return;
    }
    header.closeMenu();
    // W17-STAB-2: снимок состояния берём ДО сборки новой страницы. Сборка
    // переиспользует живые строки вопросов (`reconcileQuestions` переносит их в
    // новое дерево), из-за чего колонка на миг теряет содержимое и Chrome
    // сбрасывает её scrollTop в 0. Снимок после сборки запоминал бы уже ноль —
    // и прокрутка правой колонки пропадала при каждом обновлении.
    const snap = captureSnapshot(root, document);
    const next = buildPage();
    applyLivePatch(root, next, { doc: document, draftKeys: keepValues, snapshot: snap });
    // W33-X2: «бирки» блоков, которые не пересобирались, заменяем живыми узлами
    // (если сверка не сделала этого сама). Состояние карты и ввод не страдают.
    hydrateBlocks();
    // W34-G1 (P1-1): сверка страницы не имеет права «съесть» готовый свод молча.
    ensureSvodShown();
    // Диалог: один раз смонтировать, дальше только данные (W20-C1, B-40).
    ensureReply();
    ensureThread();
    ensureWorklog();
    pendingRender = false;
    deferredSince = 0;
    if (deferTimer) { clearTimeout(deferTimer); deferTimer = null; }
    // Поля страницы, чей черновик живёт в карте: значение важнее разметки.
    for (const input of root.querySelectorAll('[data-keep]')) {
      const key = input.dataset.keep;
      if (keepValues.has(key) && input.value !== keepValues.get(key)) input.value = keepValues.get(key);
    }
  }

  /** Отложенное обновление: ждём, пока закончат печатать или диктовать. */
  function scheduleDeferredRender() {
    if (deferTimer || disposed) return;
    if (!deferredSince) deferredSince = Date.now();
    deferTimer = setTimeout(tryDeferredRender, DEFER_CHECK_MS);
  }

  function tryDeferredRender() {
    deferTimer = null;
    if (disposed) return;
    if (!pendingRender) { deferredSince = 0; return; }
    if (isEditing(root)) {
      // Ждём дальше: обновление не должно отбирать поле или ронять прокрутку.
      deferTimer = setTimeout(tryDeferredRender, DEFER_CHECK_MS);
      return;
    }
    render();
  }

  const onFocusOut = () => { if (pendingRender) scheduleDeferredRender(); };
  root.addEventListener('focusout', onFocusOut);
  listeners.push(() => { try { root.removeEventListener('focusout', onFocusOut); } catch { /* ignore */ } });

  /* ── W31-B2 (дефект 25): независимая прокрутка колонок ─────────────────────
   * Каждая колонка (`main` и «От вас нужно») прокручивается сама; колесо и
   * PageUp/PageDown/Home/End/↑/↓ действуют на колонку под курсором, вторая стоит.
   * Установка одна на страницу: узлы колонок перерисовываются, обработчики живут
   * на корне и находят актуальную колонку по селектору.
   */
  const columns = installColumnScroll({ root, doc: document, isTyping: isTypingTarget });
  listeners.push(() => { try { columns.destroy(); } catch { /* страница уже ушла */ } });

  /* ── старт ─────────────────────────────────────────────────── */

  render();
  await ensureParts();
  await refresh({ initial: true });
  if (disposed) return { unmount() {} };

  /* ── W27-E3: пришли по ссылке на конкретный шаг ──────────────────────────
   * «Сегодня» ведёт сюда с `?step=ns_2`: раскрываем блок «Шаги» и подсвечиваем
   * этот шаг, иначе переход «в запрос» был бы переходом «куда-то туда».
   * Шаги приходят вместе с деталями (и на перерисовке могут появиться позже),
   * поэтому ждём их появления, а не надеемся на первый кадр.
   */
  const focusStepId = stepFromRoute(ctx.route)
    || String((ctx.params && ctx.params.step) || '');
  if (focusStepId) {
    focusStepWhenReady(root, focusStepId, {
      scroll: !isTypingTarget(document.activeElement),
      onMissing: () => {
        try {
          ctx.toast('Этот шаг уже не в плане: он сделан, снят или переписан', 'warn');
        } catch { /* тост не критичен */ }
      },
    });
  }

  poller = (typeof ctx.api.poll === 'function' ? ctx.api.poll : apiPoll)(tick, POLL_ACTIVE, { pauseHidden: true, immediate: false });

  /* ── W25-L2: клавиши страницы (R5 §7.8) ─────────────────────────────────
   *
   * Здесь только те, что принадлежат СТРАНИЦЕ ЗАПРОСА: «Фокус», `Esc`, `[`/`]`,
   * `A`. J/K, Ctrl+Enter, `?`, `V` и палитра уже стоят общим обработчиком
   * (`hotkeys.js`, app.js) — второй обработчик их бы дублировал.
   * Правило R5 §7.8 соблюдается в одном месте: если курсор в поле ввода, одиночные
   * клавиши молчат (`isTypingTarget`), а Ctrl/⌘-сочетания работают всегда, кроме
   * Ctrl+Shift+F, который в поле тоже полезен (увести лишнее с глаз).
   */
  const onPageKey = (ev) => {
    if (!ev || ev.defaultPrevented || ev.isComposing) return;
    const key = String(ev.key || '');
    const mod = ev.ctrlKey || ev.metaKey;
    // Ctrl/⌘ + Shift + F — вход и выход из «Фокуса» (R5 §7.4).
    if (mod && ev.shiftKey && (key === 'F' || key === 'f' || key === 'А' || key === 'а')) {
      if (typeof ev.preventDefault === 'function') ev.preventDefault();
      focus.toggle();
      return;
    }
    if (mod || ev.altKey) return;
    if (isTypingTarget(ev.target)) return;

    if (key === 'Escape' || key === 'Esc') {
      // Сначала — открытое меню «Действия» (поведение L1 сохраняем).
      if (header.isMenuOpen()) {
        header.closeMenu();
        if (typeof ev.preventDefault === 'function') ev.preventDefault();
        return;
      }
      // Порядок как у человека: сначала лист диалога, потом «Фокус».
      const sheet = (root.querySelector ? root.querySelector('.req-thread[data-sheet="1"][data-open="1"]') : null);
      if (sheet) {
        const ctl = sections.get('thread');
        if (ctl) ctl.collapse();
        else { const btn = sheet.querySelector ? sheet.querySelector('.sec__toggle') : null; if (btn && btn.click) btn.click(); }
        if (typeof ev.preventDefault === 'function') ev.preventDefault();
        return;
      }
      if (focus.isOn()) {
        focus.off();
        if (typeof ev.preventDefault === 'function') ev.preventDefault();
      }
      return;
    }
    if (key === '[' || key === 'х' || key === 'Х') { stepRequest(-1); return; }
    if (key === ']' || key === 'ъ' || key === 'Ъ') { stepRequest(1); return; }
    // `A` — «Ответить»: открыть первый неотвеченный вопрос и поставить курсор.
    if (key === 'a' || key === 'A' || key === 'ф' || key === 'Ф') {
      const bar = (root.querySelector ? root.querySelector('.req-pinbar') : null);
      if (bar && bar.click) { if (typeof ev.preventDefault === 'function') ev.preventDefault(); bar.click(); return; }
      const field = (typeof document !== 'undefined' && document.querySelector)
        ? document.querySelector('#questions .req-q__input')
        : null;
      if (field && typeof field.focus === 'function') {
        if (typeof ev.preventDefault === 'function') ev.preventDefault();
        try { field.focus({ preventScroll: false }); } catch { field.focus(); }
      }
    }
  };
  document.addEventListener('keydown', onPageKey);
  listeners.push(() => document.removeEventListener('keydown', onPageKey));

  /* Смена ширины вида: пересчитать умолчания блоков (R5 §7.2, §7.7, §9 п. 18).
     Событие рассылает `layout-mode.js` — наш код только слушает. */
  const onLayout = () => {
    if (disposed) return;
    applyLayout();
  };
  window.addEventListener('teamroom:layout', onLayout);
  listeners.push(() => window.removeEventListener('teamroom:layout', onLayout));
  applyLayout();

  return {
    unmount() {
      disposed = true;
      try { clearAnchor(); } catch { /* страница уже без метки */ }
      try { store.destroy(); } catch { /* стор уже забыт */ }
      if (poller) poller.stop();
      if (deferTimer) { clearTimeout(deferTimer); deferTimer = null; }
      pendingRender = false;
      header.closeMenu();
      if (threadCtl && typeof threadCtl.destroy === 'function') {
        try { threadCtl.destroy(); } catch { /* узел уже убран */ }
      }
      threadCtl = null;
      if (worklogCtl && typeof worklogCtl.destroy === 'function') {
        try { worklogCtl.destroy(); } catch { /* узел уже убран */ }
      }
      worklogCtl = null;
      if (replyCtl && typeof replyCtl.destroy === 'function') {
        try { replyCtl.destroy(); } catch { /* узел уже убран */ }
      }
      replyCtl = null;
      // «Фокус» не переносится на другие экраны (R5 §7.4: состояние на маршрут).
      try { focus.destroy(); } catch { /* страница уже без #app */ }
      try { density.destroy(); } catch { /* плотность живёт в атрибуте */ }
      blocks.reset();
      sections.clear();
      for (const off of listeners) { try { off(); } catch { /* ignore */ } }
      listeners.length = 0;
    },
  };
}

export default mount;
