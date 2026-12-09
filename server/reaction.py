# -*- coding: utf-8 -*-
"""K1 волны 36 (Д91): видимая реакция руководителя на сообщение человека.

Что это
-------
У каждого сообщения человека в ленте задачи появляется необязательное поле
``reaction`` — цепочка «получено → читает → учтено в версии N → что именно
сделано» с кратким итогом руководителя и его вопросами к человеку.

Источник правды — ТОЛЬКО текст, который уже лежит в данных:

* комментарии руководителя на корне задачи и на карточке «Уточнение от
  человека» (метки ``[Руководитель · свод] Учтено в версии N …``,
  ``[Руководитель · реакция на ответ q_…]``, ``[Руководитель · реакция на
  решение d_…]``);
* карточка «Уточнение» (её тело содержит слова человека, а прогон — итог);
* хранилище замечаний к своду ``data/state/svod-feedback/<rid>.json``
  (связь «сообщение → sf_N» по тексту и времени).

Ни одного вызова модели и ни одной записи: модуль только читает доску
(``mode=ro``) и файлы состояния. Нет доказательств — честные ``received``
(передано, ответа нет) или ``none`` (в ленте просто запись), а не выдуманное
«учтено».

Форма (WAVE36-RULES K1)::

    reaction: {state: "received"|"reading"|"accounted"|"needs_you"|"none",
               version: int|null, card_id, at,
               summary: str, questions: [{text, kind}], artifacts: [{path,label}]}

Привязка итога (P1-1 волны 36): итог и состояние относятся к сообщению только
когда связь однозначна — (а) итог называет q_/d_/sf_, который есть в тексте
этого сообщения; (б) карточка «Уточнение» содержит ровно одно сообщение и итог
не называет чужой идентификатор; (в) это обсуждение свода с известным sf_ и
версией. Всё остальное — ``received`` без итога, вопросов и артефактов:
непустой итог и состояние ``received`` друг друга исключают.

Публично::

    REACTION_STATES, OPEN_STATUSES
    parse_leader_text(text) -> dict
    reaction_for(...) -> dict
    attach(cfg, room, rid, detail) -> dict
"""
from __future__ import annotations

import json
import re

try:                                    # пакетный и «плоский» импорт
    from . import delivery as delivery_mod
    from . import svod_feedback as feedback_mod
    from . import thread as thread_mod
except ImportError:                     # pragma: no cover
    import delivery as delivery_mod     # type: ignore
    import svod_feedback as feedback_mod  # type: ignore
    import thread as thread_mod         # type: ignore

REACTION_STATES = ("received", "reading", "accounted", "needs_you", "none")
#: Пока карточка в этих статусах, руководитель ещё «читает» сообщение.
OPEN_STATUSES = tuple(getattr(delivery_mod, "OPEN_STATUSES", ()))
#: Статусы, в которых карточка «Уточнение» уже в работе у руководителя.
READING_STATUSES = ("running", "review", "reviewing", "waiting", "waiting_quota")

#: Дальше этого окна ответ руководителя уже не считаем ответом на сообщение.
MAX_AFTER_S = 3 * 24 * 3600
#: Окно, в котором карточка «Уточнение» считается карточкой этого сообщения.
NOTE_WINDOW_S = 15 * 60
#: Окно связки «сообщение ↔ запись svod-feedback» по времени.
SF_WINDOW_S = 15 * 60

_MARK_RE = re.compile(r"^\[[^\]]{1,140}\]\s*")
_VERSION_RE = re.compile(r"[Уу]чтено\s+в\s+версии\s+(\d{1,3})")
_VERSION_V_RE = re.compile(r"[Уу]чтено\s+в\s+(?:своде\s+)?v(\d{1,3})", re.IGNORECASE)
_ACCOUNTED_RE = re.compile(r"(?<![Нн]е\s)\b[Уу]чтено\b")
_VSLUH_RE = re.compile(r"\bВслух\s*:\s*", re.IGNORECASE)
_QID_RE = re.compile(r"\bq_[0-9a-z]{4,}\b", re.IGNORECASE)
_DID_RE = re.compile(r"\bd_[0-9a-z]{4,}\b", re.IGNORECASE)
_SFID_RE = re.compile(r"\bsf_\d{1,4}\b", re.IGNORECASE)
_ANY_ID_RE = re.compile(r"\b(?:q_|d_|sf_)[0-9a-z]{4,}\b", re.IGNORECASE)
#: Машинный JSON/код-блок в тексте руководителя: с него «Вслух» уже не читается.
_MACHINE_RE = re.compile(r"```|\{\s*\"")
_SKILL_RE = re.compile(r"(?:навык|скилл)\s+[«\"]?([A-Za-z0-9][A-Za-z0-9_.-]{2,60})",
                       re.IGNORECASE)
_FILE_RE = re.compile(r"(?:[A-Za-z]:\\[^\s;»\"'<>|]+|"
                      r"[^\s;»\"'<>|]+\.(?:md|docx|xlsx|pptx|pdf|json|csv|txt))",
                      re.IGNORECASE)
_SENT_SPLIT = re.compile(r"(?<=[.!?])\s+")
_DELIVERED_PREFIXES = ("[Михаил · уточнение]", "[Михаил · ответ на вопрос",
                       "[Михаил · просьба пояснить]", "[Михаил · решение",
                       "[обсуждение свода", "[сборка картины свода",
                       "[ТЗ · обсуждение", "[Михаил · накопленные ответы")


# --------------------------------------------------------------- мелкие утилиты
def _norm(text) -> str:
    """Одна строка для сравнения: без лишних пробелов, нижний регистр, ё→е."""
    return " ".join(str(text or "").lower().replace("ё", "е").split())


def _short(text, limit: int = 600) -> str:
    """Обрезка по границе предложения или слова с «…» — слово не рвётся."""
    value = " ".join(str(text or "").split())
    if len(value) <= limit:
        return value
    cut = value[: max(1, limit - 1)]
    edge = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    if edge >= max(20, (limit - 1) // 3):
        return cut[: edge + 1].rstrip() + "…"
    space = cut.rfind(" ")
    if space >= 20:
        cut = cut[:space]
    else:
        hyphen = max(cut.rfind("-"), cut.rfind("/"))
        if hyphen >= 20:
            cut = cut[:hyphen]
    return cut.rstrip(" ,;:—–-") + "…"


def _cut_machine(text) -> str:
    """Отрезать машинный хвост: с первого ``` или JSON-объекта ``{"…``."""
    value = str(text or "")
    match = _MACHINE_RE.search(value)
    return value[: match.start()] if match else value


def _sentences(text, limit: int = 3, size: int = 600) -> str:
    """Первые 1–3 предложения (без выдумывания, только исходный текст)."""
    value = " ".join(str(text or "").split()).strip()
    if not value:
        return ""
    parts = [part.strip() for part in _SENT_SPLIT.split(value) if part.strip()]
    out = " ".join(parts[:max(1, limit)])
    return _short(out, size)


def _int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _mentions(text, ref: str) -> bool:
    """Упоминает ли текст id целиком (границы слова)."""
    ref = str(ref or "").strip()
    if not ref:
        return False
    return re.search(r"(?<![\w])" + re.escape(ref) + r"(?![\w])", str(text or ""),
                     re.IGNORECASE) is not None


# ------------------------------------------------------- разбор текста руководителя
def _split_vsluh(part: str) -> list:
    """«(1) …; (2) …» или «• … • …» или «…; …» → список вопросов.

    Машинный хвост (```json / JSON-объект) отрезается: это внутреннее задание,
    а не вопрос человеку (P1-2 волны 36).
    """
    text = _cut_machine(str(part or "")).strip().rstrip(".")
    if not text:
        return []
    numbered = re.split(r"\s*\((\d{1,2})\)\s*", " " + text)
    items: list = []
    if len(numbered) >= 3:                 # есть номера: берём текст после каждого
        for index in range(2, len(numbered), 2):
            value = numbered[index].strip(" ;.,")
            if value:
                items.append(value)
    if not items:
        bullets = [piece.strip(" ;.,") for piece in re.split(r"\s*[•]\s*", text) if piece.strip(" ;.,")]
        if len(bullets) > 1:
            items = bullets
    if not items:
        items = [piece.strip(" ;.,") for piece in text.split(";") if piece.strip(" ;.,")]
    return [_short(item, 500) for item in items if item][:8]


_ASK_MARKERS = ("решение за вами", "не снято", "нужно ваше", "уточните", "выберите")


def _question_kind(text) -> str:
    """``ask`` — нужен ответ человека; ``note`` — просто сказано вслух."""
    value = str(text or "")
    if "?" in value:
        return "ask"
    low = _norm(value)
    return "ask" if any(marker in low for marker in _ASK_MARKERS) else "note"


def _questions_of(body: str) -> list:
    """Вопросы человеку: пункты «Вслух: …», «не снято», «решение за вами»."""
    out: list = []
    match = _VSLUH_RE.search(body)
    if match:
        out.extend(_split_vsluh(body[match.end():]))
        head = body[:match.start()]
    else:
        head = body
    # Без блока «Вслух» — только явные признаки вопроса к человеку.
    for sentence in _SENT_SPLIT.split(head):
        low = sentence.lower()
        if not sentence.strip():
            continue
        if "?" in sentence or "не снято" in low or "решение за вами" in low \
                or "нужно ваше решение" in low:
            out.append(_short(sentence.strip(), 500))
    seen, unique = set(), []
    for item in out:
        key = _norm(item)
        if key and key not in seen:
            seen.add(key)
            unique.append({"text": item, "kind": _question_kind(item)})
    return unique[:8]


def _artifacts_of(text: str) -> list:
    out: list = []
    seen: set = set()
    for match in _SKILL_RE.finditer(str(text or "")):
        name = match.group(1).strip(" .,;:")
        if name and ("skill:" + name.lower()) not in seen:
            seen.add("skill:" + name.lower())
            out.append({"path": name, "label": "навык " + name})
    for match in _FILE_RE.finditer(str(text or "")):
        path = match.group(0).strip(" .,;:«»\"'")
        key = path.lower()
        if not path or key in seen:
            continue
        seen.add(key)
        label = re.split(r"[\\/]", path)[-1] or path
        out.append({"path": path, "label": label})
    return out[:10]


def parse_leader_text(text) -> dict:
    """Разобрать комментарий руководителя: версия, итог, вопросы, артефакты.

    Чистая функция без доступа к данным — её проверяют тесты. Ничего не
    придумывает: summary — только текст комментария, вопросы — только его
    пункты, артефакты — только названные навыки/файлы.
    """
    raw = str(text or "").strip()
    body = _cut_machine(_MARK_RE.sub("", raw)).strip()
    version = None
    match = _VERSION_RE.search(body) or _VERSION_V_RE.search(body)
    if match:
        version = _int(match.group(1)) or None
    accounted = bool(version) or bool(_ACCOUNTED_RE.search(body)) \
        or body.lower().startswith("принято")
    # Итог: от «Учтено в версии N …» до «Вслух: …»
    main = body
    vsluh = _VSLUH_RE.search(main)
    if vsluh:
        main = main[:vsluh.start()]
    if version:
        main = re.sub(r"[Уу]чтено\s+в\s+версии\s+\d{1,3}\s*(?:\([^)]{0,200}\))?\s*[.:—-]*\s*",
                      "", main, count=1)
    else:
        main = re.sub(r"^[Уу]чтено\s*[.:—-]*\s*", "", main, count=1)
        main = re.sub(r"^[Пп]ринято\s*[.:—-]*\s*", "", main, count=1)
    summary = _sentences(main.strip(), 3, 700)
    questions = _questions_of(body)
    artifacts = _artifacts_of(body)
    return {"version": version, "accounted": accounted, "summary": summary,
            "questions": questions, "artifacts": artifacts}


# ----------------------------------------------------------- карточки «Уточнение»
def _note_cards(cfg, room: dict, root: str) -> list:
    """Карточки «Уточнение от …» этого запроса + их прогоны (только чтение)."""
    board = str((room or {}).get("board") or "team")
    tenant = str((room or {}).get("tenant") or ("room:" + str((room or {}).get("id") or ""))).strip()
    con = thread_mod._connect(cfg, board)          # noqa: SLF001 - общий путь чтения доски
    if con is None:
        return []
    try:
        try:
            titles = (thread_mod.note_title(cfg), thread_mod.NOTE_TITLE)
        except Exception:                          # noqa: BLE001 - подпись вторична
            titles = (thread_mod.NOTE_TITLE,)
        rows = thread_mod._note_cards(con, root, tenant, titles)   # noqa: SLF001
        ids = [str(row["id"]) for row in rows]
        runs: dict = {}
        for run in thread_mod._run_rows(con, ids) if ids else []:   # noqa: SLF001
            runs.setdefault(str(run["task_id"]), []).append(dict(run))
    finally:
        con.close()
    out = []
    for row in rows:
        card = dict(row)
        card["runs"] = runs.get(str(card["id"]), [])
        out.append(card)
    return out


def _run_meta(run) -> dict:
    try:
        data = json.loads(str((run or {}).get("metadata") or "{}"), strict=False)
        return data if isinstance(data, dict) else {}
    except (TypeError, ValueError):
        return {}


def _note_ref_ids(note: dict) -> list:
    """id замечаний свода из metadata прогонов карточки «Уточнение»."""
    out: list = []
    for run in (note or {}).get("runs") or []:
        meta = _run_meta(run)
        block = meta.get("svod_feedback") if isinstance(meta.get("svod_feedback"), dict) else {}
        for value in block.get("ids") or []:
            text = str(value or "").strip()
            if text and text not in out:
                out.append(text)
    return out


def _note_for(item: dict, ref_kind: str, ref_id: str, notes: list) -> dict:
    """Карточка «Уточнение» этого сообщения: по sf-id, по тексту, затем по времени."""
    task_id = str(item.get("task_id") or "")
    if task_id:                             # копия сообщения уже лежит в карточке
        direct = next((note for note in notes if str(note.get("id") or "") == task_id), None)
        if direct is not None:
            return direct
    body = _message_body(item)
    head = _norm(body)[:80]
    stamp = _int(item.get("at"))
    best, best_score = {}, -1
    for note in notes:
        score = 0
        note_text = _norm(note.get("body"))
        if head and len(head) >= 20 and head in note_text:
            score += 50
        for run in note.get("runs") or []:
            meta = _run_meta(run)
            ids = ((meta.get("svod_feedback") or {}).get("ids")
                   if isinstance(meta.get("svod_feedback"), dict) else None)
            if ref_kind == "svod" and ref_id and isinstance(ids, list) \
                    and ref_id.lower() in [str(x).lower() for x in ids]:
                score += 120
            summary = str(run.get("summary") or "")
            if ref_id and _mentions(summary, ref_id):
                score += 30
        created = _int(note.get("created_at"))
        if stamp and created:
            delta = created - stamp
            if 0 <= delta <= NOTE_WINDOW_S:
                score += max(1, 30 - delta // 30)
                if delta <= 120:
                    score += 15
            elif delta < 0 and abs(delta) <= 120:
                score += 1
        if score > best_score:
            best, best_score = note, score
    return best if best_score >= 60 else {}


def _note_open(note: dict) -> bool:
    """Руководитель уже РАБОТАЕТ над сообщением (карточка взята в работу)."""
    return str((note or {}).get("status") or "").lower() in READING_STATUSES


def _note_summary(note: dict) -> tuple:
    """Итог последнего завершённого прогона карточки «Уточнение»: (текст, время)."""
    best, best_at = "", 0
    for run in (note or {}).get("runs") or []:
        status = str(run.get("status") or "").lower()
        outcome = str(run.get("outcome") or "").lower()
        if status not in ("done", "completed") and outcome != "completed":
            continue
        text = str(run.get("summary") or "").strip()
        at = _int(run.get("ended_at"))
        if text and at >= best_at:
            best, best_at = text, at
    return best, best_at


# ---------------------------------------------- привязка итога к сообщению (P1-1)
def _ids_in(text) -> set:
    """Все q_/d_/sf_ идентификаторы текста — в нижнем регистре."""
    return {match.group(0).lower() for match in _ANY_ID_RE.finditer(str(text or ""))}


def _note_contains(note: dict, item: dict) -> bool:
    """Тело карточки «Уточнение» содержит это сообщение (его начало)."""
    head = _norm(_message_body(item))[:80]
    return bool(head) and len(head) >= 20 and head in _norm((note or {}).get("body"))


def _note_message_count(note: dict, thread: list, item: dict) -> int:
    """Сколько сообщений человека лежит в карточке «Уточнение»."""
    note_id = str((note or {}).get("id") or "")
    if not note_id:
        return 0
    count = sum(1 for other in thread or []
                if isinstance(other, dict)
                and str(other.get("author_kind") or "") == "mikhail"
                and str(other.get("task_id") or "") == note_id)
    if count == 0 and _note_contains(note, item):
        count = 1                       # карточка создана из этого сообщения
    return count


def _binds(text: str, item: dict, ref_kind: str, ref_id: str, note: dict,
           thread: list, version=None, direct: bool = False) -> bool:
    """Однозначно ли этот итог относится к сообщению (P1-1 волны 36).

    * (а) итог называет q_/d_/sf_, который есть в тексте сообщения (или его id);
    * (б) карточка «Уточнение» содержит ровно одно сообщение и итог не называет
      чужой идентификатор;
    * (в) это обсуждение свода с известным sf_ и версией.
    ``direct`` — ответ руководителя по времени, когда окно закрывает следующее
    сообщение человека (ровно один адресат).
    Иначе — не привязываем: лучше ``received`` без итога, чем чужой итог.
    """
    named = _ids_in(text)
    own = _message_ids(item)
    if ref_id:
        own.add(str(ref_id).lower())
    if named:
        return bool(named & own)         # (а) и (в) с названным sf_
    if ref_kind == "svod" and ref_id and version:
        return True                      # (в) обсуждение свода: sf_ и версия известны
    if direct:
        return True                      # окно ответа: одно сообщение, без чужих id
    if note and _note_message_count(note, thread, item) == 1:
        return True                      # (б) карточка ровно об одном сообщении
    return False


def _message_ids(item: dict) -> set:
    """Идентификаторы, которые есть в тексте сообщения (метка + сам текст)."""
    return _ids_in(item.get("text_mark")) | _ids_in(item.get("text"))


def _drop_foreign(text: str, own: set) -> str:
    """Убрать из итога предложения, где назван только ЧУЖОЙ q_/d_/sf_."""
    parts = [part.strip() for part in _SENT_SPLIT.split(str(text or "")) if part.strip()]
    keep = [part for part in parts if not (_ids_in(part) - own)]
    return " ".join(keep).strip()


# ------------------------------------------------------------------ сообщение
def _message_body(item: dict) -> str:
    """Текст сообщения без служебных меток (для сравнения с телом карточки)."""
    raw = str(item.get("text") or "")
    if item.get("kind") == "answer" and item.get("text_mark"):
        raw = str(item.get("text_mark") or "")
    prev = None
    while raw != prev:
        prev = raw
        raw = re.sub(r"^\[[^\]]{0,160}\]\s*", "", raw.strip())
        raw = re.sub(r"^\s*(?:\(\d{1,2}\)|\d{1,2}\))\s*", "", raw)
    return raw.strip()


def _ref_of(item: dict, store: dict) -> tuple:
    """(вид, id) сообщения: вопрос / решение / замечание свода."""
    qid = str(item.get("question_id") or "").strip()
    if not qid:
        match = _QID_RE.search(str(item.get("text_mark") or item.get("text") or ""))
        qid = match.group(0) if match else ""
    if qid:
        return "question", qid
    match = _DID_RE.search(str(item.get("text_mark") or item.get("text") or ""))
    if match:
        return "decision", match.group(0)
    sf_id = _sf_for(item, store)
    if sf_id:
        return "svod", sf_id
    return "", ""


def _sf_for(item: dict, store: dict) -> str:
    """id записи svod-feedback, к которой относится сообщение (по тексту/времени)."""
    text = _norm(_message_body(item))
    if not text:
        return ""
    stamp = _int(item.get("at"))
    best, best_score = "", 0
    for row in (store or {}).get("items") or []:
        if not isinstance(row, dict):
            continue
        sf_id = str(row.get("id") or "")
        sf_text = _norm(row.get("text"))
        if not sf_id or not sf_text:
            continue
        score = 0
        head = sf_text[:80]
        if len(head) >= 24 and head in text:
            score += 80
        elif len(text) >= 40 and text[:80] in sf_text:
            score += 40
        sf_at = _int(row.get("at"))
        if stamp and sf_at and abs(stamp - sf_at) <= SF_WINDOW_S:
            score += 30
        if score > best_score:
            best, best_score = sf_id, score
    return best if best_score >= 40 else ""


def _leader_items(thread: list, lead: str) -> list:
    """Комментарии и итоги РУКОВОДИТЕЛЯ комнаты (не критиков и не исполнителей)."""
    lead = str(lead or "").strip()
    if not lead:
        return []
    out = []
    for item in thread or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("author_kind") or "") != "agent" or str(item.get("author") or "") != lead:
            continue
        if str(item.get("kind") or "") not in ("comment", "message"):
            continue
        out.append(item)
    return out


def reaction_for(item: dict, *, lead: str = "", thread=None, notes=None, store=None,
                 root: str = "", next_human_at: int = 0) -> dict:
    """Вычислить ``reaction`` одного сообщения человека (без записи и моделей)."""
    thread = thread if isinstance(thread, list) else []
    notes = notes if isinstance(notes, list) else []
    store = store if isinstance(store, dict) else {}
    stamp = _int(item.get("at"))
    ref_kind, ref_id = _ref_of(item, store)
    note = _note_for(item, ref_kind, ref_id, notes)
    if not ref_id and note:
        ids = _note_ref_ids(note)
        if len(ids) == 1:                   # карточка знает, какое замечание это было
            ref_kind, ref_id = "svod", ids[0]
    leaders = _leader_items(thread, lead)

    def _match(other) -> int:
        """0 — не ответ на это сообщение; больше — сильнее связь."""
        at = _int(other.get("at"))
        if not stamp or at < stamp or at > stamp + MAX_AFTER_S:
            return 0
        text = str(other.get("text") or "")
        if ref_id and _mentions(text, ref_id):
            return 120
        if note and str(other.get("task_id") or "") == str(note.get("id") or ""):
            return 70
        if ref_id:
            # Ответ на вопрос/решение/замечание обязан назвать id.
            return 0
        if next_human_at and at > next_human_at:
            return 0                      # окно закрылось следующим сообщением
        if str(other.get("task_id") or "") != str(root or ""):
            return 0                      # без id отвечает только комментарий на корне
        if _QID_RE.search(text) or _DID_RE.search(text) or _SFID_RE.search(text):
            return 0                      # комментарий про чужой id — не ответ на это
        return 20

    scored = [(value, _int(other.get("at")), other) for other in leaders
              for value in (_match(other),) if value > 0]
    scored.sort(key=lambda row: (row[0], row[1]))
    matches = [row[2] for row in scored]
    # Итог, вопросы и артефакты — из КОММЕНТАРИЕВ руководителя, но только когда
    # связь с ЭТИМ сообщением однозначна (P1-1): иначе лучше received без итога,
    # чем итог про другое сообщение/решение. Итог прогона карточки «Уточнение» —
    # запасной источник, если связанного комментария нет.
    comments = [(other, value) for value, _, other in scored
                if not str(other.get("id") or "").startswith("s")]
    candidates = comments or [(other, value) for value, _, other in scored]
    bound: list = []
    for other, value in candidates:
        text = str(other.get("text") or "")
        parsed = parse_leader_text(text)
        direct = value == 20              # ответ по времени: окно закрыто следующим сообщением
        if _binds(text, item, ref_kind, ref_id, note, thread, parsed.get("version"),
                  direct=direct):
            bound.append((other, parsed))
    version = max([one.get("version") or 0 for _, one in bound] or [0]) or None
    accounted = any(one.get("accounted") for _, one in bound)
    questions: list = []
    artifacts: list = []
    seen_q: set = set()
    for _, one in bound:
        for question in one.get("questions") or []:
            key = _norm(question.get("text"))
            if key and key not in seen_q:
                seen_q.add(key)
                questions.append(question)
        for artifact in one.get("artifacts") or []:
            if artifact not in artifacts:
                artifacts.append(artifact)
    best_summary = ""
    for _, one in reversed(bound):
        if one.get("summary"):
            best_summary = one["summary"]
            break
    note_text, note_at = _note_summary(note) if note else ("", 0)
    note_bound = bool(note_text) and _binds(note_text, item, ref_kind, ref_id,
                                            note, thread)
    if not best_summary and note_bound:
        best_summary = _sentences(note_text, 3, 700)
    own_ids = _message_ids(item)
    if ref_id:
        own_ids.add(str(ref_id).lower())
    if best_summary:
        # В итоге не должно остаться предложения про ЧУЖОЙ q_/d_/sf_ (P1-1).
        best_summary = _drop_foreign(best_summary, own_ids)
    commented_at = _int(bound[-1][0].get("at")) if bound else 0

    state = "none"
    if accounted:
        state = "accounted"
    elif questions:
        state = "needs_you"
    elif matches:
        state = "received"
    elif _note_open(note):
        state = "reading"
    elif note:
        state = "received"
    if state == "received" and best_summary:
        # Итог есть — значит руководитель ответил: «получено» без итога не бывает.
        state = "accounted"
    # Запасной путь: хранилище замечаний уже говорит «учтено в vN».
    row = next((one for one in store.get("items") or []
                if isinstance(one, dict) and str(one.get("id") or "") == ref_id), None) if ref_id else None
    at = 0
    if state in ("none", "received") and isinstance(row, dict) \
            and str(row.get("status") or "") == "answered" and _int(row.get("answered_in")):
        state = "accounted"
        version = _int(row.get("answered_in")) or version
        at = _int(row.get("at")) or stamp
    if state == "none" and _is_delivered(item):
        state = "received"
    if state in ("accounted", "needs_you"):
        # at — время ОТВЕТА руководителя; у received/reading/none ответа нет.
        at = at or commented_at or (note_at if note_bound else 0) or stamp
    else:
        at = None
    card_id = str((note or {}).get("id") or "")
    if not card_id and matches:
        card = str(matches[-1].get("task_id") or "")
        card_id = card if card and card != root else ""
    return {"state": state, "version": version if state == "accounted" else None,
            "card_id": card_id or None, "at": at,
            "summary": best_summary, "questions": questions, "artifacts": artifacts}


def _is_delivered(item: dict) -> bool:
    """Известная метка «это отправлено руководителю приложением»."""
    raw = str(item.get("text_mark") or item.get("text") or "").strip()
    return any(raw.startswith(prefix) for prefix in _DELIVERED_PREFIXES)


# -------------------------------------------------------------------- деталь
def attach(cfg, room, rid: str, detail: dict) -> dict:
    """Разложить ``reaction`` по сообщениям человека и ``last_reaction_at`` (K1)."""
    if not isinstance(detail, dict):
        return detail
    items = detail.get("thread")
    if not isinstance(items, list):
        items = []
    humans = [item for item in items
              if isinstance(item, dict) and str(item.get("author_kind") or "") == "mikhail"]
    lead = str((room or {}).get("orchestrator") or "") if isinstance(room, dict) else ""
    store = {}
    try:
        store = feedback_mod.load(cfg, rid)
    except Exception:                       # noqa: BLE001 - хранилище вторично
        store = {}
    notes = []
    try:
        notes = _note_cards(cfg, room if isinstance(room, dict) else {}, rid)
    except Exception:                       # noqa: BLE001 - доска вторична
        notes = []
    human_stamps = sorted(_int(item.get("at")) for item in humans)
    last = 0
    for item in humans:
        stamp = _int(item.get("at"))
        later = [value for value in human_stamps if value > stamp]
        next_at = later[0] if later else 0
        if human_stamps.count(stamp) > 1:
            next_at = stamp               # два сообщения в одну секунду — окно не однозначно
        try:
            reaction = reaction_for(item, lead=lead, thread=items, notes=notes, store=store,
                                    root=rid, next_human_at=next_at)
        except Exception:                   # noqa: BLE001 - одно сообщение не роняет ленту
            reaction = {"state": "none", "version": None, "card_id": None, "at": stamp,
                        "summary": "", "questions": [], "artifacts": []}
        item["reaction"] = reaction
        if reaction.get("state") in ("accounted", "needs_you", "received") \
                and reaction.get("summary"):
            last = max(last, _int(reaction.get("at")))
    detail["last_reaction_at"] = last or None
    return detail


__all__ = ["REACTION_STATES", "OPEN_STATUSES", "parse_leader_text", "reaction_for", "attach"]
