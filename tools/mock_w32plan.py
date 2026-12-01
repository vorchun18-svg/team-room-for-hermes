# -*- coding: utf-8 -*-
"""W32-C1 — план задачи для мок-сервера (волна 32, пакет C1).

Серверную часть пишут B1 (`server/task_plan.py`, `routes_plan.py`) и B2
(`server/package_export.py`, `routes_package.py`) параллельно. Пока их нет,
мок обязан отвечать по ТОМУ ЖЕ контракту («Общий контракт между пакетами»,
`docs/WAVE32-RULES.md`), иначе клиентский блок «План» проверять не на чем:

* ``GET /api/requests/{id}/plan`` и поле ``plan`` в детали задачи —
  ``{state, version, agreed, total, items[], branches[]}``;
* ``POST /api/requests/{id}/actions``: ``plan_item {item_id, response, text?,
  attachments?}``, ``plan_approve {allow_disputed?}``, ``plan_reopen``,
  ``branch_decide {branch_id, decision, text?}``;
* пакет (B2): ``GET /api/requests/{id}/package``, действия ``package_build``
  и ``package_handover {room_id}``.

Состояние — только в памяти мок-сервера, фикстуры не перезаписываются.
Данные вымышленные (кофейня, химчистка, грузоперевозки), модели не вызываются.
"""
from __future__ import annotations

import copy
import re
import time

#: Кто отвечает в обсуждении пункта (подписи комнаты, вымышленные).
BY_YOU = "вы"
BY_LEAD = "Руководитель"

#: Планы по умолчанию для двух задач песочницы. Ключ — id задачи.
SEEDS = {
    # «В работе»: план-черновик, один пункт уже согласован, один спорный,
    # по одному нужен материал. Ветки ждут решения.
    "t_9f3c2a10": {
        "state": "draft",
        "version": 2,
        "items": [
            {"id": "p1", "text": "Сверить остатки на складе кофейни со списком заказов за неделю",
             "kind": "step", "status": "agreed", "needs_material": False,
             "thread": [{"at": 0, "by": BY_YOU, "kind": "agree", "text": "", "attachments": []}]},
            {"id": "p2", "text": "Собрать расхождения по доставке грузов в две точки",
             "kind": "step", "status": "proposed", "needs_material": False, "thread": []},
            {"id": "p3", "text": "Нужен ли отдельный прайс для химчистки или общий с кофейней?",
             "kind": "question", "status": "proposed", "needs_material": False, "thread": []},
            {"id": "p4", "text": "Поставщик может задержать партию — нужен запасной вариант",
             "kind": "risk", "status": "disputed", "needs_material": False,
             "thread": [
                 {"at": 0, "by": BY_YOU, "kind": "disagree",
                  "text": "Срыв поставки был один раз за квартал, запасной склад держать дорого",
                  "attachments": []},
                 {"at": 0, "by": BY_LEAD, "kind": "reply",
                  "text": "Тогда предложу короткий резерв на неделю, без второго склада",
                  "attachments": []},
             ]},
            {"id": "p5", "text": "Считать сроком неделю, а не три дня",
             "kind": "decision", "status": "proposed", "needs_material": True, "thread": []},
        ],
        "branches": [
            {"id": "b1", "title": "Остатки кофейни и заказы — отдельной подзадачей",
             "status": "proposed", "custom_text": "", "task_id": ""},
            {"id": "b2", "title": "Доставка грузов и химчистки — второй подзадачей",
             "status": "proposed", "custom_text": "", "task_id": ""},
        ],
    },
    # «Ждёт вас»: план уже согласован, пакет собран — видно ссылки и передачу.
    "t_5c8e4a02": {
        "state": "approved",
        "version": 4,
        "items": [
            {"id": "p1", "text": "Проверить график смен на неделю по кофейне и химчистке",
             "kind": "step", "status": "agreed", "needs_material": False, "thread": []},
            {"id": "p2", "text": "Свести заявки на грузоперевозки в один список с окнами времени",
             "kind": "step", "status": "agreed", "needs_material": False, "thread": []},
        ],
        "branches": [
            {"id": "b1", "title": "Смены — подзадачей для кофейни", "status": "accepted",
             "custom_text": "", "task_id": ""},
        ],
        "package": {"state": "approved", "built_at": 0,
                    "files": {"approved": "data/plan/smeny-plan.md",
                              "journal": "data/plan/smeny-zhurnal.md"}},
    },
}

#: Планы в памяти мок-сервера (по id задачи).
_STATE: dict[str, dict] = {}
#: Пакеты в памяти (по id задачи).
_PACKAGES: dict[str, dict] = {}


def _stamp() -> int:
    """Отметка времени для событий: секунды, «сейчас»."""
    return int(time.time())


def _recount(plan: dict) -> None:
    """Согласовано N из M — после каждого изменения (как считает сервер)."""
    items = plan.get("items") or []
    plan["total"] = len(items)
    plan["agreed"] = sum(1 for it in items if str(it.get("status")) == "agreed")


def _seed(rid: str) -> dict:
    """План задачи по умолчанию (копия: фикстуру не портим)."""
    raw = SEEDS.get(rid)
    if not raw:
        return {"state": "none", "version": 0, "agreed": 0, "total": 0, "items": [],
                "branches": [], "confirmed": False}
    plan = copy.deepcopy(raw)
    plan.pop("package", None)
    plan.setdefault("confirmed", False)
    _recount(plan)
    return plan


def plan_for(server, rid: str) -> dict:
    """План задачи из памяти мок-сервера (первый вызов сеет умолчание)."""
    key = str(rid or "")
    if key not in _STATE:
        _STATE[key] = _seed(key)
    return _STATE[key]


def package_for(server, rid: str) -> dict:
    """Пакет задачи: собранный в памяти или умолчание сида (форма B2)."""
    key = str(rid or "")
    if key in _PACKAGES:
        return _PACKAGES[key]
    seed = SEEDS.get(key) or {}
    pkg = seed.get("package")
    if isinstance(pkg, dict):
        return copy.deepcopy(pkg)
    return {"state": "none", "files": {"approved": "", "journal": ""}, "built_at": 0}


def _item(plan: dict, item_id: str):
    for it in plan.get("items") or []:
        if str(it.get("id")) == str(item_id):
            return it
    return None


def _branch(plan: dict, branch_id: str):
    for b in plan.get("branches") or []:
        if str(b.get("id")) == str(branch_id):
            return b
    return None


#: Ответ человека → новый статус пункта (контракт B1).
_STATUS = {"agree": "agreed", "disagree": "disputed", "material": "proposed",
           "discuss": "proposed"}


def plan_item(plan: dict, body: dict) -> dict:
    """Ответ человека по пункту: статус, событие треда, «нужен материал»."""
    response = str((body or {}).get("response") or "").strip().lower()
    if response not in _STATUS:
        return {"ok": False, "message": "Так ответить пункту нельзя: " + (response or "пусто")}
    item = _item(plan, (body or {}).get("item_id"))
    if item is None:
        return {"ok": False, "message": "Такого пункта в плане нет"}
    status = _STATUS[response]
    # «Не согласен» после ответа руководителя — пункт остаётся на обсуждении
    # (контракт B1: после ответа пункт «обсуждается»), поэтому статус спорного
    # не перебивается повторным «обсудить».
    if response in ("discuss", "material") and str(item.get("status")) == "disputed":
        status = "disputed"
    item["status"] = status
    if response == "material":
        item["needs_material"] = True
    text = str((body or {}).get("text") or "").strip()[:4000]
    files = [str(a) for a in ((body or {}).get("attachments") or []) if str(a).strip()][:30]
    thread = item.setdefault("thread", [])
    thread.append({"at": _stamp(), "by": BY_YOU, "kind": response, "text": text,
                   "attachments": files})
    item["updated_at"] = _stamp()
    plan["state"] = "discussing" if str(plan.get("state")) == "draft" else plan.get("state")
    _recount(plan)
    return {"ok": True, "action": "plan_item", "item_id": str(item.get("id")),
            "item_status": item["status"], "plan": plan, "updated_at": _stamp()}


def plan_approve(plan: dict, body: dict) -> dict:
    """Согласование: при спорных пунктах — только с явным `allow_disputed`."""
    state = str(plan.get("state"))
    if state not in ("draft", "discussing"):
        return {"ok": False, "message": "Этот план уже не согласовывается (состояние «%s»)" % state}
    disputed = [it for it in plan.get("items") or [] if str(it.get("status")) == "disputed"]
    allow = (body or {}).get("allow_disputed") is True
    if disputed and not allow:
        return {"ok": False, "needs_confirm": True, "disputed": len(disputed),
                "message": "В плане есть спорные пункты: %d" % len(disputed)}
    plan["state"] = "approved"
    plan["confirmed"] = bool(disputed and allow)
    _recount(plan)
    return {"ok": True, "action": "plan_approve", "state": plan["state"],
            "disputed": len(disputed), "plan": plan, "updated_at": _stamp()}


def plan_reopen(plan: dict) -> dict:
    """Вернуть план в обсуждение (из «согласован»/«передан»)."""
    if str(plan.get("state")) not in ("approved", "handed_over"):
        return {"ok": False, "message": "План ещё не согласован — возвращать нечего"}
    plan["state"] = "discussing"
    plan["confirmed"] = False
    return {"ok": True, "action": "plan_reopen", "state": plan["state"], "plan": plan}


def branch_decide(plan: dict, body: dict) -> dict:
    """Решение по ветке: «да» → accepted, «нет» → declined, текст → custom."""
    decision = str((body or {}).get("decision") or "").strip().lower()
    branch = _branch(plan, (body or {}).get("branch_id"))
    if branch is None:
        return {"ok": False, "message": "Такой ветки в плане нет"}
    if decision not in ("yes", "no", "custom"):
        return {"ok": False, "message": "Так решить ветку нельзя: " + (decision or "пусто")}
    text = str((body or {}).get("text") or "").strip()[:1200]
    if decision == "custom" and not text:
        return {"ok": False, "message": "Свой вариант — нужен текст"}
    branch["status"] = {"yes": "accepted", "no": "declined", "custom": "custom"}[decision]
    if decision == "custom":
        branch["custom_text"] = text
    return {"ok": True, "action": "branch_decide", "branch_id": str(branch.get("id")),
            "branch_status": branch["status"], "plan": plan}


def package_build(plan: dict, rid: str) -> dict:
    """Собрать «Утверждённый пакет»: только согласованное + журнал целиком."""
    if str(plan.get("state")) not in ("approved", "handed_over"):
        return {"ok": False, "message": "Пакет собирается из согласованного плана"}
    agreed = [it for it in plan.get("items") or [] if str(it.get("status")) == "agreed"]
    files = {"approved": "data/plan/%s-plan.md" % rid,
             "journal": "data/plan/%s-zhurnal.md" % rid}
    pkg = {"state": "approved", "built_at": _stamp(), "files": files,
           "agreed_items": len(agreed), "all_items": len(plan.get("items") or [])}
    _PACKAGES[str(rid)] = pkg
    return {"ok": True, "action": "package_build", "package": pkg}


def package_handover(plan: dict, rid: str, body: dict) -> dict:
    """Передать пакет в другую комнату: задача со ссылкой, работа НЕ запускается."""
    room = str((body or {}).get("room_id") or "").strip()[:32]
    if not room:
        return {"ok": False, "message": "Выберите комнату для передачи"}
    pkg = package_for(None, rid)
    if not (pkg.get("files") or {}).get("approved"):
        return {"ok": False, "message": "Сначала соберите пакет"}
    plan["state"] = "handed_over"
    task_id = "t_%08x" % ((int(time.time()) ^ abs(hash(rid))) & 0xFFFFFFFF)
    # Передача запоминается в пакете (как у B2): после перерисовки страницы
    # ссылка на задачу целевой комнаты не теряется.
    key = str(rid)
    stored = _PACKAGES.get(key) or copy.deepcopy(pkg)
    handovers = [h for h in stored.get("handovers") or [] if isinstance(h, dict)]
    if not any(h.get("room_id") == room for h in handovers):
        handovers.append({"room_id": room, "task_id": task_id, "at": _stamp()})
    stored["handovers"] = handovers
    stored["state"] = "handed_over"
    _PACKAGES[key] = stored
    return {"ok": True, "action": "package_handover", "room_id": room, "task_id": task_id,
            "package": stored, "state": plan["state"], "updated_at": _stamp()}


def attach(server, detail: dict) -> dict:
    """Положить план задачи в деталь (поле `plan` контракта волны 32)."""
    if not isinstance(detail, dict):
        return detail
    rid = str(detail.get("id") or "")
    detail["plan"] = plan_for(server, rid)
    return detail


def handle(server, method: str, path: str, query: dict, body: dict):
    """GET/Method-ветка мока; `None` — не наш маршрут."""
    path = str(path)
    if method == "GET":
        m = re.fullmatch(r"/api/requests/([A-Za-z0-9_.-]{1,64})/plan", path)
        if m:
            rid = m.group(1)
            return 200, {"plan": plan_for(server, rid), "root_id": rid, "at": int(time.time())}
        m = re.fullmatch(r"/api/requests/([A-Za-z0-9_.-]{1,64})/package", path)
        if m:
            rid = m.group(1)
            pkg = package_for(server, rid)
            return 200, {"package": pkg, "rid": rid,
                         "approved": str(pkg.get("state")) in ("approved", "handed_over")}
        return None
    if method != "POST":
        return None
    m = re.fullmatch(r"/api/requests/([A-Za-z0-9_.-]{1,64})/actions", path)
    if not m:
        return None
    action = str((body or {}).get("action") or "")
    if action not in ("plan_item", "plan_approve", "plan_reopen", "branch_decide",
                      "package_build", "package_handover"):
        return None
    rid = m.group(1)
    plan = plan_for(server, rid)
    if action == "plan_item":
        res = plan_item(plan, body or {})
    elif action == "plan_approve":
        res = plan_approve(plan, body or {})
    elif action == "plan_reopen":
        res = plan_reopen(plan)
    elif action == "branch_decide":
        res = branch_decide(plan, body or {})
    elif action == "package_build":
        res = package_build(plan, rid)
    else:
        res = package_handover(plan, rid, body or {})
    if res.get("ok"):
        return 200, res
    if res.get("needs_confirm"):
        from mock_core import ApiError
        raise ApiError(409, "conflict", res.get("message") or "Нужно подтверждение",
                       {"disputed": res.get("disputed"), "reason": "disputed"})
    from mock_core import ApiError
    raise ApiError(409, "conflict", res.get("message") or "Действие не выполнено",
                   {"reason": "plan"})
