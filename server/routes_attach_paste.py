"""HTTP-маршрут вставки из буфера (W34-D2, контракт K4).

``POST /api/attachments/paste`` — тело ``{room, rid, name, mime, data_base64}``,
ответ ``{ok, path, name, size, mime, kind}``. Разбор и запись —
``server/attachments_paste.py``; здесь только маршрут, политика тела и перевод
ошибок в человеческий текст.

Тело — JSON с base64, поэтому лимит тела выше 20 МБ: base64 добавляет ~4/3.
Сам предел содержимого (20 МБ) проверяет модуль.

Подключение — в ``server/app.py``::

    from server.routes_attach_paste import install_attach_paste_routes

    install_attach_paste_routes(App, ROUTES)

и одна строка политики тела в ``App.body_policy`` (``paste_body_policy``).
"""
from __future__ import annotations

import re as _re

try:  # пакетный и «плоский» импорт
    from .app_common import err
    from .http_util import ApiError
except ImportError:  # pragma: no cover
    from app_common import err           # type: ignore
    from http_util import ApiError       # type: ignore

PASTE_PATH = "/api/attachments/paste"
ROUTES = [
    ("POST", r"/api/attachments/paste", "h_attach_paste"),
]

#: 20 МБ в base64 — ~27,3 МБ; запас на JSON и имя.
PASTE_MAX_BODY = 30 * 1024 * 1024


def paste_body_policy(path: str | None = None) -> dict:
    """Политика тела для вставки: 30 МиБ JSON (20 МБ содержимого + base64)."""
    if str(path or "") == PASTE_PATH:
        return {
            "limit": PASTE_MAX_BODY,
            "code": "paste_too_big",
            "message": "Вставленное больше 20 МБ — уменьшите картинку или прикрепите файл скрепкой",
        }
    return {}


class AttachPasteRoutes:
    """Обработчик ``POST /api/attachments/paste`` (``self`` — ``server.app.App``)."""

    def h_attach_paste(self, query, body):
        """Сохранить вставленную картинку или файл в каталог данных приложения."""
        payload = body if isinstance(body, dict) else {}
        room = str(payload.get("room") or "").strip()
        if not room:
            raise err(400, "Не указана комната — вставка не сохранена",
                      code="room_required", field="room")
        # Комната должна существовать: иначе появится папка-сирота.
        self._room(room)
        mod = self.mod("attachments_paste")
        try:
            result = mod.save(
                self.cfg.data_dir, room, payload.get("data_base64"),
                name=str(payload.get("name") or ""),
                mime=str(payload.get("mime") or ""),
                rid=str(payload.get("rid") or ""),
            )
            return 200, result, {}
        except Exception as exc:  # noqa: BLE001 - ошибки модуля уже человеческие
            if hasattr(exc, "code") and hasattr(exc, "status"):
                detail = dict(getattr(exc, "detail", {}) or {})
                detail.setdefault("code", str(exc.code))
                raise ApiError(int(exc.status), str(getattr(exc, "message", "") or "Вставка не сохранена"),
                               detail=detail) from exc
            self.log.error("attach paste %s" % room, exc)
            raise ApiError(500, "Не удалось сохранить вставленное — повторите ещё раз",
                           detail={"room": room}) from exc


def install_attach_paste_routes(app_cls, routes: list) -> None:
    """Подключить маршрут вставки к ``App``: методы миксина + строка маршрута."""
    for name, value in vars(AttachPasteRoutes).items():
        if name.startswith("__") or not callable(value):
            continue
        if not hasattr(app_cls, name):
            setattr(app_cls, name, value)
    existing = {(method, pattern.pattern) for method, pattern, _handler in routes}
    for method, pattern, handler in ROUTES:
        if (method, pattern) in existing:
            continue
        routes.append((method, _re.compile(pattern), handler))
