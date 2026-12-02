/**
 * task-map.js — блок «Карта задачи» (W33-M: дефекты 61, 62, 63, 69-клик).
 *
 * Что изменилось в волне 33 и почему
 * ----------------------------------
 * Человек сказал: карта «работает отвратительно, постоянно перерисовывается,
 * колесо не масштабирует, в полном экране нет крестика». Поэтому:
 *
 * 1. Блок монтируется ОДИН раз на задачу (`data-keep-tree`): повторный вызов
 *    `renderTaskMap` возвращает тот же корень, а не новую сборку. Опрос страницы
 *    каждые 5 с больше не сбрасывает масштаб, сдвиг, выбор и полный экран.
 * 2. Данные перечитываются по ETag; при 304 и при совпадении отпечатка DOM не
 *    трогается вовсе (цель — 0 пересозданий за минуту при неизменных данных).
 * 3. Раскладку считает сервер (K4, `x/y/w/h`, `canvas`), клиент её не считает и
 *    при масштабе/сдвиге меняет ТОЛЬКО `transform` группы.
 * 4. Колесо над картой — масштаб (`preventDefault` + `overscroll-behavior`),
 *    плюс кнопки +/−/«Вписать», двойной клик, перетаскивание и щипок.
 * 5. Большое окно: явный ✕ в углу поверх всего, затемнение, закрытие по клику
 *    на затемнение и по Esc из любого места, возврат фокуса на кнопку.
 * 6. Клик по блоку картины — панель: название, описание, статус, ссылки и поле
 *    замечания; «Отправить» → `svod_feedback` с якорем `{kind:'block', id}`
 *    (K3; пока сервер не принимает — честное сообщение, без молчания).
 * 7. Состояние вида (масштаб, сдвиг, выбор, список, полный экран) живёт вне
 *    перерисовки и в `sessionStorage` по ключу задачи: переживает обновление.
 * 8. Карта строится лениво — когда блок раскрыт, и не показывает серые заглушки
 *    поверх уже готовой схемы.
 */
import { h, s } from '../util.js';
import { icon } from '../icons.js';
import { ensureCss, skeleton, errorBanner, emptyState } from '../ui.js';
import { errorText } from '../text-ru.js';
import {
  KINDS, NODE_W, NODE_H, mapUrl, kindLabel, statusLabel, statusTone,
  filterNodes, visibleEdges, neighbors, edgeKey, kindCounts, splitTitle, edgePath,
  listRows, nodeCard, fitView, layoutFromServer, mapFingerprint, anchorForNode,
  anchorCaption,
} from './task-map-model.js';

const STYLE = 'css/task-map.css';
const MIN_SCALE = 0.15;
const MAX_SCALE = 3;
const STORE_PREFIX = 'teamroom.map.v1:';

/** Монтированные блоки по задаче: повторная сборка страницы НЕ пересоздаёт карту. */
const instances = new Map();

/** Отпечаток «ничего не изменилось»: серверный, а для старого сервера — свой. */
function stamp(map) {
  if (map && typeof map.fingerprint === 'string' && map.fingerprint) return map.fingerprint;
  return mapFingerprint(map);
}

function detach(node) {
  if (!node || !node.parentNode) return;
  const parent = node.parentNode;
  if (typeof parent.removeChild === 'function') parent.removeChild(node);
  else if (typeof node.remove === 'function') node.remove();
}

function readView(rid) {
  try {
    if (typeof window === 'undefined' || !window.sessionStorage) return null;
    const raw = window.sessionStorage.getItem(STORE_PREFIX + rid);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

function writeView(rid, value) {
  try {
    if (typeof window === 'undefined' || !window.sessionStorage) return;
    window.sessionStorage.setItem(STORE_PREFIX + rid, JSON.stringify(value));
  } catch {
    /* приватный режим: живая перерисовка всё равно сохраняет состояние */
  }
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

  const live = instances.get(rid);
  if (live && live.root && live.root.isConnected !== false
      && (live.api === undefined || live.api === ctx.api)) {
    live.update(detail, ctx, opts);
    return live.root;
  }
  if (live && typeof live.destroy === 'function') live.destroy();
  const instance = createMap(rid, detail, ctx, opts);
  instance.api = ctx.api;
  instances.set(rid, instance);
  return instance.root;
}

/** Забыть блок задачи (тесты и смена задачи). */
export function resetTaskMap(rid) {
  const key = String(rid || '');
  const live = instances.get(key);
  if (live && typeof live.destroy === 'function') live.destroy();
  instances.delete(key);
}

function createMap(rid, detail, ctx, opts) {
  const saved = readView(rid) || {};
  const root = h('div', { class: 'card tm', 'data-map': rid, 'data-keep-tree': '' });

  const filters = h('div', { class: 'tm__filters', role: 'group', 'aria-label': 'Фильтр по виду узла' });
  const zoomOut = h('button', { class: 'tm-btn', type: 'button', title: 'Уменьшить', 'aria-label': 'Уменьшить' }, '−');
  const zoomIn = h('button', { class: 'tm-btn', type: 'button', title: 'Увеличить', 'aria-label': 'Увеличить' }, '+');
  const zoomValue = h('span', { class: 'tm__zoom small muted', 'aria-live': 'polite' }, '100 %');
  const fitBtn = h('button', { class: 'btn btn--ghost btn--sm', type: 'button', title: 'Показать схему целиком' },
    icon('unfold', { size: 12 }), h('span', {}, 'Вписать'));
  const modeBtn = h('button', {
    class: 'btn btn--ghost btn--sm', type: 'button', 'aria-pressed': 'false',
    title: 'Показать карту списком — удобно с клавиатуры',
  }, icon('list-unordered', { size: 12 }), h('span', {}, 'Список'));
  const fullBtn = h('button', {
    class: 'btn btn--ghost btn--sm', type: 'button', 'aria-pressed': 'false',
    title: 'Развернуть карту на весь экран',
  }, icon('map', { size: 12 }), h('span', {}, 'На весь экран'));
  const refreshBtn = h('button', { class: 'btn btn--ghost btn--sm', type: 'button', title: 'Перечитать данные задачи' },
    icon('refresh', { size: 12 }), h('span', {}, 'Обновить'));
  // Знак ✕ — обычным текстом, а не иконкой-шрифтом: крестик обязан быть виден
  // даже если шрифт иконок не загрузился (Д62).
  const closeBtn = h('button', {
    class: 'tm__close', type: 'button', title: 'Закрыть карту', 'aria-label': 'Закрыть карту',
  }, h('span', { class: 'tm__close-x', 'aria-hidden': 'true' }, '✕'));
  closeBtn.hidden = true;

  const bar = h('div', { class: 'tm__bar' },
    filters,
    h('span', { class: 'spacer' }),
    h('div', { class: 'tm__tools' }, zoomOut, zoomValue, zoomIn, fitBtn, modeBtn, fullBtn, refreshBtn));

  const stage = h('div', { class: 'tm__stage', 'aria-busy': 'true' }, skeleton(4));
  const hint = h('p', { class: 'tm__hint small muted' });
  root.appendChild(bar);
  root.appendChild(stage);
  root.appendChild(closeBtn);
  root.appendChild(hint);

  const state = {
    map: null,
    fingerprint: '',
    layout: null,
    filter: String(saved.filter || 'all'),
    scale: Number(saved.scale) || 0,
    tx: Number(saved.tx) || 0,
    ty: Number(saved.ty) || 0,
    selected: saved.selected ? String(saved.selected) : null,
    list: saved.list === true || (opts && opts.defaultList === true),
    full: false,
    loading: false,
    error: null,
    alive: true,
    started: false,
  };

  let svg = null;
  let world = null;
  let edgeLayer = null;
  let nodeLayer = null;
  let listBox = null;
  let panel = null;
  let backdrop = null;
  let beforeFull = null;
  let saveTimer = null;
  let currentCtx = ctx;
  let foldDetails = null;
  let watchTimer = null;
  let lastCheck = 0;

  function roomId() {
    return String((currentCtx && currentCtx.room && currentCtx.room.id)
      || (detail && detail.room) || '');
  }

  function persist() {
    if (saveTimer) return;
    saveTimer = setTimeout(() => {
      saveTimer = null;
      if (!state.alive) return;
      writeView(rid, {
        scale: state.scale, tx: state.tx, ty: state.ty,
        selected: state.selected, list: state.list,
        full: state.full, filter: state.filter,
      });
    }, 200);
  }

  /* ─────────────────────────────────────────────────── видимость и данные ── */

  function folded() {
    return Boolean(foldDetails && foldDetails.open === false);
  }

  function maybeStart() {
    if (state.started || !state.alive) return;
    if (folded()) return;
    state.started = true;
    load(false);
  }

  async function load(manual) {
    if (state.loading || !state.alive) return;
    state.loading = true;
    if (!state.map) {
      stage.textContent = '';
      stage.appendChild(skeleton(4));
      stage.setAttribute('aria-busy', 'true');
    }
    try {
      let payload = null;
      try {
        payload = await currentCtx.api.get(mapUrl(rid), { etag: true });
      } catch (err) {
        if (err && (err.status === 304 || err.code === 'not_modified')) payload = { notModified: true };
        else throw err;
      }
      if (!state.alive) return;
      if (payload && payload.notModified) {
        if (!state.map) {
          // Первый показ, а ETag уже совпал: читаем без условия.
          payload = await currentCtx.api.get(mapUrl(rid));
        } else {
          if (manual && typeof currentCtx.toast === 'function') currentCtx.toast('Данных нет изменений', 'ok');
          stage.setAttribute('aria-busy', 'false');
          return;
        }
      }
      const next = normalizeMap(payload);
      const nextStamp = stamp(next);
      state.error = null;
      stage.setAttribute('aria-busy', 'false');
      if (!state.map || nextStamp !== state.fingerprint) {
        state.map = next;
        state.fingerprint = nextStamp;
        // Сменился набор данных: выбранный узел мог исчезнуть.
        if (state.selected && !next.nodes.some((n) => String(n.id) === state.selected)) {
          state.selected = null;
        }
        paintScene(!state.layout);
      } else {
        state.map = next;
      }
      if (manual && typeof currentCtx.toast === 'function') currentCtx.toast('Карта прочитана', 'ok');
    } catch (err) {
      if (!state.alive) return;
      state.error = err || new Error('Не удалось прочитать карту задачи');
      paintError();
    } finally {
      state.loading = false;
      if (state.alive) stage.setAttribute('aria-busy', 'false');
    }
  }

  function normalizeMap(payload) {
    const raw = payload && typeof payload === 'object' ? payload : {};
    const nodes = Array.isArray(raw.nodes) ? raw.nodes.filter((n) => n && n.id) : [];
    const ids = new Set(nodes.map((n) => String(n.id)));
    const edges = (Array.isArray(raw.edges) ? raw.edges : [])
      .filter((e) => e && ids.has(String(e.from || '')) && ids.has(String(e.to || '')));
    return {
      nodes, edges,
      counts: raw.counts || kindCounts(nodes),
      total: nodes.length,
      empty: raw.empty === true || nodes.length === 0,
      task: raw.task || rid,
      canvas: raw.canvas || null,
      fingerprint: typeof raw.fingerprint === 'string' ? raw.fingerprint : '',
      source: raw.source === 'picture' ? 'picture' : 'tree',
      labels: raw.labels || null,
    };
  }

  function paintError() {
    stage.textContent = '';
    stage.setAttribute('aria-busy', 'false');
    const t = errorText(state.error);
    const banner = errorBanner({ message: t.message, code: t.code }, () => load(false));
    const reason = state.error && state.error.details && (state.error.details.reason
      || (state.error.details.error && state.error.details.error.detail
        && state.error.details.error.detail.reason));
    if (reason && String(reason) !== String(t.message)) {
      banner.appendChild(h('div', { class: 'tm__reason small muted' }, String(reason)));
    }
    stage.appendChild(banner);
    hint.textContent = 'Карта строится по данным задачи: этапам, вопросам, решениям, файлам и карточкам.';
  }

  /* ──────────────────────────────────────────────────────────── отрисовка ── */

  function paintScene(refit) {
    filters.replaceChildren();
    if (!state.map) return;
    paintFilters();
    if (state.map.empty) {
      stage.textContent = '';
      paintEmpty();
      return;
    }
    if (state.list) {
      paintList();
      return;
    }
    if (!state.layout) state.layout = layoutFromServer(state.map);
    const nodes = filterNodes(state.map.nodes, state.filter);
    const edges = visibleEdges(state.map.edges, nodes);
    const box = state.layout;
    stage.textContent = '';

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
    stage.appendChild(svg);
    listBox = null;

    for (const edge of edges) {
      const kind = String(edge.kind || 'parent');
      const a = box.pos[String(edge.from)];
      const b = box.pos[String(edge.to)];
      if (!a || !b) continue;
      const path = s('path', {
        class: 'tm-edge tm-edge--' + kind,
        d: edgePath(a, b),
        'data-edge': edgeKey(edge),
        'marker-end': kind === 'parent' ? null : 'url(#tm-arrow)',
      });
      path.setAttribute('data-from', String(edge.from));
      path.setAttribute('data-to', String(edge.to));
      edgeLayer.appendChild(path);
    }

    for (const node of nodes) {
      const id = String(node.id);
      const p = box.pos[id] || { x: 0, y: 0 };
      const tone = statusTone(node.kind, node.status);
      const g = s('g', {
        class: `tm-node tm-node--${String(node.kind)} tm-node--${tone}`,
        transform: `translate(${p.x} ${p.y})`,
        'data-node': id,
        tabindex: '0',
        role: 'button',
        'aria-label': `${kindLabel(node.kind)}: ${node.title}. ${statusLabel(node.status)}`,
      });
      const w = Number(node.w) || NODE_W;
      const hh = Number(node.h) || NODE_H;
      g.appendChild(s('rect', { class: 'tm-node__box', x: 0, y: 0, width: w, height: hh, rx: 10 }));
      g.appendChild(s('rect', { class: 'tm-node__tone', x: 0, y: 0, width: 4, height: hh, rx: 2 }));
      g.appendChild(s('text', { class: 'tm-node__kind', x: 14, y: 16 }, kindLabel(node.kind)));
      const lines = splitTitle(node.title, 26, 2);
      const text = s('text', { class: 'tm-node__title', x: 14 });
      lines.forEach((line, i) => text.appendChild(s('tspan', { x: 14, y: 33 + i * 14 }, line)));
      g.appendChild(text);
      g.addEventListener('keydown', (ev) => {
        if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); select(id); }
      });
      nodeLayer.appendChild(g);
    }

    if (refit || state.scale <= 0) applyFit();
    else applyTransform();
    hint.textContent = 'Колесо — масштаб, перетаскивание — сдвиг схемы, двойной клик — приблизить, '
      + 'клик по узлу — описание и замечание.';
    highlight();
    if (state.selected) paintPanel();
  }

  function arrow(id) {
    const marker = s('marker', {
      id, viewBox: '0 0 10 10', refX: '9', refY: '5',
      markerWidth: '6', markerHeight: '6', orient: 'auto-start-reverse',
    });
    marker.appendChild(s('path', { d: 'M 0 0 L 10 5 L 0 10 z', class: 'tm-arrow-head' }));
    return marker;
  }

  function applyTransform() {
    if (!world) return;
    world.setAttribute('transform', `translate(${state.tx} ${state.ty}) scale(${state.scale})`);
    zoomValue.textContent = `${Math.round(state.scale * 100)} %`;
    persist();
  }

  function applyFit() {
    if (!state.layout || !svg) return;
    const width = stage.clientWidth || 720;
    const height = stage.clientHeight || 420;
    const view = fitView({ width, height },
      { width: state.layout.width, height: state.layout.height }, 24);
    state.scale = view.scale;
    state.tx = view.x;
    state.ty = view.y;
    applyTransform();
  }

  /* ───────────────────────────────────────── перетаскивание и масштаб ──── */

  function bindSurface() {
    if (stage.__tmBound) return;
    stage.__tmBound = true;
    let drag = null;
    const pointers = new Map();
    let pinch = null;

    const point = (ev) => {
      const rect = stage.getBoundingClientRect();
      return { x: ev.clientX - rect.left, y: ev.clientY - rect.top };
    };

    stage.addEventListener('pointerdown', (ev) => {
      if (ev.button !== 0 && ev.pointerType !== 'touch') return;
      if (ev.target && ev.target.closest
        && ev.target.closest('.tm-panel, .tm__close, .tm__bar')) return;
      const nodeEl = ev.target && ev.target.closest ? ev.target.closest('[data-node]') : null;
      const p = point(ev);
      pointers.set(ev.pointerId, p);
      if (pointers.size === 2) {
        const [a, b] = Array.from(pointers.values());
        pinch = { dist: Math.hypot(a.x - b.x, a.y - b.y), scale: state.scale };
        drag = null;
        return;
      }
      drag = { node: nodeEl ? String(nodeEl.getAttribute('data-node')) : '', start: p,
        tx: state.tx, ty: state.ty, moved: false };
      if (typeof stage.setPointerCapture === 'function') {
        try { stage.setPointerCapture(ev.pointerId); } catch { /* старый браузер */ }
      }
      ev.preventDefault();
    });

    stage.addEventListener('pointermove', (ev) => {
      if (pointers.has(ev.pointerId)) pointers.set(ev.pointerId, point(ev));
      if (pinch && pointers.size === 2) {
        const [a, b] = Array.from(pointers.values());
        const dist = Math.hypot(a.x - b.x, a.y - b.y);
        if (pinch.dist > 0 && dist > 0) {
          zoomAt((a.x + b.x) / 2, (a.y + b.y) / 2, dist / pinch.dist);
          pinch.dist = dist;
        }
        ev.preventDefault();
        return;
      }
      if (!drag) return;
      const p = point(ev);
      const dx = p.x - drag.start.x;
      const dy = p.y - drag.start.y;
      if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true;
      // Только transform: раскладка не пересчитывается (дефект 61/63).
      state.tx = drag.tx + dx;
      state.ty = drag.ty + dy;
      applyTransform();
    });

    const finish = (ev) => {
      pointers.delete(ev.pointerId);
      if (pointers.size < 2) pinch = null;
      if (drag && !drag.moved && drag.node) select(drag.node);
      drag = null;
    };
    stage.addEventListener('pointerup', finish);
    stage.addEventListener('pointercancel', (ev) => {
      pointers.delete(ev.pointerId);
      pinch = null;
      drag = null;
    });

    // Колесо над картой — масштаб, страница не прокручивается (дефект 61).
    stage.addEventListener('wheel', (ev) => {
      if (ev.target && ev.target.closest && ev.target.closest('.tm-panel')) return;
      ev.preventDefault();
      ev.stopPropagation();
      const p = point(ev);
      zoomAt(p.x, p.y, ev.deltaY < 0 ? 1.12 : 1 / 1.12);
    }, { passive: false });

    stage.addEventListener('dblclick', (ev) => {
      if (ev.target && ev.target.closest && ev.target.closest('.tm-panel, [data-node]')) return;
      const p = point(ev);
      zoomAt(p.x, p.y, 1.3);
      ev.preventDefault();
    });

    stage.addEventListener('keydown', (ev) => {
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
    if (Math.abs(next - state.scale) < 0.0001) return;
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

  /* ──────────────────────────────────────────────────────── фильтр/список ── */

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

  function filterChip(label, count, active, onclick) {
    return h('button', {
      class: 'tm-chip' + (active ? ' is-active' : ''),
      type: 'button',
      'aria-pressed': active ? 'true' : 'false',
      onclick,
    }, h('span', { class: 'tm-chip__label' }, label),
    count === null || count === undefined ? null : h('span', { class: 'tm-chip__n' }, String(count)));
  }

  function setFilter(kind) {
    state.filter = kind === state.filter ? 'all' : kind;
    state.selected = null;
    persist();
    paintScene(false);
  }

  function paintList() {
    stage.textContent = '';
    svg = null;
    world = null;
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
    if (state.selected) paintPanel();
    hint.textContent = 'Режим «список»: строки выбираются клавишами Tab и стрелками, Enter открывает карточку.';
  }

  function paintEmpty() {
    const box = emptyState({
      icon: 'map',
      title: 'Связанных частей пока нет',
      text: 'Карта появится, когда у задачи будут этапы, вопросы, решения, файлы, карточки '
        + 'исполнителей или блоки картины результата. Пока команда не начала работу, показывать нечего.',
      action: [{ label: 'Обновить', onclick: () => load(true) }],
    });
    stage.appendChild(box);
    hint.textContent = 'Это не ошибка: задача есть, данных для схемы ещё нет.';
  }

  /* ───────────────────────────────────────────────────────── выбор и панель ── */

  function currentMap() {
    return state.map || { nodes: [], edges: [] };
  }

  function select(id) {
    state.selected = String(id);
    highlight();
    paintPanel();
    persist();
  }

  function clearSelection() {
    state.selected = null;
    highlight();
    paintPanel();
    persist();
  }

  function highlight() {
    if (!nodeLayer || !edgeLayer) return;
    const { nodes: near, edges: nearEdges } = neighbors(currentMap().edges, state.selected);
    const active = Boolean(state.selected);
    for (const g of Array.from(nodeLayer.childNodes || [])) {
      const id = String(g.getAttribute('data-node') || '');
      g.classList.toggle('is-active', active && id === state.selected);
      g.classList.toggle('is-near', active && near.has(id) && id !== state.selected);
      g.classList.toggle('is-dim', active && !near.has(id));
    }
    for (const path of Array.from(edgeLayer.childNodes || [])) {
      const key = String(path.getAttribute('data-edge') || '');
      path.classList.toggle('is-active', active && nearEdges.has(key));
      path.classList.toggle('is-dim', active && !nearEdges.has(key));
    }
    if (listBox) {
      for (const row of Array.from(listBox.childNodes || [])) {
        const id = String(row.getAttribute('data-row') || '');
        row.classList.toggle('is-active', active && id === state.selected);
        row.classList.toggle('is-dim', active && !near.has(id));
      }
    }
  }

  function paintPanel() {
    detach(panel);
    panel = null;
    const card = state.selected ? nodeCard(currentMap(), state.selected) : null;
    if (!card) return;
    const { node, links } = card;
    const close = h('button', {
      class: 'tm-panel__close', type: 'button', title: 'Закрыть карточку',
      'aria-label': 'Закрыть карточку', onclick: () => clearSelection(),
    }, icon('close', { size: 12 }));

    const anchor = anchorForNode(node);
    const body = h('div', { class: 'tm-panel__body' });
    body.appendChild(h('p', {
      class: node.summary ? 'tm-panel__summary' : 'tm-panel__summary small muted',
    }, node.summary ? String(node.summary)
      : 'Описание не задано — это ' + kindLabel(node.kind).toLowerCase() + '.'));

    const refLinks = node.ref && Array.isArray(node.ref.links) ? node.ref.links : [];
    if (refLinks.length) {
      const list = h('ul', { class: 'tm-panel__links' });
      for (const link of refLinks) {
        const title = String(link.title || link.path || link.ref || '');
        if (!title) continue;
        const target = String(link.path || '');
        const li = h('li', {});
        if (target) {
          li.appendChild(h('a', {
            class: 'tm-panel__link', href: '/api/file?path=' + encodeURIComponent(target),
            target: '_blank', rel: 'noopener',
          }, icon('file', { size: 12 }), title));
        } else if (link.ref) {
          li.appendChild(h('button', {
            class: 'tm-panel__link', type: 'button', onclick: () => select(String(link.ref)),
          }, icon('arrow-right', { size: 12 }), title));
        } else {
          li.appendChild(h('span', { class: 'tm-panel__link' }, title));
        }
        list.appendChild(li);
      }
      body.appendChild(list);
    } else if (links.length) {
      const list = h('ul', { class: 'tm-panel__links' });
      for (const link of links) {
        const text = String(link.title || '');
        list.appendChild(h('li', {},
          h('span', { class: 'tm-panel__dir small muted' }, link.direction === 'out' ? '→' : '←'),
          h('button', {
            class: 'tm-panel__link', type: 'button', onclick: () => select(link.id),
          }, `${text.length > 60 ? text.slice(0, 59) + '…' : text} (${kindLabel(link.nodeKind)})`)));
      }
      body.appendChild(list);
    }

    // Замечание к месту: якорь из узла, текст уходит одним действием K3.
    const say = h('p', { class: 'tm-panel__say small', 'aria-live': 'polite' });
    const field = h('textarea', {
      class: 'tm-panel__field', rows: '2',
      placeholder: anchor ? 'Что поправить в этом месте?' : 'Замечание по задаче',
      'aria-label': 'Замечание',
    });
    const send = h('button', { class: 'btn btn--primary btn--sm', type: 'button' }, 'Отправить');
    const chip = h('span', { class: 'tm-panel__anchor small muted' },
      anchor ? anchorCaption(node) : 'без привязки к месту');

    async function submit() {
      const text = String(field.value || '').trim();
      if (!text) {
        say.textContent = 'Сначала напишите замечание — пустое не отправится.';
        say.className = 'tm-panel__say small is-warn';
        if (typeof field.focus === 'function') field.focus();
        return;
      }
      send.disabled = true;
      say.textContent = 'Отправляю…';
      say.className = 'tm-panel__say small muted';
      try {
        const payload = { action: 'svod_feedback', text };
        if (anchor) payload.anchor = anchor;
        const res = await currentCtx.api.post(
          `/api/requests/${encodeURIComponent(rid)}/actions`, payload);
        field.value = '';
        const extra = res && (res.message || res.status_text || '');
        say.textContent = extra || 'Замечание отправлено руководителю — он учтёт его в новой версии.';
        say.className = 'tm-panel__say small is-ok';
        if (typeof currentCtx.toast === 'function') currentCtx.toast('Замечание отправлено', 'ok');
      } catch (err) {
        say.textContent = (err && err.message)
          ? `Не отправлено: ${err.message}` : 'Не отправлено: нет связи.';
        say.className = 'tm-panel__say small is-danger';
      } finally {
        send.disabled = false;
      }
    }
    send.addEventListener('click', submit);
    field.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter' && (ev.ctrlKey || ev.metaKey)) { ev.preventDefault(); submit(); }
    });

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
      body,
      h('div', { class: 'tm-panel__remark' },
        h('div', { class: 'tm-panel__anchor-row' }, chip),
        field,
        h('div', { class: 'tm-panel__send' }, send)),
      say,
      actions);
    stage.appendChild(panel);
  }

  function kindChip(kind) {
    return h('span', { class: 'tm-kind tm-kind--' + String(kind || 'other') }, kindLabel(kind));
  }

  function statusChip(kind, status) {
    return h('span', { class: 'tm-status tm-status--' + statusTone(kind, status) }, statusLabel(status));
  }

  /* ─────────────────────────────────────────────────────── полный экран ── */

  const doc = typeof document !== 'undefined' ? document : null;

  function setFull(on, optsFull = {}) {
    if (on === state.full) return;
    if (on) {
      beforeFull = { scale: state.scale, tx: state.tx, ty: state.ty };
      if (doc && doc.body) {
        backdrop = h('div', { class: 'tm-backdrop', 'aria-hidden': 'true' });
        backdrop.addEventListener('click', () => setFull(false));
        doc.body.appendChild(backdrop);
        doc.body.classList.add('tm-lock');
      }
      root.classList.add('tm--full');
      closeBtn.hidden = false;
      fullBtn.setAttribute('aria-pressed', 'true');
      fullBtn.replaceChildren(icon('fold', { size: 12 }), h('span', {}, 'Свернуть'));
      state.full = true;
      persist();
      setTimeout(() => {
        if (!state.alive || !state.full) return;
        applyFit();
        try { closeBtn.focus(); } catch { /* нет фокуса в тестах */ }
      }, 0);
    } else {
      root.classList.remove('tm--full');
      closeBtn.hidden = true;
      fullBtn.setAttribute('aria-pressed', 'false');
      fullBtn.replaceChildren(icon('map', { size: 12 }), h('span', {}, 'На весь экран'));
      detach(backdrop);
      backdrop = null;
      if (doc && doc.body) doc.body.classList.remove('tm-lock');
      state.full = false;
      if (beforeFull && !optsFull.skipRestore) {
        state.scale = beforeFull.scale;
        state.tx = beforeFull.tx;
        state.ty = beforeFull.ty;
      }
      beforeFull = null;
      applyTransform();
      persist();
      // Фокус возвращается на кнопку, которая открыла окно (Д62).
      try { fullBtn.focus(); } catch { /* нет фокуса в тестах */ }
    }
  }

  /* ──────────────────────────────────────────────────────────── кнопки ── */

  zoomIn.addEventListener('click', () => zoomAt(null, null, 1.2));
  zoomOut.addEventListener('click', () => zoomAt(null, null, 1 / 1.2));
  fitBtn.addEventListener('click', () => {
    if (state.list) { state.list = false; applyMode(); }
    applyFit();
  });
  modeBtn.addEventListener('click', () => {
    state.list = !state.list;
    applyMode();
  });
  fullBtn.addEventListener('click', () => setFull(!state.full));
  refreshBtn.addEventListener('click', () => load(true));
  closeBtn.addEventListener('click', () => setFull(false));

  function applyMode() {
    modeBtn.setAttribute('aria-pressed', state.list ? 'true' : 'false');
    modeBtn.replaceChildren(icon(state.list ? 'map' : 'list-unordered', { size: 12 }),
      h('span', {}, state.list ? 'Схема' : 'Список'));
    if (!state.map || state.map.empty) return;
    state.layout = null;
    paintScene(true);
  }

  /* ─────────────────────────────────────────────────────── Esc и уборка ── */

  const onKey = (ev) => {
    if (ev.key !== 'Escape') return;
    // Esc из ЛЮБОГО места: полноэкранное окно закрывается, даже если фокус вне карты.
    if (state.full) { setFull(false); ev.preventDefault(); return; }
    if (state.selected) {
      const active = doc && doc.activeElement;
      const inField = active && active.tagName === 'TEXTAREA';
      if (!inField) { clearSelection(); ev.preventDefault(); }
    }
  };

  if (doc && typeof doc.addEventListener === 'function') doc.addEventListener('keydown', onKey, true);

  function destroy() {
    if (!state.alive) return;
    state.alive = false;
    if (doc && typeof doc.removeEventListener === 'function') doc.removeEventListener('keydown', onKey, true);
    detach(backdrop);
    backdrop = null;
    if (doc && doc.body) doc.body.classList.remove('tm-lock');
    if (saveTimer) { clearTimeout(saveTimer); saveTimer = null; }
    if (watchTimer) { clearInterval(watchTimer); watchTimer = null; }
    writeView(rid, {
      scale: state.scale, tx: state.tx, ty: state.ty,
      selected: state.selected, list: state.list, full: false, filter: state.filter,
    });
    if (instances.get(rid) === controller) instances.delete(rid);
  }

  root.addEventListener('tm:destroy', destroy);
  bindSurface();

  // Ушли со страницы, не закрыв окно: снять затемнение и вернуть прокрутку.
  const onLeave = () => { if (state.full) setFull(false, { skipRestore: true }); };
  if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
    window.addEventListener('pagehide', onLeave);
  }
  // Страховка от «умер без tm:destroy»: если узел выпал из документа — убираемся.
  if (typeof root.isConnected === 'boolean' && typeof setInterval === 'function') {
    watchTimer = setInterval(() => {
      if (!state.alive) return;
      if (root.isConnected === false) destroy();
    }, 2000);
  }

  // Ленивый старт: раскрыли блок — прочитали карту; свёрнут — не тратим запрос.
  setTimeout(() => {
    if (!state.alive) return;
    foldDetails = root.closest ? root.closest('details') : null;
    if (foldDetails && typeof foldDetails.addEventListener === 'function') {
      foldDetails.addEventListener('toggle', () => { if (foldDetails.open) maybeStart(); });
    }
    maybeStart();
  }, 0);

  function update(nextDetail, nextCtx) {
    if (nextDetail && nextDetail.id && String(nextDetail.id) !== rid) return;
    currentCtx = nextCtx || currentCtx;
    if (!state.started) { maybeStart(); return; }
    // Опрос страницы: тихо сверяем отпечаток по ETag, но не чаще раза в 5 с.
    // Данные те же → 304 → DOM не трогаем (дефект 63).
    const now = Date.now();
    if (!state.loading && state.map && now - lastCheck >= 5000) {
      lastCheck = now;
      load(false);
    }
  }

  const controller = { root, update, destroy, state, load, paint: paintScene, setFull };
  return controller;
}

export default renderTaskMap;
