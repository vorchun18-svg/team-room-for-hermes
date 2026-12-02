# -*- coding: utf-8 -*-
"""HTTP волны 34, пакет C1: имя владельца и поля K3 в детали задачи.

* ``GET /api/settings/owner`` — ``{viewer: {id:"mikhail", name}}``;
* ``PUT|POST /api/settings/owner`` и действие ``set_owner_name {name}`` —
  меняется только подпись, внутренний id ``mikhail`` не трогается (Д79);
* ``_delivery_view(room, rid, rec, detail)`` — ``delivery`` у сообщений,
  ``activity`` и ``viewer`` в детали (K3). Зовётся один раз на страницу задачи
  из ``routes_read.h_request_get``; сбой полей страницу не роняет.
"""
from __future__ import annotations

import time

try:                                            # пакетный и «плоский» импорт
    from . import delivery as delivery_mod
    from .app_common import err
except ImportError:                             # pragma: no cover
    import delivery as delivery_mod             # type: ignore
    from app_common import err                  # type: ignore

ROUTES = [
    ("GET", r"/api/settings/owner", "h_owner_get"),
    ("POST", r"/api/settings/owner", "h_owner_set"),
    ("PUT", r"/api/settings/owner", "h_owner_set"),
]


class DeliveryRoutes:
    """Методы ``App`` для доставки ввода и подписи владельца."""

    def h_owner_get(self, query, body):
        return 200, {"viewer": delivery_mod.owner(self.cfg), "at": int(time.time())}, \
            {"Cache-Control": "no-store"}

    def h_owner_set(self, query, body):
        body = body if isinstance(body, dict) else {}
        try:
            payload = delivery_mod.set_owner(self.cfg, body.get("name"))
        except ValueError as exc:
            raise err(400, str(exc), code="bad_name", field="name")
        return 200, payload, {"Cache-Control": "no-store"}

    def _owner_action(self, body: dict, action: str = "set_owner_name"):
        """Действие ``set_owner_name`` в общем ``/api/requests/{rid}/actions``."""
        body = body if isinstance(body, dict) else {}
        try:
            payload = delivery_mod.set_owner(self.cfg, body.get("name"))
        except ValueError as exc:
            raise err(400, str(exc), code="bad_name", field="name")
        payload["action"] = action
        return 200, payload, {"Cache-Control": "no-store"}

    def _delivery_view(self, room: dict, rid: str, rec: dict, detail: dict) -> None:
        """K3: статусы доставки у сообщений человека, «идёт работа», имя владельца."""
        if not isinstance(detail, dict):
            return
        try:
            delivery_mod.attach(self.cfg, room, rid, detail)
        except Exception as exc:                # noqa: BLE001 - поля вторичны для страницы
            self.log.warning("доставка ввода %s: %s" % (rid, exc))
            detail.setdefault("activity", {"state": "idle", "label": "", "steps_total": 0,
                                           "steps_done": 0, "since": 0, "cards": []})
            detail.setdefault("viewer", {"id": delivery_mod.OWNER_ID,
                                         "name": delivery_mod.DEFAULT_NAME})


def install_delivery_routes(app_cls, routes: list) -> None:
    """Подключить методы и маршруты настроек владельца к ``App``."""
    for name, value in vars(DeliveryRoutes).items():
        if name.startswith("__") or not callable(value):
            continue
        setattr(app_cls, name, value)
    existing = {(method, pattern) for method, pattern, _handler in routes}
    import re as _re
    for method, pattern, handler in ROUTES:
        if (method, _re.compile(pattern)) in existing:
            continue
        routes.append((method, _re.compile(pattern), handler))
