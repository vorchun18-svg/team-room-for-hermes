"""HTTP «План задачи» (волна 32, пакет B1) — миксин для ``App``.

Что отдаёт
----------
* ``GET /api/requests/{rid}/plan`` — план задачи в форме общего контракта волны 32:
  ``{state, version, agreed, total, items[], branches[]}`` (+ служебные поля).
* поле ``plan`` в ``GET /api/requests/{rid}`` (ставит ``_plan_view`` из
  ``routes_read``), чтобы клиент не делал второй заход на страницу задачи.

Действия живут в общем месте — ``POST /api/requests/{rid}/actions``
(``server/routes_write.py::h_request_actions``): ``plan_item``, ``plan_approve``,
``plan_reopen``, ``branch_decide``. Здесь только их разбор и отказы по-русски.

Модуль ``server/plan.py`` — это КАРТА ПРОЕКТА (волна 9), к плану задачи отношения
не имеет; смешивать их нельзя.
"""
from __future__ import annotations

import re as _re
import time

try:  # пакетный и «плоский» импорт
    from . import task_plan as plan_mod
    from .app_common import card_metadata, err
except ImportError:  # pragma: no cover
    import task_plan as plan_mod            # type: ignore
    from app_common import err              # type: ignore

_ROUTE_RID = r"t_[A-Za-z0-9_]+"

ROUTES = [
    ("GET", r"/api/requests/(?P<rid>" + _ROUTE_RID + r")/plan", "h_task_plan_get"),
]

#: Действия плана (принимаются ``/api/requests/{rid}/actions``).
PLAN_ACTIONS = ("plan_item", "plan_approve", "plan_reopen", "branch_decide")


def _fail(exc) -> Exception:
    """Отказ домена → ошибка API с русским текстом и машинным кодом."""
    return err(int(getattr(exc, "http", 400) or 400), str(getattr(exc, "message", exc)),
               str(getattr(exc, "code", "") or "bad_request"),
               **dict(getattr(exc, "detail", {}) or {}))


def _str_field(body: dict, name: str, required: bool = True) -> str:
    value = body.get(name)
    if value is None and not required:
        return ""
    if not isinstance(value, str) or not value.strip():
        raise err(400, "Поле %s должно быть непустой строкой" % name, field=name)
    return value


def _opt_text(body: dict, name: str = "text") -> str:
    value = body.get(name)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise err(400, "Поле %s должно быть строкой" % name, field=name)
    return value


class TaskPlanRoutes:
    """Методы ``App`` для «Плана задачи»."""

    # --- чтение -----------------------------------------------------------
    def h_task_plan_get(self, query, body, rid):
        room, rec = self._find_record(rid)
        try:
            plan = plan_mod.view(self.cfg, room, rid,
                                 meta=card_metadata(self, room, rid, rec))
        except plan_mod.PlansError as exc:
            raise _fail(exc) from exc
        return 200, {"plan": plan, "root_id": rid, "at": int(time.time())}, \
            {"Cache-Control": "no-store"}

    def _plan_view(self, room: dict, rid: str, rec: dict, detail: dict) -> None:
        """Поле ``plan`` в деталях задачи. Сбой страницу не роняет."""
        if not isinstance(detail, dict):
            return
        try:
            plan_mod.attach(self.cfg, room, rec, detail)
        except Exception as exc:             # noqa: BLE001 - план вторичен для страницы
            self.log.warning("план задачи %s: %s" % (rid, exc))
            detail.setdefault("plan", {"state": "none", "version": 0, "agreed": 0,
                                       "total": 0, "items": [], "branches": []})

    # --- действия ---------------------------------------------------------
    def _plan_action(self, room: dict, rec: dict, rid: str, body: dict, action: str):
        """Разбор тела и вызов домена; отказы — по-русски, 4xx вместо 5xx."""
        body = body if isinstance(body, dict) else {}
        try:
            if action == "plan_item":
                result = plan_mod.item_response(
                    self.cfg, room, rid,
                    item_id=_str_field(body, "item_id"),
                    response=_str_field(body, "response"),
                    text=_opt_text(body),
                    attachments=body.get("attachments"))
            elif action == "plan_approve":
                allow = body.get("allow_disputed")
                if allow is not None and not isinstance(allow, bool):
                    raise err(400, "allow_disputed: true или false", field="allow_disputed")
                result = plan_mod.approve(self.cfg, room, rid, bool(allow))
            elif action == "plan_reopen":
                result = plan_mod.reopen(self.cfg, room, rid, _opt_text(body))
            elif action == "branch_decide":
                result = plan_mod.branch_decide(
                    self.cfg, room, rid,
                    branch_id=_str_field(body, "branch_id"),
                    decision=_str_field(body, "decision"),
                    text=_opt_text(body))
            else:                             # pragma: no cover - маршрут не наш
                raise err(400, "Неизвестное действие плана", action=action)
        except plan_mod.PlansError as exc:
            raise _fail(exc) from exc
        payload = {"root_id": rid}
        payload.update(result)
        return 200, payload, {"Cache-Control": "no-store"}


def install_task_plan_routes(app_cls, routes: list) -> None:
    """Подключить «План задачи» к ``App``: методы + строки таблицы маршрутов."""
    for name, value in vars(TaskPlanRoutes).items():
        if name.startswith("__") or not callable(value):
            continue
        setattr(app_cls, name, value)
    existing = {(method, pattern) for method, pattern, _handler in routes}
    for method, pattern, handler in ROUTES:
        if (method, pattern) in existing:
            continue
        routes.append((method, _re.compile(pattern), handler))
