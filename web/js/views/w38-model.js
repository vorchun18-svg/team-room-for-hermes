/**
 * w38-model.js — чистые правила волны 38 (пакет P3, Д100–Д117).
 *
 * Здесь только данные: ни DOM, ни сети. Поэтому каждое правило проверяется
 * node-тестом без браузера (`tests/w38-model.test.mjs`), а вьюхи занимаются
 * только отрисовкой.
 *
 * Контракты K1–K7 (docs/WAVE38-RULES.md):
 *   * K1 — колонка и причина «В работе» (`stage_reason`);
 *   * K2 — подзадачи: `subtasks`, `subtasks_summary`, `parent_id`, `kind`,
 *     `children_count/children_done/children_blocked`;
 *   * K3 — вопросы: `questions_open`, `questions_closed_auto`, `questions_summary`,
 *     `suggest_close`, привязки `linked`;
 *   * K4 — прерванная работа: `/api/rooms/<room>/interrupted`;
 *   * K5 — «что ждёт человека»: `needs_you_items` (действия и лимиты);
 *   * K7 — `execution` и `lead_summary`.
 *
 * Все функции терпимы к старому ответу: нет поля — нет блока, страница живёт.
 */

/* ─────────────────────────────────────────────────────── числа и слова */

export function intOf(value, fallback = 0) {
  const n = Number(value);
  if (!Number.isFinite(n)) return fallback;
  return Math.max(0, Math.trunc(n));
}

export function pluralRu(n, forms) {
  const num = Math.abs(Number(n) || 0);
  const one = forms[0] || '';
  const few = forms[1] || one;
  const many = forms[2] || few;
  const tail100 = num % 100;
  const tail10 = num % 10;
  if (tail100 >= 11 && tail100 <= 14) return many;
  if (tail10 === 1) return one;
  if (tail10 >= 2 && tail10 <= 4) return few;
  return many;
}

/** Колонка доски из любого поля задачи/детали. */
export function columnOf(obj) {
  const o = obj && typeof obj === 'object' ? obj : {};
  const direct = String(o.board_column || o.column || o.stage || '').trim().toLowerCase();
  if (['new', 'working', 'review', 'done', 'archived'].includes(direct)) return direct;
  const status = String(o.status || '').trim().toLowerCase();
  if (status === 'accepted') return 'done';
  if (status === 'done') return 'review';
  if (status === 'new' || status === 'queued') return 'new';
  if (status === 'archived') return 'archived';
  return 'working';
}

export const W38_STAGE_LABEL = {
  new: 'Новая',
  working: 'В работе',
  review: 'На проверке',
  done: 'Готово',
  archived: 'В архиве',
};

export const W38_STAGE_TONE = {
  new: 'muted',
  working: 'info',
  review: 'warn',
  done: 'ok',
  archived: 'muted',
};

/** Подпись статуса проекта/задачи: «В работе», «На проверке», «Готово». */
export function stageText(obj) {
  return W38_STAGE_LABEL[columnOf(obj)] || 'В работе';
}

/** Причина статуса «В работе» (K1): русская строка сервера, иначе ''. */
export function stageReasonOf(obj) {
  const o = obj && typeof obj === 'object' ? obj : {};
  return String(o.stage_reason || o.status_reason || '').trim();
}

/* ────────────────────────────────────────────── «Ждёт вас»: одно число */

/**
 * Сколько пунктов ждёт человека — из любого вида ответа.
 *
 * Приоритет: явное число (`waiting_you` числом или `waiting_count`) → итог
 * серверного `needs_you_count` (объект или число) → длина `needs_you_items` →
 * открытые вопросы. Числа не складываются повторно: сервер уже посчитал итог.
 */
export function waitingCount(obj) {
  const o = obj && typeof obj === 'object' ? obj : {};
  const tryNum = (v) => {
    if (typeof v === 'number' && Number.isFinite(v) && v >= 0) return Math.trunc(v);
    if (typeof v === 'string' && /^\d+$/.test(v.trim())) return Number(v.trim());
    return null;
  };
  const direct = tryNum(o.waiting_you);
  if (direct !== null) return direct;
  const count = tryNum(o.waiting_count);
  if (count !== null) return count;
  const n = o.needs_you_count;
  if (typeof n === 'number' || typeof n === 'string') {
    const one = tryNum(n);
    if (one !== null) return one;
  }
  if (n && typeof n === 'object') {
    const total = tryNum(n.total);
    if (total !== null) return total;
    const parts = ['questions', 'decisions', 'approvals', 'steps', 'blocked', 'limits', 'actions'];
    const sum = parts.reduce((acc, key) => acc + intOf(n[key], 0), 0);
    if (sum > 0) return sum;
  }
  if (Array.isArray(o.needs_you_items)) return o.needs_you_items.length;
  if (o.needs_you && typeof o.needs_you === 'object' && Array.isArray(o.needs_you.items)) {
    return o.needs_you.items.length;
  }
  if (Array.isArray(o.questions_open)) return o.questions_open.length;
  if (Array.isArray(o.open_questions)) {
    return o.open_questions.filter((q) => q && !q.answered && !q.dismissed).length;
  }
  if (o.waiting_you === true) return Math.max(1, intOf(o.waiting_count, 0));
  return 0;
}

/** Текст бейджа «Ждёт вас: N» (единый на задаче, доске, списке комнат, шапке). */
export function waitingText(count) {
  const n = Math.max(0, intOf(count, 0));
  return n > 0 ? 'Ждёт вас: ' + n : '';
}

/* ─────────────────────────────────────────────────────────── подзадачи */

export const SUBTASK_STAGE_RU = {
  new: 'Новая',
  working: 'В работе',
  needs_you: 'Ждёт вас',
  review: 'На проверке',
  done_system: 'Готово',
  done: 'Готово',
  accepted: 'Готово',
  archived: 'В архиве',
  blocked: 'Заблокирована',
  failed: 'Ошибка',
};

export function subtaskStageLabel(stage, status) {
  const key = String(stage || status || '').trim().toLowerCase();
  return SUBTASK_STAGE_RU[key] || (key ? key : 'Новая');
}

function normalizeBlocked(raw) {
  if (!raw || typeof raw !== 'object') return null;
  const kind = String(raw.kind || 'needs_input');
  const reason = String(raw.reason || raw.text || '').trim();
  const who = String(raw.who_unblocks || raw.who || 'owner');
  if (!reason && !raw.kind) return null;
  return { kind, reason, who_unblocks: who };
}

/** Строка подзадачи в одном виде (K2). */
export function normalizeSubtask(raw, index = 0) {
  const s = raw && typeof raw === 'object' ? raw : {};
  const status = String(s.status || '').trim().toLowerCase();
  const stage = String(s.stage || s.board_column || s.column || '').trim().toLowerCase();
  const blocked = normalizeBlocked(s.blocked || s.block);
  const label = (blocked || status === 'blocked')
    ? 'Заблокирована'
    : subtaskStageLabel(stage, status);
  return {
    id: String(s.id || ''),
    title: String(s.title || s.title_short || s.id || 'Подзадача'),
    assignee: String(s.assignee || s.owner || ''),
    status,
    stage: stage || status,
    stageLabel: label,
    statusLabel: status === 'blocked' ? 'Заблокирована' : '',
    result_short: String(s.result_short || s.result || s.summary_short || '').trim(),
    result_file: String(s.file || s.result_file || '').trim(),
    result_commit: String(s.commit || s.result_commit || '').trim(),
    blocked,
    updated_at: Number(s.updated_at) || 0,
    deps: Array.isArray(s.deps) ? s.deps.map(String).filter(Boolean) : [],
    parent_id: s.parent_id ? String(s.parent_id) : '',
    index: index + 1,
  };
}

/** Сводка по подзадачам: серверная `subtasks_summary` важнее пересчёта. */
export function subtaskSummary(detail) {
  const d = detail && typeof detail === 'object' ? detail : {};
  const raw = Array.isArray(d.subtasks) ? d.subtasks
    : (d.project && Array.isArray(d.project.children) ? d.project.children : []);
  const list = raw.filter((x) => x && typeof x === 'object').map((x, i) => normalizeSubtask(x, i));
  const counted = { total: list.length, done: 0, working: 0, blocked: 0, new: 0 };
  for (const s of list) {
    const key = String(s.stage || s.status || '').toLowerCase();
    if (s.blocked || key === 'blocked' || key === 'needs_input') counted.blocked += 1;
    else if (['done', 'done_system', 'accepted', 'archived'].includes(key)) counted.done += 1;
    else if (['working', 'running', 'claimed', 'in_progress', 'review', 'reviewing'].includes(key)) counted.working += 1;
    else counted.new += 1;
  }
  const src = d.subtasks_summary && typeof d.subtasks_summary === 'object' ? d.subtasks_summary : null;
  if (!src) return { counts: counted, list };
  const take = (key) => (src[key] !== undefined && src[key] !== null && Number.isFinite(Number(src[key])))
    ? Math.max(0, Math.trunc(Number(src[key]))) : counted[key];
  const summary = {
    total: take('total'), done: take('done'), working: take('working'),
    blocked: take('blocked'), new: take('new'),
  };
  // Сумма частей не должна спорить с общим числом.
  if (summary.total < summary.done + summary.working + summary.blocked + summary.new) {
    summary.total = summary.done + summary.working + summary.blocked + summary.new;
  }
  return { counts: summary, list };
}

/** Доля готовности проекта (0…100). */
export function projectPercent(detail) {
  const { counts } = subtaskSummary(detail);
  if (counts.total > 0) return Math.max(0, Math.min(100, Math.round((counts.done / counts.total) * 100)));
  const col = columnOf(detail);
  if (col === 'done') return 100;
  if (col === 'review') return 90;
  if (col === 'new') return 0;
  return 10;
}

/**
 * «Руководитель: разбил на N подзадач, собрано M» (K7, Д117).
 * @returns {{split:number, collected:number, text:string}}
 */
export function leadSummary(detail) {
  const d = detail && typeof detail === 'object' ? detail : {};
  const { counts } = subtaskSummary(d);
  const raw = d.lead_summary && typeof d.lead_summary === 'object' ? d.lead_summary : {};
  const split = raw.split !== undefined ? intOf(raw.split, counts.total)
    : (raw.total !== undefined ? intOf(raw.total, counts.total) : counts.total);
  const collected = raw.collected !== undefined ? intOf(raw.collected, counts.done)
    : (raw.done !== undefined ? intOf(raw.done, counts.done) : counts.done);
  // Сервер K7 отдаёт готовую русскую строку `lead_summary` — берём её как есть.
  const given = typeof d.lead_summary === 'string' ? d.lead_summary.trim() : '';
  const noKids = !counts.total && !split && !collected;
  const text = (given && !(noKids && /подзадач нет/i.test(given))) ? given
    : ((split || collected)
      ? 'Руководитель: разбил на ' + split + ' подзадач, собрано ' + collected
      : '');
  return { split, collected, text };
}

/** Корневая задача проекта (у неё есть подзадачи или она помечена root с детьми). */
export function isProjectRoot(detail) {
  const d = detail && typeof detail === 'object' ? detail : {};
  if (d.kind === 'subtask' || d.parent_id) return false;
  const { counts } = subtaskSummary(d);
  if (counts.total > 0) return true;
  if (intOf(d.children_count, 0) > 0) return true;
  return false;
}

/**
 * Значок «подзадача N из M» для карточки доски/списка/детали.
 * N и M берём из серверных полей, иначе — по соседям с тем же родителем.
 * @returns {{index:number,total:number,text:string}|null}
 */
export function subtaskBadge(task, allTasks = []) {
  const t = task && typeof task === 'object' ? task : null;
  if (!t) return null;
  const parentId = String(t.parent_id || '').trim();
  const kind = String(t.kind || '').trim().toLowerCase();
  if (!parentId && kind !== 'subtask') return null;
  const list = (Array.isArray(allTasks) ? allTasks : []).filter((x) => x && typeof x === 'object');
  const siblings = parentId
    ? list.filter((x) => String(x.parent_id || '') === parentId)
    : [];
  let total = intOf(t.subtask_total, 0) || intOf(t.siblings_count, 0);
  if (!total && siblings.length) total = siblings.length;
  if (!total) {
    const parent = list.find((x) => String(x.id || '') === parentId);
    total = parent ? intOf(parent.children_count, 0) : 0;
  }
  let index = intOf(t.subtask_index, 0);
  if (!index && siblings.length) {
    const at = siblings.findIndex((x) => String(x.id || '') === String(t.id || ''));
    index = at >= 0 ? at + 1 : 1;
  }
  if (!index) index = 1;
  if (!total) total = Math.max(index, 1);
  if (index > total) total = index;
  return { index, total, text: 'подзадача ' + index + ' из ' + total };
}

/**
 * Фильтр доски/списка: служебные карточки не показываются никогда (K2);
 * `roots` — только родительские (без подзадач), `all` — все рабочие.
 */
export function filterTasksByKids(tasks, mode = 'all') {
  const list = (Array.isArray(tasks) ? tasks : []).filter(Boolean);
  const working = list.filter((t) => String(t.kind || '').toLowerCase() !== 'service');
  if (String(mode) === 'roots') return working.filter((t) => !t.parent_id && String(t.kind || '').toLowerCase() !== 'subtask');
  return working;
}

/* ──────────────────────────────────────────────────────── вопросы K3 */

function normalizeOptions(raw) {
  const list = Array.isArray(raw) ? raw : [];
  return list.filter((x) => x && typeof x === 'object').map((x, i) => ({
    id: String(x.id || 'o' + (i + 1)),
    label: String(x.label || x.text || x.title || '').trim(),
    recommended: Boolean(x.recommended),
  })).filter((x) => x.label);
}

function normalizeLinked(raw) {
  const list = Array.isArray(raw) ? raw : [];
  return list.filter((x) => x && typeof x === 'object').map((x) => ({
    agent: String(x.agent || x.profile || ''),
    card_id: String(x.card_id || x.card || ''),
  })).filter((x) => x.agent || x.card_id);
}

export function normalizeQuestion(raw, legacy = false) {
  const q = raw && typeof raw === 'object' ? raw : {};
  const options = normalizeOptions(q.options);
  const recommendedOption = options.find((o) => o.recommended) || null;
  const linked = normalizeLinked(q.linked);
  const asks = Math.max(intOf(q.asks_count, 1), 1);
  const suggest = q.suggest_close && typeof q.suggest_close === 'object' ? {
    message_id: String(q.suggest_close.message_id || ''),
    excerpt: String(q.suggest_close.excerpt || ''),
  } : null;
  return {
    id: String(q.id || ''),
    text: String(q.text || '').trim(),
    why: String(q.why || q.explain || q.context || '').trim(),
    options,
    recommendation: String(q.recommendation
      || (recommendedOption ? recommendedOption.label : '')
      || (Array.isArray(q.recommendation_options) ? q.recommendation_options[0] || '' : '')).trim(),
    from: String(q.from || q.for || q.owner || '').trim(),
    asked_at: Number(q.asked_at || q.created_at || 0) || 0,
    linked,
    source: String(q.source || '').trim(),
    asks_count: Math.max(asks, linked.length + 1),
    clear: q.clear !== false,
    clear_issues: Array.isArray(q.clear_issues) ? q.clear_issues.map(String).filter(Boolean) : [],
    blocking: q.blocking !== false,
    suggest_close: suggest,
    legacy,
  };
}

/**
 * Вопросы задачи: открытые (блокирующие первыми), автозакрытые и сводка.
 * Старый ответ без `questions_open` читается из `open_questions`.
 */
export function questionsModel(detail) {
  const d = detail && typeof detail === 'object' ? detail : {};
  const hasNew = Array.isArray(d.questions_open);
  let open = [];
  if (hasNew) {
    open = d.questions_open.filter((q) => q && typeof q === 'object').map((q) => normalizeQuestion(q, false));
  } else if (Array.isArray(d.open_questions)) {
    open = d.open_questions
      .filter((q) => q && typeof q === 'object' && !q.answered && !q.dismissed
        && !['dismissed', 'postponed', 'replied_text'].includes(String(q.answer_state || q.state || 'open')))
      .map((q) => normalizeQuestion(q, true));
  }
  const blockers = open.filter((q) => q.blocking);
  const rest = open.filter((q) => !q.blocking);
  open = blockers.concat(rest);
  const rawClosed = Array.isArray(d.questions_closed_auto) ? d.questions_closed_auto : [];
  const closedAuto = rawClosed.filter((x) => x && typeof x === 'object').map((x) => ({
    id: String(x.id || ''),
    text: String(x.text || '').trim(),
    reason: String(x.reason || 'ответ уже дан').trim(),
    closed_by: x.closed_by && typeof x.closed_by === 'object' ? {
      message_id: x.closed_by.message_id || null,
      answer_id: x.closed_by.answer_id || null,
      at: Number(x.closed_by.at || 0) || 0,
      excerpt: String(x.closed_by.excerpt || '').trim(),
    } : null,
  }));
  const rawSum = d.questions_summary && typeof d.questions_summary === 'object' ? d.questions_summary : {};
  const linkedDuplicates = rawSum.linked_duplicates !== undefined
    ? intOf(rawSum.linked_duplicates, 0)
    : open.reduce((sum, q) => sum + Math.max(0, q.asks_count - 1) + q.linked.length, 0);
  const summary = {
    open: rawSum.open !== undefined ? intOf(rawSum.open, open.length) : open.length,
    blocking: rawSum.blocking !== undefined ? intOf(rawSum.blocking, blockers.length) : blockers.length,
    auto_closed: rawSum.auto_closed !== undefined ? intOf(rawSum.auto_closed, closedAuto.length) : closedAuto.length,
    linked_duplicates: linkedDuplicates,
    hasNew,
  };
  return { open, closedAuto, summary, hasNew };
}

/** Тексты для автозакрытого вопроса: «закрыт ответом от <дата>». */
export function closedAutoLine(item) {
  const c = item && item.closed_by;
  const parts = [];
  if (c && c.at) {
    try {
      const dt = new Date(Number(c.at) * 1000);
      if (isFinite(dt.getTime())) {
        const dd = String(dt.getDate()).padStart(2, '0');
        const mm = String(dt.getMonth() + 1).padStart(2, '0');
        parts.push('закрыт ответом от ' + dd + '.' + mm + '.' + dt.getFullYear());
      }
    } catch { /* дата не критична */ }
  }
  if (item && item.reason) parts.push(item.reason);
  return parts.join(' · ');
}

/* ───────────────────────────────────────────── что ждёт вас (K5) */

function limitLooksLike(item) {
  if (!item || typeof item !== 'object') return false;
  if (String(item.kind || '').toLowerCase() === 'limit') return true;
  if (item.change_model === true) return true;
  const text = [item.title, item.reason, item.error, item.message].filter(Boolean).join(' ').toLowerCase();
  return /лимит|quota wall|billing or credits|http 402|rate_limited|prompt tokens limit|исчерпан/.test(text);
}

function actionLooksLike(item) {
  if (!item || typeof item !== 'object') return false;
  if (String(item.kind || '').toLowerCase() === 'action') return true;
  if (item.done_button === true) return true;
  return false;
}

function normalizeNeedItem(raw, fallbackKind = '') {
  const it = raw && typeof raw === 'object' ? raw : {};
  const kind = String(it.kind || fallbackKind || (limitLooksLike(it) ? 'limit' : 'action')).toLowerCase();
  if (kind === 'limit') {
    return {
      id: String(it.id || ('lim:' + String(it.card_id || it.profile || it.provider || ''))),
      kind: 'limit',
      title: String(it.title || '').trim(),
      instruction: String(it.instruction || it.explain || it.hint || '').trim(),
      who: String(it.who || 'owner'),
      card_id: String(it.card_id || it.task_id || ''),
      profile: String(it.profile || it.assignee || '').trim(),
      provider: String(it.provider || '').trim(),
      model: String(it.model || '').trim(),
      change_model: true,
      done_button: false,
    };
  }
  return {
    id: String(it.id || ('act:' + String(it.card_id || it.title || ''))),
    kind: 'action',
    title: String(it.title || it.text || 'Нужно ваше действие').trim(),
    instruction: String(it.instruction || it.hint || it.explain || '').trim(),
    who: String(it.who || 'owner'),
    card_id: String(it.card_id || it.task_id || ''),
    profile: String(it.profile || it.assignee || '').trim(),
    provider: '',
    model: '',
    change_model: false,
    done_button: it.done_button !== false,
  };
}

/** Человеческое объяснение остановки по лимиту (Д103). */
export function limitExplain(item) {
  const it = item && typeof item === 'object' ? item : {};
  const who = it.profile ? 'Участник «' + it.profile + '»' : 'Участник';
  const prov = it.provider ? ' (провайдер ' + it.provider + ')' : '';
  const model = it.model ? ' Модель: ' + it.model + '.' : '';
  return who + ' остановлен' + prov + ': у провайдера кончился лимит на ответы, поэтому работа по карточке встала. '
    + 'Лимит обновится сам или смените модель участника — тогда карточка продолжится.' + model;
}

/**
 * Пункты «что ждёт вас» (K5): лимиты, действия владельцу, заблокированные карточки.
 * Явный `needs_you_items` сервера — главный; старые данные собираем из дерева.
 */
export function needsItemsOf(detail) {
  const d = detail && typeof detail === 'object' ? detail : {};
  // W38 фикс «без тупиков»: принятая/архивная задача заморожена — её пункты
  // ждать некому; дерево/подзадачи не должны рисовать мёртвую кнопку «Сделано».
  if (d.accepted === true || d.archived === true) return [];
  const explicit = [];
  if (Array.isArray(d.needs_you_items)) explicit.push(...d.needs_you_items);
  else if (d.needs_you && typeof d.needs_you === 'object' && Array.isArray(d.needs_you.items)) {
    explicit.push(...d.needs_you.items);
  } else if (Array.isArray(d.needs_you_list)) explicit.push(...d.needs_you_list);
  // Настоящий сервер K5 отдаёт два списка: `blocked_waiting` (действия владельцу)
  // и `limits` (остановки по лимитам провайдера). Добавляем их после явного поля.
  if (Array.isArray(d.blocked_waiting)) explicit.push(...d.blocked_waiting);
  if (Array.isArray(d.limits)) explicit.push(...d.limits);

  const out = [];
  const seen = new Set();
  const add = (raw, kind) => {
    if (!raw || typeof raw !== 'object') return;
    const item = normalizeNeedItem(raw, kind);
    const key = item.kind + '|' + (item.card_id || item.id || item.title);
    if (seen.has(key)) return;
    seen.add(key);
    out.push(item);
  };
  for (const raw of explicit) add(raw, limitLooksLike(raw) ? 'limit' : 'action');

  // Старые данные: блокировки/лимиты в дереве работ.
  for (const node of (Array.isArray(d.tree) ? d.tree : [])) {
    if (!node || typeof node !== 'object') continue;
    const status = String(node.status || '').toLowerCase();
    if (status !== 'blocked' && status !== 'failed' && status !== 'rate_limited') continue;
    if (status === 'blocked' && node.hold) continue;                  // системная пауза — не человек
    const reason = String(node.block_reason || node.blocked_reason || node.reason
      || node.error || node.hint || '').trim();
    const profile = String(node.assignee || '').trim();
    if (/rate_limited|exit_code.*75|http 402|prompt tokens limit|quota wall|billing or credits/i
      .test(reason + ' ' + status)) {
      if (!out.some((x) => x.kind === 'limit' && x.card_id === String(node.id || ''))) {
        const prov = String(node.provider || '').trim() || 'провайдера';
        const label = profile ? (profile + ' остановлен') : 'Участник остановлен';
        add({
          kind: 'limit', id: 'tree-lim:' + String(node.id || ''), card_id: String(node.id || ''),
          title: label + ': кончился лимит ' + prov,
          profile, provider: String(node.provider || '').trim(), model: String(node.model || '').trim(),
        }, 'limit');
      }
    } else if (node.needs_human === true || status === 'blocked' || node.block_kind === 'needs_input') {
      if (node.needs_human === false) continue;
      if (!out.some((x) => x.kind === 'action' && x.card_id === String(node.id || ''))) {
        add({
          kind: 'action', id: 'tree-act:' + String(node.id || ''), card_id: String(node.id || ''),
          title: String(node.title || 'Карточка ждёт вас'),
          instruction: reason || String(node.title || ''),
          who: 'owner', profile, done_button: true,
        }, 'action');
      }
    }
  }
  return out;
}

/** Счётчик «ждёт вас» с учётом пунктов K5. */
export function waitingCountAll(detail) {
  const d = detail && typeof detail === 'object' ? detail : {};
  if (d.accepted === true || d.archived === true) return 0;
  if (d.needs_you_count !== undefined) return waitingCount(d);
  const items = needsItemsOf(d);
  const qs = Array.isArray(d.questions_open) ? d.questions_open
    : (Array.isArray(d.open_questions) ? d.open_questions.filter((q) => q && !q.answered && !q.dismissed) : []);
  const total = items.length + qs.length;
  return total > 0 ? total : waitingCount(d);
}

/* ───────────────────────────────────────────── исполнение (K7) */

export function executionModel(payload, detail = null) {
  const d = detail && typeof detail === 'object' ? detail : {};
  const raw = payload && typeof payload === 'object' ? payload
    : (d.execution && typeof d.execution === 'object' ? d.execution : null);
  if (!raw) return { total: 0, done: 0, working: 0, blocked: 0, items: [], empty: true };
  const items = (Array.isArray(raw.items) ? raw.items : [])
    .filter((x) => x && typeof x === 'object')
    .map((x, i) => ({
      id: String(x.id || ''),
      title: String(x.title || x.id || 'Карточка'),
      assignee: String(x.assignee || ''),
      status: String(x.status || '').trim(),
      result_short: String(x.result_short || x.result || '').trim(),
      commit: String(x.commit || '').trim(),
      file: String(x.file || '').trim(),
      order: i,
    }));
  const doneCalc = items.filter((x) => ['done', 'done_system', 'accepted', 'archived'].includes(x.status.toLowerCase())).length;
  const total = raw.total !== undefined ? intOf(raw.total, items.length) : items.length;
  const done = raw.done !== undefined ? intOf(raw.done, doneCalc) : doneCalc;
  const working = raw.working !== undefined ? intOf(raw.working, 0)
    : items.filter((x) => ['working', 'running', 'claimed', 'review', 'reviewing'].includes(x.status.toLowerCase())).length;
  const blocked = raw.blocked !== undefined ? intOf(raw.blocked, 0)
    : items.filter((x) => ['blocked', 'failed', 'needs_you', 'rate_limited'].includes(x.status.toLowerCase())).length;
  return { total, done, working, blocked, items, empty: items.length === 0 && total === 0 };
}

/** Подпись статуса карточки исполнения по-русски (K7). */
export function execStatusLabel(status) {
  const s = String(status || '').trim().toLowerCase();
  const map = {
    done: 'Готово', done_system: 'Готово', accepted: 'Готово', archived: 'В архиве',
    working: 'В работе', running: 'В работе', claimed: 'В работе', review: 'На проверке',
    reviewing: 'На проверке', synthesizing: 'На проверке', blocked: 'Стоит',
    failed: 'Ошибка', needs_you: 'Ждёт вас', rate_limited: 'Стоит',
    new: 'Новая', queued: 'Новая', triage: 'Новая', todo: 'Новая', scheduled: 'Новая',
  };
  return map[s] || 'Новая';
}

/** Тон чипа статуса исполнения. */
export function execStatusTone(status) {
  const s = String(status || '').trim().toLowerCase();
  if (['done', 'done_system', 'accepted'].includes(s)) return 'ok';
  if (['blocked', 'failed', 'needs_you', 'rate_limited'].includes(s)) return 'warn';
  if (['working', 'running', 'claimed', 'review', 'reviewing', 'synthesizing'].includes(s)) return 'info';
  return 'muted';
}

/* ───────────────────────────────────────────── прерванная работа (K4) */

export function interruptedOf(payload, rid) {
  const p = payload && typeof payload === 'object' ? payload : {};
  const items = Array.isArray(p.items) ? p.items.filter((x) => x && typeof x === 'object') : [];
  const id = String(rid || '');
  const relevant = id
    ? items.filter((it) => String(it.root_id || '') === id
      || (Array.isArray(it.cards) && it.cards.some((c) => String(c && c.id || '') === id))
      || (Array.isArray(it.cards) && it.cards.some((c) => String(c && c.parent_id || '') === id)))
    : items;
  const list = id ? relevant : items;
  const cards = list.flatMap((it) => (Array.isArray(it.cards) ? it.cards : []));
  // Сервер считает count по карточкам. Для страницы конкретной задачи берём
  // только её карточки, для комнаты — серверное число (или число карточек).
  const count = id
    ? cards.length || (list.length ? intOf(list.length, 1) : 0)
    : intOf(p.count !== undefined ? p.count : cards.length || list.length, 0);
  return {
    count,
    items: list,
    cards,
    has: list.length > 0 && (id ? true : count > 0),
  };
}

/* ───────────────────────────────────────────── проект целиком (K2/K7) */

export function projectModel(detail) {
  const d = detail && typeof detail === 'object' ? detail : {};
  const { counts, list } = subtaskSummary(d);
  const lead = leadSummary(d);
  const exec = executionModel(d.execution, d);
  const questions = questionsModel(d);
  const needs = needsItemsOf(d);
  const waiting = [];
  for (const item of needs) {
    waiting.push({
      kind: item.kind === 'limit' ? 'limit' : 'action',
      title: item.title || (item.kind === 'limit' ? 'Кончился лимит' : 'Нужно ваше действие'),
      detail: item.instruction || (item.kind === 'limit' ? limitExplain(item) : ''),
      card_id: item.card_id || '',
    });
  }
  for (const q of questions.open) {
    waiting.push({ kind: 'question', title: q.text, detail: q.why || '', card_id: q.id });
  }
  const frozen = d.accepted === true || d.archived === true;
  for (const s of list) {
    if (frozen) break;
    if (s.blocked && !waiting.some((w) => w.card_id && s.id && w.card_id === s.id)) {
      waiting.push({
        kind: 'blocked', title: s.title,
        detail: s.blocked.reason + (s.blocked.who_unblocks === 'owner' ? ' · снимает: вы (владелец)'
          : (s.blocked.who_unblocks ? ' · снимает: ' + s.blocked.who_unblocks : '')),
        card_id: s.id,
      });
    }
  }
  const rows = list.map((s) => ({
    ...s,
    href: '',
    result: [s.result_short, s.result_commit ? 'коммит ' + s.result_commit : '',
      s.result_file].filter(Boolean).join(' · '),
  }));
  return {
    id: String(d.id || ''),
    title: String(d.title || d.title_short || 'Проект'),
    stage: columnOf(d),
    stageLabel: stageText(d),
    stageReason: stageReasonOf(d),
    counts: { total: counts.total, done: counts.done, working: counts.working, blocked: counts.blocked, new: counts.new },
    percent: projectPercent(d),
    summary: list,
    rows,
    lead,
    execution: exec,
    waiting,
    questions,
    needs,
    stageInfo: d.stage && typeof d.stage === 'object' ? d.stage : null,
  };
}

/** Идентификаторы новых открытых вопросов (для уведомления при новом вопросе). */
export function newQuestionIds(prevIds, questions) {
  const before = prevIds instanceof Set ? prevIds : new Set(Array.isArray(prevIds) ? prevIds : []);
  const now = Array.isArray(questions) ? questions : [];
  const ids = new Set();
  const fresh = [];
  for (const q of now) {
    const id = String((q && q.id) || '');
    if (!id) continue;
    ids.add(id);
    if (!before.has(id)) fresh.push(q);
  }
  return { ids, fresh };
}

export default {
  intOf, pluralRu, columnOf, stageText, stageReasonOf, waitingCount, waitingText,
  waitingCountAll, subtaskStageLabel, normalizeSubtask, subtaskSummary, projectPercent,
  leadSummary, isProjectRoot, subtaskBadge, filterTasksByKids, normalizeQuestion,
  questionsModel, closedAutoLine, limitExplain, needsItemsOf, executionModel,
  execStatusLabel, execStatusTone,
  interruptedOf, projectModel, newQuestionIds,
};
