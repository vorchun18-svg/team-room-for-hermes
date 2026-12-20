"""HTTP шкалы важности и доверия руководителю (волна 39, 1.17.0).

Маршруты:

* ``GET  /api/rooms/{id}/decision-trust`` — шкала комнаты, критерии важности и
  примеры «что попадёт к вам / что решит руководитель» на открытых пунктах
  (числа считаются сервером по последним активным задачам комнаты, без записи);
* ``POST /api/rooms/{id}/decision-trust {level: 0…4}`` — сохранить шкалу комнаты;
* ``POST /api/requests/{rid}/decision-trust {level: 0…4|null}`` — переопределение
  шкалы на одну задачу (``null`` — как в комнате).

Классификатор и применение политики — ``server/importance.py`` (без LLM).
"""
from __future__ import annotations

import re as _re
import time as _time

try:  # пакетный и «плоский» импорт
    from . import importance as imp_mod
    from .app_common import err
    from .http_util import ApiError
except ImportError:  # pragma: no cover
    import importance as imp_mod  # type: ignore
    from app_common import err  # type: ignore
    from http_util import ApiError  # type: ignore

ROOM_RE = r"(?P<room>[a-z][a-z0-9_-]{1,31})"
RID_RE = r"(?P<rid>t_[A-Za-z0-9_]+)"

ROUTES = [
    ("GET", r"/api/rooms/" + ROOM_RE + r"/decision-trust", "h_decision_trust_get"),
    ("POST", r"/api/rooms/" + ROOM_RE + r"/decision-trust", "h_decision_trust_set"),
    ("POST", r"/api/requests/" + RID_RE + r"/decision-trust", "h_request_trust_set"),
]

MAX_PREVIEW_TASKS = 20


def _first(query: dict, name: str) -> str:
    try:
        values = (query or {}).get(name) or []
    except AttributeError:  # pragma: no cover
        return ""
    if isinstance(values, str):
        return values
    for value in values:
        return "" if value is None else str(value)
    return ""


class ImportanceRoutes:
    """Обработчики шкалы доверия (``self`` — экземпляр ``server.app.App``)."""

    def _decision_preview(self, room: dict, rid: str = "") -> dict:
        """Примеры по открытым пунктам последних активных задач комнаты (только чтение)."""
        room_id = str(room.get("id") or "")
        recs = []
        try:
            records = self._records(room_id, quiet=True) or []
        except Exception:  # noqa: BLE001
            records = []
        for rec in records:
            if not isinstance(rec, dict):
                continue
            root = str(rec.get("root_id") or "")
            if not root or (rid and root != str(rid)):
                continue
            recs.append(rec)
        recs.sort(key=lambda r: -int(r.get("created_at") or 0))
        recs = recs[:MAX_PREVIEW_TASKS]
        details = []
        for rec in recs:
            root = str(rec.get("root_id") or "")
            try:
                detail = self._detail(room, root, rec.get("extra_cards"), rec.get("critic"),
                                      rec.get("answers"))
            except Exception:  # noqa: BLE001 - одна задача не валит пример
                continue
            if not isinstance(detail, dict) or detail.get("accepted") or detail.get("archived"):
                continue
            try:
                self._answers_view(room, rec, detail)
            except Exception:  # noqa: BLE001
                pass
            try:
                if self._has_mod("approvals"):
                    detail["approvals"] = self.mod("approvals").collect(
                        self.cfg, room, root, rec.get("extra_cards"))
            except Exception:  # noqa: BLE001
                pass
            details.append(detail)
        totals = {n: {"level": n, "label": imp_mod.TRUST_LABELS[n],
                      "hint": imp_mod.TRUST_HINTS[n], "owner": 0, "leader": 0,
                      "queue": 0, "owner_samples": [], "leader_samples": []}
                  for n in imp_mod.TRUST_LEVELS}
        total_items = 0
        for detail in details:
            one = imp_mod.preview_detail(detail)
            total_items += int(one.get("total") or 0)
            for row in one.get("levels") or []:
                bucket = totals.get(row.get("level"))
                if not bucket:
                    continue
                for key in ("owner", "leader", "queue"):
                    bucket[key] += int(row.get(key) or 0)
                for key in ("owner_samples", "leader_samples"):
                    for text in row.get(key) or []:
                        if len(bucket[key]) < 4 and text not in bucket[key]:
                            bucket[key].append(str(text))
        return {"total": total_items, "tasks": len(details),
                "levels": [totals[n] for n in imp_mod.TRUST_LEVELS],
                "criteria": [{"level": lvl, "label": imp_mod.LEVEL_RU[lvl],
                              "hint": imp_mod.LEVEL_HINT[lvl]} for lvl in imp_mod.LEVELS],
                "safety_floor": imp_mod.SAFETY_FLOOR,
                "note": "Числа — по открытым пунктам последних активных задач комнаты. "
                        "Необратимое всегда остаётся у владельца."}

    def h_decision_trust_get(self, query, body, room):
        room_dict = self._room(str(room))
        rid = _first(query, "rid").strip()
        level = imp_mod.room_level(room_dict)
        preview = self._decision_preview(room_dict, rid)
        return 200, {
            "room": room_dict.get("id") or str(room),
            "level": level,
            "level_label": imp_mod.TRUST_LABELS[level],
            "hint": imp_mod.TRUST_HINTS[level],
            "levels": [{"level": n, "label": imp_mod.TRUST_LABELS[n],
                        "hint": imp_mod.TRUST_HINTS[n],
                        "allowed": [lvl for lvl in imp_mod.LEVELS
                                    if imp_mod.rank(lvl) <= imp_mod.allowed_rank(n)
                                    and lvl != imp_mod.SAFETY_FLOOR],
                        "allowed_labels": [imp_mod.LEVEL_RU[lvl] for lvl in imp_mod.LEVELS
                                           if imp_mod.rank(lvl) <= imp_mod.allowed_rank(n)
                                           and lvl != imp_mod.SAFETY_FLOOR]}
                       for n in imp_mod.TRUST_LEVELS],
            "criteria": preview.get("criteria") or [],
            "preview": preview,
            "safety_floor": imp_mod.SAFETY_FLOOR,
            "note": "Необратимое (удаление, оплата, секреты, письма людям, публикация, "
                    "конфиги Hermes) всегда решает владелец — на любом уровне.",
            "at": int(_time.time()),
        }, {"Cache-Control": "no-store"}

    def h_decision_trust_set(self, query, body, room):
        room_dict = self._room(str(room))
        body = body if isinstance(body, dict) else {}
        raw = body.get("level", body.get("decision_trust"))
        if isinstance(raw, bool) or not isinstance(raw, int) or not 0 <= raw <= 4:
            raise err(400, "Шкала доверия: целое от 0 до 4", field="level",
                      value=raw, min=0, max=4)
        try:
            updated = self.call("rooms", "update_room",
                                ((self.cfg, room_dict.get("id"), {"decision_trust": int(raw)}), {}))
        except ApiError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ApiError(503, "Не удалось сохранить шкалу доверия — попробуйте ещё раз",
                           detail={"room": str(room), "error": str(exc)[:200]}) from exc
        if not isinstance(updated, dict):
            updated = self._room(str(room))
        level = imp_mod.room_level(updated)
        preview = self._decision_preview(updated)
        return 200, {
            "ok": True, "action": "decision_trust", "room": updated.get("id") or str(room),
            "level": level, "level_label": imp_mod.TRUST_LABELS[level],
            "hint": imp_mod.TRUST_HINTS[level],
            "preview": preview,
            "message": "Шкала доверия: «%s»." % imp_mod.TRUST_LABELS[level],
            "at": int(_time.time()),
        }, {"Cache-Control": "no-store"}

    def h_request_trust_set(self, query, body, rid):
        room, rec = self._find_record(rid)
        body = body if isinstance(body, dict) else {}
        if "level" in body:
            raw = body.get("level")
        elif "decision_trust" in body:
            raw = body.get("decision_trust")
        else:
            raise err(400, "Нужно поле level: 0…4 или null", field="level")
        if raw is None:
            value = None
        elif isinstance(raw, bool) or not isinstance(raw, int) or not 0 <= raw <= 4:
            raise err(400, "level: целое от 0 до 4 или null", field="level", value=raw)
        else:
            value = int(raw)
        try:
            updated = self.call("registry", "update",
                                ((self.cfg, room.get("id"), rid, {"decision_trust": value}), {}))
        except Exception as exc:  # noqa: BLE001
            raise ApiError(503, "Не удалось сохранить шкалу доверия задачи — попробуйте ещё раз",
                           detail={"rid": rid, "error": str(exc)[:200]}) from exc
        rec2 = updated if isinstance(updated, dict) else rec
        effective = imp_mod.trust_level(room, rec2)
        return 200, {
            "ok": True, "action": "decision_trust", "rid": str(rid),
            "room_level": imp_mod.room_level(room),
            "task_level": value,
            "effective_level": effective,
            "level_label": imp_mod.TRUST_LABELS[effective],
            "hint": imp_mod.TRUST_HINTS[effective],
            "message": ("Шкала задачи: как в комнате — «%s»." % imp_mod.TRUST_LABELS[effective]
                        if value is None else
                        "Шкала задачи: «%s»." % imp_mod.TRUST_LABELS[effective]),
            "at": int(_time.time()),
        }, {"Cache-Control": "no-store"}


def install_importance_routes(app_cls, routes: list) -> None:
    """Подключить шкалу доверия к ``App``: методы миксина + строки маршрутов."""
    for name, value in vars(ImportanceRoutes).items():
        if name.startswith("__") or not callable(value):
            continue
        setattr(app_cls, name, value)
    existing = {(method, pattern.pattern) for method, pattern, _handler in routes}
    for method, pattern, handler in ROUTES:
        if (method, pattern) in existing:
            continue
        routes.append((method, _re.compile(pattern), handler))
