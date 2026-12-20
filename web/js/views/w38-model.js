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

/** Текст бейджа «Вопросы и одобрения: N» (единый на задаче, доске, списке комнат, шапке). */
export function waitingText(count) {
  const n = Math.max(0, intOf(count, 0));
  return n > 0 ? 'Вопросы и одобрения: ' + n : '';
}

/** Заголовок свёрнутой строки согласий: «Принято, передано руководителю (N)». */
export function acceptedConsentLine(count) {
  const n = Math.max(0, intOf(count, 0));
  return n > 0 ? 'Принято, передано руководителю (' + n + ')' : '';
}

/* ───────────────────────────────────────── важность и доверие (1.17.0) */

export const IMPORTANCE_LEVELS = ['routine', 'medium', 'important', 'critical'];
export const IMPORTANCE_RU = {
  routine: 'простое',
  medium: 'среднее',
  important: 'важное',
  critical: 'необратимое',
};
export const IMPORTANCE_HINT = {
  routine: 'Техническое и обратимое: слияния/PR, проверки, карточки, порядок шагов, переименования.',
  medium: 'Обратимые продуктовые и архитектурные выборы, правки ТЗ, выбор без рекомендации.',
  important: 'Бизнес-цели и объём, смена направления, деньги и лимиты, внешние контакты, право.',
  critical: 'Необратимое: удаление, force-push, публикация, секреты, оплата, письма людям, конфиги Hermes.',
};
export const TRUST_RU = {
  0: 'Всё решаю я',
  1: 'Простое решает руководитель',
  2: 'Простое и среднее',
  3: 'Всё, кроме важного и необратимого',
  4: 'Всё, кроме необратимого',
};

/** Важность пункта: `{level, label, why, rule_id}` или null (старые данные). */
export function importanceOf(item) {
  const it = item && typeof item === 'object' ? item : {};
  const raw = it.raw && typeof it.raw === 'object' ? it.raw : {};
  const imp = (it.importance && typeof it.importance === 'object' ? it.importance : null)
    || (raw.importance && typeof raw.importance === 'object' ? raw.importance : null);
  if (!imp || !imp.level) return null;
  const level = String(imp.level).toLowerCase();
  if (!IMPORTANCE_LEVELS.includes(level)) return null;
  return {
    level,
    label: String(imp.label || IMPORTANCE_RU[level] || '').trim(),
    why: String(imp.why || '').trim(),
    rule_id: String(imp.rule_id || '').trim(),
    undone: Boolean(it.importance_undone || raw.importance_undone),
    review_state: String(it.review_state || raw.review_state || '').trim(),
  };
}

/** Видимый текст без сырых id (t_…, q_…, d_…, ns_…, ap_…). */
export function cleanVisibleText(value) {
  return String(value == null ? '' : value)
    .replace(/\b(?:t_[0-9a-fA-F]{3,}|q_[0-9A-Za-z_-]{2,}|d_[0-9A-Za-z_-]{2,}|ns_[0-9A-Za-z_-]+|ap_[0-9A-Za-z_-]+)\b/g, 'пункт')
    .replace(/\s+/g, ' ')
    .trim();
}

/** Пункты, которые решил руководитель (авто): список с решением, правилом и временем. */
export function leaderDecidedOf(detail) {
  const d = detail && typeof detail === 'object' ? detail : {};
  const raw = Array.isArray(d.leader_decided_items) ? d.leader_decided_items : [];
  return raw.filter((x) => x && typeof x === 'object').map((x) => ({
    kind: String(x.kind || ''),
    kind_label: String(x.kind_label || ''),
    id: String(x.id || ''),
    title: cleanVisibleText(x.title || x.id || ''),
    decision: String(x.decision || ''),
    decision_label: String(x.decision_label || '').trim(),
    decision_text: String(x.decision_text || '').trim(),
    rule_id: String(x.rule_id || '').trim(),
    why: String(x.why || '').trim(),
    level: String(x.level || 'medium').toLowerCase(),
    level_label: String(x.level_label || IMPORTANCE_RU[String(x.level || '').toLowerCase()] || '').trim(),
    at: Number(x.at || 0) || 0,
    time_text: String(x.time_text || '').trim(),
    actor: String(x.actor || 'leader_auto'),
    undo: x.undo && typeof x.undo === 'object' ? x.undo
      : { action: 'leader_undo', target: { kind: String(x.kind || ''), id: String(x.id || '') } },
  })).filter((x) => x.id);
}

export function leaderDecidedCount(detail) {
  const d = detail && typeof detail === 'object' ? detail : {};
  if (d.leader_decided_count !== undefined) return intOf(d.leader_decided_count, 0);
  return leaderDecidedOf(d).length;
}

/** Очередь «Решить за владельца: …» (неоднозначные пункты ≤ шкалы доверия). */
export function leaderQueueOf(detail) {
  const d = detail && typeof detail === 'object' ? detail : {};
  const q = d.leader_auto_queue && typeof d.leader_auto_queue === 'object' ? d.leader_auto_queue : {};
  const items = Array.isArray(q.items) ? q.items.filter((x) => x && typeof x === 'object') : [];
  return {
    at: Number(q.at || 0) || 0,
    card_id: String(q.card_id || ''),
    policy: String(q.policy || ''),
    items: items.map((x) => ({
      kind: String(x.kind || ''),
      kind_label: String(x.kind_label || ''),
      id: String(x.id || ''),
      title: cleanVisibleText(x.title || x.id || ''),
      level: String(x.level || 'medium').toLowerCase(),
      level_label: String(x.level_label || ''),
      why: String(x.why || ''),
      recommendation: String(x.recommendation || ''),
      options: Array.isArray(x.options) ? x.options : [],
      codes: Array.isArray(x.codes) ? x.codes.map(String) : [],
    })),
    count: items.length,
  };
}

/** Шкала доверия задачи (комната + переопределение). */
export function decisionTrustOf(detail) {
  const d = detail && typeof detail === 'object' ? detail : {};
  const block = d.decision_trust && typeof d.decision_trust === 'object' ? d.decision_trust : null;
  if (block) {
    return {
      room: intOf(block.room, 2),
      task: block.task === null || block.task === undefined ? null : intOf(block.task, 0),
      effective: intOf(block.effective, 2),
      label: String(block.label || TRUST_RU[intOf(block.effective, 2)] || ''),
      floor: String(block.floor || 'critical'),
    };
  }
  const level = intOf(d.decision_trust, 2);
  return { room: level, task: null, effective: level, label: TRUST_RU[level] || '', floor: 'critical' };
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

/* ─────────────────────────────────────── предложенные ответы (1.15.2) */

const YES_NO_START = /^\s*(?:подтверд|одобр|прин|соглас|удал|снять|снима|устан|вызыва|почин|чинить|стоит|можно|нужно|делать|сделать|запуск|запуст|создат|включ|выключ|открыт|закрыт|оставить|менять|проверять|отправ|перенес|перенос)/i;
const QUESTION_WORD = /\b(?:как|какой|какая|какое|какие|каком|какую|каких|когда|где|куда|откуда|сколько|что|чем|почему|зачем|кто|кого|кому|чей|чья|каким)\b/i;

export function looksYesNo(text) {
  const value = String(text || '').trim();
  if (!value) return false;
  if (YES_NO_START.test(value) || /\bли\b/i.test(value) || /да\s*\/\s*нет/i.test(value)) return true;
  if (/\sили\s/i.test(value)) return false;
  return value.endsWith('?') && !QUESTION_WORD.test(value) && value.length <= 120;
}

export function normalizeProposedAnswers(raw) {
  const list = Array.isArray(raw) ? raw : [];
  const out = [];
  const seen = new Set();
  list.forEach((item, index) => {
    const it = item && typeof item === 'object' ? item : { text: String(item || '') };
    const text = String(it.text || it.label || '').trim();
    if (!text || seen.has(text.toLowerCase())) return;
    seen.add(text.toLowerCase());
    out.push({
      id: String(it.id || ('p' + (index + 1))),
      text,
      recommended: Boolean(it.recommended),
      why: String(it.why || it.consequence || '').trim(),
      option_id: String(it.option_id || '').trim(),
      kind: String(it.kind || '').trim(),
    });
  });
  return out;
}

/** Предложенные ответы: серверные `proposed_answers` или сборка из options/рекомендации. */
export function proposedAnswersOf(q) {
  const question = q && typeof q === 'object' ? q : {};
  const given = normalizeProposedAnswers(question.proposed_answers);
  if (given.length) {
    if (!given.some((x) => x.kind === 'discretion' || /на ваше усмотрение/i.test(x.text))) {
      given.push({ id: 'discretion', text: 'На ваше усмотрение, действуйте', recommended: false,
        why: 'Агент решит сам — вы доверяете выбор руководителю', option_id: '', kind: 'discretion' });
    }
    return given;
  }
  const out = [];
  const add = (text, recommended = false, why = '', optionId = '', kind = '') => {
    const value = String(text || '').trim();
    if (!value || out.some((x) => x.text.toLowerCase() === value.toLowerCase())) return;
    out.push({ id: 'p' + (out.length + 1), text: value, recommended: Boolean(recommended),
      why: String(why || '').trim(), option_id: String(optionId || ''), kind });
  };
  const options = Array.isArray(question.options) ? question.options.filter((x) => x && typeof x === 'object') : [];
  const rec = String(question.recommendation || '').trim();
  let matched = false;
  for (const option of options) {
    const label = String(option.label || option.text || '').trim();
    if (!label) continue;
    const recommended = Boolean(option.recommended)
      || (rec && (rec.toLowerCase() === label.toLowerCase() || rec.toLowerCase() === String(option.id || '').toLowerCase()));
    if (recommended) matched = true;
    add(label, recommended, option.consequence || '', option.id || '', '');
  }
  if (rec && !matched) add(rec, true, 'рекомендация руководителя');
  if (!options.length && !out.length && looksYesNo(question.text)) {
    const leansNo = /^\s*(?:не\s+|отмен|запрет|отклон)/i.test(String(question.text || ''));
    add('Да', !leansNo, 'согласиться и продолжить');
    add('Нет', leansNo, 'отказаться');
  }
  add('На ваше усмотрение, действуйте', false, 'Агент решит сам — вы доверяете выбор руководителю',
    '', 'discretion');
  return out;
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
    card_id: String(q.card_id || '').trim(),
    proposed_answers: proposedAnswersOf(q),
    blocked_card: q.blocked_card && typeof q.blocked_card === 'object' && q.blocked_card.id
      ? { id: String(q.blocked_card.id), title: String(q.blocked_card.title || q.blocked_card.id) }
      : null,
    suggest_close: suggest,
    importance: q.importance && typeof q.importance === 'object' ? q.importance : null,
    importance_undone: Boolean(q.importance_undone),
    review_state: String(q.review_state || '').trim(),
    leader_auto: Boolean(q.leader_auto),
    leader_queue: Boolean(q.leader_queue),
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
    open = d.questions_open.filter((q) => q && typeof q === 'object'
      && !q.gate_hidden && !q.duplicate_of && !q.auto_confirmed)
      .map((q) => normalizeQuestion(q, false));
  } else if (Array.isArray(d.open_questions)) {
    open = d.open_questions
      .filter((q) => q && typeof q === 'object' && !q.answered && !q.dismissed
        && !q.gate_hidden && !q.duplicate_of && !q.auto_confirmed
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
      importance: it.importance && typeof it.importance === 'object' ? it.importance : null,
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
    importance: it.importance && typeof it.importance === 'object' ? it.importance : null,
    change_model: false,
    done_button: it.done_button !== false,
    executor_not_starting: it.executor_not_starting === true,
    reason_kind: String(it.reason_kind || '').trim(),
    reason_text: String(it.reason || '').trim(),
    what_to_do: String(it.what_to_do || '').trim(),
    ready_profiles: normalizeReadyProfiles(it.ready_profiles),
    failures: intOf(it.failures, 0),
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

/** Подпись кнопки «да» для заблокированной карточки: «Да, удалять» / «Да». */
export function blockedYesLabel(item) {
  const it = item && typeof item === 'object' ? item : {};
  const given = String(it.yes_label || '').trim();
  if (given) return given;
  const text = (String(it.title || '') + ' ' + String(it.instruction || '') + ' '
    + String(it.reason || '')).toLowerCase();
  const deleteLike = /удал/.test(text)
    || (/worktree/.test(text) && /(уборк|влит|списк|копи)/.test(text));
  return deleteLike ? 'Да, удалять' : 'Да';
}

/** Готовые профили для выпадающего списка «Передать другому исполнителю». */
export function normalizeReadyProfiles(raw) {
  const list = Array.isArray(raw) ? raw : [];
  const out = [];
  const seen = new Set();
  for (const entry of list) {
    const obj = entry && typeof entry === 'object' ? entry : { profile: String(entry || '') };
    const profile = String(obj.profile || obj.name || '').trim();
    if (!profile || seen.has(profile)) continue;
    seen.add(profile);
    out.push({ profile, label: String(obj.label || profile).trim() || profile });
  }
  return out;
}

/**
 * Причина «исполнитель не запускается» из пункта (1.15.3).
 * У обычной блокировки возвращает null.
 * @returns {{reason:string, what:string, kind:string, profiles:Array}|null}
 */
export function executorReasonOf(item) {
  const it = item && typeof item === 'object' ? item : {};
  if (!it.executor_not_starting && !it.executorNotStarting) return null;
  const kind = String(it.reason_kind || it.reasonKind || '').trim();
  const reason = String(it.reason_text || it.reason || it.reasonText || '').trim()
    || 'причина не распознана — смотрите журнал исполнителя';
  const what = String(it.what_to_do || it.whatToDo || '').trim();
  const profiles = normalizeReadyProfiles(it.ready_profiles || it.readyProfiles);
  return { reason, what, kind, profiles };
}

/** Тело кнопки «Повторить после исправления» (сервер проверит, устранена ли причина). */
export function retryAfterFixBody(item) {
  const it = item && typeof item === 'object' ? item : {};
  const cardId = String(it.card_id || it.id || '').trim();
  return cardId ? { action: 'retry_after_fix', task_id: cardId } : null;
}

/** Тело кнопки «Передать другому исполнителю». */
export function reassignReadyBody(item, profile) {
  const it = item && typeof item === 'object' ? item : {};
  const cardId = String(it.card_id || it.id || '').trim();
  const name = String(profile || '').trim();
  return (cardId && name) ? { action: 'reassign', task_id: cardId, profile: name } : null;
}

function decisionNeedsYou(raw) {
  if (!raw || typeof raw !== 'object') return false;
  if (raw.dismissed || raw.needs_you === false) return false;
  if (raw.auto_confirmed || raw.gate_duplicate || raw.gate_unclear || raw.duplicate_of || raw.echo) return false;
  const status = String(raw.status || '').toLowerCase();
  if (['accepted', 'rejected', 'dismissed', 'superseded'].includes(status)) return false;
  if (raw.needs_you === true || raw.needs_answer === true) return true;
  if (raw.open === false) return false;
  if (status === 'proposed' || status === 'discuss') return true;
  return raw.open === true && !status;
}

function approvalNeedsYou(raw) {
  if (!raw || typeof raw !== 'object') return false;
  if (raw.auto_confirmed || raw.gate_duplicate || raw.gate_unclear) return false;
  if (raw.needs_you === true) return true;
  if (raw.needs_you === false) return false;
  const state = String(raw.state || '').toLowerCase();
  if (state && state !== 'pending') return false;
  if (raw.actionable === false) return false;
  const actions = Array.isArray(raw.actions) ? raw.actions : [];
  return actions.length > 0 || (!state && !raw.actionable);
}

function stepNeedsYou(raw) {
  if (!raw || typeof raw !== 'object') return false;
  if (raw.auto_confirmed || raw.gate_duplicate || raw.gate_unclear) return false;
  const state = String(raw.state || 'open').toLowerCase();
  if (['done', 'dismissed', 'cancelled', 'answered', 'accepted'].includes(state)) return false;
  if (raw.needs_you === true) return true;
  if (raw.needs_you === false) return false;
  return state === 'open' || state === 'asked' || !state;
}

/** Свёрнутая строка «Принято, передано руководителю (N)»: согласия и автоподтверждения. */
export function consentItemsOf(detail) {
  const d = detail && typeof detail === 'object' ? detail : {};
  const raw = Array.isArray(d.consent_items) ? d.consent_items : null;
  if (raw) {
    return raw.filter((x) => x && typeof x === 'object').map((x) => ({
      kind: String(x.kind || ''),
      id: String(x.id || ''),
      title: String(x.title || '').trim(),
      label: String(x.label || 'Принято, передано руководителю').trim(),
      auto: Boolean(x.auto),
      at: Number(x.at || 0) || 0,
      time_text: String(x.time_text || '').trim(),
      undo: x.undo && typeof x.undo === 'object' ? x.undo : { action: 'consent_undo', target: { kind: String(x.kind || ''), id: String(x.id || '') } },
    })).filter((x) => x.id);
  }
  const out = [];
  for (const s of (Array.isArray(d.next_steps) ? d.next_steps : [])) {
    if (!s || typeof s !== 'object') continue;
    if (String(s.state || '').toLowerCase() === 'answered' && s.id) {
      out.push({ kind: 'step', id: String(s.id), title: String(s.text || ''), label: 'Принято, передано руководителю',
        auto: false, at: Number(s.user_action_at || 0) || 0, time_text: '',
        undo: { action: 'consent_undo', target: { kind: 'step', id: String(s.id) } } });
    }
  }
  return out;
}

/** Два подраздела блока: «Нужен ваш ответ» и «Согласовать». */
export function waitingGroups(detail) {
  const model = waitingModel(detail);
  const respond = [];
  const approve = [];
  for (const item of model.items) {
    if (item.kind === 'step' || item.kind === 'decision' || item.kind === 'approval') approve.push(item);
    else respond.push(item);
  }
  return { total: model.total, count: model.count, all: model.items, respond, approve };
}

/**
 * Всё, что входит в `needs_you_count` (K3/K5): вопросы, решения proposed,
 * разрешения, шаги needs_you, заблокированные карточки, лимиты, действия.
 * Один список для блока «Ждёт вас: N» в основном поле задачи — ни один пункт
 * не живёт только в правой колонке.
 *
 * @returns {{total:number, items:Array, count:number}}
 */
export function waitingModel(detail) {
  const d = detail && typeof detail === 'object' ? detail : {};
  const items = [];
  const seen = new Set();
  const add = (item) => {
    if (!item || !item.kind) return;
    const key = item.kind + '|' + String(item.id || item.card_id || item.title || '');
    if (seen.has(key)) return;
    seen.add(key);
    items.push(item);
  };

  // 1) Вопросы (блокирующие первыми — сортировка questionsModel).
  const qm = questionsModel(d);
  for (const q of qm.open) {
    if (!q || !q.id || !q.text) continue;
    add({ kind: 'question', id: q.id, title: q.text, instruction: q.why,
      card_id: q.card_id || '', question: q });
  }

  // 2) Решения в статусе proposed/discuss.
  for (const raw of (Array.isArray(d.decisions) ? d.decisions : [])) {
    if (!decisionNeedsYou(raw)) continue;
    add({
      kind: 'decision', id: String(raw.id || ''),
      title: String(raw.text || raw.title || 'Решение руководителя').trim(),
      instruction: String(raw.why || raw.status_hint
        || 'Руководитель предлагает решение — примите, отклоните или обсудите.').trim(),
      why: String(raw.why || '').trim(),
      actions: Array.isArray(raw.actions) ? raw.actions : [],
      importance: raw.importance && typeof raw.importance === 'object' ? raw.importance : null,
      importance_undone: Boolean(raw.importance_undone),
      review_state: String(raw.review_state || '').trim(),
      suspect: raw.gate_suspect && typeof raw.gate_suspect === 'object' ? raw.gate_suspect : null,
      linked_duplicates: Array.isArray(raw.linked_duplicates) ? raw.linked_duplicates : [],
      auto_confirm: raw.auto_confirmed ? String(raw.auto_confirm_text || '') : '',
      raw,
    });
  }

  // 3) Разрешения агентам (pending с действием).
  for (const raw of (Array.isArray(d.approvals) ? d.approvals : [])) {
    if (!approvalNeedsYou(raw)) continue;
    add({
      kind: 'approval', id: String(raw.id || ''),
      title: String(raw.description || raw.title || raw.kind || 'Разрешение участнику').trim(),
      instruction: String(raw.command || raw.note || '').trim(),
      profile: String(raw.profile || raw.member_title || '').trim(),
      actions: Array.isArray(raw.actions) ? raw.actions : [],
      importance: raw.importance && typeof raw.importance === 'object' ? raw.importance : null,
      importance_undone: Boolean(raw.importance_undone),
      review_state: String(raw.review_state || '').trim(),
      suspect: raw.gate_suspect && typeof raw.gate_suspect === 'object' ? raw.gate_suspect : null,
      linked_duplicates: Array.isArray(raw.linked_duplicates) ? raw.linked_duplicates : [],
      raw,
    });
  }

  // 4) Шаги плана с needs_you.
  for (const raw of (Array.isArray(d.next_steps) ? d.next_steps : [])) {
    if (!stepNeedsYou(raw)) continue;
    add({
      kind: 'step', id: String(raw.id || ''),
      title: String(raw.text || raw.title || 'Шаг плана').trim(),
      instruction: String(raw.why
        || (raw.returned_no_reply ? 'Руководитель не ответил на ваше согласие — шаг снова ждёт вашего решения.'
          : 'Шаг плана ждёт вашего решения: согласитесь, прокомментируйте или уберите его.')).trim(),
      state: String(raw.state || 'open'),
      due: raw.due || null,
      owner: String(raw.owner || '').trim(),
      linked_question: raw.question && typeof raw.question === 'object' ? raw.question : null,
      importance: raw.importance && typeof raw.importance === 'object' ? raw.importance : null,
      importance_undone: Boolean(raw.importance_undone),
      review_state: String(raw.review_state || '').trim(),
      suspect: raw.gate_suspect && typeof raw.gate_suspect === 'object' ? raw.gate_suspect : null,
      linked_duplicates: Array.isArray(raw.linked_duplicates) ? raw.linked_duplicates : [],
      no_reply_note: raw.returned_no_reply || raw.no_reply_note
        ? String(raw.no_reply_note || 'руководитель не ответил') : '',
      raw,
    });
  }

  // 5) Лимиты провайдера (в т.ч. из needs_you_items / limits).
  const explicit = [];
  if (Array.isArray(d.needs_you_items)) explicit.push(...d.needs_you_items);
  else if (d.needs_you && typeof d.needs_you === 'object' && Array.isArray(d.needs_you.items)) {
    explicit.push(...d.needs_you.items);
  } else if (Array.isArray(d.needs_you_list)) explicit.push(...d.needs_you_list);
  if (Array.isArray(d.blocked_waiting)) explicit.push(...d.blocked_waiting);
  if (Array.isArray(d.limits)) explicit.push(...d.limits);
  const limitSources = [];
  for (const raw of explicit) {
    if (!raw || typeof raw !== 'object') continue;
    if (limitLooksLike(raw) && String(raw.kind || '').toLowerCase() !== 'blocked') limitSources.push(raw);
  }
  const limitCardIds = new Set(limitSources.map((x) => String(x.card_id || x.task_id || x.id || '')));
  const seenLimits = new Set();
  for (const raw of limitSources) {
    const ni = normalizeNeedItem(raw, 'limit');
    if (!ni || ni.kind !== 'limit') continue;
    const key = ni.card_id || ni.id;
    if (!key || seenLimits.has(key)) continue;
    seenLimits.add(key);
    add({ ...ni, kind: 'limit', raw });
  }

  // 6) Заблокированные карточки: серверный blocked_waiting, затем подзадачи/дерево.
  const addBlocked = (raw) => {
    const cardId = String(raw.card_id || raw.id || raw.task_id || '').trim();
    if (!cardId || limitCardIds.has(cardId) || seenLimits.has(cardId)) return;
    const title = String(raw.title || raw.text || 'Заблокированная задача').trim();
    const reason = String(raw.instruction || raw.reason || raw.hint || '').trim();
    const ens = raw.executor_not_starting === true
      || (raw.executor_not_starting && typeof raw.executor_not_starting === 'object');
    const item = {
      kind: 'blocked', id: cardId, card_id: cardId, title,
      instruction: reason || 'Карточка остановлена и ждёт вашего ответа.',
      assignee: String(raw.assignee || raw.profile || '').trim(),
      importance: raw.importance && typeof raw.importance === 'object' ? raw.importance : null,
      importance_undone: Boolean(raw.importance_undone),
      review_state: String(raw.review_state || '').trim(),
      block_kind: String(raw.block_kind || (raw.blocked && raw.blocked.kind) || 'needs_input'),
      yes_label: blockedYesLabel({ title, instruction: reason, yes_label: raw.yes_label }),
      no_label: String(raw.no_label || 'Нет'),
      custom_answer: raw.custom_answer !== false,
      executor_not_starting: ens,
      reason_kind: String(raw.reason_kind || '').trim(),
      reason_text: String(raw.reason || '').trim(),
      what_to_do: String(raw.what_to_do || '').trim(),
      ready_profiles: normalizeReadyProfiles(raw.ready_profiles),
      failures: intOf(raw.failures, 0),
      readiness: raw.readiness && typeof raw.readiness === 'object' ? raw.readiness : null,
      raw,
    };
    if (ens) {
      item.title = title || 'Исполнитель не запускается';
      item.instruction = reason || 'Исполнитель не запускается.';
      item.yes_label = '';
      item.no_label = '';
      item.custom_answer = false;
    }
    add(item);
  };
  for (const raw of (Array.isArray(d.blocked_waiting) ? d.blocked_waiting : [])) {
    if (raw && typeof raw === 'object') addBlocked(raw);
  }
  for (const sub of (Array.isArray(d.subtasks) ? d.subtasks : [])) {
    if (!sub || typeof sub !== 'object' || !sub.blocked || typeof sub.blocked !== 'object') continue;
    addBlocked({ id: sub.id, card_id: sub.id, title: sub.title, assignee: sub.assignee,
      instruction: sub.blocked.reason, block_kind: sub.blocked.kind });
  }
  for (const node of (Array.isArray(d.tree) ? d.tree : [])) {
    if (!node || typeof node !== 'object' || String(node.status || '') !== 'blocked') continue;
    if (node.hold && typeof node.hold === 'object') continue;
    if (node.needs_you === false) continue;
    const diag = node.executor_not_starting && typeof node.executor_not_starting === 'object'
      ? node.executor_not_starting : null;
    addBlocked({ id: node.id, card_id: node.id, title: diag ? 'Исполнитель не запускается' : node.title,
      assignee: node.assignee,
      instruction: diag
        ? ('Причина: ' + String(diag.reason || 'причина не распознана') + '. '
          + String(diag.what_to_do || '')).trim()
        : (node.last_failure_error || node.block_reason || node.blocked_reason
          || node.reason || node.hint || node.summary_md || node.error),
      block_kind: diag ? 'executor_not_starting' : node.block_kind,
      executor_not_starting: diag ? true : false,
      reason_kind: diag ? String(diag.kind || '') : '',
      reason: diag ? String(diag.reason || '') : '',
      what_to_do: diag ? String(diag.what_to_do || '') : '',
      ready_profiles: diag ? diag.ready_profiles : [],
      readiness: diag ? diag.readiness : null,
      failures: diag ? diag.failures : 0 });
  }

  // 7) Действия владельцу вне системы (UAC и т. п.) — «Сделано».
  for (const raw of explicit) {
    if (!raw || typeof raw !== 'object') continue;
    if (String(raw.kind || '').toLowerCase() === 'limit' || limitLooksLike(raw)) continue;
    if (raw.blocked_card === true) continue;      // уже показано как блокировка
    const ni = normalizeNeedItem(raw, 'action');
    if (!ni || ni.kind !== 'action') continue;
    if (ni.card_id && seenLimits.has(ni.card_id)) continue;
    if (ni.card_id && items.some((x) => x.kind === 'blocked' && x.card_id === ni.card_id)) continue;
    add({ ...ni, kind: 'action', raw });
  }

  const total = waitingCountAll(d);
  return { total, items, count: items.length };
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
  acceptedConsentLine, waitingCountAll, waitingModel, waitingGroups, consentItemsOf,
  proposedAnswersOf, normalizeProposedAnswers, looksYesNo,
  blockedYesLabel, normalizeReadyProfiles, executorReasonOf, retryAfterFixBody,
  reassignReadyBody, subtaskStageLabel, normalizeSubtask, subtaskSummary, projectPercent,
  leadSummary, isProjectRoot, subtaskBadge, filterTasksByKids, normalizeQuestion,
  questionsModel, closedAutoLine, limitExplain, needsItemsOf, executionModel,
  execStatusLabel, execStatusTone,
  interruptedOf, projectModel, newQuestionIds,
};
