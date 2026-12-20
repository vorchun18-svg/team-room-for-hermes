"""GET-хендлеры «Комнаты команды» — миксин для ``App`` (server/app.py).

Здесь только чтение: комнаты, запросы, команда, дорожная карта, бэклог, отчёты,
журнал, поиск, файлы, календарь и экспорт. Никаких записей в домен.
"""
from __future__ import annotations

import copy
import os
import re
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import quote

try:  # пакетный и «плоский» импорт
    from . import config
    from . import http_util
    from . import statefiles as sf
    from .app_common import (ACTION_ALLOWED, ACTION_REQUIRED, ACTION_TEXT, BACKLOG_KINDS,
                             BACKLOG_STATUSES, MAX_ATTACH, MAX_NOTE, MAX_TEXT, PATCH_FIELDS,
                             ROOM_STATUSES, decode_cursor, derive_title, encode_cursor, make_slug,
                             preview)
    from .http_util import ApiError, Raw, err
    from .title_short import short_title as _short_title       # W17-B §4: короткое название
    from . import answers as _answers                          # W17-B §7: статус вопросов
    from . import reaction_notice as _reactions                # W20-U4: реакции руководителя
    from . import read_cache as _read_cache                    # W31-A1: кэш по отпечатку доски
except ImportError:  # pragma: no cover
    import config  # type: ignore
    import http_util  # type: ignore
    import statefiles as sf  # type: ignore
    from app_common import (ACTION_ALLOWED, ACTION_REQUIRED, ACTION_TEXT, BACKLOG_KINDS,  # type: ignore
                            BACKLOG_STATUSES, MAX_ATTACH, MAX_NOTE, MAX_TEXT, PATCH_FIELDS,
                            ROOM_STATUSES, decode_cursor, derive_title, encode_cursor, make_slug,
                            preview)
    from http_util import ApiError, Raw, err  # type: ignore
    from title_short import short_title as _short_title  # type: ignore
    import answers as _answers  # type: ignore
    import reaction_notice as _reactions  # type: ignore
    import read_cache as _read_cache  # type: ignore


def _stt_flag(cfg) -> bool:
    """Флаг `features.stt` для `/api/config`: доступна ли диктовка.

    Импорт ленивый и в try/except: модуль STT может отсутствовать (демо/старый
    стенд), и тогда конфиг обязан отвечать, а не падать. Ошибка внутри status()
    трактуется как «недоступно», без текста в ответе.
    """
    try:
        try:
            from . import stt as stt_mod
        except ImportError:  # «плоский» импорт (тесты, CLI)
            import stt as stt_mod  # type: ignore
        return bool((stt_mod.status(cfg) or {}).get("available"))
    except Exception:  # noqa: BLE001 — конфиг важнее диагностики
        return False


def _is_critic_rounds_question(text) -> bool:
    """Вопрос «сколько раундов/прогонов критика?» — то, что задано в комнате (§7в).

    Одно правило на деталь, бэклог и счётчики (W17-B §7): живёт в ``server/answers``.
    """
    return _answers.is_service_question(text)


def _journal_once(cfg, room_id, kind: str, text: str) -> bool:
    """Запись в журнал комнаты без дублей (тот же текст уже есть — не пишем)."""
    if not room_id:
        return False
    try:
        path = Path(cfg.state_dir) / str(room_id) / "journal.jsonl"
        with sf.lock_for(path):
            events = sf.read_jsonl(path)
            flat = " ".join(str(text or "").split())
            if any(" ".join(str(e.get("text") or "").split()) == flat for e in events):
                return False
            number = 0
            for event in events:
                ident = str(event.get("id") or "")
                if ident.startswith("j_") and ident[2:].isdigit():
                    number = max(number, int(ident[2:]))
            sf.append_jsonl(path, {"id": "j_%04d" % (number + 1), "room": str(room_id),
                                   "at": int(time.time()), "kind": kind, "actor": "app",
                                   "text": flat[:600]})
            return True
    except Exception:  # noqa: BLE001 - журнал вторичен для чтения страницы
        return False


def _stt_mode(cfg) -> str:
    try:
        try:
            from . import stt as stt_mod
        except ImportError:  # «плоский» импорт (тесты, CLI)
            import stt as stt_mod  # type: ignore
        return str((stt_mod.status(cfg) or {}).get("mode") or "none")
    except Exception:  # noqa: BLE001 — конфиг важнее диагностики
        return "none"


#: какие блоки `RequestDetail` можно заказать через `?fields=` (W17-B §5, B11).
#: Ядро `RequestSummary` отдаётся всегда — это ровно то, что нужно спискам и меню.
DETAIL_FIELDS = {
    "text": "text", "body_full": "body_full", "dispatcher": "dispatcher",
    "synthesis": "synthesis", "steps": "next_steps", "questions": "open_questions",
    "answers": "answers", "decisions": "decisions", "stage": "stage",
    "future_questions": "future_questions", "artifacts": "artifacts", "report": "report",
    "tree": "tree", "timeline": "timeline", "thread": "thread", "warnings": "warnings",
    "critic": "critic", "heartbeats": "heartbeats",
    # W22-AP1 §2.1: запросы разрешения — отдельным блоком (`?fields=approvals`).
    "approvals": "approvals",
    # W23-MG1 §2.5: лента контроля моделей — отдельным блоком (по умолчанию идёт всегда).
    "model_guard": "model_guard",
    # W30-E §4: «Результаты агентов» — отдельным блоком (`?fields=agent_results`).
    "agent_results": "agent_results",
    # W33-S3 (K3): замечания к своду — отдельным блоком (`?fields=svod_feedback`).
    "svod_feedback": "svod_feedback",
    # W34-B (K2): повторы уже отвеченных тем — отдельным блоком.
    "questions_repeat": "questions_repeat",
    # W34-A1 (K1): расход по моделям и «не на ту модель» — одним блоком.
    "usage": "usage", "wrong_model": "wrong_model",
}
#: поля-ядро (RequestSummary + связи с картой проекта): остаются при любом `fields`
DETAIL_CORE = frozenset({"id", "room", "title", "title_short", "title_source", "title_locked",
                         "status", "status_reason", "mode",
                         "critic", "created_at", "started_at", "finished_at", "duration_s",
                         "progress", "assignee", "needs_you", "preview", "archived",
                         "brief", "plan_link", "streams_summary", "legacy_metadata",
                         "pinned", "pinned_at"})
#: что вернуть в `?include=` (пока только heartbeat)
DETAIL_INCLUDE = {"heartbeat"}


def _profile_info():
    """Модуль подписей профилей (`server/profile_info.py`) или None — подпись вторична."""
    try:
        try:
            from . import profile_info as mod
        except ImportError:  # «плоский» импорт (тесты, CLI)
            import profile_info as mod  # type: ignore
        return mod
    except Exception:  # noqa: BLE001 — без модуля подписей интерфейс работает как раньше
        return None


def _labels(cfg, profiles, log=None) -> dict:
    """Подписи профилей из кэша `profile_info.labels` (фоновое обновление, без ожидания)."""
    mod = _profile_info()
    if mod is None:
        return {}
    try:
        return mod.labels(cfg, profiles) or {}
    except Exception as exc:  # noqa: BLE001 - подпись не должна ломать ответ
        if log is not None:
            log.warning("подписи профилей: %s" % exc)
        return {}


def _decorate(description, entry, custom, log=None) -> dict:
    """Поля подписи участника/профиля (имя, должность, источник) — см. profile_info.decorate."""
    mod = _profile_info()
    if mod is None:
        return {}
    try:
        return mod.decorate(description or "", entry or {}, custom or "") or {}
    except Exception as exc:  # noqa: BLE001
        if log is not None:
            log.warning("подпись участника: %s" % exc)
        return {}


def _merge_comment_questions(mod, questions, extra) -> list:
    """Добавить вопросы руководителя из комментариев к вопросам из карточек (B-38).

    Дубли не появляются дважды: сравнение по ``text_key`` (тот же вопрос, переписанный
    в комментарии) и по id. Порядок сохраняется: сначала вопросы карточек (как были),
    затем вопросы из ленты — в порядке сообщений.
    """
    out = [q for q in questions or [] if isinstance(q, dict)]
    seen_ids = {str(q.get("id") or "") for q in out}
    seen_keys = set()
    for question in out:
        key = mod.text_key(question.get("text"))
        if key:
            seen_keys.add(key)
    for candidate in extra or []:
        if not isinstance(candidate, dict):
            continue
        qid = str(candidate.get("id") or "")
        key = mod.text_key(candidate.get("text"))
        if (qid and qid in seen_ids) or (key and key in seen_keys):
            continue
        out.append(candidate)
        if qid:
            seen_ids.add(qid)
        if key:
            seen_keys.add(key)
    return out


class ReadRoutes:
    """Обработчики GET-эндпоинтов (``self`` — экземпляр ``server.app.App``)."""

    def h_health(self, query, body):
        started = time.monotonic()
        engine = self._engine_health()
        if time.monotonic() - started < 2.5:      # D6: health не висит за движком
            dispatcher = self._dispatcher()
        else:
            dispatcher = {"ok": False, "state": "unknown", "pid": None, "updated_at": None,
                          "warning": "Диспетчер не проверялся: движок отвечает медленно"}
        data = {"dir": str(self.cfg.data_dir), "writable": True,
                "rooms": 0, "requests": 0}
        # D15: своя проба на каждый вызов — общий .write-probe давал ложное writable=false
        probe = Path(self.cfg.data_dir) / (".write-probe-%d-%d-%s"
                                           % (os.getpid(), threading.get_ident(), uuid.uuid4().hex[:8]))
        try:
            probe.write_text("ok", encoding="utf-8")
        except OSError:
            data["writable"] = False
        finally:
            try:
                probe.unlink()
            except OSError:
                pass
        try:
            rows = self._rooms()
            data["rooms"] = len(rows)
            data["requests"] = sum(len(self._records(r.get("id"), quiet=True)) for r in rows)
        except Exception:  # noqa: BLE001 - health не должен падать
            pass
        vault_enabled = bool(getattr(self.cfg, "vault_enabled", True))
        vault_ok = True
        try:
            vault_ok = Path(self.cfg.vault_dir).is_dir()
        except OSError:
            vault_ok = False

        cli = engine.get("cli") or {}
        warnings = []
        if not engine.get("ok"):
            warnings.append({"code": "schema_drift" if engine.get("schema_ok") is False else "cli_missing",
                             "message": str(engine.get("warning") or "Движок канбана недоступен"),
                             "detail": {"board": engine.get("board")}})
        if not cli.get("ok"):
            warnings.append({"code": "cli_missing",
                             "message": "Hermes CLI не найден (%s) — комната работает в режиме "
                                        "просмотра: читать можно, записи в канбан недоступны. "
                                        "Установите Hermes Desktop или укажите TEAMROOM_HERMES_CLI."
                                        % (cli.get("path") or self.cfg.hermes_cli or "hermes"),
                             "detail": {"path": cli.get("path") or str(self.cfg.hermes_cli or ""),
                                        "mode": "read-only"}})
        if not dispatcher.get("ok"):
            warnings.append({"code": "dispatcher_down",
                             "message": str(dispatcher.get("warning") or "Диспетчер не запущен"),
                             "detail": {"state": dispatcher.get("state")}})
        if vault_enabled and not vault_ok:
            warnings.append({"code": "vault_missing", "message": "Каталог Vault недоступен",
                             "detail": {"dir": str(self.cfg.vault_dir)}})
        elif not vault_enabled:
            warnings.append({"code": "vault_disabled",
                             "message": config.VAULT_HINT_RU,
                             "detail": {"hint_env": "TEAMROOM_VAULT_DIR"}})
        # D4/D5: битый/занятый файл состояния — предупреждение с путём копии
        warnings.extend(self._state_warnings())
        watcher_state = self.watcher.status() if self.watcher else {}
        if watcher_state.get("last_error"):
            warnings.append({"code": "watcher_error", "message": "Watcher сообщил об ошибке",
                             "detail": {"error": watcher_state["last_error"]}})
        # 1.18.0: статус обновления сервера — «Обновление ждёт тишины: N мин».
        deploy_quiet = {}
        try:
            deploy_quiet = self.mod("deploy_state").status(self.cfg)
        except Exception as exc:  # noqa: BLE001 - статус вторичен для health
            self.log.warning("deploy_state: %s" % exc)
            deploy_quiet = {"present": False, "waiting": False, "minutes": 0, "text": ""}
        payload = {"ok": bool(engine.get("ok")) and bool(cli.get("ok")) and (vault_ok or not vault_enabled),
                   "app": self._app_info(), "engine": engine, "dispatcher": dispatcher,
                   "deploy_quiet": deploy_quiet,
                   "data": data,
                   "vault": {"dir": str(self.cfg.vault_dir), "ok": vault_ok,
                             "enabled": vault_enabled,
                             "hint": "" if vault_enabled else config.VAULT_HINT_RU},
                   # возможности: что есть на этой машине, а что необязательно (см. docs/INSTALL.md)
                   "features": {"kanban_read": bool(engine.get("db_exists")),
                                "kanban_write": bool(cli.get("ok")),
                                "vault_mirror": vault_enabled,
                                "dictation": _stt_mode(self.cfg)},
                   # W29-P1 §4: «Каталог моделей: Hermes (N провайдеров, M моделей)» или
                   # «из профилей: причина» — видно, откуда список и почему он неполный.
                   "models": self._models_state(),
                   # W23-MG1 §2.3: сводка быстрого сторожа моделей (последний тик, ошибка)
                   "guard": self._guard_state(watcher_state),
                   # Волна 34 (A2): расход и лимит стоимости — строка из снимка сторожа
                   "spend": self._spend_state(),
                   "watcher": watcher_state, "warnings": warnings}
        if payload["guard"].get("last_error"):
            warnings.append({"code": "model_guard_error",
                             "message": "Контроль моделей сообщил об ошибке",
                             "detail": {"error": payload["guard"]["last_error"]}})
        if not payload["models"].get("ok"):
            warnings.append({"code": "model_catalog_incomplete",
                             "message": "Список моделей неполный: " + str(
                                 payload["models"].get("reason") or "Hermes не ответил"),
                             "detail": {"source": payload["models"].get("source"),
                                        "text": payload["models"].get("text")}})
        # Волна 34 (A2): «расход выше потолка» и «расход растёт быстрее нормы».
        for item in payload["spend"].get("warnings") or []:
            if isinstance(item, dict) and item.get("code"):
                warnings.append(item)
        # W34-F1: карточка не остановлена — это тревога, а не «остановлено».
        failed = (payload.get("guard") or {}).get("stop_failed") or {}
        if int(failed.get("count") or 0):
            warnings.append({"code": "model_stop_failed",
                             "message": str(failed.get("text") or "Не удалось остановить карточку"),
                             "detail": {"cards": [c.get("card_id") for c in
                                                  (failed.get("cards") or [])][:10]}})
        return 200, payload, {}

    def _models_state(self) -> dict:
        """Строка «Каталог моделей: …» для `/api/health` (W29-P1 §4, дефект 11).

        Каталог кеширован (60 с; неответ Hermes — 300 с), поэтому health не ждёт мост на
        каждый опрос. Любая ошибка — честная строка, а не 500.
        """
        try:
            mod = self.mod("agent_models")
            fast = getattr(mod, "catalog_line_fast", None)
            data = fast(self.cfg) if callable(fast) else mod.catalog_line(self.cfg)
        except Exception as exc:             # noqa: BLE001 - health не должен падать
            return {"ok": False, "text": "Каталог моделей: из профилей — %s" % str(exc)[:120],
                    "source": "", "providers": 0, "models": 0, "reason": str(exc)[:120],
                    "warnings": []}
        return data if isinstance(data, dict) else {}

    def _guard_state(self, watcher_state: dict | None = None) -> dict:
        """Состояние быстрого сторожа моделей для `/api/health.guard` (W23-MG1 §2.3)."""
        watcher = getattr(self, "watcher", None)
        getter = getattr(watcher, "guard_status", None)
        try:
            data = getter() if callable(getter) else {}
        except Exception:  # noqa: BLE001 - health не должен падать из-за сторожа
            data = {}
        if not isinstance(data, dict) or not data:
            state = watcher_state if isinstance(watcher_state, dict) else {}
            data = {"running": False, "last_run_at": None, "last_error": None, "tick_s": None}
            nested = state.get("guard")
            if isinstance(nested, dict):
                data.update({k: nested.get(k) for k in ("running", "last_run_at",
                                                        "last_error", "tick_s") if k in nested})
        # W29-P1 §6: счётчик «Вмешательств контроля моделей за 7 дней» — по всем комнатам.
        # W34-A1 (доводчик): не голая цифра, а раскладка 354 → 21 (исправлено/снято,
        # остальное — собственная работа сторожа). Настоящие перезапуски не скрываются.
        incidents = self._incidents_state()
        data["incidents_7d"] = int(incidents.get("count") or 0)
        data["incidents_text"] = str(incidents.get("text") or
                                     self._incidents_text(data["incidents_7d"]))
        data["incidents"] = incidents
        # W34-F1: остановки, которые НЕ удались — отдельная цифра, не «остановлено».
        try:
            data["stop_failed"] = self.mod("model_guard").stop_failed_summary(self.cfg,
                                                                             self._rooms())
        except Exception:                    # noqa: BLE001 - health не должен падать
            data["stop_failed"] = {"count": 0, "attempts": 0, "cards": [],
                                   "text": "Неудачных остановок нет"}
        # W34-A1 (K1): ТА ЖЕ цифра «не на ту модель», что в детали задачи и таблице
        # расхода — из единственного источника `thread_usage` (а не из журнала сторожа).
        # Считается в фоне и читается готовым: запрос health не ходит в state.db.
        wrong = self._wrong_model_state()
        data["wrong_model"] = wrong
        return data

    def _wrong_model_state(self) -> dict:
        """«Не на ту модель» по всем комнатам — единственный источник (K1, W34-A1).

        Ничего не считает в запросе: `thread_usage.health_state` отдаёт готовый снимок
        (свежий, прошлый или «считается…»), пересчёт идёт в фоновом потоке. Поэтому
        health не висит ни на большой `state.db`, ни на занятой доске (было 27,10 с).
        """
        out = {"count": 0, "tokens": 0, "cost_usd": 0.0, "text": "", "wrong": 0,
               "restarts": 0, "label_only": 0, "restarts_tokens": 0,
               "by_verdict": {"wrong": 0, "label_only": 0, "restart_waste": 0},
               "pending": False, "stale": False, "at": 0, "rooms": []}
        if not self._has_mod("thread_usage"):
            return out
        try:
            mod = self.mod("thread_usage")
            rooms = self._rooms()
            data = mod.health_state(self.cfg, rooms)
        except Exception:  # noqa: BLE001 - health не должен падать из-за счётчика
            return out
        if not isinstance(data, dict):
            return out
        for key in ("count", "tokens", "cost_usd", "text", "wrong", "restarts",
                    "label_only", "restarts_tokens", "by_verdict", "pending", "stale",
                    "at", "rooms"):
            if key in data:
                out[key] = data[key]
        if not out.get("text"):
            out["text"] = mod.wrong_text(out["count"], out["tokens"], out["cost_usd"],
                                         wrong=out["wrong"], restarts=out["restarts"])
        return out

    def _spend_state(self) -> dict:
        """Строка «расход» для `/api/health` (волна 34, A2).

        Ничего не считает: читает снимок сторожа `<данные>/state/cost_guard/last.json`
        (`server/cost_guard.py`). Поэтому опрос health не ходит в `state.db`.
        """
        try:
            data = self.mod("cost_guard").health(self.cfg)
        except Exception as exc:             # noqa: BLE001 - health не должен падать
            return {"ok": False, "snapshot": False, "growth": [], "warnings": [],
                    "text": "Расход: проверка недоступна (%s)" % str(exc)[:120]}
        return data if isinstance(data, dict) else {}

    def _incidents_state(self) -> dict:
        """Раскладка счётчика вмешательств за 7 дней (все комнаты) — для health/«Проверок».

        `count` — честные вмешательства (fixed/stopped/reclaimed); `total` — все события
        журнала, включая собственную работу сторожа (pinned/parked/held/released).
        Именно разница `total - count` объясняла «354 → 21», поэтому подпись больше не
        одна голая цифра. Сбой — прежний счётчик без раскладки, health не падает.
        """
        try:
            guard_mod = self.mod("model_guard")
            rooms = self._rooms()
            data = guard_mod.incidents_breakdown(self.cfg, rooms)
            if isinstance(data, dict):
                return data
        except Exception:  # noqa: BLE001 - раскладка не валит health
            pass
        count = self._incidents_7d()
        return {"count": count, "total": count, "service": 0, "by_kind": {},
                "text": self._incidents_text(count)}

    def _incidents_7d(self) -> int:
        """Сколько раз сторож вмешивался за 7 дней (все комнаты) — для `/api/health`."""
        try:
            guard_mod = self.mod("model_guard")
            rooms = self._rooms()
            return int(guard_mod.incidents_count_all(self.cfg, rooms) or 0)
        except Exception:  # noqa: BLE001 - счётчик не валит health
            return 0

    @staticmethod
    def _incidents_text(count: int) -> str:
        return "Вмешательств контроля моделей за 7 дней: %d" % int(count or 0)

    @staticmethod
    def _state_warnings() -> list:
        """Проблемы чтения data/*.json → warnings health (код, русский текст, копия)."""
        try:
            problems = sf.problems()
        except Exception:  # noqa: BLE001 - health не должен падать из-за диагностики
            return []
        out = []
        for problem in problems:
            out.append({"code": problem.get("code") or "state_corrupt",
                        "message": problem.get("message") or "Файл состояния повреждён или недоступен",
                        "detail": {"path": problem.get("path"), "backup": problem.get("backup") or ""}})
        return out

    def h_config(self, query, body):
        payload = {
            "app": self._app_info(),
            "paths": {"data": str(self.cfg.data_dir), "vault": str(self.cfg.vault_dir),
                      "project_dir": str(self.cfg.app_dir), "reports": str(self.cfg.reports_dir)},
            "allowed_roots": [str(path) for path in self.cfg.allowed_roots],
            "limits": {"request_text_max": MAX_TEXT, "note_text_max": MAX_NOTE,
                       "body_bytes_max": int(getattr(http_util, "MAX_BODY", 0) or 0),
                       "attach_max": MAX_ATTACH,
                       "attach_bytes_max": 25 * 1024 * 1024, "page_size_max": 100,
                       "journal_page_max": 200},
            "features": {"reports": True, "ics": True, "export_html": True, "adopt": True,
                         "stt": bool(_stt_flag(self.cfg)),
                         # как именно работает диктовка: local / provider / none
                         "dictation": _stt_mode(self.cfg),
                         "kanban_write": bool(self._engine_health().get("cli", {}).get("ok")),
                         "vault_mirror": bool(getattr(self.cfg, "vault_enabled", True)),},
        }
        return 200, payload, {}

    def h_profiles(self, query, body):
        roster = self.call("engine_write", "list_profiles", ((self.cfg,), {}))
        if isinstance(roster, dict):
            roster = roster.get("items") or []
        items = [self._profile_card(item) for item in roster or [] if isinstance(item, dict)]
        # WAVE13 §11: подпись профиля — имя и должность из `hermes profile describe`
        # (кэш server/profile_info.py); ответ CLI не ждёт ни один запрос.
        labels = _labels(self.cfg, [card.get("profile") for card in items], self.log)
        for card in items:
            card.update(_decorate(card.get("description") or "", labels.get(card.get("profile")), "", self.log))
        return 200, {"items": items, "count": len(items), "dispatcher": self._dispatcher_short()}, {}

    @staticmethod
    def _profile_card(item: dict) -> dict:
        """Ростер движка (`name/model/provider`) → `Profile` (docs/API.md §3.5)."""
        name = str(item.get("name") or item.get("profile") or "").strip()
        tags = item.get("tags")
        if not isinstance(tags, list):
            tags = []
        kind = str(item.get("kind") or "").strip()
        if kind not in ("director", "worker", "critic", "utility"):
            low = name.lower()
            if "critic" in low:
                kind = "critic"
            elif "director" in low or low in ("default", "orchestrator"):
                kind = "director" if low != "default" else "utility"
            elif low in ("runner", "assistant", "utility", "decomposer"):
                kind = "utility"
            else:
                kind = "worker"
        return {"profile": name,
                "title": str(item.get("title") or name.replace("-", " ") or name),
                "description": str(item.get("description") or ""),
                "tags": [str(tag) for tag in tags if str(tag).strip()],
                "kind": kind,
                "available": bool(item.get("available", True))}

    def h_rooms(self, query, body):
        include = (query.get("include_archived") or ["0"])[0].strip().lower() in ("1", "true", "yes")
        rooms = self._rooms()
        items = [self._room_summary(room) for room in rooms if include or not room.get("archived")]
        # W29-P7: группы левого меню — одним ответом со списком комнат: меню строится
        # по одному чтению, второй запрос за раскладкой не нужен.
        return 200, {"rooms": items, "groups": self._room_groups(),
                     "engine": self._engine_brief(),
                     "updated_at": int(time.time())}, {}

    def h_rooms_summary(self, query, body):
        """`GET /api/rooms/summary` — счётчики и последние запросы ВСЕХ комнат (W17-B §1).

        Один ответ вместо пачки запросов бокового меню: по каждой комнате —
        `RoomSummary` из кэша наблюдателя и до `requests` последних запросов из
        реестра (без полной сборки детали). Статусы карточек читаются одним
        запросом на доску. Ответ кэшируется на пару секунд: меню можно
        опрашивать часто и всем экранам сразу.
        """
        include = (query.get("include_archived") or ["0"])[0].strip().lower() in ("1", "true", "yes")
        raw_requests = (query.get("requests") or [""])[0].strip()
        per_room = 3
        if raw_requests:
            try:
                per_room = int(raw_requests)
            except ValueError:
                raise err(400, "requests: число от 0 до 10", field="requests") from None
            if per_room < 0 or per_room > 10:
                raise err(400, "requests: от 0 до 10", field="requests", limit=per_room)
        only = (query.get("room") or [""])[0].strip()
        key = (include, per_room, only)
        now = time.time()
        cache = getattr(self, "_rooms_summary_cache", None)
        if not isinstance(cache, dict):
            cache = {}
            self._rooms_summary_cache = cache
        hit = cache.get(key)
        if hit and now - hit[0] < 3.0:
            return 200, hit[1], {"Cache-Control": "no-store"}
        rooms = self._rooms()
        if only:
            rooms = [room for room in rooms if str(room.get("id")) == only]
            if not rooms:
                raise err(404, "Комната не найдена", room=only)
        rooms = [room for room in rooms if include or not room.get("archived")]
        records = {str(room.get("id")): self._records(room.get("id"), quiet=True) for room in rooms}
        # статусы карточек: по одному запросу на доску, а не на комнату
        by_board: dict = {}
        for room in rooms:
            for rec in records.get(str(room.get("id"))) or []:
                if rec.get("root_id"):
                    by_board.setdefault(room.get("board") or self.board, set()).add(rec["root_id"])
        states: dict = {}
        for board, ids in by_board.items():
            states.update(self.call("engine_read", "request_states",
                                    ((self.cfg, board, sorted(ids)), {})) or {})
        items = []
        for room in rooms:
            summary = self._room_summary(room)
            rows = sorted(records.get(str(room.get("id"))) or [],
                          key=lambda rec: (rec.get("created_at") or 0, str(rec.get("root_id") or "")),
                          reverse=True)
            last = []
            for rec in rows[:per_room]:
                root_id = str(rec.get("root_id") or "")
                state = states.get(root_id) or {}
                if not state:
                    continue          # карточки нет на доске — статус неизвестен, в списке не показываем
                title = rec.get("title") or derive_title(rec.get("text") or "")
                row = {"id": root_id, "room": room.get("id"), "title": title,
                       "title_short": _short_title(title or rec.get("text") or ""),
                       "status": state.get("status"), "needs_you": state.get("status") == "needs_you",
                       "created_at": int(rec.get("created_at") or 0) or None,
                       "finished_at": state.get("finished_at"),
                       "preview": preview(rec.get("text") or "")}
                self._title_view(row, rec)          # W17-B §4: короткое имя в меню
                self._pin_view(row, rec)            # W20-U3: закреплённые — сверху
                last.append(row)
            # Закреплённые запросы комнаты выше свежих: «Недавнее» уважает закрепление.
            last.sort(key=lambda r: (bool(r.get("pinned")), int(r.get("created_at") or 0)), reverse=True)
            item = dict(summary)
            # W20-U4 (P9): реакции руководителя — время последней и по запросам.
            # Точное «прочитано» хранит браузер: сервер отдаёт только факты.
            try:
                reactions = self._room_reactions(room, records.get(str(room.get("id"))) or [])
            except Exception as exc:  # noqa: BLE001 — сводка меню важнее бейджа
                self.log.warning("summary reactions %s: %s" % (room.get("id"), exc))
                reactions = {"count": 0, "last_at": None, "requests": {}, "items": []}
            item.update({
                "reactions_unseen": reactions.get("count") or 0,
                "reactions_total": reactions.get("count") or 0,
                "last_reaction_at": reactions.get("last_at"),
                "reactions": reactions.get("requests") or {},
                "requests_count": len(rows),
                "last_at": max([int(r.get("created_at") or 0) for r in rows], default=0) or None,
                "last": last})
            items.append(item)
        payload = {"ok": True, "at": int(now), "count": len(items),
                   "engine": self._engine_brief(), "rooms": items}
        cache[key] = (now, payload)
        return 200, payload, {"Cache-Control": "no-store"}

    def _room_reactions(self, room: dict, records: list) -> dict:
        """Реакции руководителя по комнате для бейджа (W20-U4, P9).

        Тонкая обёртка над `server/reaction_notice.py`: модуль читает доску одним-двумя
        запросами и никогда не бросает наружу (нет доски, нет руководителя, битая
        схема — пустая сводка). Свои порты/процессы не нужны: только чтение.
        """
        if not self._has_mod("reaction_notice"):
            return {"count": 0, "last_at": None, "requests": {}, "items": []}
        board = str(room.get("board") or self.board)
        return _reactions.room_reactions(self.cfg, board, room, records)

    def h_dispatcher_preview(self, query, body):
        """`GET /api/dispatcher/preview` — состояние доски только чтением (W17-B §1).

        Замена `POST /api/dispatcher/kick {preview:true}`: GET ничего не пишет, не
        считается лимитом частоты и работает в песочнице. Ошибка чтения доски не
        роняет ответ — `report: {}`, кнопку интерфейс просто не покажет.
        """
        report = {}
        try:
            report = self.mod("kick_report").report(self.cfg, self.board, {"preview": True}) or {}
        except Exception as exc:  # noqa: BLE001 - предпросмотр не важнее страницы
            self.log.warning("dispatcher preview: %s" % exc)
        return 200, {"ok": True, "preview": True, "report": report, "at": int(time.time())}, \
            {"Cache-Control": "no-store"}

    def h_room_get(self, query, body, room_id):
        detail = self._room_detail(self._room(room_id))
        return 200, detail, {"ETag": http_util.etag_of(http_util.json_bytes(detail)),
                             "Cache-Control": "no-cache"}

    def h_requests(self, query, body, room_id):
        room = self._room(room_id)
        limit = self._limit(query, default=20, high=100)
        statuses = self._csv(query, "status")
        bad = [s for s in statuses if s not in ROOM_STATUSES]
        if bad:
            raise err(400, "Неизвестный статус", statuses=bad, allowed=list(ROOM_STATUSES))
        needle = (query.get("q") or [""])[0].strip().lower()
        offset = decode_cursor((query.get("cursor") or [""])[0].strip()) if (query.get("cursor") or [""])[0].strip() else 0
        # W31-A1 (дефект 17): кэш по отпечатку доски. Вариант запроса (страница,
        # фильтр, поиск) — часть ключа: разные представления не подменяют друг друга.
        kind = "room_requests:%d:%s:%s:%d" % (limit, ",".join(sorted(statuses)), needle, offset)
        rows_raw = self._records(room_id)
        mark = ""
        try:
            mark = _read_cache.fingerprint(self.cfg, room, rows_raw, room.get("board"))
        except Exception as exc:  # noqa: BLE001 - кэш вторичен, список важнее
            self.log.warning("список задач %s: отпечаток недоступен: %s" % (room_id, exc))
            mark = ""
        if mark:
            hit = _read_cache.lookup(kind, room_id, mark)
            if hit is not None:
                return 200, copy.deepcopy(hit), {}
        records = sorted(rows_raw,
                         key=lambda rec: (bool(rec.get("pinned")),
                                          rec.get("created_at") or 0, rec.get("root_id") or ""),
                         reverse=True)
        items = []
        for rec in records:
            root_id = rec.get("root_id")
            if not root_id:
                continue
            try:
                summary = self._summary(room, root_id, rec.get("extra_cards"), rec.get("critic"),
                                        rec.get("answers"))
            except ApiError as exc:
                if exc.status == 501:
                    raise
                self.log.error("request_summary %s" % root_id, exc)
                summary = self._local_summary(room, root_id, rec.get("text") or "",
                                              rec.get("title") or "", bool(rec.get("critic")),
                                              rec.get("mode") or "auto")
            if statuses and summary.get("status") not in statuses:
                continue
            if needle:
                haystack = ("%s %s" % (summary.get("title") or "", rec.get("text") or "")).lower()
                if needle not in haystack:
                    continue
            self._title_view(summary, rec)          # W17-B §4: имя из реестра сильнее
            self._pin_view(summary, rec)            # W20-U3: закрепление в списке
            items.append(summary)
        page = items[offset:offset + limit]
        has_more = offset + limit < len(items)
        payload = {"items": page, "next_cursor": encode_cursor(offset + limit) if has_more else None,
                   "has_more": has_more}
        if mark:
            _read_cache.store(kind, room_id, mark, payload)
        return 200, payload, {}

    def h_candidates(self, query, body, room_id):
        room = self._room(room_id)
        board = room.get("board") or self.board
        try:
            ids = self.call("registry", "all_registered_ids", ((self.cfg, board), {}))
        except ApiError as exc:
            if exc.status != 501:
                raise
            ids = set()
        if isinstance(ids, dict):
            ids = list(ids.keys())
        ids = list(ids or [])
        items = self.call("engine_read", "list_candidates", ((self.cfg, board, set(ids)), {}))
        if isinstance(items, dict):
            items = items.get("items") or []
        items = items or []
        return 200, {"room": room_id, "generated_at": int(time.time()),
                     "items": items, "count": len(items)}, {}

    def h_request_get(self, query, body, rid):
        room, rec = self._find_record(rid)
        include = self._csv(query, "include")
        bad_include = [value for value in include if value not in DETAIL_INCLUDE]
        if bad_include:
            raise err(400, "Неизвестный include", include=bad_include,
                      allowed=sorted(DETAIL_INCLUDE))
        fields = self._csv(query, "fields")
        bad_fields = [value for value in fields if value not in DETAIL_FIELDS]
        if bad_fields:
            raise err(400, "Неизвестное поле", fields=bad_fields,
                      allowed=sorted(DETAIL_FIELDS))
        detail = self._detail(room, rid, rec.get("extra_cards"), rec.get("critic"), rec.get("answers"),
                              include_heartbeat="heartbeat" in include)
        # W30-D1: «Принята» — до разметки пунктов, чтобы `stale.decorate` закрыл их
        # с причиной `request_accepted` (один заход на страницу, без моделей).
        self._accepted_view(room, detail)
        self._ensure_ingested(room, detail, rec)
        self._critic_view(room, rec, detail)          # W13-E §9: режим, ход, страховки
        self._drop_known_critic_question(room, rec, detail)   # §7: не переспрашивать
        detail["thread"] = self._thread(room, rid)
        # W38 крит-фикс: подзадачи K2 (в т.ч. сироты) — ДО _limits_view и
        # _approvals_view/stale.decorate: иначе blocked_waiting/needs_you_count и
        # лимиты считались без подзадач (UAC/402 на карточке проекта не видны).
        self._project_view(room, rid, rec, detail)     # W30-B §2: proposal и подзадачи
        self._answers_view(room, rec, detail)          # W14-D: ответ ↔ вопрос, шаги
        self._agent_results_view(room, detail)         # W30-E §4: кто что сделал, файлы, что осталось
        self._detail_view(detail, fields)              # W17-B §5: один источник вопросов, `?fields=`
        self._title_view(detail, rec)                  # W17-B §4: название с приоритетом источников
        self._pin_view(detail, rec)                    # W20-U3: закрепление запроса
        self._svod_view(room, rec, detail)             # W20-S1 §1.1: живой свод + доставка
        self._limits_view(room, rec, detail)           # W38 K5(б): лимиты провайдера
        self._approvals_view(room, rec, detail)        # W22-AP1 §2.1: разрешения агентам
        self._model_guard_view(room, rec, detail)      # W23-MG1 §2.5: лента контроля моделей
        self._usage_view(room, rec, detail)            # W34-A1 (K1): расход и «не на ту модель»
        self._plan_view(room, rid, rec, detail)        # W32-B1: план задачи (пункты, обсуждение)
        self._spec_view(room, rid, rec, detail)
        self._question_gate_view(room, rid, detail)   # W38-P2 (K3): переоценка после ТЗ/свода
        self._delivery_view(room, rid, rec, detail)  # W34-C1: доставка ввода, «идёт работа»
        self._reaction_view(room, rid, detail)       # W36-P2 (K1): реакция на сообщение
        self._picture_view(room, rid, rec, detail)     # W33-S2: картина свода (K2)
        self._svod_feedback_view(room, rid, detail)    # W33-S3 (K3): замечания к своду
        self._w38_view(room, rid, rec, detail)         # W38: колонка K1, причина, waiting_you
        return 200, detail, {"ETag": http_util.etag_of(http_util.json_bytes(detail)),
                             "Cache-Control": "no-cache"}

    def _accepted_view(self, room: dict, detail: dict) -> None:
        """W30-D1 §3: `accepted`, `accepted_at`, `passport`, `board_stage` в детали.

        Ставится ДО `stale.decorate`: у принятой задачи пункты закрыты с причиной
        ``request_accepted``, а не «ждёт вас». Ни одного вызова модели и ни одной
        записи в доску — только чтение файла отметки комнаты.
        """
        if not isinstance(detail, dict):
            return
        try:
            self.mod("passports").decorate_detail(self.cfg, room, detail)
        except Exception as exc:  # noqa: BLE001 - отметка вторична для страницы
            self.log.warning("принятие %s: %s" % (detail.get("id"), exc))
            detail.setdefault("accepted", False)

    def _model_guard_view(self, room: dict, rec: dict, detail: dict) -> None:
        """W23-MG1 §2.5: `model_guard[]` — что приложение исправило/остановило по запросу.

        Тексты готовые (их собирает `server/model_guard.py`), интерфейс их только
        показывает. Сбой ленты не роняет страницу запроса.
        """
        if not isinstance(detail, dict) or not self._has_mod("model_guard"):
            return
        try:
            self.mod("model_guard").attach(detail, room, self.cfg)
        except Exception as exc:  # noqa: BLE001 - лента вторична для страницы
            self.log.warning("контроль моделей %s: %s" % (detail.get("id"), exc))
            detail.setdefault("model_guard", [])

    def _usage_view(self, room: dict, rec: dict, detail: dict) -> None:
        """W34-A1 (K1): `usage` и `wrong_model` в детали — один расчёт на все экраны.

        Цифры даёт `server/thread_usage.py` (сессии `mode=ro` + ожидаемая модель через
        единый разбор имени). Сбой расхода страницу не роняет: поля просто не появятся.
        """
        if not isinstance(detail, dict) or not self._has_mod("thread_usage"):
            return
        try:
            mod = self.mod("thread_usage")
            # 1.18.2: здесь был NameError (`rid` не параметр) — разбивка расхода
            # падала на каждой странице и в логе оставалось «name 'rid' is not defined».
            rid = str(detail.get("id") or (rec or {}).get("root_id") or "")
            ids = mod.usage_ids(detail)
            for extra in (rec or {}).get("extra_cards") or []:
                if isinstance(extra, dict) and extra.get("id") and extra["id"] not in ids:
                    ids.append(str(extra["id"]))
            mod.attach(self.cfg, room, detail, ids=ids)
            # 1.18.0 (F): разбивка работа/фон/потери и три уровня — в usage детали.
            try:
                try:
                    from . import spend_full as spend_mod
                except ImportError:  # pragma: no cover
                    import spend_full as spend_mod  # type: ignore
                usage_data = detail.get("usage") if isinstance(detail.get("usage"), dict) else {}
                total = usage_data.get("total") if isinstance(usage_data.get("total"), dict) else {}
                payload = {
                    "tokens": {
                        "input": int(total.get("input_tokens") or 0),
                        "cache_read": int(total.get("cache_read_tokens") or 0),
                        "cache_write": int(total.get("cache_write_tokens") or 0),
                        "output": int(total.get("output_tokens") or 0),
                    },
                    "cost_usd": float(total.get("cost_usd") or 0),
                    "calls": int(total.get("calls") or 0),
                    "source": "state.db",
                    "models": usage_data.get("by_model") or [],
                }
                spend_mod.enrich_usage(self.cfg, room, rid, payload, detail=detail, rec=rec,
                                       card_ids=ids)
                detail["usage"]["split3"] = payload.get("split3") or {}
                detail["usage"]["split3_total"] = payload.get("split3_total") or {}
                detail["usage"]["top_types"] = payload.get("top_types") or []
                detail["usage"]["levels"] = payload.get("levels") or {}
                detail["usage"]["mismatch"] = bool(payload.get("mismatch"))
                detail["usage"]["mismatch_text"] = str(payload.get("mismatch_text") or "")
                detail["usage"]["total_line"] = str(payload.get("total_line") or "")
            except Exception as exc:  # noqa: BLE001 - разбивка вторична
                self.log.warning("разбивка расхода детали %s: %s" % (detail.get("id"), exc))
        except Exception as exc:  # noqa: BLE001 - расход вторичен для страницы
            self.log.warning("расход %s: %s" % (detail.get("id"), exc))

    def _svod_view(self, room: dict, rec: dict, detail: dict) -> None:
        """W20-S1 (B-36): ``synthesis.live`` и подписи ``delivery`` у сообщений.

        Одно место: считает `svod_live.attach` по тем же полям, что уже собраны для
        страницы запроса (версия, лента, вопросы, решения, дерево). Сбой не роняет
        страницу: свод — подпись, а не данные запроса. `cfg` передаём, чтобы свод
        знал «льготный старт» (события до включения автообновления не считаются).
        """
        if not isinstance(detail, dict) or not self._has_mod("svod_live"):
            return
        try:
            self.mod("svod_live").attach(detail, room, rec, cfg=self.cfg)
        except Exception as exc:  # noqa: BLE001 - живой свод вторичен для страницы
            self.log.warning("живой свод %s: %s" % (detail.get("id"), exc))

    @staticmethod
    def _detail_view(detail: dict, fields: list) -> None:
        """Урезать деталь до запрошенных блоков (W17-B §5, B11).

        Всегда: ``questions`` (полная копия ``open_questions``) убирается — источник
        один, ``open_questions``. При явном ``?fields=…`` остаются только ядро
        ``RequestSummary`` и названные блоки (``?fields=questions`` → ``open_questions``).
        """
        if not isinstance(detail, dict):
            return
        detail.pop("questions", None)          # источника два не бывает
        detail.pop("hidden_questions", None)   # служебные вопросы клиенту не отдаём
        if not fields:
            return
        wanted = set(DETAIL_CORE)
        for name in fields:
            key = DETAIL_FIELDS.get(name)
            if key and key != "questions":
                wanted.add(key)
        for key in [key for key in detail if key not in wanted]:
            detail.pop(key, None)

    # --- название запроса: приоритет источников (W17-B §4, B9 усилено) --------

    def _title_view(self, detail: dict, rec: dict) -> None:
        """``title_short`` / ``title_source`` / ``title_locked`` с учётом реестра.

        Побеждает источник с большим приоритетом: ``derived`` < ``llm`` <
        ``leader`` (``metadata.title``) < ``user`` (переименование). Название,
        заданное пользователем, не перезаписывается никогда.
        """
        if not isinstance(detail, dict):
            return
        try:
            self.mod("titles").overlay(detail, rec)
        except Exception as exc:  # noqa: BLE001 - название не важнее страницы
            self.log.warning("название %s: %s" % (detail.get("id"), exc))

    def _pin_view(self, detail: dict, rec: dict) -> None:
        """Поля закрепления в ответе API (W20-U3, P13).

        Одно место для всех трёх представлений: деталь запроса, список комнаты
        и строка «Недавнего» в сводке. Флага достаточно интерфейсу; время
        закрепления нужно, чтобы одинаково сортировать закреплённые между собой.
        """
        if not isinstance(detail, dict):
            return
        detail["pinned"] = bool((rec or {}).get("pinned"))
        try:
            detail["pinned_at"] = int((rec or {}).get("pinned_at") or 0) or None
        except (TypeError, ValueError):
            detail["pinned_at"] = None

    # --- ответы на вопросы и связка вопрос↔шаг (W14-D §1–§4) ------------------
    def _answers_view(self, room: dict, rec: dict, detail: dict) -> None:
        """Статус ответа, реакция руководителя у вопроса, метки шагов.

        Вопрос получает ``answer_state`` (sent → received → applied → no_change,
        плюс ``waiting_explanation`` для встречного вопроса), ``answer_label``,
        ``reaction`` (текст реакции руководителя из ветки) и ``leader_pending``
        («руководитель ещё не ответил», кнопка «Напомнить»). Шаг получает
        ``from_question``, ``cancelled_by_answer``/``cancelled_reason`` и
        ``conflicts_with_answer`` («противоречит вашему ответу» + «Убрать»).
        Старые ключи не меняются: всё добавлено, а не заменено.
        """
        if not isinstance(detail, dict) or not self._has_mod("answers"):
            return
        try:
            mod = self.mod("answers")
            stored = rec.get("answers") if isinstance(rec.get("answers"), dict) else {}
            questions = detail.get("open_questions")
            questions = questions if isinstance(questions, list) else []
            # W20-D1 §1.2 (B-38): вопросы руководителя из его комментариев — метки
            # `[Руководитель · вопрос] …` и кандидаты под «Что решить…» — встают рядом
            # с вопросами из карточек. Отметка «это не вопрос» живёт в реестре ответов.
            comment_questions = mod.questions_from_thread(detail.get("thread") or [],
                                                          lead=room.get("orchestrator"),
                                                          dismissed=stored)
            if comment_questions:
                questions = _merge_comment_questions(mod, questions, comment_questions)
                detail["open_questions"] = questions
            reactions = mod.reactions_from_thread(detail.get("thread") or [], questions,
                                                  stored, lead=room.get("orchestrator"))
            # W30-A §5: пояснение руководителя в ветке — прямо под вопросом.
            explanations = mod.explanations_from_thread(detail.get("thread") or [])
            # W19-D2 (B-21): первая дорога — исход в метаданных реакции
            # (`metadata.reaction.outcome`); комментарий без исхода — запасной.
            meta_reactions = mod.reactions_from_tree(detail.get("tree") or [])
            if meta_reactions:
                reactions = mod.merge_reactions(meta_reactions, reactions)
            for question in questions:
                if not isinstance(question, dict):
                    continue
                # W20-D1 (B-38): у вопроса всегда есть источник — карточка, сообщение
                # руководителя или пункт под «Что решить…».
                if not question.get("source"):
                    question["source"] = "card"
                # W17-B §7: ответ может быть записан на id-близнеца (тот же вопрос
                # с новым id) — ищем и по тексту, иначе вопрос снова «ждёт ответа».
                record = mod.record_for(question, stored)
                if not isinstance(record, dict):
                    record = ({"text": question.get("answer"), "at": question.get("answered_at")}
                              if question.get("answered") and question.get("answer") else {})
                # W17-B §8 (B-12): реакция — та же функция, что у кнопки «Напомнить»,
                # с временем ответа и только от руководителя комнаты.
                mod.apply_question(question, record,
                                   mod.reaction_for_question(question, reactions),
                                   explanation=explanations.get(str(question.get("id"))))
            # W30-A §1: ОДНА форма вопроса — поля контракта (why/context/options/
            # blocking/plain_ok), скрытие смысловых дублей и закрытых тем, потолок
            # блокирующих (3), `questions_summary` и `stage_hint`. После этого
            # `open_questions` — только видимые вопросы, поэтому счётчики и
            # «нужен ваш ответ» считают их же (число = число пунктов).
            if self._has_mod("questions"):
                try:
                    self.mod("questions").shape(detail, room_id=str(room.get("id") or ""),
                                                cfg=self.cfg, stored=stored)
                    questions = detail.get("open_questions") or questions
                except Exception as exc:  # noqa: BLE001 - список важнее формы
                    self.log.warning("вопросы W30 %s: %s" % (detail.get("id"), exc))
            if isinstance(detail.get("questions"), list):
                detail["questions"] = questions
            # W20-D1 §1.2 (B-38): у сообщения руководителя в ленте — `asks:[id]`
            # («ждёт ваших ответов: N → справа»). Сообщения без вопросов поля не получают.
            mod.mark_asks(detail.get("thread") or [], questions)
            # «Нужен ваш ответ» и счётчики: вопрос из комментария — тоже причина ждать
            # человека. Снятые («это не вопрос») и «ответил текстом» — не считаются.
            if any(isinstance(q, dict) and (q.get("for") or "mikhail") == "mikhail"
                   and q.get("needs_answer") for q in questions):
                detail["needs_you"] = True
            # W19-D2 (B-20, B-21): решения — статус из реестра ответов и реакция
            # руководителя. Принятое/отклонённое (`open=False`) сразу уходит из
            # «Нужен ваш ответ» и из счётчиков — по данным API, без перезагрузки.
            if isinstance(detail.get("decisions"), list):
                dec_reactions = mod.decision_reactions_from_thread(detail.get("thread") or [],
                                                                   lead=room.get("orchestrator"))
                if meta_reactions:
                    dec_reactions = mod.merge_reactions(meta_reactions, dec_reactions)
                detail["decisions"] = mod.reconcile_decisions(
                    [d for d in detail["decisions"] if isinstance(d, dict)], stored,
                    lambda row: mod.reaction_for_question(row, dec_reactions))
                detail["decision_actions"] = {
                    "labels": dict(mod.DECISION_ACTION_RU),
                    "hints": dict(mod.DECISION_ACTION_HINT),
                    "status_labels": dict(mod.DECISION_STATUS_RU),
                    "chain_hint": mod.CHAIN_HINT,
                }
            dropped = rec.get("steps_dropped") if isinstance(rec.get("steps_dropped"), list) else []
            # W14-H §12: действия пользователя по шагу и реакция руководителя на них
            steps = mod.link_steps(detail.get("next_steps") or [], questions, stored, dropped,
                                   rec, detail.get("thread") or [])
            detail["next_steps"] = steps
            detail["answers"] = {
                "items": [mod.answer_item(q) for q in questions
                          if isinstance(q, dict) and (q.get("answer_state") not in (None, "", "open")
                                                      or q.get("needs_explanation"))],
                "summary": mod.summary(questions, steps),
                "pending_label": mod.PENDING_RU,
                "waiting_label": mod.STATE_RU["waiting_explanation"],
                "conflict_label": mod.CONFLICT_RU,
                "cancelled_label": mod.CANCELLED_RU,
            }
        except Exception as exc:  # noqa: BLE001 - страница запроса важнее меток
            self.log.warning("answers view %s: %s" % (detail.get("id"), exc))

    # --- критик: объяснение, ход цикла и страховки (W13-E §7, §9) -------------

    def _critic_view(self, room: dict, rec: dict, detail: dict) -> None:
        """Дополнить `detail.critic` режимом и ходом цикла, не ломая прежние ключи.

        Старые ключи (`enabled, state, verdict, round, max_rounds, issues, task_id`)
        остаются как были; добавляются `mode`, `round_cap`, `paused`, `stopped`,
        `progress` и `rounds_history`. Состояния расширены: `paused`, `stalled`, `capped`.
        """
        if not isinstance(detail, dict):
            return
        critic = detail.get("critic")
        critic = dict(critic) if isinstance(critic, dict) else {}
        mode = str(rec.get("critic_mode") or room.get("critic_mode") or "rounds")
        if mode not in ("rounds", "until_approved"):
            mode = "rounds"
        try:
            cap = int(rec.get("critic_round_cap") or room.get("critic_round_cap") or 12)
        except (TypeError, ValueError):
            cap = 12
        now = int(time.time())
        pause = rec.get("critic_pause") if isinstance(rec.get("critic_pause"), dict) else None
        if pause and int(pause.get("until") or 0) <= now:
            pause = None                        # пауза истекла — она уже не новость
        stop = rec.get("critic_stop") if isinstance(rec.get("critic_stop"), dict) else None
        history = rec.get("critic_rounds") if isinstance(rec.get("critic_rounds"), list) else []
        progress = {}
        try:
            func = getattr(self.mod("critic_loop"), "progress", None) if self._has_mod("critic_loop") else None
            if callable(func):
                progress = func(rec, detail) or {}
        except Exception as exc:  # noqa: BLE001 - страница важнее статистики цикла
            self.log.warning("critic progress %s: %s" % (detail.get("id"), exc))
        critic.update({"mode": mode, "round_cap": cap,
                       "paused": pause, "stopped": stop,
                       "progress": progress,
                       "rounds_history": [item for item in history if isinstance(item, dict)]})
        if critic.get("enabled"):
            if stop:
                critic["state"] = "stalled" if str(stop.get("kind")) == "no_progress" else "capped"
            elif pause:
                critic["state"] = "paused"
        detail["critic"] = critic

    def _drop_known_critic_question(self, room: dict, rec: dict, detail: dict) -> None:
        """Убрать вопрос «сколько раундов/прогонов критика» — это задано в комнате.

        Требование §7(в): руководитель не должен переспрашивать то, что уже стоит в
        настройках комнаты. Вопрос не показываем; факт пишем в журнал комнаты один раз.
        """
        if not isinstance(detail, dict):
            return
        # W17-B §7: служебные вопросы уже убраны чтением (engine_read) — здесь только
        # запись в журнал и пересчёт «ждёт тебя», чтобы бейдж вкладки не держался на
        # скрытом вопросе. Старый путь фильтрации оставлен для заглушек движка.
        hidden = detail.pop("hidden_questions", None)
        questions = detail.get("questions")
        if not isinstance(questions, list):
            questions = detail.get("open_questions")
        questions = questions if isinstance(questions, list) else []
        kept, dropped = [], []
        for item in questions:
            if isinstance(item, dict) and _is_critic_rounds_question(item.get("text")):
                dropped.append(item)
            else:
                kept.append(item)
        dropped = list(dropped) + [item for item in (hidden or []) if isinstance(item, dict)]
        if not dropped:
            return
        detail["questions"] = kept
        if isinstance(detail.get("open_questions"), list):
            detail["open_questions"] = kept
        # счётчик «ждёт тебя»: пересчитываем без скрытых вопросов (B7-3)
        open_pavel = any((item.get("for") or "mikhail") == "mikhail" and not item.get("answered")
                         for item in kept if isinstance(item, dict))
        blocked = any(node.get("needs_human") for node in (detail.get("tree") or [])[1:]
                      if isinstance(node, dict))
        detail["needs_you"] = (str(detail.get("status") or "") == "needs_you" or open_pavel
                               or blocked)
        if detail.get("critic") is None or not isinstance(detail.get("critic"), dict) \
                or detail["critic"].get("enabled"):
            mode = str(rec.get("critic_mode") or room.get("critic_mode") or "rounds")
            rounds = int(rec.get("critic_round_cap") or room.get("max_rounds") or 1)
            value = ("число раундов уже задано в настройках комнаты (%d)" % rounds
                     if mode != "until_approved" else
                     "в комнате выбран режим «до полного одобрения», число раундов не нужно")
            _journal_once(self.cfg, room.get("id"), "critic_review",
                          "Вопрос руководителя «сколько раундов критика» скрыт: " + value + ".")

    def _ensure_ingested(self, room: dict, detail: dict, rec: dict | None = None) -> None:
        """Готовый запрос, открытый до приёма watcher'ом, — принять сейчас.

        Иначе шаги запроса так и не попадают в бэклог комнаты и их нельзя
        отметить (WAVE8, Блок B). Приём идемпотентен по версии ответа, поэтому
        повторные открытия ничего не дублируют; ошибки только пишутся в лог.

        W38 фикс: подзадача проекта (K2) — не отдельный запрос комнаты; её
        открытие НЕ заводит запись в requests.json (иначе она становилась
        «корнем» и ломала счётчики подзадач и родителя).
        """
        if not isinstance(detail, dict) or str(detail.get("status") or "") != "done":
            return
        if str((rec or {}).get("kind") or "").lower() == "subtask":
            return
        if str(detail.get("kind") or "").lower() == "subtask" or detail.get("parent"):
            return
        try:
            ingest_request = getattr(self.mod("ingest"), "ingest_request", None)
            if callable(ingest_request):
                ingest_request(self.cfg, room, detail)
        except Exception as exc:  # noqa: BLE001 - страница запроса важнее приёма
            self.log.warning("ensure ingest %s: %s" % (detail.get("id"), exc))

    def _thread(self, room: dict, rid: str) -> list:
        """Лента диалога (server/thread.py); сбой чтения не роняет страницу запроса."""
        try:
            items = self.call("thread", "get_thread",
                              ((self.cfg, rid), {"room": room,
                                                 "board": room.get("board") or self.board}),
                              ((self.cfg, rid), {}))
        except ApiError as exc:
            self.log.warning("thread %s: %s" % (rid, exc.message))
            return []
        except Exception as exc:  # noqa: BLE001 - диалог вторичен по отношению к ответу
            self.log.warning("thread %s: %s" % (rid, exc))
            return []
        return items if isinstance(items, list) else []

    def h_team(self, query, body, room_id):
        room = self._room(room_id)
        roster: list = []
        orchestrator = str(room.get("orchestrator") or "").strip()
        if orchestrator:
            # директор первым: он ведёт запросы комнаты
            roster.append({"profile": orchestrator, "role": "orchestrator",
                           "note": "Разбирает запрос, раздаёт работу, сводит ответ", "pinned": True})
        for member in room.get("members") or []:
            profile = (member or {}).get("profile")
            if profile and profile != orchestrator:
                roster.append(dict(member))
        critic = str(room.get("critic") or "").strip()
        if critic and all(m.get("profile") != critic for m in roster):
            roster.append({"profile": critic, "role": "critic", "note": "", "pinned": False})
        members = self.call("engine_read", "team_state",
                            ((self.cfg, room.get("board") or self.board, roster, room.get("tenant")), {}),
                            ((self.cfg, room.get("board") or self.board, roster), {}))
        if isinstance(members, dict):
            members = members.get("members") or []
        members = self._with_models(room, members or [])
        members = self._with_labels(room, members or [])
        return 200, {"room": room_id, "generated_at": int(time.time()),
                     "dispatcher": self._dispatcher(), "members": members or []}, {}

    def _with_labels(self, room, members):
        """Подписи участников (WAVE13 §11): имя и должность вместо технического профиля.

        Порядок источников — `label` участника (руками в «Изменить»), описание
        профиля из `hermes profile describe` (кэш, обновляется в фоне), описание
        из `profile.yaml`, роль в комнате. Ни одна подпись не ждёт CLI: пока
        ответа нет, `label_pending=true`, интерфейс показывает описание профиля.
        """
        names = [str((m or {}).get("profile") or "").strip() for m in members if isinstance(m, dict)]
        labels = _labels(self.cfg, [name for name in names if name], self.log)
        descriptions = self._profile_descriptions()
        # Ручная подпись живёт в реестре комнаты, а `team_state` её не возвращает —
        # берём из состава комнаты (руководитель и критик задаются настройками).
        custom: dict = {}
        for member in room.get("members") or []:
            if isinstance(member, dict) and member.get("profile"):
                custom[str(member["profile"])] = str(member.get("label") or "")
        # WAVE17 B-17: руководитель и критик не в `members` — их подпись лежит в
        # карте `role_labels`. Источник подписи для интерфейса один и тот же.
        for profile, label in (room.get("role_labels") or {}).items():
            if profile and label:
                custom.setdefault(str(profile), str(label))
        out = []
        for member in members:
            if not isinstance(member, dict):
                out.append(member)
                continue
            item = dict(member)
            profile = str(item.get("profile") or "").strip()
            item.update(_decorate(descriptions.get(profile, ""), labels.get(profile),
                                  custom.get(profile) or item.get("label") or "", self.log))
            out.append(item)
        return out

    def _profile_descriptions(self) -> dict:
        """Описание профиля из `profile.yaml` (мост читает его без CLI): сразу и без задержки."""
        try:
            roster = self.call("engine_write", "list_profiles", ((self.cfg,), {}))
        except Exception:  # noqa: BLE001 - подпись вторична, ростер бывает недоступен
            return {}
        if isinstance(roster, dict):
            roster = roster.get("items") or []
        out: dict = {}
        for item in roster or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or item.get("profile") or "").strip()
            if name:
                out[name] = str(item.get("description") or "")
        return out

    def _with_models(self, room, members):
        """Дополнить строки команды моделью: замена комнаты поверх настроек агента.

        Руководитель и критик приходят в `members` не из `room["members"]`, поэтому
        их модель надо посчитать отдельно — иначе в интерфейсе видно «как у агента».
        """
        try:
            from agent_models import model_settings, agent_default  # noqa: PLC0415 - лениво
        except ImportError:
            try:
                from .agent_models import model_settings, agent_default  # type: ignore
            except Exception:  # модуль моделей ещё не поднят — отдаём как есть
                return members
        out = []
        for member in members:
            if not isinstance(member, dict):
                out.append(member)
                continue
            item = dict(member)
            profile = str(item.get("profile") or "").strip()
            if profile and not item.get("model_settings"):
                try:
                    item["model_settings"] = model_settings(self.cfg, room, profile)
                except Exception as exc:  # noqa: BLE001 - подпись модели вторична
                    self.log.warning("модель %s: %s" % (profile, exc))
            if profile and not item.get("agent_default"):
                try:
                    item["agent_default"] = agent_default(self.cfg, profile)
                except Exception:  # noqa: BLE001
                    pass
            # W13-A: «ушло на» — факт последнего запуска участника в комнате (для «Команды»).
            # Необязательное поле: нет запуска/сессии — пустой объект, а не ошибка.
            if profile and "model_sent" not in item:
                try:
                    try:
                        from .agent_models import member_sent  # noqa: PLC0415 - лениво
                    except ImportError:
                        from agent_models import member_sent  # type: ignore
                    item["model_sent"] = member_sent(self.cfg, room, profile)
                except Exception:  # noqa: BLE001 - подпись вторична
                    item["model_sent"] = {}
            out.append(item)
        return out

    def h_roadmap(self, query, body, room_id):
        self._room(room_id)
        with self.engine():
            view = self.call("ingest", "roadmap_view", ((self.cfg, room_id), {}))
        if not isinstance(view, dict):
            view = {"phases": view or []}
        view.setdefault("room", room_id)
        return 200, view, {}

    def h_backlog(self, query, body, room_id):
        self._room(room_id)
        statuses = self._csv(query, "status")
        bad = [s for s in statuses if s not in BACKLOG_STATUSES]
        if bad:
            raise err(400, "Неизвестный статус", statuses=bad, allowed=list(BACKLOG_STATUSES))
        kinds = self._csv(query, "kind")
        bad_kinds = [k for k in kinds if k not in BACKLOG_KINDS]
        if bad_kinds:
            raise err(400, "Неизвестный вид элемента", kinds=bad_kinds, allowed=list(BACKLOG_KINDS))
        limit = self._limit(query, default=200, high=500)
        view = self._backlog(room_id)
        items = view["items"]
        if statuses:
            items = [i for i in items if (i or {}).get("status") in statuses]
        if kinds:
            items = [i for i in items if (i or {}).get("kind") in kinds]
        view["items"] = items[:limit]
        return 200, view, {}

    def h_reports(self, query, body, room_id):
        self._room(room_id)
        with self.engine():
            items = self.call("reports", "list_reports", ((self.cfg, room_id), {}))
        if isinstance(items, dict):
            items = items.get("items") or []
        return 200, {"room": room_id, "items": items or []}, {}

    def h_report_get(self, query, body, room_id, key):
        self._room(room_id)
        with self.engine():
            rep = self.call("reports", "find_report", ((self.cfg, room_id, key), {}))
        if not rep:
            raise err(404, "Отчёт не найден", room=room_id, key=key)
        if isinstance(rep, str):
            rep = {"path": rep, "kind": "spec"}
        path = rep.get("path")
        with self.engine():
            loaded = self.call("reports", "load_report", ((self.cfg, path), {}))
        rep_kind = rep.get("kind") or ("html" if str(path).lower().endswith((".html", ".htm")) else "spec")
        if (isinstance(loaded, dict) and loaded.get("kind") == "html") or rep_kind == "html":
            payload = {"kind": "html",
                       "url": (loaded.get("url") if isinstance(loaded, dict) else None)
                       or "/api/file?path=" + quote(str(path), safe=""),
                       "title": (loaded.get("title") if isinstance(loaded, dict) else None)
                       or rep.get("title") or key}
            return 200, payload, {"ETag": http_util.etag_of(http_util.json_bytes(payload)),
                                  "Cache-Control": "no-cache"}
        loaded = loaded if isinstance(loaded, dict) else {}
        errors = loaded.get("errors") or []
        # W32-D (дефект 39): пустой отчёт (0 блоков) — не «не найдено» и не
        # поломка: свой код и точная причина, чтобы интерфейс объяснил и
        # предложил построить отчёт из данных задачи.
        if loaded.get("empty"):
            raise ApiError(409, "Отчёт пуст — 0 блоков: показывать нечего",
                           code="report_empty",
                           detail={"reason": loaded.get("reason") or "в отчёте ноль блоков",
                                   "blocks": 0, "path": loaded.get("path") or str(path),
                                   "title": rep.get("title") or key,
                                   "room": room_id, "key": key})
        if errors:
            raise ApiError(502, "Отчёт не прошёл проверку: %s" % str(errors[0])[:300],
                           detail={"errors": errors[:50], "room": room_id, "key": key,
                                   "path": str(path),
                                   "warnings": loaded.get("warnings") or []})
        spec = loaded.get("spec") if "spec" in loaded else loaded
        if not isinstance(spec, dict) or not spec:
            raise ApiError(502, "Отчёт пуст или не читается",
                           detail={"errors": errors or ["пустой report.json"], "path": str(path)})
        return 200, spec, {"ETag": http_util.etag_of(http_util.json_bytes(spec)),
                           "Cache-Control": "no-cache"}

    def h_report_file(self, query, body, room_id, key, rel=""):
        """Статика папки отчёта: /reports/<room>/<key>/<файл> (URL из reports.py)."""
        with self.engine():
            res = self.call("reports", "serve_report_file", ((self.cfg, room_id, key, rel), {}))
        if not (isinstance(res, tuple) and len(res) == 3):
            raise ApiError(500, "Модуль reports вернул неверный ответ", detail={"module": "reports"})
        status, headers, payload = res
        status = int(status or 200)
        if status != 200:
            raise self._passthrough_error(status, payload, "%s/%s/%s" % (room_id, key, rel))
        headers = dict(headers or {})
        ctype = headers.pop("Content-Type", None) or "application/octet-stream"
        headers.pop("Content-Length", None)
        if isinstance(payload, Path):
            try:
                payload = payload.read_bytes()
            except OSError as exc:
                raise err(404, "Файл отчёта не найден", path=str(payload)) from exc
        headers.setdefault("Cache-Control", "no-cache")
        return int(status or 200), Raw(payload or b"", str(ctype), headers), {}

    def h_journal(self, query, body, room_id):
        self._room(room_id)
        limit = self._limit(query, default=50, high=200)
        needle = (query.get("q") or [""])[0].strip().lower()
        view = self.call("ingest", "journal_view",
                         ((self.cfg, room_id), {"limit": limit, "q": needle}),
                         ((self.cfg, room_id), {}))
        if isinstance(view, list):
            view = {"items": view}
        if not isinstance(view, dict):
            view = {"items": []}
        items = view.get("items") or []
        if needle:
            items = [item for item in items
                     if needle in str((item or {}).get("text") or "").lower()
                     or needle in str((item or {}).get("kind") or "").lower()]
        payload = {"room": room_id, "items": items[:limit],
                   "next_cursor": view.get("next_cursor"),
                   "has_more": bool(view.get("has_more"))}
        return 200, payload, {}

    def h_search(self, query, body):
        needle = (query.get("q") or [""])[0].strip()
        if len(needle) < 2:
            raise err(400, "Поисковый запрос короче 2 символов", field="q", length=len(needle))
        if len(needle) > 200:
            raise err(400, "Поисковый запрос длиннее 200 символов", field="q", length=len(needle))
        room_id = (query.get("room") or [""])[0].strip() or None
        if room_id:
            self._room(room_id)
        limit = self._limit(query, default=20, high=50)
        items = self.call("search", "query",
                          ((self.cfg, needle, room_id, limit), {}),
                          ((self.cfg, needle), {"room": room_id, "limit": limit}))
        if isinstance(items, dict):
            items = items.get("items") or []
        items = items or []
        total = len(items)
        try:
            counted = self.call("search", "total", ((self.cfg, needle, room_id), {}),
                                ((self.cfg, needle), {"room": room_id}))
            if isinstance(counted, int) and counted >= 0:
                total = counted
        except ApiError:
            pass
        except Exception as exc:  # noqa: BLE001 - total не должен ломать поиск
            self.log.warning("search.total: %s" % exc)
        return 200, {"q": needle, "room": room_id, "total": total, "items": items[:limit]}, {}

    # --- файлы, календарь, экспорт ---
    def _artifact_room(self, room_id):
        """Комната для файлов ЭТОЙ комнаты (B-22): словарь или None, если не указана."""
        room_id = str(room_id or "").strip()
        if not room_id:
            return None
        room = self._room(room_id)
        if not isinstance(room, dict):
            raise err(404, "Комната не найдена", room=room_id)
        return room

    def _artifact_guard(self, path: str, room: dict) -> None:
        """Проверка пути файла: корни комнаты (папка проекта, зеркало) и внешние файлы.

        Отказы — человеческим текстом: «Файл удалён или перемещён» только когда файла
        правда нет; «Файл нельзя открыть…» — когда он есть, но тип/имя запрещены.
        """
        roots = config.room_roots(self.cfg, room)
        if config.path_allowed(self.cfg, path, roots=roots) is not None:
            return
        if config.external_allowed(self.cfg, path) is not None:
            return                             # B-27: показываем, но с предупреждением
        try:
            candidate = Path(path).resolve(strict=False)
        except (OSError, ValueError):
            candidate = None
        exists = False
        try:
            exists = bool(candidate is not None and candidate.is_file())
        except OSError:
            exists = False
        if exists:
            raise err(403, "Файл нельзя открыть: запрещённый тип или имя",
                      reason="blacklisted", path=path)
        raise err(404, "Файл удалён или перемещён", path=path)

    def h_file(self, query, body):
        path = (query.get("path") or [""])[0].strip()
        if not path:
            raise err(400, "Нужен параметр path", field="path")
        # P2/C1: относительный путь считается от каталога данных — ссылки пакета
        # (`packages/<room>/<rid>/…`) не выдают раскладку машины и не требуют её знать.
        if not Path(path).is_absolute() and not re.match(r"^[A-Za-z]:[\\/]", path):
            path = str(Path(self.cfg.data_dir) / path)
        self._deny_log_file(path)          # D13: журналы — только через /api/logs (с маскировкой)
        room = self._artifact_room((query.get("room") or [""])[0])
        if room is not None:
            # B-22: артефакты читаются из корней комнаты, а не только из общих
            self._artifact_guard(path, room)
            extra = {"roots": config.room_roots(self.cfg, room), "allow_external": True}
        else:
            self._file_guard(path)
            extra = None
        try:
            if extra:
                res = self.call("files", "open_file", ((self.cfg, path), dict(extra)),
                                ((self.cfg, path), {}))
            else:
                res = self.call("files", "open_file", ((self.cfg, path), {}))
        except ApiError:
            raise
        except Exception as exc:  # noqa: BLE001
            self.log.error("open_file %s" % path, exc)
            raise ApiError(500, "Не удалось отдать файл", detail={"path": path}) from exc
        if not (isinstance(res, tuple) and len(res) == 3):
            raise ApiError(500, "Модуль files вернул неверный ответ", detail={"module": "files"})
        status, headers, payload = res
        status = int(status or 200)
        if status != 200:
            raise self._passthrough_error(status, payload, path)
        headers = dict(headers or {})
        ctype = headers.pop("Content-Type", None) or headers.pop("content-type", None) \
            or "application/octet-stream"
        if isinstance(payload, Path):
            try:
                payload = payload.read_bytes()
            except OSError as exc:
                raise err(404, "Файл не найден", path=path) from exc
        if str(ctype).startswith("text/html"):
            headers.setdefault("Content-Security-Policy", self._report_csp())
        headers.setdefault("Cache-Control", "no-cache")
        return 200, Raw(payload or b"", str(ctype), headers), {}

    def h_files_launch(self, query, body):
        """POST /api/files/launch — «Открыть» и «Показать в папке» (W26-D3).

        Тело: `{path, room?, mode?: "open"|"reveal"}`. `open` (по умолчанию) —
        файл открывает программа по умолчанию (ShellExecute в сеансе человека,
        как двойной клик); `reveal` — проводник с выделением файла. Оба действия
        делает сервер: раньше окно открывал браузер, а внутри Hermes Desktop
        новые окна (`window.open`) блокируются, и «Открыть» не делал ничего.

        Путь проверяется так же, как чтение: `_artifact_guard` (корни комнаты,
        зеркало, внешние файлы B-27) и белый список `files`; журналы не отдаются.
        Ответ: `{ok, path, mode, opened}`; отказ — понятным русским текстом.
        """
        payload = body if isinstance(body, dict) else {}
        path = payload.get("path")
        if not isinstance(path, str) or not path.strip():
            raise err(400, "Нужен path", field="path")
        path = path.strip()
        mode = str(payload.get("mode") or "open").strip().lower()
        if mode not in ("open", "reveal"):
            raise err(400, "mode: open или reveal", field="mode", value=mode)
        room_id = str(payload.get("room") or "").strip()
        self._deny_log_file(path)
        if room_id:
            room = self._artifact_room(room_id)
            self._artifact_guard(path, room)
            args = ((self.cfg, path),
                    {"roots": config.room_roots(self.cfg, room), "allow_external": True})
            fallback = ((self.cfg, path), {})
        else:
            self._file_guard(path)
            args = ((self.cfg, path), {})
            fallback = args
        action, message = (("launch", "Не удалось открыть файл программой по умолчанию")
                           if mode == "open" else
                           ("reveal", "Не удалось показать файл в папке"))
        try:
            res = self.call("files", action, args, fallback)
        except ApiError:
            raise
        except Exception as exc:  # noqa: BLE001
            self.log.error("%s %s" % (action, path), exc)
            raise ApiError(500, message, detail={"path": path}) from exc
        if isinstance(res, dict):
            opened = bool(res.get("opened", res.get("revealed", res.get("ok", True))))
        else:
            opened = bool(res)
        if not opened:
            raise err(400, message, path=path)
        return 200, {"ok": True, "path": path, "mode": mode, "opened": True,
                     "revealed": mode == "reveal"}, {}

    def h_files_info(self, query, body):
        """GET /api/files/info?path=… — есть ли файл на диске (W26-D4).

        Нужно чипам-ссылкам свода: прежде чем рисовать «Открыть», приложение
        проверяет существование и показывает серую «не найден», а не ложную
        кнопку. Ответ:
          `{ok, exists: true|false|null, path, name, size}`;
        `null` — путь вне разрешённых каталогов: существование не подтверждаем и
        не отрицаем (чип остаётся обычным), чтобы не подсказывать чужие пути.
        """
        path = (query.get("path") or [""])[0].strip()
        if not path:
            raise err(400, "Нужен параметр path", field="path")
        name = Path(path).name
        try:
            candidate = Path(path).resolve(strict=False)
        except (OSError, ValueError):
            raise err(400, "Некорректный путь", field="path", path=path) from None
        inside = False
        for root in getattr(self.cfg, "allowed_roots", ()) or ():
            try:
                candidate.relative_to(Path(root).resolve())
                inside = True
                break
            except (OSError, ValueError, TypeError):
                continue
        if not inside:
            return 200, {"ok": True, "exists": None, "path": path, "name": name,
                         "size": None, "reason": "outside_roots"}, {}
        try:
            exists = candidate.is_file()
            size = candidate.stat().st_size if exists else None
        except OSError:
            exists, size = False, None
        return 200, {"ok": True, "exists": bool(exists), "path": path, "name": name,
                     "size": size, "ext": candidate.suffix.lower()}, {}

    def h_artifact_open(self, query, body):
        """POST /api/artifacts/open — прежний адрес «Показать в папке» (до W26-D3).

        Оставлен для совместимости (старые сборки и внешние ссылки): то же
        действие, что `/api/files/launch {mode:"reveal"}`.

        Тело: `{path, room}`. Путь проверяется по корням ЭТОЙ комнаты (папка проекта,
        зеркало в Vault) и, как исключение B-27, по отдельной проверке внешних файлов.
        Ответ: `{ok, path, revealed}`; отказ — понятным русским текстом.
        """
        payload = body if isinstance(body, dict) else {}
        path = payload.get("path")
        if not isinstance(path, str) or not path.strip():
            raise err(400, "Нужен path", field="path")
        path = path.strip()
        room_id = str(payload.get("room") or "").strip()
        if not room_id:
            raise err(400, "Нужен room", field="room")
        room = self._artifact_room(room_id)
        self._deny_log_file(path)
        self._artifact_guard(path, room)
        roots = config.room_roots(self.cfg, room)
        try:
            res = self.call("files", "reveal", ((self.cfg, path),
                                                {"roots": roots, "allow_external": True}),
                            ((self.cfg, path), {}))
        except ApiError:
            raise
        except Exception as exc:  # noqa: BLE001
            self.log.error("reveal %s" % path, exc)
            raise ApiError(500, "Не удалось открыть проводник", detail={"path": path}) from exc
        revealed = bool(res.get("revealed")) if isinstance(res, dict) else bool(res)
        if not revealed:
            raise err(400, "Не удалось открыть в проводнике", path=path)
        return 200, {"ok": True, "path": path, "revealed": True}, {}

    # --- журналы -----------------------------------------------------------
    def h_logs(self, query, body):
        """GET /api/logs?name=engine.log&tail=200 — хвост журнала с маскировкой секретов (D13)."""
        name = ((query.get("name") or query.get("file") or ["engine.log"])[0] or "").strip() or "engine.log"
        if ".." in name or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", name):
            raise err(400, "name: имя файла журнала (латиница, цифры, . _ -)", field="name", value=name)
        raw_tail = (query.get("tail") or ["200"])[0].strip() or "200"
        try:
            tail = int(raw_tail)
        except ValueError:
            raise err(400, "tail: число строк", field="tail", value=raw_tail) from None
        if tail < 1 or tail > 1000:
            raise err(400, "tail: от 1 до 1000 строк", field="tail", value=tail)
        log_dir = Path(self.cfg.log_dir).resolve()
        try:
            target = (log_dir / name).resolve()
            target.relative_to(log_dir)
        except (OSError, ValueError):
            raise err(403, "Журнал вне data/logs", path=name) from None
        if not target.is_file():
            raise err(404, "Журнал не найден", name=name, dir=str(log_dir))
        lines = sf.read_text(target, "").splitlines()[-tail:]
        text = "\n".join(http_util.mask_secrets(line) for line in lines)
        if text:
            text += "\n"
        return 200, Raw(text, "text/plain; charset=utf-8",
                        {"Cache-Control": "no-store"}), {}

    def _deny_log_file(self, path: str) -> None:
        """Журналы не отдаём как обычный файл: в них бывают секреты из argv/stderr."""
        low = str(path).replace("\\", "/").lower()
        log_dir = Path(self.cfg.log_dir)
        inside = False
        try:
            inside = Path(path).resolve(strict=False).is_relative_to(log_dir.resolve())
        except (OSError, ValueError):
            inside = False
        if low.endswith(".log") or low.endswith(".log.1") or inside:
            raise err(403, "Журналы не отдаются через /api/file — используйте GET /api/logs",
                      reason="blacklisted", path=path)

    def h_ics(self, query, body):
        room_id = (query.get("room") or [""])[0].strip()
        if not room_id:
            raise err(400, "Нужен параметр room", field="room")
        room = self._room(room_id)
        ids = [part.strip() for part in (query.get("items") or [""])[0].split(",") if part.strip()]
        all_flag = (query.get("all") or ["0"])[0].strip().lower() in ("1", "true", "yes")
        if not ids and not all_flag:
            raise err(400, "Нужны items или all=1", field="items")
        with self.engine():
            meta: dict = {}
            text = self.call("ics", "ics_for_items",
                             ((self.cfg, room_id, ids), {"all_open": all_flag, "meta": meta}),
                             ((self.cfg, room_id, ids), {"all_open": all_flag}))
        if ids or all_flag:
            if not isinstance(text, str) or not text.strip() or not meta.get("count", 1):
                raise err(404, "Нет элементов с датой", room=room_id,
                          missing=meta.get("missing") or [], items=ids or None)
        headers = {"Content-Disposition": 'attachment; filename="%s.ics"' % room_id,
                   "Cache-Control": "no-store"}
        return 200, Raw(text or "", "text/calendar; charset=utf-8", headers), {}

    def h_export_md(self, query, body, rid):
        detail, rec = self._export_detail(rid)
        text = self.call("export", "export_request_md", ((detail,), {}))
        name = (rec.get("slug") or rid) + ".md"
        return 200, Raw(text or "", "text/markdown; charset=utf-8",
                        {"Content-Disposition": 'attachment; filename="%s"' % name,
                         "Cache-Control": "no-store"}), {}

    def h_export_html(self, query, body, rid):
        detail, rec = self._export_detail(rid)
        try:
            html_text = self.call("export", "export_request_html", ((self.cfg, detail), {}),
                                  ((detail,), {}))
        except ApiError:
            raise
        except Exception as exc:  # noqa: BLE001 - экспорт может упасть на рендере
            self.log.error("export_request_html %s" % rid, exc)
            raise ApiError(502, "Не удалось собрать HTML-экспорт",
                           detail={"stderr": str(exc)[-1000:]}) from exc
        name = (rec.get("slug") or rid) + ".html"
        return 200, Raw(html_text or "", "text/html; charset=utf-8",
                        {"Content-Disposition": 'attachment; filename="%s"' % name,
                         "Content-Security-Policy": self._report_csp(),
                         "Cache-Control": "no-store"}), {}

    # --- обслуживание комнаты ---
    def _export_detail(self, rid: str) -> tuple:
        room, rec = self._find_record(rid)
        detail = self._detail(room, rid, rec.get("extra_cards"), rec.get("critic"), rec.get("answers"))
        state = (detail.get("synthesis") or {}).get("state")
        if state != "ready":
            raise err(409, "Ответ ещё не готов", reason="synthesis_pending", rid=rid)
        return detail, rec

