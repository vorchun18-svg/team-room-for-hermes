"""Чистота итоговых файлов (волна 33, пакет S2; дефект 64, ТЗ продукта п.6).

Зачем
-----
Итоговый файл — то, что человек передаёт дальше. В нём не должно быть хода
обсуждения: «предложил агент», «потом отвергли», «в версии 3 заменили», «TODO»,
«draft:». Споры и отвергнутые варианты живут в журнале, отдельным файлом.

Что здесь есть
--------------
* ``check_text(text)`` — поиск маркеров хода обсуждения: ``{ok, issues: [{marker,
  line, excerpt}]}``. Проверка СОВЕТУЮЩАЯ: она ничего не блокирует, интерфейс
  показывает значок «в файле есть ход обсуждения».
* ``check_structure(text, siblings)`` — такая же советующая проверка структуры:
  есть ли заголовок и цель, не дублирует ли файл другой итоговый файл (по
  тексту и по схожести слов).
* ``check_file(cfg, path)`` — то же для файла ИЗ РАЗРЕШЁННЫХ каталогов: путь
  проверяется ``config.path_allowed`` (белые корни комнаты, чёрный список имён,
  разрешённые расширения), размер берётся у самого файла. Файл вне каталогов не
  читается вовсе — честный отказ, а не «чисто».
* Кэш по (путь, mtime, размер): страница задачи опрашивается каждые 5 с, читать
  одни и те же файлы заново незачем.

Чего здесь нет
---------------
* Ни одной модели и ни одной записи: только чтение текста.
* Нет «приговора»: ``clean: None`` значит «не проверено» (нет файла, не текст,
  вне разрешённых каталогов) — это не то же самое, что «чисто».
"""
from __future__ import annotations

import hashlib
import re
import time
from pathlib import Path
from typing import Any

try:  # пакетный и «плоский» импорт
    from .config import path_allowed, room_roots
except ImportError:  # pragma: no cover
    from config import path_allowed, room_roots  # type: ignore

#: Предел чтения одного файла: итоговый файл — документ, а не база данных.
MAX_READ = 1_500_000
#: Сколько замечаний отдаём: человеку хватает значка и первых строк.
MAX_ISSUES = 60
#: Длина выдержки из строки.
EXCERPT = 180

TEXT_EXTS = frozenset({".md", ".markdown", ".txt", ".json", ".csv", ".tsv", ".py", ".js",
                       ".mjs", ".ts", ".html", ".htm", ".css", ".yml", ".yaml", ".toml",
                       ".ini", ".cfg", ".sql", ".rst", ".svg"})

#: Слова, которые прямо называют участника обсуждения. Нужны там, где сам маркер
#: («возражал») — обычное слово деловой прозы: «при отсутствии возражений сторон».
_PEOPLE = r"(?:агент|исполнител|критик|руководител|модел)\w*"

#: Маркеры хода обсуждения: (подпись для человека, регулярное выражение).
#: Русские и английские — своды и файлы пишут на обоих.
MARKERS: tuple[tuple[str, re.Pattern], ...] = (
    ("предложил агент",
     re.compile(r"(?:\bпредложил\w*\s+(?:это\s+)?(?:агент|исполнител|критик|руководител)\w*"
                r"|\b(?:агент|исполнител|критик|руководител)\w*\s+предложил\w*)", re.I)),
    ("модель предложила",
     re.compile(r"(?:\bмодел\w*|\bии\b|\bискусственн\w*\s+интеллект\w*)\s+"
                r"(?:сам[аи]?\s+)?предложил\w*", re.I)),
    ("предложено агентом",
     re.compile(r"\bпредложен\w*\s+(?:агентом|критиком|исполнителем|моделью)\b", re.I)),
    ("отвергнут вариант",
     re.compile(r"\bотверг(?:ли|нут|нута|нуто|нуты)\b", re.I)),
    ("вариант отклонили",
     re.compile(r"(?:\b(?:вариант|предложени|редакци|формулировк|верси|правк|пункт|абзац)\w*"
                r"[^.\n]{0,60}\bотклонил\w*"
                r"|\bотклонил\w*[^.\n]{0,60}"
                r"\b(?:вариант|предложени|редакци|формулировк|правк)\w*)", re.I)),
    ("возражал",
     # Только рядом с участником: «критик возражал» — ход обсуждения,
     # «при отсутствии возражений сторон» — обычная деловая формула.
     re.compile(r"(?:%s[^.\n]{0,80}\bвозраж\w*|\bвозраж\w*[^.\n]{0,80}%s)" % (_PEOPLE, _PEOPLE),
                re.I)),
    ("в версии N заменили",
     re.compile(r"\bв\s+верси\w*\s+\d+\s+(?:заменил\w*|исправил\w*|поправил\w*|поменял\w*"
                r"|переписал\w*|убрал\w*)", re.I)),
    ("в первой версии был другой",
     re.compile(r"\bв\s+(?:первой|первоначальной|предыдущей|ранней|старой)\s+верси\w*", re.I)),
    ("в версии N было иначе",
     re.compile(r"\bв\s+верси\w*\s+\d+\s+(?:был|была|было|были|стоял\w*|писал\w*|шло|шёл)\b",
                re.I)),
    ("по замечанию",
     re.compile(r"\bпо\s+замечани\w*", re.I)),
    ("черновик",
     re.compile(r"\bчерновик\w*|\(\s*не\s+финальн\w*\s*\)", re.I)),
    ("правки после обсуждения",
     re.compile(r"\bпосле\s+(?:долгого\s+)?обсуждени\w*"
                r"|\bправк\w*\s+(?:внесен|внесли|внесены)\w*", re.I)),
    ("обсуждение показало",
     re.compile(r"\bобсуждени\w*\s+показал\w*", re.I)),
    ("ход обсуждения",
     re.compile(r"\bход\s+обсуждени\w*", re.I)),
    ("спор агентов",
     re.compile(r"\b(?:спор|споры|спорили)\s+(?:агентов|команды|исполнителей)\b", re.I)),
    ("TODO", re.compile(r"\bTODO\b")),
    ("FIXME", re.compile(r"\bFIXME\b")),
    ("TBD", re.compile(r"\bTBD\b")),
    ("draft:", re.compile(r"(?:^|[\s(\[])(?:draft|черновик)\s*:", re.I)),
    ("rejected option",
     re.compile(r"\brejected\s+(?:option|variant|alternative)s?\b", re.I)),
    ("agent suggested",
     re.compile(r"\b(?:an?\s+)?(?:agent|assistant|critic)\s+suggested\b", re.I)),
    ("was rejected",
     re.compile(r"\bwas\s+rejected\b", re.I)),
)

#: Заголовок файла: строка «# Название» (ATX) или подчёркивание под ней (setext).
_HEADING_RE = re.compile(r"(?m)^\s{0,3}#{1,6}\s+\S|^\s{0,3}\S.{0,200}\n\s{0,3}(?:=+|-{3,})\s*$")
#: Цель: строка «Цель: …» или раздел «## Цель».
_GOAL_RE = re.compile(r"(?im)^\s{0,3}(?:#{1,6}\s*)?(?:цель|цели|назначение)\b\s*[:.\-—]?")
_WORD_RE = re.compile(r"[а-яёa-z]{4,}", re.I)

_cache: dict[tuple, dict] = {}
_CACHE_MAX = 64


def _excerpt(line: str, start: int = 0) -> str:
    """Кусок строки вокруг находки: человек должен увидеть место, а не весь абзац."""
    text = " ".join(str(line or "").split())
    if len(text) <= EXCERPT:
        return text
    left = max(0, start - EXCERPT // 3)
    piece = text[left:left + EXCERPT].strip()
    return ("…" if left else "") + piece + ("…" if left + EXCERPT < len(text) else "")


def check_text(text: Any) -> dict:
    """Маркеры хода обсуждения в тексте: ``{ok, issues: [{marker, line, excerpt}]}``.

    ``ok`` — маркеров нет. Проверка советующая: решение принимает человек.
    """
    if not isinstance(text, str) or not text.strip():
        return {"ok": True, "issues": [], "checked": 0}
    issues: list[dict] = []
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        for label, pattern in MARKERS:
            found = pattern.search(line)
            if not found:
                continue
            issues.append({"marker": label, "line": number,
                           "excerpt": _excerpt(line, found.start())})
            if len(issues) >= MAX_ISSUES:
                return {"ok": False, "issues": issues, "checked": len(lines)}
    return {"ok": not issues, "issues": issues, "checked": len(lines)}


def _fingerprint(text: Any) -> str:
    """Отпечаток текста без различий в пробелах — «тот же файл» по хешу."""
    normalized = " ".join(str(text or "").split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _tokens(text: Any) -> set:
    """Слова от четырёх букв — грубая, но устойчивая мера схожести двух текстов."""
    return {word.lower().replace("ё", "е") for word in _WORD_RE.findall(str(text or ""))}


def _similarity(left: set, right: set) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / float(len(left | right))


def check_structure(text: Any, siblings=None) -> dict:
    """Советующая проверка СТРУКТУРЫ итогового файла (P2-6, ТЗ п.6).

    Итоговый файл человек передаёт дальше, поэтому у него должны быть заголовок
    и цель, а сам файл не должен быть копией другого итогового файла. Проверка
    ничего не блокирует: ``{ok, issues: [{code, message, path?}]}``.

    ``siblings`` — другие итоговые файлы ``[{path, text}]`` (или пары
    ``(path, text)``): дубль ищем по совпадению слов (Жаккар ≥ 0.9) и по
    одинаковому отпечатку текста. Сравнение лёгкое: без моделей и без чтения
    чужих каталогов — тексты уже проверены вызывающим.
    """
    raw = str(text or "")
    issues: list[dict] = []
    if raw.strip():
        if not _HEADING_RE.search(raw):
            issues.append({"code": "no_heading",
                           "message": "Нет заголовка: начните файл строкой «# Название»."})
        if not _GOAL_RE.search(raw):
            issues.append({"code": "no_goal",
                           "message": "Нет цели: добавьте строку «Цель: …» или раздел «## Цель»."})
    own = _tokens(raw)
    own_hash = _fingerprint(raw)
    for sibling in siblings or []:
        if isinstance(sibling, dict):
            path, other = sibling.get("path") or "", sibling.get("text") or ""
        elif isinstance(sibling, (list, tuple)) and len(sibling) >= 2:
            path, other = sibling[0], sibling[1]
        else:
            continue
        if not str(other or "").strip():
            continue
        if _fingerprint(other) == own_hash:
            issues.append({"code": "duplicate", "path": str(path),
                           "message": "Тот же текст, что в другом итоговом файле «%s»."
                                      % (Path(str(path)).name or path)})
            continue
        score = _similarity(own, _tokens(other))
        if score >= 0.9:
            issues.append({"code": "duplicate", "path": str(path), "similarity": round(score, 2),
                           "message": "Почти копия другого итогового файла «%s» (совпадение %d%%)."
                                      % (Path(str(path)).name or path, round(score * 100))})
    return {"ok": not issues, "issues": issues}


def _decode(raw: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "cp1251"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def _roots(cfg, room) -> list:
    try:
        return room_roots(cfg, room) if room is not None else list(cfg.allowed_roots)
    except Exception:                              # noqa: BLE001 - корни вторичны
        return list(getattr(cfg, "allowed_roots", []) or [])


def _outside_reason(raw: str, roots) -> str:
    """Почему файл не проверен: нет файла в разрешённом каталоге или сам каталог чужой."""
    try:
        path = Path(raw)
        parent = path.parent.resolve()
        for root in roots or []:
            root_path = Path(root).resolve()
            if parent == root_path or root_path in parent.parents:
                if not path.exists():
                    return "файл не найден"
                return "файл не разрешён к проверке (имя или тип)"
    except (OSError, ValueError, RuntimeError):
        pass
    return "файл вне разрешённых каталогов — не проверялся"


def check_file(cfg, path, room=None, roots=None) -> dict:
    """Проверка одного файла. Вне разрешённых каталогов — не читаем.

    Возвращает ``{allowed, clean, size, issues: [str], details: [{marker, line,
    excerpt}], path, at}``. ``clean`` — ``True``/``False``/``None`` (не проверено).
    """
    raw = str(path or "").strip()
    base = {"path": raw, "allowed": False, "clean": None, "size": None,
            "issues": [], "details": [], "at": int(time.time())}
    if not raw:
        base["issues"] = ["путь не указан"]
        return base
    allowed_roots = roots if roots is not None else _roots(cfg, room)
    resolved = None
    try:
        resolved = path_allowed(cfg, raw, roots=allowed_roots)
    except Exception:                              # noqa: BLE001 - проверка путей не должна падать
        resolved = None
    if resolved is None:
        base["issues"] = [_outside_reason(raw, allowed_roots)]
        return base
    base["path"] = str(resolved)
    try:
        stat = resolved.stat()
    except OSError:
        base["allowed"] = True
        base["issues"] = ["файл не найден"]
        return base
    size = int(getattr(stat, "st_size", 0) or 0)
    base["size"] = size
    base["allowed"] = True
    if resolved.suffix.lower() not in TEXT_EXTS:
        base["issues"] = ["файл не текстовый — не проверялся"]
        return base
    key = (str(resolved), int(getattr(stat, "st_mtime_ns", 0) or 0), size)
    cached = _cache.get(key)
    if cached is not None:
        return dict(cached)
    try:
        with open(resolved, "rb") as handle:
            raw_bytes = handle.read(MAX_READ)
    except OSError as exc:
        base["issues"] = ["файл не прочитан: %s" % str(exc)[:120]]
        return base
    result = check_text(_decode(raw_bytes))
    out = {"path": str(resolved), "allowed": True, "clean": bool(result["ok"]),
           "size": size, "issues": [("%s — строка %s" % (item["marker"], item["line"]))
                                    for item in result["issues"][:8]],
           "details": result["issues"], "at": int(time.time())}
    if len(_cache) >= _CACHE_MAX:
        _cache.clear()
    _cache[key] = dict(out)
    return out


def check_paths(cfg, paths, room=None, roots=None) -> list[dict]:
    """Проверить несколько путей; пусто — пустой список (не ошибка)."""
    out: list[dict] = []
    for path in paths if isinstance(paths, (list, tuple)) else []:
        if isinstance(path, dict):
            path = path.get("path") or ""
        out.append(check_file(cfg, path, room=room, roots=roots))
    return out


def summarize(items) -> dict:
    """Сводка по проверке: сколько файлов, сколько чистых, сколько с замечаниями."""
    rows = [item for item in (items or []) if isinstance(item, dict)]
    return {"total": len(rows),
            "clean": len([r for r in rows if r.get("clean") is True]),
            "dirty": len([r for r in rows if r.get("clean") is False]),
            "unchecked": len([r for r in rows if r.get("clean") is None])}


def clear_cache() -> None:
    """Забыть кэш (тесты и смена файла без смены mtime)."""
    _cache.clear()
