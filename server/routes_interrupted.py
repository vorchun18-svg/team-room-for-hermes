"""HTTP-слой волны 38: прерванная работа (K4) и диагностика автозапусков (K6).

    GET  /api/rooms/{room}/interrupted  — что оборвалось в комнате (только чтение)
    POST /api/requests/{rid}/resume     — «Продолжить работу» (только по кнопке)
    GET  /api/rooms/{room}/autorun      — правила «замри» и состояние (read-only)
    GET  /api/autorun                   — те же правила без комнаты (для «Диагностики»)

Подключение одной строкой в ``server/app.py``::

    from server.routes_interrupted import install_interrupted_routes
    install_interrupted_routes(App, ROUTES)
"""
from __future__ import annotations

import re as _re
import time

try:  # пакетный и «плоский» импорт
    from . import autorun_policy as policy_mod
    from . import interrupted as interrupted_mod
    from .app_common import err
except ImportError:  # pragma: no cover
    import autorun_policy as policy_mod        # type: ignore
    import interrupted as interrupted_mod      # type: ignore
    from app_common import err                 # type: ignore

_ROOM = r"[a-z][a-z0-9_-]{1,31}"
_ROUTE_RID = r"t_[A-Za-z0-9_]+"

ROUTES = [
    ("GET", r"/api/rooms/(?P<room_id>" + _ROOM + r")/interrupted", "h_room_interrupted"),
    ("POST", r"/api/requests/(?P<rid>" + _ROUTE_RID + r")/resume", "h_request_resume"),
    ("GET", r"/api/rooms/(?P<room_id>" + _ROOM + r")/autorun", "h_room_autorun"),
    ("GET", r"/api/autorun", "h_autorun"),
]


class InterruptedRoutes:
    """Методы ``App`` для K4 и диагностики K6."""

    def h_room_interrupted(self, query, body, room_id):
        room = self._room(str(room_id or ""))
        data = interrupted_mod.collect(self.cfg, room)
        return 200, data, {"Cache-Control": "no-store"}

    def h_request_resume(self, query, body, rid):
        room, _rec = self._find_record(rid)
        try:
            res = interrupted_mod.resume(self.cfg, room, rid)
        except Exception as exc:  # noqa: BLE001 - доменные ошибки движка
            code = str(getattr(exc, "code", "") or "engine_error")
            message = str(getattr(exc, "message_ru", None) or getattr(exc, "message", None)
                          or str(exc))
            http = int(getattr(exc, "http_status", None) or 502)
            raise err(http, message, code, root_id=rid) from exc
        payload = {"ok": True, "action": "resume"}
        payload.update(res)
        return 200, payload, {"Cache-Control": "no-store"}

    def h_room_autorun(self, query, body, room_id):
        room = self._room(str(room_id or ""))
        payload = policy_mod.state_view(self.cfg, room)
        payload["at"] = int(time.time())
        return 200, payload, {"Cache-Control": "no-store"}

    def h_autorun(self, query, body):
        payload = {"rules": [dict(rule) for rule in policy_mod.RULES],
                   "external_action_rule": policy_mod.EXTERNAL_ACTION_RULE,
                   "min_gap_s": dict(policy_mod.MIN_GAP_S),
                   "max_per_reply": policy_mod.MAX_PER_REPLY,
                   "kinds": list(policy_mod.KINDS),
                   "at": int(time.time())}
        return 200, payload, {"Cache-Control": "no-store"}

    def w38_startup_interrupted(self):
        """Уведомления при старте сервера: «Работа прервалась: N» (без запуска работы)."""
        try:
            rooms = [room for room in self._rooms(include_archived=False)
                     if isinstance(room, dict) and not room.get("archived")]
        except Exception:  # noqa: BLE001 - старт важнее уведомления
            return {"sent": 0}
        return interrupted_mod.startup_notice(self.cfg, rooms, port=getattr(self, "port", None),
                                              log=getattr(self, "log", None))


def install_interrupted_routes(app_cls, routes: list) -> None:
    """Подключить K4/K6 к ``App``: методы + строки таблицы маршрутов."""
    for name, value in vars(InterruptedRoutes).items():
        if name.startswith("__") or not callable(value):
            continue
        setattr(app_cls, name, value)
    existing = {(method, pattern) for method, pattern, _handler in routes}
    for method, pattern, handler in ROUTES:
        if (method, pattern) in existing:
            continue
        routes.append((method, _re.compile(pattern), handler))
