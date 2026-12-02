/**
 * task-map-model.js — правила карты задачи без DOM (W32-D, дефект 39).
 *
 * Здесь только чистые функции: раскладка, фильтр по виду узла, соседи для
 * подсветки связей, подписи и тон. Их проверяют тесты Node без браузера;
 * рисование (SVG, перетаскивание, масштаб) — в task-map.js.
 *
 * Источник данных — `GET /api/requests/<rid>/map`:
 * `{nodes: [{id, kind, title, status, ref}], edges: [{from, to, kind}]}`.
 */

/** Виды узлов в порядке колонок схемы (как на сервере, server/task_map.py). */
export const KINDS = ['task', 'step', 'plan_item', 'branch', 'question', 'decision', 'child', 'file', 'block'];

/** Подписи видов — единственный источник слов для схемы и списка. */
export const KIND_RU = {
  task: 'Задача',
  step: 'Этап',
  plan_item: 'Пункт плана',
  branch: 'Ветка',
  question: 'Вопрос',
  decision: 'Решение',
  child: 'Карточка',
  file: 'Файл',
  block: 'Блок',
};

/** Виды, у которых бывает свой смысл состояния; остальное — «как есть». */
export const STATUS_RU = {
  open: 'открыт',
  done: 'сделан',
  closed: 'закрыт',
  cancelled: 'снят',
  waiting: 'ждёт ответа',
  answered: 'отвечено',
  blocking: 'держит работу',
  dismissed: 'снят',
  proposed: 'предложено',
  agreed: 'согласовано',
  accepted: 'принято',
  partial: 'частично',
  rejected: 'отклонено',
  discuss: 'обсуждается',
  disputed: 'спорно',
  superseded: 'заменено',
  needs_material: 'нужен материал',
  declined: 'отклонена',
  custom: 'свой вариант',
  ok: 'на месте',
  missing: 'файла нет',
  outside: 'вне папки проекта',
  denied: 'не открыть',
  unknown: 'состояние неизвестно',
  todo: 'не начата',
  working: 'в работе',
  review: 'на проверке',
  failed: 'с ошибкой',
  queued: 'в очереди',
};

/** Виды связей по-русски (в подписи на схеме не выводим, нужны списку). */
export const EDGE_RU = {
  parent: 'входит в задачу',
  depends: 'зависит от',
  answer: 'ответ',
  result: 'результат',
};

/** Размер узла и шаг сетки схемы (px, до масштаба). */
export const NODE_W = 216;
export const NODE_H = 58;
export const GAP_X = 74;
export const GAP_Y = 22;

/** URL карты задачи. */
export function mapUrl(rid) {
  return `/api/requests/${encodeURIComponent(String(rid || ''))}/map`;
}

/** Подпись вида узла; неизвестный вид — «Узел». */
export function kindLabel(kind) {
  return KIND_RU[String(kind || '')] || 'Узел';
}

/**
 * Подпись состояния. Неизвестное состояние НЕ выдумываем: интерфейс обязан
 * показать его как нерешаемое (правило волны 32), а не угадывать смысл.
 */
export function statusLabel(status) {
  const key = String(status || '').toLowerCase();
  if (!key) return 'состояние неизвестно';
  return STATUS_RU[key] || `состояние «${key}»`;
}

/** Тон состояния: ok / warn / danger / muted (для цвета узла и чипа). */
export function statusTone(kind, status) {
  const key = String(status || '').toLowerCase();
  if (key === 'unknown' || key === '') return 'muted';
  if (['done', 'closed', 'agreed', 'accepted', 'answered', 'ok'].includes(key)) return 'ok';
  if (['failed', 'missing', 'blocked', 'error'].includes(key)) return 'danger';
  if (['proposed', 'waiting', 'disputed', 'blocking', 'needs_material', 'review', 'working',
    'outdated', 'stale', 'outside'].includes(key)) return 'warn';
  if (['rejected', 'declined', 'cancelled', 'dismissed', 'superseded', 'denied'].includes(key)) return 'muted';
  return 'muted';
}

/**
 * Раскладка узлов по колонкам видов.
 *
 * Колонки идут в порядке `KINDS`; внутри колонки узлы — в порядке ответа
 * сервера (он стабилен: этапы, вопросы, решения, дети, файлы). Каждая колонка
 * центрируется по вертикали относительно самой высокой — так «задача» стоит
 * посередине, а не в верхнем углу.
 *
 * @param {Array} nodes
 * @returns {{pos: Object<string,{x:number,y:number}>, columns: Array<Array<string>>,
 *            width:number, height:number}}
 */
export function layoutMap(nodes) {
  const list = Array.isArray(nodes) ? nodes.filter((n) => n && n.id) : [];
  const columns = [];
  const pos = {};
  for (const kind of KINDS) {
    const chunk = list.filter((n) => String(n.kind || '') === kind);
    if (chunk.length) columns.push(chunk);
  }
  // Виды вне контракта не теряем: их узлам нужна своя колонка, иначе они
  // окажутся в (0,0) поверх задачи и схема соврёт.
  const strangers = list.filter((n) => !KINDS.includes(String(n.kind || '')));
  if (strangers.length) columns.push(strangers);

  const heights = columns.map((col) => col.length * (NODE_H + GAP_Y) - GAP_Y);
  const tallest = heights.length ? Math.max(...heights) : 0;
  let colIndex = 0;
  for (const col of columns) {
    const offset = (tallest - heights[colIndex]) / 2;
    const x = colIndex * (NODE_W + GAP_X);
    col.forEach((node, row) => {
      pos[String(node.id)] = { x, y: offset + row * (NODE_H + GAP_Y) };
    });
    colIndex += 1;
  }
  return {
    pos,
    columns: columns.map((col) => col.map((n) => String(n.id))),
    width: columns.length ? columns.length * NODE_W + (columns.length - 1) * GAP_X : NODE_W,
    height: tallest || NODE_H,
  };
}

/** Видимые узлы: `filter` — вид или `'all'`; неизвестный вид фильтра — всё. */
export function filterNodes(nodes, filter) {
  const list = Array.isArray(nodes) ? nodes.filter((n) => n && n.id) : [];
  const key = String(filter || 'all');
  if (key === 'all' || !KINDS.includes(key)) return list;
  return list.filter((n) => String(n.kind || '') === key);
}

/** Связи, у которых оба конца видны (иначе линия вела бы в пустоту). */
export function visibleEdges(edges, nodes) {
  const ids = new Set((Array.isArray(nodes) ? nodes : []).map((n) => String((n && n.id) || '')));
  return (Array.isArray(edges) ? edges : []).filter((e) => e
    && ids.has(String(e.from || '')) && ids.has(String(e.to || '')));
}

/** Соседи узла по связям: `{nodes: Set, edges: Set}` — для подсветки. */
export function neighbors(edges, id) {
  const key = String(id || '');
  const nodeIds = new Set([key]);
  const edgeKeys = new Set();
  for (const e of Array.isArray(edges) ? edges : []) {
    if (!e) continue;
    const from = String(e.from || '');
    const to = String(e.to || '');
    if (from !== key && to !== key) continue;
    nodeIds.add(from);
    nodeIds.add(to);
    edgeKeys.add(edgeKey(e));
  }
  return { nodes: nodeIds, edges: edgeKeys };
}

/** Ключ связи для сравнения (одно место вместо строковых склеек по коду). */
export function edgeKey(edge) {
  const e = edge || {};
  return `${String(e.from || '')}>${String(e.to || '')}>${String(e.kind || 'parent')}`;
}

/** Сколько узлов каждого вида — для фильтра (чип «Файлы 3»). */
export function kindCounts(nodes) {
  const out = {};
  for (const node of Array.isArray(nodes) ? nodes : []) {
    const kind = String((node && node.kind) || '');
    if (!kind) continue;
    out[kind] = (out[kind] || 0) + 1;
  }
  return out;
}

/** Разбивка текста на строки для SVG: по словам, не больше `maxLines`. */
export function splitTitle(text, maxChars = 30, maxLines = 2) {
  const clean = String(text || '').replace(/\s+/g, ' ').trim();
  if (!clean) return [''];
  const words = clean.split(' ');
  const lines = [];
  let line = '';
  for (const word of words) {
    const next = line ? `${line} ${word}` : word;
    if (next.length > maxChars && line) {
      lines.push(line);
      line = word;
      if (lines.length === maxLines) { line = ''; break; }
    } else {
      line = next;
    }
  }
  if (line && lines.length < maxLines) lines.push(line);
  if (!lines.length) return [''];
  // «хвост» длинного названия не теряем молча: многоточие показывает обрезку
  if (lines.join(' ').length < clean.length) {
    const i = lines.length - 1;
    const last = lines[i];
    lines[i] = `${last.length >= maxChars ? last.slice(0, Math.max(1, maxChars - 1)) : last}…`;
  }
  return lines;
}

/** Путь связи: прямая с небольшим изгибом по горизонтали. */
export function edgePath(a, b) {
  const from = a || { x: 0, y: 0 };
  const to = b || { x: 0, y: 0 };
  const x1 = from.x + NODE_W;
  const y1 = from.y + NODE_H / 2;
  const x2 = to.x;
  const y2 = to.y + NODE_H / 2;
  if (x2 >= x1) {
    const mid = x1 + Math.max(18, (x2 - x1) / 2);
    return `M ${x1} ${y1} C ${mid} ${y1}, ${mid} ${y2}, ${x2} ${y2}`;
  }
  // связь «назад» (ответ, результат): обходим узлы снизу
  const under = Math.max(y1, y2) + NODE_H * 0.9;
  return `M ${x1} ${y1} C ${x1 + 40} ${under}, ${x2 - 40} ${under}, ${x2} ${y2}`;
}

/** Строки режима «список»: по видам, с числом связей у узла. */
export function listRows(nodes, edges) {
  const list = Array.isArray(nodes) ? nodes.filter((n) => n && n.id) : [];
  const links = Array.isArray(edges) ? edges : [];
  const rows = [];
  for (const kind of KINDS) {
    const chunk = list.filter((n) => String(n.kind || '') === kind);
    for (const node of chunk) {
      const id = String(node.id);
      const count = links.filter((e) => e && (String(e.from) === id || String(e.to) === id)).length;
      rows.push({ id, kind, title: String(node.title || ''), status: String(node.status || ''),
        links: count });
    }
  }
  // Узлы вне контракта — в конец, чтобы список не терял данные.
  for (const node of list) {
    if (KINDS.includes(String(node.kind || ''))) continue;
    const id = String(node.id);
    rows.push({ id, kind: String(node.kind || ''), title: String(node.title || ''),
      status: String(node.status || ''),
      links: links.filter((e) => e && (String(e.from) === id || String(e.to) === id)).length });
  }
  return rows;
}

/** Текст карточки узла: вид, состояние, сколько связей и с кем. */
export function nodeCard(map, id) {
  const nodes = Array.isArray(map && map.nodes) ? map.nodes : [];
  const edges = Array.isArray(map && map.edges) ? map.edges : [];
  const node = nodes.find((n) => String(n.id) === String(id)) || null;
  if (!node) return null;
  const byId = new Map(nodes.map((n) => [String(n.id), n]));
  const links = [];
  for (const edge of edges) {
    if (!edge) continue;
    const from = String(edge.from || '');
    const to = String(edge.to || '');
    if (from !== String(id) && to !== String(id)) continue;
    const other = byId.get(from === String(id) ? to : from);
    if (!other) continue;
    links.push({ kind: String(edge.kind || 'parent'), direction: from === String(id) ? 'out' : 'in',
      title: String(other.title || ''), id: String(other.id), nodeKind: String(other.kind || '') });
  }
  return { node, links };
}

/** «Вписать»: масштаб и сдвиг, при которых схема целиком в окне. */
export function fitView(size, box, pad = 16) {
  const width = Math.max(1, Number(size && size.width) || 1);
  const height = Math.max(1, Number(size && size.height) || 1);
  const bw = Math.max(1, Number(box && box.width) || 1);
  const bh = Math.max(1, Number(box && box.height) || 1);
  const scale = Math.min((width - pad * 2) / bw, (height - pad * 2) / bh, 1.4);
  const k = Math.max(0.2, Math.min(2.5, scale));
  return {
    scale: k,
    x: (width - bw * k) / 2,
    y: (height - bh * k) / 2,
  };
}

/**
 * Раскладка, присланная сервером (K4): `{pos, width, height}`.
 *
 * Координаты считает сервер и кеширует по отпечатку; клиент их НЕ пересчитывает
 * (дефект 63). Старый сервер без `x/y` не ломает блок: тогда и только тогда
 * работает прежняя колонковая раскладка — это совместимость, а не норма.
 */
export function layoutFromServer(map) {
  const nodes = Array.isArray(map && map.nodes) ? map.nodes : [];
  const pos = {};
  let complete = nodes.length > 0;
  let maxX = 0;
  let maxY = 0;
  for (const node of nodes) {
    const id = String(node.id);
    const x = Number(node.x);
    const y = Number(node.y);
    if (!Number.isFinite(x) || !Number.isFinite(y)) { complete = false; break; }
    pos[id] = { x, y };
    maxX = Math.max(maxX, x + (Number(node.w) || NODE_W));
    maxY = Math.max(maxY, y + (Number(node.h) || NODE_H));
  }
  if (complete) {
    const canvas = (map && map.canvas) || {};
    return {
      pos,
      width: Number(canvas.w) || maxX || NODE_W,
      height: Number(canvas.h) || maxY || NODE_H,
      fromServer: true,
    };
  }
  const fallback = layoutMap(nodes);
  return { pos: fallback.pos, width: fallback.width, height: fallback.height, fromServer: false };
}

/**
 * Отпечаток карты на клиенте: сравнивается с серверным `fingerprint`.
 * Нужен и старому серверу (поля нет), и проверке «данные те же — DOM не трогаем».
 */
export function mapFingerprint(map) {
  const nodes = Array.isArray(map && map.nodes) ? map.nodes : [];
  const edges = Array.isArray(map && map.edges) ? map.edges : [];
  let h1 = 2166136261;
  const step = (text) => {
    const value = String(text == null ? '' : text);
    for (let i = 0; i < value.length; i += 1) {
      h1 ^= value.charCodeAt(i);
      h1 = Math.imul(h1, 16777619);
    }
    h1 ^= 0x1f;
    h1 = Math.imul(h1, 16777619);
  };
  for (const node of nodes) {
    step(node.id); step(node.kind); step(node.title); step(node.status);
    step(node.summary); step(node.x); step(node.y);
  }
  for (const edge of edges) { step(edge.from); step(edge.to); step(edge.kind); }
  return `${nodes.length}:${edges.length}:${(h1 >>> 0).toString(36)}`;
}

/** Якорь замечания K3 по виду узла: `{kind, id}` или `null` (без привязки). */
export function anchorForNode(node) {
  if (!node) return null;
  const kind = String(node.kind || '');
  const id = String((node.ref && node.ref.id) || node.id || '');
  if (!id) return null;
  if (kind === 'block') return { kind: 'block', id };
  if (kind === 'decision') return { kind: 'decision', id };
  if (kind === 'file') return { kind: 'file', id };
  return null;
}

/** Подпись якоря: «к блоку «Смета»». */
export function anchorCaption(node) {
  const kind = String((node && node.kind) || '');
  const where = kind === 'block' ? 'блоку' : kind === 'decision' ? 'решению'
    : kind === 'file' ? 'файлу' : 'узлу';
  const title = String((node && node.title) || '').trim();
  return title ? `к ${where} «${title.length > 40 ? title.slice(0, 39) + '…' : title}»` : `к ${where}`;
}
