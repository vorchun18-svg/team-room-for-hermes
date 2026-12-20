"""HTTP «ТЗ и итоговая сверка» (волна 33, пакет S1) — миксин для ``App``.

Что отдаёт
----------
* ``GET /api/requests/{rid}/spec`` — ТЗ в форме контракта K1: состояние, версия,
  цель, результаты, пункты-критерии со статусами и отметками сверки, история
  версий, итоговая сверка ``final_check``.
* поле ``spec`` (сводное ``{state, version, passed, total}``) в
  ``GET /api/requests/{rid}`` — клиент не делает второй заход на страницу.

Действия — в общем месте ``POST /api/requests/{rid}/actions``
(``server/routes_write.py::h_request_actions``): ``spec_comment``,
``spec_approve``, ``spec_reopen``. Здесь только разбор тела и отказы по-русски.

Хук автоматики: при сборке деталей задачи зовётся ``server/final_check.py`` —
карточка критика «Итоговая сверка с ТЗ» по правилам K1 (grace, не чаще 1 раза
за 30 минут, идемпотентный ключ). Сбой хука страницу не роняет.
"""
from __future__ import annotations

import re as _re
import time

try:  # пакетный и «плоский» импорт
    from . import final_check as auto_mod
    from . import task_spec as spec_mod
    from .app_common import card_metadata, err
except ImportError:  # pragma: no cover
    import final_check as auto_mod           # type: ignore
    import task_spec as spec_mod             # type: ignore
    from app_common import card_metadata, err  # type: ignore

_ROUTE_RID = r"t_[A-Za-z0-9_]+"

ROUTES = [
    ("GET", r"/api/requests/(?P<rid>" + _ROUTE_RID + r")/spec", "h_task_spec_get"),
]

#: Действия ТЗ (принимаются ``/api/requests/{rid}/actions``).
SPEC_ACTIONS = ("spec_comment", "spec_approve", "spec_reopen")


def _fail(exc) -> Exception:
    """Отказ домена → ошибка API с русским текстом и машинным кодом."""
    return err(int(getattr(exc, "http", 400) or 400), str(getattr(exc, "message", exc)),
               str(getattr(exc, "code", "") or "bad_request"),
               **dict(getattr(exc, "detail", {}) or {}))


def _opt_text(body: dict, name: str = "text") -> str:
    value = body.get(name)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise err(400, "Поле %s должно быть строкой" % name, field=name)
    return value


class TaskSpecRoutes:
    """Методы ``App`` для «ТЗ и итоговой сверки»."""

    # --- чтение -----------------------------------------------------------
    def h_task_spec_get(self, query, body, rid):
        room, rec = self._find_record(rid)
        try:
            spec = spec_mod.view(self.cfg, room, rid,
                                meta=card_metadata(self, room, rid, rec))
        except spec_mod.SpecError as exc:
            raise _fail(exc) from exc
        return 200, {"spec": spec, "root_id": rid, "at": int(time.time())}, \
            {"Cache-Control": "no-store"}

    def _spec_view(self, room: dict, rid: str, rec: dict, detail: dict) -> None:
        """Поле ``spec`` в деталях задачи. GET — чистое чтение: итоговая сверка
        здесь НЕ запускается (1.18.0, часть A3): только смена ТЗ (сторож) или кнопка.
        """
        if not isinstance(detail, dict):
            return
        try:
            spec_mod.attach(self.cfg, room, rid, detail)
        except Exception as exc:             # noqa: BLE001 - ТЗ вторично для страницы
            self.log.warning("ТЗ задачи %s: %s" % (rid, exc))
            detail.setdefault("spec", {"state": "none", "version": 0,
                                       "passed": 0, "total": 0})

    # --- действия ---------------------------------------------------------
    def _spec_action(self, room: dict, rec: dict, rid: str, body: dict, action: str):
        """Разбор тела и вызов домена; отказы — по-русски, 4xx вместо 5xx."""
        body = body if isinstance(body, dict) else {}
        try:
            if action == "spec_comment":
                result = spec_mod.comment(self.cfg, room, rid,
                                          text=_opt_text(body),
                                          attachments=body.get("attachments"))
            elif action == "spec_approve":
                allow = body.get("allow_disputed")
                if allow is not None and not isinstance(allow, bool):
                    raise err(400, "allow_disputed: true или false", field="allow_disputed")
                result = spec_mod.approve(self.cfg, room, rid, bool(allow))
            elif action == "spec_reopen":
                result = spec_mod.reopen(self.cfg, room, rid, _opt_text(body))
            else:                             # pragma: no cover - маршрут не наш
                raise err(400, "Неизвестное действие ТЗ", action=action)
        except spec_mod.SpecError as exc:
            if str(getattr(exc, "code", "")) == "open_items":
                # W34-C1 (K3): список открытых пунктов — И в понятном тексте, И полем
                # верхнего уровня (клиент не обязан лезть в detail).
                detail = dict(getattr(exc, "detail", {}) or {})
                return 400, {"error": {"code": "open_items",
                                       "message": str(getattr(exc, "message", exc)),
                                       "detail": detail},
                             "open_items": detail.get("open_items") or [],
                             "count": int(detail.get("count") or 0)}, \
                    {"Cache-Control": "no-store"}
            raise _fail(exc) from exc
        payload = {"root_id": rid}
        payload.update(result)
        return 200, payload, {"Cache-Control": "no-store"}

    def _final_check_action(self, room: dict, rec: dict, rid: str, body: dict):
        """1.18.0 (A3): кнопка «Итоговая сверка сейчас» — единственный ручной запуск.

        GET страницы карточки НЕ создаёт. Ключ (rid, версия ТЗ, hash(пунктов))
        не даёт плодить сверки на каждый свод; force=True обходит дубль и частоту.
        """
        detail = {}
        try:
            detail = self._detail(room, rid, rec.get("extra_cards") or [])
        except Exception:  # noqa: BLE001 - сверка возьмёт ТЗ сама
            detail = {}
        try:
            result = auto_mod.tick(self.cfg, room, rid, detail=detail,
                                   thread=detail.get("thread") if isinstance(detail, dict) else None,
                                   force=True)
        except Exception as exc:  # noqa: BLE001 - понятная ошибка вместо 500
            return 200, {"ok": False, "action": "final_check_run", "root_id": rid,
                         "scheduled": False, "reason": "error", "error": str(exc)[:200]}, \
                {"Cache-Control": "no-store"}
        ok = bool(result.get("scheduled"))
        payload = {"ok": ok, "action": "final_check_run", "root_id": rid}
        payload.update(result)
        if ok:
            payload["message"] = "Итоговая сверка поставлена в работу."
        else:
            payload["message"] = {
                "no_items": "В ТЗ нет пунктов-критериев — сверять нечего.",
                "engine_error": "Не удалось создать карточку сверки: " + str(result.get("error") or ""),
            }.get(str(result.get("reason") or ""),
                  "Сверка не запущена: " + str(result.get("reason") or "причина неизвестна"))
        return 200, payload, {"Cache-Control": "no-store"}


def install_spec_routes(app_cls, routes: list) -> None:
    """Подключить «ТЗ и итоговую сверку» к ``App``: методы + строки маршрутов."""
    for name, value in vars(TaskSpecRoutes).items():
        if name.startswith("__") or not callable(value):
            continue
        setattr(app_cls, name, value)
    existing = {(method, pattern) for method, pattern, _handler in routes}
    for method, pattern, handler in ROUTES:
        if (method, pattern) in existing:
            continue
        routes.append((method, _re.compile(pattern), handler))
