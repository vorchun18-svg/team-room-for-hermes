# -*- coding: utf-8 -*-
"""HTTP-ручка «Интерактивный отчёт задачи» по РЕЗУЛЬТАТУ (волна 35, Д85).

Подключение — одним блоком в ``server/app.py``::

    from server.routes_report_task import install_report_task_routes
    install_report_task_routes(App, ROUTES)

Что здесь
----------
* ``GET /api/requests/{id}/report`` — состояние отчёта задачи. **Всегда 200 для
  существующей задачи**::

      {state: "ready"|"ask"|"none", source: {kind,label,path}|null,
       report: {id,title,tabs,spec,source,built_from}|null,
       question: {text,candidates}|null, built_from: {kind,label,path,hash}|null,
       can_build, kind_hint, why, explain}

  ``ready`` — отчёт есть (реестр команды главнее); ``ask`` — результата нет,
  система спрашивает человека «Что считать результатом?»; ``none`` — источник
  найден, но отчёт ещё не построен. 404 — только когда задачи нет.
* Действия:
  ``report_build`` — построить отчёт по результату (``server/result_source.py``).
  При ``state=ask`` НЕ строит, а возвращает вопрос; вкладок о ходе работы нет.
  ``report_set_source {kind, path|label}`` — «это не тот результат»: выбор
  человека сохраняется в ``data/state/reports-built/<room>/<task>.source.json``,
  отчёт пересобирается.
  ``report_ask_answer {text}`` — человек написал, что считать результатом:
  строка сохраняется в ТЗ (``spec.result``, статус ``agreed``), отчёт строится.
  ``report_import {path}`` — прежний импорт Markdown (совместимость).
* Модели не вызываются. Реестр отчётов (``server/reports.py``) НЕ меняется:
  готовый отчёт команды остаётся главным.
* ``_report_action`` вызывается из общего разбора действий
  (``routes_write.h_request_actions``); имена — в ``ACTION_ALLOWED``.

Формат блоков — общий reportkit (``web/js/report``): новых типов не заводим.
"""
from __future__ import annotations

import re as _re
import time

try:                                     # пакетный и «плоский» импорт
    from . import report_from_result as result_builder
    from . import report_from_task as builder
    from . import result_source
    from . import reports as reports_mod
    from . import statefiles
    from . import task_spec as spec_mod
    from . import picture as picture_mod
    from .http_util import ApiError, err
except ImportError:                      # pragma: no cover
    import report_from_result as result_builder      # type: ignore
    import report_from_task as builder               # type: ignore
    import result_source                             # type: ignore
    import reports as reports_mod                    # type: ignore
    import statefiles                               # type: ignore
    import task_spec as spec_mod                    # type: ignore
    import picture as picture_mod                   # type: ignore
    from http_util import ApiError, err              # type: ignore

ROUTES = [
    ("GET", r"/api/requests/(?P<rid>t_[A-Za-z0-9_]+)/report", "h_task_report"),
]

#: Действия отчёта (принимаются ``/api/requests/{rid}/actions``).
REPORT_ACTIONS = ("report_build", "report_import", "report_set_source", "report_ask_answer")

#: Что можно превратить в отчёт импортом: только текст, и разумного размера.
IMPORT_SUFFIXES = (".md", ".markdown", ".txt")
IMPORT_MAX_BYTES = 2 * 1024 * 1024

#: Состояния отчёта по контракту (волна 35).
STATES = ("ready", "ask", "none")


def _built_path(cfg, room_id: str, rid: str):
    """Свой каталог построенных отчётов (реестр отчётов не трогаем)."""
    return result_source.built_path(cfg, room_id, rid)


def _read_built(cfg, room_id: str, rid: str):
    """Построенный приложением отчёт: ``{spec, built_from, built_at}`` или None.

    W35-B: принимаем только отчёты ПО РЕЗУЛЬТАТУ (``format=result``) и импорт
    файла (``format=import``). Старые отчёты волны 33 — снимок процесса («Решения /
    Ход работы / Файлы»); их не показываем, иначе человек после обновления снова
    увидит ровно то, что просил убрать. Файл при этом не удаляем.
    """
    data = statefiles.read_json(_built_path(cfg, room_id, rid), None)
    if not isinstance(data, dict) or not isinstance(data.get("spec"), dict):
        return None
    if str(data.get("format") or "") not in ("result", "import"):
        if isinstance(data["spec"].get("built_from"), dict):
            data["format"] = "result"          # совместимость: маркер есть — новый
            return data
        return None
    return data


def _is_legacy_built(cfg, room_id: str, rid: str) -> bool:
    """Есть старый отчёт-снимок процесса (волна 33), который мы не показываем."""
    data = statefiles.read_json(_built_path(cfg, room_id, rid), None)
    if not isinstance(data, dict) or not isinstance(data.get("spec"), dict):
        return False
    if str(data.get("format") or "") in ("result", "import"):
        return False
    return not isinstance(data["spec"].get("built_from"), dict)


def _write_built(cfg, room_id: str, rid: str, spec: dict, fmt: str = "result") -> dict:
    """Записать построенный отчёт. ``built_from`` — и в конверте, и в спецификации."""
    built_from = spec.get("built_from") if isinstance(spec.get("built_from"), dict) else None
    payload = {"rid": rid, "room": room_id, "format": str(fmt or "result"),
               "built_at": int(time.time()), "spec": spec}
    if built_from:
        payload["built_from"] = dict(built_from)
    target = _built_path(cfg, room_id, rid)
    with statefiles.lock_for(target):
        target.parent.mkdir(parents=True, exist_ok=True)
        statefiles.write_json_atomic(target, payload)
    return payload


def _state_payload(rid: str, room_id: str) -> dict:
    """Пустая заготовка ответа: задача есть, отчёта пока нет."""
    return {"rid": rid, "room": room_id, "state": "none", "can_build": True,
            "kind_hint": "simple", "why": "", "explain": builder.explain(),
            "report": None, "source": None, "question": None, "built_from": None,
            "at": int(time.time())}


def _source_of(built_from) -> dict | None:
    """Источник из ``built_from`` без хэша: ``{kind, label, path, clean}``."""
    if not isinstance(built_from, dict) or not built_from.get("kind"):
        return None
    out = {"kind": str(built_from.get("kind") or ""),
           "label": str(built_from.get("label") or ""),
           "path": str(built_from.get("path") or "") or None}
    if isinstance(built_from.get("clean"), bool):
        out["clean"] = built_from["clean"]
    return out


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
        # В metadata карточки поле `report` может указывать на обычный документ
        # человека (например, «Платформа — фактическое состояние.md»): это НЕ
        # отчёт реестра, и читать его как JSON нельзя — иначе страница отчёта
        # получает ложное «некорректный JSON». Отчёты реестра — только JSON/HTML.
        if str(path or "").split("?")[0].lower().endswith((".md", ".markdown", ".txt")):
            return None, ""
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

    # --- деталь задачи: ТЗ (K1) и картина (K2) -----------------------------
    def _result_detail(self, room: dict, rid: str, detail: dict) -> dict:
        """Дополнить деталь полным ТЗ (строка результата) и картиной результата.

        ``request_detail`` не кладёт их в ответ — их добавляют страницы задачи.
        Без них ``result_source.resolve`` не увидит строку результата, поэтому
        отчёт читает оба блока сам. Сбой любого — не ошибка, источник ищется дальше.
        """
        detail = detail if isinstance(detail, dict) else {}
        try:
            detail["spec"] = spec_mod.view(self.cfg, room, rid,
                                           detail.get("thread"), detail.get("metadata"))
        except Exception as exc:                       # noqa: BLE001 — ТЗ вторично
            self.log.warning("отчёт задачи %s: ТЗ не прочитано — %s" % (rid, exc))
        try:
            detail["picture"] = picture_mod.view(self.cfg, room, rid,
                                                 thread=detail.get("thread"),
                                                 meta=detail.get("metadata"))
            # P1-1: чистота ключевых файлов должна быть вычислена ДО выбора
            # источника. `picture.view` её не считает (это делает `attach` для
            # страницы задачи), поэтому отчётный маршрут помечает файлы сам.
            picture_mod.mark_key_files(self.cfg, room, detail["picture"])
        except Exception as exc:                       # noqa: BLE001 — картина вторична
            self.log.warning("отчёт задачи %s: картина не прочитана — %s" % (rid, exc))
        return detail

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
        detail = self._result_detail(room, rid, detail)
        resolved = self._resolve(detail, room_id, rid)
        if built is None and _is_legacy_built(self.cfg, room_id, rid):
            payload["legacy_report"] = True
            reason = ((reason + ". ") if reason else "") + (
                "Старый отчёт о ходе работы не показываем — он собран по процессу; "
                "построим отчёт по результату.")
        if built is not None:
            built_from = (built.get("built_from") if isinstance(built.get("built_from"), dict)
                          else (built.get("spec") or {}).get("built_from"))
            payload.update({"state": "ready", "source": _source_of(built_from),
                            "report": builder.report_object(built.get("spec") or {}, rid, "built"),
                            "built_from": built_from if isinstance(built_from, dict) else None,
                            "why": "Отчёт построен по результату задачи."})
            # Источник мог смениться (новый выбор человека / новая версия ТЗ) — честно скажем.
            payload["stale"] = bool(built_from and resolved.get("state") == "ready"
                                    and resolved.get("hash")
                                    and resolved["hash"] != str((built_from or {}).get("hash") or ""))
            return 200, payload, {"Cache-Control": "no-cache"}
        hint, why = builder.kind_hint(detail)
        prefix = (reason + ". ") if reason else ""
        payload.update({"kind_hint": hint, "why": prefix + why})
        if resolved.get("state") == "ask":
            payload.update({"state": "ask", "can_build": True, "source": None,
                            "question": resolved.get("question"), "result_kind": "",
                            "why": prefix + "Результата пока нет: отчёт строится по результату, "
                                   "а не по ходу работы. Скажите, что считать результатом."})
            return 200, payload, {"Cache-Control": "no-cache"}
        payload.update({"state": "none", "can_build": True, "source": resolved.get("source"),
                        "result_kind": resolved.get("kind") or "",
                        "why": prefix + "Источник найден (%s) — отчёт ещё не построен."
                               % (resolved.get("source") or {}).get("label", "результат")})
        return 200, payload, {"Cache-Control": "no-cache"}

    # --- действия ----------------------------------------------------------
    def _resolve(self, detail: dict, room_id: str, rid: str, override=None) -> dict:
        """Источник отчёта по результату (без модели, без записи в доску)."""
        return result_source.resolve(detail, self.cfg, room_id, rid, override=override)

    def _report_action(self, room: dict, rec: dict, rid: str, body: dict, action: str):
        """POST /api/requests/{id}/actions: отчёт по результату, выбор источника."""
        body = body if isinstance(body, dict) else {}
        room_id = str(room.get("id") or "")
        if action == "report_import":
            report = self._import_markdown(room_id, rid, body.get("path"))
            return 200, {"ok": True, "action": action, "root_id": rid, "state": "ready",
                         "report": report, "at": int(time.time()),
                         "message": "Отчёт собран из файла — модели не вызывались."}, \
                {"Cache-Control": "no-store"}
        try:
            detail = self._detail(room, rid, rec.get("extra_cards"), rec.get("critic"),
                                  rec.get("answers"))
        except ApiError:
            raise
        except Exception as exc:                       # noqa: BLE001
            self.log.error("сборка отчёта %s: данные не прочитаны" % rid, exc)
            raise ApiError(502, "Движок не отдал данные задачи — отчёт не собрать",
                           detail={"rid": rid}) from exc
        detail = self._result_detail(room, rid, detail)
        if action == "report_set_source":
            return self._set_source(room_id, rid, detail, body)
        if action == "report_ask_answer":
            return self._ask_answer(room_id, rid, detail, body)
        report, already = self._build_from_result(room, rid, detail)
        if already:
            return 200, {"ok": True, "action": action, "root_id": rid, "state": "ready",
                         "already": True, "report": report, "at": int(time.time()),
                         "message": "У задачи уже есть отчёт команды — он остаётся главным."}, \
                {"Cache-Control": "no-store"}
        if report is None:
            resolved = self._resolve(detail, room_id, rid)
            return 200, {"ok": True, "action": action, "root_id": rid, "state": "ask",
                         "can_build": True, "report": None, "source": None,
                         "question": resolved.get("question"), "at": int(time.time()),
                         "message": "Отчёт по ходу работы не строим. Скажите, что считать "
                                    "результатом этой задачи — и отчёт соберётся."}, \
                {"Cache-Control": "no-store"}
        return 200, {"ok": True, "action": action, "root_id": rid, "state": "ready",
                     "can_build": True, "report": report, "source": report.get("built_from"),
                     "built_from": report.get("built_from"), "at": int(time.time()),
                     "message": "Отчёт построен по результату задачи — модели не вызывались."}, \
            {"Cache-Control": "no-store"}

    def _build_from_result(self, room: dict, rid: str, detail: dict):
        """Построить отчёт по результату и запомнить его. ``(отчёт|None, уже_был)``."""
        room_id = str(room.get("id") or "")
        existing, _reason = self._registry_report(room_id, rid, detail)
        if existing is not None:
            return existing, True
        resolved = self._resolve(detail, room_id, rid)
        if resolved.get("state") != "ready":
            return None, False
        spec = result_builder.build_from_result(resolved)
        spec, errors, warnings = result_builder.validate_spec(spec)
        if errors:
            self.log.warning("сборка отчёта %s: замечания формата — %s"
                             % (rid, "; ".join(errors[:3])))
        _write_built(self.cfg, room_id, rid, spec)
        report = builder.report_object(spec, rid, "built")
        report["warnings"] = warnings[:50]
        report["errors"] = errors[:50]
        return report, False

    def _set_source(self, room_id: str, rid: str, detail: dict, body: dict):
        """«Это не тот результат»: выбор человека + пересборка. Ошибки — по-русски."""
        kind = str(body.get("kind") or "").strip().lower()
        if not kind:
            raise err(400, "Укажите, что считать результатом: kind = spec, file или svod",
                      field="kind")
        try:
            choice = result_source.check_choice(detail, self.cfg, kind,
                                                body.get("path"), body.get("label") or "")
        except ValueError as exc:
            raise err(400, str(exc), field="path", key="report_source_invalid") from exc
        result_source.save_override(self.cfg, room_id, rid, choice["kind"],
                                    choice["path"], choice["label"])
        override = {"kind": choice["kind"], "path": choice["path"],
                    "label": choice["label"], "at": int(time.time())}
        resolved = result_source.resolve(detail, self.cfg, room_id, rid, override=override)
        if resolved.get("state") != "ready":
            raise err(400, "Выбранный источник не читается — выберите другой",
                      field="path", key="report_source_unreadable")
        spec, errors, warnings = result_builder.validate_spec(
            result_builder.build_from_result(resolved))
        _write_built(self.cfg, room_id, rid, spec)
        report = builder.report_object(spec, rid, "built")
        report["warnings"] = warnings[:50]
        report["errors"] = errors[:50]
        return 200, {"ok": True, "action": "report_set_source", "root_id": rid,
                     "state": "ready", "report": report, "source": report.get("built_from"),
                     "built_from": report.get("built_from"), "at": int(time.time()),
                     "message": "Источник выбран — отчёт пересобран по нему."}, \
            {"Cache-Control": "no-store"}

    def _ask_answer(self, room_id: str, rid: str, detail: dict, body: dict):
        """Человек написал, что считать результатом: сохраняем в ТЗ и строим отчёт."""
        text = str(body.get("text") or "").strip()
        if not text:
            raise err(400, "Напишите, что считать результатом (одна-две фразы)",
                      field="text", key="report_answer_empty")
        kind = str(body.get("kind") or "").strip().lower()
        if kind not in result_source.RESULT_KINDS:
            # Клиент передаёт только текст: тип определяем эвристикой по ответу,
            # иначе в ТЗ остаётся «результат» без типа (P2-h).
            kind = result_source.kind_of(text)
        try:
            saved = spec_mod.set_result(self.cfg, room_id, rid, text, kind, "")
        except spec_mod.SpecError as exc:
            raise err(exc.http, exc.message, field="text") from exc
        spec = detail.get("spec") if isinstance(detail.get("spec"), dict) else {}
        spec = dict(spec)
        spec["result"] = saved
        spec["result_missing"] = False
        detail["spec"] = spec
        resolved = result_source.resolve(detail, self.cfg, room_id, rid)
        spec_out, errors, warnings = result_builder.validate_spec(
            result_builder.build_from_result(resolved))
        _write_built(self.cfg, room_id, rid, spec_out)
        report = builder.report_object(spec_out, rid, "built")
        report["warnings"] = warnings[:50]
        report["errors"] = errors[:50]
        return 200, {"ok": True, "action": "report_ask_answer", "root_id": rid,
                     "state": "ready", "report": report, "source": report.get("built_from"),
                     "built_from": report.get("built_from"), "result": saved,
                     "at": int(time.time()),
                     "message": "Записал: результатом считается то, что вы написали. "
                                "Отчёт собран по этому тексту."}, \
            {"Cache-Control": "no-store"}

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
        if result_source.is_service_path(self.cfg, found):
            raise err(400, "Служебный файл приложения (журнал, состояние или лог) — "
                           "это не результат задачи", field="path", key="report_path_service")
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
        _write_built(self.cfg, room_id, rid, spec, fmt="import")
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
