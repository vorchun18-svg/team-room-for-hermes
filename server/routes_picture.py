"""HTTP «Свод-картина» (волна 33, пакет S2; контракт K2) — миксин для ``App``.

Что отдаёт
----------
* ``GET /api/requests/{rid}/picture`` — картина отдельно (``{picture, root_id, at}``);
* поле ``picture`` в ``GET /api/requests/{rid}`` (ставит ``_picture_view`` из
  ``routes_read``), чтобы клиент не делал второй заход на страницу задачи;
* ``GET /api/requests/{rid}/files-check`` — чистота итоговых файлов из разрешённых
  каталогов: ``{items: [{path, allowed, clean, size, issues, details}], checked,
  clean, dirty, unchecked}``. Пусто — не ошибка: ``items: []``.

Действие ``picture_request`` живёт в общем месте — ``POST /api/requests/{rid}/actions``
(разбор — ``_picture_action`` здесь): просьба руководителю собрать картину из уже
готовых файлов. Отправка — общим механизмом K3 (``server/svod_feedback.py``), а
пока его нет — обычным сообщением от человека в карточку задачи; очередь
``data/state/svod-feedback/`` этот пакет не пишет.

Модели не вызываются, в доску ничего не пишется (кроме сообщения по нажатию).
"""
from __future__ import annotations

import re as _re
import time

try:  # пакетный и «плоский» импорт
    from . import picture as picture_mod
    from .app_common import card_metadata, err
except ImportError:  # pragma: no cover
    import picture as picture_mod                   # type: ignore
    from app_common import card_metadata, err       # type: ignore

_ROUTE_RID = r"t_[A-Za-z0-9_]+"

ROUTES = [
    ("GET", r"/api/requests/(?P<rid>" + _ROUTE_RID + r")/picture", "h_picture_get"),
    ("GET", r"/api/requests/(?P<rid>" + _ROUTE_RID + r")/files-check", "h_files_check"),
]

#: Действия картины (принимаются ``/api/requests/{rid}/actions``).
PICTURE_ACTIONS = ("picture_request",)


def _paths_from(query) -> list[str]:
    """Пути из ``?path=`` и ``?paths=a|b,c``: только строки, без пустых."""
    raw: list[str] = []
    for key in ("path", "paths"):
        value = query.get(key) if hasattr(query, "get") else None
        if isinstance(value, str) and value.strip():
            raw.append(value)
        elif isinstance(value, (list, tuple)):
            raw.extend(str(v) for v in value if str(v or "").strip())
    out: list[str] = []
    for chunk in raw:
        for part in _re.split(r"[|,]", chunk):
            part = part.strip()
            if part:
                out.append(part)
    return out


class PictureRoutes:
    """Методы ``App`` для картины свода и проверки чистоты файлов."""

    # --- чтение -----------------------------------------------------------
    def h_picture_get(self, query, body, rid):
        room, rec = self._find_record(rid)
        picture = picture_mod.view(self.cfg, room, rid,
                                   meta=card_metadata(self, room, rid, rec))
        picture_mod.mark_key_files(self.cfg, room, picture)
        # W38 K7: картина несёт исполнение из карточек (как и деталь задачи).
        try:
            projects_mod = self.mod("projects")
            picture["execution"] = projects_mod.execution_for(self.cfg, room, rid)
        except Exception:  # noqa: BLE001 - исполнение вторично для картины
            pass
        return 200, {"picture": picture, "root_id": rid, "at": int(time.time())}, \
            {"Cache-Control": "no-store"}

    def h_files_check(self, query, body, rid):
        room, rec = self._find_record(rid)
        picture = picture_mod.view(self.cfg, room, rid,
                                   meta=card_metadata(self, room, rid, rec))
        paths = _paths_from(query or {})
        result = picture_mod.files_check(self.cfg, room, paths=paths, picture=picture)
        result.update({"root_id": rid, "requested": len(paths)})
        return 200, result, {"Cache-Control": "no-store"}

    def _picture_view(self, room: dict, rid: str, rec: dict, detail: dict) -> None:
        """Поле ``picture`` в деталях задачи. Сбой страницу не роняет."""
        if not isinstance(detail, dict):
            return
        try:
            picture_mod.attach(self.cfg, room, rec, detail)
            # W38 K7: исполнение из карточек — и в данные картины.
            if isinstance(detail.get("execution"), dict):
                detail.setdefault("picture", {})["execution"] = detail["execution"]
        except Exception as exc:                # noqa: BLE001 - картина вторична для страницы
            self.log.warning("картина свода %s: %s" % (rid, exc))
            detail.setdefault("picture", picture_mod.empty_view())

    # --- действия ---------------------------------------------------------
    def _picture_action(self, room: dict, rec: dict, rid: str, body: dict, action: str):
        """``picture_request``: просьба руководителю собрать картину из готовых данных."""
        body = body if isinstance(body, dict) else {}
        if action != "picture_request":         # pragma: no cover - маршрут не наш
            raise err(400, "Неизвестное действие картины", action=action)
        force = body.get("force")
        if force is not None and not isinstance(force, bool):
            raise err(400, "force: true или false", field="force")
        result = picture_mod.request_picture(self.cfg, room, rid, force=bool(force))
        payload = {"ok": bool(result.get("ok")), "action": action, "root_id": rid}
        payload.update({k: v for k, v in result.items() if k != "ok"})
        return 200, payload, {"Cache-Control": "no-store"}


def install_picture_routes(app_cls, routes: list) -> None:
    """Подключить картину свода к ``App``: методы + строки таблицы маршрутов."""
    for name, value in vars(PictureRoutes).items():
        if name.startswith("__") or not callable(value):
            continue
        setattr(app_cls, name, value)
    existing = {(method, pattern) for method, pattern, _handler in routes}
    for method, pattern, handler in ROUTES:
        if (method, pattern) in existing:
            continue
        routes.append((method, _re.compile(pattern), handler))
