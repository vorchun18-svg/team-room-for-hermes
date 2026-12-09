# -*- coding: utf-8 -*-
"""HTTP-хук K1 волны 36: ``reaction`` у сообщений человека в детали задачи.

Метод ``_reaction_view(room, rid, detail)`` зовётся из ``routes_read.h_request_get``
один раз на страницу задачи. Сбой поля не роняет страницу: у сообщений просто не
появится ``reaction`` (старый клиент этого и не ждёт).
"""
from __future__ import annotations

try:                                    # пакетный и «плоский» импорт
    from . import reaction as reaction_mod
except ImportError:                     # pragma: no cover
    import reaction as reaction_mod     # type: ignore


class ReactionRoutes:
    """Метод ``App`` для реакции руководителя на сообщение человека (K1)."""

    def _reaction_view(self, room: dict, rid: str, detail: dict) -> None:
        if not isinstance(detail, dict):
            return
        try:
            reaction_mod.attach(self.cfg, room, rid, detail)
        except Exception as exc:        # noqa: BLE001 - поле вторично для страницы
            self.log.warning("реакция руководителя %s: %s" % (rid, exc))
            detail.setdefault("last_reaction_at", None)


def install_reaction_routes(app_cls, routes: list) -> None:
    """Подключить метод к ``App`` (своих маршрутов у K1 нет)."""
    for name, value in vars(ReactionRoutes).items():
        if name.startswith("__") or not callable(value):
            continue
        setattr(app_cls, name, value)
