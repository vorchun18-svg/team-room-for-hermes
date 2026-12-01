/**
 * report-build.js — «Построить отчёт из данных задачи» (W32-D, дефект 39).
 *
 * Зачем: у задачи может быть отчёт с нулём блоков (или не быть вовсе). Раньше
 * такой случай выглядел как «задача не найдена» — тупик. Теперь человек видит
 * объяснение и кнопку «Построить»: отчёт собирается из того, что уже есть в
 * задаче (этапы, вопросы, решения, карточки, файлы), без вызова моделей и без
 * записи на диск. Это не заменяет отчёт команды — это понятная отправная точка.
 *
 * Спецификация — формат reportkit (report/index.js рисует её тем же
 * рендерером, что и отчёт агента): heading / callout / stats / table / checklist.
 */

/** Состояния по-русски — те же слова, что в карте задачи (odин смысл — одно имя). */
const STATE_RU = {
  open: 'открыт', done: 'сделан', closed: 'закрыт', cancelled: 'снят',
  waiting: 'ждёт ответа', answered: 'отвечено', blocking: 'держит работу',
  dismissed: 'снят', proposed: 'предложено', agreed: 'согласовано',
  accepted: 'принято', rejected: 'отклонено', discuss: 'обсуждается',
  disputed: 'спорно', superseded: 'заменено', todo: 'не начата',
  working: 'в работе', review: 'на проверке', failed: 'с ошибкой', queued: 'в очереди',
  ok: 'на месте', missing: 'файла нет', outside: 'вне папки проекта', denied: 'не открыть',
};

const ROLE_RU = {
  worker: 'исполнитель', orchestrator: 'руководитель', critic: 'критик',
  synthesizer: 'свод', reviewer: 'проверяющий',
};

function label(status) {
  const key = String(status || '').toLowerCase();
  if (!key) return 'состояние неизвестно';
  return STATE_RU[key] || `состояние «${key}»`;
}

function text(value, limit = 200) {
  const s = String(value === null || value === undefined ? '' : value).replace(/\s+/g, ' ').trim();
  return s.length > limit ? `${s.slice(0, limit - 1)}…` : s;
}

/** Файлы задачи: папки раскрываем на один уровень. */
function flattenFiles(items, out = []) {
  for (const item of Array.isArray(items) ? items : []) {
    if (!item || typeof item !== 'object') continue;
    if (item.kind === 'folder' && Array.isArray(item.items)) flattenFiles(item.items, out);
    else if (item.title || item.path) out.push(item);
  }
  return out;
}

/**
 * Собрать отчёт по данным задачи.
 * @param {object} detail RequestDetail (GET /api/requests/{id})
 * @returns {{version:number,title:string,subtitle:string,summary:string,blocks:Array}}
 */
export function buildReportFromTask(detail) {
  const d = detail && typeof detail === 'object' ? detail : {};
  const steps = (Array.isArray(d.next_steps) ? d.next_steps : [])
    .map((s) => (typeof s === 'string' ? { text: s, state: 'open' } : s))
    .filter((s) => s && text(s.text));
  const questions = (Array.isArray(d.open_questions) ? d.open_questions : [])
    .map((q) => (typeof q === 'string' ? { text: q } : q))
    .filter((q) => q && text(q.text));
  const decisions = (Array.isArray(d.decisions) ? d.decisions : [])
    .map((x) => (typeof x === 'string' ? { text: x, status: 'proposed' } : x))
    .filter((x) => x && text(x.text));
  const cards = (Array.isArray(d.tree) ? d.tree : [])
    .filter((n) => n && n.id && String(n.id) !== String(d.id || ''));
  const files = flattenFiles(d.artifacts);

  const title = text(d.title_short || d.title || 'Отчёт по задаче', 120);
  const blocks = [];

  blocks.push({
    type: 'callout',
    tone: 'info',
    title: 'Отчёт собран из данных задачи',
    md: 'Готового отчёта команды не было (ноль блоков), поэтому приложение собрало сводку '
      + 'по тому, что уже есть в задаче: этапы, вопросы, решения, карточки и файлы. '
      + 'Модели не вызывались — это снимок текущего состояния.',
  });

  blocks.push({
    type: 'stats',
    items: [
      { label: 'Этапов', value: steps.length, tone: 'info' },
      { label: 'Вопросов', value: questions.length, tone: questions.length ? 'warn' : 'info' },
      { label: 'Решений', value: decisions.length, tone: 'info' },
      { label: 'Карточек', value: cards.length, tone: 'info' },
      { label: 'Файлов', value: files.length, tone: 'info' },
    ],
  });

  if (steps.length) {
    blocks.push({ type: 'heading', text: 'Этапы', level: 2 });
    blocks.push({
      type: 'table',
      title: 'Что намечено и в каком состоянии',
      sortable: true,
      filter: true,
      columns: [
        { key: 'step', label: 'Этап' },
        { key: 'state', label: 'Состояние', type: 'status' },
        { key: 'owner', label: 'Кто ведёт' },
      ],
      rows: steps.map((s) => ({
        step: text(s.text, 160), state: label(s.state || 'open'),
        owner: text(s.owner || '—', 40),
      })),
    });
  }

  if (questions.length) {
    blocks.push({ type: 'heading', text: 'Вопросы', level: 2 });
    blocks.push({
      type: 'table',
      title: 'Что ждёт ответа человека',
      sortable: true,
      filter: true,
      columns: [
        { key: 'question', label: 'Вопрос' },
        { key: 'state', label: 'Состояние', type: 'status' },
        { key: 'answer', label: 'Ответ' },
      ],
      rows: questions.map((q) => ({
        question: text(q.text, 160),
        state: label(q.answered ? 'answered' : (q.state || 'waiting')),
        answer: text(q.answer || '—', 120),
      })),
    });
  }

  if (decisions.length) {
    blocks.push({ type: 'heading', text: 'Решения', level: 2 });
    blocks.push({
      type: 'table',
      title: 'Что уже решено',
      sortable: true,
      filter: true,
      columns: [
        { key: 'decision', label: 'Решение' },
        { key: 'state', label: 'Состояние', type: 'status' },
      ],
      rows: decisions.map((x) => ({ decision: text(x.text, 180), state: label(x.status) })),
    });
  }

  if (cards.length) {
    blocks.push({ type: 'heading', text: 'Карточки исполнителей', level: 2 });
    blocks.push({
      type: 'table',
      title: 'Кто чем занят',
      sortable: true,
      filter: true,
      columns: [
        { key: 'card', label: 'Карточка' },
        { key: 'role', label: 'Роль' },
        { key: 'state', label: 'Состояние', type: 'status' },
      ],
      rows: cards.map((n) => ({
        card: text(n.title || n.id, 120),
        role: ROLE_RU[String(n.role || '')] || text(n.role || 'исполнитель', 40),
        state: label(n.status),
      })),
    });
  }

  if (files.length) {
    blocks.push({ type: 'heading', text: 'Файлы', level: 2 });
    blocks.push({
      type: 'checklist',
      items: files.slice(0, 40).map((f) => ({
        text: text(f.title || f.path, 180),
        done: String(f.state || (f.exists ? 'ok' : 'missing')) === 'ok',
      })),
    });
  }

  if (blocks.length <= 2) {
    blocks.push({
      type: 'callout',
      tone: 'warn',
      title: 'Пока почти нечего показывать',
      md: 'В задаче ещё нет этапов, вопросов, решений, карточек и файлов. '
        + 'Отчёт наполнится, когда команда начнёт работу: обновите страницу позже.',
    });
  }

  const summaryText = `Снимок задачи «${title}»: этапов — ${steps.length}, вопросов — ${questions.length}, `
    + `решений — ${decisions.length}, карточек — ${cards.length}, файлов — ${files.length}.`;

  return {
    version: 1,
    title: `Отчёт по задаче: ${title}`,
    subtitle: 'Собран приложением из данных задачи · модели не вызывались',
    summary: summaryText,
    blocks,
  };
}

export default buildReportFromTask;
