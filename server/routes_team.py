# -*- coding: utf-8 -*-
"""HTTP K3 волны 36: ``GET /api/team/capabilities`` — возможности участников.

Только чтение ``config.yaml`` профилей (``server/team_capabilities.py``).
Необязательный ``?room=<id>`` сужает список до состава одной комнаты.
Ошибки чтения профиля не роняют ответ: профиль получает ``enabled:false``
и причину «настройки не прочитаны».
"""
from __future__ import annotations

import re as _re

try:                                            # пакетный и «плоский» импорт
    from . import team_capabilities as caps_mod
except ImportError:                             # pragma: no cover
    import team_capabilities as caps_mod        # type: ignore

ROUTES = [
    ("GET", r"/api/team/capabilities", "h_team_capabilities"),
]


class TeamRoutes:
    """Методы ``App`` для экрана «Команда → возможности»."""

    def h_team_capabilities(self, query, body):
        room = ""
        if isinstance(query, dict):
            raw = query.get("room") or query.get("room_id")
            if isinstance(raw, list):
                raw = raw[0] if raw else ""
            room = str(raw or "").strip()
        payload = caps_mod.capabilities(self.cfg, room or None)
        return 200, payload, {"Cache-Control": "no-store"}


def install_team_routes(app_cls, routes: list) -> None:
    """Подключить методы и маршрут к ``App``."""
    for name, value in vars(TeamRoutes).items():
        if name.startswith("__") or not callable(value):
            continue
        setattr(app_cls, name, value)
    existing = {(method, pattern) for method, pattern, _handler in routes}
    for method, pattern, handler in ROUTES:
        if (method, _re.compile(pattern)) in existing:
            continue
        routes.append((method, _re.compile(pattern), handler))
