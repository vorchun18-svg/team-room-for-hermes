"""HTTP-слой пакета задачи: чтение, сборка, передача в комнату (Д40, W32-B2).

Маршруты::

    GET /api/requests/{rid}/package      — состояние пакета, файлы, счётчики, рамки
    POST /api/requests/{rid}/actions     — действия `package_build`, `package_handover`

Правила (что считается согласованным, какие файлы и как пишутся, идемпотентность
передачи) живут в ``server/package_export.py``. Здесь только HTTP: найти комнату и
запись задачи, собрать деталь (с ответами на вопросы и формой W30), отдать понятную
русскую ошибку вместо 500.

Передача **работу не запускает**: задача в целевой комнате создаётся в `triage` без
исполнителя — решение о старте принимает человек. Повтор в ту же комнату второй
карточки не создаёт.

Подключение — одним блоком в ``server/app.py``::

    from server.routes_package import install_package_routes
    install_package_routes(App, ROUTES)
"""
from __future__ import annotations

import re as _re

try:  # пакетный и «плоский» импорт
    from . import answers as answers_mod
    from . import package_export as pkg_mod
    from . import questions as questions_mod
    from .app_common import err
except ImportError:  # pragma: no cover
    import answers as answers_mod              # type: ignore
    import package_export as pkg_mod           # type: ignore
    import questions as questions_mod           # type: ignore
    from app_common import err                 # type: ignore

_RID = r"t_[A-Za-z0-9_]+"
_ROOM = r"[a-z][a-z0-9_-]{1,31}"

ROUTES = [
    ("GET", r"/api/requests/(?P<rid>" + _RID + r")/package", "h_package_get"),
]


class PackageRoutes:
    """Обработчики пакета задачи (``self`` — экземпляр ``server.app.App``)."""

    # --- помощники ---------------------------------------------------------
    def _package_detail(self, room: dict, rec: dict, rid: str) -> dict:
        """Деталь задачи с ответами и формой вопросов W30 (пакет читает её же).

        ``routes_read`` делает это для страницы задачи; пакет собирается и без
        страницы (кнопка, действие, передача), поэтому форма вопросов накладывается
        здесь тем же модулем — второго источника ответов нет.
        """
        detail = self._detail(room, rid, answers=rec.get("answers"))
        if self._has_mod("task_plan"):
            # Пакет утверждается ТОЛЬКО согласованным планом (P2): поле `plan`
            # в детали нужно и без страницы задачи (кнопка, действие, передача).
            try:
                self.mod("task_plan").attach(self.cfg, room, rec, detail)
            except Exception as exc:  # noqa: BLE001 - план вторичен для пакета
                self.log.warning("план пакета %s: %s" % (rid, exc))
        stored = rec.get("answers") if isinstance(rec.get("answers"), dict) else {}
        questions = detail.get("open_questions")
        if isinstance(questions, list) and self._has_mod("answers"):
            for question in questions:
                if not isinstance(question, dict):
                    continue
                try:
                    record = answers_mod.record_for(question, stored)
                    answers_mod.apply_question(question, record if isinstance(record, dict) else {})
                except Exception:  # noqa: BLE001 - форма вопроса вторична для пакета
                    continue
        if self._has_mod("questions"):
            try:
                questions_mod.shape(detail, room_id=str(room.get("id") or ""), cfg=self.cfg)
            except Exception as exc:  # noqa: BLE001 - пакет важнее формы вопросов
                self.log.warning("вопросы пакета %s: %s" % (rid, exc))
        return detail

    def _package_view(self, room: dict, rec: dict, rid: str) -> dict:
        detail = self._package_detail(room, rec, rid)
        return pkg_mod.view(self.cfg, room, rid, detail)

    # --- чтение ------------------------------------------------------------
    def h_package_get(self, query, body, rid):
        """``GET /api/requests/{rid}/package`` → ``{package, approved, rid}``."""
        room, rec = self._find_record(rid)
        payload = self._package_view(room, rec, rid)
        return 200, {"package": payload, "approved": payload.get("approved", False),
                     "rid": rid}, {"Cache-Control": "no-store"}

    # --- действия ----------------------------------------------------------
    def _package_action(self, room: dict, rec: dict, rid: str, body, action: str):
        """`package_build` / `package_handover {room_id}` — из ``POST …/actions``."""
        body = body if isinstance(body, dict) else {}
        if not self._has_mod("package_export"):
            raise err(501, "Модуль пакета не готов — сборка недоступна",
                      code="module_missing", module="package_export")
        detail = self._package_detail(room, rec, rid)
        if action == "package_build":
            try:
                built = pkg_mod.build(self.cfg, room, rid, detail)
            except (OSError, ValueError) as exc:
                raise err(503, "Не удалось записать файлы пакета: %s" % str(exc)[:200],
                          code="package_write_failed") from exc
            payload = pkg_mod.view(self.cfg, room, rid, detail)
            payload.update({"built": built.get("state"), "files": built.get("files") or {},
                            "warnings": built.get("warnings") or payload.get("warnings") or []})
            return 200, {"ok": True, "action": "package_build", "package": payload,
                         "rid": rid, "message": self._build_message(payload)}, \
                {"Cache-Control": "no-store"}
        # package_handover
        target_id = body.get("room_id")
        if not isinstance(target_id, str) or not target_id.strip():
            raise err(400, "Не указана комната, куда передаём пакет", field="room_id")
        target_id = target_id.strip()
        if target_id == str(room.get("id") or ""):
            raise err(409, "Пакет уже в этой комнате — выберите другую",
                      code="same_room", room_id=target_id)
        try:
            with self.engine():
                target = self._room(target_id)
        except Exception as exc:  # noqa: BLE001 - комната не найдена → понятный отказ
            status = getattr(exc, "status", None)
            if status not in (None, 404):
                raise
            raise err(404, "Комната не найдена: %s" % target_id, code="room_not_found",
                      room_id=target_id) from exc
        if isinstance(target, dict) and target.get("archived"):
            raise err(409, "Комната в архиве — передавать в неё нельзя",
                      code="room_archived", room_id=target_id)
        try:
            got = pkg_mod.handover(self.cfg, room, rid, target, detail)
        except PermissionError as exc:
            raise err(409, str(exc), code="package_not_approved", rid=rid) from exc
        except (RuntimeError, ValueError) as exc:
            raise err(502, str(exc)[:300], code="handover_failed", rid=rid) from exc
        payload = {"ok": True, "action": "package_handover", "rid": rid,
                   "room_id": got.get("room_id"), "task_id": got.get("task_id"),
                   "duplicate": bool(got.get("duplicate")), "at": got.get("at"),
                   "files": got.get("files") or {}, "message": got.get("message")}
        if got.get("warning"):
            payload["warning"] = got["warning"]
        return 200, payload, {"Cache-Control": "no-store"}

    @staticmethod
    def _build_message(payload: dict) -> str:
        """Человеческий итог сборки: что попало в пакет и чего в нём нет."""
        data = payload.get("counts") or {}
        if payload.get("state") == "draft":
            return ("Пакет собран как черновик: план не согласован, в «Утверждённый пакет» "
                    "пока нечего класть. Сначала согласуйте план.")
        return ("Пакет собран: согласовано пунктов %d из %d, ответов %d, принятых решений %d. "
                "Спорное и отвергнутое осталось в журнале."
                % (data.get("items_agreed", 0), data.get("items_total", 0),
                   data.get("questions_answered", 0), data.get("decisions_accepted", 0)))


def install_package_routes(app_cls, routes: list) -> None:
    """Подключить пакет задачи к ``App``: методы миксина + строки таблицы маршрутов."""
    for name, value in vars(PackageRoutes).items():
        if name.startswith("__") or not callable(value):
            continue
        setattr(app_cls, name, value)
    existing = {(method, pattern.pattern if hasattr(pattern, "pattern") else pattern)
                for method, pattern, _handler in routes}
    for method, pattern, handler in ROUTES:
        if (method, pattern) in existing:
            continue
        routes.append((method, _re.compile(pattern), handler))
