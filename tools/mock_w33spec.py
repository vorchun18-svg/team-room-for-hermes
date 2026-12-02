# -*- coding: utf-8 -*-
"""W33-C1 — ТЗ и план задачи для мок-сервера (волна 33, пакет C1; контракт K1).

Серверную часть пишет S1 (`server/task_spec.py`, `routes_spec.py`) параллельно.
Пока её нет, мок обязан отвечать по ТОМУ ЖЕ контракту (`docs/WAVE33-RULES.md`,
K1), иначе клиентский блок «ТЗ и план» проверять не на чем:

* ``GET /api/requests/{id}/spec`` → ``{spec: {state, version, title, goal,
  results[], items[{id,text,status,where,updated_at}], text_md,
  history[{version,at,reason,added[]}], approved_at,
  final_check{state,at,passed,total,items[{id,verdict,where,note}]}}, root_id, at}``;
* сводное поле ``spec: {state, version, passed, total}`` — в детали задачи;
* ``POST /api/requests/{id}/actions``: ``spec_comment {text, attachments?}``,
  ``spec_approve`` (= ``plan_approve``), ``spec_reopen``.

Состояние — только в памяти мок-сервера, фикстуры не перезаписываются. Данные
вымышленные (кофейня, химчистка, грузоперевозки), модели не вызываются.
"""
from __future__ import annotations

import copy
import re
import time

#: Кто пишет в обсуждении (вымышленные подписи комнаты).
BY_YOU = "вы"

#: ТЗ по умолчанию для задач песочницы. Ключ — id задачи.
SEEDS = {
    # «В работе»: ТЗ обсуждается, версия 2 (пункт добавлен по замечанию), сверка
    # с расхождениями — видно ✓ / ✗ / частично и «где лежит».
    "t_9f3c2a10": {
        "state": "discussing",
        "version": 2,
        "title": "Упаковка: котировки у поставщиков в городе",
        "goal": "Выбрать поставщика упаковки для кофейни и химчистки: цена за единицу, "
                "срок поставки и запасной вариант на случай задержки.",
        "results": [
            "Таблица котировок: три поставщика, цена за единицу и срок",
            "Выбранный поставщик и запасной вариант с условиями",
        ],
        "items": [
            {"id": "s1", "text": "Собрать котировки не меньше чем у трёх поставщиков",
             "status": "done", "where": "файл «Котировки», лист 1"},
            {"id": "s2", "text": "Сравнить цену за единицу при одинаковом объёме заказа",
             "status": "done", "where": "файл «Котировки», лист 2"},
            {"id": "s3", "text": "Указать срок поставки и условия отсрочки",
             "status": "partial", "where": "файл «Котировки», колонка «срок»"},
            {"id": "s4", "text": "Предложить запасной вариант на случай задержки партии",
             "status": "open", "where": ""},
        ],
        "history": [
            {"version": 2, "reason": "добавьте запасной вариант на случай задержки партии",
             "added": ["s4"]},
        ],
        "final_check": {
            "state": "partial",
            "passed": 2,
            "total": 4,
            "items": [
                {"id": "s1", "verdict": "ok", "where": "файл «Котировки», лист 1", "note": ""},
                {"id": "s2", "verdict": "ok", "where": "файл «Котировки», лист 2", "note": ""},
                {"id": "s3", "verdict": "partial", "where": "файл «Котировки», колонка «срок»",
                 "note": "срок указан только у двух поставщиков из трёх"},
                {"id": "s4", "verdict": "no", "where": "",
                 "note": "запасного варианта в итоговых файлах нет"},
            ],
        },
    },
    # «Ждёт вас»: ТЗ и план согласованы, сверка пройдена.
    "t_5c8e4a02": {
        "state": "approved",
        "version": 3,
        "title": "Бренд: подача в Роспатент — go/no-go",
        "goal": "Решить, подавать ли заявку на товарный знак сейчас, и назвать, что для этого нужно.",
        "results": [
            "Решение go/no-go с причиной",
            "Список документов и сроков для подачи",
        ],
        "items": [
            {"id": "s1", "text": "Проверить классы МКТУ для выпечки и кофе",
             "status": "done", "where": "файл «Классы», раздел 2"},
            {"id": "s2", "text": "Сверить название с уже зарегистрированными",
             "status": "done", "where": "файл «Проверка названия»"},
            {"id": "s3", "text": "Оценить пошлины и сроки подачи",
             "status": "done", "where": "файл «Пошлины», таблица"},
        ],
        "history": [
            {"version": 3, "reason": "добавьте оценку пошлин", "added": ["s3"]},
        ],
        "final_check": {
            "state": "passed",
            "passed": 3,
            "total": 3,
            "items": [
                {"id": "s1", "verdict": "ok", "where": "файл «Классы», раздел 2", "note": ""},
                {"id": "s2", "verdict": "ok", "where": "файл «Проверка названия»", "note": ""},
                {"id": "s3", "verdict": "ok", "where": "файл «Пошлины», таблица", "note": ""},
            ],
        },
    },
    # Несложная задача: ТЗ — одна строка цели, пунктов нет, сверки нет.
    "t_2a6f5c93": {
        "state": "draft",
        "version": 1,
        "title": "Каналы продаж: Едок или Развоз",
        "goal": "Сравнить два канала продаж по стоимости доставки и выбрать один для пробной недели.",
        "results": [],
        "items": [],
        "history": [],
        "final_check": {"state": "none", "passed": 0, "total": 0, "items": []},
    },
}

#: ТЗ в памяти мок-сервера (по id задачи).
_STATE: dict[str, dict] = {}
#: Замечания человека к ТЗ в памяти (по id задачи) — доказательство отправки.
_COMMENTS: dict[str, list] = {}


def _stamp() -> int:
    """Отметка времени: секунды, «сейчас»."""
    return int(time.time())


def _empty() -> dict:
    """ТЗ нет — старая задача (не ошибка)."""
    return {"state": "none", "version": 0, "title": "", "goal": "", "results": [],
            "items": [], "text_md": "", "history": [], "approved_at": 0,
            "final_check": {"state": "none", "at": 0, "passed": 0, "total": 0, "items": []}}


def _seed(rid: str) -> dict:
    """ТЗ задачи по умолчанию (копия: фикстуру не портим)."""
    raw = SEEDS.get(rid)
    if not raw:
        return _empty()
    spec = copy.deepcopy(raw)
    now = _stamp()
    spec.setdefault("text_md", "")
    spec.setdefault("approved_at", now - 3600 if spec.get("state") == "approved" else 0)
    fc = spec.setdefault("final_check", {"state": "none", "passed": 0, "total": 0, "items": []})
    if fc.get("state", "none") != "none":
        fc.setdefault("at", now - 900)
    spec.setdefault("updated_at", now - 1800)
    return spec


def _fill_times(spec: dict) -> dict:
    """P2-8: K1 требует `updated_at` у пункта и `at` у записи истории — мок их отдаёт."""
    now = _stamp()
    items = spec.get("items")
    for index, item in enumerate(items if isinstance(items, list) else []):
        if isinstance(item, dict):
            item.setdefault("updated_at", now - 1800 + index * 60)
    history = spec.get("history")
    for index, entry in enumerate(history if isinstance(history, list) else []):
        if isinstance(entry, dict):
            entry.setdefault("at", now - 3600 + index * 60)
    return spec


def spec_for(server, rid: str) -> dict:
    """ТЗ задачи из памяти мок-сервера (первый вызов сеет умолчание)."""
    key = str(rid or "")
    if key not in _STATE:
        _STATE[key] = _seed(key)
    return _fill_times(_STATE[key])


def summary_for(server, rid: str) -> dict:
    """Сводное поле K1 для детали задачи: ``{state, version, passed, total}``."""
    spec = spec_for(server, rid)
    fc = spec.get("final_check") or {}
    return {
        "state": str(spec.get("state") or "none"),
        "version": int(spec.get("version") or 0),
        "passed": int(fc.get("passed") or 0),
        "total": int(fc.get("total") or len(spec.get("items") or [])),
    }


def attach(server, detail: dict) -> dict:
    """Положить сводку ТЗ в деталь (поле `spec` контракта K1)."""
    if not isinstance(detail, dict):
        return detail
    rid = str(detail.get("id") or "")
    detail["spec"] = summary_for(server, rid)
    return detail


def comments_for(server, rid: str) -> list:
    """Замечания человека к ТЗ (для проверки в тестах и живом прогоне)."""
    return list(_COMMENTS.get(str(rid or ""), []))


def spec_comment(server, rid: str, body: dict) -> dict:
    """``spec_comment``: одно сообщение руководителю; пустое — отказ (K1)."""
    spec = spec_for(server, rid)
    text = str(body.get("text") or "").strip()
    raw_files = body.get("attachments")
    files = [str(p) for p in raw_files] if isinstance(raw_files, list) else []
    if not text and not files:
        from mock_core import ApiError
        raise ApiError(400, "bad_request",
                       "Напишите замечание или приложите файл — пустое сообщение отправить нельзя",
                       {"reason": "empty_comment"})
    if len(text) > 4000:
        text = text[:4000]
    item = {"id": "c%d" % (len(_COMMENTS.get(rid, [])) + 1), "at": _stamp(), "by": BY_YOU,
            "text": text, "attachments": files, "svod_version": 0, "status": "sent"}
    _COMMENTS.setdefault(rid, []).append(item)
    if spec.get("state") == "draft":
        spec["state"] = "discussing"
    spec["updated_at"] = _stamp()
    return {"ok": True, "action": "spec_comment", "message": "Замечание отправлено руководителю",
            "comment": item, "spec": summary_for(server, rid), "at": _stamp()}


def spec_approve(server, rid: str) -> dict:
    """``spec_approve``: ТЗ и план — одна сущность, одно одобрение (K1)."""
    spec = spec_for(server, rid)
    if spec.get("state") == "none":
        from mock_core import ApiError
        raise ApiError(409, "conflict", "ТЗ ещё нет — согласовывать нечего", {"reason": "spec"})
    spec["state"] = "approved"
    spec["approved_at"] = _stamp()
    spec["updated_at"] = _stamp()
    return {"ok": True, "action": "spec_approve", "state": "approved",
            "spec": summary_for(server, rid), "at": _stamp()}


def spec_reopen(server, rid: str) -> dict:
    """``spec_reopen``: вернуть ТЗ и план в обсуждение."""
    spec = spec_for(server, rid)
    if spec.get("state") == "none":
        from mock_core import ApiError
        raise ApiError(409, "conflict", "ТЗ ещё нет — возвращать нечего", {"reason": "spec"})
    spec["state"] = "discussing"
    spec["approved_at"] = 0
    spec["updated_at"] = _stamp()
    return {"ok": True, "action": "spec_reopen", "state": "discussing",
            "spec": summary_for(server, rid), "at": _stamp()}


def handle(server, method: str, path: str, query: dict, body: dict):
    """GET/POST-ветка мока; `None` — не наш маршрут."""
    path = str(path)
    if method == "GET":
        m = re.fullmatch(r"/api/requests/([A-Za-z0-9_.-]{1,64})/spec", path)
        if m:
            rid = m.group(1)
            return 200, {"spec": spec_for(server, rid), "root_id": rid, "at": _stamp()}
        return None
    if method != "POST":
        return None
    m = re.fullmatch(r"/api/requests/([A-Za-z0-9_.-]{1,64})/actions", path)
    if not m:
        return None
    action = str((body or {}).get("action") or "")
    if action not in ("spec_comment", "spec_approve", "spec_reopen"):
        return None
    rid = m.group(1)
    if action == "spec_comment":
        return 200, spec_comment(server, rid, body or {})
    if action == "spec_approve":
        return 200, spec_approve(server, rid)
    return 200, spec_reopen(server, rid)
