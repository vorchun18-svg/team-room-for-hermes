"""План задачи: пункты, статусы, тред по пункту, материалы (волна 32, пакет B1).

Зачем
-----
Человек проходит предварительную карту задачи ПУНКТ ЗА ПУНКТОМ: согласен /
не согласен (свой вариант) / нужен материал / обсудить. Руководитель отвечает по
пункту, а не в общей ленте. Пока есть спорные пункты, план утвердить нельзя.

Источник пунктов
----------------
Блок `plan_items` (или `plan: {items: [...]}`) в metadata руководителя — он живёт
JSON-объектом в тексте комментария карточки (у комментариев движка нет поля
metadata), ровно как у `server/projects.py`. Ветки берутся из «Предложения
руководителя» (`server/projects.py`) — второго источника веток не заводим.

    data/state/<room>/task_plans/<rid>.json   — ответы человека, тред по пунктам,
                                                версия, согласование, передача

Что здесь ЕСТЬ и чего НЕТ
-------------------------
* Приложение только ЧИТАЕТ план руководителя и валидирует форму; менять текст
  пунктов руководителя из интерфейса нельзя (`plan_item` пишет ответ человека).
* Ни одна модель не вызывается: всё строится из данных. Ответ человека уходит
  руководителю ОДНИМ явным комментарием (повтор того же нажатия в окне 60 с —
  без второго сообщения) и ставит отметку «ждёт руководителя».
* «Не согласен» → пункт `disputed`; после ответа руководителя по пункту он
  помечается `discussing` («обсуждается»).
* Утверждение (`plan_approve`) запрещено, пока есть `proposed`/`disputed`, кроме
  явного `allow_disputed: true`.

Поля и действия — в `docs/API.md`, раздел «План задачи».
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from functools import lru_cache
from pathlib import Path

try:  # пакетный и «плоский» импорт (python server/app.py)
    from . import statefiles as sf
    from .app_common import AUTHOR_MAXIM as HUMAN_AUTHOR
except ImportError:  # pragma: no cover
    import statefiles as sf                # type: ignore
    from app_common import AUTHOR_MAXIM as HUMAN_AUTHOR  # type: ignore

PLANS_DIR = "task_plans"

#: Состояния плана (общий контракт волны 32).
PLAN_STATES = ("none", "draft", "discussing", "approved", "handed_over")
#: Вид пункта.
ITEM_KINDS = ("step", "question", "decision", "risk")
#: Статус пункта (общий контракт).
ITEM_STATUSES = ("proposed", "agreed", "disputed", "rejected")
#: Ответ человека по пункту.
RESPONSES = ("agree", "disagree", "material", "discuss")
#: Вид записи в треде пункта (`reply` — ответ руководителя по пункту).
THREAD_KINDS = ("agree", "disagree", "material", "discuss", "reply")
#: Статус ветки из «Предложения руководителя» → статус плана.
BRANCH_STATUS = {"pending": "proposed", "yes": "accepted", "no": "declined", "custom": "custom"}

MAX_ITEMS = 40
MAX_ITEM_TEXT = 600
MAX_TEXT = 2000
MAX_THREAD = 80
MAX_ATTACH = 20
#: Окно «одно нажатие — одно сообщение руководителю».
MSG_WINDOW_S = 60
#: Сколько знаков текста пункта ищем в комментарии руководителя (ответ по пункту).
MATCH_PREFIX = 40

_ID_RE = re.compile(r"[^0-9A-Za-z_-]+")


class PlansError(RuntimeError):
    """Отказ действия по плану: русский текст + машинный код + HTTP-статус."""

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
        clean = clean[: limit - 1].rstrip() + "…"
    return clean


_NORM_RE = re.compile(r"[^0-9a-zа-я]+")


@lru_cache(maxsize=4096)
def _norm_key(text: str) -> str:
    """Ключ сравнения пунктов: регистр, ё→е, пунктуация, лишние пробелы.

    1.18.2: ключ считается по каждому комментарию ленты и каждому пункту плана;
    на большой ленте (сотни сообщений) это были тысячи вызовов re.sub на
    страницу. Чистая функция — кэшируем результат (maxsize ограничен).
    """
    low = (text or "").lower().replace("ё", "е")
    low = _NORM_RE.sub(" ", low)
    return " ".join(low.split())


def _items_mod():
    try:
        from . import projects as mod          # type: ignore
    except ImportError:                        # pragma: no cover
        import projects as mod                 # type: ignore
    return mod


def _engine():
    try:
        from . import engine_write as mod      # type: ignore
    except ImportError:                        # pragma: no cover
        import engine_write as mod             # type: ignore
    return mod


def _thread_mod():
    try:
        from . import thread as mod            # type: ignore
    except ImportError:                        # pragma: no cover
        import thread as mod                   # type: ignore
    return mod


def _spec_hook(name: str, cfg, rid: str) -> None:
    """Связь плана с ТЗ (W33-S1): одно одобрение на «ТЗ и план». Сбой не роняет план."""
    try:
        from . import task_spec as mod         # type: ignore
    except ImportError:                        # pragma: no cover
        try:
            import task_spec as mod            # type: ignore
        except ImportError:
            return
    try:
        getattr(mod, name)(cfg, "", rid)
    except Exception:                          # noqa: BLE001 - связь вторична для плана
        pass


# ---------------------------------------------------------------- пути
def plans_dir(cfg, room_id: str) -> Path:
    return Path(cfg.state_dir) / str(room_id) / PLANS_DIR


def plan_path(cfg, room_id: str, rid: str) -> Path:
    safe = _ID_RE.sub("-", str(rid))[:40] or "root"
    return plans_dir(cfg, room_id) / ("%s.json" % safe)


def _empty(rid: str) -> dict:
    return {"rid": str(rid), "version": 1, "items": [], "source": "",
            "source_comment": "", "approved_at": 0, "approved_by": "",
            "reopened_at": 0, "handed_over": None, "lead_waiting": None,
            "last_lead_msg": None, "updated_at": 0}


# ---------------------------------------------------------------- форма
def _norm_attachment(value) -> str:
    return _text(value, 400)


def _norm_entry(raw, index: int = 0) -> dict | None:
    """Запись треда пункта: ответ человека или ответ руководителя по пункту."""
    if not isinstance(raw, dict):
        return None
    kind = _text(raw.get("kind"), 16).lower()
    if kind not in THREAD_KINDS:
        return None
    try:
        at = int(raw.get("at") or 0)
    except (TypeError, ValueError):
        at = 0
    attachments = [_norm_attachment(a) for a in (raw.get("attachments") or [])
                   if _norm_attachment(a)][:MAX_ATTACH]
    return {"id": _text(raw.get("id"), 32) or "e%d_%d" % (at, index),
            "at": at, "by": _text(raw.get("by"), 64) or "human", "kind": kind,
            "text": _text(raw.get("text"), MAX_TEXT), "attachments": attachments,
            "comment_id": _text(raw.get("comment_id"), 24)}


def _norm_item(raw, index: int = 0) -> dict | None:
    if not isinstance(raw, dict):
        return None
    text = _text(raw.get("text") or raw.get("title"), MAX_ITEM_TEXT)
    if not text:
        return None
    kind = _text(raw.get("kind"), 16).lower()
    if kind not in ITEM_KINDS:
        kind = "step"
    status = _text(raw.get("status"), 16).lower()
    if status not in ITEM_STATUSES:
        status = "proposed"
    item_id = _text(raw.get("id"), 24) or ("pi_" + hashlib.sha1(
        _norm_key(text).encode("utf-8")).hexdigest()[:8])
    thread = [_norm_entry(e, i) for i, e in enumerate(raw.get("thread") or [], start=1)]
    return {"id": item_id, "text": text, "kind": kind, "status": status,
            "needs_material": bool(raw.get("needs_material")),
            "discussing": bool(raw.get("discussing")),
            "thread": [t for t in thread if t][-MAX_THREAD:],
            "updated_at": int(raw.get("updated_at") or 0)}


def _norm_store(data, rid: str) -> dict:
    data = data if isinstance(data, dict) else {}
    store = _empty(rid)
    store.update({k: v for k, v in data.items() if k in store})
    store["rid"] = str(rid)
    try:
        store["version"] = max(1, int(store.get("version") or 1))
    except (TypeError, ValueError):
        store["version"] = 1
    items = []
    for index, raw in enumerate(data.get("items") or [], start=1):
        item = _norm_item(raw, index)
        if item:
            items.append(item)
    store["items"] = items[:MAX_ITEMS]
    for key in ("approved_at", "reopened_at", "updated_at"):
        try:
            store[key] = int(store.get(key) or 0)
        except (TypeError, ValueError):
            store[key] = 0
    store["lead_waiting"] = store.get("lead_waiting") if isinstance(store.get("lead_waiting"), dict) else None
    store["last_lead_msg"] = store.get("last_lead_msg") if isinstance(store.get("last_lead_msg"), dict) else None
    store["handed_over"] = store.get("handed_over") if isinstance(store.get("handed_over"), dict) else None
    return store


def load(cfg, room_id: str, rid: str) -> dict | None:
    """План из файла (без разбора ленты)."""
    data = sf.read_json(plan_path(cfg, room_id, rid), None)
    if not isinstance(data, dict) or not data:
        return None
    return _norm_store(data, rid)


def save(cfg, room_id: str, store: dict) -> dict:
    """Записать план атомарно, под файловой блокировкой."""
    store = _norm_store(store, str(store.get("rid") or ""))
    store["updated_at"] = _now()
    path = plan_path(cfg, room_id, store["rid"])
    with sf.lock_for(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        sf.write_json_atomic(path, store)
    return store


# ---------------------------------------------------------------- источник
def _json_payload(text: str) -> dict | None:
    """Первый JSON-объект из текста (ограждённый ```json-блок или {...})."""
    raw = str(text or "")
    for fence in re.finditer(r"```[a-zA-Z]*\s*(\{.*?\})\s*```", raw, re.S):
        try:
            data = json.loads(fence.group(1))
        except ValueError:
            continue
        if isinstance(data, dict):
            return data
    start = raw.find("{")
    end = raw.rfind("}")
    if start >= 0 and end > start:
        try:
            data = json.loads(raw[start:end + 1])
        except ValueError:
            return None
        if isinstance(data, dict):
            return data
    return None


def _source_items(payload: dict) -> list[dict]:
    """Пункты из metadata руководителя: `plan_items` или `plan.items`."""
    raw = payload.get("plan_items")
    if raw is None and isinstance(payload.get("plan"), dict):
        raw = payload["plan"].get("items")
    out: list[dict] = []
    for index, item in enumerate(raw if isinstance(raw, list) else [], start=1):
        norm = _norm_item(item, index)
        if norm:
            out.append(norm)
    return out[:MAX_ITEMS]


def _thread_items(cfg, room, rid: str, thread=None) -> list:
    if isinstance(thread, list):
        return thread
    try:
        return _thread_mod().get_thread(cfg, rid, room=room, board=_board(room)) or []
    except Exception:                          # noqa: BLE001 - лента вторична для плана
        return []


def _source(cfg, room, rid: str, thread=None, meta=None) -> dict:
    """Свежий источник: пункты последнего блока плана, иначе metadata карточки (W33 P0-1)."""
    comments = [item for item in _thread_items(cfg, room, rid, thread)
                if isinstance(item, dict) and str(item.get("author_kind") or "") != HUMAN_AUTHOR]
    found: dict = {"items": [], "signature": "", "comment_id": "", "at": 0}
    for item in comments:
        body = str(item.get("text") or "")
        # 1.18.2: блок плана всегда несёт ключ `plan_items`/`plan` — не гоняем
        # json.loads по сотням обычных сообщений ленты.
        if "{" not in body or "plan" not in body:
            continue
        payload = _json_payload(body)
        if not payload:
            continue
        items = _source_items(payload)
        if not items:
            continue
        found = {"items": items,
                 "signature": hashlib.sha1(json.dumps(
                     [{"text": i["text"], "kind": i["kind"], "status": i["status"]}
                      for i in items], ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:12],
                 "comment_id": str(item.get("id") or ""),
                 "at": int(item.get("at") or 0)}
    if not found["items"]:
        # W33 P0-1: план (пункты «кто что») руководитель пишет в metadata карточки
        items = _source_items(meta) if isinstance(meta, dict) else []
        if not items:
            extra = meta.get("extra") if isinstance(meta, dict) else None
            items = _source_items(extra) if isinstance(extra, dict) else []
        if items:
            found = {"items": items,
                     "signature": hashlib.sha1(json.dumps(
                         [{"text": i["text"], "kind": i["kind"], "status": i["status"]}
                          for i in items], ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:12],
                     "comment_id": "", "at": 0}
    return found


def _lead_replies(cfg, room, rid: str, items: list, thread=None) -> list:
    """Ответы руководителя ПО ПУНКТУ: комментарий после ответа человека, где есть
    id пункта или начало его текста. Привязка к пункту, а не к общей ленте.

    1.18.2: лента разбирается ОДИН раз (JSON-блок плана и нормализованный ключ
    комментария), а не заново для каждого пункта: на большой ленте это была
    работа O(пункты × комментарии) с повторным json.loads и re.sub.
    """
    out = []
    plans: list = []
    for item in items:
        human = [e for e in item.get("thread") or [] if e.get("kind") != "reply"]
        since = max([int(e.get("at") or 0) for e in human] or [0])
        if not since:
            continue
        known = {str(e.get("comment_id") or "") for e in item.get("thread") or []
                 if e.get("kind") == "reply"}
        fragment = _norm_key(item["text"])[:MATCH_PREFIX]
        plans.append((item, since, known, fragment))
    if not plans:
        return out
    min_since = min(row[1] for row in plans)
    comments = [item for item in _thread_items(cfg, room, rid, thread)
                if isinstance(item, dict) and str(item.get("author_kind") or "") != HUMAN_AUTHOR]
    prepared = []
    for comment in comments:
        at = int(comment.get("at") or 0)
        cid = str(comment.get("id") or "")
        if at <= min_since or not cid:
            continue
        body = str(comment.get("text") or "")
        if _source_items(_json_payload(body) or {}):
            continue                     # сам блок плана — не ответ по пункту
        author = str(comment.get("author") or "")
        prepared.append((at, cid, body, _norm_key(body), author))
    for item, since, known, fragment in plans:
        for at, cid, body, key, author in prepared:
            if at <= since or cid in known:
                continue
            if item["id"] not in body and (not fragment or fragment not in key):
                continue
            out.append((item["id"], {"id": "r_%s_%s" % (item["id"], cid), "at": at,
                                     "by": _text(author, 64) or "agent",
                                     "kind": "reply", "text": _text(body, MAX_TEXT),
                                     "attachments": [], "comment_id": cid}))
    return out


# ---------------------------------------------------------------- синхронизация
def _merge_items(stored: list, source: list) -> list:
    """Слить свежие пункты руководителя с сохранёнными ответами человека."""
    by_id = {str(i.get("id")): i for i in stored if isinstance(i, dict)}
    by_text = {_norm_key(i.get("text") or ""): i for i in stored if isinstance(i, dict)}
    out: list[dict] = []
    used: set = set()
    for raw in source:
        prev = by_id.get(raw["id"]) or by_text.get(_norm_key(raw["text"]))
        if prev:
            used.add(str(prev.get("id")))
        item = dict(prev or {})
        item.update({"id": raw["id"], "text": raw["text"], "kind": raw["kind"]})
        # статус человека главнее статуса из источника (кроме явного отзыва пункта)
        if not prev:
            item["status"] = raw["status"]
        item.setdefault("status", "proposed")
        item.setdefault("thread", [])
        item.setdefault("needs_material", False)
        item.setdefault("discussing", False)
        item["updated_at"] = int(item.get("updated_at") or 0)
        out.append(item)
    # пункт пропал из источника, но человек по нему отвечал — не теряем работу
    for prev in stored:
        if str(prev.get("id")) in used:
            continue
        if prev.get("thread"):
            out.append(dict(prev))
    return out[:MAX_ITEMS]


def _state_of(store: dict, branches: list) -> str:
    if store.get("handed_over"):
        return "handed_over"
    if store.get("approved_at") and not store.get("reopened_at"):
        return "approved"
    items = store.get("items") or []
    if not items and not branches:
        return "none"
    if any(e.get("kind") != "reply" for i in items for e in (i.get("thread") or [])):
        return "discussing"
    return "draft"


def _branches(cfg, room, rid: str) -> list:
    """Ветки из «Предложения руководителя» — без второго источника."""
    try:
        proposal = _items_mod().sync(cfg, room, rid)
    except Exception:                          # noqa: BLE001 - ветки вторичны для плана
        proposal = None
    out = []
    for branch in (proposal or {}).get("branches") or []:
        if not isinstance(branch, dict):
            continue
        decision = _text(branch.get("decision"), 16).lower() or "pending"
        out.append({"id": _text(branch.get("id"), 16), "title": _text(branch.get("title"), 120),
                    "status": BRANCH_STATUS.get(decision, "proposed"),
                    "custom_text": _text(branch.get("custom_text"), MAX_TEXT),
                    "task_id": branch.get("task_id") or None,
                    "goal": _text(branch.get("goal"), 600)})
    return out


def _fingerprint(items: list) -> str:
    return json.dumps(
        [(i.get("id"), i.get("text"), i.get("kind"), i.get("status"),
          bool(i.get("needs_material")), bool(i.get("discussing")),
          [(e.get("id"), e.get("kind"), e.get("at")) for e in i.get("thread") or []])
         for i in items], ensure_ascii=False, sort_keys=True)


def sync(cfg, room, rid: str, thread=None, meta=None) -> dict:
    """Прочитать план заново: пункты руководителя + ответы человека, без потери работы."""
    room_id = _room_id(room)
    if not room_id or not rid:
        raise PlansError("Не указана комната или задача", "bad_request", 400)
    existed = load(cfg, room_id, rid)
    store = existed or _empty(rid)
    before = _fingerprint(store.get("items") or [])
    old_sig = str(store.get("source") or "")
    src = _source(cfg, room, rid, thread, meta)
    merged = _merge_items(store.get("items") or [], src["items"])
    replies = _lead_replies(cfg, room, rid, merged, thread)
    for item_id, entry in replies:
        item = next((i for i in merged if i.get("id") == item_id), None)
        if not item:
            continue
        item.setdefault("thread", []).append(entry)
        item["thread"] = item["thread"][-MAX_THREAD:]
        item["discussing"] = True            # ответ руководителя = «обсуждается»
        item["updated_at"] = max(int(item.get("updated_at") or 0), int(entry["at"]))
    store["items"] = merged
    dirty = existed is None or _fingerprint(merged) != before
    if src["signature"] and src["signature"] != old_sig:
        store["source"] = src["signature"]
        store["source_comment"] = src["comment_id"]
        if existed is not None:
            store["version"] = int(store.get("version") or 1) + 1
        dirty = True
    if dirty:
        try:
            return save(cfg, room_id, store)
        except Exception:                      # noqa: BLE001 - чтение важнее записи
            return store
    return store


def get(cfg, room, rid: str, thread=None, meta=None) -> dict:
    """План (сохранённый + свежие пункты), без записи при отсутствии изменений."""
    return sync(cfg, room, rid, thread, meta)


# ---------------------------------------------------------------- вид для API
def view(cfg, room, rid: str, thread=None, meta=None) -> dict:
    """Форма общего контракта: {state, version, agreed, total, items, branches} + служебное."""
    store = sync(cfg, room, rid, thread, meta)
    branches = _branches(cfg, room, rid)
    items = []
    for item in store.get("items") or []:
        items.append({"id": item.get("id"), "text": item.get("text"),
                      "kind": item.get("kind"), "status": item.get("status"),
                      "needs_material": bool(item.get("needs_material")),
                      "discussing": bool(item.get("discussing")),
                      "thread": list(item.get("thread") or []),
                      "updated_at": int(item.get("updated_at") or 0)})
    agreed = sum(1 for item in items if item["status"] == "agreed")
    state = _state_of(store, branches)
    return {"state": state, "version": int(store.get("version") or 1),
            "agreed": agreed, "total": len(items), "items": items, "branches": branches,
            "disputed": sum(1 for item in items if item["status"] == "disputed"),
            "approved_at": int(store.get("approved_at") or 0),
            "reopened_at": int(store.get("reopened_at") or 0),
            "lead_waiting": store.get("lead_waiting"),
            "handed_over": store.get("handed_over")}


def attach(cfg, room, rec, detail: dict) -> None:
    """Добавить `plan` в детали задачи. Сбой страницу не роняет."""
    if not isinstance(detail, dict):
        return
    rid = str(detail.get("id") or (rec or {}).get("root_id") or "")
    try:
        # 1.18.2: лента уже собрана в детали — не читаем её из доски второй раз.
        thread = detail.get("thread") if isinstance(detail.get("thread"), list) else None
        detail["plan"] = (view(cfg, room, rid, thread, detail.get("metadata"))
                          if rid else _none_view())
    except Exception:                          # noqa: BLE001 - план вторичен для страницы
        detail.setdefault("plan", _none_view())


def _none_view() -> dict:
    return {"state": "none", "version": 0, "agreed": 0, "total": 0, "items": [],
            "branches": [], "disputed": 0, "approved_at": 0, "reopened_at": 0,
            "lead_waiting": None, "handed_over": None}


# ---------------------------------------------------------------- сообщение руководителю
def _tell_lead(cfg, room, rid: str, store: dict, key: str, body: str) -> tuple:
    """Одно явное сообщение руководителю на нажатие (повтор в окне 60 с — без дубля)."""
    now = _now()
    last = store.get("last_lead_msg") or {}
    if str(last.get("key") or "") == key and now - int(last.get("at") or 0) < MSG_WINDOW_S:
        return store, "", True
    try:
        _engine().act(cfg, _board(room), rid, "comment",
                      text=body[:MAX_TEXT], author=HUMAN_AUTHOR)
    except Exception as exc:                   # noqa: BLE001 - ответ уже сохранён
        return store, "Ответ сохранён, но руководителю сообщить не удалось: %s" % str(exc)[:160], False
    store["last_lead_msg"] = {"key": key, "at": now}
    return store, "", False


def _waiting(store: dict, item_id: str, response: str, duplicate: bool = False) -> None:
    """Отметка «ждёт руководителя» по последнему ответу человека."""
    prev = store.get("lead_waiting") or {}
    entry = {"since": int(prev.get("since") or _now()), "at": _now(),
             "item_id": str(item_id), "response": str(response)}
    if duplicate:
        entry["duplicate"] = True
    store["lead_waiting"] = entry


# ---------------------------------------------------------------- действия человека
def _find(cfg, room, rid: str, item_id: str) -> tuple:
    store = sync(cfg, room, rid)
    if int(store.get("approved_at") or 0) and not int(store.get("reopened_at") or 0):
        raise PlansError("План уже согласован — нажмите «Открыть план снова», чтобы менять пункты",
                         "plan_approved", 409, {"rid": rid})
    if store.get("handed_over"):
        raise PlansError("План уже передан в другую комнату — менять пункты поздно",
                         "plan_handed_over", 409, {"rid": rid})
    items = store.get("items") or []
    if not items:
        raise PlansError("Руководитель ещё не составил план этой задачи — отвечать не по чему",
                         "no_plan", 409, {"rid": rid})
    item = next((i for i in items if str(i.get("id")) == str(item_id)), None)
    if item is None:
        raise PlansError("Такого пункта в плане нет", "item_not_found", 404, {"item_id": item_id})
    return store, item


def _attachments(raw) -> list:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise PlansError("attachments: ожидается список путей", "bad_attachments", 400,
                         {"field": "attachments"})
    out = []
    for value in raw[:MAX_ATTACH]:
        if not isinstance(value, str) or not value.strip():
            raise PlansError("attachments: в списке пустая строка", "bad_attachments", 400,
                             {"field": "attachments"})
        out.append(_text(value, 400))
    return out


def item_response(cfg, room, rid: str, item_id: str, response: str, text: str = "",
                  attachments=None) -> dict:
    """Ответ человека по пункту: agree | disagree | material | discuss."""
    response = _text(response, 16).lower()
    if response not in RESPONSES:
        raise PlansError("По пункту ответы: «Согласен», «Не согласен», «Нужен материал», "
                         "«Обсудить»", "bad_response", 400, {"allowed": list(RESPONSES)})
    store, item = _find(cfg, room, rid, item_id)
    body = _text(text, MAX_TEXT)
    files = _attachments(attachments)
    if response == "disagree" and not body and not files:
        raise PlansError("«Не согласен» — напишите свой вариант или приложите файл",
                         "text_required", 400, {"field": "text", "item_id": item["id"]})
    entry = {"id": "h%d" % _now(), "at": _now(), "by": "human", "kind": response,
             "text": body, "attachments": files, "comment_id": ""}
    thread = list(item.get("thread") or [])
    thread.append(entry)
    item["thread"] = thread[-MAX_THREAD:]
    item["updated_at"] = entry["at"]
    item["discussing"] = response in ("disagree", "discuss")
    if response == "agree":
        item["status"] = "agreed"
        item["discussing"] = False
    elif response == "disagree":
        item["status"] = "disputed"
    elif response == "material":
        item["needs_material"] = True
    label = {"agree": "согласен с пунктом", "disagree": "не согласен с пунктом",
             "material": "нужен материал по пункту", "discuss": "хочет обсудить пункт"}[response]
    tail = ""
    if files:
        tail = " Вложений: %d." % len(files)
    body_msg = "[Михаил · %s] «%s»%s" % (label, item["text"],
                                         (" — " + body if body else "") + tail)
    key = "item:%s:%s:%s" % (item["id"], response,
                             hashlib.sha1((body + "|".join(files)).encode("utf-8")).hexdigest()[:10])
    store, warning, duplicate = _tell_lead(cfg, room, rid, store, key, body_msg)
    _waiting(store, item["id"], response, duplicate)
    store = save(cfg, _room_id(room), store)
    message = {"agree": "Согласовано: «%s».",
               "disagree": "Ваш вариант отправлен руководителю — пункт «%s» обсуждается.",
               "material": "Материал отправлен: руководитель переделает пункт «%s».",
               "discuss": "Обсуждение по пункту «%s» начато — руководитель ответит."}[response] % item["text"]
    payload = {"ok": True, "action": "plan_item", "item_id": item["id"],
               "message": message, "plan": view(cfg, room, rid)}
    if warning:
        payload["warning"] = warning
    return payload


def approve(cfg, room, rid: str, allow_disputed: bool = False) -> dict:
    """Согласовать план. Спорные/несогласованные — только с явным allow_disputed."""
    store = sync(cfg, room, rid)
    branches = _branches(cfg, room, rid)
    items = store.get("items") or []
    if not items and not branches:
        raise PlansError("Плана ещё нет — согласовывать нечего", "no_plan", 409, {"rid": rid})
    if store.get("handed_over"):
        raise PlansError("План уже передан в другую комнату", "plan_handed_over", 409, {"rid": rid})
    open_items = [i for i in items if i.get("status") in ("proposed", "disputed")]
    if open_items and not allow_disputed:
        raise PlansError("Есть %d несогласованных пунктов — ответьте по каждому или "
                         "подтвердите «согласовать со спорными»" % len(open_items),
                         "disputed_items", 409,
                         {"count": len(open_items),
                          "items": [{"id": i["id"], "text": i["text"], "status": i["status"]}
                                    for i in open_items[:MAX_ITEMS]]})
    already = bool(store.get("approved_at")) and not store.get("reopened_at")
    store["approved_at"] = _now()
    store["reopened_at"] = 0
    if not already:
        store["version"] = int(store.get("version") or 1) + 1
    agreed = sum(1 for i in items if i.get("status") == "agreed")
    total = len(items)
    note = (" со спорными (%d)" % (total - agreed)) if allow_disputed and total > agreed else ""
    store, warning, _dup = _tell_lead(
        cfg, room, rid, store, "approve:%d" % store["approved_at"],
        "[Михаил · план согласован] Согласовано %d из %d%s. Пункты переделывать не нужно — "
        "можно выпускать результат." % (agreed, total, note))
    store = save(cfg, _room_id(room), store)
    _spec_hook("on_plan_approved", cfg, rid)
    payload = {"ok": True, "action": "plan_approve", "duplicate": already,
               "message": ("План уже был согласован." if already else
                           "План согласован: %d из %d%s." % (agreed, total, note)),
               "plan": view(cfg, room, rid)}
    if warning:
        payload["warning"] = warning
    return payload


def reopen(cfg, room, rid: str, text: str = "") -> dict:
    """Открыть согласованный план снова (пункты снова можно менять)."""
    store = sync(cfg, room, rid)
    if store.get("handed_over"):
        raise PlansError("План уже передан в другую комнату — открыть заново нельзя",
                         "plan_handed_over", 409, {"rid": rid})
    if not store.get("approved_at") and not store.get("items") and not _branches(cfg, room, rid):
        raise PlansError("Плана ещё нет — открывать нечего", "no_plan", 409, {"rid": rid})
    already = bool(store.get("reopened_at")) and not store.get("approved_at")
    store["reopened_at"] = _now()
    store["approved_at"] = 0
    if not already:
        store["version"] = int(store.get("version") or 1) + 1
    note = _text(text, MAX_TEXT)
    store, warning, _dup3 = _tell_lead(
        cfg, room, rid, store, "reopen:%d" % store["reopened_at"],
        "[Михаил · план открыт снова]%s" % ((" — " + note) if note else ""))
    store = save(cfg, _room_id(room), store)
    _spec_hook("on_plan_reopened", cfg, rid)
    payload = {"ok": True, "action": "plan_reopen", "duplicate": already,
               "message": "План открыт снова — пункты можно менять.",
               "plan": view(cfg, room, rid)}
    if warning:
        payload["warning"] = warning
    return payload


def branch_decide(cfg, room, rid: str, branch_id: str, decision: str, text: str = "") -> dict:
    """Решение по ветке («Да / Нет / Свой вариант») — через «Предложение руководителя»."""
    decision = _text(decision, 16).lower()
    if decision not in ("yes", "no", "custom"):
        raise PlansError("По ветке ответы: «Да», «Нет», «Свой вариант»", "bad_decision", 400,
                         {"allowed": ["yes", "no", "custom"]})
    if not str(branch_id or "").strip():
        raise PlansError("Не сказано, по какой ветке решение", "branch_required", 400,
                         {"field": "branch_id"})
    body = _text(text, MAX_TEXT)
    if decision == "custom" and not body:
        raise PlansError("«Свой вариант» — напишите, что изменить в ветке", "text_required",
                         400, {"field": "text", "branch_id": branch_id})
    try:
        result = _items_mod().decide(cfg, room, rid, str(branch_id), decision, body)
    except Exception as exc:                   # noqa: BLE001 - отказы домена → PlansError
        code = str(getattr(exc, "code", "") or "bad_request")
        http = int(getattr(exc, "http", 400) or 400)
        raise PlansError(str(getattr(exc, "message", exc) or "Ветку решить нельзя"),
                         code, http, dict(getattr(exc, "detail", {}) or {})) from None
    store = sync(cfg, room, rid)
    title = ""
    for branch in (result.get("proposal") or {}).get("branches") or []:
        if str(branch.get("id")) == str(branch_id):
            title = _text(branch.get("title"), 120)
    label = {"yes": "да", "no": "нет", "custom": "свой вариант"}[decision]
    store, warning, duplicate = _tell_lead(
        cfg, room, rid, store, "branch:%s:%s:%s" % (branch_id, decision,
                                                    hashlib.sha1(body.encode("utf-8")).hexdigest()[:10]),
        "[Михаил · решение по ветке] «%s»: %s.%s" % (title or branch_id, label,
                                                     (" " + body) if body else ""))
    _waiting(store, str(branch_id), decision, duplicate)
    store = save(cfg, _room_id(room), store)
    payload = {"ok": True, "action": "branch_decide", "branch_id": str(branch_id),
               "message": result.get("message") or "Решение сохранено.",
               "plan": view(cfg, room, rid)}
    if warning:
        payload["warning"] = warning
    return payload


def mark_handed_over(cfg, room, rid: str, room_to: str = "", doc: str = "",
                     task_id: str = "") -> dict:
    """Отметить план переданным в другую комнату (зовёт пакет B2, «пакет»)."""
    store = sync(cfg, room, rid)
    if not store.get("approved_at"):
        raise PlansError("Передать можно только согласованный план", "plan_not_approved", 409,
                         {"rid": rid})
    store["handed_over"] = {"at": _now(), "room_id": _text(room_to, 64),
                            "doc": _text(doc, 600), "task_id": _text(task_id, 32) or None}
    store["version"] = int(store.get("version") or 1) + 1
    return save(cfg, _room_id(room), store)


__all__ = ["PlansError", "PLAN_STATES", "ITEM_KINDS", "ITEM_STATUSES", "RESPONSES",
           "THREAD_KINDS", "BRANCH_STATUS", "plan_path", "plans_dir", "load", "save",
           "sync", "get", "view", "attach", "item_response", "approve", "reopen",
           "branch_decide", "mark_handed_over"]
