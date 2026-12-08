# -*- coding: utf-8 -*-
"""W33-R — интерактивный отчёт задачи для мок-сервера (контракт K5).

Серверная часть — `server/report_from_task.py`, `server/routes_report_task.py`.
Мок отвечает по тому же контракту, чтобы клиентский блок отчёта было на чём
проверить без боевых данных:

* ``GET /api/requests/{id}/report`` — всегда 200 для существующей задачи:
  ``{state: ready|ask|none, can_build, kind_hint, why, explain, source, question,
  built_from, report}``; готовый отчёт команды — ``ready`` с вкладками,
  источник есть — ``none`` и «Построить», результата нет — ``ask`` с вопросом
  «Что считать результатом этой задачи?» (волна 35, Д85);
* ``POST /api/requests/{id}/actions``:
  ``report_build {}`` — отчёт по результату (мок: заранее собранный, без модели),
  ``report_set_source {kind, path}`` — «это не тот результат»,
  ``report_ask_answer {text}`` — человек сказал, что считать результатом,
  ``report_import {path}`` — Markdown-файл → вкладки (путь только показывается).

Состояние — только в памяти мок-сервера, фикстуры не перезаписываются.
Данные вымышленные (кофейня, химчистка, грузоперевозки), модели не вызываются.
"""
from __future__ import annotations

import re
import time

EXPLAIN = (
    "Интерактивный отчёт — это мини-приложение по задаче: вкладки, таблицы, "
    "схемы и связи, которые можно «пощупать». Он нужен сложным задачам, где "
    "результат состоит из многих частей. Для простой задачи он не обязателен: "
    "достаточно свода."
)

#: Учебные задачи, для которых мок считает задачу сложной (вкладок больше).
COMPLEX_RIDS = {"t_9f3c2a10"}

_ACTIONS = ("report_build", "report_import")
_RID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


def _spec(title: str, tabs: list) -> dict:
    """Спецификация reportkit с вкладками: тот же вид, что собирает сервер."""
    return {
        "version": 1,
        "title": title,
        "subtitle": "Собран приложением из данных задачи · модели не вызывались",
        "blocks": [{"type": "tabs", "tabs": tabs}],
    }


def _built(rid: str) -> dict:
    """Учебный отчёт по задаче: кофейня, химчистка, грузоперевозки."""
    tabs = [
        {"title": "Обзор", "blocks": [
            {"type": "callout", "tone": "info", "title": "Отчёт собран из данных задачи",
             "md": "Модели не вызывались: это снимок того, что уже есть в задаче."},
            {"type": "stats", "items": [
                {"label": "Блоков картины", "value": 4, "tone": "info"},
                {"label": "Пунктов ТЗ", "value": 7, "tone": "info"},
                {"label": "Файлов", "value": 3, "tone": "info"},
            ]},
            {"type": "text", "md": "**Что получилось:** заказы кофейни и химчистки "
                                   "сведены в один список, доставка посчитана."},
        ]},
        {"title": "Картина результата", "blocks": [
            {"type": "table", "title": "Из чего состоит результат", "sortable": True,
             "filter": True, "columns": [
                 {"key": "part", "label": "Блок"},
                 {"key": "role", "label": "Что делает"},
                 {"key": "state", "label": "Состояние", "type": "status"},
             ], "rows": [
                 {"part": "Заказы", "role": "список за неделю", "state": "сделан"},
                 {"part": "Доставка", "role": "маршруты на два адреса", "state": "в работе"},
             ]},
        ]},
        {"title": "ТЗ", "blocks": [
            {"type": "checklist", "items": [
                {"text": "Список заказов собран", "done": True},
                {"text": "Смета доставки посчитана", "done": False},
            ]},
        ]},
        {"title": "Решения", "blocks": [
            {"type": "checklist", "items": [
                {"text": "Работаем с двумя перевозчиками", "done": True},
                {"text": "Срочные заказы считаем в смете", "done": True},
            ]},
        ]},
        {"title": "Файлы", "blocks": [
            {"type": "links", "items": [
                {"title": "Свод по заказам", "path": "C:/data/materials/cafe/svod.md"},
                {"title": "Смета доставки", "path": "C:/data/materials/cafe/smeta.md"},
            ]},
        ]},
    ]
    return {"id": rid, "title": "Отчёт по задаче: заказы кофейни и химчистки",
            "tabs": tabs, "spec": _spec("Отчёт по задаче: заказы кофейни и химчистки", tabs),
            "source": "built", "version": 1}


def _registry(rid: str) -> dict:
    """Готовый отчёт команды — у учебной задачи про свод (иначе его нет)."""
    tabs = [
        {"title": "Что получилось", "blocks": [
            {"type": "callout", "tone": "success", "title": "Свод готов",
             "md": "Команда собрала свод по заказам и смете; замечаний нет."},
            {"type": "text", "md": "Доставка грузов идёт двумя маршрутами, "
                                   "химчистка обслуживается отдельным окном."},
        ]},
        {"title": "Главные файлы", "blocks": [
            {"type": "links", "items": [
                {"title": "Свод", "path": "C:/data/reports/cafe/report.json"},
            ]},
        ]},
    ]
    return {"id": rid, "title": "Отчёт команды: свод по заказам", "tabs": tabs,
            "spec": _spec("Отчёт команды: свод по заказам", tabs),
            "source": "registry", "version": 1}


def _store(server):
    """Память мок-сервера: построенные и импортированные отчёты по задачам."""
    store = getattr(server, "_w33_reports", None)
    if not isinstance(store, dict):
        store = {"built": {}, "imported": {}}
        server._w33_reports = store
    return store


def _has_registry(rid: str) -> bool:
    """У учебной задачи «свод по заказам» отчёт команды уже есть."""
    return rid == "t_9f3c2a10"


ASK_TEXT = "Что считать результатом этой задачи?"


def ask_state(rid: str, candidates: list | None = None) -> dict:
    """Ответ K5, когда результата нет: система СПРАШИВАЕТ человека (волна 35).

    Отчёт по ходу работы не строится; клиент показывает вопрос и список
    кандидатов (файлы задачи и свод) — решения/этапы/вопросы в него не входят.
    """
    return {"rid": rid, "state": "ask", "can_build": True, "kind_hint": "simple",
            "why": "Результата пока нет: отчёт строится по результату.",
            "explain": EXPLAIN, "report": None, "source": None,
            "question": {"text": ASK_TEXT,
                         "hint": "Напишите, что считать результатом, или выберите источник.",
                         "candidates": list(candidates or [])},
            "built_from": None, "at": int(time.time())}


def report_state(server, rid: str) -> dict:
    """Ответ K5 для существующей задачи: ready, none или ask (никогда 404)."""
    store = _store(server)
    if rid in store["imported"]:
        return {"rid": rid, "state": "ready", "can_build": True, "kind_hint": "complex",
                "why": "Отчёт собран из файла Markdown.", "explain": EXPLAIN,
                "report": store["imported"][rid], "source": "import",
                "question": None, "built_from": None, "at": int(time.time())}
    if rid in store["built"]:
        return {"rid": rid, "state": "ready", "can_build": True, "kind_hint": "complex",
                "why": "Отчёт построен по результату задачи.", "explain": EXPLAIN,
                "report": store["built"][rid],
                "source": {"kind": "spec", "label": "Строка ТЗ «Что будет результатом»",
                           "path": None},
                "question": None,
                "built_from": (store["built"][rid] or {}).get("built_from"),
                "at": int(time.time())}
    if _has_registry(rid):
        return {"rid": rid, "state": "ready", "can_build": False, "kind_hint": "complex",
                "why": "У задачи есть отчёт команды — он и показан.", "explain": EXPLAIN,
                "report": _registry(rid), "source": "registry", "question": None,
                "built_from": None, "at": int(time.time())}
    complex_task = rid in COMPLEX_RIDS
    why = ("В задаче 4 блока, 7 пунктов ТЗ и 3 файла — по частям удобнее разбирать "
           "во вкладках отчёта." if complex_task else
           "В задаче пока 1 блок и 2 пункта ТЗ — для простой задачи отчёт не обязателен.")
    return {"rid": rid, "state": "none", "can_build": True,
            "kind_hint": "complex" if complex_task else "simple",
            "why": why, "explain": EXPLAIN, "report": None,
            "source": {"kind": "spec", "label": "Строка ТЗ «Что будет результатом»",
                       "path": None},
            "question": None, "built_from": None, "at": int(time.time())}


def _error(status: int, message: str, detail: dict | None = None):
    from mock_core import ApiError
    code = "bad_request" if status < 500 else "engine_error"
    return ApiError(status, code, message, detail or {})


def handle(server, method: str, path: str, query: dict, body: dict):
    """GET/POST-ветка мока; ``None`` — не наш маршрут."""
    path = str(path)
    if method == "GET":
        m = re.fullmatch(r"/api/requests/([A-Za-z0-9_.-]{1,64})/report", path)
        if not m:
            return None
        rid = m.group(1)
        if not _RID_RE.match(rid):
            raise _error(400, "Некорректный id задачи", {"rid": rid})
        return 200, report_state(server, rid)
    if method != "POST":
        return None
    m = re.fullmatch(r"/api/requests/([A-Za-z0-9_.-]{1,64})/actions", path)
    if not m:
        return None
    action = str((body or {}).get("action") or "")
    if action not in _ACTIONS:
        return None
    rid = m.group(1)
    store = _store(server)
    if action == "report_import":
        raw = str((body or {}).get("path") or "").strip()
        if not raw:
            raise _error(400, "Укажите файл Markdown: поле path", {"field": "path"})
        if not raw.lower().endswith((".md", ".markdown", ".txt")):
            raise _error(400, "В отчёт превращается файл Markdown (.md, .markdown, .txt)")
        report = _built(rid)
        report["source"] = "import"
        report["path"] = raw
        store["imported"][rid] = report
        return 200, {"ok": True, "action": action, "root_id": rid, "state": "ready",
                     "report": report, "at": int(time.time()),
                     "message": "Файл превращён в отчёт — модели не вызывались."}
    if _has_registry(rid):
        report = _registry(rid)
        return 200, {"ok": True, "action": action, "root_id": rid, "state": "ready",
                     "already": True, "report": report, "at": int(time.time()),
                     "message": "У задачи уже есть отчёт команды — он остаётся главным."}
    report = _built(rid)
    store["built"][rid] = report
    return 200, {"ok": True, "action": action, "root_id": rid, "state": "ready",
                 "report": report, "at": int(time.time()),
                 "message": "Отчёт построен из данных задачи — модели не вызывались."}
