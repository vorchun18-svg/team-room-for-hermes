# -*- coding: utf-8 -*-
"""HTTP-ручка «Интерактивный отчёт задачи» (волна 33, пакет R, контракт K5).

Подключение — одним блоком в ``server/app.py``::

    from server.routes_report_task import install_report_task_routes
    install_report_task_routes(App, ROUTES)

Что здесь
----------
* ``GET /api/requests/{id}/report`` — состояние отчёта задачи. **Всегда 200 для
  существующей задачи**: ``{state: ready|none|building, can_build, kind_hint,
  why, explain, report: {id, title, tabs[], spec, source}|null}``. 404 — только
  когда задачи нет: «Задача не найдена». Отсутствие отчёта — не ошибка.
* Действия ``report_build {}`` (отчёт из данных задачи: картина K2, ТЗ K1,
   решения, ход работы, файлы) и ``report_import {path}`` (Markdown из
  разрешённой папки → вкладки). Модели не вызываются.
* Реестр отчётов (``server/reports.py``, ``data/reports``) НЕ меняется: готовый
  отчёт команды остаётся главным. Построенный приложением отчёт живёт отдельно,
  в ``data/state/reports-built/<room>/<task>.json``.
* ``_report_action`` вызывается из общего разбора действий
  (``routes_write.h_request_actions``); имена действий — в ``ACTION_ALLOWED``.

Формат блоков — общий reportkit (``web/js/report``): новых типов не заводим.
"""
from __future__ import annotations

import re as _re
import time

try:                                     # пакетный и «плоский» импорт
    from . import report_from_task as builder
    from . import reports as reports_mod
    from . import statefiles
    from .http_util import ApiError, err
except ImportError:                      # pragma: no cover
    import report_from_task as builder           # type: ignore
    import reports as reports_mod                # type: ignore
    import statefiles                            # type: ignore
    from http_util import ApiError, err          # type: ignore

ROUTES = [
    ("GET", r"/api/requests/(?P<rid>t_[A-Za-z0-9_]+)/report", "h_task_report"),
]

#: Действия отчёта (принимаются ``/api/requests/{rid}/actions``).
REPORT_ACTIONS = ("report_build", "report_import")

#: Что можно превратить в отчёт: только текст, и только разумного размера.
IMPORT_SUFFIXES = (".md", ".markdown", ".txt")
IMPORT_MAX_BYTES = 2 * 1024 * 1024

#: Состояния отчёта по контракту K5.
STATES = ("ready", "none", "building")


def _built_path(cfg, room_id: str, rid: str):
    """Свой каталог построенных отчётов (реестр отчётов не трогаем)."""
    return reports_mod.reports_root(cfg).parent / "state" / "reports-built" / str(room_id) / ("%s.json" % rid)


def _read_built(cfg, room_id: str, rid: str):
    """Построенный приложением отчёт: ``{spec, built_at}`` или None."""
    data = statefiles.read_json(_built_path(cfg, room_id, rid), None)
    if isinstance(data, dict) and isinstance(data.get("spec"), dict):
        return data
    return None


def _write_built(cfg, room_id: str, rid: str, spec: dict) -> None:
    statefiles.write_json_atomic(_built_path(cfg, room_id, rid),
                                 {"rid": rid, "room": room_id, "built_at": int(time.time()),
                                  "spec": spec})


def _state_payload(rid: str, room_id: str) -> dict:
    """Пустая заготовка ответа: задача есть, отчёта пока нет."""
    return {"rid": rid, "room": room_id, "state": "none", "can_build": True,
            "kind_hint": "simple", "why": "", "explain": builder.explain(),
            "report": None, "source": None, "at": int(time.time())}


class ReportTaskRoutes:
    """Хендлеры отчёта задачи (``self`` — экземпляр ``server.app.App``)."""

    # --- источник отчёта ---------------------------------------------------
    def _registry_report(self, room_id: str, rid: str, detail=None):
        """(отчёт в форме K5 | None, причина) по реестру отчётов. Реестр не меняем.

        Сначала — ссылка ``report`` в самой детали задачи (её ставит чтение
        задачи): это точная привязка отчёта к задаче. Затем — поиск по реестру
        комнаты (папка отчёта названа слагом задачи).
        """
        ref = detail.get("report") if isinstance(detail, dict) else None
        if isinstance(ref, dict) and ref.get("available") and ref.get("path"):
            return self._load_registry(ref)
        try:
            found = self.call("reports", "find_report", ((self.cfg, room_id, rid), {}))
        except ApiError:
            return None, ""
        except Exception as exc:                       # noqa: BLE001 — реестр вторичен
            self.log.warning("отчёт задачи %s: реестр не прочитан — %s" % (rid, exc))
            return None, ""
        if not found:
            return None, ""
        return self._load_registry(found)

    def _load_registry(self, ref: dict):
        """Прочитать отчёт по ссылке реестра; пустой/битый — (None, причина)."""
        path = ref.get("path")
        try:
            loaded = self.call("reports", "load_report", ((self.cfg, path), {}))
        except Exception as exc:                        # noqa: BLE001
            self.log.warning("отчёт задачи: файл не прочитан — %s" % exc)
            return None, "отчёт задачи есть, но файл не читается"
        if not isinstance(loaded, dict):
            return None, "отчёт задачи есть, но файл не читается"
        title = str(ref.get("title") or loaded.get("title") or "Отчёт")
        rid = str(ref.get("request_id") or "")
        if loaded.get("kind") == "html":
            return {"id": rid, "title": title, "tabs": [], "kind": "html",
                    "url": loaded.get("url") or "", "source": "registry",
                    "version": 1}, ""
        if loaded.get("empty"):
            return None, str(loaded.get("reason") or "в отчёте ноль блоков")
        spec = loaded.get("spec") if isinstance(loaded.get("spec"), dict) else {}
        errors = loaded.get("errors") or []
        if errors or not spec:
            reason = str(errors[0])[:300] if errors else "отчёт пуст"
            return None, "отчёт задачи не прошёл проверку: " + reason
        return builder.report_object(spec, rid, "registry"), ""

    # --- чтение ------------------------------------------------------------
    def h_task_report(self, query, body, rid):
        """GET /api/requests/{id}/report — состояние отчёта. 404 только без задачи."""
        room, rec = self._find_record(rid)             # нет задачи → 404 «Задача не найдена»
        room_id = str(room.get("id") or "")
        try:
            detail = self._detail(room, rid, rec.get("extra_cards"), rec.get("critic"),
                                  rec.get("answers"))
        except ApiError:
            raise
        except Exception as exc:                       # noqa: BLE001 — данные задачи не прочитаны
            self.log.error("отчёт задачи %s: данные не прочитаны" % rid, exc)
            raise ApiError(502, "Движок не отдал данные задачи — отчёт не проверить",
                           detail={"rid": rid}) from exc
        payload = _state_payload(rid, room_id)
        report, reason = self._registry_report(room_id, rid, detail)
        if report is not None:
            payload.update({"state": "ready", "can_build": False, "source": report.get("source"),
                            "report": report,
                            "why": "У задачи есть отчёт команды — он и показан."})
            return 200, payload, {"Cache-Control": "no-cache"}
        built = _read_built(self.cfg, room_id, rid)
        if built is not None:
            payload.update({"state": "ready", "source": "built",
                            "report": builder.report_object(built.get("spec") or {}, rid, "built"),
                            "why": "Отчёт построен приложением из данных задачи."})
            return 200, payload, {"Cache-Control": "no-cache"}
        hint, why = builder.kind_hint(detail)
        payload.update({"kind_hint": hint, "why": (reason + ". " if reason else "") + why,
                        "can_build": True})
        return 200, payload, {"Cache-Control": "no-cache"}

    # --- действия ----------------------------------------------------------
    def _report_action(self, room: dict, rec: dict, rid: str, body: dict, action: str):
        """POST /api/requests/{id}/actions: ``report_build``, ``report_import``."""
        body = body if isinstance(body, dict) else {}
        room_id = str(room.get("id") or "")
        if action == "report_import":
            report = self._import_markdown(room_id, rid, body.get("path"))
        else:
            report, already = self._build_from_task(room, rec, rid)
            if already:
                return 200, {"ok": True, "action": action, "root_id": rid, "state": "ready",
                             "already": True, "report": report, "at": int(time.time()),
                             "message": "У задачи уже есть отчёт команды — он остаётся главным."}, \
                    {"Cache-Control": "no-store"}
        return 200, {"ok": True, "action": action, "root_id": rid, "state": "ready",
                     "can_build": True, "report": report, "at": int(time.time()),
                     "message": "Отчёт построен из данных задачи — модели не вызывались."}, \
            {"Cache-Control": "no-store"}

    def _build_from_task(self, room: dict, rec: dict, rid: str):
        """Построить отчёт из данных задачи и запомнить его. (отчёт, уже_был)."""
        room_id = str(room.get("id") or "")
        try:
            detail = self._detail(room, rid, rec.get("extra_cards"), rec.get("critic"),
                                  rec.get("answers"))
        except ApiError:
            raise
        except Exception as exc:                       # noqa: BLE001
            self.log.error("сборка отчёта %s: данные не прочитаны" % rid, exc)
            raise ApiError(502, "Движок не отдал данные задачи — отчёт не собрать",
                           detail={"rid": rid}) from exc
        existing, _reason = self._registry_report(room_id, rid, detail)
        if existing is not None:
            return existing, True
        spec, errors, warnings = builder.validate_spec(builder.build(detail))
        if errors:
            self.log.warning("сборка отчёта %s: замечания формата — %s" % (rid, "; ".join(errors[:3])))
        _write_built(self.cfg, room_id, rid, spec)
        report = builder.report_object(spec, rid, "built")
        report["warnings"] = warnings[:50]
        report["errors"] = errors[:50]
        return report, False

    def _import_markdown(self, room_id: str, rid: str, path) -> dict:
        """Markdown из разрешённой папки → отчёт с вкладками (без модели)."""
        raw = "" if path is None else str(path).strip()
        if not raw:
            raise err(400, "Укажите файл Markdown: поле path", field="path", key="report_path")
        if not raw.lower().endswith(IMPORT_SUFFIXES):
            raise err(400, "В отчёт превращается файл Markdown (.md, .markdown, .txt)",
                      field="path")
        found = reports_mod.report_path(self.cfg, raw)
        if found is None:
            raise err(400, "Файл вне разрешённых папок — выберите файл из папки данных "
                           "или Vault", field="path", key="report_path_outside")
        try:
            if found.stat().st_size > IMPORT_MAX_BYTES:
                raise err(400, "Файл больше 2 МБ — отчёт из него не собираем", field="path")
            text = found.read_text(encoding="utf-8-sig", errors="replace")
        except OSError as exc:
            raise err(400, "Файл не читается: %s" % (exc.strerror or exc), field="path") from exc
        spec, errors, warnings = builder.validate_spec(builder.from_markdown(text, found.stem))
        if errors:
            raise err(400, "Из файла не получился отчёт: " + str(errors[0])[:200],
                      field="path", key="report_import_invalid")
        _write_built(self.cfg, room_id, rid, spec)
        report = builder.report_object(spec, rid, "import")
        report["warnings"] = warnings[:50]
        report["errors"] = []
        report["path"] = str(found)
        return report


def install_report_task_routes(app_cls, routes: list) -> None:
    """Подключить отчёт к ``App``: методы миксина + строки таблицы маршрутов."""
    for name, value in vars(ReportTaskRoutes).items():
        if name.startswith("__") or not callable(value):
            continue
        if not hasattr(app_cls, name):
            setattr(app_cls, name, value)
    existing = {(method, getattr(pattern, "pattern", pattern))
                for method, pattern, _handler in routes}
    for method, pattern, handler in ROUTES:
        if (method, pattern) in existing:
            continue
        routes.append((method, _re.compile(pattern), handler))


__all__ = ["ROUTES", "REPORT_ACTIONS", "ReportTaskRoutes", "install_report_task_routes"]
