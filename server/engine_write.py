"""Запись в канбан «Комнаты команды» — только через CLI `hermes kanban`.

Правила (docs/ENGINE-FACTS.md, ARCHITECTURE §1.4, §12):
* приложение НИКОГДА не пишет в kanban.db напрямую — только subprocess CLI;
* `--board` ставится ПЕРЕД глаголом;
* тело карточки — через `--body-file` (UTF-8 без BOM), комментарий — позициональным
  текстом после `--`, автора задаём `--author`;
* env перед вызовом чистится от `HERMES_DELEGATED_CHILD_CONTEXT`, `HERMES_KANBAN_DB`,
  `HERMES_KANBAN_TASK`, `HERMES_KANBAN_BOARD` и получает `HERMES_KANBAN_HOME`;
* каждый вызов пишется в `data/logs/engine.log` (команда без тела, мс, код возврата);
* `decompose` — только по явному вызову пользователя (LLM, таймаут 180 с).

Чтение (статус карточки перед действием) — sqlite `mode=ro`, это разрешено.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

# --- раскладка по файлам: перенесённые имена доступны отсюда, как и раньше ---
try:
    from .engine_cli import (CLEAN_ENV_KEYS, DEFAULT_TIMEOUT, EngineWriteError, _MSG, _argv, _classify, _env,
        _error_from, _guard_argv, _log, _log_args, _run, _run_json, _tail, opt, positional)  # noqa: F401
    from .engine_write_guard import (AUTHOR_MAXIM, DISPATCH_COOLDOWN_S, DISPATCH_MAX_DEFAULT,
        DISPATCH_MAX_LIMIT, TASK_ID_RE, UNASSIGN_VALUES, assert_author, assert_owned,
        assert_profile, assert_task_id, dispatch_board, dispatch_guard, dispatch_max, no_nul,
        reset_dispatch_guard, tree_ids)  # noqa: F401
except ImportError:  # pragma: no cover
    from engine_cli import (CLEAN_ENV_KEYS, DEFAULT_TIMEOUT, EngineWriteError, _MSG, _argv, _classify, _env,
        _error_from, _guard_argv, _log, _log_args, _run, _run_json, _tail, opt, positional)  # noqa: F401  # type: ignore
    from engine_write_guard import (AUTHOR_MAXIM, DISPATCH_COOLDOWN_S, DISPATCH_MAX_DEFAULT,  # type: ignore
        DISPATCH_MAX_LIMIT, TASK_ID_RE, UNASSIGN_VALUES, assert_author, assert_owned,
        assert_profile, assert_task_id, dispatch_board, dispatch_guard, dispatch_max, no_nul,
        reset_dispatch_guard, tree_ids)  # noqa: F401

try:  # пакетный и «плоский» импорт: аккуратное число в текстах ошибок
    from .app_common import ru_num
except ImportError:  # pragma: no cover
    from app_common import ru_num  # type: ignore

DECOMPOSE_TIMEOUT = 180
#: Предел текста заметки (комментарий, ответ, доработка). Текст запроса
#: проверяется в HTTP-слое по `app_common.MAX_TEXT` (1 000 000) и в карточку
#: идёт файлом, а не аргументом командной строки.
MAX_TEXT = 200_000
CREATED_BY = "Комната команды"
TENANT_PREFIX = "room:"
#: W32-A2 (Д34): корень комнаты создаётся СРАЗУ руководителю (без `--triage`) — иначе
#: карточку разбирает авто-декомпозер Hermes и плодит ветки. Ветки/подзадачи, созданные
#: не человеком и не после «да», помечаются этим префиксом в теле карточки.
ROOT_LEADER_RULES = (
    "КАК РАБОТАТЬ С ЭТОЙ ЗАДАЧЕЙ:\n"
    "- Сначала изучение и ПРЕДЛОЖЕНИЕ плана: что сделано, что нет, шаги, вопросы.\n"
    "- Свод — предложение. Слова «готово», «закрыто», «передать» статус задачи не меняют; "
    "статус «Готово» ставит только человек.\n"
    "- Новые ветки и подзадачи — предложением с обоснованием. Создавать их можно только "
    "после «да» человека.\n"
    "- Ждёшь другую карточку — скажи прямо, чего ждёшь; не блокируй задачу текстом.\n"
    "- Ты — надзиратель комнаты: следи за ВСЕМИ подчинёнными (исполнители, критик, свод, "
    "итоговая сверка), добивайся смены критика и сверки, разбирай карточки «Разобрать "
    "остановку» и сам снимай ПРИЧИНУ остановки (навык, лимит провайдера, локальная модель, "
    "права, канал, воркер, claim), а не перекладывай её на владельца. Служебное "
    "(архивировать, закрыть, перезапустить) решай сам; владельцу — только то, что требует "
    "его решения.\n"
    "- Шаги, решения и разрешения на согласование пиши с тремя полями: what (что "
    "предлагается), why (зачем), consequence (что будет, если согласиться / если нет; "
    "для шага — какие карточки создадутся, что запустится или остановится). Без них пункт "
    "владельцу не показывают, он вернётся к тебе на доработку.\n"
    "- Не задавай владельцу рутинных вопросов и не проси согласий на технические шаги "
    "(слияния/PR и проверка CI, нарезка и создание карточек, запуск проверок и тестов, "
    "порядок шагов, переименования, пуш в приватный репозиторий после проверки секретов): "
    "решай сам и фиксируй решение с рекомендацией. Автоматика применит рутину и среднее "
    "от твоего имени по шкале доверия и без твоего согласия; владельцу — только важное и "
    "необратимое (цели, деньги, внешние контакты, удаление, оплата, секреты, письма людям).")
PROPOSAL_MARK = "ПРЕДЛОЖЕНИЕ (создано не человеком — без «да» работу не начинать)"
PROPOSAL_LINE = PROPOSAL_MARK + ": "


def mark_proposal(body: str, reason: str = "") -> str:
    """Пометить тело карточки как ПРЕДЛОЖЕНИЕ (Д34): ветка/подзадача ждёт «да».

    Одна метка на тело: повторная пометка не дублируется (идемпотентно).
    """
    text = body if isinstance(body, str) else str(body or "")
    if text.startswith(PROPOSAL_MARK):
        return text
    head = PROPOSAL_LINE + (reason.strip() + "\n\n" if reason.strip() else "\n")
    return head + text


_ACTIONS = ("dispatch", "comment", "answer", "unblock", "reassign", "rework", "retry",
            "archive", "decompose", "create_card",
            # W31-A1: «Отправить на проверку» — карточка уходит в `review` штатной
            # командой движка (`request-review`), а не правкой БД.
            "request_review")


# ---------------------------------------------------------------- служебное


def _write_body(cfg, body: str, slug: str) -> Path:
    """Временный файл тела: UTF-8 без BOM.

    Канбан читает `--body-file` через `read_text(encoding='utf-8-sig')`, то есть с
    универсальными переводами строк: CRLF всё равно станет LF. Нормализуем заранее,
    чтобы в карточке было ровно то, что мы записали (содержимое и кавычки — дословно).
    """
    tmp_dir = Path(cfg.tmp_dir)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^0-9A-Za-z_.-]+", "-", str(slug or "body"))[:40] or "body"
    path = tmp_dir / f"{safe}-{uuid.uuid4().hex[:8]}.md"
    text = (body or "").replace("\r\n", "\n").replace("\r", "\n")
    path.write_bytes(text.encode("utf-8"))
    return path


def _title(title: str, body: str = "") -> str:
    text = (title or "").strip()
    if not text:
        for line in (body or "").splitlines():
            line = line.strip().lstrip("#").strip()
            if line:
                text = line[:120]
                break
    text = " ".join(text.split()) or "Задача"
    if text.startswith("-"):
        text = "Задача: " + text
    return text[:200]


def _validate_text(text: str, field: str = "текст") -> str:
    text = text if isinstance(text, str) else ("" if text is None else str(text))
    if not text.strip():
        raise EngineWriteError("bad_request", f"Пустой {field}.")
    if len(text) > MAX_TEXT:
        raise EngineWriteError("bad_request",
                               f"Слишком длинный {field}: {ru_num(len(text))} знаков, "
                               f"а можно не больше {ru_num(MAX_TEXT)}. Сократите текст.")
    return no_nul(text, field)


# ---------------------------------------------------------------- чтение статуса

def _db_path(cfg, board: str) -> Path:
    return Path(cfg.kanban_db(board))


def _task_row(cfg, board: str, task_id: str) -> dict | None:
    """Строка tasks (только чтение, mode=ro). None — карточки/БД нет."""
    if not task_id:
        return None
    db = _db_path(cfg, board)
    if not db.exists():
        return None
    try:
        con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=3)
    except sqlite3.Error:
        return None
    try:
        con.row_factory = sqlite3.Row
        row = con.execute("SELECT id,title,status,assignee,tenant,created_at FROM tasks WHERE id=?",
                          (str(task_id),)).fetchone()
        return dict(row) if row else None
    except sqlite3.Error:
        return None
    finally:
        con.close()


def last_comment(cfg, board: str, task_id: str) -> dict | None:
    """Последний комментарий карточки: ``{id, author, text, at}`` (docs/API.md §6.3)."""
    if not task_id:
        return None
    db = _db_path(cfg, board)
    if not db.exists():
        return None
    try:
        con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=3)
    except sqlite3.Error:
        return None
    try:
        con.row_factory = sqlite3.Row
        row = con.execute("SELECT id, author, body, created_at FROM task_comments "
                          "WHERE task_id = ? ORDER BY id DESC LIMIT 1", (str(task_id),)).fetchone()
    except sqlite3.Error:
        return None
    finally:
        con.close()
    if row is None:
        return None
    return {"id": int(row["id"]), "author": str(row["author"] or "mikhail"),
            "text": str(row["body"] or ""), "at": int(row["created_at"] or 0)}


def _related_ids(cfg, board: str, task_id: str) -> list[str]:
    """id карточки и её соседей в обе стороны (decompose: parent_id→child_id=root)."""
    db = _db_path(cfg, board)
    if not db.exists():
        return [task_id]
    try:
        con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=3)
    except sqlite3.Error:
        return [task_id]
    try:
        rows = con.execute(
            "SELECT id FROM tasks WHERE id IN ("
            " SELECT ? UNION SELECT parent_id FROM task_links WHERE child_id=?"
            " UNION SELECT child_id FROM task_links WHERE parent_id=?)",
            (task_id, task_id, task_id)).fetchall()
        return [r[0] for r in rows] or [task_id]
    except sqlite3.Error:
        return [task_id]
    finally:
        con.close()


# ---------------------------------------------------------------- диспетчер

def _pid_alive(pid) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
            if not handle:
                return False
            try:
                code = ctypes.c_ulong()
                ok = ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
                return bool(ok) and code.value == 259  # STILL_ACTIVE
            finally:
                ctypes.windll.kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except (OSError, ValueError):
        return False


def _gateway_alive(cfg) -> bool:
    """Диспетчер без engine_read: gateway_state.json (свежесть ≤120 с) + живой pid."""
    home = Path(cfg.hermes_home)
    try:
        state = json.loads((home / "gateway_state.json").read_text("utf-8", "replace"))
    except (OSError, ValueError):
        state = {}
    if not state:
        try:
            pid = json.loads((home / "gateway.pid").read_text("utf-8", "replace")).get("pid")
        except (OSError, ValueError):
            return False
        return _pid_alive(pid)
    if str(state.get("gateway_state") or "").lower() != "running":
        return False
    updated = str(state.get("updated_at") or "")
    if updated:
        try:
            stamp = datetime.fromisoformat(updated.replace("Z", "+00:00"))
            stamp = stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)
            if (datetime.now(timezone.utc) - stamp).total_seconds() > 120:
                return False
        except ValueError:
            pass
    return _pid_alive(state.get("pid"))


def dispatcher_ok(cfg) -> bool:
    """Запущен ли диспетчер (engine_read.dispatcher_status, если он уже есть)."""
    reader = None
    try:  # чужой модуль может отсутствовать — тогда своя минимальная проверка
        from . import engine_read as reader  # type: ignore
    except Exception:
        try:
            import engine_read as reader  # type: ignore
        except Exception:
            reader = None
    if reader is not None and hasattr(reader, "dispatcher_status"):
        try:
            status = reader.dispatcher_status(cfg) or {}
            state = status.get("state") or ("running" if status.get("ok") else "")
            return state == "running" and not status.get("warning")
        except Exception:
            pass
    return _gateway_alive(cfg)


def _dispatcher_warning(cfg) -> dict | None:
    if dispatcher_ok(cfg):
        return None
    return {"code": "dispatcher_down",
            "message": "Задача создана, но диспетчер не запущен — работа не начнётся сама."}


# ---------------------------------------------------------------- профили

def _unquote(value: str) -> str:
    value = (value or "").strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1]
    return value


def _yaml_scalar(text: str, section: str | None, key: str) -> str:
    """Достать `key: value` из секции (2 уровня, как model.default) без PyYAML."""
    in_section = section is None
    for raw in (text or "").splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        line = raw.strip()
        if indent == 0:
            in_section = (section is None) or (line == f"{section}:")
            if section is None and line.startswith(f"{key}:"):
                return _unquote(line.split(":", 1)[1])
            continue
        if in_section and indent == 2 and line.startswith(f"{key}:"):
            return _unquote(line.split(":", 1)[1])
        if in_section and indent == 2 and not line.startswith(f"{key}:"):
            continue
    return ""


def list_profiles(cfg) -> list[dict]:
    """Ростер профилей из файлов (без subprocess): name/description/model/provider/is_default."""
    root = Path(cfg.hermes_home)
    dirs = [root]
    profiles_dir = root / "profiles"
    if profiles_dir.is_dir():
        dirs += sorted(d for d in profiles_dir.iterdir() if d.is_dir())
    out: list[dict] = []
    for folder in dirs:
        config_file = folder / "config.yaml"
        if not config_file.exists():
            continue
        name = "default" if folder == root else folder.name
        try:
            text = config_file.read_text("utf-8", "replace")
        except OSError:
            continue
        description = ""
        profile_yaml = folder / "profile.yaml"
        if profile_yaml.exists():
            try:
                description = _yaml_scalar(profile_yaml.read_text("utf-8", "replace"), None, "description")
            except OSError:
                description = ""
        out.append({
            "name": name,
            "description": description,
            "model": _yaml_scalar(text, "model", "default"),
            "provider": _yaml_scalar(text, "model", "provider"),
            "is_default": folder == root,
        })
    out.sort(key=lambda item: (not item["is_default"], item["name"].lower()))
    return out


# ---------------------------------------------------------------- доска и запрос

def ensure_board(cfg, slug: str) -> bool:
    """True, если БД доски существует. Доски не создаём (это делает пользователь/CLI)."""
    if not slug:
        return False
    try:
        return _db_path(cfg, slug).exists()
    except (OSError, ValueError):
        return False


def with_context_pack(cfg, room: dict, body: str) -> str:
    """Тело карточки запроса с блоком «КОНТЕКСТ КОМНАТЫ» (WAVE 8, Блок D).

    Блок собирает `server/context_pack.py`: комната и её описание, выжимка
    проекта, файлы контекста, похожие прошлые запросы, правило «Obsidian —
    источник правды» и правило папки проекта. Вставка идёт после текста Михаила
    и до правил контракта, в интерфейс не попадает (`contract.visible_text`).
    Любая ошибка сборки не должна мешать создать запрос — тогда тело как есть.
    """
    try:
        try:
            from . import context_pack
        except ImportError:  # pragma: no cover - плоский импорт (python server/app.py)
            import context_pack  # type: ignore
        text = ""
        try:
            try:
                from . import contract as contract_mod
            except ImportError:  # pragma: no cover
                import contract as contract_mod  # type: ignore
            text = contract_mod.visible_text(body)
        except Exception:  # noqa: BLE001 - без текста блок всё равно полезен
            text = ""
        block = context_pack.build_context_block(cfg, room or {}, text)
        return context_pack.insert_into_body(body, block)
    except Exception:  # noqa: BLE001 - блок контекста не должен ломать создание запроса
        return body


def brief_body(cfg, room: dict, body: str) -> str:
    """Тело в режиме БРИФА (A5): инструкции собирает `contract.build_brief_body` (лениво).

    Модуль контракта пишет сосед (PLAN-CONTRACT); нет функции или она упала —
    тело остаётся как есть, запрос всё равно создаётся.
    """
    try:
        try:
            from . import contract as contract_mod
        except ImportError:  # pragma: no cover - плоский импорт
            import contract as contract_mod  # type: ignore
        build = getattr(contract_mod, "build_brief_body", None)
        if callable(build):
            return build(cfg, room, body)
    except Exception:  # noqa: BLE001 - бриф-режим не должен ломать создание запроса
        pass
    return body


def _model_guard():
    """Модуль контроля моделей (ленивый импорт — циклов между модулями нет)."""
    try:
        from . import model_guard as mod
    except ImportError:                      # pragma: no cover - плоский импорт
        import model_guard as mod            # type: ignore
    return mod


def _model_args(cfg, room: dict, profile: str) -> tuple[list, dict]:
    """`--model/--provider` для новой карточки: ТОЛЬКО выбор комнаты (W23 §2.1–2.2).

    Модель профиля в карточку НЕ переносится: она и так действует (движок читает
    `config.yaml` агента), а «пин» навсегда перекрыл бы будущую смену настроек и уводил
    работу на чужую модель. Именно так карточка `team-local` ушла на `claude-sonnet-5-5` за
    $2,45: приложение записало в корень модель руководителя.

    Единственное место сборки флагов модели для `create`: другое создание карточек должно
    идти сюда же (`create_request`, `create_child_card`, направления карты проекта).
    """
    name = str(profile or "").strip()
    if not name:
        return [], {}
    try:
        settings = _model_guard().override_for_card(room, name)
    except Exception as exc:  # noqa: BLE001 - выбор модели не должен мешать создать карточку
        # W34-F1: НЕ молчим. Раньше здесь возвращалось `[], {}`, карточка создавалась
        # без модели, и никто не знал почему. Теперь — явная запись в журнал комнаты
        # и признак `error` для ответа человеку; preflight всё равно попробует
        # поставить модель до запуска, а если её нет — удержит карточку.
        text = ("Не удалось определить модель комнаты для «%s»: %s. Карточка создана "
                "без переопределения — проверьте выбор модели." % (name, str(exc)[:160]))
        try:
            _model_guard().record(cfg, str((room or {}).get("id") or ""), "model_missing",
                                  profile=name, text=text)
        except Exception:                    # noqa: BLE001 - запись вторична
            pass
        return [], {"error": str(exc)[:200], "model_missing": True, "profile": name}
    if not settings.get("model"):
        # Комната модель не выбрала: это нормально, если у профиля есть своя модель.
        # Если нет ни там, ни там — создание без модели не должно быть тихим.
        try:
            try:
                from . import agent_models as models_mod
            except ImportError:              # pragma: no cover - плоский импорт
                import agent_models as models_mod  # type: ignore
            info = models_mod.default_info(cfg, name) or {}
        except Exception:                    # noqa: BLE001 - конфиг не читается
            info = {}
        if not info.get("model"):
            text = ("Модель для «%s» не определена: в комнате не выбрана, в профиле "
                    "тоже нет. Карточка создана без модели — запуск будет остановлен "
                    "до выяснения." % name)
            try:
                _model_guard().record(cfg, str((room or {}).get("id") or ""), "model_missing",
                                      profile=name, text=text)
            except Exception:                # noqa: BLE001
                pass
            return [], {"model_missing": True, "profile": name, "error": "модель не определена"}
    args: list = []
    if settings.get("model"):
        args.append(opt("model", settings["model"]))
        if settings.get("provider"):
            args.append(opt("provider", settings["provider"]))
    return args, settings


def _routine_args(cfg, room: dict, profile: str) -> tuple[list, dict]:
    """`--model/--provider` для РУТИННОЙ карточки (свод, «Уточнение») — W29-Q9.

    По умолчанию рутина идёт на модели руководителя (тот же путь, что у остальных
    карточек). Если комната выбрала «модель для рутинного сведения»
    (``room["routine_model"]``), карточка создаётся сразу с ней — через общий
    механизм модели карточки, без правок профилей Hermes.
    """
    try:
        try:
            from . import agent_models as models_mod
        except ImportError:  # pragma: no cover - плоский импорт
            import agent_models as models_mod  # type: ignore
        spec = models_mod.routine_model(room)
    except Exception:  # noqa: BLE001 - выбор модели не должен мешать создать карточку
        return _model_args(cfg, room, profile)
    if not (spec.get("provider") and spec.get("model")):
        return _model_args(cfg, room, profile)
    args: list = [opt("model", spec["model"])]
    if spec.get("provider"):
        args.append(opt("provider", spec["provider"]))
    settings = dict(spec)
    settings.update({"source": "routine", "profile": str(profile or "")})
    return args, settings


def _push_reasoning(cfg, board: str, card_id: str, reasoning: str) -> list:
    """Уровень мышления карточки через мост (в CLI `create` такого флага нет)."""
    if not reasoning:
        return []
    try:
        try:
            from . import agent_models as models_mod
        except ImportError:  # pragma: no cover
            import agent_models as models_mod  # type: ignore
        _done, failed = models_mod.push_effort(cfg, board, [card_id], reasoning)
        return failed or []
    except Exception as exc:  # noqa: BLE001 - карточка уже есть, уровень вторичен
        return [{"id": card_id, "reason": str(exc)[:160]}]


def _caps():
    """Модуль возможностей участников (W36-P2 K3) — ленивый импорт."""
    try:
        from . import team_capabilities as mod
    except ImportError:                      # pragma: no cover - плоский импорт
        import team_capabilities as mod      # type: ignore
    return mod


def _executor_health():
    """Модуль «исполнитель не запускается» (1.15.3) — ленивый импорт."""
    try:
        from . import executor_health as mod
    except ImportError:                      # pragma: no cover - плоский импорт
        import executor_health as mod        # type: ignore
    return mod


def _with_subagents_line(cfg, profile: str, body: str) -> str:
    """Строка про субагентов — ТОЛЬКО профилям с включённым delegation (K3).

    Источник — ``config.yaml`` профиля (``team_capabilities``). У выключенных
    тело остаётся байт-в-байт прежним: ни строки, ни упоминания.
    """
    try:
        return _caps().add_line(cfg, profile, body)
    except Exception:                        # noqa: BLE001 - строка вторична
        return body


def create_request(cfg, room: dict, slug: str, title: str, body: str, *,
                   brief: bool = False, idem_key: str | None = None,
                   model_profile: str | None = None,
                   leader_ready: bool = True) -> dict:
    """Создать корневую карточку запроса (triage) с телом и вернуть {root_id, warning}.

    ``brief=True`` — тело в режиме брифа проекта (WAVE 9, A5); ``idem_key`` — свой ключ
    идемпотентности (у направлений карты ``plan:<room>:<stream_id>``). ``model_profile``
    принимается для совместимости с направлениями карты проекта, но переопределение
    модели в корень больше НЕ пишется (W23 §2.2): карточка создаётся в `triage`, где
    исполнителя ещё нет, а «модель руководителя» в корне и была причиной работы на
    чужой модели. Модель профиля исполнителя движок берёт сам.

    ``leader_ready=True`` (W32-A2, Д34, значение по умолчанию) — корень комнаты идёт сразу
    руководителю (`--assignee`, без `--triage`), иначе его разбирает авто-декомпозер Hermes
    и плодит ветки без «да». ``leader_ready=False`` — осознанно оставить разбор (нет
    руководителя или вызывающий код сам разложил работу).
    """
    if not isinstance(room, dict):
        raise EngineWriteError("bad_request", "Не передана комната задачи.")
    board = (room.get("board") or "").strip()
    if not board:
        raise EngineWriteError("bad_request", "У комнаты не указана доска канбана.")
    if not (slug or "").strip():
        raise EngineWriteError("bad_request", "Не указан слаг задачи.")
    tenant = (room.get("tenant") or f"{TENANT_PREFIX}{room.get('id') or ''}").strip()
    body = body if isinstance(body, str) else str(body or "")
    title = _title(title, body)
    if "\x00" in title or "\x00" in body:
        # D12: NUL доходит до subprocess как ValueError — отказываем до записи
        raise EngineWriteError("bad_request", "В заголовке или теле карточки есть NUL-байт.",
                               detail={"field": "title" if "\x00" in title else "body"})
    body = with_context_pack(cfg, room, brief_body(cfg, room, body) if brief else body)   # WAVE 8/9
    # W32-A2 (Д34): корень, который ставит человек, идёт СРАЗУ руководителю — без `triage`,
    # иначе его разбирает авто-декомпозер Hermes и создаёт ветки без «да». Правило «ветки
    # только предложением» сказано в теле: своего поля у доски нет.
    lead = str((room.get("orchestrator") or "")).strip() if leader_ready else ""
    if lead:
        body = body.rstrip() + "\n\n" + ROOT_LEADER_RULES
        # W36-P2 (K3): строка про субагентов — только если профиль её разрешает.
        body = _with_subagents_line(cfg, lead, body)
    # W13-A: руководитель создаёт карточки детей сам — в теле должно быть прямо сказано,
    # какая модель/провайдер выбраны для каждого исполнителя (иначе движок берёт модель
    # профиля: именно так работа уходила на `glm-5.3-flash` вместо выбранной в комнате).
    body = _with_models_block(cfg, room, body)
    # W32-A2 (Д34): `--assignee` руководителя вместо `--triage`. W23 §2.2: модель
    # руководителя пишем в create так же, как `create_child_card` — иначе до установки
    # SQL-триггера карточка стартует на модели профиля (W32-критик P1-2).
    assignee = ""
    model_args: list = []
    settings: dict = {}
    if lead:
        try:
            assignee = assert_profile(cfg, lead, allow_unassign=False, field="assignee")
        except Exception:                # noqa: BLE001 — нет такого профиля: прежний путь
            assignee = ""
    if assignee:
        model_args, settings = _model_args(cfg, room, assignee)
    path = _write_body(cfg, body, slug)
    try:
        args = ["create", title, opt("assignee", assignee) if assignee else "--triage",
                opt("tenant", tenant), opt("created-by", CREATED_BY),
                *model_args,
                opt("idempotency-key", str(idem_key or slug)), opt("body-file", path), "--json"]
        data, _ms = _run_json(cfg, board, args)
    finally:
        try:
            path.unlink()
        except Exception:  # noqa: BLE001 - уборка временного тела не должна ронять запись
            pass
    root_id = str((data or {}).get("id") or "")
    if not root_id:
        raise EngineWriteError("engine_error", "Канбан не вернул id созданной карточки.",
                               json.dumps(data, ensure_ascii=False)[:600])
    warning = _dispatcher_warning(cfg)
    if settings.get("model_missing"):
        warning = {"code": "model_missing",
                   "message": str(settings.get("error") or
                                  "Модель не определена: карточка создана без модели, "
                                  "запуск будет остановлен до выяснения.")}
    # Уровень мышления: в CLI `create` флага нет — ставим штатной функцией движка через мост.
    if settings.get("reasoning"):
        try:
            try:
                from . import agent_models as models_mod
            except ImportError:  # pragma: no cover
                import agent_models as models_mod  # type: ignore
            _done, failed = models_mod.push_effort(cfg, board, [root_id], settings["reasoning"])
        except Exception as exc:  # noqa: BLE001 - карточка уже есть, уровень мышления вторичен
            failed = [{"id": root_id, "reason": str(exc)[:160]}]
        if failed and warning is None:
            warning = {"code": "reasoning_not_set",
                       "message": "Задача создана, но уровень мышления не применился. "
                                  "Проверьте выбор модели в комнате."}
    return {"root_id": root_id, "warning": warning}


def create_handover_request(cfg, room: dict, slug: str, title: str, body: str, *,
                            idem_key: str | None = None) -> dict:
    """Создать карточку ПЕРЕДАЧИ пакета сразу в `blocked` — работа не идёт.

    Отличие от ``create_request``: по Д34 корень комнаты идёт сразу руководителю, а
    передача пакета (W32-B2, Д40) работу НЕ запускает. Карточка создаётся СРАЗУ в
    непрерываемом состоянии ``blocked`` (``--initial-status blocked``): в ``triage``
    её разобрал бы авто-декомпозер, а ``block`` умеет парковать только
    ``running``/``ready``. Пока человек в комнате не нажмёт «Продолжить», диспетчер
    и декомпозер карточку не видят.

    Возвращает ``{root_id, parked, warning}``; ``parked=False`` — отказ передачи
    (исключение), а не «предупреждение»: молча оставлять карточку в ``triage`` нельзя.
    """
    if not isinstance(room, dict):
        raise EngineWriteError("bad_request", "Не передана комната задачи.")
    board = (room.get("board") or "").strip()
    if not board:
        raise EngineWriteError("bad_request", "У комнаты не указана доска канбана.")
    if not (slug or "").strip():
        raise EngineWriteError("bad_request", "Не указан слаг задачи.")
    tenant = (room.get("tenant") or f"{TENANT_PREFIX}{room.get('id') or ''}").strip()
    body = body if isinstance(body, str) else str(body or "")
    title = _title(title, body)
    if "\x00" in title or "\x00" in body:
        raise EngineWriteError("bad_request", "В заголовке или теле карточки есть NUL-байт.",
                               detail={"field": "title" if "\x00" in title else "body"})
    body = with_context_pack(cfg, room, body)                       # WAVE 8: контекст комнаты
    body = _with_models_block(cfg, room, body)
    path = _write_body(cfg, body, slug)
    try:
        args = ["create", title, "--initial-status", "blocked",
                opt("tenant", tenant), opt("created-by", CREATED_BY),
                opt("idempotency-key", str(idem_key or slug)), opt("body-file", path), "--json"]
        data, _ms = _run_json(cfg, board, args)
    finally:
        try:
            path.unlink()
        except Exception:  # noqa: BLE001 - уборка временного тела не должна ронять запись
            pass
    root_id = str((data or {}).get("id") or "")
    if not root_id:
        raise EngineWriteError("engine_error", "Канбан не вернул id созданной карточки.",
                               json.dumps(data, ensure_ascii=False)[:600])
    parked = str((data or {}).get("status") or "") == "blocked"
    warning = None
    if not parked:
        # Движок не принял initial-status: пробуем штатную парковку, но только
        # ready/running; иначе передача не состоялась — карточку оставлять нельзя.
        try:
            card_block(cfg, board, root_id,
                       reason="Передача пакета: работа не запущена — решает человек",
                       kind="needs_input")
            parked = True
        except Exception as exc:  # noqa: BLE001 - причина нужна человеку
            raise EngineWriteError(
                "engine_error",
                "Передача не удалась: карточка не встала в «ждёт решения» (%s)."
                % str(exc)[:160],
                detail={"root_id": root_id, "reason": "park_failed"}) from exc
    return {"root_id": root_id, "parked": parked, "warning": warning}


def create_subtask_request(cfg, room: dict, slug: str, title: str, body: str,
                           assignee: str = "", *, idem_key: str | None = None) -> dict:
    """Создать задачу-КОРЕНЬ подзадачи проекта (W30 §2) и вернуть ``{root_id, warning}``.

    Отличие от `create_child_card`: у подзадачи НЕТ `--parent`. Родительская связь
    доски слила бы её с деревом главной задачи (её работа попала бы в свод родителя
    как «шаг», а не как отдельная задача); связь «проект» хранит приложение
    (`data/state/<room>/projects.json`, `server/projects.py`).

    Отличие от `create_request`: подзадача сразу идёт исполнителю ветки (`--assignee`,
    без `--triage`) — иначе корень попал бы на разбор руководителю, и ветка осталась
    бы без того, кто её делает. Пустой `assignee` — корень в `triage` (руководитель
    разложит сам); это допустимый, но явный выбор человека.

    Модель/провайдер исполнителя — тем же путём, что у остальных карточек комнаты
    (`_model_args`), уровень мышления — мостом сразу после создания.
    """
    if not isinstance(room, dict):
        raise EngineWriteError("bad_request", "Не передана комната подзадачи.")
    board = (room.get("board") or "").strip()
    if not board:
        raise EngineWriteError("bad_request", "У комнаты не указана доска канбана.")
    if not (slug or "").strip():
        raise EngineWriteError("bad_request", "Не указан слаг подзадачи.")
    tenant = (room.get("tenant") or f"{TENANT_PREFIX}{room.get('id') or ''}").strip()
    body = body if isinstance(body, str) else str(body or "")
    title = _title(title, body)
    if "\x00" in title or "\x00" in body:
        raise EngineWriteError("bad_request", "В заголовке или теле подзадачи есть NUL-байт.",
                               detail={"field": "title" if "\x00" in title else "body"})
    assignee = (assignee or "").strip()
    if assignee:
        assignee = assert_profile(cfg, assignee, allow_unassign=False, field="assignee")
    body = with_context_pack(cfg, room, body)
    body = _with_subagents_line(cfg, assignee, body)          # W36-P2 (K3)
    body = _with_models_block(cfg, room, body)
    model_args, settings = _model_args(cfg, room, assignee) if assignee else ([], {})
    key = str(idem_key or ("r-sub-%s" % hashlib.sha1(body.encode("utf-8")).hexdigest()[:10]))
    path = _write_body(cfg, body, slug)
    try:
        # Один список argv (как у create_child_card): модель/провайдер исполнителя
        # едут в `create` сразу, а не дописываются вторым `+=` — иначе проверка
        # «каждый путь создания передаёт модель» (tests/test_card_creation_paths.py)
        # видит список без маркера модели и справедливо краснеет.
        args = ["create", title, *([opt("assignee", assignee)] if assignee else []),
                opt("tenant", tenant), opt("created-by", CREATED_BY), *model_args,
                opt("idempotency-key", key), opt("body-file", path), "--json"]
        data, _ms = _run_json(cfg, board, args)
    finally:
        try:
            path.unlink()
        except Exception:  # noqa: BLE001 - уборка временного тела не должна ронять запись
            pass
    root_id = str((data or {}).get("id") or "")
    if not root_id:
        raise EngineWriteError("engine_error", "Канбан не вернул id созданной подзадачи.",
                               json.dumps(data, ensure_ascii=False)[:600])
    warning = _dispatcher_warning(cfg)
    if settings.get("model_missing"):
        warning = {"code": "model_missing",
                   "message": str(settings.get("error") or
                                  "Модель не определена: подзадача создана без модели, "
                                  "запуск будет остановлен до выяснения.")}
    if settings.get("reasoning"):
        failed = _push_reasoning(cfg, board, root_id, str(settings["reasoning"]))
        if failed and warning is None:
            warning = {"code": "reasoning_not_set",
                       "message": "Подзадача создана, но уровень мышления не применился."}
    return {"root_id": root_id, "warning": warning}


def _with_models_block(cfg, room: dict, body: str) -> str:
    """Дописать в тело запроса блок «МОДЕЛИ ИСПОЛНИТЕЛЕЙ» (W13-A).

    Блок собирает `agent_models.models_block` (мой пакет) и ставится В КОНЕЦ тела — после
    контракта, поэтому в интерфейсе он не виден (`contract.visible_text` режет по первому
    служебному маркеру), а агенту виден полностью. Ошибка сборки тело не ломает.
    """
    try:
        try:
            from . import agent_models as models_mod
        except ImportError:  # pragma: no cover - «плоский» импорт
            import agent_models as models_mod  # type: ignore
        block = models_mod.models_block(cfg, room)
    except Exception:  # noqa: BLE001 - блок не должен мешать создать запрос
        return body
    if not block:
        return body
    text = (body or "").rstrip()
    if "МОДЕЛИ ИСПОЛНИТЕЛЕЙ" in text:
        return body                     # повторная сборка — второй раз не пишем
    return (text + "\n\n" + block).strip() + "\n"


def create_child_card(cfg, room: dict, board: str, parent_id: str, assignee: str,
                      title: str, body: str, kind: str, idem_key: str | None = None,
                      routine: bool = False, proposal: bool = False) -> str:
    """Создать карточку-ребёнка (критик/доработка/подзадача) и вернуть её id.

    Модель/провайдер участника передаются сразу в `create` (W13-A): раньше карточка
    создавалась без них и стартовала на модели профиля, если сторож не успевал
    проставить переопределение до допуска запуска. Уровень мышления ставится мостом
    сразу после создания — в CLI `create` для него флага нет.

    ``routine=True`` — рутинная карточка (автообновление свода): модель комнаты для
    рутинного сведения, если выбрана, иначе модель исполнителя (W29-Q9).

    ``proposal=True`` (W32-A2, Д34) — карточка создана НЕ человеком и не после «да»:
    тело помечается :data:`PROPOSAL_MARK`, чтобы руководитель и проверка видели, что
    это предложение ветки, а не начатая работа.
    """
    if not (assignee or "").strip():
        raise EngineWriteError("bad_request", "Не указан исполнитель новой карточки.")
    if not (parent_id or "").strip():
        raise EngineWriteError("bad_request", "Не указана родительская карточка.")
    assignee = assert_profile(cfg, assignee, allow_unassign=False, field="assignee")
    parent_id = assert_task_id(parent_id, "parent_id")
    tenant = (room.get("tenant") or f"{TENANT_PREFIX}{room.get('id') or ''}").strip()
    body = body if isinstance(body, str) else str(body or "")
    if proposal:
        body = mark_proposal(body, "ветка предложена, а не создана человеком")
    body = _with_subagents_line(cfg, assignee, body)          # W36-P2 (K3)
    key = idem_key or f"tr-{kind}-{parent_id}-{hashlib.sha1(body.encode('utf-8')).hexdigest()[:10]}"
    model_args, settings = (_routine_args(cfg, room, assignee) if routine
                            else _model_args(cfg, room, assignee))
    path = _write_body(cfg, body, f"{kind}-{parent_id}")
    try:
        args = ["create", _title(title, body), opt("assignee", assignee), opt("parent", parent_id),
                opt("tenant", tenant), opt("created-by", CREATED_BY), *model_args,
                opt("idempotency-key", key), opt("body-file", path), "--json"]
        data, _ms = _run_json(cfg, board, args)
    finally:
        try:
            path.unlink()
        except Exception:  # noqa: BLE001 - уборка временного тела не должна ронять запись
            pass
    card_id = str((data or {}).get("id") or "")
    if not card_id:
        raise EngineWriteError("engine_error", "Канбан не вернул id созданной карточки.",
                               json.dumps(data, ensure_ascii=False)[:600])
    _push_reasoning(cfg, board, card_id, str((settings or {}).get("reasoning") or ""))
    return card_id


# ---------------------------------------------------------------- карточка: остановить/продолжить
#
# Три действия человека над ОДНОЙ карточкой (W23 §2.8): остановить работу (без потери
# рабочей папки и прогресса), продолжить, сменить модель и продолжить. Тонкие обёртки над
# CLI: своего SQL нет, все проверки значений — до сборки argv.
#
# Что именно останавливает работающий воркер (проверено по `hermes_cli/kanban_db.py`):
# `reclaim_task` — единственный глагол, который завершает процесс воркера
# (`_terminate_reclaimed_worker`), снимает claim и возвращает карточку в очередь
# (`_retry_status_for_run`), сбрасывая счётчик неудач. `block_task` только парковывает
# карточку (status blocked, claim_lock/worker_pid в NULL) и процесс не убивает, поэтому
# остановка = `reclaim`, а `block` — чтобы диспетчер не подхватил её снова.

def card_reclaim(cfg, board: str, task_id: str, *, reason: str = "") -> dict:
    """Снять работу с карточки (`reclaim <id> --reason …`): воркер завершается, папка цела."""
    task_id = assert_task_id(task_id, "task_id")
    text = _reason(reason or "остановлено пользователем")
    _out, ms = _run(cfg, board, ["reclaim", task_id, opt("reason", text)])
    return {"ok": True, "detail": f"Работа с карточки {task_id} снята.", "cmd_ms": ms,
            "task_id": task_id}


def resume_card(cfg, board: str, task_id: str, *, reason: str = "") -> dict:
    """Снять паузу штатным механизмом W23 (`kanban_atomic.resume`) — «Продолжить» (Д32).

    Один путь для корня, который руководитель сам загнал в `blocked`, и для карточки,
    которую Hermes увёл в `triage` по `block_loop_detected`: своего SQL нет, запуском
    занимается движок. Возвращает ``{ok, status, steps}`` — ошибки движка летят наверх.
    """
    task_id = assert_task_id(task_id, "task_id")
    try:
        try:
            from . import kanban_atomic as atomic
        except ImportError:              # pragma: no cover - плоский импорт
            import kanban_atomic as atomic  # type: ignore
        res = atomic.resume(cfg, board, task_id,
                            reason=_reason(reason or "продолжаем после остановки")) or {}
    except EngineWriteError:
        raise
    return {"ok": bool((res or {}).get("ok", True)), "task_id": task_id,
            "status": str((res or {}).get("status") or ""),
            "steps": [str(step) for step in ((res or {}).get("steps") or [])]}


def card_block(cfg, board: str, task_id: str, *, reason: str = "",
               kind: str = "needs_input") -> dict:
    """Поставить карточку на паузу (`block <id> <причина> --kind needs_input`).

    Причина у `block` — ПОЗИЦИОННЫЙ аргумент (`reason` с `nargs="*"` в CLI Hermes), а не
    флаг `--reason`. Раньше мы передавали `--reason=<текст>`, CLI писал этот токен в доску
    как саму причину, и человек видел в паузе «--reason=модель не подтверждена…». Поэтому
    причина идёт после `--` (значение с ведущим дефисом не станет флагом).
    """
    task_id = assert_task_id(task_id, "task_id")
    text = _reason(reason or "остановлено пользователем")
    args = ["block", task_id]
    if kind:
        args.append(opt("kind", str(kind)))
    if text:
        args += positional(text)
    _out, ms = _run(cfg, board, args)
    return {"ok": True, "detail": f"Карточка {task_id} остановлена.", "cmd_ms": ms,
            "task_id": task_id}


def card_unblock(cfg, board: str, task_id: str, *, reason: str = "") -> dict:
    """Снять паузу (`unblock <id> --reason …`): карточка возвращается в очередь."""
    task_id = assert_task_id(task_id, "task_id")
    text = _reason(reason or "продолжаем")
    _out, ms = _run(cfg, board, ["unblock", task_id, opt("reason", text)])
    return {"ok": True, "detail": f"Карточка {task_id} продолжена.", "cmd_ms": ms,
            "task_id": task_id}


def card_promote(cfg, board: str, task_id: str) -> dict:
    """Подтолкнуть карточку из `todo` в `ready` (`promote`)."""
    task_id = assert_task_id(task_id, "task_id")
    _out, ms = _run(cfg, board, ["promote", task_id])
    return {"ok": True, "detail": f"Карточка {task_id} в очереди.", "cmd_ms": ms,
            "task_id": task_id}


def card_set_model(cfg, board: str, task_id: str, *, model=None, provider=None) -> dict:
    """Сменить модель карточки (`set-model <id> <model|none> [--provider P]`).

    `model=None` снимает переопределение: воркер пойдёт на модели профиля (ровно то, что
    пользователь сделал руками 17.11: `set-model … none` + `reclaim`).
    """
    task_id = assert_task_id(task_id, "task_id")
    name = "" if model is None else str(model).strip()
    if name.startswith("-") or "\x00" in name or len(name) > 200:
        raise EngineWriteError("bad_request", "Некорректное имя модели.",
                               detail={"field": "model", "value": name[:80]})
    args = ["set-model", task_id, name or "none"]
    if provider and name:
        args.append(opt("provider", str(provider).strip()))
    _out, ms = _run(cfg, board, args)
    return {"ok": True, "detail": (f"Модель карточки {task_id}: {name or 'модель профиля'}."),
            "cmd_ms": ms, "task_id": task_id, "model": name, "provider": provider or ""}


def _reason(text) -> str:
    """Причина действия для CLI: одна строка, без NUL, до 200 знаков.

    Ведущие дефисы снимаем: `block`/`promote` принимают причину ПОЗИЦИОННО, и текст,
    начинающийся с «-», CLI принял бы за флаг (так в доску когда-то попал токен
    «--reason=…»).
    """
    clean = " ".join(str(text or "").split())
    if "\x00" in clean:
        raise EngineWriteError("bad_request", "В причине есть NUL-байт.", detail={"field": "reason"})
    return clean.lstrip("-").strip()[:200]


# ---------------------------------------------------------------- атомарные остановка/продолжение
#
# ОКНО ГОНКИ (W23-AT1). `reclaim` убивает воркер и возвращает карточку в очередь, `block`
# удерживает, но воркер НЕ убивает. Двумя вызовами CLI (~1–2 с каждый) диспетчер успевает
# взять карточку из `ready` между ними — и человек получает «остановлено» над живым воркером.
# Поэтому обе штатные функции вызываются подряд ОДНИМ процессом интерпретатора Hermes
# (`server/kanban_atomic.py`: `reclaim_task` + `block_task` через десятки миллисекунд, без
# промежуточного `ready`), результат проверяется по доске (статус + жив ли pid воркера), при
# неудаче действие повторяется до 3 раз. Если интерпретатора Hermes нет (чистая машина) или
# идёт песочница/демо — прежний путь «CLI + проверка + повтор»: он медленнее, но результат
# тот же, и тесты продолжают видеть те же команды.

ATOMIC_ATTEMPTS = 3
ATOMIC_TIMEOUT = 45
#: «Модель не задана — не трогать» (отличать от «снять переопределение» = ``None``).
KEEP_MODEL = object()


def _card_worker(cfg, board: str, task_id: str) -> dict:
    """Статус карточки и её воркер (`worker_pid`/`claim_lock`) — только чтение, mode=ro."""
    if not task_id:
        return {}
    db = _db_path(cfg, board)
    if not db.exists():
        return {}
    try:
        con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=3)
    except sqlite3.Error:
        return {}
    try:
        con.row_factory = sqlite3.Row
        row = con.execute("SELECT id,status,claim_lock,worker_pid,worker_started_at,"
                          "model_override,provider_override,block_kind FROM tasks WHERE id=?",
                          (str(task_id),)).fetchone()
        return dict(row) if row else {}
    except sqlite3.Error:
        return {}
    finally:
        con.close()


def _atomic():
    """Модуль атомарных действий (ленивый импорт: циклов между модулями нет)."""
    try:
        from . import kanban_atomic as mod
    except ImportError:                      # pragma: no cover - плоский импорт
        import kanban_atomic as mod          # type: ignore
    return mod


def atomic_enabled(cfg) -> bool:
    """Идти ли одним процессом Hermes.

    Выключатели: ``TEAMROOM_KANBAN_ATOMIC=0/1`` (1 — включить и в песочнице), демо/мок.
    В песочнице (`TEAMROOM_HERMES_HOME`) по умолчанию остаётся прежний путь CLI: тесты видят
    те же команды и тот же шим, а не живые функции Hermes по поддельной доске.
    """
    flag = str(os.environ.get("TEAMROOM_KANBAN_ATOMIC") or "").strip().lower()
    if flag in ("0", "off", "no", "false"):
        return False
    if flag in ("1", "on", "yes", "true"):
        return True
    if getattr(cfg, "mock", False) or getattr(cfg, "demo", False):
        return False
    return not bool(getattr(cfg, "sandbox", False))


def _atomic_call(cfg, op: str, board: str, task_id: str, **kw):
    """Атомарное действие одним процессом Hermes; ``None`` — путь недоступен (идём CLI)."""
    if not atomic_enabled(cfg):
        return None
    try:
        mod = _atomic()
        if not mod.available(cfg):
            return None
    except Exception:                        # noqa: BLE001 - модуль/интерпретатор недоступен
        return None
    started = time.perf_counter()
    try:
        res = getattr(mod, op)(cfg, board, task_id, timeout=ATOMIC_TIMEOUT, **kw)
    except Exception as exc:                 # noqa: BLE001
        ms = int((time.perf_counter() - started) * 1000)
        code = str(getattr(exc, "code", "") or "")
        message = str(getattr(exc, "message", "") or exc)
        _log(cfg, ["kanban", board or "", "atomic", op, task_id], ms, 1,
             "%s: %s" % (code or "failed", message))
        if code in ("no_hermes", "failed", "unavailable", "timeout", ""):
            return None                      # инфраструктура: пробуем старый путь
        if code == "not_found":
            raise EngineWriteError("not_found", "Карточка не найдена в доске канбана.",
                                   message)
        if code == "conflict":
            raise EngineWriteError("conflict", message or "Действие невозможно в текущем "
                                                          "состоянии карточки.", message)
        raise EngineWriteError("bad_request", message or "Некорректные параметры действия.")
    ms = int((time.perf_counter() - started) * 1000)
    _log(cfg, ["kanban", board or "", "atomic", op, task_id], ms,
         0 if res.get("ok") else 1, "" if res.get("ok") else "not_held")
    res["cmd_ms"] = int(res.get("ms") or ms)
    return res


def _cli_run(cfg, board: str, args: list, steps: list) -> int:
    """Один глагол CLI для запасного пути: мс; «конфликт состояния» — пропуск шага."""
    try:
        _out, ms = _run(cfg, board, args)
    except EngineWriteError as exc:
        if exc.code == "conflict":
            steps.append("skip:%s" % (args[0] if args else ""))
            return 0
        raise
    if args:
        steps.append(str(args[0]))
    return int(ms)


def _stop_cli(cfg, board: str, task_id: str, *, reason: str, kind=None) -> dict:
    """Запасной путь остановки: `reclaim` → `block` → проверка, до 3 попыток."""
    text = _reason(reason)
    info = _card_worker(cfg, board, task_id)
    if not info:
        raise EngineWriteError("not_found", "Карточка не найдена в доске канбана.")
    pid = info.get("worker_pid")
    total, steps, attempts, row = 0, [], 0, info
    for number in range(1, ATOMIC_ATTEMPTS + 1):
        attempts = number
        status = str(row.get("status") or "")
        if status in ("done", "archived"):
            raise EngineWriteError("conflict", "Карточка уже завершена — останавливать нечего.")
        if status == "running" or row.get("claim_lock"):
            total += _cli_run(cfg, board, ["reclaim", task_id, opt("reason", text)], steps)
        row = _card_worker(cfg, board, task_id) or row
        if str(row.get("status") or "") in ("running", "ready"):
            args = ["block", task_id]
            if kind:
                args.append(opt("kind", str(kind)))
            if text:
                args += positional(text)          # причина у `block` — позиционная
            total += _cli_run(cfg, board, args, steps)
        row = _card_worker(cfg, board, task_id) or row
        alive = bool(pid) and _pid_alive(pid)
        if str(row.get("status") or "") in ("blocked", "todo") and not alive:
            break
        time.sleep(0.15)
    status = str(row.get("status") or "")
    alive = bool(pid) and _pid_alive(pid)
    return {"ok": status in ("blocked", "todo") and not alive, "status": status,
            "terminated": bool(pid) and not alive, "worker_alive": alive,
            "attempts": attempts, "cmd_ms": total, "steps": steps, "path": "cli"}


def _move_cli(cfg, board: str, task_id: str, *, mode: str, model=KEEP_MODEL,
              provider: str = "", reason: str = "") -> dict:
    """Запасной путь «продолжить / сменить модель / перезапустить»: CLI + проверка + повтор."""
    text = _reason(reason or ("продолжаем" if mode == "resume" else "меняем модель и продолжаем"))
    info = _card_worker(cfg, board, task_id)
    if not info:
        raise EngineWriteError("not_found", "Карточка не найдена в доске канбана.")
    if str(info.get("status") or "") in ("done", "archived"):
        raise EngineWriteError("conflict", "Карточка уже завершена.")
    if mode == "resume" and str(info.get("status") or "") == "running":
        raise EngineWriteError("conflict", "Карточка уже работает.")
    pid = info.get("worker_pid")
    total, steps, attempts = 0, [], 0
    if model is not KEEP_MODEL:
        name = "" if model is None else str(model).strip()
        args = ["set-model", task_id, name or "none"]
        if name and provider:
            args.append(opt("provider", str(provider)))
        total += _cli_run(cfg, board, args, steps)
    row = info
    for number in range(1, ATOMIC_ATTEMPTS + 1):
        attempts = number
        status = str(row.get("status") or "")
        if status == "running":
            if mode == "resume":
                raise EngineWriteError("conflict", "Карточка уже работает.")
            total += _cli_run(cfg, board, ["reclaim", task_id, opt("reason", text)], steps)
        elif status in ("blocked", "scheduled"):
            total += _cli_run(cfg, board, ["unblock", task_id, opt("reason", text)], steps)
        row = _card_worker(cfg, board, task_id) or row
        if str(row.get("status") or "") == "todo":
            promo = ["promote", task_id]          # причина у `promote` — тоже позиционная
            promo += positional(text) if text else []
            total += _cli_run(cfg, board, promo, steps)
        row = _card_worker(cfg, board, task_id) or row
        status = str(row.get("status") or "")
        alive = bool(pid) and _pid_alive(pid)
        if status in ("ready", "todo", "review") and not alive:
            break
        time.sleep(0.15)
    status = str(row.get("status") or "")
    alive = bool(pid) and _pid_alive(pid)
    return {"ok": status in ("ready", "todo", "review") and not alive, "status": status,
            "terminated": bool(pid) and not alive, "worker_alive": alive,
            "attempts": attempts, "cmd_ms": total, "steps": steps, "path": "cli"}


def _stop_payload(task_id: str, res: dict) -> dict:
    """Итог остановки простыми словами: честно, если удержать не удалось."""
    status = str(res.get("status") or "")
    ok, alive = bool(res.get("ok")), bool(res.get("worker_alive"))
    if ok and status == "blocked":
        detail = ("Работа снята, карточка на паузе: диспетчер её не подхватит, "
                  "прогресс и рабочая папка на месте.")
    elif ok:
        detail = "Работа снята; карточка ждёт родительские карточки и сама не запустится."
    elif alive:
        detail = ("Работа снята с карточки, но процесс воркера ещё жив — повторите остановку "
                  "(или проверьте разрешения на завершение процесса).")
    elif status in ("ready", "review"):
        detail = "Работа снята, но удержать карточку не удалось — она снова в очереди."
    else:
        detail = "Работа снята, но карточка в состоянии «%s»." % status
    return {"ok": ok, "detail": detail, "status": status,
            "held": status in ("blocked", "todo"), "terminated": bool(res.get("terminated")),
            "worker_alive": alive, "attempts": int(res.get("attempts") or 0),
            "cmd_ms": int(res.get("cmd_ms") or 0), "path": str(res.get("path") or ""),
            "steps": list(res.get("steps") or []), "task_id": task_id}


def card_stop(cfg, board: str, task_id: str, *, reason: str = "", kind=None) -> dict:
    """Остановить работу: воркер завершён И карточка удержана в `blocked` (W23-AT1).

    Один процесс Hermes вместо двух вызовов CLI: окна между `reclaim` и `block`, в котором
    диспетчер поднимает карточку заново, нет. Результат проверяется по доске (статус и жив ли
    pid воркера), при неудаче — до 3 попыток. Возвращает ``{ok, status, held, terminated,
    worker_alive, attempts, cmd_ms, path, detail, task_id}``.
    """
    task_id = assert_task_id(task_id, "task_id")
    text = _reason(reason or "остановлено пользователем")
    res = _atomic_call(cfg, "stop", board, task_id, reason=text, kind=kind)
    if res is None:
        res = _stop_cli(cfg, board, task_id, reason=text, kind=kind)
    res.setdefault("path", "atomic")
    return _stop_payload(task_id, res)


def card_resume(cfg, board: str, task_id: str, *, reason: str = "", model=KEEP_MODEL,
                provider: str = "") -> dict:
    """Продолжить карточку (`unblock`/`promote`) — и, если задана, сменить модель в том же
    процессе: `set_model` → `unblock` → `promote` → `ready` (W23-AT1)."""
    task_id = assert_task_id(task_id, "task_id")
    text = _reason(reason or "продолжаем")
    extra: dict = {}
    if model is not KEEP_MODEL:
        extra = {"model": None if model is None else model, "provider": provider or ""}
    res = _atomic_call(cfg, "resume", board, task_id, reason=text, **extra)
    if res is None:
        res = _move_cli(cfg, board, task_id, mode="resume", reason=text,
                        **({"model": model, "provider": provider} if extra else {}))
    res.setdefault("path", "atomic")
    return _move_payload(task_id, res, "resumed")


def card_model_and_resume(cfg, board: str, task_id: str, *, model=None, provider: str = "",
                          reason: str = "") -> dict:
    """«Сменить модель и продолжить»: `set_model` + (`reclaim` | `unblock`) → `ready`.

    Для идущей карточки работа снимается сразу после записи модели — одним процессом, чтобы
    диспетчер не успел подхватить её со старым переопределением.
    """
    task_id = assert_task_id(task_id, "task_id")
    text = _reason(reason or "меняем модель и продолжаем")
    res = _atomic_call(cfg, "change_model_and_resume", board, task_id,
                       model=None if model is None else model, provider=provider or "",
                       reason=text)
    if res is None:
        res = _move_cli(cfg, board, task_id, mode="model", model=model, provider=provider,
                        reason=text)
    res.setdefault("path", "atomic")
    return _move_payload(task_id, res, "resumed")


def card_restart_on_model(cfg, board: str, task_id: str, *, model=KEEP_MODEL,
                          provider: str = "", reason: str = "") -> dict:
    """Перезапуск на верной модели (сторож моделей): `set_model` (если задана) + `reclaim`.

    Карточка возвращается в очередь (`ready`), а не на паузу: сторож не останавливает работу
    человека, а исправляет модель и даёт карточке продолжиться самой.
    """
    task_id = assert_task_id(task_id, "task_id")
    text = _reason(reason or "контроль моделей: неверная модель")
    extra: dict = {}
    if model is not KEEP_MODEL:
        extra = {"model": None if model is None else model, "provider": provider or ""}
    res = _atomic_call(cfg, "restart_on_model", board, task_id, reason=text, **extra)
    if res is None:
        res = _move_cli(cfg, board, task_id, mode="restart", reason=text,
                        **({"model": model, "provider": provider} if extra else {}))
    res.setdefault("path", "atomic")
    return _move_payload(task_id, res, "restarted")


def _move_payload(task_id: str, res: dict, action: str) -> dict:
    """Итог «продолжить/перезапустить»: статус, шаги, честный текст при неудаче."""
    status = str(res.get("status") or "")
    ok, alive = bool(res.get("ok")), bool(res.get("worker_alive"))
    if ok:
        detail = ("Карточка снова в очереди%s — агент вернётся к ней с того же места."
                  % ("" if status == "ready" else " (или ждёт родительские карточки)"))
    elif alive:
        detail = "Карточка возвращена в очередь, но процесс прежнего воркера ещё жив."
    else:
        detail = "Не удалось вернуть карточку в очередь — она в состоянии «%s»." % status
    return {"ok": ok, "detail": detail, "status": status, "action": action,
            "terminated": bool(res.get("terminated")), "worker_alive": alive,
            "attempts": int(res.get("attempts") or 0), "cmd_ms": int(res.get("cmd_ms") or 0),
            "path": str(res.get("path") or ""), "steps": list(res.get("steps") or []),
            "task_id": task_id}



def retarget_root(cfg, board: str, root_id: str, profile: str) -> dict:
    """Переназначить корень комнаты на директора комнаты (assign, для running — reassign)."""
    if not (profile or "").strip():
        raise EngineWriteError("bad_request", "Не указан директор комнаты.")
    root_id = assert_task_id(root_id, "root_id")
    profile = assert_profile(cfg, profile, allow_unassign=False)
    row = _task_row(cfg, board, root_id) or {}
    status = str(row.get("status") or "")
    if status in ("done", "archived"):
        return {"ok": True, "detail": "Карточка уже завершена — переназначение не требуется.",
                "cmd_ms": 0, "changed": False}
    if status == "running":
        _out, ms = _run(cfg, board, ["reassign", root_id, profile, "--reclaim",
                                     opt("reason", "директор комнаты")], timeout=DEFAULT_TIMEOUT)
    else:
        _out, ms = _run(cfg, board, ["assign", *positional(root_id, profile)])
    return {"ok": True, "detail": f"Корень {root_id} назначен на {profile}.",
            "cmd_ms": ms, "changed": True}


# ---------------------------------------------------------------- действия

def _parse_json_soft(text: str) -> dict:
    try:
        value = json.loads(text, strict=False)
        return value if isinstance(value, dict) else {"value": value}
    except (json.JSONDecodeError, ValueError):
        return {}


def _dispatch_report(cfg, board: str, res: dict) -> dict:
    """W13-F (§8): итог прохода диспетчера простыми словами — отдельный блок.

    Считает ``server/kick_report.py`` (только чтение доски). Ошибка итога не должна
    ломать сам проход: возвращается пустой словарь.
    """
    try:
        try:
            from . import kick_report as mod
        except ImportError:  # pragma: no cover - «плоский» импорт
            import kick_report as mod  # type: ignore
        return mod.report(cfg, board, res if isinstance(res, dict) else {})
    except Exception:  # noqa: BLE001 - итог необязателен
        return {}


def act(cfg, board: str, root_id: str, action: str, **kw) -> dict:
    """Действие над запросом. Возвращает {ok, detail, cmd_ms, ...} или EngineWriteError."""
    action = str(action or "").strip()
    if not board:
        raise EngineWriteError("bad_request", "Не указана доска канбана.")
    if action not in _ACTIONS:
        raise EngineWriteError("bad_request", f"Неизвестное действие: {action or '(пусто)'}.")
    started = time.perf_counter()

    def done(detail: str, ms: int, **extra) -> dict:
        payload = {"ok": True, "detail": detail, "cmd_ms": int(ms)}
        payload.update(extra)
        return payload

    if action == "dispatch":
        res = dispatch_board(cfg, board, max_cards=kw.get("max"), confirm=bool(kw.get("confirm")))
        return done(res.get("detail") or "Диспетчер: проход выполнен.", res.get("cmd_ms") or 0,
                    result=res.get("result") or {}, spawned=res.get("spawned") or 0,
                    promoted=res.get("promoted") or 0, reclaimed=res.get("reclaimed") or 0,
                    planned=res.get("planned") or [], max=res.get("max"),
                    report=_dispatch_report(cfg, board, res))

    if action == "comment":
        text = _validate_text(kw.get("text"), "текст комментария")
        task_id = assert_owned(cfg, board, root_id, kw.get("task_id") or root_id)
        author = assert_author(cfg, kw.get("author") or AUTHOR_MAXIM)
        _out, ms = _run(cfg, board, ["comment", task_id, opt("author", author), "--", text])
        return done("Комментарий добавлен.", ms, task_id=task_id)

    if action == "answer":
        text = _validate_text(kw.get("text"), "текст ответа")
        task_id = str(kw.get("task_id") or "").strip()
        question_id = str(kw.get("question_id") or "").strip()
        blocked = [tid for tid in tree_ids(cfg, board, root_id)
                   if (_task_row(cfg, board, tid) or {}).get("status") in ("blocked", "scheduled")]
        # 1.15.3: карточку, где исполнитель не запускается (и его профиль не готов),
        # ответ «Да/Сделано» не разблокирует — иначе цикл падений повторится.
        guard_skipped: dict = {}
        try:
            health = _executor_health()
            kept = []
            for tid in blocked:
                diag = health.blocked_not_ready(cfg, board, tid)
                if diag:
                    guard_skipped[tid] = diag
                else:
                    kept.append(tid)
            blocked = kept
        except Exception:                    # noqa: BLE001 - проверка вторична
            guard_skipped = {}
        if task_id:
            task_id = assert_owned(cfg, board, root_id, task_id)
        elif question_id:
            # id вопроса бывает `q_1` (не карточка) — тогда отвечаем корню и снимаем
            # блокировку со всех заблокированных карточек запроса; `t_…` — сама карточка
            task_id = (assert_owned(cfg, board, root_id, question_id)
                       if TASK_ID_RE.fullmatch(question_id) else root_id)
        task_id = task_id or root_id
        _out, ms = _run(cfg, board, ["comment", task_id, opt("author", AUTHOR_MAXIM), "--", text])
        targets = [task_id] if task_id in blocked else []
        targets += [tid for tid in blocked if tid not in targets]
        reason = "Ответ Михаила: " + " ".join(text.split())[:120]
        warning = None
        if targets:
            try:
                _out2, ms2 = _run(cfg, board, ["unblock", *targets, opt("reason", reason)])
                ms += ms2
            except EngineWriteError as exc:
                if exc.code != "conflict":
                    raise
                warning = "Карточки уже не были заблокированы — ответ сохранён комментарием."
                targets = []
        elif kw.get("task_id"):
            warning = "Карточка не была заблокирована — ответ сохранён комментарием."
        else:
            warning = "В задаче нет заблокированных карточек — ответ сохранён комментарием."
        if guard_skipped and not warning:
            first_id = next(iter(guard_skipped))
            first = guard_skipped[first_id]
            if str(kw.get("task_id") or "") == first_id:
                warning = ("Ответ сохранён комментарием, но карточка не разблокирована: "
                           + _executor_health().guard_message(first))
            else:
                warning = ("Ответ сохранён комментарием; не разблокировано карточек "
                           "(исполнитель не запускается): %d." % len(guard_skipped))
            targets = [tid for tid in targets if tid not in guard_skipped]
        return done("Ответ отправлен" + ("." if not warning else " (без разблокировки)."),
                    ms, unblocked=targets, warning=warning, task_id=task_id)

    if action == "unblock":
        text = kw.get("text")
        reason = " ".join(str(text).split())[:200] if text else "Разблокировано из комнаты команды"
        if kw.get("task_id"):
            ids = [assert_owned(cfg, board, root_id, kw["task_id"])]
        else:
            ids = [tid for tid in tree_ids(cfg, board, root_id)
                   if (_task_row(cfg, board, tid) or {}).get("status") in ("blocked", "scheduled")]
        if not ids:
            raise EngineWriteError("conflict", "Нечего разблокировать: в задаче нет заблокированных карточек.")
        # 1.15.3: «Да/Сделано» не снимает паузу у карточки, где исполнитель не
        # запускается, пока его готовность не ok (нужен явный «Повторить после
        # исправления» или «Передать другому исполнителю»).
        guarded: dict = {}
        try:
            health = _executor_health()
            for tid in ids:
                diag = health.blocked_not_ready(cfg, board, tid)
                if diag:
                    guarded[tid] = diag
        except Exception:                    # noqa: BLE001 - проверка вторична
            guarded = {}
        if guarded:
            allowed = [tid for tid in ids if tid not in guarded]
            if not allowed:
                first_id = next(iter(guarded))
                first = guarded[first_id]
                raise EngineWriteError("conflict", _executor_health().guard_message(first),
                                       detail={"reason": "executor_not_ready",
                                               "card_id": first_id,
                                               "assignee": first.get("assignee") or "",
                                               "missing": (first.get("readiness") or {}).get("missing") or []})
            ids = allowed
        _out, ms = _run(cfg, board, ["unblock", *ids, opt("reason", reason)])
        extra = {"warning": ("Не разблокировано карточек (исполнитель не запускается): %d."
                             % len(guarded)),
                 "blocked": list(guarded)} if guarded else {}
        return done(f"Разблокировано: {len(ids)}.", ms, unblocked=ids, **extra)

    if action == "reassign":
        task_id = assert_owned(cfg, board, root_id, kw.get("task_id"))
        profile = assert_profile(cfg, kw.get("profile"))
        row = _task_row(cfg, board, task_id) or {}
        status_before = str(row.get("status") or "")
        diag_before = None
        if status_before in ("blocked", "scheduled"):
            try:
                diag_before = _executor_health().diagnose_card(cfg, board, task_id)
            except Exception:                # noqa: BLE001 - диагноз вторичен
                diag_before = None
        if diag_before is not None:
            wanted = _caps().skill_readiness(cfg, profile, diag_before.get("skills") or [])
            if not wanted.get("ok"):
                raise EngineWriteError(
                    "conflict",
                    "Профиль «%s» не готов принять карточку: %s" %
                    (profile, wanted.get("message") or "нет нужного навыка"),
                    detail={"reason": "executor_not_ready", "profile": profile,
                            "missing": wanted.get("missing") or []})
        if status_before == "running":
            _out, ms = _run(cfg, board, ["reassign", task_id, profile, "--reclaim",
                                         opt("reason", "переназначено в комнате команды")])
        else:
            _out, ms = _run(cfg, board, ["assign", *positional(task_id, profile)])
        # 1.15.3: карточка стояла на паузе из-за падений исполнителя — после
        # передачи готовому участнику снимаем паузу штатным путём движка.
        if diag_before is not None and status_before in ("blocked", "scheduled"):
            try:
                _out2, ms2 = _run(cfg, board, ["unblock", task_id,
                                                opt("reason", "передано другому исполнителю")])
                ms += ms2
            except EngineWriteError as exc:
                if exc.code != "conflict":
                    raise
        return done(f"Карточка {task_id} назначена на {profile}.", ms, task_id=task_id, profile=profile)

    if action == "rework":
        text = _validate_text(kw.get("text"), "текст доработки")
        task_id = assert_owned(cfg, board, root_id, kw.get("task_id") or root_id)
        chosen = kw.get("profile")
        chosen = assert_profile(cfg, chosen) if chosen not in (None, "") else ""
        row = _task_row(cfg, board, task_id) or {}
        status = str(row.get("status") or "")
        if status in ("done", "archived"):
            raise EngineWriteError("conflict", "Карточка уже завершена — доработка создаётся новой "
                                               "карточкой (кнопка «Доработать» у ответа).")
        total = 0
        steps: list[str] = []
        if status == "review":
            _out, ms = _run(cfg, board, ["reopen-review", task_id, opt("reason", text)])
            total += ms
            steps.append("возвращена из проверки")
        else:
            if status in ("blocked", "scheduled"):
                _out, ms = _run(cfg, board, ["unblock", task_id,
                                             opt("reason", "на доработку: " + " ".join(text.split())[:160])])
                total += ms
                steps.append("снята блокировка")
            target = str(chosen or row.get("assignee") or "").strip()
            if target:
                _out, ms = _run(cfg, board, ["assign", *positional(task_id, target)])
                total += ms
                steps.append(f"назначена на {target}")
            if not steps:
                raise EngineWriteError("conflict", "Не удалось вернуть карточку в работу.")
        return done("На доработку: " + ", ".join(steps) + ".", total, task_id=task_id)

    if action == "request_review":
        # W31-A1: «Отправить на проверку» — карточка уходит в `review` штатной
        # командой движка. Проверяем принадлежность комнате, как у остальных.
        task_id = assert_owned(cfg, board, root_id, kw.get("task_id") or root_id)
        summary = " ".join(str(kw.get("text") or "").split())[:600]
        args = ["request-review", task_id]
        if summary:
            args += ["--summary", summary]
        _out, ms = _run(cfg, board, args)
        return done("Отправлено на проверку.", ms, task_id=task_id, summary=summary)

    if action == "retry":
        task_id = assert_owned(cfg, board, root_id, kw.get("task_id") or root_id)
        row = _task_row(cfg, board, task_id) or {}
        status = str(row.get("status") or "")
        # 1.15.3: «Повторить» у карточки, где исполнитель не запускается, не
        # крутит тот же цикл — пока профиль не готов, работа не запускается.
        try:
            diag = _executor_health().blocked_not_ready(cfg, board, task_id)
        except Exception:                    # noqa: BLE001 - проверка вторична
            diag = None
        if diag and status in ("blocked", "scheduled", "todo", "review", "ready"):
            raise EngineWriteError("conflict", _executor_health().guard_message(diag),
                                   detail={"reason": "executor_not_ready", "task_id": task_id,
                                           "assignee": diag.get("assignee") or "",
                                           "missing": (diag.get("readiness") or {}).get("missing") or []})
        if status == "todo":
            _out, ms = _run(cfg, board, ["promote", task_id, opt("reason", "повторный запуск")])
        elif status in ("blocked", "scheduled"):
            _out, ms = _run(cfg, board, ["unblock", task_id, opt("reason", "повторный запуск")])
        elif status == "review":
            _out, ms = _run(cfg, board, ["reopen-review", task_id, opt("reason", "повторный запуск")])
        elif status == "ready":
            return done("Карточка уже в очереди — диспетчер подхватит её сам.", 0, task_id=task_id)
        elif status == "running":
            raise EngineWriteError("conflict", "Карточка уже выполняется.")
        else:
            raise EngineWriteError("conflict", "Карточку нельзя перезапустить в текущем состоянии.")
        return done(f"Перезапуск: карточка {task_id} возвращена в очередь.", ms, task_id=task_id)

    if action == "archive":
        if kw.get("task_id"):
            ids = [assert_owned(cfg, board, root_id, kw["task_id"])]
        else:
            ids = sorted(tree_ids(cfg, board, root_id))
        ids = [tid for tid in ids if (_task_row(cfg, board, tid) or {}).get("status") != "archived"]
        if not ids:
            return done("Все карточки уже в архиве.", 0, archived=[])
        _out, ms = _run(cfg, board, ["archive", *positional(*ids)])
        return done(f"В архив отправлено: {len(ids)}.", ms, archived=ids)

    if action == "decompose":
        task_id = assert_owned(cfg, board, root_id, kw.get("task_id") or root_id)
        row = _task_row(cfg, board, task_id) or {}
        status = str(row.get("status") or "")
        if status not in ("triage", "queued"):
            raise EngineWriteError("conflict",
                                   "Задача уже разложена или не ждёт декомпозиции (статус %s)." % status,
                                   detail={"reason": "already_decomposed", "status": status,
                                           "task_id": task_id}, http_status=409)
        out, ms = _run(cfg, board, ["decompose", *positional(task_id)], timeout=DECOMPOSE_TIMEOUT)
        first = next((line.strip() for line in (out or "").splitlines() if line.strip()), "")
        return done(first or "Декомпозиция запущена.", ms, task_id=task_id, output=_tail(out, 4000))

    # create_card — внутреннее действие (критик/доработка) через create_child_card
    room = kw.get("room")
    if not isinstance(room, dict):
        raise EngineWriteError("bad_request", "Для создания карточки нужна комната.")
    kind = str(kw.get("kind") or "card")
    card_id = create_child_card(
        cfg, room, board, str(kw.get("parent_id") or root_id), str(kw.get("assignee") or ""),
        str(kw.get("title") or "Новая карточка"), kw.get("body") or "", kind,
        idem_key=kw.get("idem_key"))
    ms = int((time.perf_counter() - started) * 1000)
    return done(f"Создана карточка {card_id} ({kind}).", ms, task_id=card_id)
