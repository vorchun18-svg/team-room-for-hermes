"""HTTP-приложение «Комната команды»: роутинг API, статика, watcher, запуск.

Публично: ``create_app(cfg, start_watcher=True)`` → сервер с ``.serve_forever()``
и ``.shutdown()``. Модули домена (engine_read, engine_write, rooms, ingest, …)
подключаются лениво: пока файла нет, эндпоинт честно отвечает 501 ``engine_error``
«Модуль X ещё не готов», а не падает.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import copy
import hashlib
import importlib
import json
import os
import re
import secrets
import shutil
import socket
import sys
import threading
import time
from datetime import datetime
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote

_SERVER_DIR = Path(__file__).resolve().parent
_PROJECT_DIR = _SERVER_DIR.parent
if str(_PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(_PROJECT_DIR))

import server.config as config                      # noqa: E402
import server.http_util as http_util                # noqa: E402
import server.phase_book as phase_book              # noqa: E402
import server.read_cache as read_cache              # noqa: E402  # 1.18.2: кэш по отпечатку
from server.http_util import ApiError, Raw, err     # noqa: E402
from server.watcher import Watcher                  # noqa: E402
from server.routes_read import ReadRoutes           # noqa: E402
from server.routes_write import WriteRoutes         # noqa: E402
from server.routes_stt import SttRoutes, body_policy as stt_body_policy   # noqa: E402
from server.routes_rooms_order import RoomOrderRoutes                       # noqa: E402
from server.guard import GuardRoutes                # noqa: E402

from server.app_common import (                    # noqa: E402
    ACTION_ALLOWED, ACTION_REQUIRED, ACTION_TEXT, APP_NAME, BACKLOG_KINDS, BACKLOG_STATUSES,
    MAX_ATTACH, MAX_NOTE, MAX_TEXT, PATCH_FIELDS, ROOM_STATUSES, _backlog_counts, decode_cursor,
    derive_title, encode_cursor, make_slug, preview, try_call,
)
from server.title_short import short_title          # noqa: E402  # W17-B §4

DEFAULT_BOARD = os.environ.get("TEAMROOM_BOARD") or "team"
MAX_THREADS = 64             # D11: предел одновременных соединений (сверх — 503)

# --- реальное наличие CLI (D15) --------------------------------------------
CLI_CACHE_TTL = 60.0         # сек: не дёргаем filesystem на каждый /api/health
_CLI_CACHE: dict[str, tuple[float, bool]] = {}
_CLI_LOCK = threading.Lock()


def cli_available(command: str) -> bool:
    """Есть ли исполняемый файл ``hermes`` на самом деле (кеш 60 с).

    ``shutil.which`` для имени из PATH, ``Path.is_file()`` для абсолютного пути.
    """
    command = str(command or "").strip()
    if not command:
        return False
    now = time.monotonic()
    with _CLI_LOCK:
        cached = _CLI_CACHE.get(command)
        if cached is not None and now - cached[0] < CLI_CACHE_TTL:
            return cached[1]
    try:
        if os.path.isabs(command) or "/" in command or "\\" in command:
            found = Path(command).is_file()
        else:
            found = bool(shutil.which(command))
    except (OSError, ValueError):
        found = False
    with _CLI_LOCK:
        _CLI_CACHE[command] = (now, bool(found))
    return bool(found)


# --- приложение ------------------------------------------------------------
class App(GuardRoutes, ReadRoutes, WriteRoutes, RoomOrderRoutes, SttRoutes):
    """Доменные обработчики + таблица маршрутов. Один экземпляр на сервер.

    Хендлеры разложены по миксинам: страж — ``guard.GuardRoutes`` (валидация тела
    комнаты/запроса и дедупликация POST /requests), чтение — ``routes_read.ReadRoutes``,
    запись — ``routes_write.WriteRoutes``, диктовка — ``routes_stt.SttRoutes``;
    общие помощники — здесь.
    """

    def __init__(self, cfg, port: int):
        self.cfg = cfg
        self.port = int(port)
        self.board = DEFAULT_BOARD
        self.started_at = int(time.time())
        self.log = http_util.AppLog(cfg.log_dir / "app.log")
        self.watcher = Watcher(self)
        self.peer = threading.local()   # адрес соединения текущего потока (журнал клиента)
        self._mods: dict = {}

    # --- подключение модулей ---
    def _load(self, name: str):
        return importlib.import_module("server." + name)

    def mod(self, name: str):
        cached = self._mods.get(name)
        if cached is not None:
            return cached
        try:
            mod = self._load(name)
        except ModuleNotFoundError as exc:
            if exc.name in ("server." + name, name):
                raise ApiError(501, "Модуль %s ещё не готов" % name,
                               detail={"module": name}) from exc
            self.log.error("модуль %s не загрузился" % name, exc)
            raise ApiError(500, "Модуль %s не загрузился" % name,
                           detail={"module": name, "error": str(exc)[:300]}) from exc
        except Exception as exc:  # noqa: BLE001 - битый модуль не должен ронять сервер
            self.log.error("модуль %s не загрузился" % name, exc)
            raise ApiError(500, "Модуль %s не загрузился" % name,
                           detail={"module": name, "error": str(exc)[:300]}) from exc
        self._mods[name] = mod
        return mod

    def fn(self, name: str, attr: str):
        mod = self.mod(name)
        func = getattr(mod, attr, None)
        if not callable(func):
            raise ApiError(501, "Модуль %s не реализует %s" % (name, attr),
                           detail={"module": name, "function": attr})
        return func

    def _has_mod(self, name: str) -> bool:
        """Есть ли модуль (без исключения, если его ещё пишут)."""
        if name in self._mods:
            return True
        try:
            self._mods[name] = self._load(name)
            return True
        except Exception:  # noqa: BLE001 - модуль может быть не готов
            return False

    def call(self, name: str, attr: str, *attempts):
        func = self.fn(name, attr)
        try:
            return try_call(func, *attempts)
        except TypeError as exc:
            self.log.error("сигнатура %s.%s не совпала" % (name, attr), exc)
            raise ApiError(501, "Модуль %s: не удалось вызвать %s" % (name, attr),
                           detail={"module": name, "function": attr, "error": str(exc)[:300]}) from exc

    @contextlib.contextmanager
    def engine(self):
        """Ошибки движка и доменных модулей → корректные HTTP-коды API.md §1.

        Понимает EngineWriteError(code, message_ru, stderr_tail), EngineError(code,
        message, detail) из engine_db, StateUnavailable из statefiles, RoomsError(message,
        code, detail) и обычные исключения (→ 500 engine_error).
        """
        try:
            yield
        except ApiError:
            raise
        except Exception as exc:  # noqa: BLE001 - доменные ошибки движка
            mapped = self.api_error_from(exc)
            if mapped is not None:
                self.log.error("движок: %s" % mapped.message, exc)
                raise mapped from exc
            message = (getattr(exc, "message_ru", None) or getattr(exc, "message", None)
                       or str(exc) or "Ошибка движка канбана")
            code = getattr(exc, "code", None)
            detail = getattr(exc, "detail", None)
            if not isinstance(detail, dict):
                detail = {}
            tail = getattr(exc, "stderr_tail", None)
            if tail:
                detail["stderr"] = str(tail)[-2000:]
            if code in ("bad_request", "forbidden", "not_found", "conflict"):
                status = {"bad_request": 400, "forbidden": 403, "not_found": 404, "conflict": 409}[code]
            else:
                status, code = 500, "engine_error"
            self.log.error("движок: %s" % message, exc)
            raise ApiError(status, message, code=code, detail=detail) from exc

    def api_error_from(self, exc: BaseException) -> ApiError | None:
        """Доменная ошибка → ApiError с кодом из API.md §1; None — не наш тип (→ 500).

        D6: блокировка/сбой SQLite — 503 ``engine_busy``/``engine_error`` с русским
        сообщением вместо «Внутренней ошибки сервера». D4/D5: занятый файл состояния —
        503 ``engine_error`` (данные не подменяются). Схема движка — 502.
        """
        code = getattr(exc, "code", None)
        message = (getattr(exc, "message_ru", None) or getattr(exc, "message", None))
        if not isinstance(code, str) or not message:
            return None
        if not hasattr(exc, "as_dict"):
            # EngineWriteError/RoomsError разбирает engine() по-старому (их коды — доменные)
            return None
        detail = getattr(exc, "detail", None)
        detail = dict(detail) if isinstance(detail, dict) else {}
        tail = getattr(exc, "stderr_tail", None)
        if tail:
            detail.setdefault("stderr", str(tail)[-2000:])
        if code == "db_busy":
            return ApiError(503, message, code="engine_busy", detail=detail)
        if code in ("db_error", "db_unreadable", "no_db", "engine_error"):
            return ApiError(503, message, code="engine_error", detail=detail)
        if code == "schema_drift":
            return ApiError(502, message, code="engine_error", detail=detail)
        if code in ("bad_request", "forbidden", "not_found", "conflict"):
            status = {"bad_request": 400, "forbidden": 403, "not_found": 404, "conflict": 409}[code]
            return ApiError(status, message, code=code, detail=detail)
        return None

    # --- запуск/остановка ---
    def start_watcher(self) -> None:
        self.watcher.start()

    def stop(self) -> None:
        self.watcher.stop()
        try:                      # диктовка: выгрузить модель и погасить рабочий процесс
            self.mod("stt").shutdown()
        except Exception:         # noqa: BLE001 - остановка не должна падать
            pass

    # --- политика тела запроса (лимит и бинарность задаёт маршрут)
    def body_policy(self, path: str | None = None) -> dict:
        """Лимит тела по маршруту: по умолчанию 8 МиБ JSON, у диктовки — 64 МиБ аудио."""
        return paste_body_policy(path or "") or stt_body_policy(path or "")

    #: POST-маршруты, которые ничего не меняют в данных (предпросмотр/выбор файла/
    #: журнал клиента/распознавание): после них кэш чтения сбрасывать незачем.
    READ_ONLY_POSTS = ("/api/client/log", "/api/stt/", "/api/files/", "/api/attach/",
                       "/api/notify/", "/api/open", "/api/artifacts/",
                       "/api/rooms/check-dir", "/api/today/seen")

    # --- маршрутизация ---
    def dispatch(self, method: str, path: str, query: dict, body: dict):
        for route_method, pattern, handler in ROUTES:
            if route_method != method:
                continue
            match = pattern.fullmatch(path)
            if match:
                params = {key: unquote(value) for key, value in match.groupdict().items() if value is not None}
                result = getattr(self, handler)(query, body, **params)
                if method != "GET" and not str(path).startswith(App.READ_ONLY_POSTS):
                    # 1.18.4: действие пользователя (ответ, решение, шаг, перенос)
                    # обнуляет кэш чтения сразу: stale-while-revalidate не имеет
                    # права отдать ответ до действия.
                    invalidate = getattr(self, "_invalidate_read_cache", None)
                    if callable(invalidate):
                        try:
                            invalidate()
                        except Exception:      # noqa: BLE001 - кэш вторичен
                            pass
                if isinstance(result, tuple) and len(result) == 3:
                    return result
                # Обработчик отдал только данные (миксин новой подсистемы) - это 200, не сбой.
                return 200, result, {"Cache-Control": "no-store"}
        for _method, pattern, _handler in ROUTES:
            if pattern.fullmatch(path):
                raise err(405, "Метод %s не поддерживается" % method, method=method, path=path)
        raise err(404, "Неизвестный эндпоинт", path=path)

    # --- общие чтения ---
    def _app_info(self) -> dict:
        return {"name": APP_NAME, "version": config.VERSION, "port": self.port,
                "started_at": self.started_at, "uptime_s": max(0, int(time.time()) - self.started_at),
                "sandbox": bool(self.cfg.sandbox), "tz": http_util.local_tz_name()}

    def _engine_health(self) -> dict:
        board = self.board
        try:
            with self._engine_deadline(3.0):
                res = self.call("engine_read", "health",
                                ((self.cfg, board), {}), ((self.cfg,), {"board": board}))
            return self._normalise_engine_health(res, board)
        except ApiError as exc:
            if exc.status != 501:
                self.log.error("engine_read.health", exc)
        except Exception as exc:  # noqa: BLE001 - health не должен падать
            self.log.error("engine_read.health", exc)
        return self._normalise_engine_health({}, board)

    @contextlib.contextmanager
    def _engine_deadline(self, seconds: float):
        """D6: общий бюджет времени на блок чтения (health ≤3 с, тик watcher)."""
        module = None
        try:
            if self._has_mod("engine_db"):
                module = self.mod("engine_db")
        except ApiError:
            module = None
        if module is not None and hasattr(module, "deadline"):
            with module.deadline(seconds):
                yield
        else:
            yield

    def _normalise_engine_health(self, raw, board: str) -> dict:
        """Единая плоская форма API.md §3.1 (+ вложенные tasks/cli/gateway).

        Одна и та же форма и когда модуль готов, и когда его нет: набор ключей
        не меняется, различаются только значения.
        """
        raw = raw if isinstance(raw, dict) else {}
        nested = raw.get("engine") if isinstance(raw.get("engine"), dict) else None
        flat = bool(nested is None and ("db" in raw or "cli" in raw))
        src = raw if flat else (nested or {})
        tasks = src.get("tasks") if isinstance(src.get("tasks"), dict) else {}
        ok = bool(raw.get("ok")) if not flat else bool(src.get("ok", raw.get("ok")))
        warning = src.get("warning", src.get("error"))
        if not ok and not warning:
            warning = "Движок канбана недоступен"
        cli = src.get("cli") if isinstance(src.get("cli"), dict) else {}
        gateway = src.get("gateway") if isinstance(src.get("gateway"), dict) else {}
        db_path = src.get("db") or src.get("board_db") or str(self.cfg.kanban_db(board))
        cli_path = str(cli.get("path") or self.cfg.hermes_cli or "")
        return {"ok": ok, "warning": warning, "board": src.get("board") or board,
                "mock": False,          # живой движок: тот же ключ, что у мока (fixtures/health.json)
                "db": db_path,
                "db_exists": bool(src.get("db_exists", bool(src))),
                "schema_ok": bool(src.get("schema_ok")),
                "schema_version": src.get("schema_version"),
                "schema_missing": src.get("schema_missing") or [],
                "kanban_home": src.get("kanban_home") or str(self.cfg.kanban_home),
                "db_bytes": src.get("db_bytes"),
                "tasks": {"total": int(tasks.get("total") or 0), "done": int(tasks.get("done") or 0),
                          "blocked": int(tasks.get("blocked") or 0),
                          "active": int(tasks.get("active") or 0)},
                "cli": {"ok": cli_available(cli_path), "path": cli_path},
                "gateway": {"running": bool(gateway.get("running")),
                            "pid": gateway.get("pid"), "state": gateway.get("state") or "unknown",
                            "age_s": gateway.get("age_s")}}

    def _dispatcher(self) -> dict:
        try:
            res = self.call("engine_read", "dispatcher_status", ((self.cfg,), {}))
            return res if isinstance(res, dict) else {}
        except ApiError as exc:
            if exc.status != 501:
                self.log.error("dispatcher_status", exc)
        except Exception as exc:  # noqa: BLE001
            self.log.error("dispatcher_status", exc)
        return {"ok": False, "state": "unknown", "pid": None, "updated_at": None,
                "warning": "Состояние диспетчера недоступно"}

    def _dispatcher_short(self) -> dict:
        state = self._dispatcher()
        return {"ok": bool(state.get("ok")), "state": state.get("state") or "unknown",
                "warning": state.get("warning")}

    def _engine_brief(self) -> dict:
        health = self._engine_health()
        return {"ok": bool(health.get("ok")), "board": health.get("board") or self.board,
                "warning": health.get("warning")}

    def _records(self, room_id, quiet: bool = False) -> list:
        if not room_id:
            return []
        try:
            rows = self.call("registry", "list_requests", ((self.cfg, room_id), {"limit": 100}))
        except TypeError:
            rows = []
        except ApiError as exc:
            if quiet or exc.status == 501:
                return []
            self.log.error("реестр %s" % room_id, exc)
            raise
        except Exception as exc:  # noqa: BLE001
            if quiet:
                return []
            self.log.error("реестр %s" % room_id, exc)
            raise ApiError(502, "Не удалось прочитать реестр задач", detail={"room": room_id}) from exc
        if isinstance(rows, dict):
            rows = rows.get("requests") or rows.get("items") or []
        out = []
        for rec in rows or []:
            if not isinstance(rec, dict):
                continue
            if rec.get("room") and rec.get("room") != room_id:
                continue
            out.append(rec)
        return out

    def _rooms(self, include_archived: bool = True) -> list:
        try:
            rows = self.call("rooms", "list_rooms", ((self.cfg,), {"include_archived": include_archived}))
        except ApiError:
            raise
        if isinstance(rows, dict):
            rows = rows.get("rooms") or rows.get("items") or []
        out = [r for r in rows or [] if isinstance(r, dict)]
        if not include_archived:
            out = [r for r in out if not r.get("archived")]
        return out

    def _room_groups(self) -> list:
        """Группы комнат для левого меню (W29-P7); сбой реестра — «групп нет»."""
        try:
            groups = self.call("rooms", "list_groups", ((self.cfg,), {}))
        except Exception:  # noqa: BLE001 - меню важнее групп
            return []
        return [g for g in groups or [] if isinstance(g, dict) and g.get("id")]

    def _room(self, room_id: str) -> dict:
        room = self.call("rooms", "get_room", ((self.cfg, room_id), {}), ((self.cfg,), {"room_id": room_id}))
        if not room or not isinstance(room, dict):
            raise err(404, "Комната не найдена", room=room_id)
        return room

    def _summary(self, room: dict, root_id: str, extra=None, critic=None, answers=None) -> dict:
        board = room.get("board") or self.board
        res = self.call("engine_read", "request_summary",
                        ((self.cfg, board, root_id, list(extra or [])),
                         {"room": room, "critic": critic, "answers": answers}),
                        ((self.cfg, board, root_id, list(extra or [])), {"room": room}),
                        ((self.cfg, board, root_id), {"room": room}))
        return res if isinstance(res, dict) else {}

    def _detail(self, room: dict, root_id: str, extra=None, critic=None, answers=None,
                include_heartbeat: bool = False) -> dict:
        """Деталь задачи из движка + карта проекта.

        1.18.2: сборка детали — самый дорогой пересчёт на чтении (доска, дерево,
        факты попыток); отдаём её из кэша по отпечатку доски и файлов комнаты.
        Отпечаток меняется от нового события/комментария/прогона/статуса карточки
        — тогда деталь собирается заново; потолок ``TTL_LONG`` страхует от
        источников в профилях (сессии, разрешения). Возвращаем копию: вызывающие
        дописывают поля в деталь.
        """
        board = room.get("board") or self.board
        cache_kind = ""
        cache_mark = ""
        cache_room = str((room or {}).get("id") or "") if isinstance(room, dict) else ""
        if cache_room and root_id:
            try:
                recs = [{"root_id": root_id, "extra_cards": list(extra or [])}]
                cache_mark = read_cache.fingerprint(self.cfg, room, recs, board)
                answers_key = hashlib.sha1(json.dumps(
                    answers or {}, ensure_ascii=False, sort_keys=True, default=str)
                    .encode("utf-8")).hexdigest()[:10]
                cache_kind = "detail_core:%s:%d:%d:%s" % (
                    root_id, 1 if include_heartbeat else 0,
                    1 if critic else 0, answers_key)
                hit = read_cache.lookup(cache_kind, cache_room, cache_mark,
                                        ttl=read_cache.TTL_LONG)
                if isinstance(hit, dict):
                    return copy.deepcopy(hit)
            except Exception:  # noqa: BLE001 - кэш вторичен, деталь важнее
                cache_kind = ""
                cache_mark = ""
        res = self.call("engine_read", "request_detail",
                        ((self.cfg, board, root_id, room, list(extra or [])),
                         {"critic": critic, "answers": answers,
                          "include_heartbeat": bool(include_heartbeat)}),
                        ((self.cfg, board, root_id, room, list(extra or [])),
                         {"critic": critic, "answers": answers}),
                        ((self.cfg, board, root_id, room, list(extra or [])), {}),
                        ((self.cfg, board, root_id, room.get("id"), list(extra or [])), {}),
                        ((self.cfg, board, root_id), {"room": room}))
        if not isinstance(res, dict):
            raise ApiError(502, "Движок вернул пустой ответ по задаче", detail={"rid": root_id})
        # WAVE 9 (§4): бриф/под-запрос — необязательные связи с картой проекта.
        try:
            res.update(self.call("plan", "detail_meta",
                                 ((self.cfg, room.get("id"), root_id), {})) or {})
        except Exception:  # noqa: BLE001 - карта вторична для страницы запроса
            res.setdefault("brief", False)
            res.setdefault("plan_link", None)
            res.setdefault("streams_summary", None)
        if cache_kind and cache_mark:
            try:
                read_cache.store(cache_kind, cache_room, cache_mark, copy.deepcopy(res))
            except Exception:  # noqa: BLE001 - кэш вторичен
                pass
        return res

    def _local_summary(self, room: dict, root_id: str, text: str = "", title: str = "",
                       critic: bool = False, mode: str = "auto") -> dict:
        full = title or derive_title(text)
        return {"id": root_id, "room": room.get("id"), "title": full,
                # W17-B §4: короткое название есть даже когда движок недоступен
                "title_short": short_title(full),
                "title_source": "derived", "title_locked": False,
                "status": "queued", "status_reason": None, "mode": mode,
                "critic": {"enabled": bool(critic), "state": "off", "verdict": None, "round": 0},
                "created_at": int(time.time()), "started_at": None, "finished_at": None,
                "duration_s": None, "progress": {"done": 0, "total": 0, "percent": 0},
                "assignee": None, "needs_you": False, "preview": preview(text), "archived": False}

    def _summary_or_local(self, room: dict, root_id: str, text: str = "", title: str = "",
                          critic: bool = False, mode: str = "auto", answers=None) -> dict:
        """Сводка запроса; при любом сбое чтения — локальная (карточка уже есть, D8).

        Раньше ``EngineError``/``ValueError`` из ``request_summary`` давали HTTP 500
        после успешного ``create``: пользователь видел ошибку, повторял отправку и
        получал вторую карточку. Теперь ответ 201 с усечённой сводкой и warning.
        """
        try:
            summary = self._summary(room, root_id, [], critic, answers)
            if summary:
                return summary
        except ApiError as exc:
            self.log.warning("request_summary %s: %s" % (root_id, exc.message))
        except Exception as exc:  # noqa: BLE001 - карточка уже создана, 500 не отдаём
            self.log.warning("request_summary %s: %s" % (root_id, exc))
        summary = self._local_summary(room, root_id, text, title, critic, mode)
        summary["degraded"] = True
        summary["warning"] = {"code": "summary_unavailable",
                              "message": "Задача создана, но сводку прочитать не удалось — "
                                         "детали появятся, когда движок освободится."}
        return summary

    def _find_record(self, rid: str):
        for room in self._rooms():
            for rec in self._records(room.get("id"), quiet=True):
                if rec.get("root_id") == rid:
                    return room, rec
        # W38 K2: подзадача с доски (в т.ч. сирота, которой нет в реестре) — тоже
        # полноценная задача комнаты: ищем карточку по tenant комнаты.
        for room in self._rooms():
            try:
                tenant = str(room.get("tenant") or ("room:%s" % (room.get("id") or "")))
                board = room.get("board") or self.board
                for task in self.call("engine_read", "tasks_of_tenant",
                                      ((self.cfg, board, tenant), {"limit": 1000})) or []:
                    if str((task or {}).get("id") or "") == str(rid):
                        return room, {"root_id": str(rid), "title": task.get("title") or "",
                                      "text": task.get("body") or "", "kind": "subtask",
                                      "created_at": int(task.get("created_at") or 0),
                                      "extra_cards": [], "critic": False, "adopted": False,
                                      "ingested": {}, "retargeted": False}
            except Exception:  # noqa: BLE001 - поиск по доске вторичен
                continue
        raise err(404, "Задача не найдена", reason="not_root", rid=rid)

    def _register(self, room: dict, record: dict) -> None:
        try:
            self.call("registry", "add_request",
                      ((self.cfg, room.get("id"), record), {}),
                      ((self.cfg, dict(record, room=room.get("id"))), {}))
        except Exception as exc:  # noqa: BLE001 - карточка уже создана, реестр вторичен
            self.log.error("реестр: не удалось записать %s" % record.get("root_id"), exc)

    def _room_summary(self, room: dict) -> dict:
        rid = room.get("id")
        cached = self.watcher.summary_for(rid) if self.watcher else None
        cached = cached or {}
        counters = dict(cached.get("counters") or {"working": 0, "needs_you": 0, "done_today": 0})
        # W17-R §1 (B-8): этапы — свойство комнаты. Нет этапов — нет и чипа этапа,
        # даже если в кэше вотчера осталась старая фаза из прежней константы.
        # Нет этапов у комнаты — нет и чипа этапа. Текущий этап даёт наблюдатель
        # (кэш), а не расчёт на каждом запросе: ETag комнаты не должен «дрожать».
        phases = phase_book.phases_of(self.cfg, room)
        phase = cached.get("phase") if phases else None
        return {"id": rid, "title": room.get("title") or rid, "icon": room.get("icon") or "folder",
                "archived": bool(room.get("archived")), "orchestrator": room.get("orchestrator"),
                "critic": room.get("critic"), "members_count": len(room.get("members") or []),
                "project_dir": str(room.get("project_dir") or ""),
                "mode_default": room.get("mode_default") or "auto",
                "critic_pass": bool(room.get("critic_pass")),
                "max_rounds": int(room.get("max_rounds") or 1),
                # Режим критика (W13-E §9): отдаём и в списке — бейдж «до одобрения»
                # не должен требовать отдельного запроса детали комнаты.
                "critic_mode": str(room.get("critic_mode") or "rounds"),
                "critic_round_cap": int(room.get("critic_round_cap") or 12),
                # Проектный режим — настройка самой комнаты (A1/A2), отдаём и в списке,
                # чтобы бейдж «проектный режим» не требовал отдельного запроса.
                "launch_mode": str(room.get("launch_mode") or "plan_first"),
                "max_parallel_streams": int(room.get("max_parallel_streams") or 2),
                "project_mode": bool(room.get("project_mode")),
                # 1.17.0: шкала доверия руководителю (0…4) — в списке комнат.
                "decision_trust": int(room.get("decision_trust")
                                      if room.get("decision_trust") is not None else 2),
                "decision_trust_label": room.get("decision_trust_label") or "",
                # Этапы комнаты — в списке, чтобы карта не делала лишний запрос.
                "phases": phases,
                # W20 §1.7: предложение этапов руководителем — состояние и подпись
                # для бейджа/строки сводки (полное предложение — в детали комнаты).
                "phases_proposal": phase_book.proposal_of(room),
                "phases_proposal_text": phase_book.state_text(room.get("phases_proposal")),
                # W20: «Ход работы» и автообновление свода — настройки самой комнаты,
                # нужны и в списке (боковое меню, бейджи) без отдельного запроса.
                "worklog_mode": room.get("worklog_mode") or "full",
                "digest_every_min": room.get("digest_every_min") if room.get("digest_every_min") is not None else 2,
                "worklog": room.get("worklog") or {},
                "auto_svod": room.get("auto_svod") is not False,
                "auto_svod_quiet_s": int(room.get("auto_svod_quiet_s") or 180),
                "auto_svod_min_gap_s": int(room.get("auto_svod_min_gap_s") or 600),
                # W29-P7: устройство левого меню — порядок, закрепление и группа.
                "order": int(room.get("order") or 0),
                "pinned": bool(room.get("pinned")),
                "group": str(room.get("group") or ""),
                "counters": counters,
                # W38 K5: «ждёт вас» числом — в списке комнат (как на задаче).
                "waiting_you": int(counters.get("needs_you") or 0),
                "phase": phase,
                "updated_at": int(cached.get("updated_at") or room.get("created_at") or 0)}

    def _room_detail(self, room: dict) -> dict:
        summary = self._room_summary(room)
        detail = {key: value for key, value in room.items()
                  if key not in ("counters", "phase", "dispatcher")}
        detail.update({"counters": summary["counters"], "phase": summary["phase"],
                       "phases": summary.get("phases") or [],
                       # W20 §1.7: предложение этапов и его короткая подпись — в карточке комнаты.
                       "phases_proposal": summary.get("phases_proposal"),
                       "phases_proposal_text": summary.get("phases_proposal_text") or "",
                       # 1.17.0: шкала доверия руководителю (0…4, по умолчанию 2).
                       "decision_trust": int(room.get("decision_trust")
                                             if room.get("decision_trust") is not None else 2),
                       "dispatcher": self._dispatcher_short()})
        # Модель/провайдер/мышление участников (WAVE10): model_settings + agent_default
        # у каждого участника и общая карта agent_models_meta. Модуль не готов — Room без них.
        try:
            decorate = self.call("agent_models", "decorate_room", ((self.cfg, detail), {}))
        except ApiError as exc:
            self.log.warning("модели участников: %s" % exc.message)
            return detail
        except Exception as exc:  # noqa: BLE001 - комната важнее настроек модели
            self.log.warning("модели участников: %s" % exc)
            return detail
        return decorate if isinstance(decorate, dict) else detail

    def _limit(self, query: dict, default: int = 20, high: int = 100) -> int:
        raw = (query.get("limit") or [""])[0].strip()
        if not raw:
            return default
        try:
            value = int(raw)
        except ValueError:
            raise err(400, "Параметр limit должен быть числом", field="limit") from None
        if value < 1 or value > high:
            raise err(400, "Параметр limit вне диапазона 1..%d" % high, field="limit", limit=value)
        return value

    def _csv(self, query: dict, name: str) -> list:
        out: list = []
        for part in (query.get(name) or [""])[0].split(","):
            part = part.strip()
            if part and part not in out:
                out.append(part)
        return out

    def _roster_names(self):
        try:
            items = self.call("engine_write", "list_profiles", ((self.cfg,), {}))
        except ApiError:
            return None
        except Exception:  # noqa: BLE001
            return None
        if isinstance(items, dict):
            items = items.get("items") or []
        # engine_write.list_profiles отдаёт "name", фейки/карточки — "profile": понимаем оба
        names = {str(item.get("profile") or item.get("name"))
                 for item in items or []
                 if isinstance(item, dict) and (item.get("profile") or item.get("name"))}
        return names

    # --- служебные ---
    def _backlog(self, room_id: str) -> dict:
        with self.engine():
            view = self.call("ingest", "backlog_view", ((self.cfg, room_id), {}))
        if isinstance(view, list):
            view = {"items": view}
        if not isinstance(view, dict):
            view = {"items": []}
        items = view.get("items") or []
        view["room"] = view.get("room") or room_id
        view["items"] = items
        view["counts"] = view.get("counts") or _backlog_counts(items)
        view.setdefault("updated_at", int(time.time()))
        # W17-B §7 (B7): статус вопроса берётся из реестра ответов (единственный
        # источник истины), близнецы схлопываются, служебные вопросы скрываются.
        # Читается каждый раз заново — поэтому ответ виден в «От вас нужно» сразу, без
        # ожидания следующего прохода плана. Данные на диске не меняются.
        if self._has_mod("answers"):
            try:
                # W32-A1 §4 (Д58): один источник правды — состояние задачи. Принятые и
                # архивные задачи не спрашивают человека: их хвосты уходят в
                # `closed_leftovers`, а не в «От вас нужно» и не в счётчики.
                states = {}
                roots = sorted({str(item.get("source_request"))
                                for item in view.get("items") or []
                                if isinstance(item, dict) and item.get("source_request")})
                if roots:
                    try:
                        room = self._room(room_id)
                    except ApiError:
                        room = {}
                    with self.engine():
                        states = self.call("engine_read", "request_states",
                                           ((self.cfg, room.get("board") or self.board, roots),
                                            {})) or {}
                view = self.mod("answers").backlog_overlay(
                    view, self._records(room_id, quiet=True), states)
            except Exception as exc:  # noqa: BLE001 - бэклог важнее меток
                self.log.warning("бэклог: наложение ответов %s: %s" % (room_id, exc))
        # W34-G3 (P1-5): одна цифра «Скрыто повторов» в задаче и на вкладке.
        # Файл бэклога — снимок приёма карточек и может не знать вопроса, который
        # уже есть в карточке; деталь читает доску напрямую. Вкладка складывает
        # те же повторы, что отдаёт деталь каждой задачи (`answers.room_repeats`,
        # внутри — тот же `questions.shape`). Чтение, не запись; короткий кэш.
        if self._has_mod("questions"):
            try:
                room = self._room(room_id)
                view = self.mod("answers").room_repeats(
                    view, self._records(room_id, quiet=True),
                    lambda root, rec: self._detail(room, root, rec.get("extra_cards"),
                                                   rec.get("critic"), rec.get("answers")),
                    lambda detail, stored: self.mod("questions").shape(
                        detail, room_id=str(room.get("id") or room_id),
                        cfg=self.cfg, stored=stored, persist=False),
                    room_id=room_id, log=self.log)
            except Exception as exc:  # noqa: BLE001 - повторы вторичны для вкладки
                self.log.warning("бэклог: повторы задач %s: %s" % (room_id, exc))
        return view

    def _report_csp(self) -> str:
        try:
            headers = self.call("reports", "html_headers", ((), {}))
            if isinstance(headers, dict):
                return str(headers.get("Content-Security-Policy") or headers.get("csp")
                           or http_util.HTML_CSP)
        except Exception:  # noqa: BLE001 - CSP по умолчанию всегда безопасна
            pass
        return http_util.HTML_CSP

    def _file_guard(self, path: str):
        """Проверка пути до files.py: белые корни, чёрный список имён, 404 внутри корня."""
        resolved = config.path_allowed(self.cfg, path)
        if resolved is not None:
            return resolved
        try:
            candidate = Path(path).resolve(strict=False)
        except (OSError, ValueError):
            candidate = None
        inside = False
        if candidate is not None:
            for root in self.cfg.allowed_roots:
                try:
                    candidate.relative_to(Path(root).resolve())
                    inside = True
                    break
                except (OSError, ValueError, TypeError):
                    continue
        if not inside:
            raise err(403, "Файл вне разрешённых каталогов", reason="outside_roots", path=path)
        if candidate is not None and candidate.is_file():
            raise err(403, "Файл запрещён к показу: имя или тип вне белого списка",
                      reason="blacklisted", path=path)
        raise err(404, "Файл не найден", path=path)

    def _passthrough_error(self, status: int, payload, path: str) -> ApiError:
        message = ""
        if isinstance(payload, (bytes, bytearray)):
            message = bytes(payload).decode("utf-8", "replace")
        message = (message or "").strip()[:300] or "Файл недоступен"
        return ApiError(int(status), message, detail={"path": path})

# --- таблица маршрутов -----------------------------------------------------
_ROOM = r"(?P<room_id>[a-z][a-z0-9_-]{1,31})"
_RID = r"(?P<rid>t_[A-Za-z0-9_]+)"
ROUTES = [(method, re.compile(pattern), handler) for method, pattern, handler in [
    ("GET", r"/api/health", "h_health"),
    ("GET", r"/api/stt/status", "h_stt_status"),
    ("POST", r"/api/stt/transcribe", "h_stt_transcribe"),
    ("GET", r"/api/stt/dictionary", "h_stt_dictionary_get"),
    ("PUT", r"/api/stt/dictionary", "h_stt_dictionary_put"),
    ("POST", r"/api/stt/learn", "h_stt_learn"),
    ("GET", r"/api/logs", "h_logs"),
    ("GET", r"/api/config", "h_config"),
    ("GET", r"/api/profiles", "h_profiles"),
    ("GET", r"/api/dispatcher/preview", "h_dispatcher_preview"),
    ("POST", r"/api/dispatcher/kick", "h_kick"),
    ("GET", r"/api/rooms", "h_rooms"),
    # ВАЖНО: раньше маршрута комнаты по id — иначе «summary» матчится как id комнаты.
    ("GET", r"/api/rooms/summary", "h_rooms_summary"),
    ("POST", r"/api/rooms", "h_room_create"),
    ("POST", r"/api/rooms/check-dir", "h_room_check_dir"),
    # W29-P7: порядок меню — перетаскивание, закрепление, группы комнат.
    ("PUT", r"/api/rooms/order", "h_rooms_order_put"),
    ("GET", r"/api/rooms/" + _ROOM, "h_room_get"),
    ("PATCH", r"/api/rooms/" + _ROOM, "h_room_patch"),
    ("POST", r"/api/rooms/" + _ROOM + r"/archive", "h_room_archive"),
    # Этапы проекта: предложение руководителя (W20 §1.7, F-2).
    ("POST", r"/api/rooms/" + _ROOM + r"/phases/proposal", "h_phases_proposal"),
    ("POST", r"/api/rooms/" + _ROOM + r"/phases/propose", "h_phases_propose"),
    ("POST", r"/api/rooms/" + _ROOM + r"/members", "h_member_add"),
    ("DELETE", r"/api/rooms/" + _ROOM + r"/members/(?P<profile>[A-Za-z0-9_.\-]{1,64})", "h_member_remove"),
    # Особые указания участнику этой комнаты (WAVE9 §9): только реестр комнаты.
    ("PUT", r"/api/rooms/" + _ROOM + r"/agents/(?P<profile>[A-Za-z0-9_.@+\-]{1,64})/notes",
     "h_agent_notes_put"),
    # Подпись участника в комнате (WAVE13 §11): «Имя — должность», файлы профиля не меняются.
    ("PUT", r"/api/rooms/" + _ROOM + r"/agents/(?P<profile>[A-Za-z0-9_.@+\-]{1,64})/label",
     "h_agent_label_put"),
    ("GET", r"/api/rooms/" + _ROOM + r"/requests", "h_requests"),
    ("POST", r"/api/rooms/" + _ROOM + r"/requests", "h_request_create"),
    ("GET", r"/api/rooms/" + _ROOM + r"/candidates", "h_candidates"),
    ("GET", r"/api/requests/" + _RID, "h_request_get"),
    # Переименование запроса пользователем (W17-B §4): title_source=user, title_locked.
    ("PATCH", r"/api/requests/" + _RID, "h_request_patch"),
    ("POST", r"/api/requests/" + _RID + r"/actions", "h_request_actions"),
    ("POST", r"/api/requests/" + _RID + r"/messages", "h_request_messages"),
    ("GET", r"/api/rooms/" + _ROOM + r"/team", "h_team"),
    ("GET", r"/api/rooms/" + _ROOM + r"/roadmap", "h_roadmap"),
    ("GET", r"/api/rooms/" + _ROOM + r"/backlog", "h_backlog"),
    ("POST", r"/api/rooms/" + _ROOM + r"/backlog/(?P<item_id>[^/]+?)/ask", "h_backlog_ask"),
    ("POST", r"/api/rooms/" + _ROOM + r"/backlog/(?P<item_id>[^/]+)", "h_backlog_set"),
    ("GET", r"/api/rooms/" + _ROOM + r"/reports", "h_reports"),
    ("GET", r"/api/reports/" + _ROOM + r"/(?P<key>[^/]+)", "h_report_get"),
    ("GET", r"/reports/" + _ROOM + r"/(?P<key>[^/]+)/(?P<rel>.+)", "h_report_file"),
    ("GET", r"/reports/" + _ROOM + r"/(?P<key>[^/]+)", "h_report_file"),
    ("GET", r"/api/rooms/" + _ROOM + r"/journal", "h_journal"),
    ("GET", r"/api/search", "h_search"),
    ("GET", r"/api/file", "h_file"),
    # W26-D4: существование файла для чипов-ссылок свода («не найден» вместо ложной кнопки).
    ("GET", r"/api/files/info", "h_files_info"),
    ("POST", r"/api/open", "h_open"),
    # W26-D3: «Открыть» (файл в программе по умолчанию) и «Показать в папке» —
    # серверные действия, браузер новые окна внутри Hermes Desktop не открывает.
    ("POST", r"/api/files/launch", "h_files_launch"),
    # B-22 WAVE19: прежний адрес «В проводнике» для файлов комнаты — оставлен
    # для совместимости (W26-D3), новое имя — /api/files/launch {mode:"reveal"}.
    ("POST", r"/api/artifacts/open", "h_artifact_open"),
    # W28-A (дефект 4): окно выбора файлов Windows для скрепки — несколько файлов
    # за раз, пути возвращает сервер (браузер полный путь не отдаёт).
    ("POST", r"/api/files/pick", "h_files_pick"),
    # W28-A: проверка вложений до отправки (имя, размер, «похоже на секрет»)
    # и действия чипа — «Открыть» / «Открыть в папке».
    ("POST", r"/api/files/attach-check", "h_files_attach_check"),
    ("POST", r"/api/files/attach-open", "h_files_attach_open"),
    ("GET", r"/api/ics", "h_ics"),
    ("GET", r"/api/export/request/" + _RID + r"\.md", "h_export_md"),
    ("GET", r"/api/export/request/" + _RID + r"\.html", "h_export_html"),
    ("POST", r"/api/rooms/" + _ROOM + r"/consolidate", "h_consolidate"),
    ("POST", r"/api/adopt", "h_adopt"),
]]

# --- карта проекта (WAVE 9) ------------------------------------------------
# Один блок подключения: методы ``PlanRoutes`` на ``App`` + строки в ``ROUTES``.
from server.routes_plan import install_plan_routes                    # noqa: E402

install_plan_routes(App, ROUTES)

# --- модель участника комнаты (WAVE 10) ------------------------------------
# Один блок подключения: методы ``ModelRoutes`` на ``App`` + строки в ``ROUTES``.
from server.routes_models import install_model_routes                    # noqa: E402

install_model_routes(App, ROUTES)

# --- защита выбора модели на доске (W29-P10) -------------------------------
# Статус/установка/удаление триггера БД — только по явному действию человека.
from server.routes_models_trigger import install_model_trigger_routes      # noqa: E402

install_model_trigger_routes(App, ROUTES)

# --- особенности для этой комнаты (WAVE14 пакет I, пункт 13) ----------------
# Записи участникам, журнал изменений и откат: ``server/routes_notes.py``.
from server.routes_notes import install_notes_routes                      # noqa: E402

install_notes_routes(App, ROUTES)

# --- проверка системы (WAVE 12) --------------------------------------------
# Один блок подключения: методы ``DiagRoutes`` на ``App`` + строки в ``ROUTES``.
from server.routes_diag import install_diag_routes                        # noqa: E402

install_diag_routes(App, ROUTES)

# --- длинная диктовка (WAVE 13, пакет B) -----------------------------------
# Части записи на диск: ``/api/stt/recordings/*`` (см. server/routes_stt.py).
from server.routes_stt import install_stt_routes                          # noqa: E402

install_stt_routes(App, ROUTES)

# --- журнал открытий страницы (волна 32, пакет E, дефекты 51/55) ------------
# ``POST /api/client/log`` — одна строка «страница открыта: адрес, причина» в app.log.
from server.routes_client_log import install_client_log_routes              # noqa: E402

install_client_log_routes(App, ROUTES)

# --- состав комнаты: закрепление участника (волна 19, B-28) ----------------
# ``PATCH /api/rooms/{id}/members/{profile} {pinned}`` — флаг реестра комнаты.
from server.routes_members import install_member_routes                   # noqa: E402

install_member_routes(App, ROUTES)

# --- «Ход работы» запроса (W20 §1.6): лента событий агентов, только чтение ----------
# ``GET /api/requests/{id}/worklog`` — server/worklog.py + server/routes_worklog.py.
from server.routes_worklog import install_worklog_routes                        # noqa: E402

install_worklog_routes(App, ROUTES)

# --- экспорт свода одним действием (W20-U3, P13): заметки / HTML / печать ------------
# ``POST /api/requests/{id}/export`` с телом {format} — server/routes_export.py.
from server.routes_export import install_export_routes                          # noqa: E402

install_export_routes(App, ROUTES)

# --- «Разрешения агентам» (W22 §2): блокировки опасных команд в карточках ------------
# ``GET /api/approvals/grants``, ``POST /api/approvals/revoke``; поле ``approvals[]``
# в деталях запроса и действие ``{action:"approval"}`` — server/approvals.py.
from server.routes_approvals import install_approvals_routes                   # noqa: E402

install_approvals_routes(App, ROUTES)

# --- расход токенов запроса (W28-E): «Расход: N вызовов, M тыс. токенов» ------------
# ``GET /api/requests/{id}/usage`` — server/usage.py (state.db только на чтение).
from server.usage import install_usage_routes                                 # noqa: E402
install_usage_routes(App, ROUTES)
# 1.18.0 (F): расход комнаты/доски — отдельные маршруты, контракт usage не ломаем.
from server.spend_full import install_spend_routes                             # noqa: E402
install_spend_routes(App, ROUTES)

# --- расход и лимиты по провайдерам (W29-P9) ---------------------------------
# ``GET /api/limits`` — расход за 5 ч / сутки / неделю, прогноз, топ запросов;
# ``PUT /api/limits/settings`` — лимиты человека (``data/state/limits.json``).
from server.limits import install_limits_routes                                  # noqa: E402

install_limits_routes(App, ROUTES)

# --- защита денег: потолок стоимости карточки/задачи (волна 34, A2) -----------
# ``GET/PUT /api/cost-guard?room=`` — настройка комнаты (умолчание «выключено»).
# Расход, остановка по потолку и суточный аудит — server/cost_guard.py,
# server/audit_spend.py (зовёт сторож, не HTTP).
from server.cost_guard import install_cost_routes                                # noqa: E402

install_cost_routes(App, ROUTES)

# --- экран «Сегодня» (W24 §3.1, пакет N2): что ждёт человека ------------------
# ``GET /api/today`` — сводка по всем комнатам, ``POST /api/today/seen`` — отметка
# захода (``data/state/today.json``). Правила — server/today.py.
from server.routes_today import install_today_routes                             # noqa: E402

install_today_routes(App, ROUTES)

# --- дежурства и здоровье интеграций (W24 §3.2–3.3, пакет N4) -----------------
# ``GET /api/duties?room=``, ``PUT /api/rooms/{id}/duties``, ``GET /api/health/integrations``
# — server/duties.py, server/health.py, server/routes_duties.py.
from server.routes_duties import install_duties_routes                          # noqa: E402

install_duties_routes(App, ROUTES)

# --- реестр решений комнаты (W25 §M1): append-only, хеш-цепочка -----------------
# ``GET /api/rooms/{id}/registry`` — только чтение; запись — существующими
# действиями решения и приёмом ответа. Правила — server/decision_registry.py.
from server.routes_registry import install_registry_routes                       # noqa: E402

install_registry_routes(App, ROUTES)

# --- входящие комнаты (W26 §2, пакет D9): «Надиктовать» → разбор -------------
# ``GET/POST /api/rooms/{id}/inbox``, ``POST /api/rooms/{id}/inbox/{item}/actions``
# — server/inbox.py, server/routes_inbox.py.
from server.routes_inbox import install_inbox_routes                              # noqa: E402

install_inbox_routes(App, ROUTES)

# --- архив запросов (W29-P4): «не актуально → в архив», раздел «Архив», возврат --
# ``GET /api/rooms/{id}/archive``, ``POST …/archive``, ``POST …/archive/restore``
# — server/archive.py, server/routes_archive.py. Одиночные кнопки — действиями
# запроса: ``{action: "archive"|"unarchive"}`` (тот же модуль).
from server.routes_archive import install_archive_routes                          # noqa: E402

install_archive_routes(App, ROUTES)

# --- канбан задач комнаты (W30-D1): стадии, «Принята», паспорт в память --------
# ``GET /api/rooms/{id}/tasks`` — доска задач (стадии new/working/needs_you/review/
# done_system/accepted, счётчики колонок); ``{action:"accept"|"reopen_accepted"}``
# в ``POST /api/requests/{id}/actions`` — принятие (полная заморозка + паспорт)
# и возврат в работу. Правила — server/tasks_board.py, server/passports.py,
# routes_tasks.py; остановка идущих карточек — server/archive.py:stop_work.
from server.routes_tasks import install_tasks_routes                               # noqa: E402

install_tasks_routes(App, ROUTES)

# --- совместимость с Hermes (W29B-Q2): «Проверка» → что у участника от комнаты ---
# ``GET /api/rooms/{id}/parity`` — профиль, модель и её источник, инструменты,
# навыки, MCP, разрешения и расхождения с обычным запуском агента (только чтение);
# ``POST …/parity/fix {action:"reset_model"}`` — вернуть модель профиля участнику.
from server.routes_parity import install_parity_routes                            # noqa: E402

install_parity_routes(App, ROUTES)

# --- дела (W26 §1–2, пакет D5): долгоживущий объект комнаты ---------------------
# ``GET/POST /api/rooms/{id}/delos``, ``GET /api/delos[/{id}]``,
# ``POST /api/delos/{id}/actions`` — server/delo.py, server/routes_delo.py.
from server.routes_delo import install_delo_routes                               # noqa: E402

install_delo_routes(App, ROUTES)

# --- результаты комнаты (W29-P6): итоги завершённых запросов, «дела из запроса», --
# «этапы по выполненным запросам» (эвристика, без запуска модели) --------------
# ``GET /api/rooms/{id}/results``, ``POST …/delos/from-request``,
# ``POST …/phases/from-requests``, ``POST …/results/offer`` — server/results.py.
from server.routes_results import install_results_routes                          # noqa: E402

install_results_routes(App, ROUTES)

# --- уровни автономии комнаты (W27 §2, пакет E5) -------------------------------
# ``GET/POST /api/rooms/{id}/autonomy``, ``…/autonomy/journal``, ``…/autonomy/suggest``
# — server/autonomy.py, server/routes_autonomy.py. Запись в профили — только в их
# ``config.yaml`` (в песочнице — поддельный дом), копия старого файла — в
# ``data/backups/autonomy/``; реальные профили читаются только на чтение.
from server.routes_autonomy import install_autonomy_routes                        # noqa: E402

install_autonomy_routes(App, ROUTES)

# --- шкала важности и доверия руководителю (1.17.0) ----------------------------
# ``GET/POST /api/rooms/{id}/decision-trust``, ``POST /api/requests/{rid}/decision-trust``
# — server/importance.py (классификатор без LLM, политика автоматических решений
# руководителя), server/routes_importance.py. Профили Hermes не меняются.
from server.routes_importance import install_importance_routes                      # noqa: E402

install_importance_routes(App, ROUTES)

# --- вложения человека: окно выбора файлов (W28-A, дефект 4) -------------------
# ``POST /api/files/pick``, ``…/attach-check``, ``…/attach-open`` —
# server/routes_files_pick.py (проверка путей — server/attachments.py).
# Строки маршрутов добавлены выше, в общем списке ROUTES.
from server.routes_files_pick import install_pick_routes                           # noqa: E402

install_pick_routes(App)


# --- хранилище и Obsidian без дублей (W29-P8) --------------------------------
# ``GET /api/storage``, ``POST /api/storage/clean``, ``…/policy``,
# ``…/materials-policy``, ``…/rooms/{id}/materials-link`` — server/storage.py,
# server/routes_storage.py. Удаление — только внутри перечисленных корней и по
# явному подтверждению; Vault и Hermes не удаляются никогда.
from server.routes_storage import install_storage_routes                          # noqa: E402

install_storage_routes(App, ROUTES)


# --- вложения с пониманием (W29B-Q3): предпросмотр, расшифровка, OCR ----------
# ``GET /api/attach/preview``, ``GET /api/attach/file``, ``POST /api/attach/transcribe``,
# ``GET /api/attach/transcribe``, ``POST /api/attach/ocr`` — server/attach_preview.py,
# server/routes_attach_preview.py. Только чтение; расшифровка — штатный STT
# приложения (в песочнице ``TEAMROOM_STT_FAKE``), OCR — только при найденном
# tesseract (``TEAMROOM_OCR_FAKE``), ничего не устанавливаем.
from server.routes_attach_preview import install_attach_preview_routes             # noqa: E402

install_attach_preview_routes(App, ROUTES)


# --- вставка из буфера (W34-D2, Д82): ``POST /api/attachments/paste`` ---------
# server/attachments_paste.py, server/routes_attach_paste.py. Base64 до 20 МБ,
# проверка типа, запись только в ``<data>/attachments/<room>/<дата>/``.
from server.routes_attach_paste import install_attach_paste_routes, paste_body_policy  # noqa: E402

install_attach_paste_routes(App, ROUTES)


# --- результаты агентов (W30-E): кто что сделал, вывод, файлы, что осталось ---
# ``GET /api/requests/{id}/agent-results`` + ключ ``agent_results`` в детали задачи
# — server/agent_results.py, server/routes_agent_results.py. Собирается из дерева
# карточек и метаданных (`summary_md`, `artifacts`): моделей не вызывает, файлы
# только проверяет на существование.
from server.routes_agent_results import install_agent_results_routes                # noqa: E402

install_agent_results_routes(App, ROUTES)


# --- карта задачи (W32-D, дефект 39): узлы и связи из данных, без моделей -----
# ``GET /api/requests/{id}/map`` → ``{nodes, edges, counts, total, empty}`` —
# server/task_map.py, server/routes_map.py. Граф собирается из уже прочитанной
# детали задачи (этапы, вопросы, решения, файлы, карточки-дети) и, если пакет
# плана готов, из его пунктов и веток. Это НЕ «Карта проекта» комнаты
# (server/plan.py, вкладка «Карта проекта») — она не меняется.
from server.routes_map import install_map_routes                                    # noqa: E402

install_map_routes(App, ROUTES)


# --- интерактивный отчёт задачи (W33-R → W35-B, Д85): отчёт по РЕЗУЛЬТАТУ -----
# ``GET /api/requests/{id}/report`` — всегда 200 для существующей задачи:
# ``{state: ready|ask|none, source, report, question, built_from, can_build, ...}``.
# Действия ``report_build`` (по строке ТЗ/ключевому файлу/своду), ``report_set_source``
# («это не тот результат»), ``report_ask_answer`` (человек сказал, что считать
# результатом), ``report_import`` — server/routes_report_task.py,
# server/result_source.py, server/report_from_result.py. Модели не вызываются.
from server.routes_report_task import install_report_task_routes                    # noqa: E402

install_report_task_routes(App, ROUTES)


# --- рецепты комнаты (W29B-Q1): повторяющийся процесс одной кнопкой ----------
# ``GET/POST /api/rooms/{id}/recipes``, ``POST …/recipes/from-request``,
# ``PATCH/DELETE /api/rooms/{id}/recipes/{rid}``, ``POST …/{rid}/launch|restore``
# — server/recipes.py, server/routes_recipes.py. Запуск создаёт запрос с готовым
# планом и карточки шагов сразу с моделью комнаты (общий путь engine_write).
from server.routes_recipes import install_recipes_routes                         # noqa: E402

install_recipes_routes(App, ROUTES)


# --- уведомления Windows (W29B-Q6): по умолчанию выключены -------------------
# ``GET /api/notify`` — настройки, канал, тихие часы, журнал; ``PUT /api/notify/settings``;
# ``POST /api/notify/test`` — «Проверить». Один вызов из тика сторожа — server/watcher.py,
# правила и канал — server/notify.py; в песочнице ``TEAMROOM_NOTIFY_FAKE``.
from server.routes_notify import install_notify_routes                             # noqa: E402

install_notify_routes(App, ROUTES)


# --- второе мнение и версии свода (W29B-Q4): проверка на ДРУГОЙ модели ------------
# ``GET /api/requests/{id}/second-opinion`` — выбор модели, оценка расхода, что уже
# спрашивали; действие ``second_opinion`` (POST .../actions) — карточка-проверка.
# Только чтение каталога Hermes и выбор человека; профили не меняются.
from server.second_opinion import install_second_opinion_routes                  # noqa: E402

install_second_opinion_routes(App, ROUTES)


# --- «Итог дня» и поиск по памяти комнат (W29B-Q8) --------------------------
# ``GET /api/daily`` (что сделано/решено/ждёт/остановлено за сутки + расход),
# ``POST /api/daily/shorten`` («Короче» — один вызов дешёвой модели, стоимость
# известна до нажатия; в песочнице ``TEAMROOM_DAILY_FAKE``) — server/daily.py,
# server/routes_daily.py. ``GET /api/memory/search`` — «почему мы так решили»:
# реестр решений, своды, ответы, журнал, заметки Vault — server/memory_search.py.
# Только чтение, модели по умолчанию не вызываются.
from server.routes_daily import install_daily_routes                               # noqa: E402

install_daily_routes(App, ROUTES)

from server.memory_search import install_memory_search_routes                      # noqa: E402

install_memory_search_routes(App, ROUTES)


# --- предложение задач и проект «задача → подзадачи» (W30-B, §2) ---------------
# ``GET /api/requests/{id}/proposal``, ``POST …/proposal/decision``,
# ``POST …/proposal/resolve`` + ключи ``proposal``/``project`` в деталях задачи и
# действие ``split_to_tasks`` — server/projects.py, server/routes_projects.py.
# Подзадачи — отдельные задачи-корни; связь «родитель→подзадачи» живёт в
# data/state/<room>/projects.json, не в связях доски. Создание — только по
# явному решению человека, ничего не применяется само.
from server.routes_projects import install_project_routes                          # noqa: E402

install_project_routes(App, ROUTES)


# --- «План задачи» — пункты, обсуждение по пункту (W32-B1, дефекты 36/42/45) ---
# ``GET /api/requests/{id}/plan`` + поле ``plan`` в деталях задачи; действия
# ``plan_item`` / ``plan_approve`` / ``plan_reopen`` / ``branch_decide`` приходят
# общим маршрутом ``POST /api/requests/{id}/actions`` — server/task_plan.py,
# server/routes_task_plan.py. ``server/plan.py`` — это КАРТА ПРОЕКТА, не план задачи.
from server.routes_task_plan import install_task_plan_routes                       # noqa: E402

install_task_plan_routes(App, ROUTES)


# --- «ТЗ и итоговая сверка» — версии ТЗ, одобрение, сверка критика (W33-S1, Д66/Д67) ---
# ``GET /api/requests/{id}/spec`` + поле ``spec`` в деталях; действия ``spec_comment`` /
# ``spec_approve`` / ``spec_reopen`` — server/task_spec.py, server/routes_spec.py.
# ``spec_approve`` = ``plan_approve``: ТЗ и план — одна рабочая сущность, одно одобрение.
from server.routes_spec import install_spec_routes                                    # noqa: E402

install_spec_routes(App, ROUTES)


# --- «Пакет задачи» — утверждённый пакет и передача (W32-B2, дефекты 37/38/40/43) ---
# ``GET /api/requests/{id}/package`` + действия ``package_build`` / ``package_handover
# {room_id}`` общим маршрутом ``POST /api/requests/{id}/actions`` —
# server/package_export.py, server/routes_package.py. Пакет — два файла в каталоге
# данных приложения: «Утверждённый пакет» (только согласованное) и «Журнал
# обсуждения» (вся история). Передача создаёт задачу-корень в целевой комнате в
# `triage` без исполнителя: работа там НЕ запускается, решает человек.
from server.routes_package import install_package_routes                            # noqa: E402

install_package_routes(App, ROUTES)


# --- «Свод-картина» — схема блоков, решения, главные файлы (W33-S2, Д65/Д69/Д71/Д75) ---
# ``GET /api/requests/{id}/picture`` и ``GET …/files-check`` + поле ``picture`` в
# деталях; действие ``picture_request`` (просьба собрать картину) приходит общим
# маршрутом ``POST /api/requests/{id}/actions`` — server/picture.py,
# server/purity.py, server/routes_picture.py.
from server.routes_picture import install_picture_routes                              # noqa: E402

install_picture_routes(App, ROUTES)


# --- Доставка ввода и имя владельца (W34-C1, Д77 б/Д79/Д80) ---
# ``delivery`` у сообщений человека, ``activity`` и ``viewer`` в детали задачи;
# ``GET/POST /api/settings/owner`` и действие ``set_owner_name`` — подпись
# владельца (внутренний id `mikhail` не меняется) — server/delivery.py,
# server/routes_delivery.py.
from server.routes_delivery import install_delivery_routes                            # noqa: E402

install_delivery_routes(App, ROUTES)


# --- W36-P2: реакция руководителя на сообщение человека (K1, Д91) -------------
# ``reaction`` у каждого сообщения человека в детали задачи + ``last_reaction_at``;
# только разбор комментариев руководителя и карточки «Уточнение», без моделей —
# server/reaction.py, server/routes_reaction.py.
from server.routes_reaction import install_reaction_routes                            # noqa: E402

install_reaction_routes(App, ROUTES)


# --- W36-P2: возможности участников (K3, Д90) ---------------------------------
# ``GET /api/team/capabilities?room=<id>`` — субагенты включены/выключены, модель,
# лимит и причина; ТОЛЬКО чтение config.yaml профилей — server/team_capabilities.py,
# server/routes_team.py.
from server.routes_team import install_team_routes                                    # noqa: E402

install_team_routes(App, ROUTES)


# --- «Обсуждение внутри свода» (W33-S3, Д68/Д42/Д56-сервер) -------------------
# Поле ``svod_feedback`` в деталях задачи и ``GET /api/requests/{id}/svod-feedback``;
# действие ``svod_feedback`` приходит общим маршрутом ``POST /api/requests/{id}/actions``
# — server/svod_feedback.py, server/routes_svod_feedback.py.
from server.routes_svod_feedback import install_svod_feedback_routes                  # noqa: E402

install_svod_feedback_routes(App, ROUTES)


# --- W38-P2: привратник вопросов (K3, Д119 + Д101) -----------------------------
# ``POST /api/requests/{id}/questions/{qid}/reopen`` и ``…/confirm-close``;
# поля ``questions_open``/``questions_closed_auto``/``questions_returned`` в
# детали задачи — server/question_gate.py, server/routes_question_gate.py.
from server.routes_question_gate import install_question_gate_routes                # noqa: E402

install_question_gate_routes(App, ROUTES)


# --- W38 P1: прерванная работа (K4) и диагностика автозапусков (K6) ------------
from server.routes_interrupted import install_interrupted_routes                 # noqa: E402

install_interrupted_routes(App, ROUTES)


# --- сервер ----------------------------------------------------------------
class TeamRoomServer(ThreadingHTTPServer):
    """ThreadingHTTPServer + приложение; shutdown останавливает watcher.

    ``allow_reuse_address = False``: на Windows SO_REUSEADDR позволяет двум
    процессам слушать один порт — тогда «порт занят» молча не срабатывает.
    ``max_threads`` (D11) ограничивает число одновременных соединений: сверх лимита
    сразу уходит 503 ``server_busy``, а не растёт стек потоков.
    """

    daemon_threads = True
    allow_reuse_address = False
    max_threads = MAX_THREADS

    def __init__(self, address, app: App):
        self.http_app = app
        self._slots = threading.Semaphore(max(1, int(self.max_threads or MAX_THREADS)))
        super().__init__(address, http_util.Handler)

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            self._reject_busy(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    def _reject_busy(self, request) -> None:
        """503 без разбора запроса: поток не создаётся, сокет закрывается вежливо.

        На Windows `closesocket` при непрочитанном входящем теле шлёт RST, и
        клиент получает `ConnectionAbortedError 10053` вместо нашего 503
        (флейк `test_thread_cap_returns_503`). Поэтому: отдать ответ,
        `shutdown(SHUT_WR)`, коротко (≤0,2 с) дочитать вход и только затем
        закрыть — клиент успевает получить и разобрать ответ.
        """
        error = http_util.ApiError(
            503, "Сервер занят: слишком много одновременных запросов — повторите через секунду",
            code="server_busy", detail={"limit": int(self.max_threads or MAX_THREADS)})
        body = http_util.json_bytes(error.payload())
        head = ("HTTP/1.1 503 Service Unavailable\r\n"
                "Content-Type: application/json; charset=utf-8\r\n"
                "Content-Length: %d\r\n"
                "X-Content-Type-Options: nosniff\r\n"
                "Referrer-Policy: no-referrer\r\n"
                "X-Frame-Options: SAMEORIGIN\r\n"
                "Connection: close\r\n\r\n" % len(body))
        try:
            request.sendall(head.encode("ascii") + body)
        except OSError:
            pass
        finally:
            try:
                request.shutdown(socket.SHUT_WR)
            except OSError:
                pass
            self._drain_input(request, 0.2)
            try:
                request.close()
            except OSError:
                pass

    @staticmethod
    def _drain_input(request, budget: float) -> None:
        """Дочитать входящие байты (не дольше `budget` секунд), чтобы не было RST."""
        deadline = time.monotonic() + max(0.0, float(budget))
        try:
            request.settimeout(0.05)
            while time.monotonic() < deadline:
                if not request.recv(65536):
                    break
        except OSError:
            pass

    def shutdown(self):
        try:
            self.http_app.stop()
        finally:
            super().shutdown()

    def server_close(self):
        try:
            self.http_app.stop()
        finally:
            super().server_close()

    def finish_request(self, request, client_address):
        """Обработать соединение; обрыв клиентом (закрыл вкладку/браузер) — молча."""
        try:
            super().finish_request(request, client_address)
        except Exception as exc:  # noqa: BLE001 - не-обрывы уходят в handle_error
            if not http_util.is_client_disconnect(exc):
                raise

    def handle_error(self, request, client_address):
        """Обрывы соединения игнорируются; прочие сбои — в data/logs/app.log, не в stderr."""
        exc = sys.exception()
        if http_util.is_client_disconnect(exc):
            return
        try:
            self.http_app.log.error("сбой при обработке соединения от %s" % (client_address,), exc)
        except Exception:  # noqa: BLE001 - лог не должен ронять поток обработчика
            pass


def create_app(cfg=None, start_watcher: bool = True, port: int | None = None) -> TeamRoomServer:
    """Создать сервер (bind уже выполнен). ``serve_forever()``/``shutdown()`` — снаружи."""
    cfg = cfg or config.load()
    try:
        cfg.ensure_dirs()
    except OSError as exc:
        print("Не удалось создать каталоги данных: %s" % exc, file=sys.stderr)
    app = App(cfg, port=port if port is not None else cfg.port)
    try:
        app.call("rooms", "seed_defaults", ((cfg,), {}))
    except Exception as exc:  # noqa: BLE001 - старт не должен падать из-за модуля
        app.log.warning("rooms.seed_defaults недоступен: %s" % exc)
    # 1.18.0 (A1): у комнаты fn выбрать routine-модель, если её нет (только реестр комнат).
    try:
        app.call("rooms", "ensure_routine_defaults", ((cfg,), {}))
    except Exception as exc:  # noqa: BLE001 - старт важнее миграции
        app.log.warning("rooms.ensure_routine_defaults недоступен: %s" % exc)
    server = TeamRoomServer((cfg.host or "127.0.0.1", port if port is not None else cfg.port), app)
    app.port = server.server_address[1]
    # W38 K4: при старте сервера — уведомление «Работа прервалась: N» (без запуска работы).
    try:
        app.w38_startup_interrupted()
    except Exception as exc:  # noqa: BLE001 - старт важнее уведомления
        app.log.warning("уведомление о прерванной работе: %s" % exc)
    if start_watcher:
        app.start_watcher()
    return server


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Комната команды — локальный сервер (только 127.0.0.1)")
    parser.add_argument("--port", type=int, default=None, help="порт (по умолчанию 8777 или TEAMROOM_PORT)")
    parser.add_argument("--root", default=None,
                        help="папка приложения (по умолчанию — папка, где лежит server/)")
    parser.add_argument("--home", default=None,
                        help="папка данных (по умолчанию <root>/data или TEAMROOM_DATA)")
    parser.add_argument("--no-watcher", action="store_true", help="без фонового наблюдателя")
    args = parser.parse_args(argv)
    cfg = config.load()
    # Запуск из любой папки: все пути считаются от самого приложения, а не от cwd.
    if args.root:
        cfg.app_dir = Path(args.root).expanduser().resolve()
    if args.home:
        cfg.data_dir = Path(args.home).expanduser().resolve()
    if args.port:
        cfg.port = int(args.port)
    # Папка данных должна остаться доступной для файлов (её же видят вложения комнат).
    try:
        resolved_data = Path(cfg.data_dir).resolve()
        if not any(Path(root).resolve() == resolved_data for root in cfg.allowed_roots):
            cfg.allowed_roots.append(resolved_data)
    except OSError:
        pass
    try:
        server = create_app(cfg, start_watcher=not args.no_watcher, port=cfg.port)
    except OSError as exc:
        winerror = getattr(exc, "winerror", None)
        busy = winerror in (10048, 10013) or getattr(exc, "errno", None) in (48, 98, 99, 13)
        if busy:
            print("Порт %d занят — закройте другой экземпляр или укажите --port N." % cfg.port,
                  file=sys.stderr)
        else:
            print("Не удалось запустить сервер на 127.0.0.1:%d — %s" % (cfg.port, exc),
                  file=sys.stderr)
        return 2
    url = "http://127.0.0.1:%d" % server.server_address[1]
    print("Комната команды: %s" % url, flush=True)
    try:
        server.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        print("\nОстановлено.")
    finally:
        try:
            server.http_app.stop()
        except Exception:  # noqa: BLE001
            pass
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
