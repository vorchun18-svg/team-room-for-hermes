"""ТЗ задачи и итоговая сверка (волна 33, пакет S1; дефекты 66, 67).

Зачем
-----
До работы руководитель составляет ТЗ: цель, результаты, пункты-критерии
готовности, — и план «кто что». Человек одобряет ТЗ и план ОДНИМ согласованием
(`spec_approve` = `plan_approve` волны 32): это одна рабочая сущность.
После сборки свода критик делает ВТОРОЙ проход — итоговую сверку по каждому
пункту ТЗ (`final_check`: выполнено / нет / частично + где лежит).

Источники (только чтение ленты, своих полей в карточках не заводим)
-------------------------------------------------------------------
* Блок ``tz`` в JSON-комментарии руководителя::

      {"tz": {"title": "…", "goal": "…", "results": ["…"],
              "result": {"kind": "document|answer|changes|action",
                         "what": "что именно получит человек", "path": "C:/…"},
              "items": [{"id": "i1", "text": "…"}],
              "reason": "почему новая версия", "simple": false}}

  ``result`` — строка «Что будет результатом» (W35-B, Д85): тип и что именно
  (документ/файл, ответ/вывод, набор изменений, действие), необязательный путь к
  файлу результата. Согласуется вместе с ТЗ: ``proposed`` до одобрения,
  ``agreed`` после; человек может задать её сам (``set_result``).

* Блок ``final_check`` в JSON-комментарии критика::

      {"final_check": {"items": [{"id": "i1", "verdict": "ok|no|partial",
                                  "where": "файл/раздел", "note": "…"}]}}

Приложение ВАЛИДИРУЕТ: id уникальны, пунктов ≤ 30, текст ≤ 300 знаков,
``simple: true`` — цель одной строкой без пунктов. Нарушения не роняют чтение:
лишние пункты усекаются, повторы id получают суффикс, длинный текст — «…».

Хранение::

    data/state/specs/<rid>.json     — версия, история, согласование, сверка
    data/state/specs/<rid>/v<N>.md  — текст каждой версии ТЗ (рядом, без коллизий)

Поля и действия — в ``docs/status/w33-s1-api.md`` (интегратор сольёт в API.md).
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from copy import deepcopy
from pathlib import Path

try:  # пакетный и «плоский» импорт (python server/app.py)
    from . import statefiles as sf
    from .app_common import AUTHOR_MAXIM as HUMAN_AUTHOR
except ImportError:  # pragma: no cover
    import statefiles as sf                          # type: ignore
    from app_common import AUTHOR_MAXIM as HUMAN_AUTHOR  # type: ignore

#: Состояния ТЗ (общий контракт K1).
SPEC_STATES = ("none", "draft", "discussing", "approved")
#: Статусы пункта-критерия (общий контракт K1).
ITEM_STATUSES = ("open", "done", "partial", "missing")
#: Вердикты итоговой сверки.
VERDICTS = ("ok", "no", "partial")
#: Состояния итоговой сверки.
FINAL_STATES = ("none", "queued", "passed", "partial", "failed")

MAX_ITEMS = 30
MAX_ITEM_TEXT = 300
MAX_TITLE = 200
MAX_GOAL = 600
MAX_RESULT_TEXT = 300
MAX_RESULTS = 12
MAX_TEXT = 2000
MAX_ATTACH = 20
MAX_HISTORY = 40
MAX_WHERE = 300
MAX_NOTE = 600
#: W35-B (Д85): строка «Что будет результатом» — тип и что именно.
RESULT_KINDS = ("document", "answer", "changes", "action")
RESULT_KIND_RU = {"document": "документ", "answer": "ответ", "changes": "изменения",
                  "action": "действие"}
RESULT_STATUSES = ("proposed", "agreed", "edited")
MAX_RESULT_WHAT = 600
MAX_RESULT_PATH = 600

#: Окно «одно нажатие — одно сообщение руководителю» (как у плана).
MSG_WINDOW_S = 60

_ID_RE = re.compile(r"[^0-9A-Za-z_-]+")
_JSON_FENCE_RE = re.compile(r"```[a-zA-Z]*\s*(\{.*?\})\s*```", re.S)


class SpecError(RuntimeError):
    """Отказ действия по ТЗ: русский текст + машинный код + HTTP-статус."""

    def __init__(self, message: str, code: str = "bad_request", http: int = 400,
                 detail: dict | None = None):
        super().__init__(message)
        self.code = str(code or "bad_request")
        self.message = str(message or "Действие невозможно")
        self.http = int(http or 400)
        self.detail = dict(detail or {})


# ---------------------------------------------------------------- помощники
def _now() -> int:
    return int(time.time())


def _room_id(room) -> str:
    return str((room or {}).get("id") or "") if isinstance(room, dict) else str(room or "")


def _board(room) -> str:
    return str((room or {}).get("board") or "") if isinstance(room, dict) else ""


def _text(value, limit: int = 0) -> str:
    """Строка из чего угодно, одна строка, без NUL, не длиннее `limit`."""
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, (int, float)):
        value = str(value)
    if not isinstance(value, str):
        return ""
    clean = " ".join(value.replace("\x00", " ").split())
    if limit and len(clean) > limit:
        clean = clean[: max(1, limit - 1)].rstrip() + "…"
    return clean


def _safe_rid(rid: str) -> str:
    return _ID_RE.sub("-", str(rid))[:40] or "root"


def _thread_mod():
    try:
        from . import thread as mod              # type: ignore
    except ImportError:                          # pragma: no cover
        import thread as mod                     # type: ignore
    return mod


def _plan_mod():
    try:
        from . import task_plan as mod           # type: ignore
    except ImportError:                          # pragma: no cover
        import task_plan as mod                  # type: ignore
    return mod


def _engine():
    try:
        from . import engine_write as mod        # type: ignore
    except ImportError:                          # pragma: no cover
        import engine_write as mod               # type: ignore
    return mod


# ---------------------------------------------------------------- пути
def specs_dir(cfg) -> Path:
    return Path(cfg.state_dir) / "specs"


def spec_path(cfg, rid: str) -> Path:
    return specs_dir(cfg) / ("%s.json" % _safe_rid(rid))


def version_path(cfg, rid: str, version: int) -> Path:
    return specs_dir(cfg) / _safe_rid(rid) / ("v%d.md" % max(1, int(version or 1)))


# ---------------------------------------------------------------- разбор источника
def _json_payload(text: str) -> dict | None:
    """Первый JSON-объект из текста: ограждённый ```json-блок или {...}."""
    raw = str(text or "")
    for fence in _JSON_FENCE_RE.finditer(raw):
        try:
            data = json.loads(fence.group(1))
        except ValueError:
            continue
        if isinstance(data, dict):
            return data
    start, end = raw.find("{"), raw.rfind("}")
    if start >= 0 and end > start:
        try:
            data = json.loads(raw[start:end + 1])
        except ValueError:
            return None
        if isinstance(data, dict):
            return data
    return None


def _comments(cfg, room, rid: str, thread=None) -> list:
    """Комментарии ленты без человека (блоки руководителя и критика)."""
    if isinstance(thread, list):
        items = thread
    else:
        try:
            items = _thread_mod().get_thread(cfg, rid, room=room, board=_board(room)) or []
        except Exception:                        # noqa: BLE001 - лента вторична для ТЗ
            items = []
    return [item for item in items if isinstance(item, dict)
            and str(item.get("author_kind") or "") != HUMAN_AUTHOR]


def _latest_block(cfg, room, rid: str, key: str, thread=None, meta=None) -> dict:
    """Последний блок `key`: JSON-комментарий, иначе metadata карточки (W33 P0-1)."""
    found = {"block": None, "at": 0, "comment_id": "", "author": ""}
    best = (0, 0)
    for item in _comments(cfg, room, rid, thread):
        payload = _json_payload(str(item.get("text") or ""))
        if not payload or not isinstance(payload.get(key), dict):
            continue
        if not payload.get(key):
            continue
        at = int(item.get("at") or 0)
        cid = str(item.get("id") or "")
        try:                                 # «c17» → 17: в ту же секунду позже = больше id
            order = int(re.sub(r"\D+", "", cid) or 0)
        except ValueError:
            order = 0
        if found["block"] is not None and (at, order) < best:
            continue
        best = (at, order)
        found = {"block": payload[key], "at": at, "comment_id": cid,
                 "author": _text(item.get("author"), 64)}
    if not isinstance(found.get("block"), dict):
        # W33 P0-1: руководитель кладёт блок в metadata карточки — это первый
        # источник; комментарий (если он есть) новее и уже выиграл выше.
        block = _meta_block(meta, key)
        if isinstance(block, dict):
            found = {"block": block, "at": 0, "comment_id": "", "author": ""}
    return found


def _meta_block(meta, key: str) -> dict | None:
    """Блок `key` из metadata карточки: `{key: {...}}` или `{"extra": {key: …}}`."""
    if not isinstance(meta, dict):
        return None
    block = meta.get(key)
    if isinstance(block, dict) and block:
        return block
    extra = meta.get("extra")
    if isinstance(extra, dict):
        block = extra.get(key)
        if isinstance(block, dict) and block:
            return block
    return None


# ---------------------------------------------------------------- форма ТЗ
def _norm_id(raw, index: int, used: set) -> str:
    """Уникальный id пункта: из блока или по порядку; повторы получают суффикс."""
    ident = _text(raw, 40) if isinstance(raw, str) else ""
    ident = _ID_RE.sub("-", ident).strip("-")
    if not ident:
        ident = "i%d" % index
    base, number = ident, 1
    while ident in used:
        number += 1
        ident = "%s-%d" % (base, number)
    used.add(ident)
    return ident


def _norm_items(raw, keep_text: bool = True) -> list[dict]:
    """Пункты-критерии: уникальные id, ≤30, текст ≤300; строки тоже принимаются."""
    out: list[dict] = []
    used: set = set()
    for index, item in enumerate(raw if isinstance(raw, list) else [], start=1):
        if isinstance(item, str):
            item_id, text = "", item
        elif isinstance(item, dict):
            item_id, text = item.get("id"), item.get("text") or item.get("title")
        else:
            continue
        text = _text(text, MAX_ITEM_TEXT)
        if not text:
            continue
        out.append({"id": _norm_id(item_id, index, used), "text": text})
        if len(out) >= MAX_ITEMS:
            break
    return out


def _norm_results(raw) -> list[str]:
    out = []
    for item in raw if isinstance(raw, list) else []:
        text = _text(item, MAX_RESULT_TEXT)
        if text:
            out.append(text)
        if len(out) >= MAX_RESULTS:
            break
    return out


def _block_text(value, limit: int) -> str:
    """Многострочный текст (строка «что будет результатом» может быть разметкой).

    В отличие от ``_text`` сохраняет переводы строк: руководитель может написать
    ответ или перечень прямо в строке результата, и отчёт разберёт его структуру.
    """
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, (int, float)):
        value = str(value)
    if not isinstance(value, str):
        return ""
    text = value.replace("\x00", " ").replace("\r\n", "\n").replace("\r", "\n")
    out, blank = [], 0
    for line in text.split("\n"):
        line = line.rstrip()
        if not line.strip():
            blank += 1
            if blank > 2:
                continue
        else:
            blank = 0
        out.append(line)
    clean = "\n".join(out).strip()
    if limit and len(clean) > limit:
        clean = clean[: max(1, limit - 1)].rstrip() + "…"
    return clean


def _norm_result(raw, status: str = "", source: str = "lead") -> dict | None:
    """Строка «Что будет результатом» → ``{kind, what, path, status, source, at}``.

    Принимает объект ``{kind, what, path}`` или просто строку. Пустая (нет ни
    ``what``, ни ``path``) — None: «руководитель не дал» — это не ошибка, а
    честное отсутствие (``spec.result_missing``).
    """
    if isinstance(raw, str) and raw.strip():
        raw = {"what": raw}
    if not isinstance(raw, dict):
        return None
    what = _block_text(raw.get("what") or raw.get("text") or raw.get("title"), MAX_RESULT_WHAT)
    path = _text(raw.get("path"), MAX_RESULT_PATH)
    if not what and not path:
        return None
    kind = _text(raw.get("kind"), 20).lower()
    if kind not in RESULT_KINDS:
        kind = ""
    state = _text(status or raw.get("status"), 20).lower()
    if state not in RESULT_STATUSES:
        state = "proposed"
    try:
        at = int(raw.get("at") or 0)
    except (TypeError, ValueError):
        at = 0
    return {"kind": kind, "what": what, "path": path, "status": state,
            "source": _text(raw.get("source"), 20).lower() or source, "at": at}


def _norm_tz(block: dict) -> dict:
    """Блок `tz` → чистая форма; `simple: true` — цель одной строкой, без пунктов."""
    block = block if isinstance(block, dict) else {}
    simple = bool(block.get("simple"))
    title = _text(block.get("title"), MAX_TITLE)
    goal = _text(block.get("goal") or block.get("purpose"), MAX_GOAL)
    results = [] if simple else _norm_results(block.get("results"))
    items = [] if simple else _norm_items(block.get("items"))
    reason = _text(block.get("reason"), MAX_TEXT)
    return {"title": title, "goal": goal, "results": results, "items": items,
            "result": _norm_result(block.get("result")),
            "reason": reason, "simple": simple}


def _signature(tz: dict) -> str:
    """Отпечаток блока ТЗ. Старые версии без `result` дают ПРЕЖНИЙ отпечаток.

    Иначе у всех существующих задач отпечаток изменился бы и версия ТЗ выросла
    на пустом месте (ложное «ТЗ не согласовано» после обновления).
    """
    payload = {"title": tz["title"], "goal": tz["goal"], "results": tz["results"],
               "items": [{"id": i["id"], "text": i["text"]} for i in tz["items"]],
               "simple": tz["simple"]}
    base = hashlib.sha1(json.dumps(payload, ensure_ascii=False, sort_keys=True)
                        .encode("utf-8")).hexdigest()[:12]
    result = tz.get("result") or {}
    if result:
        tail = "|result:%s|%s|%s" % (result.get("kind") or "", result.get("what") or "",
                                     result.get("path") or "")
        base = hashlib.sha1((base + tail).encode("utf-8")).hexdigest()[:12]
    return base


# ---------------------------------------------------------------- форма сверки
def _verdict(raw) -> str | None:
    low = _text(raw, 24).lower()
    if low in ("ok", "pass", "passed", "done", "да", "выполнено", "готово"):
        return "ok"
    if low in ("no", "fail", "failed", "нет", "не выполнено", "провал"):
        return "no"
    if low in ("partial", "part", "частично", "частичное"):
        return "partial"
    return None


def _norm_check(block: dict, known_ids: list[str]) -> dict:
    """Блок `final_check` → {items, at}; id сверяются с пунктами ТЗ, лишние — отбрасываются."""
    items: list[dict] = []
    used: set = set()
    known = set(known_ids)
    for index, item in enumerate((block or {}).get("items") or [], start=1):
        if not isinstance(item, dict):
            continue
        verdict = _verdict(item.get("verdict") or item.get("status"))
        if verdict is None:
            continue
        item_id = _text(item.get("id"), 40) or "i%d" % index
        if known and item_id not in known:
            continue
        if item_id in used:
            continue
        used.add(item_id)
        items.append({"id": item_id, "verdict": verdict,
                      "where": _text(item.get("where") or item.get("location"), MAX_WHERE),
                      "note": _text(item.get("note") or item.get("comment"), MAX_NOTE)})
    return {"items": items}


def _check_state(items: list[dict], total: int) -> str:
    if not items:
        return "none"
    verdicts = [i["verdict"] for i in items]
    ok = verdicts.count("ok")
    if "no" in verdicts:
        return "failed"
    if total and ok >= total:
        return "passed"
    if ok == total and not total:
        return "passed"
    return "partial"


# ---------------------------------------------------------------- хранилище
def _empty(rid: str) -> dict:
    return {"rid": str(rid), "version": 0, "title": "", "goal": "", "results": [],
            "items": [], "simple": False, "result": None, "source_sig": "",
            "source_comment": "", "source_at": 0, "history": [], "approved_at": 0,
            "reopened_at": 0, "final_check": {"items": [], "at": 0},
            "final_check_queue": None, "final_check_auto": None, "last_comment": None,
            "lead_waiting": None, "last_lead_msg": None, "created_at": 0, "updated_at": 0}


def _norm_store(data, rid: str) -> dict:
    data = data if isinstance(data, dict) else {}
    store = _empty(rid)
    store.update({k: v for k, v in data.items() if k in store})
    store["rid"] = str(rid)
    try:
        store["version"] = max(0, int(store.get("version") or 0))
    except (TypeError, ValueError):
        store["version"] = 0
    store["title"] = _text(store.get("title"), MAX_TITLE)
    store["goal"] = _text(store.get("goal"), MAX_GOAL)
    store["simple"] = bool(store.get("simple"))
    store["results"] = _norm_results(store.get("results"))
    store["result"] = _norm_result(store.get("result"), source="lead") \
        if isinstance(store.get("result"), dict) else None
    store["items"] = ([] if store["simple"]
                      else _norm_items([{"id": i.get("id"), "text": i.get("text")}
                                        for i in store.get("items") or []
                                        if isinstance(i, dict)]))
    for key in ("approved_at", "reopened_at", "source_at", "created_at", "updated_at"):
        try:
            store[key] = int(store.get(key) or 0)
        except (TypeError, ValueError):
            store[key] = 0
    history = []
    for entry in store.get("history") or []:
        if not isinstance(entry, dict):
            continue
        try:
            version = int(entry.get("version") or 0)
        except (TypeError, ValueError):
            version = 0
        history.append({"version": version, "at": int(entry.get("at") or 0),
                        "reason": _text(entry.get("reason"), MAX_TEXT),
                        "added": [_text(i, 40) for i in entry.get("added") or []
                                  if _text(i, 40)]})
    store["history"] = history[-MAX_HISTORY:]
    check = store.get("final_check") if isinstance(store.get("final_check"), dict) else {}
    store["final_check"] = {"items": [dict(i) for i in check.get("items") or []
                                      if isinstance(i, dict)],
                            "at": int(check.get("at") or 0)}
    store["final_check_queue"] = (store.get("final_check_queue")
                                  if isinstance(store.get("final_check_queue"), dict) else None)
    store["final_check_auto"] = (store.get("final_check_auto")
                                 if isinstance(store.get("final_check_auto"), dict) else None)
    for key in ("last_comment", "lead_waiting", "last_lead_msg"):
        store[key] = store.get(key) if isinstance(store.get(key), dict) else None
    return store


def load(cfg, rid: str) -> dict | None:
    data = sf.read_json(spec_path(cfg, rid), None)
    if not isinstance(data, dict) or not data:
        return None
    return _norm_store(data, rid)


def save(cfg, store: dict) -> dict:
    store = _norm_store(store, str(store.get("rid") or ""))
    store["updated_at"] = _now()
    path = spec_path(cfg, store["rid"])
    with sf.lock_for(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        sf.write_json_atomic(path, store)
    return store


def _write_version(cfg, rid: str, store: dict) -> None:
    """Текст версии ТЗ отдельным файлом v<N>.md (рядом с <rid>.json)."""
    path = version_path(cfg, rid, store["version"])
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with sf.lock_for(path):
            path.write_text(render_md(store), encoding="utf-8")
    except Exception:                            # noqa: BLE001 - файл версии вторичен
        pass


def render_md(store: dict) -> str:
    """Чистый текст ТЗ (без хода обсуждения): цель, результаты, пункты-критерии."""
    lines = ["# ТЗ: %s" % (store.get("title") or "задача"), "",
             "Версия: %d." % int(store.get("version") or 1), "",
             "## Цель", "", store.get("goal") or "—", ""]
    results = store.get("results") or []
    if results:
        lines += ["## Результаты", ""] + ["- %s" % r for r in results] + [""]
    result = store.get("result") or None
    if result:
        kind_ru = RESULT_KIND_RU.get(result.get("kind") or "", "результат")
        lines += ["## Что будет результатом", "",
                  "- Тип: %s." % kind_ru,
                  "- Что именно: %s" % (result.get("what") or "—")]
        if result.get("path"):
            lines += ["- Файл: `%s`" % result["path"]]
        lines += ["- Статус: %s." % ("согласовано" if result.get("status") == "agreed"
                                     else "предложено"), ""]
    items = store.get("items") or []
    if items:
        lines += ["## Пункты-критерии готовности", ""]
        lines += ["- [ ] %s" % i["text"] for i in items]
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


# ---------------------------------------------------------------- синхронизация
def _merge_plan_state(cfg, room, rid: str) -> tuple[int, bool]:
    """Согласование плана (волна 32) — то же одобрение: (approved_at, обсуждается ли)."""
    try:
        plan = _plan_mod().load(cfg, _room_id(room), rid) or {}
    except Exception:                            # noqa: BLE001 - план вторичен для ТЗ
        return 0, False
    discussing = any(entry.get("kind") != "reply"
                      for item in plan.get("items") or []
                      for entry in item.get("thread") or [])
    return int(plan.get("approved_at") or 0), discussing


def sync(cfg, room, rid: str, thread=None, meta=None) -> dict:
    """Прочитать ТЗ и сверку заново; новая версия — только при изменении блока `tz`.

    `meta` — metadata карточки руководителя (W33 P0-1): блоки `tz`/`final_check`
    читаются из неё, если в ленте JSON-блока нет.
    """
    room_id = _room_id(room)
    if not room_id or not rid:
        raise SpecError("Не указана комната или задача", "bad_request", 400)
    existed = load(cfg, rid)
    store = deepcopy(existed) if existed is not None else _empty(rid)
    src = _latest_block(cfg, room, rid, "tz", thread, meta)
    if isinstance(src.get("block"), dict):
        tz = _norm_tz(src["block"])
        signature = _signature(tz)
        if signature != str(store.get("source_sig") or ""):
            old_ids = [i["id"] for i in store.get("items") or []]
            new_ids = [i["id"] for i in tz["items"]]
            added = [i for i in new_ids if i not in set(old_ids)]
            first = not store.get("version") or not store.get("source_sig")
            if first:
                store["version"] = 1
                store["created_at"] = store["created_at"] or _now()
            else:
                store["version"] = int(store.get("version") or 1) + 1
                if store.get("approved_at"):
                    store["approved_at"] = 0       # ТЗ изменилось — нужно одобрение заново
                    store["reopened_at"] = _now()
                # W33 P1-3: сверка прошлой версии к новым пунктам не относится —
                # иначе человек видит «пройдено» по пунктам, которых уже нет.
                store["final_check"] = {"items": [], "at": 0}
                store["final_check_since"] = _now()
                auto = store.get("final_check_auto")
                if isinstance(auto, dict):
                    auto.pop("last_key", None)
            store["history"] = (list(store.get("history") or []) + [{
                "version": store["version"], "at": int(src.get("at") or _now()),
                "reason": tz["reason"] or ("первая версия" if first else "ТЗ обновлено"),
                "added": added if not first else new_ids}])[-MAX_HISTORY:]
            store["title"], store["goal"] = tz["title"], tz["goal"]
            store["results"], store["items"] = tz["results"], tz["items"]
            store["simple"] = tz["simple"]
            # W35-B (Д85): строка «Что будет результатом» — вместе с версией ТЗ.
            # Решение человека (source=human) новой версией без строки не стираем:
            # руководитель её просто не повторил, а человек уже сказал, что считать
            # результатом.
            result = tz.get("result")
            if result:
                result = dict(result)
                result["status"] = "agreed" if int(store.get("approved_at") or 0) else "proposed"
                result["source"] = "lead"
                result["at"] = int(src.get("at") or _now())
                store["result"] = result
            elif str((store.get("result") or {}).get("source") or "") != "human":
                store["result"] = None
            store["source_sig"] = signature
            store["source_comment"] = str(src.get("comment_id") or "")
            store["source_at"] = int(src.get("at") or 0)
            store["approved_at"] = 0           # явное изменение текста — новое одобрение
            store["reopened_at"] = _now()
    if existed is None and not store.get("source_sig"):
        return store                            # старой задаче пустой файл не заводим
    check_src = _latest_block(cfg, room, rid, "final_check", thread, meta)
    if isinstance(check_src.get("block"), dict):
        known = [i["id"] for i in store.get("items") or []]
        check = _norm_check(check_src["block"], known)
        at = int(check_src.get("at") or 0)
        since = int(store.get("final_check_since") or 0)
        stale = bool(check_src.get("comment_id")) and at < since
        if check["items"] and not stale and at >= int((store.get("final_check") or {}).get("at") or 0):
            store["final_check"] = {"items": check["items"], "at": at}
    dirty = existed is None
    if existed is not None:
        probe = _norm_store(store, rid)
        dirty = dirty or (probe != existed)
    if dirty:
        saved = save(cfg, store)
        if saved.get("version"):
            _write_version(cfg, rid, saved)
        return saved
    return store


def get(cfg, room, rid: str, thread=None) -> dict:
    return sync(cfg, room, rid, thread)


# ---------------------------------------------------------------- вид для API
def _items_view(store: dict) -> list[dict]:
    """Пункты ТЗ + отметки сверки: статус done/partial/missing и «где лежит»."""
    check = (store.get("final_check") or {})
    by_id = {str(i.get("id")): i for i in check.get("items") or []}
    out = []
    for item in store.get("items") or []:
        verdict = by_id.get(str(item.get("id"))) or {}
        status = {"ok": "done", "no": "missing", "partial": "partial"}.get(
            str(verdict.get("verdict") or ""), "open")
        out.append({"id": item["id"], "text": item["text"], "status": status,
                    "where": _text(verdict.get("where"), MAX_WHERE),
                    "updated_at": int(check.get("at") or 0)})
    return out


def _final_view(store: dict) -> dict:
    check = store.get("final_check") or {}
    current = {str(i.get("id")) for i in store.get("items") or []}
    items = [{"id": str(i.get("id")), "verdict": str(i.get("verdict")),
              "where": _text(i.get("where"), MAX_WHERE),
              "note": _text(i.get("note"), MAX_NOTE)} for i in check.get("items") or []
             if str(i.get("id")) in current]
    total = len(store.get("items") or []) or len(items)
    passed = sum(1 for i in items if i["verdict"] == "ok")
    state = _check_state(items, total)
    queue = store.get("final_check_queue") or {}
    if state == "none" and queue and int(queue.get("at") or 0) > int(check.get("at") or 0):
        state = "queued"
    return {"state": state, "at": int(check.get("at") or 0),
            "passed": passed, "total": total, "items": items}


def _result_view(store: dict) -> dict | None:
    """Строка «Что будет результатом» для API (K1): тип, что именно, путь, статус."""
    result = store.get("result") if isinstance(store.get("result"), dict) else None
    if not result:
        return None
    kind = str(result.get("kind") or "")
    return {"kind": kind, "kind_ru": RESULT_KIND_RU.get(kind, ""),
            "what": str(result.get("what") or ""), "path": str(result.get("path") or ""),
            "status": str(result.get("status") or "proposed"),
            "source": str(result.get("source") or "lead"),
            "at": int(result.get("at") or 0)}


def _declared_version(comments) -> int:
    """Какая версия ТЗ объявлена руководителем в ленте (Д77 б, расследование).

    Живой случай: руководитель пишет «Выпущены ТЗ v3 (18 пунктов)», а блок `tz`
    не кладёт — приложение остаётся на прежней версии, и человек видит «ТЗ не
    учтено». Здесь только ЧИТАЕМ объявление; расхождение показываем честно.
    Ищем ТОЛЬКО явную версию («ТЗ v3», «ТЗ версии 2», «версия 2 ТЗ»), а не
    любое число рядом со словом ТЗ.
    """
    best = 0
    patterns = (
        re.compile(r"ТЗ\s*(?:[—–:-]\s*)?(?:версии|версия|v|в\.)\s*(\d{1,2})(?!\d)", re.IGNORECASE),
        re.compile(r"(?:версия|версии)\s*(\d{1,2})(?!\d)\s*ТЗ", re.IGNORECASE),
    )
    for item in comments or []:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "")
        for pattern in patterns:
            for match in pattern.finditer(text):
                number = int(match.group(1))
                if 0 < number < 100:
                    best = max(best, number)
    return best


def _state_of(store: dict, plan_approved: int, plan_discussing: bool) -> str:
    if not store.get("source_sig"):
        # W33 P2-3: ТЗ нет вовсе — одобренный план волны 32 не делает его «approved»
        return "none"
    if store.get("approved_at") or plan_approved:
        return "approved"
    if store.get("last_comment") or store.get("last_lead_msg") or plan_discussing:
        return "discussing"
    return "draft"


# ------------------------------------------------------- открытые пункты (W34-C1)
#: Пункт плана в этих состояниях ждёт ответа человека.
OPEN_PLAN_STATES = ("proposed", "disputed")


def _answers_mod():
    try:
        from . import answers as answers_mod
    except ImportError:                          # pragma: no cover - плоский импорт
        import answers as answers_mod             # type: ignore
    return answers_mod


def open_items(cfg, room, rid: str, detail=None, thread=None, plan=None) -> list:
    """Перечень того, на что человек ещё не ответил (K3, Д77 г).

    Это то, что мешает «Согласовать»: открытые вопросы руководителя и пункты
    плана без ответа (``proposed``/``disputed``). Якорь у каждого — чтобы
    интерфейс прокрутил к месту и подсветил. Пункты ТЗ сюда НЕ входят: их
    статус — ход работы, а не ответ человека.

    1.18.2: ``plan`` (уже собранный план из детали) не пересобираем заново —
    иначе каждый GET страницы задачи дважды читал ленту и доску (план в
    ``_plan_view`` и ещё раз здесь).
    """
    detail = detail if isinstance(detail, dict) else {}
    thread = thread if isinstance(thread, list) else detail.get("thread")
    out: list = []
    try:
        items = thread if isinstance(thread, list) else _thread_mod().get_thread(
            cfg, rid, room=room if isinstance(room, dict) else None)
        lead = str((room or {}).get("orchestrator") or "") if isinstance(room, dict) else ""
        for q in _answers_mod().questions_from_thread(items, lead=lead or None):
            if not isinstance(q, dict) or q.get("answered") or q.get("dismissed"):
                continue
            qid = str(q.get("id") or "")
            if not qid:
                continue
            out.append({"id": qid, "kind": "question",
                        "title": _text(q.get("text"), MAX_ITEM_TEXT),
                        "anchor": {"kind": "question", "id": qid,
                                   "title": _text(q.get("text"), 80)}})
    except Exception:                            # noqa: BLE001 - вопросы вторичны
        pass
    if not isinstance(plan, dict):
        plan = detail.get("plan")
    if not isinstance(plan, dict):
        try:
            plan = _plan_mod().view(cfg, room, rid, thread, detail.get("metadata"))
        except Exception:                        # noqa: BLE001 - плана может не быть
            plan = {}
    for item in (plan or {}).get("items") or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("status") or "") not in OPEN_PLAN_STATES:
            continue
        pid = str(item.get("id") or "")
        if not pid:
            continue
        out.append({"id": pid, "kind": "plan_item",
                    "title": _text(item.get("text"), MAX_ITEM_TEXT),
                    "anchor": {"kind": "plan_item", "id": pid,
                               "title": _text(item.get("text"), 80)}})
    return out


def _approve_flags(state: str, items_open: list) -> tuple:
    """``(can_approve, block_reason)`` — одно правило для чтения и действия."""
    if state == "none":
        return False, "Руководитель ещё не составил ТЗ — согласовывать пока нечего"
    if state == "approved":
        return False, "ТЗ уже согласовано"
    if items_open:
        return False, ("Согласовать нельзя: открытых пунктов — %d. Ответьте по каждому "
                       "или снимите как неактуальные." % len(items_open))
    return True, ""


def view(cfg, room, rid: str, thread=None, meta=None, plan=None) -> dict:
    """Форма общего контракта K1 (полная, для GET …/spec)."""
    store = sync(cfg, room, rid, thread, meta)
    plan_approved, plan_discussing = _merge_plan_state(cfg, room, rid)
    final = _final_view(store)
    state = _state_of(store, plan_approved, plan_discussing)
    items_open = open_items(cfg, room, rid, thread=thread, plan=plan)     # W34-C1 (K3)
    can_approve, block_reason = _approve_flags(state, items_open)
    declared = _declared_version(_comments(cfg, room, rid, thread))   # Д77 б
    version = int(store.get("version") or 0)
    out_of_sync = bool(declared and declared > version)
    result = _result_view(store)
    # W36-P2 (K2): что изменилось в ТЗ между сохранёнными версиями v(N-1) → vN.
    # Считается по файлам, без моделей; причины — только из блока `changes`.
    changes = None
    try:
        from . import spec_changes as changes_mod       # noqa: PLC0415 - цикл импортов
        reasons = changes_mod.leader_reasons(cfg, room, rid, thread, meta)
        changes = changes_mod.changes_for(cfg, rid, version, reasons)
    except Exception:                        # noqa: BLE001 - сравнение вторично
        changes = None
    return {"state": state,
            "version": int(store.get("version") or 0),
            "title": store.get("title") or "",
            "goal": store.get("goal") or "",
            "results": list(store.get("results") or []),
            "items": _items_view(store),
            # W36-P2 (K2): «было → стало» по пунктам между версиями; v1 → null.
            "changes": changes,
            # W35-B (Д85): строка «Что будет результатом» и честный признак,
            # что руководитель её не дал — клиент показывает подсказку, а отчёт
            # по результату без неё не построится (спросит человека).
            "result": result,
            "result_missing": bool(not result and store.get("source_sig")),
            "text_md": render_md(store) if store.get("source_sig") else "",
            "history": list(store.get("history") or []),
            "approved_at": int(store.get("approved_at") or plan_approved or 0),
            "final_check": final,
            "simple": bool(store.get("simple")),
            "lead_waiting": store.get("lead_waiting"),
            # W34-C1 (K3, Д77 г): что мешает согласовать — списком, с якорями.
            "open_items": items_open, "can_approve": can_approve,
            "block_reason": block_reason,
            # W34-C1 (Д77 б): руководитель объявил версию ТЗ, а блока `tz` не прислал.
            "lead_declared_version": declared,
            "out_of_sync": out_of_sync,
            "out_of_sync_reason": ("Руководитель объявил ТЗ v%d, приложение видит v%d: "
                                   "нового блока ТЗ не передано" % (declared, version))
            if out_of_sync else "",
            "updated_at": int(store.get("updated_at") or 0)}


def summary(cfg, room, rid: str, thread=None, meta=None, plan=None) -> dict:
    """Сводное `spec` для `GET /api/requests/<rid>`: состояние, версия, сверка, открытые пункты."""
    full = view(cfg, room, rid, thread, meta, plan=plan)
    return {"state": full["state"], "version": full["version"],
            "passed": full["final_check"]["passed"], "total": full["final_check"]["total"],
            "open_items": full["open_items"], "can_approve": full["can_approve"],
            "block_reason": full["block_reason"],
            # W36-P2 (K2): «что изменилось в ТЗ» — необязательное поле.
            "changes": full.get("changes"),
            # W35-B (Д85): строка «Что будет результатом» видна уже в детали задачи.
            "result": full.get("result"),
            "result_missing": bool(full.get("result_missing")),
            "lead_declared_version": full.get("lead_declared_version") or 0,
            "out_of_sync": bool(full.get("out_of_sync")),
            "out_of_sync_reason": full.get("out_of_sync_reason") or ""}


def attach(cfg, room, rid: str, detail: dict, thread=None) -> None:
    """Поле `spec` (сводное) в деталях задачи. Сбой страницу не роняет."""
    if not isinstance(detail, dict):
        return
    try:
        # 1.18.2: план уже собран `_plan_view` в этой же детали — передаём его,
        # чтобы открытые пункты ТЗ не пересобирали план второй раз.
        plan = detail.get("plan") if isinstance(detail.get("plan"), dict) else None
        detail["spec"] = summary(cfg, room, rid,
                                 thread if thread is not None else detail.get("thread"),
                                 detail.get("metadata"), plan=plan)
    except Exception:                            # noqa: BLE001 - ТЗ вторично для страницы
        detail.setdefault("spec", {"state": "none", "version": 0, "passed": 0, "total": 0})


def _none_view() -> dict:
    return {"state": "none", "version": 0, "title": "", "goal": "", "results": [],
            "items": [], "result": None, "result_missing": False, "text_md": "",
            "history": [], "approved_at": 0,
            "final_check": {"state": "none", "at": 0, "passed": 0, "total": 0, "items": []},
            "simple": False, "lead_waiting": None, "updated_at": 0}


# ---------------------------------------------------------------- сообщение руководителю
def _tell_lead(cfg, room, rid: str, store: dict, key: str, body: str) -> tuple:
    """Одно явное сообщение руководителю на нажатие (повтор в окне 60 с — без дубля)."""
    now = _now()
    last = store.get("last_lead_msg") or {}
    if str(last.get("key") or "") == key and now - int(last.get("at") or 0) < MSG_WINDOW_S:
        return store, "", True
    try:
        _engine().act(cfg, _board(room) or "team", rid, "comment",
                      text=body[:MAX_TEXT], author=HUMAN_AUTHOR)
    except Exception as exc:                     # noqa: BLE001 - отметка уже сохранена
        return store, "Сохранено, но руководителю сообщить не удалось: %s" % str(exc)[:160], False
    store["last_lead_msg"] = {"key": key, "at": now}
    return store, "", False


def comment(cfg, room, rid: str, text: str, attachments=None) -> dict:
    """`spec_comment`: замечание к ТЗ одним сообщением руководителю, «ждёт руководителя»."""
    body = _text(text, MAX_TEXT)
    files = _attachments(attachments)
    if not body and not files:
        raise SpecError("Напишите замечание к ТЗ или приложите файл", "text_required",
                        400, {"field": "text"})
    store = sync(cfg, room, rid)
    if not store.get("source_sig"):
        raise SpecError("Руководитель ещё не составил ТЗ — обсуждать нечего",
                        "no_spec", 409, {"rid": rid})
    version = int(store.get("version") or 1)
    tail = (" Вложений: %d: %s." % (len(files), "; ".join(files))) if files else ""
    message = "[ТЗ · обсуждение v%d] %s%s" % (version, body or "файл без текста", tail)
    key = "spec:%d:%s" % (version, hashlib.sha1((body + "|".join(files)).encode("utf-8"))
                          .hexdigest()[:10])
    store, warning, duplicate = _tell_lead(cfg, room, rid, store, key, message)
    now = _now()
    store["last_comment"] = {"at": now, "version": version, "text": body,
                             "attachments": files}
    prev = store.get("lead_waiting") or {}
    store["lead_waiting"] = {"since": int(prev.get("since") or now), "at": now,
                             "kind": "spec_comment", "version": version,
                             **({"duplicate": True} if duplicate else {})}
    store = save(cfg, store)
    payload = {"ok": True, "action": "spec_comment", "duplicate": duplicate,
               "message": ("Замечание отправлено руководителю — он выпустит новую версию ТЗ."
                           if not duplicate else "Такое же замечание уже отправлено."),
               "spec": view(cfg, room, rid)}
    if warning:
        payload["warning"] = warning
    return payload


def _attachments(raw) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise SpecError("attachments: ожидается список путей", "bad_attachments", 400,
                        {"field": "attachments"})
    out = []
    for value in raw[:MAX_ATTACH]:
        if not isinstance(value, str) or not value.strip():
            raise SpecError("attachments: в списке пустая строка", "bad_attachments", 400,
                            {"field": "attachments"})
        out.append(_text(value, 400))
    return out


def _plan_fail(exc) -> SpecError:
    return SpecError(str(getattr(exc, "message", exc) or "План не согласован"),
                     str(getattr(exc, "code", "") or "bad_request"),
                     int(getattr(exc, "http", 400) or 400),
                     dict(getattr(exc, "detail", {}) or {}))


def approve(cfg, room, rid: str, allow_disputed: bool = False) -> dict:
    """`spec_approve` = `plan_approve`: одно одобрение ТЗ и плана (K1, Д67)."""
    store = sync(cfg, room, rid)
    if not store.get("source_sig"):
        raise SpecError("Руководитель ещё не составил ТЗ — согласовывать нечего",
                        "no_spec", 409, {"rid": rid})
    # W34-C1 (K3, Д77 г): с открытыми пунктами не согласовываем — в ответе СПИСОК,
    # а не «на что-то не ответили». Тот же список отдаёт чтение (can_approve).
    items_open = open_items(cfg, room, rid)
    if items_open and not allow_disputed:
        raise SpecError("Согласовать нельзя: открытых пунктов — %d. Ответьте по каждому "
                        "или снимите как неактуальные." % len(items_open),
                        "open_items", 400,
                        {"open_items": items_open, "count": len(items_open)})
    plan = _plan_mod()
    plan_view = None
    try:
        result = plan.approve(cfg, room, rid, bool(allow_disputed))
        plan_view = result.get("plan")
    except plan.PlansError as exc:
        if str(getattr(exc, "code", "")) != "no_plan":
            raise _plan_fail(exc) from None
        # ТЗ есть, плана-пунктов нет — одобряем ТЗ как отдельную сущность.
    already = bool(store.get("approved_at")) and not store.get("reopened_at")
    store["approved_at"] = _now()
    store["reopened_at"] = 0
    if isinstance(store.get("result"), dict):
        store["result"]["status"] = "agreed"      # W35-B: строка результата согласована
    if not already:
        store, warning, _dup = _tell_lead(
            cfg, room, rid, store, "spec-approve:%d" % store["approved_at"],
            "[ТЗ и план согласованы] Версия %d, пунктов: %d. Можно раздавать исполнителям."
            % (int(store.get("version") or 1), len(store.get("items") or [])))
        store = save(cfg, store)
        payload = {"ok": True, "action": "spec_approve", "duplicate": False,
                   "message": "ТЗ и план согласованы.", "spec": view(cfg, room, rid)}
        if warning:
            payload["warning"] = warning
    else:
        store = save(cfg, store)
        payload = {"ok": True, "action": "spec_approve", "duplicate": True,
                   "message": "ТЗ уже согласовано.", "spec": view(cfg, room, rid)}
    if plan_view is not None:
        payload["plan"] = plan_view
    return payload


def reopen(cfg, room, rid: str, text: str = "") -> dict:
    """`spec_reopen` = `plan_reopen`: вернуть ТЗ в обсуждение (пункты снова можно менять)."""
    store = sync(cfg, room, rid)
    if not store.get("source_sig"):
        raise SpecError("Руководитель ещё не составил ТЗ — открывать нечего",
                        "no_spec", 409, {"rid": rid})
    plan_view = None
    plan = _plan_mod()
    try:
        result = plan.reopen(cfg, room, rid, text)
        plan_view = result.get("plan")
    except plan.PlansError as exc:
        if str(getattr(exc, "code", "")) != "no_plan":
            raise _plan_fail(exc) from None
    note = _text(text, MAX_TEXT)
    store["approved_at"] = 0
    store["reopened_at"] = _now()
    if isinstance(store.get("result"), dict):
        store["result"]["status"] = "proposed"    # W35-B: ТЗ открыто заново
    store, warning, _dup = _tell_lead(
        cfg, room, rid, store, "spec-reopen:%d" % store["reopened_at"],
        "[ТЗ открыто снова]%s" % ((" — " + note) if note else ""))
    store = save(cfg, store)
    payload = {"ok": True, "action": "spec_reopen", "duplicate": False,
               "message": "ТЗ открыто снова — замечания можно отправлять.",
               "spec": view(cfg, room, rid)}
    if warning:
        payload["warning"] = warning
    if plan_view is not None:
        payload["plan"] = plan_view
    return payload


# ---------------------------------------------------------------- связь с планом (волна 32)
def on_plan_approved(cfg, room_or_id, rid: str) -> None:
    """План согласован блоком «План» — ТЗ считается согласованным (одно одобрение)."""
    rid = str(rid or "")
    if not rid:
        return
    try:
        store = load(cfg, rid)
        if not store or not store.get("source_sig"):
            return
        store["approved_at"] = _now()
        store["reopened_at"] = 0
        if isinstance(store.get("result"), dict):
            store["result"]["status"] = "agreed"   # W35-B: план согласован — ТЗ тоже
        save(cfg, store)
    except Exception:                            # noqa: BLE001 - план важнее связи с ТЗ
        pass


def on_plan_reopened(cfg, room_or_id, rid: str) -> None:
    """План открыт заново — ТЗ тоже возвращается в обсуждение."""
    rid = str(rid or "")
    if not rid:
        return
    try:
        store = load(cfg, rid)
        if not store or not store.get("source_sig"):
            return
        store["approved_at"] = 0
        store["reopened_at"] = _now()
        if isinstance(store.get("result"), dict):
            store["result"]["status"] = "proposed"  # W35-B: план открыт — ТЗ тоже
        save(cfg, store)
    except Exception:                            # noqa: BLE001 - план важнее связи с ТЗ
        pass


# ---------------------------------------------------------------- строка результата (W35-B)
def set_result(cfg, room, rid: str, text: str, kind: str = "", path: str = "") -> dict:
    """Человек сам сказал, что считать результатом (``report_ask_answer``).

    Строка сохраняется в ТЗ как ``result`` со статусом ``agreed`` и источником
    ``human``: это решение человека, а не предложение руководителя. ТЗ при этом
    не переписывается (версия не растёт) — меняется только строка результата.
    """
    body = _block_text(text, MAX_RESULT_WHAT)
    file_path = _text(path, MAX_RESULT_PATH)
    if not body and not file_path:
        raise SpecError("Напишите, что считать результатом (одна-две фразы)",
                        "text_required", 400, {"field": "text"})
    store = sync(cfg, room, rid)
    if not store.get("rid"):
        store = _empty(rid)
    kind_low = _text(kind, 20).lower()
    result = {"kind": kind_low if kind_low in RESULT_KINDS else "",
              "what": body, "path": file_path, "status": "agreed",
              "source": "human", "at": _now()}
    store["result"] = result
    store["history"] = (list(store.get("history") or []) + [{
        "version": int(store.get("version") or 0), "at": _now(),
        "reason": "результат задан человеком", "added": []}])[-MAX_HISTORY:]
    saved = save(cfg, store)
    if saved.get("version"):
        _write_version(cfg, rid, saved)
    return _result_view(saved) or {}


__all__ = ["SpecError", "SPEC_STATES", "ITEM_STATUSES", "VERDICTS", "FINAL_STATES",
           "RESULT_KINDS", "RESULT_KIND_RU", "RESULT_STATUSES",
           "MAX_ITEMS", "MAX_ITEM_TEXT", "spec_path", "version_path", "specs_dir",
           "load", "save", "sync", "get", "view", "summary", "attach", "render_md",
           "comment", "approve", "reopen", "set_result", "on_plan_approved",
           "on_plan_reopened"]
