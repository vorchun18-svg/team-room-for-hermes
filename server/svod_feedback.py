"""Обсуждение внутри свода — сервер (волна 33, пакет S3; Д68, Д42, Д56-сервер).

Зачем
-----
Свод — картина результата, и обсуждают его ТАМ ЖЕ: поле внизу свода, «Отправить» —
это и есть доработка. Отдельного блока «Доработать» больше нет, но серверное
действие остаётся (совместимость, Д56).

Что делает этот модуль
----------------------
* ``send_to_lead(rid, text, anchor=None, intent="feedback")`` — ОДНО сообщение
  руководителю: запись «ждёт руководителя», комментарий в ленте задачи и карточка
  «Уточнение» тому же руководителю (механизм ``thread.post_svod_feedback``).
  Остановленного руководителя будит штатный ``svod_live.resume_leader`` (Д32).
* Серия замечаний в течение :data:`MERGE_WINDOW_S` секунд склеивается в ОДНО
  сообщение: у открытой карточки «Уточнение» новый текст идёт комментарием, а в
  хранилище остаётся одна запись с накопленным текстом.
* Хранение — ``data/state/svod-feedback/<rid>.json`` (K3). Новая версия свода
  закрывает прошлые замечания: ``status: answered``, ``answered_in = версия``.
* Ни решений, ни вопросов модуль не создаёт: он только передаёт слова человека.

Чего здесь НЕТ
--------------
* Своего SQL и своего запуска моделей: доставка — существующий механизм
  «Уточнения», пробуждение — ``engine_write.resume_card`` (только вызов).
* Второго источника версии свода: версию даёт ``svod_live.version_of``.

Поля и действия — ``docs/status/w33-s3-api.md`` (свод — в ``docs/API.md``).
"""
from __future__ import annotations

import hashlib
import time
from pathlib import Path

try:  # пакетный и «плоский» импорт
    from . import statefiles as sf
    from .app_common import MAX_ATTACH, MAX_NOTE
except ImportError:  # pragma: no cover
    import statefiles as sf                    # type: ignore
    from app_common import MAX_ATTACH, MAX_NOTE  # type: ignore

FEEDBACK_DIR = "svod-feedback"

#: Серия замечаний в этом окне — одно сообщение руководителю (K3).
MERGE_WINDOW_S = 60
#: Сколько замечаний видит интерфейс (последние; K3).
ITEMS_SHOWN = 20
#: Сколько записей храним (история нужна для «учтено в vN», но не бесконечно).
ITEMS_KEPT = 60
#: Вид привязки замечания к месту свода.
ANCHOR_KINDS = ("block", "paragraph", "decision", "file")
#: Зачем пишут: обычное замечание или просьба собрать картину (K2/K3).
INTENTS = ("feedback", "build_picture")
#: Состояние замечания: отправлено, учтено новой версией.
STATUSES = ("sent", "answered")
#: Откуда запись: поле свода или старое действие «Доработать» (Д56).
SOURCES = ("svod", "rework")

#: Подпись статуса «ждёт руководителя» (то же слово, что у ответов, Д42).
WAITING_LABEL = "ждёт руководителя"
#: Заголовок сообщения руководителю: версия свода видна сразу.
MARK_FEEDBACK = "[обсуждение свода v%d]"
MARK_BUILD_PICTURE = "[сборка картины свода v%d]"
#: Что человеку показывает ответ на «Отправить».
SENT_TEXT = "Замечание отправлено руководителю — он учтёт его в следующей версии свода."
MERGED_TEXT = "Замечание добавлено к тому же сообщению руководителю — он увидит его целиком."
PICTURE_TEXT = "Просьба собрать картину отправлена руководителю — он соберёт её из готовых файлов."
#: Отказ замороженной задаче (Д30-D1): у человека должна быть кнопка.
FROZEN_TEXT = ("Задача принята — она заморожена. Нажмите «Вернуть в работу», "
               "чтобы обсуждать свод дальше")
FROZEN_ACTION = {"id": "reopen_accepted", "label": "Вернуть в работу"}
#: Подписи якорей — одни для сервера, интерфейса и тестов.
ANCHOR_RU = {"block": "к блоку", "paragraph": "к абзацу",
             "decision": "к решению", "file": "к файлу"}


class FeedbackError(Exception):
    """Замечание не принято: машинный код, русский текст, HTTP-подсказка."""

    def __init__(self, message: str, code: str = "bad_request", http: int = 400,
                 detail: dict | None = None):
        super().__init__(message)
        self.message = str(message or "Замечание не отправлено")
        self.code = str(code or "bad_request")
        self.http = int(http or 400)
        self.detail = dict(detail or {})


# --------------------------------------------------------------- мелкое ----
def _now(now=None) -> int:
    return int(now if now is not None else time.time())


def _int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _text(value, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def _one_line(value, limit: int = 160) -> str:
    return " ".join(str(value or "").split())[:limit]


def feedback_path(cfg, rid: str) -> Path:
    """``data/state/svod-feedback/<rid>.json`` — одно место на задачу (K3)."""
    base = Path(getattr(cfg, "data_dir", "") or ".")
    return base / "state" / FEEDBACK_DIR / ("%s.json" % str(rid or ""))


# ------------------------------------------------------------- хранение ----
def _empty(rid: str) -> dict:
    return {"rid": str(rid), "svod_version_seen": 0, "next_id": 1, "items": [],
            "last_message": None, "updated_at": 0}


def _norm_anchor(raw) -> dict | None:
    """Якорь замечания: вид, id, заголовок. Пустой якорь — «ко всему своду»."""
    if raw in (None, "", {}):
        return None
    if not isinstance(raw, dict):
        raise FeedbackError("anchor: ожидается объект {kind, id, title}", "bad_anchor")
    kind = str(raw.get("kind") or "").strip().lower()
    if kind not in ANCHOR_KINDS:
        raise FeedbackError("Неизвестное место замечания — выберите блок, абзац, "
                            "решение или файл", "bad_anchor",
                            detail={"field": "anchor", "allowed": list(ANCHOR_KINDS)})
    ident = _one_line(raw.get("id"), 80)
    title = _one_line(raw.get("title"), 200)
    if not ident and not title:
        raise FeedbackError("Замечание привязано к пустому месту — выберите блок "
                            "или абзац свода", "empty_anchor", detail={"field": "anchor"})
    return {"kind": kind, "id": ident, "title": title}


def anchor_label(anchor) -> str:
    """«к блоку «Витрина»», «к абзацу 3» — человеческая подпись якоря."""
    if not isinstance(anchor, dict) or not (anchor.get("kind") or anchor.get("id")):
        return ""
    head = ANCHOR_RU.get(str(anchor.get("kind") or ""), "к месту свода")
    title = str(anchor.get("title") or "").strip()
    ident = str(anchor.get("id") or "").strip()
    if title:
        return "%s «%s»" % (head, title)
    return "%s %s" % (head, ident) if ident else head


def _norm_item(raw, index: int) -> dict | None:
    if not isinstance(raw, dict):
        return None
    text = str(raw.get("text") or "")
    if not text.strip():
        return None
    item = {
        "id": str(raw.get("id") or ("sf_%d" % index)),
        "at": _int(raw.get("at"), 0),
        "since": _int(raw.get("since"), _int(raw.get("at"), 0)),
        "text": text,
        "anchor": _norm_anchor(raw.get("anchor")) if raw.get("anchor") else None,
        "svod_version": _int(raw.get("svod_version"), 0),
        "status": str(raw.get("status") or "sent"),
        "answered_in": _int(raw.get("answered_in"), 0),
        "intent": str(raw.get("intent") or "feedback"),
        "source": str(raw.get("source") or "svod"),
        "attachments": [str(p) for p in (raw.get("attachments") or []) if str(p).strip()],
        "merged_count": max(0, _int(raw.get("merged_count"), 0)),
    }
    anchors = []
    for raw_anchor in raw.get("anchors") or []:
        anchor = _norm_anchor(raw_anchor)
        if anchor and (anchor.get("kind"), anchor.get("id")) not in \
                [(a.get("kind"), a.get("id")) for a in anchors]:
            anchors.append(anchor)
    if not anchors and item["anchor"]:
        anchors = [item["anchor"]]
    item["anchors"] = anchors
    if item["status"] not in STATUSES:
        item["status"] = "sent"
    if item["intent"] not in INTENTS:
        item["intent"] = "feedback"
    if item["source"] not in SOURCES:
        item["source"] = "svod"
    return item


def _norm_store(data, rid: str) -> dict:
    data = data if isinstance(data, dict) else {}
    store = _empty(rid)
    store.update({key: data[key] for key in store if key in data})
    store["rid"] = str(rid)
    store["svod_version_seen"] = max(0, _int(store.get("svod_version_seen"), 0))
    store["next_id"] = max(1, _int(store.get("next_id"), 1))
    items = []
    for index, raw in enumerate(data.get("items") or [], start=1):
        item = _norm_item(raw, index)
        if item:
            items.append(item)
    store["items"] = items[-ITEMS_KEPT:]
    store["last_message"] = store.get("last_message") if isinstance(store.get("last_message"), dict) else None
    store["updated_at"] = _int(store.get("updated_at"), 0)
    return store


def load(cfg, rid: str) -> dict:
    """Замечания задачи с диска; нет файла — пустое хранилище (старая задача)."""
    if cfg is None:
        return _empty(rid)
    try:
        data = sf.read_json(feedback_path(cfg, rid), None)
    except Exception:  # noqa: BLE001 - испорченный файл не должен ломать страницу
        data = None
    return _norm_store(data, rid)


def save(cfg, rid: str, store: dict) -> dict:
    """Записать хранилище атомарно, под блокировкой файла."""
    store = _norm_store(store, rid)
    store["updated_at"] = _now()
    if cfg is None:                     # моки/тесты без данных: работаем в памяти
        return store
    path = feedback_path(cfg, rid)
    try:
        with sf.lock_for(path):
            path.parent.mkdir(parents=True, exist_ok=True)
            sf.write_json_atomic(path, store)
    except Exception as exc:            # noqa: BLE001 - отказ записи говорим человеку
        raise FeedbackError("Не удалось сохранить замечание: %s" % _one_line(exc),
                            "storage_error", 500, {"reason": "storage"}) from exc
    return store


# --------------------------------------------------------------- чтение ----
def view(store: dict) -> dict:
    """Поле ``svod_feedback`` в ``GET /api/requests/<rid>`` (K3)."""
    store = _norm_store(store or {}, str((store or {}).get("rid") or ""))
    items = [dict(item) for item in store["items"][-ITEMS_SHOWN:]]
    open_items = [item for item in items if item["status"] == "sent"]
    return {
        "open": bool(open_items),
        "waiting": len(open_items),
        "label": WAITING_LABEL if open_items else "",
        "items": items,
        "total": len(store["items"]),
        "svod_version_seen": store["svod_version_seen"],
        "limits": {"items_shown": ITEMS_SHOWN, "merge_window_s": MERGE_WINDOW_S},
    }


def attach(cfg, room, rid: str, detail: dict) -> dict:
    """Поле ``svod_feedback`` в деталях задачи + закрытие замечаний новой версией.

    Новая версия свода (``svod_live.version_of``) закрывает прошлые замечания:
    ``status: answered``, ``answered_in = версия``. Старая задача без файла
    получает пустое поле — интерфейс показывает прежний вид, ничего не падает.
    """
    if not isinstance(detail, dict):
        return {}
    store = load(cfg, rid)
    version = version_of(detail)
    changed = False
    if version > int(store.get("svod_version_seen") or 0):
        closed = False
        for item in store["items"]:
            if item["status"] == "sent":
                item["status"] = "answered"
                item["answered_in"] = version
                closed = True
        store["svod_version_seen"] = version
        # Файл не заводим на пустом месте: у старой задачи чтение не должно писать.
        changed = closed or bool(store["items"])
    if changed:
        store = save(cfg, rid, store)
    detail["svod_feedback"] = view(store)
    return detail["svod_feedback"]


def version_of(detail) -> int:
    """Номер показанной версии свода (0 — свода ещё нет)."""
    try:
        mod = _svod()
        return _int((mod.version_of(detail) or (0, 0))[1], 0)
    except Exception:  # noqa: BLE001 - подпись версии не должна ронять чтение
        return 0


# ------------------------------------------------------------- сообщение ---
def mark_text(version: int, intent: str = "feedback") -> str:
    """Заголовок сообщения руководителю: «[обсуждение свода v3] …»."""
    template = MARK_BUILD_PICTURE if intent == "build_picture" else MARK_FEEDBACK
    return template % max(0, int(version or 0))


def anchor_labels(anchors) -> list[str]:
    """Подписи всех якорей серии без повторов (P2-1)."""
    labels: list = []
    for anchor in anchors if isinstance(anchors, list) else []:
        label = anchor_label(anchor)
        if label and label not in labels:
            labels.append(label)
    return labels


def format_item(item: dict) -> str:
    """Одна строка замечания с якорем: «к блоку «Витрина»: …»."""
    labels = anchor_labels(item.get("anchors"))
    if not labels:
        labels = anchor_labels([item.get("anchor")])
    body = str(item.get("text") or "").strip()
    if labels:
        return "%s: %s" % ("; ".join(labels), body)
    return body


def message_text(items: list, version: int, intent: str = "feedback") -> str:
    """Текст одного сообщения руководителю — тот же, что видит человек в ленте."""
    rows = [item for item in (items or []) if isinstance(item, dict)]
    lines = [mark_text(version, intent)]
    if len(rows) > 1:
        for number, item in enumerate(rows, start=1):
            lines.append("%d) %s" % (number, format_item(item)))
    elif rows:
        lines.append(format_item(rows[0]))
    return "\n".join(line for line in lines if line)


# -------------------------------------------------------------- запись -----
def _attachments_mod():
    try:
        from . import attachments as mod       # type: ignore
    except ImportError:                        # pragma: no cover
        import attachments as mod              # type: ignore
    return mod


def _check_attachments(raw, confirm_secret: bool = False) -> list:
    """Вложения замечания: те же правила, что у сообщения в ленту."""
    if raw in (None, "", []):
        return []
    if not isinstance(raw, list):
        raise FeedbackError("Вложения: ожидается список путей к файлам", "bad_attachments",
                            detail={"field": "attachments"})
    if len(raw) > MAX_ATTACH:
        raise FeedbackError("Вложений слишком много: %d, а можно не больше %d"
                            % (len(raw), MAX_ATTACH), "bad_attachments",
                            detail={"field": "attachments", "limit": MAX_ATTACH})
    paths = []
    for value in raw:
        if not isinstance(value, str) or not value.strip():
            raise FeedbackError("Путь вложения пуст — выберите файл заново",
                                "bad_attachments", detail={"field": "attachments"})
        if "\x00" in value:
            raise FeedbackError("В пути вложения недопустимый символ", "bad_attachments",
                                detail={"field": "attachments"})
        paths.append(value.strip())
    try:
        return list(_attachments_mod().check_all(paths, bool(confirm_secret),
                                                 limit=MAX_ATTACH) or [])
    except Exception as exc:  # noqa: BLE001 - AttachmentError и любой сбой проверки
        raise FeedbackError(str(getattr(exc, "message", "") or "Вложение не принято"),
                            str(getattr(exc, "code", "") or "bad_attachments"),
                            int(getattr(exc, "status", 400) or 400),
                            dict(getattr(exc, "detail", {}) or {})) from exc


def record(cfg, rid: str, text: str, anchor=None, intent: str = "feedback", *,
           attachments=None, version: int = 0, now=None, source: str = "svod",
           confirm_secret: bool = False) -> dict:
    """Добавить замечание в хранилище (без отправки). Возвращает ``{store, item, merged}``.

    Серия в окне :data:`MERGE_WINDOW_S` секунд с той же версией свода склеивается в
    ОДНУ запись: руководителю не приходит по сообщению на каждую фразу. Якоря
    разных замечаний серии собираются в один список — сравнение якоря больше не
    мешает склейке (P2-1).
    """
    rid = str(rid or "").strip()
    if not rid:
        raise FeedbackError("Не указана задача", "bad_rid")
    intent = str(intent or "feedback").strip().lower() or "feedback"
    if intent not in INTENTS:
        raise FeedbackError("Неизвестное назначение замечания", "bad_intent",
                            detail={"field": "intent", "allowed": list(INTENTS)})
    source = str(source or "svod").strip().lower()
    if source not in SOURCES:
        source = "svod"
    note = str(text or "")
    files = _check_attachments(attachments, confirm_secret)
    if not note.strip() and not files:
        raise FeedbackError("Замечание пустое — напишите, что изменить в своде, "
                            "или приложите файл", "empty_text", detail={"field": "text"})
    if len(note) > MAX_NOTE:
        raise FeedbackError("Замечание слишком длинное: %d знаков, а можно не больше %d. "
                            "Сократите текст." % (len(note), MAX_NOTE), "text_too_long",
                            detail={"field": "text", "length": len(note), "limit": MAX_NOTE})
    if "\x00" in note:
        raise FeedbackError("В тексте недопустимый символ", "bad_text", detail={"field": "text"})
    anchor = _norm_anchor(anchor)
    stamp = _now(now)
    version = max(0, _int(version, 0))

    store = load(cfg, rid)
    last = store["items"][-1] if store["items"] else None
    merged = bool(
        last
        and last["status"] == "sent"
        and last["intent"] == intent
        and int(last.get("svod_version") or 0) == version
        and stamp - _int(last.get("at"), 0) < MERGE_WINDOW_S
        and stamp >= _int(last.get("at"), 0)
    )
    if merged:
        last["text"] = (str(last["text"]).rstrip() + "\n\n" + note.strip()).strip()
        last["at"] = stamp
        last["merged_count"] = _int(last.get("merged_count"), 0) + 1
        anchors = last.get("anchors")
        if not isinstance(anchors, list):
            anchors = [last.get("anchor")] if isinstance(last.get("anchor"), dict) else []
        anchors = [a for a in anchors if isinstance(a, dict)]
        if anchor and all((a.get("id"), a.get("kind")) != (anchor.get("id"), anchor.get("kind"))
                          for a in anchors):
            anchors.append(anchor)
        last["anchors"] = anchors
        if anchor and not isinstance(last.get("anchor"), dict):
            last["anchor"] = anchor
        for path in files:
            if path not in last["attachments"]:
                last["attachments"].append(path)
        item = last
    else:
        number = int(store.get("next_id") or 1)
        item = {
            "id": "sf_%d" % number, "at": stamp, "since": stamp,
            "text": note.strip(), "anchor": anchor,
            "anchors": [anchor] if anchor else [],
            "svod_version": version,
            "status": "sent", "answered_in": 0, "intent": intent, "source": source,
            "attachments": list(files), "merged_count": 0,
        }
        store["items"].append(item)
        store["items"] = store["items"][-ITEMS_KEPT:]
        store["next_id"] = number + 1
    if version > int(store.get("svod_version_seen") or 0):
        store["svod_version_seen"] = version
    store = save(cfg, rid, store)
    keep = next((row for row in store["items"] if row["id"] == item["id"]), item)
    return {"store": store, "item": keep, "merged": merged}


# ------------------------------------------------------------ окружение ----
def _config():
    try:
        from . import config as mod            # type: ignore
    except ImportError:                        # pragma: no cover
        import config as mod                  # type: ignore
    return mod


def _svod():
    try:
        from . import svod_live as mod         # type: ignore
    except ImportError:                        # pragma: no cover
        import svod_live as mod               # type: ignore
    return mod


def _thread():
    try:
        from . import thread as mod            # type: ignore
    except ImportError:                        # pragma: no cover
        import thread as mod                  # type: ignore
    return mod


def _engine_read():
    try:
        from . import engine_read as mod       # type: ignore
    except ImportError:                        # pragma: no cover
        import engine_read as mod             # type: ignore
    return mod


def _registry():
    try:
        from . import registry as mod          # type: ignore
    except ImportError:                        # pragma: no cover
        import registry as mod                # type: ignore
    return mod


def _rooms():
    try:
        from . import rooms as mod             # type: ignore
    except ImportError:                        # pragma: no cover
        import rooms as mod                   # type: ignore
    return mod


def find_room(cfg, rid: str) -> tuple:
    """Комната и запись реестра по id задачи (первая, где задача — корень)."""
    rooms_mod, reg = _rooms(), _registry()
    try:
        listed = rooms_mod.list_rooms(cfg, include_archived=True)
    except Exception:                          # noqa: BLE001 - нет реестра комнат
        listed = []
    for room in listed or []:
        room_id = str((room or {}).get("id") or "")
        if not room_id:
            continue
        try:
            rec = reg.get(cfg, room_id, rid)
        except Exception:                      # noqa: BLE001 - реестр комнаты вторичен
            rec = None
        if rec:
            return room, rec
    raise FeedbackError("Задача не найдена — возможно, её убрали в архив",
                        "not_found", 404, {"rid": rid})


def read_detail(cfg, room, rec, rid: str) -> dict:
    """Деталь задачи для версии свода и состояния руководителя (только чтение)."""
    if not room or not isinstance(rec, dict):
        return {}
    board = str((room or {}).get("board") or getattr(cfg, "board", "") or "")
    try:
        return _engine_read().request_detail(
            cfg, board, rid, room, rec.get("extra_cards") or [], rec.get("critic")) or {}
    except Exception:                          # noqa: BLE001 - подпись версии вторична
        return {}


def _deliver_default(cfg, room, rid: str, items: list, version: int = 0,
                     intent: str = "feedback", attachments=None) -> dict:
    """Доставка по умолчанию — карточка «Уточнение» руководителю (``thread``)."""
    return _thread().post_svod_feedback(cfg, room, rid, items, version=version,
                                        intent=intent, attachments=attachments)


#: Куда уходит сообщение. Тесты подменяют фейком (`engine` в них не поднимается).
DELIVER = None


def _deliver(deliver, cfg, room, rid, items, version, intent, attachments=None) -> dict:
    """Одна форма вызова доставки: ``fn(cfg, room, rid, items, version=, intent=)``."""
    fn = deliver or DELIVER or _deliver_default
    res = fn(cfg, room, rid, items, version=version, intent=intent,
             attachments=list(attachments or []))
    return res if isinstance(res, dict) else {}


def _wake_leader(cfg, room, detail, engine=None) -> dict:
    """Остановленного руководителя будим штатным «Продолжить» (Д32, W32-A2)."""
    if not isinstance(detail, dict) or not detail:
        return {}
    svod = _svod()
    try:
        state = svod.leader_state(detail)
        if not state.get("stopped"):
            return {"status": state.get("status") or "", "stopped": False,
                    "card_id": state.get("card_id") or ""}
        res = svod.resume_leader(cfg, room, detail, engine=engine)
        return {"status": state.get("status") or "", "stopped": True,
                "card_id": state.get("card_id") or "",
                "resumed": bool((res or {}).get("ok")),
                "resumed_text": str((res or {}).get("text") or "")}
    except Exception as exc:                   # noqa: BLE001 - доставка важнее пробуждения
        return {"stopped": False, "error": _one_line(exc)}


# ------------------------------------------------------------- действие ----
def send_to_lead(rid, text, anchor=None, intent="feedback", *, attachments=None,
                 cfg=None, room=None, record_=None, detail=None, now=None,
                 deliver=None, engine=None, confirm_secret: bool = False) -> dict:
    """Отправить замечание человека руководителю — ОДНО сообщение (K3).

    Сигнатура для соседних пакетов: ``send_to_lead(rid, text, anchor=None,
    intent="feedback")``. ``intent="build_picture"`` — просьба собрать картину
    (текст даёт ``server/picture.py``, здесь он не выдумывается).

    Возвращает понятный ответ: что отправлено, кому, какой статус.
    """
    rid = str(rid or "").strip()
    cfg = cfg if cfg is not None else _config().load()
    rec = record_ if isinstance(record_, dict) else None
    if room is None or rec is None:
        room, rec = find_room(cfg, rid)
    if detail is None:
        detail = read_detail(cfg, room, rec, rid)
    version = version_of(detail) if detail else 0
    saved = record(cfg, rid, text, anchor, intent, attachments=attachments,
                   version=version, now=now, source="svod",
                   confirm_secret=confirm_secret)
    item, merged = saved["item"], saved["merged"]
    store = saved["store"]
    # При склейке руководителю уходит только НОВЫЙ текст (в ту же карточку): полный
    # накопленный текст он уже видел, а повтор в ветке читался бы дважды.
    fresh = str(text or "").strip()
    if merged and fresh:
        rows = [dict(item, text=fresh)]
        if len(anchor_labels(item.get("anchors"))) > 1:
            rows[0]["anchor"] = None      # подписи всех якорей уже в `anchors`
    else:
        rows = [item]
    message = message_text(rows, version, intent)
    delivered, warning, card_id, lead = True, "", "", ""
    try:
        res = _deliver(deliver, cfg, room, rid, rows, version, intent,
                       attachments=item.get("attachments") or None)
        card_id = str(res.get("task_id") or res.get("card_id") or "")
        lead = str(res.get("routed_to") or "")
        if res.get("warning"):
            warning = str(res.get("warning"))
    except Exception as exc:                   # noqa: BLE001 - запись уже сохранена
        delivered = False
        warning = "Замечание сохранено, но руководителю сообщить не удалось: %s" % _one_line(exc)
    leader = _wake_leader(cfg, room, detail, engine=engine)
    store["last_message"] = {"at": _now(now), "item_id": item["id"], "card_id": card_id,
                             "merged": bool(merged), "version": version, "text": message}
    try:
        store = save(cfg, rid, store)
    except FeedbackError:
        store = _norm_store(store, rid)
    label = PICTURE_TEXT if intent == "build_picture" else (MERGED_TEXT if merged else SENT_TEXT)
    payload = {
        "ok": True, "action": "svod_feedback", "rid": rid,
        "feedback_id": item["id"], "merged": bool(merged), "delivered": delivered,
        "svod_version": version, "intent": intent,
        "anchor": item.get("anchor"), "anchor_label": anchor_label(item.get("anchor")),
        "status": "sent", "status_label": WAITING_LABEL,
        "message": warning or label,
        "to": lead or "руководитель",
        "sent": {"text": message, "to": lead or "руководитель", "at": _now(now),
                 "card_id": card_id, "merged": bool(merged)},
        "leader": leader, "svod_feedback": view(store),
    }
    return payload


__all__ = ["FeedbackError", "FEEDBACK_DIR", "MERGE_WINDOW_S", "ITEMS_SHOWN", "ANCHOR_KINDS",
           "INTENTS", "STATUSES", "SOURCES", "WAITING_LABEL", "SENT_TEXT", "MERGED_TEXT",
           "PICTURE_TEXT", "FROZEN_TEXT", "FROZEN_ACTION", "ANCHOR_RU", "DELIVER",
           "feedback_path", "load", "save", "view", "attach", "version_of", "mark_text",
           "format_item", "message_text", "anchor_label", "anchor_labels", "record", "find_room",
           "read_detail", "send_to_lead"]
