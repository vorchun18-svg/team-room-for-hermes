/**
 * Полоса перетаскивания окна — сторона страницы комнаты (волна 37, Д93).
 *
 * Зачем: страница комнаты открывается внутри Hermes (`<webview>`, запасной путь —
 * `<iframe>`). `-webkit-app-region` внутри встроенной страницы окно хозяина НЕ
 * двигает: `<webview>` — отдельный процесс со своим окном, а область
 * перетаскивания главного фрейма встроенную страницу не включает. Поэтому
 * полосу рисует плагин в DOM хозяина, поверх шапки комнаты.
 *
 * Что делает этот модуль: считает, где в шапке стоят кнопки и поля (`.topbar__row`),
 * и отдаёт хозяину прямоугольник шапки и прямоугольники занятых мест. Хозяин
 * вычитает занятые места из полосы и получает пустые места — их и делает зоной
 * перетаскивания. Разметку не меняем: шапка уже состоит из групп, а «пустое место»
 * — это то, что осталось между ними.
 *
 * Координаты — в пикселях вьюпорта страницы (как `getBoundingClientRect`).
 * Ничего не пишет в DOM и не меняет вид; в браузере без хозяина молчит.
 */

/** Тип сообщения хозяину. */
export const TOPBAR_MESSAGE = 'team-room:topbar'
/** Версия контракта: хозяин проверяет поля, версию не требует. */
export const TOPBAR_VERSION = 1

/** Что считаем занятым местом: всё, что должно получать мышь и клавиатуру. */
export const HOLE_SELECTOR = [
  'button',
  'a[href]',
  'input',
  'select',
  'textarea',
  'label',
  'summary',
  '[role="button"]',
  '[role="tab"]',
  '[role="combobox"]',
  '[role="switch"]',
  '[contenteditable="true"]',
  '[tabindex]:not([tabindex="-1"])'
].join(', ')

/** Сколько занятых мест отдаём: шапка больше не имеет, а хозяин не растёт. */
const MAX_HOLES = 40
/** Шапка уже этого — не шапка (страница ещё не отрисована). */
const MIN_ROW_WIDTH = 80
const MIN_ROW_HEIGHT = 8

/**
 * Прямоугольник элемента в пикселях вьюпорта.
 * @returns {{x:number,y:number,w:number,h:number}|null}
 */
export function rectOf(el) {
  if (!el || typeof el.getBoundingClientRect !== 'function') return null
  let box = null
  try {
    box = el.getBoundingClientRect()
  } catch {
    return null
  }
  if (!box) return null
  const x = Number(box.left)
  const y = Number(box.top)
  const w = Number(box.width)
  const h = Number(box.height)
  if (![x, y, w, h].every((value) => Number.isFinite(value))) return null
  if (w <= 0 || h <= 0) return null // скрытое (display:none) не занимает место
  return {
    x: Math.round(x * 100) / 100,
    y: Math.round(y * 100) / 100,
    w: Math.round(w * 100) / 100,
    h: Math.round(h * 100) / 100
  }
}

/** Вложенные прямоугольники (подпись внутри кнопки) не нужны — оставляем внешние. */
function outerRects(rects) {
  const sorted = [...rects].sort((a, b) => b.w * b.h - a.w * a.h)
  const kept = []

  for (const rect of sorted) {
    const inside = kept.some(
      (outer) =>
        rect.x >= outer.x - 0.5 &&
        rect.y >= outer.y - 0.5 &&
        rect.x + rect.w <= outer.x + outer.w + 0.5 &&
        rect.y + rect.h <= outer.y + outer.h + 0.5
    )

    if (!inside) kept.push(rect)
    if (kept.length >= MAX_HOLES) break
  }

  return kept
}

/**
 * Модель шапки: прямоугольник строки и занятые места внутри неё.
 * @param {Document} [doc]
 * @returns {{rect:object, holes:object[], viewport:{w:number,h:number}}|null}
 */
export function topbarDragModel(doc) {
  const target = doc || (typeof document !== 'undefined' ? document : null)
  if (!target || typeof target.querySelector !== 'function') return null

  let row = null

  try {
    row = target.querySelector('#topbar .topbar__row')
  } catch {
    return null
  }

  const rect = rectOf(row)
  if (!rect || rect.w < MIN_ROW_WIDTH || rect.h < MIN_ROW_HEIGHT) return null

  let found = []

  try {
    found = typeof row.querySelectorAll === 'function' ? [...row.querySelectorAll(HOLE_SELECTOR)] : []
  } catch {
    found = []
  }

  const holes = outerRects(found.map(rectOf).filter(Boolean))
  const view = target.defaultView || (typeof window !== 'undefined' ? window : null)

  return {
    rect,
    holes,
    viewport: {
      w: view && Number.isFinite(Number(view.innerWidth)) ? Number(view.innerWidth) : 0,
      h: view && Number.isFinite(Number(view.innerHeight)) ? Number(view.innerHeight) : 0
    }
  }
}

/** Есть ли живой хозяин: страница встроена (запасной <iframe> виден по parent). */
function hasHost(win) {
  try {
    return Boolean(win && win.parent && win.parent !== win)
  } catch {
    return false
  }
}

/**
 * Подключить отправку модели хозяину.
 *
 * Два пути, как и у темы:
 *  · `<iframe>` — `postMessage` родителю (в `<webview>` между процессами он не ходит);
 *  · `<webview>` — хозяин сам спросит `window.__teamRoomTopbar()` через
 *    `executeJavaScript`, поэтому функция всегда выставлена.
 *
 * @returns {{model: Function, send: Function, stop: Function}|null}
 */
export function connectTopbarDrag(options = {}) {
  const win = options.win || (typeof window !== 'undefined' ? window : null)
  if (!win || typeof win.addEventListener !== 'function') return null

  const doc = options.doc || win.document
  const state = { sent: 0, last: null }

  const model = () => {
    const value = topbarDragModel(doc)
    state.last = value
    return value
  }

  const send = () => {
    const value = model()
    if (!value || !hasHost(win) || typeof win.parent.postMessage !== 'function') return false
    try {
      win.parent.postMessage({ type: TOPBAR_MESSAGE, version: TOPBAR_VERSION, ...value }, '*')
      state.sent += 1
      return true
    } catch {
      return false
    }
  }

  let pending = null
  const schedule = () => {
    if (pending) win.clearTimeout(pending)
    pending = win.setTimeout(() => {
      pending = null
      send()
    }, 150)
  }

  win.addEventListener('resize', schedule)

  let observer = null

  try {
    const bar = doc && typeof doc.querySelector === 'function' ? doc.querySelector('#topbar') : null
    if (bar && typeof win.MutationObserver === 'function') {
      observer = new win.MutationObserver(schedule)
      observer.observe(bar, { attributes: true, childList: true, subtree: true })
    }
  } catch {
    // наблюдатель не поднялся — останутся resize и повторные отправки
  }

  try {
    win.addEventListener('team-room:theme-applied', schedule)
  } catch {
    // нет события — не беда
  }

  // Шапка собирается после первых данных: повторяем отправку, пока страница грузится.
  const retries = [0, 250, 800, 2000].map((ms) => win.setTimeout(send, ms))

  try {
    win.__teamRoomTopbar = model
  } catch {
    // окно заморожено
  }

  return {
    model,
    send,
    state,
    stop() {
      if (pending) win.clearTimeout(pending)
      retries.forEach((id) => win.clearTimeout(id))
      try {
        win.removeEventListener('resize', schedule)
        win.removeEventListener('team-room:theme-applied', schedule)
      } catch {
        // ничего
      }
      try {
        if (observer) observer.disconnect()
      } catch {
        // уже отключён
      }
      try {
        delete win.__teamRoomTopbar
      } catch {
        // ничего
      }
    }
  }
}

/** Побочный эффект при подключении модуля в браузере: в node (тесты) — молчит. */
if (typeof window !== 'undefined' && typeof window.document !== 'undefined') {
  try {
    connectTopbarDrag()
  } catch {
    // страница живёт и без полосы перетаскивания
  }
}
