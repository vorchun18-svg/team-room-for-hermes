# -*- coding: utf-8 -*-
"""Понятные описания пунктов и опасных действий (волна 40, 1.18.0).

Модуль детерминированный: ни одного вызова модели.

* словарь жаргона заменяет термины в видимом тексте
  («рекурсивное» → «вместе со всем содержимым», «worktree» → «рабочая копия кода»,
  «merge/PR» → «слить ветку», «CI» → «автопроверка» и т. д.);
* читаемость: предложения не длиннее 20 слов, без сырых id;
* описания пунктов соразмерны важности (``routine`` / ``medium`` /
  ``important`` / ``critical``): routine — заголовок и одна строка «зачем»
  (≤ 140 знаков), medium — три строки по одной короткой строке (≤ 3×110),
  important/critical — те же три строки и полные детали для режима «один пункт»;
* для critical — блок «что именно / зачем / сохранено ли / что будет, если не
  удалять / обратимо ли» с детерминированной автопроверкой копии (git, файлы
  рядом, архивы). Если копия не подтверждена — пункт помечен «копии не нашёл»,
  согласие заблокировано, предложено «сначала сохранить».
"""
from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from pathlib import Path

# --------------------------------------------------------------- жаргон ---

#: Расширяемый словарь замены жаргона: (шаблон, замена). Порядок важен —
#: длинные формы идут раньше коротких.
JARGON = [
    (r"рекурсивн\w*\s+удалени\w*", "удаление вместе со всем содержимым"),
    (r"рекурсивн\w*", "вместе со всем содержимым"),
    (r"force[-\s]?push", "принудительная перезапись ветки"),
    (r"git\s+push\s+--force", "принудительная перезапись ветки"),
    (r"pull\s+request", "слить ветку"),
    (r"\bmerge\b", "слить ветку"),
    (r"\bPR\b", "слить ветку"),
    (r"\bworktree\b", "рабочая копия кода"),
    (r"\bCI\b", "автопроверка"),
    (r"\bdeploy\b", "обновление сервера"),
    (r"\bдеплой\w*", "обновление сервера"),
    (r"\bbundle\b", "архив-копия"),
    (r"\bбандл\w*", "архив-копия"),
    (r"\bcommit\b", "сохранённая версия"),
    (r"\bкоммит\w*", "сохранённая версия"),
    (r"\brepository\b", "хранилище кода"),
    (r"\bрепозитори\w*", "хранилище кода"),
    (r"\bworkflow\b", "порядок работы"),
]

#: Сырые id карточек/пунктов — в видимом тексте им не место.
RAW_ID_RE = re.compile(r"\b(?:t_[0-9a-fA-F]{4,}|q_[0-9a-fA-F]{4,}|d_[0-9A-Za-z_-]{2,}"
                       r"|ns_[0-9A-Za-z_-]{2,}|ap_[0-9A-Za-z_-]{2,})\b")
SENTENCE_SPLIT = re.compile(r"(?<=[.!?…])\s+")

#: Лимиты описаний по важности (знаков в строке).
LIMITS = {
    "routine": {"lines": 1, "line": 140},
    "medium": {"lines": 3, "line": 110},
    "important": {"lines": 3, "line": 110},
    "critical": {"lines": 3, "line": 110},
}
DETAIL_LEVELS = ("important", "critical")


def humanize(text) -> str:
    """Заменить жаргон и сырые id понятными словами (только видимый текст)."""
    value = " ".join(str(text or "").split())
    if not value:
        return ""
    for pattern, repl in JARGON:
        flags = re.IGNORECASE if pattern.isascii() is False else 0
        # Для латинских сокращений регистр важен (PR/CI), для русских — нет.
        if re.search(r"[А-Яа-яЁё]", pattern):
            value = re.sub(pattern, repl, value, flags=re.IGNORECASE)
        else:
            value = re.sub(pattern, repl, value)
    value = RAW_ID_RE.sub("пункт", value)
    return " ".join(value.split())


def words_of(text) -> list:
    return [w for w in re.split(r"\s+", str(text or "").strip()) if w]


def sentences_of(text) -> list:
    raw = " ".join(str(text or "").split())
    if not raw:
        return []
    return [s.strip() for s in SENTENCE_SPLIT.split(raw) if s.strip()]


def readability_issues(text, *, max_words: int = 20) -> list:
    """Что мешает читать: длинные предложения, жаргон, сырые id."""
    issues = []
    value = str(text or "")
    if not value.strip():
        return issues
    for sentence in sentences_of(value):
        if len(words_of(sentence)) > max_words:
            issues.append({"kind": "long_sentence", "text": sentence,
                           "words": len(words_of(sentence))})
    for pattern, _repl in JARGON:
        flags = re.IGNORECASE if re.search(r"[А-Яа-яЁё]", pattern) else 0
        if re.search(pattern, value, flags):
            issues.append({"kind": "jargon", "pattern": pattern})
    for match in RAW_ID_RE.finditer(value):
        issues.append({"kind": "raw_id", "text": match.group(0)})
    return issues


def shorten(text, limit: int) -> str:
    """Сжать строку до лимита по границе слова, не ломая смысл (с «…»)."""
    value = " ".join(str(text or "").split())
    if len(value) <= limit:
        return value
    cut = value[: max(1, int(limit) - 1)]
    space = cut.rfind(" ")
    if space >= max(10, limit // 3):
        cut = cut[:space]
    return cut.rstrip(" ,;:—–-") + "…"


def compress_sentence(text, max_words: int = 20) -> str:
    """Разбить длинное предложение на короткие по словам (без потери слов)."""
    words = words_of(text)
    if len(words) <= max_words:
        return " ".join(words)
    parts = []
    while words:
        chunk = words[:max_words]
        words = words[max_words:]
        line = " ".join(chunk)
        if words:
            line = line.rstrip(",;:") + "."
        parts.append(line)
    return " ".join(parts)


# ------------------------------------------------- описания по важности ---

def _first(*values) -> str:
    for value in values:
        text = " ".join(str(value or "").split())
        if text and text.lower() not in ("none", "null", "undefined"):
            return text
    return ""


def _options_of(item, detail=None) -> list:
    """Варианты пункта: из options/предложенных ответов; рекомендуемый выделен."""
    item = item if isinstance(item, dict) else {}
    raw = item.get("options") if isinstance(item.get("options"), list) else None
    if raw is None and isinstance(item.get("proposed_answers"), list):
        raw = item.get("proposed_answers")
    if raw is None and isinstance(item.get("question"), dict):
        q = item["question"]
        raw = q.get("options") if isinstance(q.get("options"), list) else q.get("proposed_answers")
    recommended = _first(item.get("recommendation"))
    if not recommended and isinstance(item.get("question"), dict):
        recommended = _first(item["question"].get("recommendation"))
    out = []
    for index, row in enumerate(raw or []):
        if not isinstance(row, dict):
            continue
        label = humanize(_first(row.get("label"), row.get("text"), row.get("title")))
        if not label:
            continue
        rec = bool(row.get("recommended")) or (
            bool(recommended) and label.lower() == recommended.lower())
        out.append({"id": str(row.get("id") or ("o%d" % (index + 1))),
                    "label": shorten(label, 110), "recommended": rec})
    if out and not any(o["recommended"] for o in out) and recommended:
        for option in out:
            if option["label"].lower().startswith(recommended.lower()):
                option["recommended"] = True
                break
    return out


def _files_of(item, detail) -> list:
    """Файлы/карточки, которых касается пункт (для деталей important/critical)."""
    item = item if isinstance(item, dict) else {}
    detail = detail if isinstance(detail, dict) else {}
    out = []
    for key in ("files", "paths", "affected_files"):
        value = item.get(key)
        if isinstance(value, list):
            for row in value:
                text = str(row or "").strip()
                if text and text not in out:
                    out.append(text)
    for key in ("cards", "affected_cards"):
        value = item.get(key)
        if isinstance(value, list):
            for row in value:
                if isinstance(row, dict):
                    text = _first(row.get("title"), row.get("id"))
                else:
                    text = str(row or "").strip()
                if text and text not in out:
                    out.append(humanize(text))
    if not out:
        for token in re.findall(r"(?:[A-Za-z]:[\\/]|/)[^\s«»\"']+", str(item.get("text") or "")):
            if token not in out:
                out.append(token)
    return out[:20]


def describe_item(kind, item, level, detail=None, cfg=None, room=None) -> dict:
    """Описание пункта, соразмерное важности. Детерминированно, без LLM."""
    item = item if isinstance(item, dict) else {}
    detail = detail if isinstance(detail, dict) else {}
    lvl = str(level or item.get("level") or "medium").lower()
    if lvl not in LIMITS:
        lvl = "medium"
    explain = item.get("explain") if isinstance(item.get("explain"), dict) else {}
    what = humanize(_first(explain.get("what"), item.get("what"), item.get("text"),
                           item.get("title"), item.get("description"), item.get("label")))
    why = humanize(_first(explain.get("why"), item.get("why"), item.get("reason"),
                          item.get("context"), item.get("purpose")))
    consequence = humanize(_first(explain.get("consequence"), item.get("consequence"),
                                  item.get("effect"), item.get("if_yes"), item.get("if_no")))
    if not why:
        why = "нужно, чтобы работа по задаче продвинулась дальше"
    if not consequence:
        consequence = "если согласиться — пункт пойдёт в работу; если нет — руководитель пересмотрит план"
    title = humanize(_first(item.get("title"), item.get("text"), item.get("description"),
                            item.get("label"))) or "Пункт"
    limits = LIMITS[lvl]
    lines = []
    if lvl == "routine":
        lines.append({"key": "why", "label": "Зачем", "text": shorten(why, limits["line"])})
    else:
        lines.append({"key": "what", "label": "Что", "text": shorten(what or title, limits["line"])})
        lines.append({"key": "why", "label": "Зачем", "text": shorten(why, limits["line"])})
        lines.append({"key": "consequence", "label": "Что будет",
                      "text": shorten(consequence, limits["line"])})
    text = title + (" — " + lines[0]["text"] if lvl == "routine" and lines else "")
    if lvl == "routine":
        text = shorten(text, 140)
    issues = readability_issues(text)
    for row in lines:
        issues.extend(readability_issues(row["text"]))
    detail_mode = lvl in DETAIL_LEVELS
    out = {
        "level": lvl,
        "title": shorten(title, 160),
        "lines": lines,
        "text": text,
        "detail_mode": detail_mode,
        "details": None,
        "options": _options_of(item, detail),
        "readable_issues": issues[:12],
        "limits": limits,
    }
    if detail_mode:
        affected = _files_of(item, detail)
        checks = []
        item_checks = item.get("checks") if isinstance(item.get("checks"), list) else []
        for check in item_checks:
            if isinstance(check, dict):
                checks.append(humanize(_first(check.get("text"), check.get("label"), check.get("name"))))
            else:
                checks.append(humanize(str(check or "")))
        if not checks:
            checks.append("файлы и результат проверит автопроверка перед выполнением")
        source = humanize(_first(item.get("source"), item.get("from"), item.get("origin"),
                                 (detail.get("spec") or {}).get("title") if isinstance(detail.get("spec"), dict) else "",
                                 detail.get("title_short"), detail.get("title")))
        out["details"] = {
            "what": shorten(what or title, 400),
            "why": shorten(why, 400),
            "consequence": shorten(consequence, 400),
            "affected": affected,
            "checks": checks[:8],
            "source": source or "из задачи",
            "kind_label": {"step": "шаг", "decision": "решение", "approval": "разрешение",
                           "question": "вопрос", "blocked": "блокировка"}.get(str(kind or ""), "пункт"),
        }
        if lvl == "critical":
            out["critical"] = describe_critical(item, detail, cfg=cfg, room=room)
            out["consent_disabled"] = bool((out["critical"] or {}).get("consent_disabled"))
    return out


# ------------------------------------------- опасные действия (часть D) ---

#: 1.18.2: кэши автопроверки «сохранено ли» и счётчиков папок (см. `_dir_stats`).
_PLAIN_LOCK = threading.Lock()
_DIR_STATS_LIMIT = 5000
_DIR_STATS_TTL = 30.0
_DIR_STATS_CACHE: dict = {}
_GIT_TTL = 60.0
_GIT_CACHE: dict = {}

#: Шаблон пути в тексте/команде.
PATH_RE = re.compile(r"(?:[A-Za-z]:[\\/][^\s«»\"'`,;]+|/[^\s«»\"'`,;]+)")
EMPTY_OUTCOMES = ("reclaimed", "rate_limited", "blocked", "crashed", "timed_out",
                  "failed", "gave_up", "cancelled")


def paths_of(text) -> list:
    """Пути, которые упомянуты в тексте пункта (без выдумывания)."""
    out = []
    for token in PATH_RE.findall(str(text or "")):
        value = token.rstrip(".,;:)")
        if value and value not in out:
            out.append(value)
    return out[:20]


def _dir_stats(path: Path) -> dict:
    """Сколько файлов и байт внутри папки (только чтение, без обхода чужих корней).

    1.18.2: на боевом описании пункта «удалить папку» обход до 50 000 файлов
    выполнялся на КАЖДОМ чтении страницы (2,5 с на пункт, тик сторожа вырастал
    за 20 с). Теперь обход ограничен ``_DIR_STATS_LIMIT`` файлами, а результат
    кэшируется на ``_DIR_STATS_TTL`` секунд по пути и его mtime/размеру.
    """
    files = 0
    size = 0
    capped = False
    stamp = None
    key = str(path)
    try:
        if path.is_file():
            return {"files": 1, "size": path.stat().st_size}
        info = path.stat()
        stamp = (info.st_mtime_ns, info.st_size)
        now = time.time()
        with _PLAIN_LOCK:
            hit = _DIR_STATS_CACHE.get(key)
        if hit and hit[0] == stamp and now - hit[1] < _DIR_STATS_TTL:
            return dict(hit[2])
    except OSError:
        return {"files": 0, "size": 0}
    try:
        for root, _dirs, names in os.walk(str(path)):
            for name in names:
                try:
                    files += 1
                    size += (Path(root) / name).stat().st_size
                except OSError:
                    continue
                if files >= _DIR_STATS_LIMIT:
                    capped = True
                    break
            if capped:
                break
    except OSError:
        pass
    out = {"files": files, "size": size}
    if capped:
        out["capped"] = True
    if stamp is not None:
        with _PLAIN_LOCK:
            if len(_DIR_STATS_CACHE) >= 64:
                _DIR_STATS_CACHE.clear()
            _DIR_STATS_CACHE[key] = (stamp, time.time(), dict(out))
    return out


def human_size(size: int) -> str:
    value = float(size or 0)
    for unit in ("байт", "КБ", "МБ", "ГБ"):
        if value < 1024 or unit == "ГБ":
            if unit == "байт":
                return "%d %s" % (int(value), unit)
            return "%.1f %s" % (value, unit)
        value /= 1024.0
    return "%d байт" % int(size or 0)


def _git_saved(paths: list, cwd: Path | None = None) -> list:
    """Проверить, лежат ли файлы в git-коммите (детерминированно, read-only)."""
    found = []
    for raw in paths:
        path = Path(raw)
        try:
            resolved = path if path.is_absolute() else ((cwd or Path.cwd()) / path)
            resolved = resolved.resolve()
        except OSError:
            continue
        node = resolved if resolved.is_dir() else resolved.parent
        root = None
        for parent in [node] + list(node.parents)[:12]:
            if (parent / ".git").exists():
                root = parent
                break
        if not root:
            continue
        try:
            rel = str(resolved.relative_to(root)).replace("\\", "/")
        except ValueError:
            continue
        if not rel or rel == ".":
            continue
        try:
            index = root / ".git" / "index"
            index_stamp = index.stat().st_mtime_ns if index.exists() else 0
        except OSError:
            index_stamp = 0
        cache_key = (str(root), rel, int(index_stamp))
        now = time.time()
        with _PLAIN_LOCK:
            hit = _GIT_CACHE.get(cache_key)
        if hit and now - hit[0] < _GIT_TTL:
            if hit[1]:
                found.append(dict(hit[1], path=raw))
            continue
        try:
            ok = subprocess.run(  # noqa: S603 - argv, без shell, только чтение
                ["git", "-C", str(root), "ls-files", "--error-unmatch", "--", rel],
                capture_output=True, timeout=4)
        except (OSError, subprocess.SubprocessError):
            continue
        if ok.returncode != 0:
            with _PLAIN_LOCK:
                _GIT_CACHE[cache_key] = (now, None)
            continue
        try:
            log = subprocess.run(  # noqa: S603
                ["git", "-C", str(root), "log", "-1", "--format=%h|%s", "--", rel],
                capture_output=True, timeout=4)
            info = (log.stdout or b"").decode("utf-8", "replace").strip()
        except (OSError, subprocess.SubprocessError):
            info = ""
        hh = info.split("|", 1)[0] if info else "?"
        subject = info.split("|", 1)[1] if "|" in info else ""
        entry = {"path": raw, "where": "git",
                 "detail": "сохранено в коммите %s%s" % (hh, (" (" + subject[:60] + ")") if subject else "")}
        with _PLAIN_LOCK:
            if len(_GIT_CACHE) >= 128:
                _GIT_CACHE.clear()
            _GIT_CACHE[cache_key] = (now, dict(entry))
        found.append(entry)
    return found


def _copy_saved(paths: list, cwd: Path | None = None) -> list:
    """Проверить соседние копии/архивы: *.bak, *.copy, *.orig, *.bundle, *.zip."""
    found = []
    suffixes = (".bak", ".backup", ".orig", ".copy", ".bundle", ".zip", ".tar.gz")
    for raw in paths:
        path = Path(raw)
        if not path.is_absolute() and cwd is not None:
            path = cwd / path
        base = str(path)
        for suffix in suffixes:
            for candidate in (Path(base + suffix), Path(base + ".old")):
                try:
                    if candidate.exists():
                        found.append({"path": raw, "where": str(candidate),
                                      "detail": "сохранено в копии %s (%s)" % (
                                          candidate.name, human_size(_dir_stats(candidate)["size"]))})
                        break
                except OSError:
                    continue
        try:
            parent = path.parent if path.parent.exists() else None
            if parent is not None:
                stem = path.name
                for entry in parent.iterdir():
                    name = entry.name.lower()
                    if entry.name == path.name:
                        continue
                    if stem.lower() in name and any(name.endswith(s) for s in suffixes):
                        found.append({"path": raw, "where": str(entry),
                                      "detail": "сохранено в копии %s" % entry.name})
                        break
        except OSError:
            continue
    return found


def check_saved(paths: list, *, cwd=None) -> dict:
    """Автопроверка «сохранено ли»: git-коммит, копия рядом, архив.

    Возвращает ``{ok, checked, found, text}``. Пусто или не нашли — честно
    ``ok: False`` и «НЕ нашёл копии».
    """
    base = Path(cwd) if cwd else None
    clean = [str(p) for p in (paths or []) if str(p or "").strip()]
    if not clean:
        return {"ok": False, "checked": 0, "found": [],
                "text": "НЕ нашёл копии: в пункте не указано, что именно сохраняется"}
    found = _git_saved(clean, base) + _copy_saved(clean, base)
    # Дубль по пути — оставляем первый
    seen = set()
    unique = []
    for row in found:
        key = (row.get("path"), row.get("where"))
        if key in seen:
            continue
        seen.add(key)
        unique.append(row)
    if unique:
        text = "; ".join(row["detail"] for row in unique[:3])
        if len(unique) > 3:
            text += " и ещё %d" % (len(unique) - 3)
        return {"ok": True, "checked": len(clean), "found": unique, "text": text}
    return {"ok": False, "checked": len(clean), "found": [],
            "text": "НЕ нашёл копии: файлов в коммите или копии рядом нет"}


def _what_will_be_removed(paths: list, text: str, cwd=None) -> str:
    """Что именно исчезнет: пути, сколько файлов, размер — словами."""
    items = []
    for raw in paths:
        path = Path(raw)
        if not path.is_absolute() and cwd is not None:
            path = Path(cwd) / path
        try:
            exists = path.exists()
        except OSError:
            exists = False
        if not exists:
            items.append("«%s»" % raw)
            continue
        stats = _dir_stats(path)
        if path.is_dir():
            count_text = ("файлов не меньше %d" % stats["files"]) if stats.get("capped") \
                else ("файлов %d" % stats["files"])
            items.append("папка «%s» со всем содержимым: %s, размер %s"
                         % (raw, count_text, human_size(stats["size"])))
        else:
            items.append("файл «%s» (%s)" % (raw, human_size(stats["size"])))
    if items:
        return shorten("Будет удалено: " + "; ".join(items[:5]), 400)
    plain = humanize(text)
    return shorten("Будет удалено: " + (plain or "данные, названные в пункте"), 400)


def describe_critical(item, detail=None, cfg=None, room=None) -> dict:
    """Блок опасного действия (часть D): что / зачем / сохранено ли / если не / обратимо."""
    item = item if isinstance(item, dict) else {}
    detail = detail if isinstance(detail, dict) else {}
    text = _first(item.get("text"), item.get("title"), item.get("description"),
                  item.get("command"), item.get("label"))
    raw = item.get("raw") if isinstance(item.get("raw"), dict) else {}
    text = _first(text, raw.get("text"), raw.get("title"), raw.get("description"),
                  raw.get("command"), raw.get("label"))
    explicit_paths = []
    for key in ("paths", "files"):
        value = item.get(key)
        if isinstance(value, list):
            explicit_paths.extend(str(x) for x in value if str(x or "").strip())
    paths = explicit_paths or paths_of(text) or paths_of(raw.get("command"))
    cwd = _first(item.get("cwd"), item.get("workspace"), detail.get("project_dir"),
                 detail.get("workspace")) or None
    saved_override = item.get("saved") if isinstance(item.get("saved"), dict) else None
    saved = dict(saved_override) if saved_override is not None else check_saved(paths, cwd=cwd)
    saved.setdefault("ok", False)
    saved.setdefault("text", "НЕ нашёл копии")
    why = humanize(_first(item.get("why"), item.get("reason"), item.get("purpose"),
                          (item.get("explain") or {}).get("why") if isinstance(item.get("explain"), dict) else ""))
    if not why:
        why = "чтобы убрать лишнее и освободить место для работы"
    if_not = humanize(_first(item.get("if_not"), item.get("if_not_delete"), item.get("consequence")))
    if not if_not:
        if_not = "ничего не изменится: файлы останутся на месте, но будут занимать место"
    reversible = item.get("reversible")
    if reversible is None:
        reversible = False if (paths or re.search(r"(?i)удал|снести|стереть|опублик", text)) else True
    what = humanize(_first(item.get("what_removed"), item.get("what")))
    if not what:
        what = _what_will_be_removed(paths, text, cwd)
    else:
        what = shorten(humanize(what), 400)
    ok = bool(saved.get("ok"))
    result = {
        "what": what,
        "why": shorten(why, 300),
        "saved": {"ok": ok, "checked": int(saved.get("checked") or len(paths)),
                  "found": list(saved.get("found") or []),
                  "text": str(saved.get("text") or ("сохранено" if ok else "НЕ нашёл копии"))},
        "if_not": shorten(if_not, 300),
        "reversible": bool(reversible),
        "reversible_text": "да, можно вернуть" if reversible else "нет, вернуть будет нельзя",
        "paths": paths,
        "label": "сохранено" if ok else "копии не нашёл",
        "tone": "ok" if ok else "danger",
        "blocked": not ok,
        "consent_disabled": not ok,
        "offer": "" if ok else "сначала сохранить",
        "offer_action": "" if ok else "save_first",
    }
    return result


def describe_critical_for_view(item, detail=None, cfg=None, room=None) -> dict:
    """То же, но для уже размеченного пункта: не теряет важность и текст."""
    return describe_critical(item, detail, cfg=cfg, room=room)


def describe_detail(detail, cfg=None, room=None) -> int:
    """Проставить описания по важности всем открытым пунктам детали (часть E).

    Возвращает число описанных пунктов. Ничего не пишет; повторный вызов не
    меняет уже готовое описание (кроме пересчёта при смене важности).
    """
    if not isinstance(detail, dict):
        return 0
    done = 0
    seen = set()

    def apply(kind, item):
        nonlocal done
        if not isinstance(item, dict) or id(item) in seen:
            return
        ident = str(item.get("id") or item.get("card_id") or "")
        imp = item.get("importance") if isinstance(item.get("importance"), dict) else {}
        level = str(imp.get("level") or "medium")
        if imp or ident:
            desc = describe_item(kind, item, level, detail, cfg=cfg, room=room)
            item["description_plain"] = desc
            item["lines"] = desc.get("lines") or []
            item["detail_mode"] = bool(desc.get("detail_mode"))
            item["readable_issues"] = desc.get("readable_issues") or []
            if desc.get("critical"):
                item["critical_plain"] = desc["critical"]
                item["consent_disabled"] = bool(desc["critical"].get("consent_disabled"))
            seen.add(id(item))
            done += 1

    for key, kind in (("open_questions", "question"), ("questions_open", "question"),
                      ("next_steps", "step"), ("decisions", "decision"),
                      ("approvals", "approval"), ("blocked_waiting", "blocked"),
                      ("needs_you_items", "blocked"), ("limits", "blocked")):
        rows = detail.get(key)
        if isinstance(rows, list):
            for row in rows:
                apply(kind, row)
    for node in (detail.get("tree") or []) + (detail.get("subtasks") or []):
        if isinstance(node, dict) and isinstance(node.get("importance"), dict):
            apply("blocked" if str(node.get("status") or "") == "blocked" else "step", node)
    return done


def usage_note() -> str:
    """Подсказка для счётчиков интерфейса (локальные, наружу не уходят)."""
    return "Счётчики раскрытий хранятся только в этом браузере и никуда не отправляются."


__all__ = ["JARGON", "LIMITS", "DETAIL_LEVELS", "humanize", "words_of", "sentences_of",
           "readability_issues", "shorten", "compress_sentence", "describe_item",
           "paths_of", "check_saved", "describe_critical", "describe_critical_for_view",
           "describe_detail", "human_size", "usage_note", "EMPTY_OUTCOMES"]
