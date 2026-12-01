/**
 * task-map.js — блок «Карта задачи» (W32-D, дефект 39).
 *
 * Что это: интерактивная схема одной задачи — узлы (задача, этапы, пункты
 * плана, ветки, вопросы, решения, карточки, файлы) и связи между ними. Граф
 * строит сервер (`GET /api/requests/<rid>/map`, server/task_map.py) из данных
 * задачи: моделей нет, задержек нет, повторный показ не меняет данные.
 *
 * Что умеет:
 *  - перетаскивание: схема двигается мышью, узлы — за себя;
 *  - масштаб колесом (вокруг курсора) и кнопками «+» / «−» / «Вписать»;
 *  - клик по узлу открывает карточку: вид, состояние, связи и переходы;
 *  - подсветка связей выбранного узла (остальное притухает);
 *  - фильтр по виду узла (чипы с количеством);
 *  - режим «список» — для клавиатуры и узкого окна (сам включается < 640 px);
 *  - «развернуть на весь экран» (Esc — свернуть).
 *
 * Данные не выдумываются: неизвестное состояние подписывается честно
 * («состояние «…»»), пустая карта объясняется, а не показывается пустотой.
 */
import { h, s } from '../util.js';
import { icon } from '../icons.js';
import { ensureCss, skeleton, errorBanner, emptyState } from '../ui.js';
import { errorText } from '../text-ru.js';
import {
  KINDS, NODE_W, NODE_H, mapUrl, kindLabel, statusLabel, statusTone, layoutMap,
  filterNodes, visibleEdges, neighbors, edgeKey, kindCounts, splitTitle, edgePath,
  listRows, nodeCard, fitView,
} from './task-map-model.js';

const STYLE = 'css/task-map.css';
/** Уже этого окна схема уступает списку: узлы 216 px в нём не читаются. */
const NARROW_PX = 760;

/** Окно узкое? Смотрим ОКНО, а не ширину блока: блок бывает узким и на широком
 *  экране (правая колонка), и подменять там схему списком нельзя — человек сам
 *  выбрал раскладку. */
function isNarrowWindow() {
  if (typeof document === 'undefined') return false;
  const root = document.documentElement || {};
  const width = Number(root.clientWidth || (typeof window !== 'undefined' ? window.innerWidth : 0) || 0);
  return width > 0 && width < NARROW_PX;
}
const MIN_SCALE = 0.3;
const MAX_SCALE = 2.6;

/** Убрать узел из дерева: `remove()` есть не везде (мини-DOM в тестах). */
function detach(node) {
  if (!node || !node.parentNode) return;
  const parent = node.parentNode;
  if (typeof parent.removeChild === 'function') parent.removeChild(node);
  else if (typeof node.remove === 'function') node.remove();
}

/** Чип фильтра по виду. */
function filterChip(label, count, active, onclick) {
  return h('button', {
    class: 'tm-chip' + (active ? ' is-active' : ''),
    type: 'button',
    'aria-pressed': active ? 'true' : 'false',
    onclick,
  }, h('span', { class: 'tm-chip__label' }, label),
  count === null || count === undefined ? null : h('span', { class: 'tm-chip__n' }, String(count)));
}

/** Маленький чип вида узла (в карточке и списке). */
function kindChip(kind) {
  return h('span', { class: 'tm-kind tm-kind--' + String(kind || 'other') }, kindLabel(kind));
}

/** Чип состояния с тоном. */
function statusChip(kind, status) {
  const tone = statusTone(kind, status);
  return h('span', { class: 'tm-status tm-status--' + tone }, statusLabel(status));
}

/**
 * Блок «Карта задачи».
 * @param {object} detail RequestDetail
 * @param {object} ctx { api, room, toast }
 * @param {{defaultList?:boolean}} [opts]
 * @returns {HTMLElement|null}
 */
export function renderTaskMap(detail, ctx, opts = {}) {
  const rid = String((detail && detail.id) || '');
  if (!rid) return null;
  ensureCss(STYLE);

  const root = h('div', { class: 'card tm', 'data-map': rid });
  const filters = h('div', { class: 'tm__filters', role: 'group', 'aria-label': 'Фильтр по виду узла' });
  const zoomOut = h('button', { class: 'tm-btn', type: 'button', title: 'Уменьшить', 'aria-label': 'Уменьшить' }, '−');
  const zoomIn = h('button', { class: 'tm-btn', type: 'button', title: 'Увеличить', 'aria-label': 'Увеличить' }, '+');
  const zoomValue = h('span', { class: 'tm__zoom small muted', 'aria-live': 'polite' }, '100 %');
  const fitBtn = h('button', { class: 'btn btn--ghost btn--sm', type: 'button', title: 'Показать схему целиком' },
    icon('unfold', { size: 12 }), h('span', {}, 'Вписать'));
  const modeBtn = h('button', {
    class: 'btn btn--ghost btn--sm', type: 'button', 'aria-pressed': 'false',
    title: 'Показать карту списком — удобно с клавиатуры и в узком окне',
  }, icon('list-unordered', { size: 12 }), h('span', {}, 'Список'));
  const fullBtn = h('button', {
    class: 'btn btn--ghost btn--sm', type: 'button', 'aria-pressed': 'false',
    title: 'Развернуть карту на весь экран',
  }, icon('map', { size: 12 }), h('span', {}, 'На весь экран'));
  const refreshBtn = h('button', { class: 'btn btn--ghost btn--sm', type: 'button', title: 'Перечитать данные задачи' },
    icon('refresh', { size: 12 }), h('span', {}, 'Обновить'));

  const bar = h('div', { class: 'tm__bar' },
    filters,
    h('span', { class: 'spacer' }),
    h('div', { class: 'tm__tools' }, zoomOut, zoomValue, zoomIn, fitBtn, modeBtn, fullBtn, refreshBtn));

  const stage = h('div', { class: 'tm__stage', 'aria-busy': 'true' }, skeleton(4));
  const hint = h('p', { class: 'tm__hint small muted' });
  root.appendChild(bar);
  root.appendChild(stage);
  root.appendChild(hint);

  const state = {
    map: null,
    filter: 'all',
    scale: 1,
    tx: 0,
    ty: 0,
    selected: null,
    list: false,
    narrow: false,
    error: null,
    loading: false,
    overrides: new Map(), // id → {x,y}: узел, сдвинутый человеком
  };

  // --- элементы схемы (пересоздаются при смене данных/фильтра) -------------
  let svg = null;
  let world = null;
  let edgeLayer = null;
  let nodeLayer = null;
  let listBox = null;
  let panel = null;
  let stageWidth = 0;

  /* ─────────────────────────────────────────────────────── данные ──────── */

  async function load(quiet) {
    if (state.loading) return;
    state.loading = true;
    if (!quiet) {
      stage.textContent = '';
      stage.appendChild(skeleton(4));
      stage.setAttribute('aria-busy', 'true');
    }
    try {
      const payload = await ctx.api.get(mapUrl(rid));
      state.map = normalizeMap(payload);
      state.error = null;
      state.overrides.clear();
      paint(true);
      if (quiet && typeof ctx.toast === 'function') ctx.toast('Карта задачи обновлена', 'ok');
    } catch (err) {
      state.error = err || new Error('Не удалось прочитать карту задачи');
      paintError();
    } finally {
      state.loading = false;
      stage.removeAttribute('aria-busy');
    }
  }

  function normalizeMap(payload) {
    const raw = payload && typeof payload === 'object' ? payload : {};
    const nodes = Array.isArray(raw.nodes) ? raw.nodes.filter((n) => n && n.id) : [];
    const ids = new Set(nodes.map((n) => String(n.id)));
    const edges = (Array.isArray(raw.edges) ? raw.edges : [])
      .filter((e) => e && ids.has(String(e.from || '')) && ids.has(String(e.to || '')));
    return { nodes, edges, counts: raw.counts || kindCounts(nodes), total: nodes.length,
      empty: raw.empty === true || nodes.length <= 1, task: raw.task || rid };
  }

  function paintError() {
    stage.textContent = '';
    stage.setAttribute('aria-busy', 'false');
    const t = errorText(state.error);
    const banner = errorBanner({ message: t.message, code: t.code }, () => load(false));
    // «Точная причина», если сервер её прислал (например, задача в архиве).
    const reason = state.error && state.error.details && (state.error.details.reason
      || (state.error.details.error && state.error.details.error.detail
        && state.error.details.error.detail.reason));
    if (reason && String(reason) !== String(t.message)) {
      banner.appendChild(h('div', { class: 'tm__reason small muted' }, String(reason)));
    }
    stage.appendChild(banner);
    hint.textContent = 'Карта строится по данным задачи: этапам, вопросам, решениям, файлам и карточкам.';
  }

  /* ─────────────────────────────────────────────────────── отрисовка ───── */

  function paint(refit) {
    filters.replaceChildren();
    stage.textContent = '';
    if (!state.map) return;
    stage.setAttribute('aria-busy', 'false');
    paintFilters();
    if (state.map.empty) {
      paintEmpty();
      return;
    }
    paintStage(refit);
    hint.textContent = (state.list || state.narrow)
      ? 'Режим «список»: строки выбираются клавишами Tab и стрелками, Enter открывает карточку.'
      : 'Колесо — масштаб, перетаскивание — сдвиг схемы (узел двигается за себя), клик по узлу — карточка.';
  }

  function paintEmpty() {
    const box = emptyState({
      icon: 'map',
      title: 'Связанных частей пока нет',
      text: 'Карта появится, когда у задачи будут этапы, вопросы, решения, файлы или карточки исполнителей. '
        + 'Пока команда не начала работу, показывать нечего.',
      action: [{ label: 'Обновить', onclick: () => load(false) }],
    });
    stage.appendChild(box);
    hint.textContent = 'Это не ошибка: задача есть, данных для схемы ещё нет.';
  }

  function paintFilters() {
    const counts = kindCounts(state.map.nodes);
    const total = state.map.nodes.length;
    filters.appendChild(filterChip('Все', total, state.filter === 'all', () => setFilter('all')));
    for (const kind of KINDS) {
      const n = counts[kind] || 0;
      if (!n) continue;
      filters.appendChild(filterChip(kindLabel(kind), n, state.filter === kind, () => setFilter(kind)));
    }
  }

  function setFilter(kind) {
    state.filter = kind === state.filter ? 'all' : kind;
    state.selected = null;
    paint(true);
  }

  function paintStage(refit) {
    // Узкое ОКНО само уступает списку (ширина блока тут не при чём).
    state.narrow = isNarrowWindow();
    if (state.list || state.narrow) {
      if (svg) { detach(svg); svg = null; }
      paintList();
      return;
    }
    const nodes = filterNodes(state.map.nodes, state.filter);
    const edges = visibleEdges(state.map.edges, nodes);
    const layout = layoutMap(nodes);
    const box = { width: layout.width, height: layout.height };

    svg = s('svg', {
      class: 'tm__svg', role: 'group', 'aria-label': 'Схема задачи: узлы и связи',
      tabindex: '0',
    });
    const defs = s('defs');
    defs.appendChild(arrow('tm-arrow'));
    defs.appendChild(arrow('tm-arrow-soft'));
    svg.appendChild(defs);
    world = s('g', { class: 'tm__world' });
    edgeLayer = s('g', { class: 'tm__edges' });
    nodeLayer = s('g', { class: 'tm__nodes' });
    world.appendChild(edgeLayer);
    world.appendChild(nodeLayer);
    svg.appendChild(world);

    const posOf = (id) => state.overrides.get(String(id)) || layout.pos[String(id)] || { x: 0, y: 0 };

    for (const edge of edges) {
      const kind = String(edge.kind || 'parent');
      const path = s('path', {
        class: 'tm-edge tm-edge--' + kind,
        d: edgePath(posOf(edge.from), posOf(edge.to)),
        'data-edge': edgeKey(edge),
        'marker-end': kind === 'parent' ? null : 'url(#tm-arrow)',
      });
      path.setAttribute('data-from', String(edge.from));
      path.setAttribute('data-to', String(edge.to));
      edgeLayer.appendChild(path);
    }

    for (const node of nodes) {
      const id = String(node.id);
      const p = posOf(id);
      const tone = statusTone(node.kind, node.status);
      const g = s('g', {
        class: `tm-node tm-node--${String(node.kind)} tm-node--${tone}`,
        transform: `translate(${p.x} ${p.y})`,
        'data-node': id,
        tabindex: '0',
        role: 'button',
        'aria-label': `${kindLabel(node.kind)}: ${node.title}. ${statusLabel(node.status)}`,
      });
      g.appendChild(s('rect', { class: 'tm-node__box', x: 0, y: 0, width: NODE_W, height: NODE_H, rx: 10 }));
      g.appendChild(s('rect', { class: 'tm-node__tone', x: 0, y: 0, width: 4, height: NODE_H, rx: 2 }));
      g.appendChild(s('text', { class: 'tm-node__kind', x: 14, y: 16 }, kindLabel(node.kind)));
      const lines = splitTitle(node.title, 26, 2);
      const text = s('text', { class: 'tm-node__title', x: 14 });
      lines.forEach((line, i) => {
        text.appendChild(s('tspan', { x: 14, y: 33 + i * 14 }, line));
      });
      g.appendChild(text);
      g.addEventListener('click', (ev) => { ev.stopPropagation(); select(id); });
      g.addEventListener('keydown', (ev) => {
        if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); select(id); }
      });
      nodeLayer.appendChild(g);
    }

    stage.appendChild(svg);
    listBox = null;
    // Вписать: только первый показ блока и смена набора узлов, чтобы
    // перетаскивание человека не сбрасывалось на каждой перерисовке.
    if (refit || !stageWidth) applyFit(box);
    else applyTransform();
    bindSurface();
  }

  function arrow(id) {
    const marker = s('marker', { id, viewBox: '0 0 10 10', refX: '9', refY: '5',
      markerWidth: '6', markerHeight: '6', orient: 'auto-start-reverse' });
    marker.appendChild(s('path', { d: 'M 0 0 L 10 5 L 0 10 z', class: 'tm-arrow-head' }));
    return marker;
  }

  function applyTransform() {
    if (!world) return;
    world.setAttribute('transform', `translate(${state.tx} ${state.ty}) scale(${state.scale})`);
    zoomValue.textContent = `${Math.round(state.scale * 100)} %`;
  }

  function applyFit(box) {
    stageWidth = stage.clientWidth || 0;
    const view = fitView({ width: stage.clientWidth || 720, height: stage.clientHeight || 420 }, box, 20);
    state.scale = view.scale;
    state.tx = view.x;
    state.ty = view.y;
    applyTransform();
  }

  /* ───────────────────────────────────────── перетаскивание и масштаб ──── */

  function bindSurface() {
    if (!svg) return;
    let drag = null;

    const point = (ev) => {
      const rect = svg.getBoundingClientRect();
      return { x: ev.clientX - rect.left, y: ev.clientY - rect.top };
    };

    svg.addEventListener('pointerdown', (ev) => {
      if (ev.button !== 0) return;
      const nodeEl = ev.target && ev.target.closest ? ev.target.closest('[data-node]') : null;
      const p = point(ev);
      drag = { nodeEl, id: nodeEl ? String(nodeEl.getAttribute('data-node')) : null,
        start: p, tx: state.tx, ty: state.ty, moved: false,
        pos: nodeEl ? { ...(state.overrides.get(String(nodeEl.getAttribute('data-node')))
          || { x: 0, y: 0 }) } : null };
      if (nodeEl) {
        const m = /translate\(([-\d.]+) ([-\d.]+)\)/.exec(nodeEl.getAttribute('transform') || '');
        if (m) drag.pos = { x: Number(m[1]), y: Number(m[2]) };
      }
      if (typeof svg.setPointerCapture === 'function') {
        try { svg.setPointerCapture(ev.pointerId); } catch { /* старый браузер */ }
      }
      ev.preventDefault();
    });

    svg.addEventListener('pointermove', (ev) => {
      if (!drag) return;
      const p = point(ev);
      const dx = p.x - drag.start.x;
      const dy = p.y - drag.start.y;
      if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true;
      if (drag.nodeEl) {
        const next = { x: drag.pos.x + dx / state.scale, y: drag.pos.y + dy / state.scale };
        state.overrides.set(drag.id, next);
        drag.nodeEl.setAttribute('transform', `translate(${next.x} ${next.y})`);
        redrawEdges();
      } else {
        state.tx = drag.tx + dx;
        state.ty = drag.ty + dy;
        applyTransform();
      }
    });

    const finish = () => {
      if (drag && drag.nodeEl && !drag.moved) select(drag.id);
      drag = null;
    };
    svg.addEventListener('pointerup', finish);
    svg.addEventListener('pointercancel', () => { drag = null; });

    svg.addEventListener('wheel', (ev) => {
      ev.preventDefault();
      const rect = svg.getBoundingClientRect();
      const px = ev.clientX - rect.left;
      const py = ev.clientY - rect.top;
      zoomAt(px, py, ev.deltaY < 0 ? 1.12 : 1 / 1.12);
    }, { passive: false });

    svg.addEventListener('keydown', (ev) => {
      const step = 40;
      if (ev.key === 'ArrowLeft') { state.tx += step; applyTransform(); ev.preventDefault(); }
      else if (ev.key === 'ArrowRight') { state.tx -= step; applyTransform(); ev.preventDefault(); }
      else if (ev.key === 'ArrowUp') { state.ty += step; applyTransform(); ev.preventDefault(); }
      else if (ev.key === 'ArrowDown') { state.ty -= step; applyTransform(); ev.preventDefault(); }
      else if (ev.key === '+' || ev.key === '=') { zoomAt(null, null, 1.15); ev.preventDefault(); }
      else if (ev.key === '-') { zoomAt(null, null, 1 / 1.15); ev.preventDefault(); }
    });
  }

  function zoomAt(px, py, factor) {
    const next = Math.max(MIN_SCALE, Math.min(MAX_SCALE, state.scale * factor));
    if (next === state.scale) return;
    const width = stage.clientWidth || 1;
    const height = stage.clientHeight || 1;
    const cx = px === null || px === undefined ? width / 2 : px;
    const cy = py === null || py === undefined ? height / 2 : py;
    // точка под курсором остаётся на месте
    state.tx = cx - ((cx - state.tx) / state.scale) * next;
    state.ty = cy - ((cy - state.ty) / state.scale) * next;
    state.scale = next;
    applyTransform();
  }

  function redrawEdges() {
    if (!edgeLayer) return;
    const layout = layoutMap(filterNodes(state.map.nodes, state.filter));
    for (const path of Array.from(edgeLayer.childNodes || [])) {
      const from = String(path.getAttribute('data-from') || '');
      const to = String(path.getAttribute('data-to') || '');
      const a = state.overrides.get(from) || layout.pos[from];
      const b = state.overrides.get(to) || layout.pos[to];
      if (a && b) path.setAttribute('d', edgePath(a, b));
    }
  }

  /* ───────────────────────────────────────────────────── выбор узла ───── */

  function select(id) {
    state.selected = String(id);
    highlight();
    paintPanel();
    if (state.list && listBox) highlightRows();
  }

  function highlight() {
    if (!nodeLayer || !edgeLayer) return;
    const { nodes: near, edges: nearEdges } = neighbors(state.map.edges, state.selected);
    const hasSelection = Boolean(state.selected);
    for (const g of Array.from(nodeLayer.childNodes || [])) {
      const id = String(g.getAttribute('data-node') || '');
      g.classList.toggle('is-active', hasSelection && id === state.selected);
      g.classList.toggle('is-near', hasSelection && near.has(id) && id !== state.selected);
      g.classList.toggle('is-dim', hasSelection && !near.has(id));
    }
    for (const path of Array.from(edgeLayer.childNodes || [])) {
      const key = String(path.getAttribute('data-edge') || '');
      path.classList.toggle('is-active', hasSelection && nearEdges.has(key));
      path.classList.toggle('is-dim', hasSelection && !nearEdges.has(key));
    }
  }

  function paintPanel() {
    detach(panel);
    panel = null;
    const card = state.selected ? nodeCard(state.map, state.selected) : null;
    if (!card) return;
    const { node, links } = card;
    const close = h('button', { class: 'tm-panel__close', type: 'button', title: 'Закрыть карточку',
      'aria-label': 'Закрыть карточку', onclick: () => { state.selected = null; highlight(); paintPanel(); highlightRows(); } },
    icon('close', { size: 12 }));

    const list = links.length
      ? h('ul', { class: 'tm-panel__links' }, links.map((link) => h('li', {},
        h('span', { class: 'tm-panel__dir small muted' }, link.direction === 'out' ? '→' : '←'),
        h('button', {
          class: 'tm-panel__link', type: 'button',
          onclick: () => select(link.id),
        }, `${linkTitle(link)} (${kindLabel(link.nodeKind)})`))))
      : h('p', { class: 'small muted' }, 'Отдельных связей у этого узла нет — он входит в задачу напрямую.');

    const actions = h('div', { class: 'tm-panel__actions' });
    if (node.kind === 'file' && node.ref && node.ref.id) {
      actions.appendChild(h('a', {
        class: 'btn btn--ghost btn--sm',
        href: `/api/file?path=${encodeURIComponent(String(node.ref.id))}`,
        target: '_blank', rel: 'noopener',
      }, icon('file', { size: 12 }), 'Открыть файл'));
    }
    actions.appendChild(h('a', {
      class: 'btn btn--ghost btn--sm',
      href: `#/room/${encodeURIComponent(roomId())}/request/${encodeURIComponent(rid)}`,
    }, icon('arrow-right', { size: 12 }), 'К задаче'));

    panel = h('div', { class: 'tm-panel', role: 'dialog', 'aria-label': 'Узел карты' },
      h('div', { class: 'tm-panel__head' },
        h('div', { class: 'tm-panel__chips' }, kindChip(node.kind), statusChip(node.kind, node.status)),
        close),
      h('h3', { class: 'tm-panel__title' }, String(node.title || '')),
      h('div', { class: 'tm-panel__sub small muted' }, links.length
        ? `Связей: ${links.length}` : 'Связей нет'),
      list,
      actions);
    stage.appendChild(panel);
  }

  function linkTitle(link) {
    const text = String(link.title || '');
    return text.length > 60 ? `${text.slice(0, 59)}…` : text;
  }

  /* ─────────────────────────────────────────────────── режим «список» ─── */

  function paintList() {
    if (!state.map || state.map.empty) return;
    const nodes = filterNodes(state.map.nodes, state.filter);
    const rows = listRows(nodes, state.map.edges);
    listBox = h('div', { class: 'tm-list', role: 'list', 'aria-label': 'Карта задачи списком' });
    for (const row of rows) {
      const item = h('button', {
        class: 'tm-row', type: 'button', role: 'listitem', 'data-row': row.id,
        'aria-pressed': state.selected === row.id ? 'true' : 'false',
        onclick: () => select(row.id),
      },
      h('span', { class: 'tm-row__kind' }, kindLabel(row.kind)),
      h('span', { class: 'tm-row__title' }, row.title),
      h('span', { class: 'tm-row__status tm-status tm-status--' + statusTone(row.kind, row.status) },
        statusLabel(row.status)),
      h('span', { class: 'tm-row__links small muted', title: 'Сколько связей у узла' },
        String(row.links)));
      listBox.appendChild(item);
    }
    stage.appendChild(listBox);
    highlightRows();
  }

  function highlightRows() {
    if (!listBox) return;
    const near = neighbors(state.map ? state.map.edges : [], state.selected).nodes;
    for (const row of Array.from(listBox.childNodes || [])) {
      const id = String(row.getAttribute('data-row') || '');
      row.classList.toggle('is-active', Boolean(state.selected) && id === state.selected);
      row.classList.toggle('is-dim', Boolean(state.selected) && !near.has(id));
    }
  }

  function applyMode() {
    const list = state.list || state.narrow || isNarrowWindow();
    modeBtn.setAttribute('aria-pressed', state.list ? 'true' : 'false');
    modeBtn.replaceChildren(icon(state.list ? 'map' : 'list-unordered', { size: 12 }),
      h('span', {}, state.list ? 'Схема' : 'Список'));
    if (!state.map || state.map.empty) return;
    if (list) {
      detach(svg);
      svg = null;
      detach(panel);
      panel = null;
      if (!listBox) paintList();
      hint.textContent = 'Режим «список»: строки выбираются клавишами Tab и стрелками, Enter открывает карточку.';
    } else {
      detach(listBox);
      listBox = null;
      if (!svg) paintStage(true);
      hint.textContent = 'Колесо — масштаб, перетаскивание — сдвиг схемы (узел двигается за себя), клик по узлу — карточка.';
    }
  }

  /* ─────────────────────────────────────────────────────────── кнопки ─── */

  zoomIn.addEventListener('click', () => zoomAt(null, null, 1.2));
  zoomOut.addEventListener('click', () => zoomAt(null, null, 1 / 1.2));
  fitBtn.addEventListener('click', () => {
    const layout = layoutMap(filterNodes(state.map ? state.map.nodes : [], state.filter));
    applyFit({ width: layout.width, height: layout.height });
  });
  modeBtn.addEventListener('click', () => {
    state.list = !state.list;
    applyMode();
  });
  fullBtn.addEventListener('click', () => setFullscreen(!root.classList.contains('tm--full')));
  refreshBtn.addEventListener('click', () => load(true));

  function setFullscreen(on) {
    root.classList.toggle('tm--full', on);
    fullBtn.setAttribute('aria-pressed', on ? 'true' : 'false');
    fullBtn.replaceChildren(icon(on ? 'fold' : 'map', { size: 12 }),
      h('span', {}, on ? 'Свернуть' : 'На весь экран'));
    if (document.body) document.body.classList.toggle('tm-lock', on);
    // Схема подгоняется под новый размер окна, а не висит в углу.
    setTimeout(() => {
      if (!state.map || state.map.empty) return;
      const layout = layoutMap(filterNodes(state.map.nodes, state.filter));
      applyFit({ width: layout.width, height: layout.height });
    }, 0);
  }

  const onKey = (ev) => {
    if (ev.key === 'Escape') {
      if (root.classList.contains('tm--full')) { setFullscreen(false); return; }
      if (state.selected) { state.selected = null; highlight(); paintPanel(); highlightRows(); }
    }
  };
  const doc = typeof document !== 'undefined' ? document : null;
  if (doc && typeof doc.addEventListener === 'function') doc.addEventListener('keydown', onKey);

  /* ───────────────────────────────────────────── узкое окно → список ───── */

  const resize = () => {
    const narrow = isNarrowWindow();
    const changed = narrow !== state.narrow;
    state.narrow = narrow;
    if (changed) applyMode();
  };
  let ro = null;
  if (typeof ResizeObserver === 'function') {
    ro = new ResizeObserver(resize);
    ro.observe(stage);
  }
  if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
    window.addEventListener('resize', resize);
  }

  function roomId() {
    return String((ctx && ctx.room && ctx.room.id) || (detail && detail.room) || '');
  }

  /* ───────────────────────────────────────────────────── старт и уборка ── */

  state.list = opts && opts.defaultList === true;
  load(false);

  root.addEventListener('tm:destroy', () => {
    if (ro) ro.disconnect();
    if (doc && typeof doc.removeEventListener === 'function') doc.removeEventListener('keydown', onKey);
    if (doc && doc.body && doc.body.classList) doc.body.classList.remove('tm-lock');
  });

  return root;
}

export default renderTaskMap;
