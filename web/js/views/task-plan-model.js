/**
 * task-plan-model.js — модель блока «План» страницы задачи (волна 32, пакет C1).
 *
 * Контракт B1 (`docs/WAVE32-RULES.md`, «Общий контракт между пакетами»):
 *
 *   GET /api/requests/<rid>/plan и поле `plan` в детали задачи:
 *   {state: none|draft|discussing|approved|handed_over, version, agreed, total,
 *    items: [{id, text, kind: step|question|decision|risk,
 *             status: proposed|agreed|disputed|rejected, needs_material,
 *             thread: [{at, by, kind: agree|disagree|material|discuss|reply,
 *                       text, attachments}], updated_at}],
 *    branches: [{id, title, status: proposed|accepted|declined|custom,
 *                custom_text, task_id}]}
 *
 * Здесь только чистые функции: ни DOM, ни сети. Их проверяют node-тесты
 * (`tests/task-plan.test.mjs`), вид собирает `task-plan.js`.
 *
 * Правило волны 32: НЕИЗВЕСТНОЕ состояние интерфейс рисует как нерешаемое —
 * без кнопок и вне счётчиков. Поэтому `planModel` возвращает `known: false`
 * для всего, чего нет в контракте, и ни одного «можно нажать».
 */

/* ─────────────────────────────────────────────────────────── слова и статусы */

/** Состояния плана словами для человека (контракт B1). */
export const PLAN_STATE_RU = {
  none: { label: 'плана пока нет', tone: 'muted' },
  draft: { label: 'черновик — ждёт вашего согласования', tone: 'warn' },
  discussing: { label: 'обсуждается', tone: 'info' },
  approved: { label: 'согласован', tone: 'ok' },
  handed_over: { label: 'передан в работу', tone: 'ok' },
};

/** Состояния, в которых план ещё можно обсуждать и согласовывать. */
export const OPEN_STATES = ['draft', 'discussing'];

/** Вид пункта плана — словами. */
export const ITEM_KIND_RU = {
  step: 'шаг',
  question: 'вопрос',
  decision: 'решение',
  risk: 'риск',
};

/** Статус пункта — подпись и тон чипа. */
export const ITEM_STATUS_RU = {
  proposed: { label: 'предложен', tone: 'muted' },
  agreed: { label: 'согласовано', tone: 'ok' },
  disputed: { label: 'спорный', tone: 'warn' },
  rejected: { label: 'отклонён', tone: 'danger' },
};

/** Ответ человека по пункту — словами (для истории обсуждения). */
export const RESPONSE_RU = {
  agree: 'согласен',
  disagree: 'не согласен',
  material: 'нужен материал',
  discuss: 'обсудить',
  reply: 'ответ руководителя',
};

/* ───────────────────────────────────────────────────────────── помощники */

/** Строка без лишних пробелов; `limit` — обрезка с многоточием. */
function txt(value, limit) {
  const s = String(value === null || value === undefined ? '' : value).trim();
  if (!s) return '';
  return limit && s.length > limit ? s.slice(0, limit) + '…' : s;
}

/** Неотрицательное целое из чего угодно. */
function num(value) {
  const n = Number(value);
  return Number.isFinite(n) && n > 0 ? Math.floor(n) : 0;
}

/** Одно событие треда пункта — плоское и безопасное для вида. */
function threadEntry(raw, i) {
  const e = raw && typeof raw === 'object' ? raw : {};
  const kind = String(e.kind || 'reply');
  return {
    key: txt(e.id, 40) || 'e' + (i + 1),
    at: Number(e.at) || 0,
    by: txt(e.by, 64),
    kind: Object.prototype.hasOwnProperty.call(RESPONSE_RU, kind) ? kind : 'reply',
    kindLabel: RESPONSE_RU[kind] || RESPONSE_RU.reply,
    text: txt(e.text, 4000),
    attachments: Array.isArray(e.attachments)
      ? e.attachments.map((a) => (typeof a === 'string' ? a : txt(a && (a.path || a.name), 400)))
        .filter(Boolean).slice(0, 30)
      : [],
  };
}

/** Статус пункта: подпись и тон (неизвестное — «предложен», но без кнопок). */
export function itemStatusMeta(status) {
  const key = String(status || '');
  return Object.prototype.hasOwnProperty.call(ITEM_STATUS_RU, key)
    ? Object.assign({ status: key }, ITEM_STATUS_RU[key])
    : { status: key, label: 'состояние неизвестно', tone: 'muted' };
}

/** Подпись вида пункта; неизвестный вид — «шаг» (текст важнее ярлыка). */
export function itemKindLabel(kind) {
  const key = String(kind || '');
  return ITEM_KIND_RU[key] || ITEM_KIND_RU.step;
}

/* ───────────────────────────────────────────────────────────────── модель */

/**
 * План из детали задачи — в одном виде для вида и тестов.
 *
 * @param {object|null} plan `detail.plan` (или ответ `GET .../plan`)
 * @returns {{present:boolean, known:boolean, state:string, stateLabel:string,
 *   stateTone:string, version:number, total:number, agreed:number, disputed:number,
 *   rejected:number, proposed:number, needsMaterial:number,
 *   items:Array<object>, branches:Array<object>,
 *   approved:boolean, canApprove:boolean, canReopen:boolean, needsDisputedOk:boolean}}
 */
export function planModel(plan) {
  const box = plan && typeof plan === 'object' ? plan : null;
  // Ответ `GET …/plan` приходит обёрнутым (`{plan, root_id}`) — принимаем обе формы.
  const p = box && box.plan && typeof box.plan === 'object' ? box.plan : box;
  if (!p || String(p.state || 'none') === 'none' || !p.state) {
    return {
      present: false, known: true, state: 'none', stateLabel: PLAN_STATE_RU.none.label,
      stateTone: PLAN_STATE_RU.none.tone, version: 0, total: 0, agreed: 0, disputed: 0,
      rejected: 0, proposed: 0, needsMaterial: 0, items: [], branches: [],
      approved: false, canApprove: false, canReopen: false, needsDisputedOk: false,
    };
  }

  const state = String(p.state || '');
  const meta = Object.prototype.hasOwnProperty.call(PLAN_STATE_RU, state)
    ? PLAN_STATE_RU[state] : { label: 'состояние неизвестно', tone: 'muted' };
  const known = state !== 'none' && Object.prototype.hasOwnProperty.call(PLAN_STATE_RU, state);

  const rawItems = Array.isArray(p.items) ? p.items : [];
  const items = rawItems.filter((it) => it && typeof it === 'object').map((it, i) => {
    const statusMeta = itemStatusMeta(it.status);
    const thread = (Array.isArray(it.thread) ? it.thread : [])
      .filter((e) => e && typeof e === 'object')
      .map(threadEntry);
    return {
      id: txt(it.id, 40) || 'i' + (i + 1),
      text: txt(it.text, 2000) || 'Пункт ' + (i + 1),
      kind: txt(it.kind, 24) || 'step',
      kindLabel: itemKindLabel(it.kind),
      status: statusMeta.status,
      statusLabel: statusMeta.label,
      statusTone: statusMeta.tone,
      needsMaterial: it.needs_material === true,
      thread,
      updatedAt: Number(it.updated_at) || 0,
      // Кнопки ответа — только у известного статуса и только пока план открыт.
      canRespond: OPEN_STATES.includes(state) && Object.prototype.hasOwnProperty.call(ITEM_STATUS_RU, statusMeta.status),
    };
  });

  const rawBranches = Array.isArray(p.branches) ? p.branches : [];
  const branches = rawBranches.filter((b) => b && typeof b === 'object').map((b, i) => {
    const status = ['proposed', 'accepted', 'declined', 'custom'].includes(String(b.status))
      ? String(b.status) : 'proposed';
    return {
      id: txt(b.id, 40) || 'b' + (i + 1),
      title: txt(b.title, 300) || 'Ветка ' + (i + 1),
      status,
      customText: txt(b.custom_text, 1200),
      taskId: txt(b.task_id, 40),
      canDecide: OPEN_STATES.includes(state) && branchesOpen(status),
    };
  });

  const count = (status) => items.filter((it) => it.status === status).length;
  const agreed = count('agreed');
  const disputed = count('disputed');
  const approved = state === 'approved' || state === 'handed_over';
  // Числа берём из сервера, если он их прислал: сервер — источник правды
  // (пункт мог быть согласован раньше, чем клиент это увидел).
  const total = num(p.total) || items.length;
  return {
    present: true,
    known,
    state,
    stateLabel: meta.label,
    stateTone: meta.tone,
    version: num(p.version),
    total,
    agreed: p.agreed === undefined || p.agreed === null ? agreed : num(p.agreed),
    disputed,
    rejected: count('rejected'),
    proposed: count('proposed'),
    needsMaterial: items.filter((it) => it.needsMaterial).length,
    items,
    branches,
    approved,
    canApprove: known && OPEN_STATES.includes(state) && items.length > 0,
    canReopen: known && approved,
    needsDisputedOk: disputed > 0,
  };
}

/** Ветка ещё ждёт решения человека (иначе кнопки «Да / Нет» не нужны). */
function branchesOpen(status) {
  return status === 'proposed' || status === 'custom';
}

/**
 * Краткая суть в заголовке блока: «согласовано 3 из 5», «спорных: 1»,
 * «нужен материал: 1». У неизвестного состояния счётчиков НЕТ (правило волны 32).
 *
 * @param {object|null} plan
 * @returns {Array<{text:string, tone:string}>}
 */
export function planSummaryChips(plan) {
  const m = planModel(plan);
  if (!m.present || !m.known) return [];
  const chips = [];
  if (m.total > 0) {
    chips.push({
      text: 'согласовано ' + m.agreed + ' из ' + m.total,
      tone: m.agreed >= m.total ? 'ok' : 'muted',
    });
  }
  if (m.disputed > 0) chips.push({ text: 'спорных: ' + m.disputed, tone: 'warn' });
  if (m.needsMaterial > 0) {
    chips.push({ text: 'нужен материал: ' + m.needsMaterial, tone: 'info' });
  }
  return chips;
}

/**
 * «Утверждённый пакет» — только согласованное (контракт B2). Пока пакета нет,
 * `present: false`: блок не рисует пустых ссылок.
 *
 * Терпимость к форме ответа — не украшение: B2 отдаёт `{package: {...}}` с
 * `files` как объектом `{approved, journal}` (два файла), а сборка — тот же
 * объект внутри `package`. Список файлов тоже принимается: форма контракта
 * ещё дописывается, клиент не должен падать от смены формы.
 *
 * @param {object|null} pkg ответ `GET /api/requests/<rid>/package`
 * @returns {{present:boolean, state:string, files:Array<{name:string,path:string}>,
 *   journal:number, builtAt:number}}
 */
export function packageModel(pkg) {
  const box = pkg && typeof pkg === 'object' ? pkg : null;
  const p = box && box.package && typeof box.package === 'object' ? box.package : box;
  if (!p) return { present: false, state: '', files: [], journal: 0, builtAt: 0 };

  const files = [];
  const rawList = Array.isArray(p.files) ? p.files
    : (p.approved && Array.isArray(p.approved.files) ? p.approved.files : null);
  if (rawList) {
    for (const f of rawList) {
      if (!f || typeof f !== 'object') continue;
      const path = txt(f.path || f.name, 400);
      if (path) files.push({ name: txt(f.name, 200) || baseName(path), path });
    }
  } else if (p.files && typeof p.files === 'object') {
    // Форма B2: два файла — утверждённый пакет и журнал обсуждения.
    const pairs = [['Утверждённый пакет', p.files.approved], ['Журнал обсуждения', p.files.journal]];
    for (const [name, path] of pairs) {
      const value = txt(path, 400);
      if (value) files.push({ name, path: value });
    }
  }
  const journal = Array.isArray(p.journal) ? p.journal.length : num(p.journal_count);
  const handovers = (Array.isArray(p.handovers) ? p.handovers : [])
    .filter((h) => h && typeof h === 'object')
    .map((h) => ({ roomId: txt(h.room_id, 32), taskId: txt(h.task_id, 40), at: Number(h.at) || 0 }))
    .filter((h) => h.roomId || h.taskId);
  return {
    present: files.length > 0,
    state: txt(p.state, 24),
    files: files.slice(0, 20),
    journal,
    handovers,
    builtAt: Number(p.built_at) || 0,
  };
}

/** Имя файла из пути (для подписи ссылки, когда сервер дал только путь). */
function baseName(path) {
  const parts = String(path || '').split(/[\\/]/).filter(Boolean);
  return parts.length ? parts[parts.length - 1] : String(path || '');
}

export default {
  planModel, planSummaryChips, itemStatusMeta, itemKindLabel, packageModel,
  PLAN_STATE_RU, ITEM_STATUS_RU, ITEM_KIND_RU, RESPONSE_RU, OPEN_STATES,
};
