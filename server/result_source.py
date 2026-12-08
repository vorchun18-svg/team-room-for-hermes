# -*- coding: utf-8 -*-
"""Источник отчёта — РЕЗУЛЬТАТ задачи, а не ход работы (волна 35, Д85; K1/K2).

Зачем
-----
Интерактивный отчёт строился по процессу: решения, этапы, карточки («Кто чем
занят»), вопросы, файлы. Ход работы человек и так видит в Hermes, а отчёт должен
раскрывать САМ РЕЗУЛЬТАТ. Здесь одно место, которое решает, ЧТО считать
результатом задачи, и отдаёт текст для сборки отчёта.

Порядок (решение Михаила, окончательный)
----------------------------------------
1. Строка «Что будет результатом» в ТЗ (блок ``tz.result``, контракт K1):
   ``{kind: document|answer|changes|action, what, path?}``. Если есть ``path`` —
   читаем файл ТОЛЬКО из разрешённых папок (``reports.report_path``, как
   ``from_markdown``). Нет пути или файл не прочитался — берём ``what`` + свод.
2. Чистый ключевой файл из «Картины результата» (``picture.key_files``,
   ``clean != false``) — первый читаемый из разрешённых папок.
3. Итоговый свод задачи (``detail.synthesis.text_md``).

Ничего из этого нет — ``state='ask'``: система СПРАШИВАЕТ человека «Что считать
результатом этой задачи?» и показывает кандидатов. Отчёт по процессу не
строится никогда: решения, этапы, вопросы, карточки и расход результатом НЕ
считаются.

Выбор человека (override)
-------------------------
Лежит отдельно от ТЗ: ``data/state/reports-built/<room>/<task>.source.json``::

    {"rid": "t_…", "room": "cafe", "kind": "spec|file|svod", "path": "C:/…",
     "label": "…", "at": 1797000000}

Он перекрывает порядок выше и переживает перечитывание задачи. Кнопка «Это не
тот результат» на клиенте зовёт ``report_set_source`` → этот файл.

Данные вымышленные (кофейня, химчистка, грузоперевозки). Модели не вызываются.
"""
from __future__ import annotations

import hashlib
import re
import time
from pathlib import Path

try:                                   # пакетный и «плоский» импорт
    from . import statefiles as sf
    from . import reports as reports_mod
except ImportError:                    # pragma: no cover
    import statefiles as sf            # type: ignore
    import reports as reports_mod      # type: ignore

#: Виды результата (K1): документ/файл, ответ/вывод, набор изменений, действие.
RESULT_KINDS = ("document", "answer", "changes", "action")
KIND_RU = {"document": "документ", "answer": "ответ", "changes": "изменения",
           "action": "действие"}
#: Откуда взят текст результата (контракт ответа GET …/report).
SOURCE_KINDS = ("spec", "file", "svod")
#: Что человек написал сам, когда система спросила «Что считать результатом?».
ASK_TEXT = "Что считать результатом этой задачи?"
ASK_HINT = ("Отчёт строится по результату, а не по ходу работы. Напишите одной-двумя "
            "фразами, что считать результатом, или выберите источник из списка.")

MAX_FILE_BYTES = 2 * 1024 * 1024      # как у импорта Markdown (reports/routes)
MAX_TEXT = 200000
MAX_WHAT = 600
MAX_LABEL = 200
MAX_PATH = 600

#: Служебные каталоги/файлы приложения: это НЕ результат задачи. Журнал, состояние
#: и логи могут содержать личные данные и ход работы — в отчёт они не попадают и
#: человеку как кандидаты не предлагаются.
SERVICE_DIRS = ("state", "logs", "backups", "tmp", "run", "stt-recordings", "cache")
SERVICE_NAMES = ("guard.json", "requests.json", "journal.jsonl", "state.json",
                 "rooms.json", "board.json", "config.json")
SERVICE_EXT = (".log", ".jsonl", ".db", ".sqlite", ".sqlite3", ".pid")


_ID_RE = re.compile(r"[^0-9A-Za-z._-]+")
_WS = re.compile(r"\s+")

#: Слова-маркеры вида результата — только для эвристики, когда kind не задан.
KIND_MARKERS = {
    "changes": ("изменен", "доработ", "исправ", "обновлен", "обновлён", "что умеет",
                "как проверить", "затрон", "релиз", "сборк", "патч"),
    "action": ("отправ", "позвон", "оплат", "письм", "встреч", "поручен", "договорил",
               "кому", "адресат", "получател"),
    "answer": ("вывод", "вариант", "почему", "решени", "ответ", "сравнен", "риск",
               "рекоменд", "итог"),
    "document": ("документ", "раздел", "состав", "требован", "связи", "структура",
                 "содержани", "тз", "регламент", "инструкц"),
}


# ---------------------------------------------------------------- помощники
def _now() -> int:
    return int(time.time())


def _text(value, limit: int = 0) -> str:
    """Строка из чего угодно: одна строка, без NUL, не длиннее ``limit``."""
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, (int, float)):
        value = str(value)
    if not isinstance(value, str):
        return ""
    clean = _WS.sub(" ", value.replace("\x00", " ")).strip()
    if limit and len(clean) > limit:
        clean = clean[: max(1, limit - 1)].rstrip() + "…"
    return clean


def _block(value, limit: int = 0) -> str:
    """Многострочный текст результата: разметка и списки сохраняются."""
    if not isinstance(value, str):
        return _text(value, limit)
    text = value.replace("\x00", " ").replace("\r\n", "\n").replace("\r", "\n")
    lines, blank = [], 0
    for line in text.split("\n"):
        line = line.rstrip()
        if not line.strip():
            blank += 1
            if blank > 2:
                continue
        else:
            blank = 0
        lines.append(line)
    clean = "\n".join(lines).strip()
    if limit and len(clean) > limit:
        clean = clean[: max(1, limit - 1)].rstrip() + "…"
    return clean


def _safe_id(value) -> str:
    return _ID_RE.sub("-", str(value or "")).strip("-")[:80] or "room"


def _hash(text: str) -> str:
    return hashlib.sha1(str(text or "").encode("utf-8")).hexdigest()[:12]


# ---------------------------------------------------------------- пути выбора
def built_dir(cfg, room) -> Path:
    """Каталог построенных отчётов и выбора источника: ``<data>/state/reports-built/<room>``."""
    state = getattr(cfg, "state_dir", None) or (Path(cfg.data_dir) / "state")
    return Path(state) / "reports-built" / _safe_id(room)


def built_path(cfg, room, rid) -> Path:
    return built_dir(cfg, room) / ("%s.json" % _safe_id(rid))


def source_path(cfg, room, rid) -> Path:
    """Файл выбора человека: ``<task>.source.json`` (рядом с построенным отчётом)."""
    return built_dir(cfg, room) / ("%s.source.json" % _safe_id(rid))


def load_override(cfg, room, rid) -> dict | None:
    """Выбор человека (override) или None. Битый файл — None, а не ошибка."""
    if cfg is None or not room or not rid:
        return None
    data = sf.read_json(source_path(cfg, room, rid), None)
    if not isinstance(data, dict):
        return None
    kind = _text(data.get("kind"), 20).lower()
    if kind not in SOURCE_KINDS + ("text",):
        return None
    out = {"kind": kind, "path": _text(data.get("path"), MAX_PATH),
           "label": _text(data.get("label"), MAX_LABEL),
           "text": str(data.get("text") or "")[:MAX_TEXT],
           "at": int(data.get("at") or 0)}
    if not out["path"] and not out["label"] and not out["text"] and kind != "svod":
        return None
    return out


def save_override(cfg, room, rid, kind: str, path=None, label="", text="") -> dict:
    """Запомнить выбор человека. Пишет ТОЛЬКО файл выбора, ТЗ не меняет."""
    kind = _text(kind, 20).lower()
    if kind not in SOURCE_KINDS + ("text",):
        raise ValueError("Источник бывает: строка ТЗ (spec), файл (file) или свод (svod)")
    payload = {"rid": str(rid), "room": str(room), "kind": kind,
               "path": _text(path, MAX_PATH), "label": _text(label, MAX_LABEL),
               "text": str(text or "")[:MAX_TEXT], "at": _now()}
    target = source_path(cfg, room, rid)
    with sf.lock_for(target):
        target.parent.mkdir(parents=True, exist_ok=True)
        sf.write_json_atomic(target, payload)
    return payload


def clear_override(cfg, room, rid) -> bool:
    """Забыть выбор человека (вернуться к обычному порядку). Нет файла — False."""
    target = source_path(cfg, room, rid)
    try:
        if target.is_file():
            target.unlink()
            return True
    except OSError:
        pass
    return False


# ---------------------------------------------------------------- ТЗ (K1)
def result_of(detail) -> dict | None:
    """Строка «Что будет результатом» из ТЗ в детали задачи (K1) или None."""
    spec = detail.get("spec") if isinstance(detail, dict) else None
    raw = spec.get("result") if isinstance(spec, dict) else None
    if isinstance(raw, str):
        raw = {"what": raw}
    if not isinstance(raw, dict):
        return None
    what = _block(raw.get("what"), MAX_WHAT)
    path = _text(raw.get("path"), MAX_PATH)
    if not what and not path:
        return None
    kind = _text(raw.get("kind"), 20).lower()
    return {"kind": kind if kind in RESULT_KINDS else "",
            "what": what, "path": path,
            "status": _text(raw.get("status"), 20).lower() or "proposed",
            "source": _text(raw.get("source"), 20).lower() or "lead"}


def _svod(detail) -> dict:
    """Итоговый свод задачи: текст и признак готовности."""
    synth = detail.get("synthesis") if isinstance(detail, dict) else None
    if not isinstance(synth, dict):
        return {"state": "none", "text": ""}
    text = str(synth.get("text_md") or synth.get("text") or "").strip()
    state = _text(synth.get("state"), 30) or ("ready" if text else "none")
    return {"state": state, "text": text[:MAX_TEXT],
            "version": int(synth.get("version") or 0)}


# ---------------------------------------------------------------- файлы
def is_service_path(cfg, path) -> bool:
    """Путь — служебный файл приложения внутри ``data/`` (журнал, состояние, лог)."""
    if cfg is None or not path:
        return False
    try:
        target = Path(str(path)).resolve(strict=False)
        data = Path(cfg.data_dir).resolve(strict=False)
    except (OSError, ValueError, RuntimeError):
        return False
    try:
        rel = target.relative_to(data)
    except ValueError:
        return False
    parts = [part.lower() for part in rel.parts]
    if any(part in SERVICE_DIRS for part in parts[:-1]):
        return True
    if target.suffix.lower() in SERVICE_EXT:
        return True
    return target.name.lower() in SERVICE_NAMES


def file_clean(cfg, path, room=None) -> dict | None:
    """Чистота файла по правилам картины (``purity.check_file``): ``{clean, issues}``.

    ``None`` — проверить не удалось (нет настроек / файл вне разрешённых папок).
    Те же правила, что у ``picture.mark_key_files``: TODO, «черновик», «по
    замечанию» и т.п. — файл не результат.
    """
    if cfg is None or not path:
        return None
    try:
        try:
            from . import purity as purity_mod
        except ImportError:                        # pragma: no cover
            import purity as purity_mod            # type: ignore
        result = purity_mod.check_file(cfg, str(path), room=room)
    except Exception:                              # noqa: BLE001 — проверка вторична
        return None
    if not isinstance(result, dict) or result.get("clean") is None:
        return None
    return {"clean": bool(result.get("clean")),
            "issues": [str(item) for item in result.get("issues") or []][:5]}


def read_text(cfg, path) -> tuple:
    """(текст, resolved-путь, ошибка) — читает ТОЛЬКО разрешённые папки.

    Разрешённые папки — те же, что у ``from_markdown``/``reports.py``:
    ``data/reports``, каталог данных приложения и Vault (``reports.report_path``).
    Файл вне их, служебный файл приложения, больше 2 МБ или не читается —
    понятная причина, а не пустота.
    """
    raw = "" if path is None else str(path).strip()
    if not raw:
        return "", "", "путь к файлу не указан"
    if cfg is None:
        return "", "", "некуда читать файл: нет настроек приложения"
    found = reports_mod.report_path(cfg, raw)
    if found is None:
        return "", "", ("файл вне разрешённых папок (данные приложения и Vault) — "
                        "его нельзя считать результатом")
    if is_service_path(cfg, found):
        return "", str(found), ("служебный файл приложения (журнал, состояние или лог) — "
                                "это не результат задачи")
    try:
        if found.stat().st_size > MAX_FILE_BYTES:
            return "", str(found), "файл больше 2 МБ — отчёт из него не собираем"
        text = found.read_text(encoding="utf-8-sig", errors="replace")
    except OSError as exc:
        return "", str(found), "файл не читается: %s" % (exc.strerror or exc)
    return text[:MAX_TEXT], str(found), ""


# ---------------------------------------------------------------- вид результата
def kind_of(text: str, hint: str = "") -> str:
    """Вид результата: явная подсказка, иначе эвристика по тексту, иначе document.

    Детерминированная и дешёвая: считаем слова-маркеры и структуру (заголовки).
    Для «документа» решает наличие заголовков: у ответа и действия их обычно нет.
    """
    hint = _text(hint, 20).lower()
    if hint in RESULT_KINDS:
        return hint
    body = str(text or "")
    low = body.lower()
    headings = len(re.findall(r"(?m)^#{1,6}\s+\S", body))
    scores = {}
    for kind, words in KIND_MARKERS.items():
        scores[kind] = sum(low.count(word) for word in words)
    if headings >= 2 and scores.get("document", 0) >= 1:
        return "document"
    best = max(scores, key=lambda k: (scores[k], k == "document"))
    if scores.get(best, 0) >= 2:
        return best
    if scores.get(best, 0) == 1 and best in ("changes", "action") and headings >= 2:
        return best
    return "document" if headings >= 2 else "answer"


# ---------------------------------------------------------------- кандидаты
def candidates(detail, cfg=None, room=None) -> list:
    """Что человек может выбрать источником: файлы задачи и свод.

    Решения, этапы, вопросы, карточки и расход сюда не попадают никогда —
    это ход работы, а не результат. Служебные файлы приложения (журнал,
    состояние, логи) не предлагаются: это не результат задачи.
    """
    d = detail if isinstance(detail, dict) else {}
    out: list = []
    seen: set = set()
    spec = result_of(d)
    if spec and (spec["what"] or spec["path"]):
        out.append({"kind": "spec", "label": "Строка ТЗ «Что будет результатом»",
                    "path": spec.get("path") or None,
                    "note": spec["what"][:160]})
    picture = d.get("picture") if isinstance(d.get("picture"), dict) else {}
    for item in picture.get("key_files") or []:
        if not isinstance(item, dict):
            continue
        path = _text(item.get("path"), MAX_PATH)
        title = _text(item.get("title"), MAX_LABEL) or path.rsplit("/", 1)[-1]
        if not path or path in seen or is_service_path(cfg, path):
            continue
        seen.add(path)
        clean = item.get("clean")
        if not isinstance(clean, bool):
            checked = file_clean(cfg, path, room)
            clean = checked.get("clean") if checked else None
        out.append({"kind": "file", "label": title or "Файл результата", "path": path,
                    "note": "" if clean is not False else "в файле есть черновые пометки"})
    for item in d.get("artifacts") or []:
        if not isinstance(item, dict):
            continue
        path = _text(item.get("path"), MAX_PATH)
        title = _text(item.get("title"), MAX_LABEL) or path.rsplit("/", 1)[-1]
        if not path or path in seen or not title or is_service_path(cfg, path):
            continue
        if str(item.get("kind") or "") == "folder":
            continue
        seen.add(path)
        out.append({"kind": "file", "label": title, "path": path, "note": ""})
    svod = _svod(d)
    if svod["text"]:
        out.append({"kind": "svod", "label": "Итоговый свод задачи", "path": None,
                    "note": "свод v%d" % svod["version"] if svod["version"] else ""})
    return out[:20]


# ---------------------------------------------------------------- выбор
def _source(kind: str, label: str, path=None, **extra) -> dict:
    out = {"kind": kind, "label": _text(label, MAX_LABEL),
           "path": _text(path, MAX_PATH) or None}
    out.update(extra)
    return out


def _ready(kind: str, source: dict, text: str, result_kind: str, **extra) -> dict:
    out = {"state": "ready", "source": source, "text": text,
           "kind": result_kind if result_kind in RESULT_KINDS else "document",
           "hash": _hash(text), "question": None, "warning": "", "by": "app"}
    if isinstance(source.get("clean"), bool):
        out["clean"] = source["clean"]
    out.update(extra)
    return out


def _ask(detail, warning: str = "", cfg=None, room=None, **extra) -> dict:
    out = {"state": "ask", "source": None, "text": "", "kind": "",
           "hash": "", "by": "app", "warning": warning,
           "question": {"text": ASK_TEXT, "hint": ASK_HINT,
                        "candidates": candidates(detail, cfg=cfg, room=room)}}
    out.update(extra)
    return out


def resolve(detail, cfg=None, room=None, rid=None, override=None) -> dict:
    """Что считать результатом задачи → ``{state, source, text, kind, question}``.

    ``state='ready'`` — текст результата найден; ``state='ask'`` — результата нет
    или он не читается, нужно спросить человека. Порядок: выбор человека →
    строка ТЗ → чистый ключевой файл картины → итоговый свод. Решения, этапы,
    вопросы, карточки и расход результатом не считаются никогда.
    """
    d = detail if isinstance(detail, dict) else {}
    room_id = str(room or d.get("room") or "")
    rid = str(rid or d.get("id") or "")
    warning = ""
    if override is None and cfg is not None and room_id and rid:
        override = load_override(cfg, room_id, rid)
    if isinstance(override, dict) and override:
        chosen = _resolve_choice(override, d, cfg)
        if chosen is not None:
            return chosen
        warning = "Выбранный источник больше не читается — показываю результат по обычному порядку."

    # 1. Строка «Что будет результатом» в ТЗ (K1).
    spec = result_of(d)
    if spec:
        label = "Строка ТЗ «Что будет результатом»"
        if spec["path"]:
            text, found, err = read_text(cfg, spec["path"])
            if text.strip():
                checked = file_clean(cfg, found or spec["path"], room_id)
                clean = checked.get("clean") if checked else None
                if clean is False:
                    warning = ((warning + " ") if warning else "") + (
                        "В файле из строки ТЗ есть черновые пометки — отчёт построен по нему.")
                return _ready("spec", _source("spec", label, found or spec["path"],
                                              status=spec["status"], clean=clean), text,
                              kind_of(text, spec["kind"]), warning=warning)
            warning = ((warning + " ") if warning else "") + (
                "Файл результата не прочитан (%s) — показываю описание из ТЗ и свод." % err)
        svod = _svod(d)
        text = "\n\n".join(part for part in (spec["what"], svod["text"]) if part.strip())
        if text.strip():
            return _ready("spec", _source("spec", label, None, status=spec["status"]),
                          text, kind_of(spec["what"] or text, spec["kind"]),
                          warning=warning)
        warning = ((warning + " ") if warning else "") + (
            "В строке ТЗ «Что будет результатом» пусто.")

    # 2. Ключевые файлы из «Картины результата»: сначала чистые, потом наименее
    #    грязный. Чистота вычисляется здесь же (purity.check_file — те же правила,
    #    что у picture.mark_key_files): TODO и «черновик» в файле видно человеку.
    picture = d.get("picture") if isinstance(d.get("picture"), dict) else {}
    clean_files, unknown_files, dirty_files = [], [], []
    for item in picture.get("key_files") or []:
        if not isinstance(item, dict) or item.get("kind") == "folder":
            continue
        path = _text(item.get("path"), MAX_PATH)
        if not path or is_service_path(cfg, path):
            continue
        title = _text(item.get("title"), MAX_LABEL) or path.rsplit("/", 1)[-1]
        clean = item.get("clean")
        issues = [str(issue) for issue in item.get("issues") or []][:5]
        if not isinstance(clean, bool):
            checked = file_clean(cfg, path, room_id)
            if checked:
                clean, issues = checked.get("clean"), checked.get("issues") or issues
        entry = {"path": path, "title": title, "clean": clean, "issues": issues}
        if clean is True:
            clean_files.append(entry)
        elif clean is False:
            dirty_files.append(entry)
        else:
            unknown_files.append(entry)
    dirty_files.sort(key=lambda item: len(item.get("issues") or []))
    for entry in clean_files + unknown_files + dirty_files:
        text, found, err = read_text(cfg, entry["path"])
        if text.strip():
            if entry.get("clean") is False:
                warning = ((warning + " ") if warning else "") + (
                    "В файле есть черновые пометки (%s) — показываю отчёт по нему как "
                    "по наименее черновому." % "; ".join(entry.get("issues") or [])[:200])
            source = _source("file", entry["title"] or "Ключевой файл", found or entry["path"],
                             clean=entry.get("clean"))
            return _ready("file", source, text, kind_of(text), warning=warning)
        if err:
            warning = ((warning + " ") if warning else "") + "Ключевой файл не прочитан: %s" % err

    # 3. Итоговый свод задачи.
    svod = _svod(d)
    if svod["text"].strip():
        return _ready("svod", _source("svod", "Итоговый свод задачи", None,
                                      version=svod["version"]),
                      svod["text"], kind_of(svod["text"]), warning=warning)

    # 4. Ничего нет — спрашиваем человека, отчёт не строим.
    return _ask(d, warning=warning, cfg=cfg, room=room_id)


def _resolve_choice(choice: dict, detail: dict, cfg) -> dict | None:
    """Разобрать выбор человека: строка ТЗ, файл или свод. Не вышло — None."""
    kind = str(choice.get("kind") or "")
    warning = ""
    if kind == "text":
        text = str(choice.get("text") or "").strip()
        if not text:
            return None
        label = _text(choice.get("label"), MAX_LABEL) or "Ваш ответ — что считать результатом"
        return _ready("spec", _source("spec", label, None, status="agreed"),
                      text, kind_of(text), by="human")
    if kind == "spec":
        spec = result_of(detail)
        if not spec:
            return None
        if spec["path"]:
            text, found, err = read_text(cfg, spec["path"])
            if text.strip():
                checked = file_clean(cfg, found or spec["path"])
                clean = checked.get("clean") if checked else None
                return _ready("spec", _source("spec", "Строка ТЗ «Что будет результатом»",
                                              found or spec["path"], status=spec["status"],
                                              clean=clean),
                              text, kind_of(text, spec["kind"]), by="human")
            warning = "Файл из ТЗ не прочитан (%s)." % err
        svod = _svod(detail)
        text = "\n\n".join(part for part in (spec["what"], svod["text"]) if part.strip())
        if not text.strip():
            return None
        return _ready("spec", _source("spec", "Строка ТЗ «Что будет результатом»", None,
                                      status=spec["status"]),
                      text, kind_of(spec["what"] or text, spec["kind"]),
                      warning=warning, by="human")
    if kind == "file":
        path = _text(choice.get("path"), MAX_PATH)
        text, found, err = read_text(cfg, path)
        if not text.strip():
            return None
        label = _text(choice.get("label"), MAX_LABEL) or Path(found or path).name
        checked = file_clean(cfg, found or path)
        clean = checked.get("clean") if checked else None
        warning = ""
        if clean is False:
            warning = "В файле есть черновые пометки — вы выбрали его сами."
        return _ready("file", _source("file", label, found or path, clean=clean),
                      text, kind_of(text), warning=warning, by="human")
    if kind == "svod":
        svod = _svod(detail)
        if not svod["text"].strip():
            return None
        return _ready("svod", _source("svod", _text(choice.get("label"), MAX_LABEL)
                                      or "Итоговый свод задачи", None,
                                      version=svod["version"]),
                      svod["text"], kind_of(svod["text"]), by="human")
    return None


def check_choice(detail, cfg, kind: str, path=None, label="") -> dict:
    """Проверить выбор человека ДО сохранения. Ошибка — ValueError по-русски."""
    kind = _text(kind, 20).lower()
    if kind not in SOURCE_KINDS:
        raise ValueError("Источник бывает: строка ТЗ (spec), файл (file) или свод (svod)")
    if kind == "file":
        raw = _text(path, MAX_PATH)
        if not raw:
            raise ValueError("Укажите файл результата: поле path")
        text, _found, err = read_text(cfg, raw)
        if not text.strip():
            raise ValueError(err or "Файл пуст — результата в нём нет")
    if kind == "spec":
        if not result_of(detail):
            raise ValueError("В ТЗ нет строки «Что будет результатом» — её сначала "
                             "должен написать руководитель")
    if kind == "svod":
        if not _svod(detail)["text"].strip():
            raise ValueError("Итогового свода у задачи ещё нет — выберите файл или ТЗ")
    return {"kind": kind, "path": _text(path, MAX_PATH), "label": _text(label, MAX_LABEL)}


__all__ = ["RESULT_KINDS", "KIND_RU", "SOURCE_KINDS", "ASK_TEXT", "ASK_HINT",
           "built_dir", "built_path", "source_path", "load_override", "save_override",
           "clear_override", "result_of", "read_text", "kind_of", "candidates",
           "resolve", "check_choice", "is_service_path", "file_clean"]
