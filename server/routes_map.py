# -*- coding: utf-8 -*-
"""HTTP-ручка «Карта задачи» (W32-D, дефект 39, docs/API.md §КАРТА-ЗАДАЧИ).

Подключение — одним блоком в ``server/app.py``::

    from server.routes_map import install_map_routes
    install_map_routes(App, ROUTES)

Что здесь:

* ``GET /api/requests/{id}/map`` → ``{nodes, edges, counts, total, empty}``.
  Граф строит ``server/task_map.build_map`` из уже прочитанной детали задачи:
  модели не вызываются, запись не делается.
* ``_map_view(room, detail)`` — необязательный ключ ``map`` в детали задачи для
  тех, кому нужен граф без второго обращения; по умолчанию он НЕ кладётся,
  чтобы страница задачи оставалась лёгкой.

Ошибка чтения задачи отдаётся точной причиной (404 «задача не найдена»,
502 «движок не отдал данные») — общей формулировки не бывает.
"""
from __future__ import annotations

import re as _re

try:                                     # пакетный и «плоский» импорт
    from . import http_util
    from .http_util import ApiError
except ImportError:                      # pragma: no cover
    import http_util                     # type: ignore
    from http_util import ApiError       # type: ignore

ROUTES = [
    ("GET", r"/api/requests/(?P<rid>t_[0-9a-f]{8})/map", "h_task_map"),
]

#: Имена, под которыми пакет плана (B1) может отдать план задачи.
_PLAN_ATTRS = ("load", "plan", "plan_for", "detail_plan", "get_plan")


class MapRoutes:
    """Хендлеры карты задачи (``self`` — экземпляр ``server.app.App``)."""

    def _map_plan(self, room: dict, rid: str, detail: dict):
        """План задачи по контракту волны 32 (``items``/``branches``), если он есть.

        Сначала — ключ ``plan`` в детали (так договорились пакеты B1/C1/D).
        Пока пакета B1 в дереве нет, модуль ``task_plan`` не загрузится — это не
        ошибка: карта строится из этапов, вопросов, решений и файлов.
        """
        plan = detail.get("plan") if isinstance(detail, dict) else None
        if isinstance(plan, dict) and isinstance(plan.get("items"), list):
            return plan
        if not self._has_mod("task_plan"):
            return None
        try:
            mod = self.mod("task_plan")
        except ApiError:
            return None
        for attr in _PLAN_ATTRS:
            func = getattr(mod, attr, None)
            if not callable(func):
                continue
            for args in ((self.cfg, room.get("id"), rid), (self.cfg, room, rid), (rid,)):
                try:
                    result = func(*args)
                except TypeError:
                    continue
                except Exception:            # noqa: BLE001 — план вторичен для карты
                    break
                if isinstance(result, dict):
                    inner = result.get("plan") if isinstance(result.get("plan"), dict) else result
                    if isinstance(inner, dict) and isinstance(inner.get("items"), list):
                        return inner
                break
        return None

    def _map_picture(self, room: dict, rid: str, detail: dict):
        """Картина результата (K2), если пакет S2 уже положил её в деталь.

        Сначала — ключ ``picture`` в детали. Пока модуля ``picture`` нет, это не
        ошибка: карта строится из дерева задачи (``source: tree``). Модуль
        вызывается только если он есть и вернул словарь с непустым ``blocks``.
        """
        picture = detail.get("picture") if isinstance(detail, dict) else None
        if isinstance(picture, dict) and isinstance(picture.get("blocks"), list):
            return picture
        if not self._has_mod("picture"):
            return None
        try:
            mod = self.mod("picture")
        except ApiError:
            return None
        for attr in ("picture_for", "for_request", "view", "load", "read", "build", "get"):
            func = getattr(mod, attr, None)
            if not callable(func):
                continue
            for args in ((self.cfg, room.get("id"), rid), (self.cfg, room, rid), (rid,)):
                try:
                    result = func(*args)
                except TypeError:
                    continue
                except Exception:            # noqa: BLE001 — картина вторична для карты
                    break
                inner = result.get("picture") if isinstance(result, dict) \
                    and isinstance(result.get("picture"), dict) else result
                if isinstance(inner, dict) and isinstance(inner.get("blocks"), list) \
                        and inner.get("blocks"):
                    return inner
                break
        return None

    def h_task_map(self, query, body, rid):
        """GET /api/requests/{id}/map — узлы и связи задачи.

        Раскладка считается на сервере (K4) и кешируется по отпечатку данных.
        ``ETag`` = отпечаток: при неизменных данных ответ 304 без тела, клиент
        не перерисовывает схему (дефект 63).
        """
        room, rec = self._find_record(rid)
        try:
            detail = self._detail(room, rid, rec.get("extra_cards"), rec.get("critic"),
                                  rec.get("answers"))
        except ApiError:
            raise
        except Exception as exc:             # noqa: BLE001 — движок недоступен
            self.log.error("карта задачи %s" % rid, exc)
            raise ApiError(502, "Движок не отдал данные задачи — карту построить нельзя",
                           detail={"rid": rid}) from exc
        plan = self._map_plan(room, rid, detail)
        # Пакет S2 кладёт картину в деталь своей ручкой; если она подключена —
        # берём тот же вид, что видит страница, а не собираем второй раз.
        picture_view = getattr(self, "_picture_view", None)
        if callable(picture_view):
            try:
                picture_view(room, rid, rec, detail)
            except Exception as exc:         # noqa: BLE001 — картина вторична
                self.log.warning("картина для карты %s: %s" % (rid, exc))
        picture = self._map_picture(room, rid, detail)
        payload = self.mod("task_map").build_map(detail, rid=rid, plan=plan,
                                                 picture=picture)
        etag = http_util.etag_of(http_util.json_bytes(payload))
        return 200, payload, {"Cache-Control": "no-cache", "ETag": etag}

    def _map_view(self, room: dict, detail: dict) -> None:
        """Ключ ``map`` в детали задачи — по требованию (``map`` в ``?include=``)."""
        if not isinstance(detail, dict):
            return
        try:
            detail["map"] = self.mod("task_map").build_map(
                detail, rid=detail.get("id"), plan=self._map_plan(room, detail.get("id"), detail),
                picture=self._map_picture(room, detail.get("id"), detail))
        except Exception as exc:             # noqa: BLE001 — карта вторична
            self.log.warning("карта задачи %s: %s" % (detail.get("id"), exc))


def install_map_routes(app_cls, routes: list) -> None:
    """Подключить карту к ``App``: методы миксина + строки маршрутов."""
    for name, value in vars(MapRoutes).items():
        if name.startswith("__") or not callable(value):
            continue
        if not hasattr(app_cls, name):
            setattr(app_cls, name, value)
    existing = {(method, pattern.pattern) for method, pattern, _handler in routes}
    for method, pattern, handler in ROUTES:
        if (method, pattern) in existing:
            continue
        routes.append((method, _re.compile(pattern), handler))


__all__ = ["ROUTES", "MapRoutes", "install_map_routes"]
