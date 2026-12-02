# -*- coding: utf-8 -*-
"""W34-C1 — мок контракта K3 для клиента C2 (волна 34).

Серверную часть пишет C1 (`server/delivery.py`, `server/routes_settings.py`)
параллельно. Пока её нет, мок обязан отвечать по ТОМУ ЖЕ контракту
(`docs/WAVE34-RULES.md`, K3), иначе клиентский индикатор и статусы сообщений
проверять не на чем:

* у каждого сообщения человека в ``thread[]`` — ``delivery``::

      {state: "sent"|"received"|"working"|"accounted"|"not_accounted"|"failed",
       chars, chars_delivered, truncated: bool, card_id, version_accounted,
       reason, at}

* в детали задачи — ``activity``::

      {state: "idle"|"working"|"waiting_human", label, steps_total, steps_done,
       since, cards: [{id, title, status}]}

* ``spec.open_items: [{id, kind, title, anchor}]``, ``spec.can_approve: bool``,
  ``spec.block_reason: str`` (добавляются к сводному ``spec`` пакета W33-C1);
* ``viewer: {id: "mikhail", name}`` в детали и ``GET /api/settings/owner``;
  действие ``set_owner_name {name}`` — подпись, внутренний id не меняется.

Состояние — только в памяти мок-сервера, фикстуры не перезаписываются. Данные
вымышленные (кофейня, химчистка, грузоперевозки), модели не вызываются.
"""
from __future__ import annotations

import re
import time
import zlib

#: Состояния доставки контракта K3 (порядок — как в правилах волны).
STATES = ("sent", "received", "working", "accounted", "not_accounted", "failed")

#: Подпись владельца по умолчанию. Живёт в памяти мока (как `data/state/owner.json`).
STORE = {"name": "Вы"}

#: Что показывать у сообщений человека: состояние зависит от задачи (стабильно),
#: чтобы на разных задачах песочницы были видны ВСЕ шесть подписей K3.
PHASE = {"t_9f3c2a10": 0, "t_5c81d204": 1, "t_2b7e4f01": 2}

REASON_NOT_ACCOUNTED = "Карточка завершилась, но версия свода и ТЗ не изменились"
REASON_FAILED = "Карточка руководителя завершилась сбоем — сообщение не обработано"


def _now() -> int:
    return int(time.time())


def _state_at(rid: str, index: int) -> str:
    base = PHASE.get(rid)
    if base is None:
        base = zlib.crc32(str(rid).encode("utf-8")) % len(STATES)
    return STATES[(int(base) + index) % len(STATES)]


def delivery_of(rid: str, item: dict, index: int, version: int) -> dict:
    """`delivery` для одного сообщения человека — стабильное, но разное по видам."""
    text = str(item.get("text") or "")
    chars = len(text)
    state = _state_at(rid, index)
    delivered = min(chars, 4000)
    at = int(item.get("at") or 0) or _now()
    card = ("t_%08x" % (abs(hash((rid, index))) % 0xFFFFFFFF))
    out = {"state": state, "chars": chars, "chars_delivered": delivered,
           "truncated": chars > delivered, "card_id": card,
           "version_accounted": 0, "reason": "", "at": at + 60}
    if state in ("sent", "received"):
        out["reason"] = "Руководитель ещё не начал работу"
    elif state == "working":
        out["reason"] = "Руководитель работает над сообщением"
    elif state == "accounted":
        out["version_accounted"] = max(1, int(version or 1))
        out["reason"] = "Учтено в версии %d" % out["version_accounted"]
    elif state == "not_accounted":
        out["reason"] = REASON_NOT_ACCOUNTED
    elif state == "failed":
        out["reason"] = REASON_FAILED
    return out


def activity_of(detail: dict) -> dict:
    """`activity`: идёт работа, пока есть незавершённые карточки задачи."""
    tree = [n for n in (detail.get("tree") or []) if isinstance(n, dict)]
    open_cards = [n for n in tree
                  if str(n.get("status") or "") not in ("done", "completed", "cancelled", "archived")]
    done = len(tree) - len(open_cards)
    since = min([int(n.get("started_at") or 0) for n in open_cards if n.get("started_at")]
                or [int(detail.get("created_at") or 0) or _now()])
    cards = [{"id": str(n.get("id") or ""), "title": str(n.get("title") or ""),
              "status": str(n.get("status") or "")} for n in open_cards[:8]]
    if open_cards:
        return {"state": "working",
                "label": "Руководитель работает: шагов %d из %d" % (done, len(tree) or done),
                "steps_total": len(tree) or len(open_cards), "steps_done": done,
                "since": since, "cards": cards}
    waiting = [q for q in (detail.get("open_questions") or [])
               if isinstance(q, dict) and str(q.get("state") or "open") == "open"]
    if waiting:
        return {"state": "waiting_human", "label": "Работа остановилась: ждёт вашего ответа",
                "steps_total": len(tree) or 1, "steps_done": done, "since": since, "cards": []}
    return {"state": "idle", "label": "Работа не идёт — всё готово",
            "steps_total": len(tree) or 1, "steps_done": len(tree), "since": since, "cards": []}


def open_items_of(server, rid: str, detail: dict) -> list:
    """`spec.open_items`: на что человек ещё не ответил, с якорями для прокрутки.

    То же правило, что на сервере (`server/task_spec.py::open_items`): открытые
    вопросы руководителя и пункты плана без ответа (`proposed`/`disputed`).
    Пункты ТЗ сюда не входят — их статус про ход работы, а не про ответ человека.
    """
    out = []
    for q in detail.get("open_questions") or []:
        if not isinstance(q, dict) or str(q.get("state") or "open") != "open":
            continue
        if q.get("answered") or q.get("dismissed"):
            continue
        oid = str(q.get("id") or "")
        if not oid:
            continue
        out.append({"id": oid, "kind": "question", "title": str(q.get("text") or ""),
                    "anchor": {"kind": "question", "id": oid,
                               "title": str(q.get("text") or "")[:80]}})
    for item in ((detail.get("plan") or {}).get("items") or []):
        if not isinstance(item, dict):
            continue
        if str(item.get("status") or "") not in ("proposed", "disputed"):
            continue
        pid = str(item.get("id") or "")
        if not pid:
            continue
        out.append({"id": pid, "kind": "plan_item", "title": str(item.get("text") or ""),
                    "anchor": {"kind": "plan_item", "id": pid,
                               "title": str(item.get("text") or "")[:80]}})
    return out


#: Старые состояния доставки учебного свода (волна 33) → словарь K3. То же, что на сервере:
#: поле `delivery` одно, поля `text`/`version`/`cards` волны 33 остаются рядом.
LEGACY_STATE_MAP = {"applied": "accounted", "applied_nochange": "accounted",
                    "declined": "not_accounted", "waiting": "sent", "working": "working"}


def _merge_base(base, out: dict) -> dict:
    if not isinstance(base, dict) or not base:
        return out
    merged = dict(base)
    merged.update(out)
    state = LEGACY_STATE_MAP.get(str(base.get("state") or ""), out["state"])
    if str(base.get("state") or "") in ("waiting", "working") and out["state"] != "sent":
        state = out["state"]           # слабое свидетельство свода не перебивает K3
    if state == "accounted" and base.get("version"):
        merged["version_accounted"] = int(base["version"])
        merged["reason"] = "Учтено в версии %d" % int(base["version"])
    elif state == "sent" and base.get("text"):
        merged["reason"] = str(base["text"])
    merged["state"] = state
    return merged


def attach(server, detail: dict) -> dict:
    """Положить `delivery` (в `thread`), `activity`, `viewer` и поля `spec` (K3)."""
    if not isinstance(detail, dict):
        return detail
    rid = str(detail.get("id") or "")
    spec = detail.get("spec") if isinstance(detail.get("spec"), dict) else {}
    version = int(spec.get("version") or 0)
    thread = detail.get("thread")
    if isinstance(thread, list):
        index = 0
        for item in thread:
            if not isinstance(item, dict):
                continue
            if str(item.get("author_kind") or "") != "mikhail":
                continue
            item["author_label"] = str(STORE["name"])          # Д79: подпись владельца
            item["delivery"] = _merge_base(item.get("delivery"),
                                           delivery_of(rid, item, index, version))
            index += 1
    detail["activity"] = activity_of(detail)
    detail["viewer"] = {"id": "mikhail", "name": str(STORE["name"])}
    # Поля K3 к сводному `spec` пакета W33-C1: открытые пункты и причина отказа.
    spec["open_items"] = open_items_of(server, rid, detail)
    spec["can_approve"] = not spec["open_items"]
    spec["block_reason"] = ("Согласовать нельзя: открытых пунктов — %d. "
                            "Закройте их или снимите как неактуальные."
                            % len(spec["open_items"])) if spec["open_items"] else ""
    detail["spec"] = spec
    return detail


def owner_payload() -> dict:
    return {"viewer": {"id": "mikhail", "name": str(STORE["name"])}, "at": _now()}


def set_owner(server, body: dict) -> dict:
    """`set_owner_name {name}` — меняется подпись, id остаётся `mikhail`."""
    name = body.get("name") if isinstance(body, dict) else None
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Имя не может быть пустым")
    name = " ".join(name.split())[:60]
    STORE["name"] = name
    try:                              # подпись в ленте уже отданных сообщений
        for rid, items in list(getattr(server, "thread_store", {}).items()):
            for item in items or []:
                if isinstance(item, dict) and str(item.get("author_kind")) == "mikhail":
                    item["author_label"] = name
    except Exception:                 # noqa: BLE001 - учебная лента вторична
        pass
    payload = {"ok": True, "action": "set_owner_name", "viewer": {"id": "mikhail", "name": name},
               "message": "Имя владельца сохранено: %s." % name, "at": _now()}
    payload.update(owner_payload())
    return payload


def handle(server, method: str, path: str, query: dict, body: dict):
    """GET/POST-ветка мока; ``None`` — не наш маршрут."""
    path = str(path)
    method = str(method or "GET").upper()
    if method == "GET" and path == "/api/settings/owner":
        return 200, owner_payload()
    if method in ("POST", "PUT") and path == "/api/settings/owner":
        body = body if isinstance(body, dict) else {}
        try:
            return 200, set_owner(server, body)
        except ValueError as exc:
            return 400, {"error": {"code": "bad_name", "message": str(exc)}}
    if method != "POST":
        return None
    m = re.fullmatch(r"/api/requests/([A-Za-z0-9_.-]{1,64})/actions", path)
    if m and isinstance(body, dict) and str(body.get("action") or "") == "set_owner_name":
        try:
            return 200, set_owner(server, body)
        except ValueError as exc:
            return 400, {"error": {"code": "bad_name", "message": str(exc)}}
    return None


__all__ = ["STATES", "STORE", "attach", "handle", "delivery_of", "activity_of",
           "open_items_of", "owner_payload", "set_owner"]
