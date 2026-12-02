"""Свод-картина (волна 33, пакет S2; дефекты 65, 69-данные, 71, 75; контракт K2).

Что это
-------
Свод — КАРТИНА результата, а не журнал: схема блоков с функцией каждого, краткое
«что получилось», действующие решения одной строкой, 1–3 главных файла кнопками.
История, споры и отвергнутые варианты живут в журнале отдельным файлом.

Источник
--------
Блок ``picture`` в мета-данных руководителя — JSON-объект в тексте его комментария
(у комментариев движка нет поля metadata, поэтому JSON живёт в теле, ровно как
``plan_items`` у плана задачи). Берётся ПОСЛЕДНИЙ блок; версия считается по числу
разных картин, а не по числу комментариев.

    {"picture": {
       "result_kind": "code|strategy|research|document|outreach|other",
       "version": 2, "headline": "…", "summary_md": "…",
       "blocks": [{"id": "b1", "title": "…", "function": "…",
                   "status": "done|partial|open",
                   "links": [{"kind": "file|folder|block", "title": "…", "path": "C:/…",
                              "ref": "b2"}]}],
       "edges": [{"from": "b1", "to": "b2", "label": "…"}],
       "decisions": [{"id": "d1", "text": "…"}],
       "key_files": [{"title": "Открыть ТЗ", "path": "C:/…", "kind": "file"}]}}

Приложение ВАЛИДИРУЕТ и УСЕКАЕТ по лимитам (``truncated: true``), но ничего не
додумывает: пустая картина честно ``present: false``. Нет блока — старая задача,
интерфейс показывает прежний свод.

Чего здесь нет
---------------
* Ни одной модели: только чтение уже готовых данных.
* Ни одной записи в доску: ``picture_request`` уходит руководителю общим
  механизмом сообщения (K3), а без него — обычным комментарием от человека.
* Пути файлов не раскрываются: чистоту и размер проверяет ``purity`` только в
  разрешённых каталогах комнаты.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any

try:  # пакетный и «плоский» импорт
    from . import purity as purity_mod
    from . import statefiles as sf
except ImportError:  # pragma: no cover
    import purity as purity_mod                    # type: ignore
    import statefiles as sf                        # type: ignore

#: Виды результата: подписи кнопок и разделов зависят от типа задачи (Д71).
RESULT_KINDS = ("code", "strategy", "research", "document", "outreach", "other")
RESULT_LABELS = {
    "code": {"block": "блок", "blocks": "блоки"},
    "strategy": {"block": "направление", "blocks": "направления"},
    "research": {"block": "вывод", "blocks": "выводы"},
    "document": {"block": "раздел", "blocks": "разделы"},
    "outreach": {"block": "этап", "blocks": "этапы"},
    "other": {"block": "часть", "blocks": "части"},
}
#: Пределы формы картины (K2). Меняются здесь и в контракте — одним местом.
LIMITS = {"blocks_max": 24, "key_files_max": 5, "decisions_max": 12,
          "headline_max": 240, "summary_max": 1500, "block_title_max": 120,
          "function_max": 300, "decision_max": 200, "links_max": 8, "edges_max": 60}
BLOCK_STATUSES = ("done", "partial", "open")
LINK_KINDS = ("file", "folder", "block")
FILE_KINDS = ("file", "folder")

#: Шаблон просьбы «Собрать картину» — один источник для кнопки и для контракта.
BUILD_PICTURE_PROMPT = (
    "Собери картину результата свода из УЖЕ готовых файлов и результатов — работу "
    "не повторяй.\n"
    "1. ТЗ: цель, результаты, пункты-критерии готовности (`tz`), если его ещё нет.\n"
    "2. Картина (`picture`): схема блоков (id, название, функция блока, статус, "
    "ссылки), связи между блоками, действующие решения одной строкой, 1–3 главных "
    "файла, краткое «что получилось» (headline) и пояснение (summary_md), вид "
    "результата (result_kind).\n"
    "3. Итоговые файлы — чистые: без хода обсуждения, отвергнутых вариантов и "
    "«агент предложил»; журнал обсуждения — отдельным файлом.\n"
    "4. Итоговая сверка свода и файлов с ТЗ по каждому пункту.\n"
    "Ничего не придумывай: чего нет — назови прямо и предложи обсудить."
)

PROMPT_HEADER = "[Собрать картину]"

_REQ_DIR = "picture_requests"
_ID_RE = re.compile(r"[^0-9A-Za-z_-]+")
_FENCE_RE = re.compile(r"```[a-zA-Z]*\s*(\{.*?\})\s*```", re.S)
_HUMAN = "mikhail"


# ---------------------------------------------------------------- помощники
def _now() -> int:
    return int(time.time())


def _room_id(room) -> str:
    return str((room or {}).get("id") or "") if isinstance(room, dict) else str(room or "")


def _board(room) -> str:
    return str((room or {}).get("board") or "") if isinstance(room, dict) else ""


def _text(value, limit: int = 0) -> str:
    """Одна строка без NUL, не длиннее ``limit`` (многоточие входит в предел)."""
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


def _md(value, limit: int) -> str:
    """Многострочный текст: абзацы и переводы строк сохраняем, NUL убираем."""
    if not isinstance(value, str):
        return ""
    clean = value.replace("\x00", " ").replace("\r\n", "\n").replace("\r", "\n").strip()
    if limit and len(clean) > limit:
        clean = clean[: max(1, limit - 1)].rstrip() + "…"
    return clean


def _ident(value, prefix: str, index: int, limit: int = 40) -> str:
    raw = _text(value, limit)
    clean = _ID_RE.sub("-", raw).strip("-")
    return clean or "%s%d" % (prefix, index)


def labels_for(kind: str) -> dict:
    """Подписи «блок/блоки» и т. п. по виду результата; неизвестное — «части»."""
    return dict(RESULT_LABELS.get(str(kind or "").lower(), RESULT_LABELS["other"]))


def _json_payload(text: str) -> dict | None:
    """Первый JSON-объект из текста: ограждённый ```json-блок или {...}."""
    raw = str(text or "")
    for fence in _FENCE_RE.finditer(raw):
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


# ---------------------------------------------------------------- форма
def _links(raw, block_ids: set | None = None, titles: dict | None = None) -> list[dict]:
    out: list[dict] = []
    for index, item in enumerate(raw if isinstance(raw, list) else [], start=1):
        if isinstance(item, str):
            item = {"path": item}
        if not isinstance(item, dict):
            continue
        kind = _text(item.get("kind"), 16).lower()
        path = _text(item.get("path") or item.get("file") or item.get("url"), 400)
        ref = _text(item.get("ref") or item.get("block") or item.get("to"), 40)
        if kind not in LINK_KINDS:
            kind = "block" if ref else ("folder" if path.endswith(("/", "\\")) else "file")
        if kind == "block":
            if not ref:
                continue
            if block_ids is not None and ref not in block_ids:
                continue
        elif not path:
            continue
        title = _text(item.get("title") or item.get("label"), LIMITS["block_title_max"])
        if not title and kind == "block" and titles:
            title = _text((titles or {}).get(ref), LIMITS["block_title_max"])
        if not title:
            title = ref or path.replace("\\", "/").rsplit("/", 1)[-1] or path
        row = {"kind": kind, "title": title}
        if kind == "block":
            row["ref"] = ref
        else:
            row["path"] = path
        out.append(row)
        if len(out) >= LIMITS["links_max"]:
            break
    return out


def _blocks(raw, cut: dict) -> tuple[list[dict], set]:
    rows: list[dict] = []
    pairs: list[tuple[dict, dict]] = []
    seen: set = set()
    source = [item for item in (raw if isinstance(raw, list) else [])]
    for index, item in enumerate(source, start=1):
        if isinstance(item, str):
            item = {"title": item}
        if not isinstance(item, dict):
            continue
        title = _text(item.get("title") or item.get("name"), LIMITS["block_title_max"])
        if not title:
            continue
        ident = _ident(item.get("id"), "b", index)
        base, number = ident, 2
        while ident in seen:
            ident, number = "%s_%d" % (base, number), number + 1
        seen.add(ident)
        status = _text(item.get("status"), 16).lower()
        row = {"id": ident, "title": title,
               "function": _text(item.get("function") or item.get("description")
                                 or item.get("desc"), LIMITS["function_max"]),
               "status": status if status in BLOCK_STATUSES else "open",
               "links": []}
        rows.append(row)
        pairs.append((row, item))
        if len(rows) >= LIMITS["blocks_max"]:
            if len(source) > len(rows):
                cut["blocks"] = True
            break
    ids = {row["id"] for row in rows}
    titles = {row["id"]: row["title"] for row in rows}
    for row, item in pairs:
        row["links"] = _links(item.get("links"), ids, titles)
    return rows, ids


def _edges(raw, ids: set, cut: dict) -> list[dict]:
    out: list[dict] = []
    seen: set = set()
    source = raw if isinstance(raw, list) else []
    for item in source:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            item = {"from": item[0], "to": item[1]}
        if not isinstance(item, dict):
            continue
        start = _text(item.get("from") or item.get("source"), 40)
        end = _text(item.get("to") or item.get("target"), 40)
        if start not in ids or end not in ids or start == end:
            continue
        key = (start, end)
        if key in seen:
            continue
        seen.add(key)
        label = _text(item.get("label") or item.get("text"), 120)
        row = {"from": start, "to": end}
        if label:
            row["label"] = label
        out.append(row)
        if len(out) >= LIMITS["edges_max"]:
            if len(source) > len(out):
                cut["edges"] = True
            break
    return out


def _decisions(raw, cut: dict) -> list[dict]:
    out: list[dict] = []
    seen: set = set()
    source = raw if isinstance(raw, list) else []
    for index, item in enumerate(source, start=1):
        if isinstance(item, str):
            item = {"text": item}
        if not isinstance(item, dict):
            continue
        text = _text(item.get("text") or item.get("title") or item.get("decision"),
                     LIMITS["decision_max"])
        if not text or text.lower() in seen:
            continue
        seen.add(text.lower())
        out.append({"id": _ident(item.get("id"), "d", index, 40), "text": text})
        if len(out) >= LIMITS["decisions_max"]:
            if len(source) > len(out):
                cut["decisions"] = True
            break
    return out


def _key_files(raw, cut: dict) -> list[dict]:
    out: list[dict] = []
    seen: set = set()
    source = raw if isinstance(raw, list) else []
    for index, item in enumerate(source, start=1):
        if isinstance(item, str):
            item = {"path": item}
        if not isinstance(item, dict):
            continue
        path = _text(item.get("path") or item.get("file") or item.get("url"), 400)
        if not path or path.lower() in seen:
            continue
        seen.add(path.lower())
        kind = _text(item.get("kind"), 16).lower()
        if kind not in FILE_KINDS:
            kind = "folder" if path.endswith(("/", "\\")) else "file"
        title = _text(item.get("title") or item.get("label"), LIMITS["block_title_max"])
        out.append({"title": title or path.replace("\\", "/").rsplit("/", 1)[-1] or path,
                    "path": path, "kind": kind, "clean": None,
                    "issues": [str(v)[:200] for v in (item.get("issues") or [])][:5]
                    if isinstance(item.get("issues"), list) else []})
        if len(out) >= LIMITS["key_files_max"]:
            if len(source) > len(out):
                cut["key_files"] = True
            break
    return out


def normalize(raw: Any) -> dict:
    """Блок ``picture`` → форма K2 с усечением. Никогда не бросает."""
    cut: dict = {}
    block = raw if isinstance(raw, dict) else {}
    kind = _text(block.get("result_kind") or block.get("kind"), 24).lower()
    if kind not in RESULT_KINDS:
        kind = "other"
    blocks, ids = _blocks(block.get("blocks"), cut)
    headline = _text(block.get("headline") or block.get("what"), LIMITS["headline_max"])
    summary = _md(block.get("summary_md") or block.get("summary"), LIMITS["summary_max"])
    if isinstance(block.get("headline"), str) and len(block["headline"].strip()) > LIMITS["headline_max"]:
        cut["headline"] = True
    if isinstance(block.get("summary_md") or block.get("summary"), str) \
            and len(str(block.get("summary_md") or block.get("summary")).strip()) > LIMITS["summary_max"]:
        cut["summary"] = True
    try:
        version = int(block.get("version") or 0)
    except (TypeError, ValueError):
        version = 0
    decisions = _decisions(block.get("decisions"), cut)
    key_files = _key_files(block.get("key_files"), cut)
    present = bool(headline or summary or blocks or decisions or key_files)
    return {"present": present, "version": max(0, version), "result_kind": kind,
            "labels": labels_for(kind), "headline": headline, "summary_md": summary,
            "blocks": blocks, "edges": _edges(block.get("edges"), ids, cut),
            "decisions": decisions, "key_files": key_files,
            "limits": dict(LIMITS), "source": "lead",
            "truncated": bool(cut), "truncated_fields": sorted(cut)}


def empty_view() -> dict:
    """Картины нет (старая задача): ``present: false``, поля формы на месте."""
    return {"present": False, "version": 0, "result_kind": "other",
            "labels": labels_for("other"), "headline": "", "summary_md": "",
            "blocks": [], "edges": [], "decisions": [], "key_files": [],
            "limits": dict(LIMITS), "source": "derived", "truncated": False,
            "truncated_fields": []}


# ---------------------------------------------------------------- источник
def _thread_items(cfg, room, rid: str, thread=None) -> list:
    if isinstance(thread, list):
        return thread
    try:
        try:
            from . import thread as thread_mod
        except ImportError:                            # pragma: no cover
            import thread as thread_mod                # type: ignore
        return thread_mod.get_thread(cfg, rid, room=room, board=_board(room)) or []
    except Exception:                                  # noqa: BLE001 - лента вторична
        return []


def _picture_of(payload: dict) -> dict | None:
    block = payload.get("picture")
    if isinstance(block, dict):
        return block
    svod = payload.get("svod")
    if isinstance(svod, dict) and isinstance(svod.get("picture"), dict):
        return svod["picture"]
    extra = payload.get("extra")            # W33 P0-1: metadata карточки после normalize
    if isinstance(extra, dict) and isinstance(extra.get("picture"), dict):
        return extra["picture"]
    return None


def _signature(block: dict) -> str:
    return hashlib.sha1(json.dumps(block, ensure_ascii=False, sort_keys=True,
                                   default=str).encode("utf-8")).hexdigest()[:12]


def source(cfg, room, rid: str, thread=None) -> dict:
    """Последний блок картины в комментариях руководителя + номер версии."""
    comments = [item for item in _thread_items(cfg, room, rid, thread)
                if isinstance(item, dict) and str(item.get("author_kind") or "") != _HUMAN]
    found: dict = {"block": None, "version": 0, "at": 0, "comment_id": "", "signature": ""}
    seen: list[str] = []
    for item in comments:
        payload = _json_payload(str(item.get("text") or ""))
        block = _picture_of(payload) if payload else None
        if not block:
            continue
        signature = _signature(block)
        if signature not in seen:
            seen.append(signature)
        try:
            explicit = int(block.get("version") or 0)
        except (TypeError, ValueError):
            explicit = 0
        found = {"block": block, "version": max(explicit, len(seen)),
                 "at": int(item.get("at") or 0), "comment_id": str(item.get("id") or ""),
                 "signature": signature}
    return found


def view(cfg, room, rid: str, thread=None, meta: dict | None = None) -> dict:
    """Картина задачи по K2. Нет блока → ``empty_view()`` (старая задача)."""
    try:
        found = source(cfg, room, rid, thread=thread)
    except Exception:                                  # noqa: BLE001 - картина вторична
        found = {"block": None}
    block = found.get("block")
    if not isinstance(block, dict) and isinstance(meta, dict):
        block = _picture_of(meta)
    if not isinstance(block, dict):
        return empty_view()
    picture = normalize(block)
    if picture["present"]:
        picture["version"] = max(int(picture.get("version") or 0),
                                 int(found.get("version") or 0))
        picture["at"] = int(found.get("at") or 0)
    return picture


def attach(cfg, room, rec, detail: dict) -> None:
    """Поле ``picture`` в деталях задачи; чистота главных файлов — по K2.

    Сбой картины страницу не роняет: поле есть всегда, при ошибке — ``present: false``.
    """
    if not isinstance(detail, dict):
        return
    rid = str(detail.get("id") or "")
    try:
        meta = detail.get("metadata") if isinstance(detail.get("metadata"), dict) else None
        picture = view(cfg, room, rid, thread=detail.get("thread"), meta=meta)
        mark_key_files(cfg, room, picture)
        detail["picture"] = picture
    except Exception:                                  # noqa: BLE001 - картина вторична
        detail.setdefault("picture", empty_view())


def mark_key_files(cfg, room, picture: dict) -> None:
    """``clean``/``issues`` у главных файлов: читаем только разрешённые каталоги."""
    if not isinstance(picture, dict):
        return
    for item in picture.get("key_files") or []:
        if not isinstance(item, dict) or item.get("kind") == "folder":
            continue
        path = str(item.get("path") or "")
        if not path:
            continue
        try:
            result = purity_mod.check_file(cfg, path, room=room)
        except Exception:                              # noqa: BLE001 - проверка вторична
            continue
        item["clean"] = result.get("clean")
        item["issues"] = list(result.get("issues") or [])[:5]
        if not item["issues"] and result.get("allowed") is False:
            item["issues"] = ["файл вне разрешённых каталогов — не проверялся"]
        item["size"] = result.get("size")


def files_check(cfg, room, paths=None, picture: dict | None = None) -> dict:
    """Проверка чистоты файлов из разрешённых каталогов (``GET …/files-check``)."""
    wanted: list[str] = []
    for item in (paths or []):
        if isinstance(item, dict):
            item = item.get("path") or ""
        value = _text(item, 400)
        if value:
            wanted.append(value)
    if not wanted and isinstance(picture, dict):
        wanted = [str(row.get("path") or "") for row in picture.get("key_files") or []
                  if isinstance(row, dict) and row.get("path")]
    items = purity_mod.check_paths(cfg, wanted, room=room)
    summary = purity_mod.summarize(items)
    return {"items": items, "checked": summary["total"], "clean": summary["clean"],
            "dirty": summary["dirty"], "unchecked": summary["unchecked"],
            "at": _now()}


# ---------------------------------------------------------------- просьба собрать
def requests_dir(cfg, room_id: str) -> Path:
    return Path(cfg.state_dir) / str(room_id) / _REQ_DIR


def request_path(cfg, room_id: str, rid: str) -> Path:
    safe = _ID_RE.sub("-", str(rid))[:40] or "root"
    return requests_dir(cfg, room_id) / ("%s.json" % safe)


def request_text(picture: dict | None = None) -> str:
    """Текст просьбы руководителю: шаблон + что уже есть (чтобы не повторять)."""
    lines = [PROMPT_HEADER, BUILD_PICTURE_PROMPT]
    if isinstance(picture, dict) and picture.get("present"):
        lines.append("\nСейчас в своде: блоков — %d, решений — %d, главных файлов — %d "
                     "(версия %s). Дополни недостающее."
                     % (len(picture.get("blocks") or []), len(picture.get("decisions") or []),
                        len(picture.get("key_files") or []), picture.get("version") or 1))
    return "\n".join(lines)


def _send_to_lead(cfg, room, rid: str, text: str, intent: str = "build_picture") -> dict:
    """Отправка руководителю ТОЛЬКО механизмом K3 (S3): без «запасного пути» (W33 P2-2)."""
    try:
        try:
            from . import svod_feedback as feedback
        except ImportError:                            # pragma: no cover
            import svod_feedback as feedback           # type: ignore
        send = getattr(feedback, "send_to_lead", None)
        if callable(send):
            result = send(rid, text, anchor=None, intent=intent)
            if isinstance(result, dict):
                result.setdefault("via", "svod_feedback")
                return result
            return {"ok": True, "via": "svod_feedback"}
        return {"ok": False, "via": "none",
                "message": "Механизм обсуждения свода недоступен — просьба не отправлена."}
    except ImportError:
        return {"ok": False, "via": "none",
                "message": "Механизм обсуждения свода недоступен — просьба не отправлена."}
    except Exception as exc:              # noqa: BLE001 - понятный отказ вместо 500
        return {"ok": False, "via": "none", "message":
                "Сообщение руководителю не отправлено: %s" % str(exc)[:160]}


def request_picture(cfg, room, rid: str, thread=None, force: bool = False) -> dict:
    """Действие ``picture_request``: одна просьба в окне 60 с, ответ — что отправлено."""
    picture = view(cfg, room, rid, thread=thread)
    now = _now()
    store = sf.read_json(request_path(cfg, _room_id(room), rid), None) or {}
    last = store if isinstance(store, dict) else {}
    if not force and last.get("at") and now - int(last.get("at") or 0) < 60:
        return {"ok": True, "sent": False, "duplicate": True, "via": last.get("via") or "",
                "message": "Просьба уже отправлена меньше минуты назад — руководитель её видит.",
                "picture": picture}
    text = request_text(picture)
    result = _send_to_lead(cfg, room, rid, text, intent="build_picture")
    if result.get("ok"):
        try:
            sf.write_json_atomic(request_path(cfg, _room_id(room), rid),
                                 {"at": now, "via": result.get("via") or "",
                                  "version": picture.get("version") or 0})
        except Exception:                              # noqa: BLE001 - отметка вторична
            pass
    return {"ok": bool(result.get("ok")), "sent": bool(result.get("ok")),
            "duplicate": False, "via": result.get("via") or "",
            "message": result.get("message") or "Руководитель получил просьбу собрать картину.",
            "picture": picture}
