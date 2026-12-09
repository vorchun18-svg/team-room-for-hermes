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

import re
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


def capability(cfg, profile) -> dict:
    """``{profile, label, subagents}`` по одному профилю (никогда не падает)."""
    name = str(profile or "").strip()
    data = read_profile(cfg, name)
    if not data:
        return {"profile": name, "label": name,
                "subagents": {"enabled": False, "model": "", "provider": "",
                              "limit": None, "reason": REASON_UNREAD}}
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
                          "limit": effective, "reason": "" if enabled else "; ".join(reasons)}}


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
    """``{members: [...], at, rooms: [...]}`` — возможности участников (K3)."""
    members = [capability(cfg, name) for name in _room_profiles(cfg, room_id)]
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
           "REASON_LIMIT_ZERO", "REASON_UNREAD", "parse_config", "profiles_dir",
           "read_profile", "capability", "capabilities", "subagents_line", "add_line"]
