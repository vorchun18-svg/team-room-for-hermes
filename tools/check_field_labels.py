#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Сквозная проверка полей ввода: у каждого видимого поля есть подпись.

Волна 36, пакет P1 (Д87, Д89; правило «окон ради окна»).

Что проверяется на каждом маршруте в Chromium
---------------------------------------------
1. **Подпись у каждого видимого поля.** Поле (`input`, `textarea`, `select`,
   `contenteditable`) считается подписанным, если у него есть одно из:
   `aria-label`, `aria-labelledby` (текст цели), связанный `<label for>`,
   родительский `<label>`, `placeholder` (не короче 3 знаков), `data-field-hint`
   или видимая подпись/подсказка рядом (`.field__label`, `.field__hint`,
   `.mic-field__hint`, `.small.muted`, текст перед полем).
2. **Нет пустой рамки микрофона.** Видимая обёртка `.mic-field` вокруг скрытого
   или нулевого по размеру поля — нарушение (Д87: «окно без подписи» справа от
   названия задачи).
3. **Старые адреса с inbox.** `#/room/<id>/inbox` ведёт на экран комнаты, а не
   на «Такой страницы нет».
4. **Правка названия.** Карандаш открывает поле с подписью «Новое название
   задачи», у поля есть рамка микрофона; «Отмена» прячет поле и рамку.

Маршруты: главная, «Сегодня», поиск, настройки, все вкладки каждой комнаты и
страницы всех задач комнаты. Только чтение: ничего не нажимает, кроме карандаша
названия (и сразу «Отмена»).

Запуск (на копии данных, свой порт):
    python tools/check_field_labels.py --base http://127.0.0.1:9401
    python tools/check_field_labels.py --base http://127.0.0.1:9401 --room cafe --json out.json
    python tools/check_field_labels.py --selftest

Код возврата: 0 — нарушений нет, 1 — есть, 2 — не смог прочитать сервер/браузер.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
from pathlib import Path

#: Волна 36: соседний модуль ищется от папки ЭТОГО файла — так инструмент
#: работает и при запуске `python tools/…`, и при импорте как `tools.…`.
sys.path.insert(0, str(Path(__file__).resolve().parent))

try:  # Д86: локальные адреса — без системного прокси
    from local_http import urlopen
except ImportError:  # импорт как tools.<имя>
    from tools.local_http import urlopen

#: Вкладки комнаты — те же id, что в web/js/router.js TABS.
ROOM_TABS = ("tasks", "team", "roadmap", "backlog", "delos", "reports",
             "journal", "duties", "recipes", "archive")

#: Дополнительные экраны вне комнаты.
GLOBAL_ROUTES = (
    ("#/", "главная"),
    ("#/today", "сегодня"),
    ("#/search?q=%D0%BA%D0%BE%D1%84%D0%B5", "поиск"),
    ("#/settings", "настройки"),
    ("#/settings/diagnostics", "проверка системы"),
    ("#/settings/storage", "хранилище"),
)

#: Сколько ждём отрисовку вида, секунды.
READY_TIMEOUT = 18.0
#: Сколько ждём после готовности (опрос данных, шрифты).
SETTLE_MS = 350

#: JS: собрать видимые поля и проверить подписи и рамки микрофона.
AUDIT_JS = r"""
(() => {
  const TRIM = (s) => String(s === null || s === undefined ? '' : s).replace(/\s+/g, ' ').trim();
  const short = (s, n) => { const t = TRIM(s); return t.length > n ? t.slice(0, n - 1) + '…' : t; };

  function visible(el) {
    if (!el || !el.isConnected) return false;
    if (el.closest('[hidden], .hidden')) return false;
    const cs = getComputedStyle(el);
    if (!cs || cs.display === 'none' || cs.visibility === 'hidden' || cs.visibility === 'collapse') return false;
    if (Number(cs.opacity) === 0) return false;
    const r = el.getBoundingClientRect();
    return Number(r.width) >= 2 && Number(r.height) >= 2;
  }

  function textOf(node) {
    if (!node) return '';
    return TRIM(node.innerText || node.textContent || '');
  }

  function labelOf(el) {
    const aria = TRIM(el.getAttribute('aria-label'));
    if (aria.length >= 2) return { text: aria, source: 'aria-label' };
    const byId = TRIM(el.getAttribute('aria-labelledby'));
    if (byId) {
      const texts = byId.split(/\s+/).map((id) => textOf(document.getElementById(id))).filter(Boolean);
      if (texts.length) return { text: texts.join(' '), source: 'aria-labelledby' };
    }
    try {
      if (el.labels && el.labels.length) {
        const texts = Array.from(el.labels).map(textOf).filter(Boolean);
        if (texts.length) return { text: texts.join(' '), source: 'label' };
      }
    } catch (e) { /* нет labels */ }
    const box = el.closest('label');
    if (box) {
      const t = textOf(box);
      if (t) return { text: t, source: 'label-around' };
    }
    const ph = TRIM(el.getAttribute('placeholder'));
    if (ph.length >= 3) return { text: ph, source: 'placeholder' };
    const fh = TRIM(el.getAttribute('data-field-hint'));
    if (fh.length >= 3) return { text: fh, source: 'data-field-hint' };
    const near = el.closest('.field, .mic-field, .form-row, .req-reply__form, .cmp-field, .tm-panel, .decdlg');
    if (near) {
      const nodes = near.querySelectorAll('.field__label, .field__hint, .mic-field__hint, .hint, .small.muted');
      for (const n of nodes) {
        const t = textOf(n);
        if (t.length >= 3) return { text: t, source: 'nearby' };
      }
    }
    let prev = el.previousElementSibling;
    let guard = 0;
    while (prev && guard < 3) {
      if (/^(LABEL|SPAN|P|DIV|B|STRONG)$/.test(prev.tagName)) {
        const t = textOf(prev);
        if (t.length >= 3 && t.length <= 240) return { text: t, source: 'before' };
      }
      prev = prev.previousElementSibling;
      guard += 1;
    }
    const title = TRIM(el.getAttribute('title'));
    if (title.length >= 3) return { text: title, source: 'title' };
    return null;
  }

  const selector = 'input, textarea, select, [contenteditable="true"]';
  const badTypes = new Set(['hidden', 'submit', 'button', 'reset', 'image']);
  const fields = [];
  for (const el of Array.from(document.querySelectorAll(selector))) {
    if (!visible(el)) continue;
    if (String(el.tagName).toLowerCase() === 'input') {
      const type = String(el.getAttribute('type') || 'text').toLowerCase();
      if (badTypes.has(type)) continue;
    }
    const label = labelOf(el);
    const r = el.getBoundingClientRect();
    fields.push({
      tag: String(el.tagName).toLowerCase(),
      type: String(el.getAttribute('type') || ''),
      id: String(el.id || ''),
      name: String(el.getAttribute('name') || ''),
      cls: short(el.getAttribute('class'), 120),
      placeholder: short(el.getAttribute('placeholder'), 120),
      label: label ? short(label.text, 160) : '',
      source: label ? label.source : '',
      w: Math.round(Number(r.width) || 0),
      h: Math.round(Number(r.height) || 0),
    });
  }

  const orphanMic = [];
  for (const wrap of Array.from(document.querySelectorAll('.mic-field'))) {
    if (!visible(wrap)) continue;
    const field = wrap.querySelector('input, textarea');
    if (field && visible(field)) continue;
    const r = wrap.getBoundingClientRect();
    orphanMic.push({
      cls: short(wrap.getAttribute('class'), 120),
      w: Math.round(Number(r.width) || 0),
      h: Math.round(Number(r.height) || 0),
      fieldHidden: !field || field.hidden === true || field.hasAttribute('hidden'),
    });
  }

  const bodyText = String(document.body ? document.body.innerText : '');
  const pageHscroll = Number(document.documentElement.scrollWidth) - Number(window.innerWidth);
  return {
    hash: String(location.hash || ''),
    view: String((document.documentElement && document.documentElement.dataset.view) || ''),
    fields,
    orphanMic,
    pageHscroll,
    notfound: bodyText.indexOf('Такой страницы нет') >= 0,
    loading: !!document.querySelector('.boot-start, .skeleton--title'),
  };
})()
"""

#: JS: проверка «ровно одно поле сообщения» и микрофон у него.
MESSAGE_AUDIT_JS = r"""
(() => {
  const visible = (el) => {
    if (!el || !el.isConnected) return false;
    const cs = getComputedStyle(el);
    if (!cs || cs.display === 'none' || cs.visibility === 'hidden') return false;
    const r = el.getBoundingClientRect();
    return Number(r.width) >= 2 && Number(r.height) >= 2;
  };
  const bar = document.querySelector('[data-reply-bar]');
  const main = bar ? Array.from(bar.querySelectorAll('textarea')).filter(visible) : [];
  const extra = Array.from(document.querySelectorAll('.task-spec textarea, .svod-disc textarea'))
    .filter(visible);
  const mic = bar ? bar.querySelector('.mic-btn, [data-mic-btn]') : null;
  return {
    archived: !!document.querySelector('.req--archived'),
    hasBar: !!bar,
    main: main.length,
    extra: extra.length,
    mic: !!mic && visible(mic),
    label: main.length ? String(main[0].getAttribute('aria-label') || '') : '',
  };
})()
"""


def message_problems(result: dict, route: dict) -> list[dict]:
    """На странице задачи — ровно одно поле «Сообщение по задаче» и микрофон у него."""
    r = route or {}
    out: list[dict] = []
    if not isinstance(result, dict):
        return out
    if result.get("archived"):
        return out                    # у архивной задачи поля нет по замыслу
    if not result.get("hasBar"):
        out.append({"kind": "message-field", "route": r.get("hash", ""),
                    "page": r.get("title", ""),
                    "why": "на странице задачи нет поля «Сообщение по задаче»"})
        return out
    if int(result.get("main") or 0) != 1:
        out.append({"kind": "message-field", "route": r.get("hash", ""),
                    "page": r.get("title", ""),
                    "why": "полей сообщения не одно, а %s" % result.get("main")})
    if int(result.get("extra") or 0) > 0:
        out.append({"kind": "message-field", "route": r.get("hash", ""),
                    "page": r.get("title", ""),
                    "why": "у ТЗ или свода снова своё поле ввода (%s) — должно быть одно" % result.get("extra")})
    if not result.get("mic"):
        out.append({"kind": "message-field", "route": r.get("hash", ""),
                    "page": r.get("title", ""),
                    "why": "у единственного поля сообщения нет видимого микрофона"})
    return out

TITLE_CHECK_JS = r"""
(() => {
  const visible = (el) => {
    if (!el || !el.isConnected) return false;
    const cs = getComputedStyle(el);
    if (!cs || cs.display === 'none' || cs.visibility === 'hidden') return false;
    const r = el.getBoundingClientRect();
    return Number(r.width) >= 2 && Number(r.height) >= 2;
  };
  const btn = document.querySelector('.req__titlebtn');
  if (!btn) return { skipped: 'нет карандаша названия' };
  btn.click();
  const input = document.querySelector('#req-title-input');
  const wrap = input ? input.closest('.mic-field') : null;
  const label = document.querySelector('.req__titlelabel');
  const mic = wrap ? wrap.querySelector('.mic-btn, [data-mic-btn]') : null;
  const opened = {
    inputVisible: visible(input),
    wrapVisible: visible(wrap),
    labelVisible: visible(label),
    labelText: String(label ? label.textContent : '').trim(),
    mic: !!mic,
  };
  const cancel = document.querySelector('.req__titlecancel');
  if (cancel) cancel.click();
  const closed = {
    inputVisible: visible(document.querySelector('#req-title-input')),
    wrapVisible: visible(document.querySelector('#req-title-input')
      ? document.querySelector('#req-title-input').closest('.mic-field') : null),
  };
  return { opened, closed };
})()
"""


def _get(base: str, path: str, timeout: float = 20.0) -> dict:
    url = base.rstrip("/") + path
    with urlopen(url, timeout=timeout) as response:   # noqa: S310 - локальный сервер
        payload = json.loads(response.read().decode("utf-8", "replace") or "{}")
    return payload if isinstance(payload, dict) else {}


def build_routes(rooms: list, requests_by_room: dict | None = None,
                 global_routes=GLOBAL_ROUTES, room_tabs=ROOM_TABS) -> list[dict]:
    """Список маршрутов для обхода: без дублей, с человеческой подписью.

    Чистая функция: её проверяет тест без браузера.
    """
    out: list[dict] = []
    seen: set[str] = set()

    def add(hash_value: str, title: str, kind: str, room: str = "") -> None:
        h = str(hash_value or "")
        if not h or h in seen:
            return
        seen.add(h)
        out.append({"hash": h, "title": str(title or ""), "kind": kind, "room": str(room or "")})

    for hash_value, title in global_routes:
        add(hash_value, title, "global")
    for row in rooms or []:
        if not isinstance(row, dict) or not row.get("id"):
            continue
        room_id = str(row["id"])
        room_title = str(row.get("title") or room_id)
        for tab in room_tabs:
            add("#/room/%s/%s" % (urllib.parse.quote(room_id, safe=""), tab),
                "%s · %s" % (room_title, tab), "tab", room_id)
        items = (requests_by_room or {}).get(room_id) or []
        for item in items:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            rid = str(item["id"])
            add("#/room/%s/request/%s" % (urllib.parse.quote(room_id, safe=""),
                                          urllib.parse.quote(rid, safe="")),
                "%s · задача %s" % (room_title, rid), "request", room_id)
    return out


def collect(base: str, room: str = "", limit_requests: int = 80,
            timeout: float = 20.0) -> tuple[list, dict]:
    """Прочитать комнаты и задачи с живого сервера (только чтение)."""
    rooms = _get(base, "/api/rooms", timeout).get("rooms") or []
    rooms = [r for r in rooms if isinstance(r, dict) and r.get("id")]
    if room:
        rooms = [r for r in rooms if str(r.get("id")) == room]
    requests_by_room: dict[str, list] = {}
    for row in rooms:
        room_id = str(row["id"])
        try:
            payload = _get(base, "/api/rooms/%s/requests?limit=%d"
                           % (urllib.parse.quote(room_id, safe=""), max(1, int(limit_requests))),
                           timeout)
            requests_by_room[room_id] = list(payload.get("items") or [])
        except (urllib.error.URLError, OSError, ValueError):
            requests_by_room[room_id] = []
    return rooms, requests_by_room


def _eval(browser, expression: str, await_promise: bool = False,
          timeout: float = 25.0, tries: int = 2):
    last = None
    for _ in range(max(1, int(tries))):
        try:
            return browser.cdp.eval_js(expression, await_promise=await_promise, timeout=timeout)
        except Exception as exc:  # noqa: BLE001 — контекст гибнет при навигации
            last = exc
            time.sleep(0.35)
    raise last


READY_JS = r"""
new Promise((resolve) => {
  const started = Date.now();
  const tick = () => {
    const view = document.querySelector('#view');
    const boot = document.querySelector('.boot-start');
    const skel = document.querySelector('#view .skeleton, #view .skeleton--title');
    if (view && view.children.length && !boot && !skel) return resolve(true);
    if (Date.now() - started > %d) return resolve(false);
    setTimeout(tick, 120);
  };
  tick();
})
""" % int(READY_TIMEOUT * 1000)

#: Страница задачи: ждём единственное поле сообщения (оно монтируется после
#: первой отрисовки) или понятную плашку архива.
REQUEST_READY_JS = r"""
new Promise((resolve) => {
  const started = Date.now();
  const tick = () => {
    if (document.querySelector('[data-reply-bar]') || document.querySelector('.req--archived')) {
      return resolve(true);
    }
    if (Date.now() - started > 20000) return resolve(false);
    setTimeout(tick, 120);
  };
  tick();
})
"""


def audit_rows(rows: list, route: dict) -> list[dict]:
    """Нарушения одного снимка страницы: чистые данные → список проблем.

    Отдельная функция, чтобы проверять саму проверку без браузера.
    """
    problems: list[dict] = []
    r = route or {}
    for field in rows or []:
        if not isinstance(field, dict):
            continue
        if str(field.get("label") or "").strip():
            continue
        problems.append({
            "kind": "field-label",
            "route": r.get("hash", ""),
            "page": r.get("title", ""),
            "why": "у видимого поля нет подписи: непонятно, зачем оно и куда уйдёт текст",
            "field": {k: field.get(k) for k in ("tag", "type", "id", "name", "cls",
                                                "placeholder", "w", "h")},
        })
    return problems


def orphan_rows(rows: list, route: dict) -> list[dict]:
    """Видимые рамки микрофона вокруг невидимого поля (Д87)."""
    problems: list[dict] = []
    r = route or {}
    for wrap in rows or []:
        if not isinstance(wrap, dict):
            continue
        problems.append({
            "kind": "mic-orphan",
            "route": r.get("hash", ""),
            "page": r.get("title", ""),
            "why": "видимая рамка микрофона вокруг скрытого поля — «окно без подписи»",
            "wrap": wrap,
        })
    return problems


def title_problems(result: dict, route: dict) -> list[dict]:
    """Проверка правки названия: подпись, микрофон, скрытие после отмены."""
    r = route or {}
    out: list[dict] = []

    def bad(why: str) -> None:
        out.append({"kind": "title-edit", "route": r.get("hash", ""),
                    "page": r.get("title", ""), "why": why})

    if not isinstance(result, dict) or result.get("skipped"):
        return out                       # задачи без карандаша — не нарушение
    opened = result.get("opened") or {}
    closed = result.get("closed") or {}
    if not opened.get("inputVisible"):
        bad("карандаш не открыл поле правки названия")
    if not opened.get("labelVisible") or "Новое название задачи" not in str(opened.get("labelText") or ""):
        bad("у поля правки названия нет видимой подписи «Новое название задачи»")
    if opened.get("wrapVisible") and not opened.get("mic"):
        bad("рамка микрофона у поля названия видна, но микрофона в ней нет")
    if closed.get("inputVisible"):
        bad("«Отмена» не спрятала поле правки названия")
    if closed.get("wrapVisible"):
        bad("«Отмена» не спрятала рамку микрофона у поля названия")
    return out


def legacy_problems(result: dict, room_id: str) -> list[dict]:
    """Старый адрес «Входящие» должен вести в комнату, а не на «нет страницы»."""
    if not isinstance(result, dict):
        return []
    out: list[dict] = []
    hash_value = str(result.get("hash") or "")
    expected = "#/room/%s/tasks" % urllib.parse.quote(str(room_id), safe="")
    if result.get("notfound"):
        out.append({"kind": "legacy-inbox", "route": "#/room/%s/inbox" % room_id,
                    "page": "старый адрес «Входящие»",
                    "why": "показан экран «Такой страницы нет»"})
    if not hash_value.startswith(expected):
        out.append({"kind": "legacy-inbox", "route": "#/room/%s/inbox" % room_id,
                    "page": "старый адрес «Входящие»",
                    "why": "адрес не перенаправлен на экран комнаты: %s" % (hash_value or "—")})
    return out


def walk(base: str, room: str = "", limit_requests: int = 80,
         width: int = 1440, height: int = 900, chrome: str = "",
         check_title: bool = True, check_legacy: bool = True, theme: str = "",
         verbose: bool = False, log=None) -> dict:
    """Обойти все маршруты в Chromium и вернуть отчёт ``{problems, checked, ...}``."""
    log = log or (lambda text: None)
    started = time.time()
    report = {"base": base, "width": int(width), "height": int(height), "theme": str(theme or ""),
              "routes": 0, "fields": 0, "problems": [], "errors": [],
              "pages": [], "at": int(started), "ms": 0}
    try:
        rooms, requests_by_room = collect(base, room=room, limit_requests=limit_requests)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        report["errors"].append({"why": "не прочитал сервер: %s" % str(exc)[:200]})
        report["ms"] = int((time.time() - started) * 1000)
        return report
    if not rooms:
        report["errors"].append({"why": "в ответе нет комнат — обходить нечего"})
        report["ms"] = int((time.time() - started) * 1000)
        return report

    routes = build_routes(rooms, requests_by_room)
    report["routes"] = len(routes)
    try:
        try:
            from tools.cdp import Chrome
        except ImportError:
            from cdp import Chrome
    except ImportError as exc:
        report["errors"].append({"why": "нет tools/cdp.py: %s" % exc})
        report["ms"] = int((time.time() - started) * 1000)
        return report

    title_checked: set[str] = set()
    theme_suffix = ("?theme=" + theme) if theme in ("light", "dark") else ""
    try:
        with Chrome.launch(width=width, height=height, chrome=chrome or None) as browser:
            if theme_suffix:
                log("  · тема: %s (через адрес ?theme=…)" % theme)
            for route in routes:
                entry = {"hash": route["hash"], "title": route["title"], "kind": route["kind"],
                         "fields": 0, "problems": 0, "error": ""}
                try:
                    browser.navigate(base.rstrip("/") + "/" + theme_suffix + route["hash"], timeout=30)
                    try:
                        _eval(browser, READY_JS, await_promise=True, timeout=READY_TIMEOUT + 6)
                    except Exception:  # noqa: BLE001 — страница могла перерисоваться
                        pass
                    if route["kind"] == "request":
                        try:
                            _eval(browser, REQUEST_READY_JS, await_promise=True, timeout=23)
                        except Exception:  # noqa: BLE001
                            pass
                    time.sleep(SETTLE_MS / 1000.0)
                    snapshot = _eval(browser, AUDIT_JS) or {}
                except Exception as exc:  # noqa: BLE001 — браузер/страница упали
                    entry["error"] = str(exc)[:200]
                    report["errors"].append({"route": route["hash"], "why": entry["error"]})
                    report["pages"].append(entry)
                    continue
                fields = list(snapshot.get("fields") or [])
                entry["fields"] = len(fields)
                report["fields"] += len(fields)
                found = audit_rows(fields, route)
                found += orphan_rows(snapshot.get("orphanMic") or [], route)
                try:
                    if int(snapshot.get("pageHscroll") or 0) > 1:
                        found.append({"kind": "hscroll", "route": route["hash"],
                                      "page": route["title"],
                                      "why": "страница шире окна на %s px — горизонтальная прокрутка"
                                             % snapshot.get("pageHscroll")})
                except (TypeError, ValueError):
                    pass
                if route["kind"] == "request":
                    try:
                        msg = _eval(browser, MESSAGE_AUDIT_JS) or {}
                        if not msg.get("hasBar") and not msg.get("archived"):
                            time.sleep(2.0)
                            msg = _eval(browser, MESSAGE_AUDIT_JS) or {}
                        found += message_problems(msg, route)
                    except Exception as exc:  # noqa: BLE001
                        report["errors"].append({"route": route["hash"],
                                                 "why": "поле сообщения не проверилось: %s"
                                                        % str(exc)[:160]})
                if snapshot.get("notfound") and route["kind"] != "global":
                    found.append({"kind": "notfound", "route": route["hash"],
                                  "page": route["title"],
                                  "why": "маршрут показал «Такой страницы нет»"})
                if check_title and route["kind"] == "request" and route["room"] not in title_checked:
                    title_checked.add(route["room"])
                    try:
                        t = _eval(browser, TITLE_CHECK_JS) or {}
                        found += title_problems(t, route)
                    except Exception as exc:  # noqa: BLE001
                        report["errors"].append({"route": route["hash"],
                                                 "why": "правка названия не проверилась: %s"
                                                        % str(exc)[:160]})
                entry["problems"] = len(found)
                for item in found:
                    report["problems"].append(item)
                    log("  ! %s — %s" % (route["hash"], item.get("why")))
                if verbose:
                    log("  · %s: полей %d, проблем %d" % (route["hash"], len(fields), len(found)))
                report["pages"].append(entry)
            if check_legacy:
                for row in rooms:
                    room_id = str(row["id"])
                    target = (base.rstrip("/") + "/" + theme_suffix
                              + "#/room/%s/inbox" % urllib.parse.quote(room_id, safe=""))
                    try:
                        browser.navigate(target, timeout=30)
                        _eval(browser, READY_JS, await_promise=True, timeout=READY_TIMEOUT + 6)
                        time.sleep(SETTLE_MS / 1000.0)
                        snap = _eval(browser, AUDIT_JS) or {}
                        found = legacy_problems(snap, room_id)
                    except Exception as exc:  # noqa: BLE001
                        found = [{"kind": "legacy-inbox", "route": "#/room/%s/inbox" % room_id,
                                  "page": "старый адрес «Входящие»",
                                  "why": "переход не проверился: %s" % str(exc)[:160]}]
                    for item in found:
                        report["problems"].append(item)
                        log("  ! %s — %s" % (item.get("route"), item.get("why")))
                    report["pages"].append({"hash": "#/room/%s/inbox" % room_id,
                                            "title": "старый адрес «Входящие»",
                                            "kind": "legacy", "fields": 0,
                                            "problems": len(found), "error": ""})
    except (urllib.error.URLError, OSError, RuntimeError, ValueError) as exc:
        report["errors"].append({"why": "браузер не запустился: %s" % str(exc)[:200]})
    report["ms"] = int((time.time() - started) * 1000)
    return report


# ---------------------------------------------------------------- самопроверка

def _selftest_rows() -> tuple[list, list]:
    """Данные для проверки самой проверки: одно поле с подписью, одно без."""
    good = {"tag": "textarea", "type": "", "id": "good", "cls": "input",
            "placeholder": "", "label": "Сообщение по задаче", "source": "aria-label",
            "w": 300, "h": 40}
    bad = {"tag": "input", "type": "text", "id": "bad", "cls": "input",
           "placeholder": "", "label": "", "source": "", "w": 200, "h": 30}
    return [good], [good, bad]


def selftest() -> list[str]:
    """Проверка самой проверки без сети: чистые функции ловят нарушение."""
    bad: list[str] = []
    route = {"hash": "#/room/cafe/tasks", "title": "cafe · tasks"}
    good, with_bad = _selftest_rows()
    if audit_rows(good, route):
        bad.append("подписанное поле дало ложную тревогу")
    if len(audit_rows(with_bad, route)) != 1:
        bad.append("не поймал поле без подписи")
    if not any(p["kind"] == "field-label" for p in audit_rows(with_bad, route)):
        bad.append("нарушение не того вида")
    if not orphan_rows([{"cls": "mic-field", "w": 48, "h": 38, "fieldHidden": True}], route):
        bad.append("не поймал видимую рамку микрофона вокруг скрытого поля")
    if orphan_rows([], route):
        bad.append("пустой список рамок дал тревогу")
    t_ok = {"opened": {"inputVisible": True, "wrapVisible": True, "labelVisible": True,
                       "labelText": "Новое название задачи", "mic": True},
            "closed": {"inputVisible": False, "wrapVisible": False}}
    if title_problems(t_ok, route):
        bad.append("здоровая правка названия дала ложную тревогу: %s"
                   % title_problems(t_ok, route))
    t_bad = {"opened": {"inputVisible": True, "wrapVisible": True, "labelVisible": False,
                        "labelText": "", "mic": False},
             "closed": {"inputVisible": True, "wrapVisible": True}}
    if len(title_problems(t_bad, route)) < 3:
        bad.append("не поймал правку названия без подписи и без скрытия")
    if legacy_problems({"hash": "#/room/cafe/tasks", "notfound": False, "loading": False}, "cafe"):
        bad.append("правильное перенаправление старого адреса дало тревогу")
    if not legacy_problems({"hash": "#/room/cafe/inbox", "notfound": True, "loading": False}, "cafe"):
        bad.append("не поймал старый адрес без перенаправления")
    msg_ok = {"archived": False, "hasBar": True, "main": 1, "extra": 0, "mic": True,
              "label": "Сообщение по задаче"}
    if message_problems(msg_ok, route):
        bad.append("здоровая страница задачи дала ложную тревогу по полю сообщения")
    if len(message_problems({"hasBar": True, "main": 2, "extra": 1, "mic": False}, route)) != 3:
        bad.append("не поймал два поля сообщения, поле у ТЗ и отсутствие микрофона")
    routes = build_routes([{"id": "cafe", "title": "Кофейня"}],
                          {"cafe": [{"id": "t_1"}, {"id": "t_1"}]})
    hashes = [r["hash"] for r in routes]
    if len(hashes) != len(set(hashes)):
        bad.append("маршруты повторяются")
    if "#/room/cafe/request/t_1" not in hashes:
        bad.append("нет страницы задачи")
    if "#/room/cafe/tasks" not in hashes or "#/room/cafe/inbox" in hashes:
        bad.append("вкладки собраны неверно (inbox не должен попадать в обход)")
    return bad


def _print(report: dict, quiet: bool = False) -> None:
    print("Поля ввода: маршрутов %d · видимых полей %d · нарушений %d · %d мс"
          % (report.get("routes") or 0, report.get("fields") or 0,
             len(report.get("problems") or []), report.get("ms") or 0))
    if report.get("errors"):
        print("Не проверено (пропущено): %d" % len(report["errors"]))
        if not quiet:
            for item in report["errors"][:10]:
                print("  ? %s — %s" % (item.get("route") or "сервер", item.get("why")))
    problems = report.get("problems") or []
    if not problems:
        print("Нарушений нет: у каждого видимого поля есть подпись, пустых рамок "
              "микрофона нет, старые адреса «Входящих» ведут в комнату.")
        return
    print("НАРУШЕНИЯ (%d):" % len(problems))
    for item in problems[:80]:
        print("  [%s] %s — %s" % (item.get("route") or "-", item.get("kind") or "-",
                                  item.get("why") or "-"))
        field = item.get("field") or item.get("wrap")
        if field and not quiet:
            print("      %s" % json.dumps(field, ensure_ascii=False))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="У каждого видимого поля ввода есть подпись")
    parser.add_argument("--base", default="", help="адрес сервера, например http://127.0.0.1:9401")
    parser.add_argument("--room", default="", help="только одна комната")
    parser.add_argument("--limit", type=int, default=80, help="задач на комнату (по умолчанию 80)")
    parser.add_argument("--width", type=int, default=1440, help="ширина окна")
    parser.add_argument("--height", type=int, default=900, help="высота окна")
    parser.add_argument("--theme", default="", choices=("", "light", "dark"),
                        help="тема интерфейса (по умолчанию — как в браузере)")
    parser.add_argument("--chrome", default="", help="путь к chrome.exe (иначе автопоиск)")
    parser.add_argument("--no-title", action="store_true", help="не проверять правку названия")
    parser.add_argument("--no-legacy", action="store_true", help="не проверять старые адреса inbox")
    parser.add_argument("--json", default="", help="записать отчёт в файл")
    parser.add_argument("--quiet", action="store_true", help="только итог")
    parser.add_argument("--verbose", action="store_true", help="печатать каждый маршрут")
    parser.add_argument("--selftest", action="store_true", help="проверить саму проверку")
    args = parser.parse_args(argv)

    if args.selftest:
        bad = selftest()
        for line in bad:
            print("СБОЙ: %s" % line)
        print("Самопроверка: %s" % ("ок" if not bad else "не прошла"))
        return 0 if not bad else 1
    if not args.base:
        parser.print_help()
        print("\nНужен --base http://127.0.0.1:ПОРТ (или --selftest).")
        return 2
    report = walk(args.base, room=args.room, limit_requests=args.limit,
                  width=args.width, height=args.height, chrome=args.chrome,
                  check_title=not args.no_title, check_legacy=not args.no_legacy,
                  theme=args.theme, verbose=args.verbose,
                  log=(None if args.quiet else print))
    _print(report, args.quiet)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=2)
    if report.get("errors") and not report.get("problems"):
        return 2
    return 0 if not report.get("problems") else 1


if __name__ == "__main__":
    sys.exit(main())
