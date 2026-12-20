# -*- coding: utf-8 -*-
"""K3 волны 36 (Д90): возможности участников команды — ТОЛЬКО чтение профилей.

Зачем
-----
Михаил попросил показать по каждому участнику, могут ли его агенты запускать
субагентов, на какой модели и с каким лимитом, и почему у кого-то они выключены.
Своих настроек комната НЕ заводит: единственный источник — ``config.yaml``
профиля Hermes.

Как читаем
----------
PyYAML не используем (правило волны): нужны всего два места —
``platform_toolsets.cli`` (есть ли строка ``delegation``) и блок ``delegation``
(``model``, ``provider``, ``max_concurrent_children``). Их разбирает построчный
сканер :func:`parse_config`; всё остальное в файле игнорируется. Ошибки чтения
не роняют ответ: профиль не прочитан → ``enabled: false`` и честная причина
«настройки не прочитаны».

Правила (WAVE36-RULES K3)
-------------------------
* ``enabled = "delegation" in platform_toolsets.cli and limit != 0``;
* лимит по умолчанию — по Hermes (:data:`DEFAULT_LIMIT` = 10), не ноль;
* ``reason`` для выключенных: «нет набора инструментов delegation» / «лимит 0»
  (если верно и то и другое — обе причины через точку с запятой);
* строка про субагентов в текст задачи участнику добавляется ТОЛЬКО при
  ``enabled`` — :func:`subagents_line` / :func:`add_line`.

Публично::

    DEFAULT_LIMIT, SUBAGENTS_LINE, LINE_MARK
    parse_config(text) -> dict
    read_profile(cfg, profile) -> dict
    capability(cfg, profile) -> dict
    capabilities(cfg, room_id=None) -> dict
    add_line(cfg, profile, body) -> str
    subagents_line(cfg, profile) -> str
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path

try:                                   # пакетный и «плоский» импорт
    from . import rooms as rooms_mod
except ImportError:                    # pragma: no cover
    import rooms as rooms_mod          # type: ignore

#: Лимит субагентов по умолчанию — значение Hermes (hermes_cli/config_defaults.py).
DEFAULT_LIMIT = 10
#: Строка, которая добавляется в задачу участнику ТОЛЬКО при включённых субагентах.
SUBAGENTS_LINE = ("Если задача делится на независимые части, можно запускать субагентов; "
                  "число и модель — по вашему профилю.")
#: По этой подстроке повторная вставка не делается.
LINE_MARK = "можно запускать субагентов"

#: Имя профиля — как в app_common.PROFILE_RE (защита от выхода из каталога профилей).
_PROFILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.@+-]{0,63}$")

REASON_NO_TOOLSET = "нет набора инструментов delegation"
REASON_LIMIT_ZERO = "лимит 0"
REASON_UNREAD = "настройки не прочитаны"

#: Навык, который Hermes ВСЕГДА подгружает карточке review-полосы
#: (`gateway/session_kanban.py` и диспетчер: `sdlc-review`). Если его нет —
#: рабочий процесс умирает через секунды с `ValueError: kanban_skills_unavailable`.
SDLC_REVIEW = "sdlc-review"
#: На какую глубину от каталога `skills` искать каталог навыка с `SKILL.md`.
SKILL_DEPTH = 3
#: Предупреждение в строке участника (точная формулировка — её ждёт человек).
MISSING_SDLC_WARNING = "нет навыка sdlc-review: карточки на проверке будут валиться"
#: Служебные/скрытые каталоги, которые Hermes не считает навыками.
_HIDDEN_SKILL_DIRS = frozenset((
    ".git", ".github", ".hub", ".archive", ".curator_backups", ".locks", ".hermes-dist",
    ".venv", "venv", "node_modules", "site-packages", "__pycache__", ".tox", ".nox",
    ".pytest_cache", ".mypy_cache", ".ruff_cache",
))


def _scalar(value) -> str:
    """Значение YAML-строки: без кавычек и хвостового комментария."""
    text = str(value or "").strip()
    if " #" in text:
        text = text.split(" #", 1)[0].rstrip()
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1]
    return text.strip()


def _int(value):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def parse_config(text) -> dict:
    """Построчный разбор нужных ключей ``config.yaml`` (без PyYAML).

    Возвращает ``{"platform_toolsets": {имя: [инструменты]},
    "delegation": {ключ: значение}, "model": {ключ: значение}}``.
    Всё остальное игнорируется; кривой файл даёт пустые словари, а не исключение.
    """
    out: dict = {"platform_toolsets": {}, "delegation": {}, "model": {}}
    section = ""
    subsection = ""
    for raw in str(text or "").splitlines():
        line = raw.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        stripped = line.strip()
        if indent == 0:
            subsection = ""
            if stripped.endswith(":"):
                section = stripped[:-1].strip()
                continue
            section = ""
            continue
        if section == "platform_toolsets":
            if stripped.endswith(":") and indent <= 2:
                subsection = stripped[:-1].strip()
                out["platform_toolsets"].setdefault(subsection, [])
                continue
            if stripped.startswith("- ") and subsection:
                item = _scalar(stripped[2:])
                if item:
                    out["platform_toolsets"][subsection].append(item)
        elif section in ("delegation", "model") and ":" in stripped:
            key, value = stripped.split(":", 1)
            key = key.strip()
            if not key:
                continue
            out[section][key] = _scalar(value)
    return out


def profiles_dir(cfg) -> Path:
    """Каталог профилей Hermes: ``<hermes_home>/profiles``."""
    return Path(getattr(cfg, "hermes_home", "") or ".") / "profiles"


def profile_folder(cfg, profile) -> Path:
    """Папка профиля: у ``default`` config.yaml лежит в КОРНЕ hermes_home (P1-3).

    Так же считает ``server/engine_write.py:list_profiles``: ``name = "default"
    if folder == root``. Иначе у default ложное «настройки не прочитаны».
    """
    name = str(profile or "").strip()
    root = Path(getattr(cfg, "hermes_home", "") or ".")
    if name == "default":
        return root
    return profiles_dir(cfg) / name


def read_profile(cfg, profile) -> dict:
    """Прочитать ``config.yaml`` профиля (только нужные ключи). Нет файла — None-поля."""
    name = str(profile or "").strip()
    if not name or not _PROFILE_RE.match(name):
        return {}
    folder = profile_folder(cfg, name)
    data: dict = {"platform_toolsets": {}, "delegation": {}, "model": {}}
    try:
        text = (folder / "config.yaml").read_text(encoding="utf-8-sig", errors="replace")
    except (OSError, ValueError):
        return {}
    data = parse_config(text)
    data["label"] = _profile_label(folder, name)
    return data


def skills_folder(cfg, profile) -> Path:
    """Каталог навыков профиля Hermes (ТОЛЬКО чтение).

    У обычного профиля — ``<hermes_home>/profiles/<p>/skills``; у ``default``
    дом Hermes сам является папкой профиля, поэтому навыки лежат в
    ``<hermes_home>/skills`` (так же считает Hermes: ``get_hermes_home()/skills``).
    """
    name = str(profile or "").strip()
    root = Path(getattr(cfg, "hermes_home", "") or ".")
    if name == "default":
        return root / "skills"
    if not name or not _PROFILE_RE.match(name):
        return root / "profiles" / name / "skills"
    return profiles_dir(cfg) / name / "skills"


def _skill_dir_matches(folder: Path, skill: str) -> bool:
    """Каталог — это навык ``skill``: по имени каталога или по ``name`` в SKILL.md."""
    target = str(skill or "").strip().lower()
    if not target:
        return False
    try:
        if folder.name.lower() == target:
            return True
    except Exception:                       # noqa: BLE001 - имя недоступно
        pass
    try:
        text = (folder / "SKILL.md").read_text(encoding="utf-8-sig", errors="replace")[:4096]
    except (OSError, ValueError):
        return False
    match = re.search(r"(?m)^name:\s*[\"']?([^\"'\n#]+)", text)
    return bool(match and match.group(1).strip().lower() == target)


def skill_present(cfg, profile, skill) -> bool:
    """Есть ли у профиля навык ``skill``: каталог с SKILL.md на глубине ≤3.

    Только чтение. Глубина считается от каталога ``skills``: навык прямо в
    ``skills/<name>`` — 1 уровень, ``skills/devops/<name>`` — 2 и т. д.
    Скрытые и служебные каталоги (``.archive``, ``node_modules``…) пропускаются.
    """
    name = str(skill or "").strip()
    if not name:
        return True
    base = skills_folder(cfg, profile)
    try:
        if not base.is_dir():
            return False
    except OSError:
        return False

    def walk(folder: Path, depth: int) -> bool:
        if depth > SKILL_DEPTH:
            return False
        try:
            entries = sorted(folder.iterdir(), key=lambda item: item.name.lower())
        except OSError:
            return False
        for entry in entries:
            try:
                if not entry.is_dir():
                    continue
            except OSError:
                continue
            if entry.name in _HIDDEN_SKILL_DIRS:
                continue
            if _skill_dir_matches(entry, name):
                try:
                    if (entry / "SKILL.md").is_file():
                        return True
                except OSError:
                    pass
            if depth < SKILL_DEPTH and walk(entry, depth + 1):
                return True
        return False

    return walk(base, 1)


def skill_readiness(cfg, profile, skills=None) -> dict:
    """Готовность исполнителя: все ли навыки карточки есть у профиля.

    Обязательный набор — ``sdlc-review`` (его Hermes грузит карточке на
    проверке всегда) плюс ``tasks.skills`` её карточек. Возвращает
    ``{ok, missing, required, message, how_to_fix}``; ничего не пишет.
    """
    name = str(profile or "").strip()
    required: list = []
    for raw in [SDLC_REVIEW] + list(skills or []):
        value = str(raw or "").strip()
        if value and value not in required:
            required.append(value)
    missing = [] if name else list(required)
    if name:
        missing = [skill for skill in required if not skill_present(cfg, name, skill)]
    messages: list = []
    fixes: list = []
    if SDLC_REVIEW in missing:
        messages.append(MISSING_SDLC_WARNING)
        fixes.append("скопировать каталог из hermes-agent/skills/devops/sdlc-review "
                     "в profiles/%s/skills/devops/" % (name or "<профиль>"))
    others = [skill for skill in missing if skill != SDLC_REVIEW]
    if others:
        messages.append("нет навыка %s: карточки с этим навыком не запустятся"
                        % ", ".join(others))
        for skill in others:
            fixes.append("скопировать каталог навыка %s в profiles/%s/skills/"
                         % (skill, name or "<профиль>"))
    how = (" ".join("Что делать: " + item + "." for item in fixes) if fixes else "")
    return {"ok": not missing, "missing": missing, "required": required,
            "message": "; ".join(messages), "how_to_fix": how}


def parse_skills(value) -> list:
    """``tasks.skills`` (JSON-строка или список) → список имён навыков."""
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        raw = list(value)
    else:
        text = str(value).strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
        except (ValueError, TypeError):
            parsed = [part.strip() for part in text.split(",") if part.strip()]
        raw = parsed if isinstance(parsed, (list, tuple)) else ([parsed] if parsed else [])
    out: list = []
    for item in raw:
        name = str(item or "").strip()
        if name and name not in out:
            out.append(name)
    return out


def open_card_skills(cfg, board, tenant=None) -> dict:
    """``{профиль: [навыки]}`` по ОТКРЫТЫМ карточкам доски (``mode=ro``).

    Открытая — не ``done`` и не ``archived``: именно ей ещё предстоит запуск,
    а значит Hermes подгрузит её ``tasks.skills``. Ошибки чтения — пустой словарь.
    """
    board = str(board or "").strip()
    if not board:
        return {}
    try:
        db = Path(cfg.kanban_db(board))
    except Exception:                       # noqa: BLE001 - у тестового cfg может не быть kanban_db
        return {}
    try:
        if not db.exists():
            return {}
        con = sqlite3.connect("file:%s?mode=ro" % db.as_posix(), uri=True, timeout=3)
    except (OSError, sqlite3.Error):
        return {}
    try:
        columns = {str(row[1]) for row in con.execute("PRAGMA table_info(tasks)")}
        if "assignee" not in columns or "status" not in columns:
            return {}
        picked = ["assignee", "status"]
        for optional in ("skills", "tenant"):
            if optional in columns:
                picked.append(optional)
        sql = ("SELECT %s FROM tasks WHERE COALESCE(assignee,'') <> '' "
               "AND COALESCE(status,'') NOT IN ('done','archived')" % ", ".join(picked))
        params: list = []
        if tenant and "tenant" in columns:
            sql += " AND COALESCE(tenant,'') = ?"
            params.append(str(tenant))
        out: dict = {}
        for row in con.execute(sql, params):
            profile = str(row[0] or "").strip()
            if not profile:
                continue
            index = picked.index("skills") if "skills" in picked else -1
            skills = parse_skills(row[index]) if index >= 0 else []
            bucket = out.setdefault(profile, [])
            for skill in skills:
                if skill not in bucket:
                    bucket.append(skill)
        return out
    except sqlite3.Error:
        return {}
    finally:
        con.close()


def _unquote(value) -> str:
    """Снять YAML-кавычки: парные или оставшуюся с одной стороны."""
    text = str(value or "").strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1].strip()
    if text[:1] in ("\"", "'"):
        text = text[1:]
    if text[-1:] in ("\"", "'"):
        text = text[:-1]
    return text.strip()


def _yaml_description(text) -> str:
    """``description`` из profile.yaml: многострочный скаляр целиком (P2-6)."""
    lines = str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    for index, raw in enumerate(lines):
        if raw[:1] in (" ", "\t"):
            continue
        stripped = raw.strip()
        if not stripped.startswith("description:"):
            continue
        value = stripped.split(":", 1)[1].strip()
        block: list = []
        if value in ("|", ">", "|-", ">-", "|+", ">+"):
            for nxt in lines[index + 1:]:
                if not nxt.strip():
                    block.append("")
                    continue
                if nxt[:1] not in (" ", "\t"):
                    break
                block.append(nxt.strip())
            joined = "\n".join(block) if value.startswith("|") else " ".join(block)
        else:
            block = [value]
            for nxt in lines[index + 1:]:
                if not nxt.strip() or nxt[:1] not in (" ", "\t"):
                    break
                block.append(nxt.strip())
            joined = " ".join(block)
        joined = " ".join(joined.split())
        return _unquote(joined)
    return ""


def _label_short(text, limit: int = 160) -> str:
    """Подпись без обрыва слова: по границе слова/предложения с «…»."""
    value = " ".join(str(text or "").split())
    if len(value) <= limit:
        return value
    cut = value[: max(1, limit - 1)]
    edge = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    if edge >= 20:
        return cut[: edge + 1].rstrip() + "…"
    space = cut.rfind(" ")
    if space >= 20:
        cut = cut[:space]
    return cut.rstrip(" ,;:—–-") + "…"


def _profile_label(folder: Path, profile: str) -> str:
    """Подпись профиля: ``description`` из ``profile.yaml``, иначе имя профиля."""
    try:
        text = (folder / "profile.yaml").read_text(encoding="utf-8-sig", errors="replace")
    except (OSError, ValueError):
        return profile
    value = _yaml_description(text)
    if value:
        return _label_short(value, 160)
    return profile


def capability(cfg, profile, skills=None) -> dict:
    """``{profile, label, subagents, readiness}`` по одному профилю (никогда не падает)."""
    name = str(profile or "").strip()
    data = read_profile(cfg, name)
    if not data:
        return {"profile": name, "label": name,
                "subagents": {"enabled": False, "model": "", "provider": "",
                              "limit": None, "reason": REASON_UNREAD},
                "readiness": skill_readiness(cfg, name, skills or [])}
    toolsets = (data.get("platform_toolsets") or {}).get("cli") or []
    # Нет своего списка platform_toolsets.cli — Hermes берёт набор по умолчанию, где delegation включён
    # (сверено с `hermes -p <профиль> tools list`). Причину «нет набора» пишем только при явном списке без него.
    has_toolset = ("delegation" in toolsets) if toolsets else True
    deleg = data.get("delegation") or {}
    limit = _int(deleg.get("max_concurrent_children"))
    effective = DEFAULT_LIMIT if limit is None else limit
    model = str(deleg.get("model") or "").strip()
    provider = str(deleg.get("provider") or "").strip()
    if not model:
        model = str((data.get("model") or {}).get("default") or "").strip()
    if not provider:
        provider = str((data.get("model") or {}).get("provider") or "").strip()
    reasons = []
    if not has_toolset:
        reasons.append(REASON_NO_TOOLSET)
    if effective == 0:
        reasons.append(REASON_LIMIT_ZERO)
    enabled = bool(has_toolset and effective != 0)
    return {"profile": name, "label": str(data.get("label") or name),
            "subagents": {"enabled": enabled, "model": model, "provider": provider,
                          "limit": effective, "reason": "" if enabled else "; ".join(reasons)},
            "readiness": skill_readiness(cfg, name, skills or [])}


def _room_profiles(cfg, room_id=None) -> list:
    """Профили участников: объединение состава комнат (или одной комнаты)."""
    names: list = []
    try:
        listed = rooms_mod.list_rooms(cfg, include_archived=True)
    except Exception:                       # noqa: BLE001 - реестр комнат вторичен
        listed = []
    want = str(room_id or "").strip()
    for room in listed or []:
        if not isinstance(room, dict):
            continue
        if want and str(room.get("id") or "") != want:
            continue
        for value in [room.get("orchestrator"), room.get("critic")] + \
                [m.get("profile") if isinstance(m, dict) else m for m in room.get("members") or []]:
            name = str(value or "").strip()
            if name and name not in names:
                names.append(name)
    if not want:
        # Без комнаты — все профили Hermes (включая default из корня) плюс
        # участники комнат: экран «Команда → возможности» видит и тех, кто пока
        # не стоит ни в одной комнате.
        root_config = Path(getattr(cfg, "hermes_home", "") or ".") / "config.yaml"
        if root_config.is_file() and "default" not in names:
            names.insert(0, "default")
        try:
            for path in sorted(profiles_dir(cfg).iterdir()):
                if path.is_dir() and (path / "config.yaml").is_file() and path.name not in names:
                    names.append(path.name)
        except OSError:
            pass
    return names


def capabilities(cfg, room_id=None) -> dict:
    """``{members: [...], at, rooms: [...]}`` — возможности участников (K3).

    ``readiness`` каждого участника — готовность к запуску карточек: есть ли
    ``sdlc-review`` и навыки ``tasks.skills`` его ОТКРЫТЫХ карточек. Список
    участников дополняется исполнителями открытых карточек (если их нет в
    составе комнат) — иначе «Возможности» не показали бы проблему.
    """
    names = _room_profiles(cfg, room_id)
    skills_by_profile: dict = {}
    try:
        listed = rooms_mod.list_rooms(cfg, include_archived=True)
    except Exception:                       # noqa: BLE001 - реестр комнат вторичен
        listed = []
    want = str(room_id or "").strip()
    boards: list = []
    for room in listed or []:
        if not isinstance(room, dict):
            continue
        if want and str(room.get("id") or "") != want:
            continue
        board = str(room.get("board") or "").strip()
        if board:
            boards.append((board, str(room.get("tenant") or "").strip()))
    if not boards:
        boards = [("team", "")]
    try:
        board_map = open_card_skills(cfg, boards[0][0], boards[0][1] or None)
    except Exception:                       # noqa: BLE001 - доска вторична
        board_map = {}
    for board, tenant in boards[1:]:
        try:
            found = open_card_skills(cfg, board, tenant or None)
        except Exception:                   # noqa: BLE001
            found = {}
        for profile, skills in found.items():
            bucket = board_map.setdefault(profile, [])
            for skill in skills:
                if skill not in bucket:
                    bucket.append(skill)
    for profile, skills in board_map.items():
        if profile not in names:
            names.append(profile)
        skills_by_profile[profile] = list(skills)
    members = [capability(cfg, name, skills_by_profile.get(name) or [])
               for name in names]
    return {"members": members, "count": len(members), "at": int(time.time()),
            "room": str(room_id or "")}


def subagents_line(cfg, profile) -> str:
    """Строка про субагентов — ТОЛЬКО если профиль прочитан и они включены."""
    if not str(profile or "").strip():
        return ""
    try:
        if capability(cfg, profile)["subagents"]["enabled"]:
            return SUBAGENTS_LINE
    except Exception:                       # noqa: BLE001 - строка вторична
        return ""
    return ""


def add_line(cfg, profile, body) -> str:
    """Дописать строку про субагентов в тело задачи участнику (идемпотентно).

    Строка появляется только у профилей с включёнными субагентами: у остальных
    тело остаётся БАЙТ-В-БАЙТ прежним — ни строки, ни упоминания.
    """
    text = body if isinstance(body, str) else str(body or "")
    line = subagents_line(cfg, profile)
    if not line or LINE_MARK in text:
        return text
    return text.rstrip() + "\n\n" + line + "\n"


__all__ = ["DEFAULT_LIMIT", "SUBAGENTS_LINE", "LINE_MARK", "REASON_NO_TOOLSET",
           "REASON_LIMIT_ZERO", "REASON_UNREAD", "SDLC_REVIEW", "SKILL_DEPTH",
           "MISSING_SDLC_WARNING", "parse_config", "profiles_dir", "skills_folder",
           "read_profile", "skill_present", "skill_readiness", "parse_skills",
           "open_card_skills", "capability", "capabilities", "subagents_line", "add_line"]
