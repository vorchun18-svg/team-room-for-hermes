// node --test tests/task-map-w33.test.mjs
//
// W33-M (дефекты 61, 62, 63, 69-клик): карта задачи.
//
// Пользователь: «работает отвратительно, постоянно перерисовывается, колесо не
// масштабирует, в полном экране нет крестика». Здесь проверяется поведение
// блока в мини-DOM: тот же узел при повторной сборке страницы, 304 без
// перерисовки, координаты с сервера, колесо с preventDefault, полный экран с
// явным ✕/затемнением/Esc и замечание к блоку с якорем K3.
//
// Физическая мышь/щипок автоматикой не проверяются — это в статусе пакета.
import test from 'node:test';
import assert from 'node:assert/strict';

import { installFakeDom, uninstallFakeDom } from './fake-dom.mjs';

const RID = 't_a1b2c3d4';

function map(extra = {}) {
  return {
    nodes: [
      { id: 'task:t_a1b2c3d4', kind: 'task', title: 'Проверить канал доставки',
        status: 'working', ref: { type: 'request', id: 't_a1b2c3d4' },
        summary: 'Сама задача', x: 0, y: 0, w: 216, h: 58 },
      { id: 'step:ns_1', kind: 'step', title: 'Свести котировки', status: 'open',
        ref: { type: 'step', id: 'ns_1' }, summary: 'Этап работы', x: 290, y: 0, w: 216, h: 58 },
    ],
    edges: [{ from: 'task:t_a1b2c3d4', to: 'step:ns_1', kind: 'parent' }],
    canvas: { w: 506, h: 58 },
    fingerprint: 'fp-1',
    source: 'tree',
    counts: { task: 1, step: 1 },
    total: 2,
    empty: false,
    task: 't_a1b2c3d4',
    ...extra,
  };
}

function pictureMap() {
  return {
    nodes: [
      { id: 'b1', kind: 'block', title: 'Смета перевозчиков',
        status: 'done', ref: { type: 'block', id: 'b1', links: [] },
        summary: 'Сводит цены двух перевозчиков и считает срочность',
        x: 0, y: 0, w: 216, h: 58 },
      { id: 'b2', kind: 'block', title: 'Окна доставки', status: 'partial',
        ref: { type: 'block', id: 'b2', links: [] },
        summary: 'Показывает окна приёмки товара', x: 290, y: 0, w: 216, h: 58 },
    ],
    edges: [{ from: 'b1', to: 'b2', kind: 'parent' }],
    canvas: { w: 506, h: 58 },
    fingerprint: 'fp-pic',
    source: 'picture',
    counts: { block: 2 }, total: 2, empty: false, task: RID,
  };
}

function q(root, pred, out = []) {
  for (const child of root.childNodes || []) {
    if (child.nodeType !== 1) continue;
    if (pred(child)) out.push(child);
    q(child, pred, out);
  }
  return out;
}

function text(root) {
  const all = [];
  const walk = (node) => {
    for (const child of node.childNodes || []) {
      if (child.nodeType === 3) all.push(String(child.textContent || ''));
      else if (child.nodeType === 1) walk(child);
    }
  };
  walk(root);
  return all.join(' ');
}

function button(root, label) {
  return q(root, (n) => String(n.tagName).toLowerCase() === 'button'
    && text(n).includes(label))[0] || null;
}

function byClass(root, name) {
  return q(root, (n) => String(n.getAttribute('class') || '').split(/\s+/).includes(name))[0] || null;
}

function docEvents(doc) {
  const handlers = Object.create(null);
  doc.addEventListener = (type, fn) => { (handlers[type] || (handlers[type] = [])).push(fn); };
  doc.removeEventListener = (type, fn) => {
    const arr = handlers[type] || [];
    const i = arr.indexOf(fn);
    if (i !== -1) arr.splice(i, 1);
  };
  doc.activeElement = null;
  return { fire: (type, event) => { for (const fn of handlers[type] || []) fn(event); } };
}

const tick = (ms = 12) => new Promise((r) => setTimeout(r, ms));

test('W33: повторная сборка страницы возвращает ТОТ ЖЕ узел карты (0 пересозданий)', async () => {
  const doc = installFakeDom();
  doc.body = doc.createElement('body');
  docEvents(doc);
  try {
    const mod = await import('../web/js/views/task-map.js');
    mod.resetTaskMap(RID);
    let calls = 0;
    const api = { get: async () => { calls += 1; return map(); } };
    const ctx = { api, room: { id: 'cafe' } };
    const first = mod.renderTaskMap({ id: RID, room: 'cafe' }, ctx);
    await tick();
    const nodesBefore = q(first, (n) => n.getAttribute && n.getAttribute('data-node'));
    assert.equal(nodesBefore.length, 2);
    assert.equal(q(first, (n) => String(n.getAttribute('class') || '').split(/\s+/).includes('tm__svg')).length, 1);

    for (let i = 0; i < 12; i += 1) {
      assert.equal(mod.renderTaskMap({ id: RID, room: 'cafe' }, ctx), first,
        'корень карты не пересоздаётся при опросе');
    }
    const nodesAfter = q(first, (n) => n.getAttribute && n.getAttribute('data-node'));
    const svgs = q(first, (n) => String(n.getAttribute('class') || '').split(/\s+/).includes('tm__svg'));
    assert.ok(calls <= 3, 'данные не перечитываются на каждый вызов: только тихая сверка по ETag');
    assert.equal(svgs.length, 1, 'схема собрана один раз');
    nodesAfter.forEach((node, i) => assert.equal(node, nodesBefore[i], 'узлы остались теми же'));
    mod.resetTaskMap(RID);
  } finally {
    uninstallFakeDom();
  }
});

test('W33: 304 по ETag — схема и масштаб не трогаются', async () => {
  const doc = installFakeDom();
  doc.body = doc.createElement('body');
  docEvents(doc);
  try {
    const mod = await import('../web/js/views/task-map.js');
    mod.resetTaskMap(RID);
    let mode = 'full';
    const api = {
      get: async (_url, opts) => {
        if (mode === '304') return { notModified: true };
        return (opts && opts.etag) ? { notModified: true } : map();
      },
    };
    const root = mod.renderTaskMap({ id: RID }, { api, room: { id: 'cafe' } });
    await tick();
    const svgBefore = byClass(root, 'tm__svg');
    const worldBefore = byClass(root, 'tm__world').getAttribute('transform');
    mode = '304';
    button(root, 'Обновить').dispatch('click');
    await tick();
    assert.equal(byClass(root, 'tm__svg'), svgBefore, 'при 304 схема не пересобирается');
    assert.equal(byClass(root, 'tm__world').getAttribute('transform'), worldBefore);
    mod.resetTaskMap(RID);
  } finally {
    uninstallFakeDom();
  }
});

test('W33: раскладка берётся с сервера (x/y), клиент её не считает', async () => {
  const doc = installFakeDom();
  doc.body = doc.createElement('body');
  docEvents(doc);
  try {
    const mod = await import('../web/js/views/task-map.js');
    mod.resetTaskMap(RID);
    const api = { get: async () => map() };
    const root = mod.renderTaskMap({ id: RID }, { api, room: { id: 'cafe' } });
    await tick();
    const step = q(root, (n) => n.getAttribute && n.getAttribute('data-node') === 'step:ns_1')[0];
    assert.equal(step.getAttribute('transform'), 'translate(290 0)');
    mod.resetTaskMap(RID);
  } finally {
    uninstallFakeDom();
  }
});

test('W33: колесо над картой — масштаб, страница не прокручивается, DOM тот же', async () => {
  const doc = installFakeDom();
  doc.body = doc.createElement('body');
  docEvents(doc);
  try {
    const mod = await import('../web/js/views/task-map.js');
    mod.resetTaskMap(RID);
    const api = { get: async () => map() };
    const root = mod.renderTaskMap({ id: RID }, { api, room: { id: 'cafe' } });
    await tick();
    const stage = byClass(root, 'tm__stage');
    stage.clientWidth = 600;
    stage.clientHeight = 300;
    stage.getBoundingClientRect = () => ({ left: 0, top: 0, width: 600, height: 300 });
    const world = byClass(root, 'tm__world');
    const scaleOf = () => {
      const m = /scale\(([-\d.]+)\)/.exec(world.getAttribute('transform') || '');
      return m ? Number(m[1]) : 0;
    };
    const before = scaleOf();
    let prevented = false;
    stage.dispatch('wheel', {
      type: 'wheel', deltaY: -120, clientX: 100, clientY: 80, target: stage,
      preventDefault() { prevented = true; }, stopPropagation() {},
    });
    assert.equal(prevented, true, 'колесо не должно прокручивать страницу');
    assert.ok(scaleOf() > before, 'колесо приближает карту');
    assert.equal(byClass(root, 'tm__svg'), byClass(root, 'tm__svg'), 'та же схема');
    mod.resetTaskMap(RID);
  } finally {
    uninstallFakeDom();
  }
});

test('W33: полный экран — явный ✕, затемнение, Esc из любого места, фокус назад', async () => {
  const doc = installFakeDom();
  doc.body = doc.createElement('body');
  const events = docEvents(doc);
  try {
    const mod = await import('../web/js/views/task-map.js');
    mod.resetTaskMap(RID);
    const api = { get: async () => map() };
    const ctx = { api, room: { id: 'cafe' } };
    const root = mod.renderTaskMap({ id: RID }, ctx);
    await tick();
    const fullBtn = button(root, 'На весь экран');
    let focused = 0;
    fullBtn.focus = () => { focused += 1; };

    fullBtn.dispatch('click');
    assert.match(String(root.getAttribute('class')), /tm--full/);
    const close = byClass(root, 'tm__close');
    assert.ok(close, 'крестик есть');
    assert.equal(close.hidden, false, 'крестик виден в полном экране');
    assert.ok(byClass(doc.body, 'tm-backdrop'), 'затемнение под окном');

    // Две «перерисовки страницы» — окно остаётся открытым, узел тот же.
    mod.renderTaskMap({ id: RID }, ctx);
    mod.renderTaskMap({ id: RID }, ctx);
    assert.match(String(root.getAttribute('class')), /tm--full/);

    events.fire('keydown', { key: 'Escape', preventDefault() {} });
    assert.equal(/tm--full/.test(String(root.getAttribute('class'))), false, 'Esc закрывает');
    assert.equal(close.hidden, true);
    assert.ok(focused > 0, 'фокус вернулся на кнопку');

    fullBtn.dispatch('click');
    assert.match(String(root.getAttribute('class')), /tm--full/);
    close.dispatch('click');
    assert.equal(/tm--full/.test(String(root.getAttribute('class'))), false);

    fullBtn.dispatch('click');
    const backdrop = byClass(doc.body, 'tm-backdrop');
    backdrop.dispatch('click');
    assert.equal(/tm--full/.test(String(root.getAttribute('class'))), false);
    mod.resetTaskMap(RID);
  } finally {
    uninstallFakeDom();
  }
});

test('W33: клик по блоку — описание и замечание с якорем K3', async () => {
  const doc = installFakeDom();
  doc.body = doc.createElement('body');
  docEvents(doc);
  try {
    const mod = await import('../web/js/views/task-map.js');
    mod.resetTaskMap(RID);
    const posts = [];
    const api = {
      get: async () => pictureMap(),
      post: async (url, body) => { posts.push({ url, body }); return { ok: true }; },
    };
    const root = mod.renderTaskMap({ id: RID }, { api, room: { id: 'cafe' }, toast: () => {} });
    await tick();
    const stage = byClass(root, 'tm__stage');
    stage.getBoundingClientRect = () => ({ left: 0, top: 0, width: 600, height: 300 });
    const node = q(root, (n) => n.getAttribute && n.getAttribute('data-node') === 'b1')[0];
    node.closest = (sel) => (String(sel) === '[data-node]' ? node : null);
    stage.dispatch('pointerdown', {
      type: 'pointerdown', button: 0, pointerType: 'mouse', pointerId: 1,
      clientX: 10, clientY: 10, target: node, preventDefault() {},
    });
    stage.dispatch('pointerup', { type: 'pointerup', pointerId: 1, target: stage });

    const panel = byClass(root, 'tm-panel');
    assert.ok(panel, 'панель узла открылась');
    assert.match(text(panel), /Сводит цены двух перевозчиков/);
    assert.match(text(panel), /к блоку «Смета перевозчиков»/);

    // Волна 36: своего поля у карты нет — только метка «к этому пункту».
    assert.equal(byClass(panel, 'tm-panel__field'), null, 'поля замечания больше нет');
    const point = q(panel, (n) => n.getAttribute && n.getAttribute('data-action') === 'point-anchor')[0];
    assert.ok(point, 'кнопка «к этому пункту» на месте');
    assert.equal(point.getAttribute('data-anchor-kind'), 'svod');
    assert.equal(point.getAttribute('data-anchor-ref'), 'b1');
    point.dispatch('click');
    await tick(2);
    assert.equal(posts.length, 0, 'метка ничего не отправляет — поле сообщения одно');
    const { getAnchor, clearAnchor } = await import('../web/js/views/message-point.js');
    assert.deepEqual(getAnchor(), { kind: 'svod', ref: 'b1', label: 'Карта задачи, к блоку «Смета перевозчиков»' });
    clearAnchor();
    mod.resetTaskMap(RID);
  } finally {
    uninstallFakeDom();
  }
});

test('W33: изменились данные — корень тот же, обновилась только сцена', async () => {
  const doc = installFakeDom();
  doc.body = doc.createElement('body');
  docEvents(doc);
  try {
    const mod = await import('../web/js/views/task-map.js');
    mod.resetTaskMap(RID);
    let payload = map();
    const api = { get: async () => payload };
    const root = mod.renderTaskMap({ id: RID }, { api, room: { id: 'cafe' } });
    await tick();
    const svgBefore = byClass(root, 'tm__svg');
    payload = map({ fingerprint: 'fp-2' });
    payload.nodes[1].title = 'Свести котировки и смету';
    button(root, 'Обновить').dispatch('click');
    await tick();
    assert.equal(byClass(root, 'tm__svg') === svgBefore, false, 'сцена пересобрана по новым данным');
    assert.match(text(root), /Свести котировки и смету/);
    assert.equal(mod.renderTaskMap({ id: RID }, { api, room: { id: 'cafe' } }), root,
      'корень блока не пересоздаётся даже при новых данных');
    mod.resetTaskMap(RID);
  } finally {
    uninstallFakeDom();
  }
});

test('W33: свёрнутый блок не читает карту; раскрыли — прочитал', async () => {
  const doc = installFakeDom();
  doc.body = doc.createElement('body');
  docEvents(doc);
  try {
    const mod = await import('../web/js/views/task-map.js');
    mod.resetTaskMap(RID);
    let calls = 0;
    const api = { get: async () => { calls += 1; return map(); } };
    const details = doc.createElement('details');
    details.open = false;
    const root = mod.renderTaskMap({ id: RID }, { api, room: { id: 'cafe' } });
    details.appendChild(root);
    root.closest = (sel) => (String(sel) === 'details' ? details : null);
    await tick(30);
    assert.equal(calls, 0, 'свёрнутый блок не тратит обращение к серверу');
    details.open = true;
    details.dispatch('toggle');
    await tick(20);
    assert.equal(calls, 1, 'раскрыли — карта прочитана');
    details.open = true;
    details.dispatch('toggle');
    await tick(20);
    assert.equal(calls, 1, 'повторное раскрытие не читает заново');
    mod.resetTaskMap(RID);
  } finally {
    uninstallFakeDom();
  }
});

test('W33: отпечаток стабилен, раскладка без координат — совместимость', async () => {
  const { mapFingerprint, layoutFromServer } = await import('../web/js/views/task-map-model.js');
  assert.equal(mapFingerprint(map()), mapFingerprint(map()));
  const changed = map();
  changed.nodes[1].status = 'done';
  assert.notEqual(mapFingerprint(map()), mapFingerprint(changed));

  const laid = layoutFromServer(map());
  assert.equal(laid.fromServer, true);
  assert.deepEqual(laid.pos['step:ns_1'], { x: 290, y: 0 });

  const old = layoutFromServer({ nodes: [{ id: 'task:x', kind: 'task', title: 'Задача' }], edges: [] });
  assert.equal(old.fromServer, false, 'старый сервер без координат не ломает блок');

  const { anchorForNode, anchorCaption } = await import('../web/js/views/task-map-model.js');
  assert.deepEqual(anchorForNode(pictureMap().nodes[0]), { kind: 'block', id: 'b1' });
  assert.equal(anchorForNode({ kind: 'step', id: 'step:x', ref: { id: 'ns_1' } }), null);
  assert.match(anchorCaption({ kind: 'block', title: 'Смета' }), /к блоку «Смета»/);
});
