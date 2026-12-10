/**
 * Плагин «Командные комнаты» для Hermes Desktop.
 *
 * Показывает локальный сервер «Комната команды» (http://127.0.0.1:8777)
 * прямо внутри приложения — отдельной страницей на всю область, без рамок
 * и без вкладок браузера. Плюс строка в левом меню и команда в ⌘K / Ctrl+K.
 *
 * Правила живучести (Hermes обновляется часто и подменяет SDK):
 *  · импортируем ПРОСТРАНСТВА ИМЁН (import * as), а не именованные экспорты —
 *    исчезнувший именованный экспорт ломает загрузку всего файла на этапе
 *    связывания модуля, а отсутствующее свойство объекта — нет;
 *  · именами областей (routes / sidebar.nav / palette) берём из SDK, а если
 *    константа пропала — подставляем литерал;
 *  · весь register() в try/catch, всё необязательное — через ?. и try/catch;
 *  · собственный PLUGIN_VERSION — сторож сравнивает его с установленной копией.
 *
 * Только эти импорты: @hermes/plugin-sdk, react, react/jsx-runtime. Без JSX.
 */

import * as SDK from '@hermes/plugin-sdk'
import * as ReactNS from 'react'
import * as JSXNS from 'react/jsx-runtime'

export const PLUGIN_VERSION = '1.14.0'

const ID = 'team-room'
const NAME = 'Командные комнаты'
const BASE_URL = 'http://127.0.0.1:8777/'
const RETRY_MS = 5000
const WATCHDOG_MS = 12000

// ── SDK-двери: всё необязательное ───────────────────────────────────────────
const React = ReactNS && ReactNS.useEffect ? ReactNS : ReactNS && ReactNS.default ? ReactNS.default : {}
const jsx = (JSXNS && (JSXNS.jsx || (JSXNS.default && JSXNS.default.jsx))) || null
const jsxs = (JSXNS && (JSXNS.jsxs || (JSXNS.default && JSXNS.default.jsxs))) || jsx
const host = (SDK && SDK.host) || {}

const ROUTES_AREA = (SDK && SDK.ROUTES_AREA) || 'routes'
const SIDEBAR_NAV_AREA = (SDK && SDK.SIDEBAR_NAV_AREA) || 'sidebar.nav'
const PALETTE_AREA = (SDK && SDK.PALETTE_AREA) || 'palette'

const warn = message => {
  try {
    if (typeof console !== 'undefined' && console.warn) {
      console.warn('[team-room] ' + message)
    }
  } catch {
    // молчим: журнал не должен ломать плагин
  }
}

// ── Тема: только через документ, с защитой ──────────────────────────────────
function detectTheme() {
  try {
    const root = typeof document !== 'undefined' ? document.documentElement : null

    if (!root) {
      return 'light'
    }

    const attr = String(
      root.getAttribute('data-theme') ||
        root.getAttribute('data-color-scheme') ||
        root.getAttribute('data-appearance') ||
        ''
    ).toLowerCase()

    if (attr.indexOf('dark') >= 0) {
      return 'dark'
    }

    if (attr.indexOf('light') >= 0) {
      return 'light'
    }

    if (root.classList) {
      if (root.classList.contains('dark')) {
        return 'dark'
      }

      if (root.classList.contains('light')) {
        return 'light'
      }
    }

    if (typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
      const media = window.matchMedia('(prefers-color-scheme: dark)')

      if (media && media.matches) {
        return 'dark'
      }
    }
  } catch {
    // не смогли прочитать тему — светлая по умолчанию
  }

  return 'light'
}

function frameUrl() {
  // B-16: при пересоздании webview открываем ТОТ ЖЕ маршрут, а не «дом».
  // E (дефект 53): маршрут берём из хранилища ХОСТА — память окна умирает
  // вместе с окном, а после перезагрузки человек ждёт своё место.
  const hash = lastHash || readStoredRoute()
  lastHash = hash
  // `why` — причина открытия для журнала сервера (дефект 51/55).
  return BASE_URL + '?theme=' + detectTheme() + '&why=' + (hash ? 'host-recreate' : 'first-open')
    + (hash ? hash : '')
}

// ── Память маршрута (B-16) ──────────────────────────────────────────────────
/* Страница сообщает маршрут: `postMessage({type:'team-room:route', hash})`.
   В браузере и в <iframe> это доходит до хозяина напрямую; в <webview> между
   процессами postMessage не ходит, поэтому там же читаем адрес гостя
   (`did-navigate-in-page` + `location.hash`) — источник правды один: адрес.
   E (дефект 53): маршрут хранится в localStorage ХОСТА, а не только в памяти
   окна: после перезагрузки окна плагин открывает то же место. */
const ROUTE_STORE_KEY = 'hermes.team-room.lastRoute'

/** Маршрут из хранилища хоста ('' — нет или не наш). */
function readStoredRoute() {
  try {
    const store = typeof localStorage !== 'undefined' ? localStorage : null
    if (!store) return ''
    return hashOf(store.getItem(ROUTE_STORE_KEY) || '')
  } catch {
    return ''
  }
}

/** Запомнить маршрут вне памяти окна (пустой — «дом», запись убираем). */
function writeStoredRoute(hash) {
  try {
    const store = typeof localStorage !== 'undefined' ? localStorage : null
    if (!store) return
    if (hash) store.setItem(ROUTE_STORE_KEY, hash)
    else store.removeItem(ROUTE_STORE_KEY)
  } catch {
    // приватный режим / запрет хранилища — работаем как раньше, без памяти
  }
}

let lastHash = readStoredRoute()

/** Хэш из строки вида `#/room/…` или полного адреса. '' — не наш маршрут. */
function hashOf(value) {
  const raw = String(value == null ? '' : value).trim()
  if (!raw) return ''
  if (raw.charAt(0) === '#') return raw.length <= 512 ? raw : ''
  try {
    const url = new URL(raw)
    return String(url.hash || '').slice(0, 512)
  } catch {
    return ''
  }
}

/**
 * Запомнить маршрут гостя. `#` и `#/` — это «дом», старый маршрут забываем;
 * пустое/непонятное значение память не портит.
 * @returns {string} актуальный хэш
 */
function rememberRoute(value) {
  const hash = hashOf(value)
  if (!hash) return lastHash
  if (hash === '#' || hash === '#/') {
    lastHash = ''
    writeStoredRoute('')
    return lastHash
  }
  if (hash.charAt(0) === '#' && hash.charAt(1) === '/') {
    if (hash !== lastHash) writeStoredRoute(hash)
    lastHash = hash
  }
  return lastHash
}

/** Прочитать адрес гостя (webview: без этого postMessage-путь недоступен). */
function readGuestHash(view) {
  if (!view || typeof view.executeJavaScript !== 'function') return
  try {
    const result = view.executeJavaScript('location.hash')
    if (result && typeof result.then === 'function') {
      result.then(hash => rememberRoute(hash)).catch(() => {
        // страница ещё грузится или уже уехала
      })
    }
  } catch {
    // webview не готов — маршрут придёт следующим событием
  }
}

/** Сообщение страницы о маршруте (iframe и встроенные варианты). */
function routeFromMessage(data) {
  if (!data || typeof data !== 'object') return ''
  if (data.type !== 'team-room:route') return ''
  return rememberRoute(data.hash)
}

// ── Тема хозяина: читаем токены и передаём странице ─────────────────────────
/* Страница комнаты умеет принимать тему (web/js/theme-bridge.js): поверхности,
   текст, штрихи, акцент и радиус. Здесь мы ТОЛЬКО читаем вычисленные значения
   у приложения-хозяина — ничего не пишем в его DOM (правило волны 17). */
const HOST_TOKENS = [
  '--ui-bg-chrome', '--ui-bg-sidebar', '--ui-bg-editor', '--ui-bg-elevated',
  '--ui-accent', '--ui-base',
  '--ui-text-primary', '--ui-text-secondary', '--ui-text-tertiary', '--ui-text-quaternary',
  '--ui-stroke-primary', '--ui-stroke-secondary', '--ui-stroke-tertiary', '--ui-stroke-quaternary'
]
/* Радиус хозяина. Порядок важен: в Hermes 1.0.0 --radius-lg — это МАЛЫЙ
   радиус управления (calc(--radius-scalar 0.2 × 0.75rem) ≈ 2.4 px), а радиус
   карточек — --radius (0.75rem = 12 px). Комнате нужен второй: с --radius-lg
   она получала 2 px и выглядела острее приложения-хозяина. */
const RADIUS_TOKENS = ['--ui-radius-lg', '--ui-radius', '--radius', '--radius-lg']

/* Шрифты хозяина (Д96): основное и моноширинное семейства + базовый кегль.
   Читаем вычисленные значения: --dt-font-sans уже начинается с выбранного
   человеком шрифта (themes/context.tsx), --dt-font-mono — фирменная моно-
   гарнитура Hermes, --dt-base-size — «размер текста» из настроек.
   portal-* стоят запасными: в 1.0.0 витрина называет лица иначе, но в гостя
   Mona Sans/Oswald не завезены, поэтому первым идёт dt-стек. */
const FONT_TOKENS = {
  sans: ['--dt-font-sans', '--portal-font-body'],
  mono: ['--dt-font-mono', '--portal-font-mono'],
  base: ['--dt-base-size']
}

/**
 * Сколько места справа сверху занимает «Свернуть / Развернуть / Закрыть» (Hermes 1.0.0).
 * В Windows/Linux окно рисует эти кнопки внутри самой страницы хозяина (fixed, правый верхний
 * угол, 138×34 px), поверх встроенной комнаты, и они налезали на кнопки шапки. Меряем живой
 * блок [data-window-controls] и пересечение с областью комнаты; если блока нет — на Windows
 * берём размеры по умолчанию. Возвращает {end, top} в px (0 — перекрытия нет).
 */
function hostChromeInset(view) {
  try {
    const box = view && typeof view.getBoundingClientRect === 'function' ? view.getBoundingClientRect() : null
    if (!box || !box.width) return null
    const cluster = document.querySelector('[data-window-controls]')
    if (cluster) {
      const c = cluster.getBoundingClientRect()
      if (!c.width || c.left >= box.right || c.bottom <= box.top) return { end: 0, top: 0 }
      return {
        end: Math.max(0, Math.ceil(box.right - c.left)) + 6,
        top: Math.max(0, Math.ceil(c.bottom - box.top))
      }
    }
    const ua = String((navigator && navigator.userAgent) || '')
    if (/Windows|Linux/i.test(ua) && box.top < 34) return { end: 144, top: 34 }
    return { end: 0, top: 0 }
  } catch {
    return null
  }
}

// ── Перетаскивание окна (Д93) ───────────────────────────────────────────────
/* Страница комнаты живёт в <webview> (запасной путь — <iframe>), а `-webkit-app-region`
   внутри встроенной страницы окно хозяина не двигает: <webview> — отдельный процесс
   со своим окном, а область перетаскивания главного фрейма встроенную страницу не
   включает. Поэтому полосу рисует сам плагин в DOM хозяина — ПОВЕРХ пустых мест
   шапки комнаты. Гость присылает прямоугольник шапки и прямоугольники кнопок
   (сообщение `team-room:topbar`, web/js/topbar-drag.js), хозяин вычитает кнопки из
   полосы. Полоса не ловит мышь (pointer-events: none): она только область
   перетаскивания для системы, поэтому кнопки гостя под ней остаются живыми.
   Пока сообщения нет (страница старой версии), остаётся кромка 4 px: это верхний
   отступ строки шапки, кнопок там нет ни на одной ширине (замер 360/768/1024/1440). */
const TOPBAR_MESSAGE = 'team-room:topbar'
const DRAG_SAFE_TOP = 4
const DRAG_MAX_BAND = 72
const DRAG_MAX_HOLES = 40
const DRAG_HOLE_PAD = 2
const DRAG_MIN_WIDTH = 24
const DRAG_MAX_SEGMENTS = 8

/** Прямоугольник с числами и разумными пределами. */
function isBox(value) {
  if (!value || typeof value !== 'object') return false
  const x = Number(value.x)
  const y = Number(value.y)
  const w = Number(value.w)
  const h = Number(value.h)
  if (![x, y, w, h].every(Number.isFinite)) return false
  return Math.abs(x) <= 50000 && Math.abs(y) <= 50000 && w >= 0 && h >= 0 && w <= 20000 && h <= 20000
}

/**
 * Полоса минус занятые места: прямоугольники, по которым можно тянуть окно.
 * Режем полосу по горизонталям занятых мест и в каждой полоске вычитаем их по X.
 * @param {{x:number,y:number,w:number,h:number}} band
 * @param {Array<{x:number,y:number,w:number,h:number}>} holes
 * @returns {Array<{left:number,top:number,width:number,height:number}>} слева/сверху от области плагина
 */
export function dragSegments(band, holes) {
  if (!isBox(band) || band.w < 1 || band.h < 1) return []

  const base = { x: Number(band.x), y: Number(band.y), w: Number(band.w), h: Number(band.h) }
  const blockers = []
  const cuts = [base.y, base.y + base.h]

  for (const hole of (Array.isArray(holes) ? holes : []).slice(0, DRAG_MAX_HOLES)) {
    if (!isBox(hole) || hole.w <= 0 || hole.h <= 0) continue
    const x0 = Math.max(base.x, Number(hole.x) - DRAG_HOLE_PAD)
    const x1 = Math.min(base.x + base.w, Number(hole.x) + Number(hole.w) + DRAG_HOLE_PAD)
    const y0 = Math.max(base.y, Number(hole.y) - DRAG_HOLE_PAD)
    const y1 = Math.min(base.y + base.h, Number(hole.y) + Number(hole.h) + DRAG_HOLE_PAD)
    if (x1 - x0 <= 0 || y1 - y0 <= 0) continue
    blockers.push({ x0, x1, y0, y1 })
    cuts.push(y0, y1)
  }

  const rows = [...new Set(cuts.map(value => Math.round(value * 100) / 100))].sort((a, b) => a - b)
  const pieces = []

  for (let i = 0; i < rows.length - 1; i += 1) {
    const top = rows[i]
    const bottom = rows[i + 1]
    if (bottom - top < 1) continue

    const spans = blockers
      .filter(block => block.y0 < bottom && block.y1 > top)
      .map(block => [block.x0, block.x1])
      .sort((a, b) => a[0] - b[0] || a[1] - b[1])

    let cursor = base.x
    const end = base.x + base.w

    for (const [start, stop] of spans) {
      if (start > cursor) pieces.push({ x: cursor, y: top, w: start - cursor, h: bottom - top })
      cursor = Math.max(cursor, stop)
    }

    if (cursor < end) pieces.push({ x: cursor, y: top, w: end - cursor, h: bottom - top })
  }

  // Склеить по вертикали куски с одинаковыми X и шириной (полоски идут сверху вниз).
  const merged = []
  const byKey = new Map()

  for (const piece of pieces) {
    const key = Math.round(piece.x) + ':' + Math.round(piece.w)
    const prev = byKey.get(key)

    if (prev && Math.abs(prev.y + prev.h - piece.y) < 1) {
      prev.h += piece.h
      continue
    }

    const copy = { ...piece }
    byKey.set(key, copy)
    merged.push(copy)
  }

  return merged
    .map(piece => ({
      left: Math.round(piece.x),
      top: Math.round(piece.y),
      width: Math.round(piece.w),
      height: Math.round(piece.h)
    }))
    .filter(piece => piece.width >= DRAG_MIN_WIDTH && piece.height >= 1)
    .sort((a, b) => b.width * b.height - a.width * a.height)
    .slice(0, DRAG_MAX_SEGMENTS)
    .sort((a, b) => a.top - b.top || a.left - b.left)
}

/** Проверить модель шапки от гостя: только числа в разумных пределах. */
export function normalizeTopbarModel(data) {
  if (!data || typeof data !== 'object' || data.type !== TOPBAR_MESSAGE) return null
  if (!isBox(data.rect)) return null
  const w = Number(data.rect.w)
  const h = Number(data.rect.h)
  if (w < 40 || h < 8) return null
  const holes = []

  for (const hole of (Array.isArray(data.holes) ? data.holes : []).slice(0, DRAG_MAX_HOLES)) {
    if (!isBox(hole) || Number(hole.w) <= 0 || Number(hole.h) <= 0) continue
    holes.push({ x: Number(hole.x), y: Number(hole.y), w: Number(hole.w), h: Number(hole.h) })
  }

  return {
    rect: { x: Number(data.rect.x), y: Number(data.rect.y), w, h },
    holes
  }
}

/**
 * Пересчёт модели гостя в координаты области плагина.
 * @returns {Array<{left:number,top:number,width:number,height:number}>}
 */
export function topbarSegments(model, holderBox, guestBox, insetEnd) {
  if (!model || !holderBox || !guestBox) return []
  if (!holderBox.width || !guestBox.width) return []

  const dx = guestBox.left - holderBox.left
  const dy = guestBox.top - holderBox.top
  const right = Math.min(
    holderBox.left + holderBox.width,
    guestBox.left + guestBox.width - Math.max(0, Number(insetEnd) || 0)
  ) - holderBox.left
  const band = {
    x: dx + model.rect.x,
    y: dy + model.rect.y,
    w: model.rect.w,
    h: Math.min(model.rect.h, DRAG_MAX_BAND)
  }

  if (band.x < 0) {
    band.w += band.x
    band.x = 0
  }

  if (band.x + band.w > right) band.w = right - band.x
  if (band.w < DRAG_MIN_WIDTH) return []

  const holes = model.holes.map(hole => ({ x: dx + hole.x, y: dy + hole.y, w: hole.w, h: hole.h }))

  return dragSegments(band, holes)
}

/**
 * Ответ `<webview>` (`{has, model}`) → сообщение того же вида, что присылает
 * <iframe>. `null` — гость старой версии, модели нет вовсе: память не трогаем.
 * `{type, rect: null}` — функция есть, шапки сейчас нет: это сигнал забыть модель.
 */
export function guestTopbarMessage(value) {
  if (!value || !value.has) return null
  const model = value.model
  return { type: TOPBAR_MESSAGE, ...(model && typeof model === 'object' ? model : { rect: null }) }
}

/** Спросить у <webview> модель шапки (в <iframe> гость присылает её сам). */
function readGuestTopbar(view) {
  if (!view || typeof view.executeJavaScript !== 'function') return
  try {
    // `has` отличает «страница старой версии, функции нет» от «функция есть, но
    // шапки сейчас нет»: во втором случае модель надо забыть, иначе полоса
    // остаётся висеть над пустым местом.
    const result = view.executeJavaScript(
      '(() => (typeof window.__teamRoomTopbar === "function"'
      + ' ? { has: 1, model: window.__teamRoomTopbar() } : { has: 0 }))()'
    )
    if (result && typeof result.then === 'function') {
      result.then(value => {
        const message = guestTopbarMessage(value)
        if (message && typeof onGuestTopbar === 'function') onGuestTopbar(message)
      }).catch(() => {
        // страница ещё грузится или уже уехала
      })
    }
  } catch {
    // webview не готов
  }
}

/** Обработчик модели шапки: его подменяет страница (см. TeamRoomPage). */
let onGuestTopbar = null

/**
 * Радиус хозяина в px. Hermes пишет его в rem (--radius: 0.75rem), а
 * parseFloat('0.75rem') дал бы 0.75 → 1 px. calc()/var() не разбираем:
 * для них в списке RADIUS_TOKENS есть следующий токен.
 */
function radiusPx(rawValue) {
  const text = String(rawValue || '').trim().toLowerCase()
  if (!text || text.length > 40) return null
  const match = /^(\d{1,3}(?:\.\d+)?)\s*(px|rem|em)?$/.exec(text)
  if (!match) return null
  const num = parseFloat(match[1])
  if (!Number.isFinite(num)) return null
  const unit = match[2] || 'px'
  const px = unit === 'rem' || unit === 'em' ? num * 16 : num
  if (px <= 0 || px > 32) return null
  return Math.round(px)
}

function hostThemePayload(view) {
  const payload = { type: 'team-room:theme', version: 2, scheme: detectTheme(), tokens: {} }

  try {
    const root = document.documentElement
    const nodes = [root, document.body]

    try {
      const extra = document.querySelectorAll('[data-theme], .app, #root')
      for (let i = 0; i < extra.length && nodes.length < 6; i += 1) {
        nodes.push(extra[i])
      }
    } catch {
      // селектор не сработал — читаем с :root и body
    }

    const tokens = {}
    const fonts = {}
    let radius = null

    for (const node of nodes) {
      if (!node) continue
      const style = window.getComputedStyle(node)
      if (!style) continue

      for (const name of HOST_TOKENS) {
        if (tokens[name]) continue
        const value = String(style.getPropertyValue(name) || '').trim()
        if (value) tokens[name] = value
      }

      // Шрифты хозяина: первое непустое значение из списка имён токена.
      for (const [key, names] of Object.entries(FONT_TOKENS)) {
        if (fonts[key]) continue
        for (const name of names) {
          const value = String(style.getPropertyValue(name) || '').trim()
          if (value) { fonts[key] = value; break }
        }
      }

      if (radius === null) {
        for (const name of RADIUS_TOKENS) {
          const value = radiusPx(style.getPropertyValue(name))
          if (value !== null) {
            radius = value
            break
          }
        }
      }

      if (Object.keys(tokens).length >= HOST_TOKENS.length && radius !== null
        && fonts.sans && fonts.mono) break
    }

    payload.tokens = tokens
    if (radius !== null) payload.radius = radius
    if (Object.keys(fonts).length) payload.fonts = fonts
    const chrome = hostChromeInset(view)
    if (chrome) payload.chrome = chrome
  } catch (error) {
    warn('чтение токенов темы: ' + String((error && error.message) || error))
  }

  return payload
}

/** Отдать тему странице внутри <webview> (executeJavaScript → window.postMessage). */
function sendThemeToView(view) {
  if (!view || typeof view.executeJavaScript !== 'function') return

  try {
    const code = 'window.postMessage(' + JSON.stringify(hostThemePayload(view)) + ", '*');"
    const result = view.executeJavaScript(code)

    if (result && typeof result.catch === 'function') {
      result.catch(() => {
        // страница ещё грузится — отдадим по did-finish-load
      })
    }
  } catch (error) {
    warn('передача темы в webview: ' + String((error && error.message) || error))
  }
}

/** Отдать тему странице в <iframe> (у iframe есть contentWindow). */
function sendThemeToFrame(frame) {
  try {
    const target = frame && frame.contentWindow
    if (!target) return
    target.postMessage(hostThemePayload(frame), '*')
  } catch (error) {
    warn('передача темы в iframe: ' + String((error && error.message) || error))
  }
}

function openInBrowser(url) {
  try {
    const opener = host && host.os && host.os.openExternal

    if (typeof opener === 'function') {
      opener(url)
      return true
    }
  } catch (error) {
    warn('openExternal: ' + String((error && error.message) || error))
  }

  try {
    if (typeof window !== 'undefined' && typeof window.open === 'function') {
      window.open(url, '_blank', 'noopener')
      return true
    }
  } catch {
    // ниже — честный отказ
  }

  return false
}

// ── Оформление: только токены темы ──────────────────────────────────────────
const textPrimary = { color: 'var(--ui-text-secondary)' }
const textMuted = { color: 'var(--ui-text-tertiary)' }

const buttonStyle = {
  appearance: 'none',
  border: '1px solid var(--ui-stroke-secondary, var(--ui-stroke-quaternary))',
  background: 'transparent',
  color: 'var(--ui-text-secondary)',
  borderRadius: '0.5rem',
  cursor: 'pointer',
  font: 'inherit',
  fontSize: '0.8125rem',
  padding: '0.375rem 0.75rem'
}

const primaryButtonStyle = {
  ...buttonStyle,
  background: 'var(--ui-accent)',
  borderColor: 'var(--ui-accent)',
  color: 'var(--ui-bg-chrome, var(--ui-text-secondary))',
  fontWeight: 600
}

const overlayStyle = {
  alignItems: 'center',
  background: 'var(--ui-bg-chrome, transparent)',
  bottom: 0,
  display: 'flex',
  justifyContent: 'center',
  left: 0,
  padding: '1.5rem',
  position: 'absolute',
  right: 0,
  top: 0
}

const cardStyle = {
  display: 'flex',
  flexDirection: 'column',
  gap: '0.75rem',
  maxWidth: '30rem',
  textAlign: 'center'
}

// Плашка «сервер перезапускается»: страница остаётся живой, ничего не сносим.
const offlineStyle = {
  alignItems: 'center',
  background: 'var(--ui-bg-elevated, rgba(127,127,127,0.12))',
  borderBottom: '1px solid var(--ui-stroke-tertiary, rgba(127,127,127,0.25))',
  color: 'var(--ui-text-tertiary)',
  display: 'flex',
  fontSize: '0.75rem',
  justifyContent: 'center',
  left: 0,
  padding: '0.25rem 0.75rem',
  pointerEvents: 'none',
  position: 'absolute',
  right: 0,
  top: 0
}

// ── Полоса перетаскивания (Д93) ─────────────────────────────────────────────
/* Слой лежит поверх встроенной страницы, но мышь не ловит: pointer-events: none
   оставляет кнопки гостя живыми, а система всё равно видит области перетаскивания
   (так же сделана полоса окна в самом Hermes, overlay-view.tsx). */
function dragLayerStyle() {
  return {
    bottom: 0,
    left: 0,
    overflow: 'hidden',
    pointerEvents: 'none',
    position: 'absolute',
    right: 0,
    top: 0
  }
}

function dragRectStyle(rect) {
  const style = {
    height: (rect && rect.height ? rect.height : DRAG_SAFE_TOP) + 'px',
    left: ((rect && rect.left) || 0) + 'px',
    pointerEvents: 'none',
    position: 'absolute',
    top: ((rect && rect.top) || 0) + 'px',
    WebkitAppRegion: 'drag'
  }

  if (rect && rect.width != null) style.width = rect.width + 'px'
  else style.right = ((rect && rect.right) || 0) + 'px'

  return style
}

/**
 * Модель шапки из сообщения гостя, с памятью о прошлом.
 *
 * Годная модель — берём. Сообщение ТОГО ЖЕ типа, но без годной шапки (строка
 * уже, чем 80 px, экран без шапки) — модель забываем: иначе полоса оставалась
 * висеть над пустым местом, пока страница не пришлёт новую. Мусор чужого типа
 * (или `null` от <webview>, который ещё грузится) память не портит.
 *
 * @param {object|null} previous
 * @param {unknown} value
 * @returns {object|null}
 */
export function applyTopbarMessage(previous, value) {
  const model = normalizeTopbarModel(value)
  if (model) return model
  if (value && typeof value === 'object' && value.type === TOPBAR_MESSAGE) return null
  return previous
}

/**
 * Сообщение пришло от встроенной страницы, а не от чужого окна?
 *
 * Слоем перетаскивания управляет сообщение, поэтому слушать «кто угодно» нельзя:
 * постороннее окно могло бы растянуть полосу на всю шапку. У <webview> своего
 * contentWindow нет (свой процесс) — там путь другой (executeJavaScript), и
 * сообщения мы не ждём вовсе.
 */
export function isGuestMessage(event, node) {
  if (!event) return false
  const owner = node && node.contentWindow
  if (!owner) return true
  if (!event.source) return true
  return event.source === owner
}

/**
 * Прямоугольники слоя: что рисовать. Пока модели шапки нет (страница старой
 * версии), остаётся кромка DRAG_SAFE_TOP по верхнему краю. Когда модель есть,
 * но свободных мест не осталось (шапка целиком из кнопок), кромку НЕ рисуем:
 * она легла бы поверх кнопок шапки — ровно то, чего слой не должен делать.
 *
 * @param {{end?:number, rects?:Array, model?:boolean}} drag
 * @returns {Array<{left:number, top:number, width?:number, right?:number, height:number}>}
 */
export function dragRects(drag) {
  const rects = drag && Array.isArray(drag.rects) ? drag.rects.filter(Boolean) : []
  if (rects.length) return rects
  if (drag && drag.model) return []
  const end = Math.max(0, Number(drag && drag.end) || 0)
  return [{ left: 0, top: 0, right: end, height: DRAG_SAFE_TOP }]
}

/** Слой с прямоугольниками-перетаскивателями внутри страницы плагина. */
function dragLayer(drag) {
  const rects = dragRects(drag)

  return jsx('div', {
    'aria-hidden': 'true',
    'data-team-room-drag': '',
    style: dragLayerStyle(),
    children: rects.map((rect, index) =>
      jsx('div', {
        'aria-hidden': 'true',
        'data-team-room-drag-rect': '',
        // Дубль инлайнового стиля: React ставит WebkitAppRegion через свойство
        // стиля, а здесь — тем же setProperty, что и у хозяина.
        ref: node => {
          try {
            if (node && node.style && typeof node.style.setProperty === 'function') {
              node.style.setProperty('-webkit-app-region', 'drag')
            }
          } catch {
            // узел уже уехал
          }
        },
        key: 'drag-' + index,
        style: dragRectStyle(rect)
      })
    )
  })
}

// ── Страница ────────────────────────────────────────────────────────────────
function TeamRoomPage() {
  const { useState, useRef, useEffect, useCallback } = React
  const [mode, setMode] = useState('webview') // 'webview' | 'iframe'
  // 'offline' — страница уже была загружена и жива, но сервер сейчас недоступен.
  const [status, setStatus] = useState('loading') // 'loading' | 'ready' | 'offline' | 'failed'
  const [detail, setDetail] = useState('')
  const [tick, setTick] = useState(0)
  const holder = useRef(null)
  const guest = useRef(null)
  // Модель шапки от гостя и посчитанная полоса перетаскивания (Д93).
  const topbarModel = useRef(null)
  const [drag, setDrag] = useState({ end: 0, rects: [] })

  const retry = useCallback(() => {
    setDetail('')
    setStatus('loading')
    setTick(value => value + 1)
  }, [])

  useEffect(() => {
    const box = holder.current

    if (!box || !jsx) {
      return undefined
    }

    let disposed = false
    let watchdog = null
    let pushGuest = null
    // Страница хоть раз загрузилась в этом webview: её больше не сносим.
    let loaded = false
    const src = frameUrl()

    const clear = () => {
      try {
        box.replaceChildren()
      } catch {
        while (box.firstChild) {
          box.removeChild(box.firstChild)
        }
      }
    }

    const onReady = () => {
      if (disposed) {
        return
      }

      loaded = true
      setStatus('ready')
      setDetail('')

      // Тема хозяина — после загрузки страницы: её модули к этому моменту поднялись.
      setTimeout(() => {
        if (disposed || !pushGuest) {
          return
        }

        try {
          pushGuest()
        } catch {
          // страница уже могла уехать — не беда
        }

        // Д93: у <webview> модель шапки спрашиваем сами — postMessage между процессами не ходит.
        try {
          if (guest.current && guest.current.kind === 'webview') readGuestTopbar(guest.current.node)
        } catch {
          // страница уже уехала
        }
      }, 250)
    }

    const onFailed = (errorCode, errorDescription) => {
      if (disposed) {
        return
      }

      // -3 = ERR_ABORTED (обычное дело при быстром повторном переходе)
      if (errorCode === -3) {
        return
      }

      // B-16: кратковременная недоступность сервера (перезапуск ~10 с) НЕ должна
      // разрушать уже загруженную страницу: не пересоздаём её и не сбрасываем
      // маршрут — страница сама переподключится к API. Только тонкая плашка.
      if (loaded) {
        setStatus('offline')
        setDetail(String(errorDescription || errorCode || ''))
        return
      }

      setStatus('failed')
      setDetail(String(errorDescription || errorCode || ''))
    }

    clear()

    const armWatchdog = () => {
      watchdog = setTimeout(() => {
        if (!disposed) {
          setStatus(current => (current === 'loading' ? 'failed' : current))
        }
      }, WATCHDOG_MS)
    }

    if (mode === 'webview') {
      let view = null

      try {
        view = document.createElement('webview')
      } catch (error) {
        warn('webview недоступен: ' + String((error && error.message) || error))
        view = null
      }

      if (!view) {
        setMode('iframe')
        return undefined
      }

      // НИКАКОГО partition: гостю нужен defaultSession — на нём приложение уже
      // выдало права на микрофон (electron/media-capture-permission.ts).
      view.setAttribute('src', src)
      view.setAttribute('webpreferences', 'contextIsolation=yes,nodeIntegration=no')

      try {
        view.setAttribute('allow', 'microphone; clipboard-write')
      } catch {
        // старые сборки не знают этот атрибут — не беда
      }

      view.style.cssText = 'flex:1 1 auto;width:100%;height:100%;border:0;display:flex'

      const handleFail = event => {
        const data = event || {}
        // did-fail-load приходит и по подкадрам — смотрим только главный
        if (data.isMainFrame === false) {
          return
        }

        onFailed(data.errorCode, data.errorDescription)
      }

      const handleCrash = () => {
        // Окно гостя умерло — пересоздадим (маршрут уже запомнен событиями
        // навигации, поэтому откроется то же место).
        if (disposed) {
          return
        }
        setStatus('failed')
        setDetail('окно модуля закрылось')
      }

      // B-16: адрес гостя — источник правды о маршруте. Ставим его же в
      // lastHash, чтобы пересоздание открыло то же место.
      const handleNavigate = event => {
        const data = event || {}
        if (data.isMainFrame === false) {
          return
        }
        rememberRoute(data.url || (typeof view.getURL === 'function' ? view.getURL() : ''))
        readGuestHash(view)
        setStatus(current => (current === 'offline' ? 'ready' : current))
      }

      try {
        view.addEventListener('did-fail-load', handleFail)
        view.addEventListener('did-finish-load', onReady)
        view.addEventListener('crashed', handleCrash)
        view.addEventListener('render-process-gone', handleCrash)
        view.addEventListener('did-navigate', handleNavigate)
        view.addEventListener('did-navigate-in-page', handleNavigate)
        view.addEventListener('dom-ready', () => readGuestHash(view))
      } catch (error) {
        warn('события webview: ' + String((error && error.message) || error))
      }

      box.appendChild(view)
      guest.current = { kind: 'webview', node: view }
      pushGuest = () => sendThemeToView(view)

      // Тег <webview> существует, только если приложение его разрешило.
      // Проверяем сам факт: у настоящего webview есть getWebContentsId.
      const usable = typeof view.getWebContentsId === 'function'
      armWatchdog()

      if (!usable) {
        warn('тег <webview> не активен — перехожу на <iframe>')
        setMode('iframe')
        return undefined
      }

      return () => {
        disposed = true
        clearTimeout(watchdog)
        try {
          view.removeEventListener('did-fail-load', handleFail)
          view.removeEventListener('did-finish-load', onReady)
          view.removeEventListener('crashed', handleCrash)
          view.removeEventListener('render-process-gone', handleCrash)
          view.removeEventListener('did-navigate', handleNavigate)
          view.removeEventListener('did-navigate-in-page', handleNavigate)
        } catch {
          // элемент уже мог уехать
        }

        try {
          view.remove()
        } catch {
          clear()
        }
      }
    }

    // Запасной путь: <iframe>. Сервер отдаёт X-Frame-Options: SAMEORIGIN,
    // поэтому этот путь может быть заблокирован самим сервером — тогда
    // остаётся кнопка «Открыть в браузере».
    let frame = null

    try {
      frame = document.createElement('iframe')
    } catch {
      frame = null
    }

    if (!frame) {
      setStatus('failed')
      return undefined
    }

    frame.setAttribute('allow', 'microphone; clipboard-write; autoplay')
    frame.setAttribute('src', src)
    frame.style.cssText = 'flex:1 1 auto;width:100%;height:100%;border:0;display:block'

    frame.addEventListener('load', onReady)
    frame.addEventListener('error', () => onFailed(0, ''))
    box.appendChild(frame)
    guest.current = { kind: 'iframe', node: frame }
    pushGuest = () => sendThemeToFrame(frame)
    armWatchdog()

    return () => {
      disposed = true
      clearTimeout(watchdog)
      try {
        frame.removeEventListener('load', onReady)
      } catch {
        // ничего
      }

      clear()
    }
  }, [mode, tick])

  // Тема хозяина: отдаём странице при старте и при каждой смене темы приложения.
  // Следим за атрибутами корня/тела и системной схемой — Hermes меняет их сам,
  // когда пользователь переключает тему или правит оформление в настройках.
  useEffect(() => {
    const push = () => {
      const current = guest.current
      if (!current || !current.node) {
        return
      }

      if (current.kind === 'webview') {
        sendThemeToView(current.node)
      } else {
        sendThemeToFrame(current.node)
      }
    }

    // Странице нужно время сменить режим загрузки — первый заход дублируем.
    const first = setTimeout(push, 1200)
    let pending = null
    const schedule = () => {
      if (pending) {
        clearTimeout(pending)
      }

      pending = setTimeout(push, 150)
    }

    let observer = null

    try {
      if (typeof MutationObserver === 'function') {
        observer = new MutationObserver(schedule)
        const filter = ['data-theme', 'data-color-scheme', 'data-appearance', 'class', 'style']
        observer.observe(document.documentElement, { attributes: true, attributeFilter: filter })

        if (document.body) {
          observer.observe(document.body, { attributes: true, attributeFilter: filter })
        }
      }
    } catch (error) {
      warn('наблюдение за темой: ' + String((error && error.message) || error))
    }

    let media = null

    try {
      media = window.matchMedia('(prefers-color-scheme: dark)')
      if (media && typeof media.addEventListener === 'function') {
        media.addEventListener('change', schedule)
      }
    } catch {
      // нет matchMedia — тема придёт по следующей загрузке страницы
    }

    // Безопасный запрос страницы: «дай тему» — отвечаем только своим гостем.
    // Заодно принимаем сообщение о маршруте (B-16): так его присылает страница
    // в <iframe>; в <webview> адрес читается событиями навигации.
    const onRequest = (event) => {
      const data = event && event.data
      if (data && data.type === 'team-room:theme:request') {
        push()
      }
      if (routeFromMessage(data) && guest.current) {
        setStatus(current => (current === 'offline' ? 'ready' : current))
      }
    }

    try {
      window.addEventListener('message', onRequest)
    } catch {
      // окно хозяина закрыто
    }

    // Размер окна Hermes меняется (развернуть/свернуть/потянуть край) — кнопки окна и область
    // комнаты сдвигаются, отступ под них пересчитываем. Плюс повторы на старте: блок кнопок
    // хозяина может появиться позже самой страницы.
    const onResize = () => schedule()
    const retries = [2500, 5000].map(ms => setTimeout(push, ms))

    try {
      window.addEventListener('resize', onResize)
    } catch {
      // окно хозяина закрыто
    }

    return () => {
      clearTimeout(first)
      retries.forEach(clearTimeout)
      try {
        window.removeEventListener('resize', onResize)
      } catch {
        // ничего
      }
      if (pending) {
        clearTimeout(pending)
      }

      try {
        if (observer) {
          observer.disconnect()
        }
      } catch {
        // уже отключён
      }

      try {
        if (media && typeof media.removeEventListener === 'function') {
          media.removeEventListener('change', schedule)
        }
      } catch {
        // ничего
      }

      try {
        window.removeEventListener('message', onRequest)
      } catch {
        // ничего
      }
    }
  }, [mode, tick])

  // ── Д93: полоса перетаскивания окна ───────────────────────────────────────
  /* Внутри <webview>/<iframe> app-region окно хозяина не двигает, поэтому полосу
     рисуем здесь, в DOM хозяина. Гость присылает шапку и кнопки, мы оставляем
     только пустые места. Пока модели нет — узкая кромка в 4 px по верху области:
     это верхний отступ строки шапки комнаты (кнопок там нет). */
  useEffect(() => {
    const box = holder.current

    if (!box) {
      return undefined
    }

    let disposed = false
    let pending = null
    let key = ''
    // Гость пересоздан (перезагрузка страницы, смена режима): старая модель
    // шапки не годится — координаты и кнопки у новой страницы другие.
    topbarModel.current = null

    const measure = () => {
      if (disposed) {
        return
      }

      const node = guest.current && guest.current.node

      if (!node) {
        return
      }

      if (typeof box.getBoundingClientRect !== 'function' || typeof node.getBoundingClientRect !== 'function') {
        return
      }

      const holderBox = box.getBoundingClientRect()
      const guestBox = node.getBoundingClientRect()

      if (!holderBox || !holderBox.width || !guestBox || !guestBox.width) {
        return
      }

      const chrome = hostChromeInset(node) || { end: 0, top: 0 }
      const end = Math.max(0, Number(chrome.end) || 0)
      const model = topbarModel.current
      const rects = model ? topbarSegments(model, holderBox, guestBox, end) : []
      const next = end + '|' + (model ? '1' : '0') + '|'
        + rects.map(rect => rect.left + ',' + rect.top + ',' + rect.width + ',' + rect.height).join(';')

      if (next === key) {
        return
      }

      key = next
      setDrag({ end, rects, model: Boolean(model) })
    }

    const schedule = () => {
      if (pending) {
        clearTimeout(pending)
      }

      pending = setTimeout(() => {
        pending = null
        measure()
      }, 120)
    }

    const adopt = value => {
      const next = applyTopbarMessage(topbarModel.current, value)

      if (next === topbarModel.current) {
        return false
      }

      topbarModel.current = next
      schedule()
      return true
    }

    // <iframe>: гость присылает шапку сам — но только СВОЙ гость, не любое окно.
    const onMessage = event => {
      const node = guest.current && guest.current.node
      if (!isGuestMessage(event, node)) {
        return
      }
      adopt(event && event.data)
    }

    // <webview>: спрашиваем сами — postMessage между процессами не ходит.
    const pull = () => {
      const current = guest.current

      if (current && current.kind === 'webview') {
        readGuestTopbar(current.node)
      }
    }

    onGuestTopbar = adopt
    schedule()

    try {
      window.addEventListener('message', onMessage)
      window.addEventListener('resize', schedule)
    } catch {
      // окно хозяина закрыто
    }

    // Шапка собирается после первых данных: спрашиваем ещё несколько раз.
    const timers = [120, 700, 1800, 3600].map(ms =>
      setTimeout(() => {
        pull()
        schedule()
      }, ms)
    )

    return () => {
      disposed = true
      timers.forEach(clearTimeout)

      if (pending) {
        clearTimeout(pending)
      }

      if (onGuestTopbar === adopt) {
        onGuestTopbar = null
      }

      try {
        window.removeEventListener('message', onMessage)
        window.removeEventListener('resize', schedule)
      } catch {
        // ничего
      }
    }
  }, [mode, tick])

  // Автоповтор, пока сервер ещё не поднялся: раз в 5 секунд.
  useEffect(() => {
    if (status !== 'failed') {
      return undefined
    }

    const timer = setTimeout(retry, RETRY_MS)

    return () => clearTimeout(timer)
  }, [status, tick, retry])

  const failed = status === 'failed'

  return jsxs('div', {
    style: {
      display: 'flex',
      flexDirection: 'column',
      height: '100%',
      minHeight: 0,
      position: 'relative',
      width: '100%'
    },
    children: [
      jsx('div', {
        ref: holder,
        style: { display: 'flex', flex: '1 1 auto', minHeight: 0, width: '100%' }
      }),
      dragLayer(drag),
      status === 'offline'
        ? jsx('div', {
            style: offlineStyle,
            role: 'status',
            children: 'Сервер перезапускается: страница останется открытой, данные подтянутся сами.'
          })
        : null,
      failed
        ? jsx('div', {
            style: overlayStyle,
            children: jsxs('div', {
              style: cardStyle,
              children: [
                jsx('div', {
                  style: { ...textPrimary, fontSize: '1rem', fontWeight: 600 },
                  children: 'Командные комнаты ещё запускаются'
                }),
                jsx('div', {
                  style: { ...textMuted, fontSize: '0.875rem', lineHeight: 1.5 },
                  children: 'Обычно это занимает до двух минут после входа в Windows. Как только всё будет готово, страница откроется сама.'
                }),
                detail
                  ? jsx('div', {
                      style: { ...textMuted, fontSize: '0.75rem' },
                      children: 'Подробность: ' + detail
                    })
                  : null,
                jsxs('div', {
                  style: { display: 'flex', gap: '0.5rem', justifyContent: 'center', marginTop: '0.25rem' },
                  children: [
                    jsx('button', {
                      type: 'button',
                      style: primaryButtonStyle,
                      onClick: retry,
                      children: 'Повторить'
                    }),
                    jsx('button', {
                      type: 'button',
                      style: buttonStyle,
                      onClick: () => openInBrowser(frameUrl()),
                      children: 'Открыть в браузере'
                    })
                  ]
                })
              ]
            })
          })
        : null
    ]
  })
}

// ── Регистрация ─────────────────────────────────────────────────────────────
function register(ctx) {
  const register = (contribution, label) => {
    try {
      const disposer = ctx && typeof ctx.register === 'function' ? ctx.register(contribution) : null

      if (!disposer) {
        warn('не удалось зарегистрировать: ' + label)
      }

      return disposer
    } catch (error) {
      warn('ошибка регистрации ' + label + ': ' + String((error && error.message) || error))
      return null
    }
  }

  // Страница на всю область
  register(
    {
      id: 'page',
      area: ROUTES_AREA,
      title: NAME,
      data: { path: '/team-room' },
      render: () => (jsx ? jsx(TeamRoomPage, {}) : null)
    },
    'страница /team-room'
  )

  // Строка в левом меню — сразу под «Канбаном» (у него order 50)
  register(
    {
      id: 'nav',
      area: SIDEBAR_NAV_AREA,
      order: 55,
      data: { codicon: 'organization', label: NAME, path: '/team-room' }
    },
    'строка меню'
  )

  // Команда в палитре: Ctrl+K → «Командные комнаты»
  register(
    {
      id: 'open',
      area: PALETTE_AREA,
      data: {
        id: 'team-room.open',
        label: NAME,
        keywords: ['командные', 'комнаты', 'команда', 'team', 'room', 'rooms', '8777'],
        run: () => {
          try {
            if (host && typeof host.navigate === 'function') {
              host.navigate('/team-room')
            }
          } catch (error) {
            warn('navigate: ' + String((error && error.message) || error))
          }
        }
      }
    },
    'команда палитры'
  )
}

export default {
  id: ID,
  name: NAME,
  description:
    'Комнатная страница сервера «Комната команды» (127.0.0.1:8777) прямо в приложении: строка в левом меню, страница на всю область и команда в палитре.',
  register(ctx) {
    try {
      register(ctx)
      warn('плагин v' + PLUGIN_VERSION + ' загружен')
    } catch (error) {
      warn('register() упал целиком: ' + String((error && error.message) || error))
    }
  }
}
