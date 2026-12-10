/**
 * w37-p3-drag.test.mjs — перетаскивание окна за шапку комнаты (волна 37, Д93).
 *
 * Что доказываем:
 *  · геометрия полосы: из прямоугольника шапки вычитаются кнопки, остаются только
 *    пустые места; мусор и выход за пределы ничего не ломают;
 *  · страница комнаты отдаёт хозяину модель шапки (прямоугольник + занятые места)
 *    и умеет отдать её и сообщением (<iframe>), и функцией (спросит <webview>);
 *  · в CSS шапки пустые места — `-webkit-app-region: drag`, кнопки/поля — `no-drag`,
 *    и правило включается только у хозяина (data-host-chrome), не в браузере.
 *
 *   node --test tests/w37-p3-drag.test.mjs
 */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { pathToFileURL } from 'node:url'
import path from 'node:path'
import os from 'node:os'

// ── плагин без Electron: те же заглушки импортов, что и в smoke-тесте ───────
const dir = path.join(os.tmpdir(), 'teamroom-drag-' + process.pid)
mkdirSync(dir, { recursive: true })
writeFileSync(
  path.join(dir, 'sdk.mjs'),
  "export const ROUTES_AREA = 'routes'\nexport const SIDEBAR_NAV_AREA = 'sidebar.nav'\nexport const PALETTE_AREA = 'palette'\nexport const host = {}\n"
)
writeFileSync(
  path.join(dir, 'react.mjs'),
  'export const useState = init => [typeof init === "function" ? init() : init, () => {}]\n' +
    'export const useRef = init => ({ current: init })\n' +
    'export const useEffect = () => {}\n' +
    'export const useCallback = fn => fn\n'
)
writeFileSync(path.join(dir, 'jsx.mjs'), 'export const jsx = () => null\nexport const jsxs = jsx\n')

const root = path.dirname(new URL(import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, '$1'))
const source = readFileSync(path.join(root, '..', 'desktop-plugin', 'plugin.js'), 'utf8')
const rewritten = source
  .replace(/from '@hermes\/plugin-sdk'/g, `from ${JSON.stringify(pathToFileURL(path.join(dir, 'sdk.mjs')).href)}`)
  .replace(/from 'react\/jsx-runtime'/g, `from ${JSON.stringify(pathToFileURL(path.join(dir, 'jsx.mjs')).href)}`)
  .replace(/from 'react'/g, `from ${JSON.stringify(pathToFileURL(path.join(dir, 'react.mjs')).href)}`)
writeFileSync(path.join(dir, 'plugin.js'), rewritten)
writeFileSync(path.join(dir, 'package.json'), '{"type":"module"}\n')

const plugin = await import(pathToFileURL(path.join(dir, 'plugin.js')).href)
const { dragSegments } = plugin

const bar = readFileSync(path.join(root, '..', 'web', 'js', 'topbar-drag.js'), 'utf8')
const guest = await import('data:text/javascript;base64,' + Buffer.from(bar, 'utf8').toString('base64'))

const css = readFileSync(path.join(root, '..', 'web', 'css', 'components.css'), 'utf8')
const tokens = readFileSync(path.join(root, '..', 'web', 'css', 'tokens.css'), 'utf8')

// ── геометрия: полоса минус кнопки ─────────────────────────────────────────

test('полоса без кнопок остаётся целой', () => {
  const out = dragSegments({ x: 0, y: 0, w: 300, h: 52 }, [])
  assert.equal(out.length, 1)
  assert.deepEqual(out[0], { left: 0, top: 0, width: 300, height: 52 })
})

test('кнопка на всю высоту делит полосу на две части', () => {
  const out = dragSegments({ x: 0, y: 0, w: 300, h: 40 }, [{ x: 100, y: 0, w: 50, h: 40 }])
  assert.deepEqual(out, [
    { left: 0, top: 0, width: 98, height: 40 },
    { left: 152, top: 0, width: 148, height: 40 }
  ])
})

test('кнопка в середине: сверху и снизу полоса целая, рядом — нет', () => {
  const out = dragSegments({ x: 0, y: 0, w: 300, h: 40 }, [{ x: 100, y: 10, w: 50, h: 20 }])
  // Вокруг кнопки ещё 2 px запаса: полоса сверху и снизу целая, в середине два куска.
  assert.deepEqual(out, [
    { left: 0, top: 0, width: 300, height: 8 },
    { left: 0, top: 8, width: 98, height: 24 },
    { left: 152, top: 8, width: 148, height: 24 },
    { left: 0, top: 32, width: 300, height: 8 }
  ])
})

test('кнопки по краям: остаётся только середина', () => {
  const out = dragSegments({ x: 0, y: 0, w: 400, h: 52 }, [
    { x: 0, y: 0, w: 60, h: 52 },
    { x: 340, y: 0, w: 60, h: 52 }
  ])
  assert.deepEqual(out, [{ left: 62, top: 0, width: 276, height: 52 }])
})

test('зазор уже 24 px не превращается в зону перетаскивания', () => {
  const out = dragSegments({ x: 0, y: 0, w: 200, h: 40 }, [
    { x: 0, y: 0, w: 100, h: 40 },
    { x: 110, y: 0, w: 90, h: 40 }
  ])
  assert.deepEqual(out, [])
})

test('кнопка вне полосы ничего не меняет', () => {
  const out = dragSegments({ x: 0, y: 0, w: 300, h: 40 }, [{ x: 400, y: 100, w: 50, h: 20 }])
  assert.deepEqual(out, [{ left: 0, top: 0, width: 300, height: 40 }])
})

test('мусор и отрицательные размеры: пусто, без исключений', () => {
  for (const band of [null, {}, { x: 0, y: 0, w: 0, h: 0 }, { x: 'a', y: 0, w: 10, h: 10 }, { x: 0, y: 0, w: -5, h: 10 }]) {
    assert.deepEqual(dragSegments(band, []), [])
  }
  assert.deepEqual(dragSegments({ x: 0, y: 0, w: 100, h: 20 }, [null, 'x', { x: 0, y: 0, w: 'a' }]), [
    { left: 0, top: 0, width: 100, height: 20 }
  ])
})

test('кусков не больше восьми: узкая шапка с десятком кнопок', () => {
  const holes = []
  for (let i = 0; i < 20; i += 1) holes.push({ x: i * 15, y: 0, w: 6, h: 40 })
  const out = dragSegments({ x: 0, y: 0, w: 320, h: 40 }, holes)
  assert.ok(out.length <= 8, 'кусков ' + out.length)
  for (const rect of out) assert.ok(rect.width >= 24, 'щель ' + rect.width + ' px не должна быть зоной')
})

// ── страница комнаты: модель шапки ──────────────────────────────────────────
function fakeNode(rect, children = []) {
  return {
    rect,
    children,
    getBoundingClientRect: () => ({ left: rect.x, top: rect.y, width: rect.w, height: rect.h }),
    querySelectorAll: () => children
  }
}

function fakeDoc(row) {
  return {
    querySelector: selector => (selector === '#topbar .topbar__row' ? row : null),
    defaultView: { innerWidth: 1440, innerHeight: 900 }
  }
}

test('модель шапки: прямоугольник строки и все кнопки внутри', () => {
  const button = fakeNode({ x: 1326, y: 12, w: 28, h: 28 })
  const link = fakeNode({ x: 84, y: 14, w: 220, h: 24 })
  const row = fakeNode({ x: 60, y: 0, w: 1380, h: 52 }, [button, link])
  const model = guest.topbarDragModel(fakeDoc(row))

  assert.deepEqual(model.rect, { x: 60, y: 0, w: 1380, h: 52 })
  assert.equal(model.holes.length, 2)
  assert.deepEqual(model.viewport, { w: 1440, h: 900 })
})

test('вложенные прямоугольники и скрытые элементы не нужны', () => {
  const button = fakeNode({ x: 100, y: 10, w: 80, h: 32 })
  const label = fakeNode({ x: 104, y: 14, w: 40, h: 20 }) // внутри кнопки
  const hidden = { getBoundingClientRect: () => ({ left: 0, top: 0, width: 0, height: 0 }) }
  const row = fakeNode({ x: 0, y: 0, w: 600, h: 52 }, [button, label, hidden])
  const model = guest.topbarDragModel(fakeDoc(row))

  assert.equal(model.holes.length, 1, 'осталась только внешняя кнопка')
  assert.deepEqual(model.holes[0], { x: 100, y: 10, w: 80, h: 32 })
})

test('страница без шапки или слишком узкая шапка — модели нет', () => {
  assert.equal(guest.topbarDragModel(fakeDoc(null)), null)
  const tiny = fakeNode({ x: 0, y: 0, w: 40, h: 52 })
  assert.equal(guest.topbarDragModel(fakeDoc(tiny)), null)
})

test('гость отдаёт модель сообщением и функцией (путь <iframe> и <webview>)', () => {
  const button = fakeNode({ x: 100, y: 12, w: 28, h: 28 })
  const row = fakeNode({ x: 0, y: 0, w: 800, h: 52 }, [button])
  const doc = fakeDoc(row)
  const posted = []
  const win = {
    document: doc,
    parent: { postMessage: message => posted.push(message) },
    addEventListener: () => {},
    removeEventListener: () => {},
    setTimeout: () => 0,
    clearTimeout: () => {},
    innerWidth: 1440,
    innerHeight: 900
  }

  const link = guest.connectTopbarDrag({ win, doc })
  assert.equal(typeof win.__teamRoomTopbar, 'function')
  assert.equal(win.__teamRoomTopbar().rect.w, 800)

  assert.equal(link.send(), true)
  assert.equal(posted.length, 1)
  assert.equal(posted[0].type, 'team-room:topbar')
  assert.equal(posted[0].version, 1)
  assert.deepEqual(posted[0].rect, { x: 0, y: 0, w: 800, h: 52 })
  assert.equal(posted[0].holes.length, 1)

  link.stop()
})

test('в браузере без хозяина сообщение не отправляется', () => {
  const row = fakeNode({ x: 0, y: 0, w: 800, h: 52 }, [])
  const doc = fakeDoc(row)
  const posted = []
  const win = {
    document: doc,
    parent: null,
    addEventListener: () => {},
    removeEventListener: () => {},
    setTimeout: () => 0,
    clearTimeout: () => {},
    innerWidth: 1440,
    innerHeight: 900
  }
  win.parent = win

  const link = guest.connectTopbarDrag({ win, doc })
  assert.equal(link.send(), false)
  assert.equal(posted.length, 0)
  link.stop()
})

// ── хозяин: модель гостя → координаты области плагина ───────────────────────

test('модель гостя переводится в координаты области и уступает кнопкам окна', () => {
  const model = { rect: { x: 60, y: 0, w: 1380, h: 52 }, holes: [{ x: 600, y: 0, w: 88, h: 52 }] }
  const holderBox = { left: 0, top: 0, width: 1440, height: 800 }
  const guestBox = { left: 0, top: 6, width: 1440, height: 794 }
  const out = plugin.topbarSegments(model, holderBox, guestBox, 145)

  // Сдвиг области (top 6) учтён; справа полоса упирается в кнопки окна: 1440 − 145 = 1295.
  assert.deepEqual(out, [
    { left: 60, top: 6, width: 538, height: 52 },
    { left: 690, top: 6, width: 605, height: 52 }
  ])
})

test('модель с мусором не принимается, полоса не растягивается на страницу', () => {
  assert.equal(plugin.normalizeTopbarModel(null), null)
  assert.equal(plugin.normalizeTopbarModel({ type: 'другое', rect: { x: 0, y: 0, w: 900, h: 52 } }), null)
  assert.equal(plugin.normalizeTopbarModel({ type: 'team-room:topbar', rect: { x: 0, y: 0, w: 10, h: 4 } }), null)
  assert.equal(plugin.normalizeTopbarModel({ type: 'team-room:topbar', rect: { x: 0, y: 0, w: 900, h: 52 }, holes: 'нет' }).holes.length, 0)

  const huge = plugin.normalizeTopbarModel({ type: 'team-room:topbar', rect: { x: 0, y: 0, w: 900, h: 4000 }, holes: [] })
  assert.ok(huge, 'модель с огромной высотой принимается, но обрезается')
  const box = { left: 0, top: 0, width: 900, height: 800 }
  const out = plugin.topbarSegments(huge, box, box, 0)
  assert.equal(out.length, 1)
  assert.equal(out[0].height, 72, 'полоса не может закрыть страницу целиком')
})

// ── CSS шапки ───────────────────────────────────────────────────────────────

test('пустые места шапки — drag, кнопки и поля — no-drag', () => {
  assert.match(css, /:root\[data-host-chrome\]\s*\.topbar__row\s*\{[^}]*-webkit-app-region:\s*drag/, 'нет зоны перетаскивания у шапки')
  const carve = css.match(/:root\[data-host-chrome\]\s*\.topbar__row\s+:is\([\s\S]*?\)\s*\{[^}]*-webkit-app-region:\s*no-drag[^}]*\}/)
  assert.ok(carve, 'нет исключения для кнопок')
  for (const part of ['button', 'a[href]', 'input', 'select', 'textarea', '[role="button"]', '[tabindex]']) {
    assert.ok(carve[0].includes(part), 'в исключении нет «' + part + '»')
  }
})

test('правило включается только у хозяина, а не в браузере и демо', () => {
  const plain = css.match(/(^|\n)\s*\.topbar__row\s*\{[^}]*webkit-app-region[^}]*\}/)
  assert.equal(plain, null, 'app-region не должен стоять без :root[data-host-chrome]')
})

test('вид шапки не изменился: высота 52 px, отступы те же', () => {
  assert.match(tokens, /--topbar-height:\s*52px/)
  assert.match(css, /\.topbar__row\s*\{[^}]*min-height:\s*var\(--topbar-height\)/)
})
