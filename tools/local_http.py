#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Локальные HTTP-запросы инструментов — без системного прокси (Д86, волна 35).

Зачем
-----
На рабочем ПК включён системный прокси. `urllib.request.urlopen` берёт его из
настроек Windows и для адресов 127.0.0.1/localhost тоже идёт через прокси —
получаются ложные 502 и «сервер не отвечает», хотя локальный сервер жив.
Поэтому все обращения инструментов к локальному серверу идут через ОДИН
opener с пустым `ProxyHandler({})`.

Что даёт
--------
* ``urlopen(...)`` — замена `urllib.request.urlopen` с тем же контрактом
  (контекстный менеджер, ``.read()``, ``.status``, ``.headers``); на 4xx/5xx
  по-прежнему бросает `HTTPError`, как и раньше, — поведение инструментов не
  меняется;
* ``get`` / ``post`` / ``json`` — короткие помощники: НЕ падают на 4xx/5xx,
  возвращают код и тело (у `json` — ещё и разобранный объект, если это JSON);
* ``fetch`` — общий вызов с методом, телом и заголовками.

    from local_http import get, post, json
    status, body = get("http://127.0.0.1:9160/api/health")
    status, data = json("http://127.0.0.1:9160/api/rooms")

Тест: ``tests/test_w35_local_http.py`` (мёртвый http_proxy в окружении).
"""
from __future__ import annotations

import json as _json
import urllib.error
import urllib.parse
import urllib.request

#: Таймаут по умолчанию, секунды: локальный сервер отвечает быстро, но сборка
#: отчёта на большой задаче бывает долгой — вызывающий может передать свой.
DEFAULT_TIMEOUT = 10.0

#: Один opener на процесс: пустой ProxyHandler отменяет системный прокси.
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def urlopen(url, data=None, timeout=DEFAULT_TIMEOUT, **kwargs):
    """Как `urllib.request.urlopen`, но без системного прокси.

    Возвращает настоящий `http.client.HTTPResponse` (работает `with`, `.read()`,
    `.status`, `.headers`). На 4xx/5xx бросает `urllib.error.HTTPError` — ровно
    как прежний вызов, поэтому перевод инструментов не меняет их поведение.
    """
    return OPENER.open(url, data=data, timeout=timeout, **kwargs)


class Reply:
    """Ответ локального сервера: код, тело, заголовки. Без исключений на 4xx/5xx."""

    __slots__ = ("status", "code", "headers", "body", "url", "reason")

    def __init__(self, status: int, headers, body: bytes, url: str = "", reason: str = ""):
        self.status = int(status)
        self.code = int(status)          # привычное имя для старых проверок
        self.headers = dict(headers or {})
        self.body = body or b""
        self.url = url
        self.reason = reason

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", "replace")

    def json(self):
        """Разобрать тело как JSON; пустое/не-JSON — ``None`` (не исключение)."""
        raw = self.text.strip()
        if not raw:
            return None
        try:
            return _json.loads(raw)
        except ValueError:
            return None

    def __repr__(self) -> str:  # pragma: no cover - удобство отладки
        return "<local_http.Reply %d %s>" % (self.status, (self.url or "")[:80])


def _merge_headers(headers, extra) -> dict:
    out = {str(k): str(v) for k, v in (headers or {}).items()}
    for k, v in (extra or {}).items():
        out[str(k)] = str(v)
    return out


def fetch(method: str, url: str, body=None, headers=None, timeout=DEFAULT_TIMEOUT,
          json_body=None) -> Reply:
    """HTTP-вызов без прокси. 4xx/5xx — код и тело в `Reply`, без исключения.

    `body` — bytes/str (str кодируется в UTF-8); `json_body` — объект, который
    сериализуется в JSON и ставит `Content-Type: application/json`.
    """
    head = _merge_headers(headers, None)
    data = body
    if json_body is not None:
        data = _json.dumps(json_body, ensure_ascii=False).encode("utf-8")
        head["Content-Type"] = "application/json; charset=utf-8"
    if isinstance(data, str):
        data = data.encode("utf-8")
    if data is not None:
        head.setdefault("Content-Length", str(len(data)))
    req = urllib.request.Request(url, data=data, headers=head, method=str(method).upper())
    try:
        with OPENER.open(req, timeout=timeout) as resp:
            return Reply(getattr(resp, "status", 0) or 0, resp.headers,
                         resp.read(), resp.geturl(), getattr(resp, "reason", "") or "")
    except urllib.error.HTTPError as exc:
        # 4xx/5xx — это ответ сервера, а не сбой транспорта: отдаём код и тело.
        try:
            raw = exc.read()
        except OSError:
            raw = b""
        code, headers, reason = exc.code, exc.headers, getattr(exc, "reason", "") or ""
        try:
            exc.close()
        except OSError:
            pass
        return Reply(code, headers, raw, url, reason)


def get(url: str, headers=None, timeout=DEFAULT_TIMEOUT) -> Reply:
    """GET без прокси; 4xx/5xx — `Reply` с кодом и телом."""
    return fetch("GET", url, headers=headers, timeout=timeout)


def post(url: str, body=None, headers=None, timeout=DEFAULT_TIMEOUT, json_body=None) -> Reply:
    """POST без прокси; 4xx/5xx — `Reply` с кодом и телом."""
    return fetch("POST", url, body=body, headers=headers, timeout=timeout, json_body=json_body)


def json(url: str, method: str = "GET", body=None, headers=None,
         timeout=DEFAULT_TIMEOUT, json_body=None):
    """Вызов и разбор JSON: ``(код, объект | None)``. 4xx/5xx не бросают.

    Объект — словарь/список, если сервер ответил JSON; иначе ``None``
    (тело остаётся доступно только через `fetch`/`get`/`post`).
    """
    reply = fetch(method, url, body=body, headers=headers, timeout=timeout,
                  json_body=json_body)
    return reply.status, reply.json()
