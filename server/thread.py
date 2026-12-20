"""Диалог по запросу: комментарии канбана как лента + сообщение руководителю комнаты.

Две задачи (docs/WAVE8-RULES.md, Блок A + ДОПОЛНЕНИЕ Д1):

1. **Чтение** — ``get_thread(cfg, root_id)``: все комментарии канбана по дереву
   запроса (корень + дочерние) по времени, события («приняли уточнение», «версия
   готова», «руководитель передал») и итоги карточек «Уточнение» как сообщения
   команды. Форма элемента — ``ThreadItem`` из договорённости волны 8.
2. **Запись** — ``post_message``: сообщение Михаила идёт РУКОВОДИТЕЛЮ комнаты
   (комментарий на корень + отдельная карточка «Уточнение от Михаила»), а он уже
   раздаёт работу участникам. Рассылка на все дочерние карточки отменена.

Правила записи те же, что у ``engine_write``: только CLI ``hermes kanban``
(``--board`` перед глаголом), тело — ``--body-file``, комментарий — позициональным
текстом после ``--``, значения argv проверяет ``engine_write_guard``
(id по регэкспу, принадлежность дереву запроса, NUL). Чтение — SQLite ``mode=ro``.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from pathlib import Path

try:  # пакетный и «плоский» импорт (python server/app.py)
    from . import answers
    from . import attachments
    from .app_common import MAX_TEXT
    from .engine_cli import EngineWriteError, _run, _run_json, opt
    from .engine_db import like_prefix
    from .engine_write import CREATED_BY, _push_reasoning, _routine_args, _write_body
    from .engine_write_guard import assert_task_id, no_nul, tree_ids
except ImportError:  # pragma: no cover
    import answers  # type: ignore
    import attachments  # type: ignore
    from app_common import MAX_TEXT  # type: ignore
    from engine_cli import EngineWriteError, _run, _run_json, opt  # type: ignore
    from engine_db import like_prefix  # type: ignore
    from engine_write import CREATED_BY, _push_reasoning, _routine_args, _write_body  # type: ignore
    from engine_write_guard import assert_task_id, no_nul, tree_ids  # type: ignore

DEFAULT_BOARD = "team"
TENANT_PREFIX = "room:"
#: 1.18.0 (A5): окно накопления уточнений, сек (60…120; urgent — без задержки).
CLARIFY_WINDOW_S = 90
PENDING_FILE = "clarify_pending.json"

#: метка сообщения Михаила (по ней исполнители обязаны перечитать комментарии)
NOTE_MARK = "[Михаил · уточнение]"
#: W29-Q9: короткое подтверждение внесено в реестр без запуска руководителя — в ленте одна запись
ACK_MARK = "[Михаил · учтено]"
#: метка передачи работы руководителем участнику
LEAD_MARK = "[Руководитель → "
#: Заголовок карточек-сообщений, созданных до волны 34: по нему их ищут
#: `svod_live.py`/`card_budget.py` и старые записи. НЕ видимое имя: новые карточки
#: получают `note_title(cfg)` — имя владельца из настройки (Д79).
NOTE_TITLE = "Уточнение от Михаила"
#: С какого текста начинается ЛЮБОЙ заголовок карточки-сообщения (старый и новый).
NOTE_TITLE_PREFIX = "Уточнение от "
#: Подпись по умолчанию, когда имя владельца не задано («Вы» — форма обращения,
#: в заголовке карточки она читалась бы как «Уточнение от Вы»).
NOTE_TITLE_ANON = "Уточнение от человека"
NOTE_KEY_PREFIX = "tr-note-"
URGENT_LINE = ("СРОЧНО: пересмотри план целиком — перечитай все карточки запроса, "
               "пересобери оставшиеся шаги (новые карточки — kanban_create) и отрази новый "
               "план в своде. Уже идущую работу не останавливай.")

#: какие инструменты канбана реально есть у профиля-руководителя (tools/kanban_tools.py):
#: kanban_show, kanban_comment (можно писать на чужие карточки), kanban_create,
#: kanban_link, kanban_complete, kanban_block, kanban_unblock, kanban_attach…
#: kanban_list — только «оркестраторский» (у воркера скрыт); переназначения
#: (assign/reassign) среди инструментов агента НЕТ — только CLI.
LEAD_TOOLS = ("kanban_show", "kanban_comment", "kanban_create", "kanban_link", "kanban_complete")

#: роли по-русски (ключи профилей и API не меняем — только подписи)
ROLE_RU = {"orchestrator": "руководитель комнаты", "critic": "критик",
           "worker": "исполнитель", "observer": "наблюдатель"}

#: W36-P2 (K4): метка «к этому пункту» в сообщении по задаче.
ANCHOR_KINDS = ("spec", "svod", "plan")
ANCHOR_KIND_RU = {"spec": "ТЗ", "svod": "свод", "plan": "план"}
ANCHOR_PREFIX = "[к пункту: "
ANCHOR_MAX_REF = 120
ANCHOR_MAX_LABEL = 200

_STATUS_RU = {"queued": "в очереди", "triage": "ждёт разбора", "scheduled": "запланирован",
              "todo": "ждёт зависимостей", "ready": "готов к работе", "running": "в работе",
              "review": "на проверке", "blocked": "ждёт решения", "done": "готов",
              "archived": "в архиве"}
_MAX_ITEMS = 500


# ---------------------------------------------------------------- служебное

def _room(cfg, room):
    """Комната словарём: принимаем и dict, и id (интерфейс волны 8 — ``room_id``)."""
    if isinstance(room, dict):
        return room
    if isinstance(room, str) and room.strip():
        try:
            from . import rooms as rooms_mod
        except ImportError:  # pragma: no cover
            import rooms as rooms_mod  # type: ignore
        return rooms_mod.get_room(cfg, room.strip()) or {}
    return {}


def _board_of(room: dict, board: str | None = None) -> str:
    return str(board or (room or {}).get("board") or DEFAULT_BOARD)


def _tenant(room: dict) -> str:
    return str(room.get("tenant") or (TENANT_PREFIX + str(room.get("id") or ""))).strip()


def _db(cfg, board: str) -> Path:
    return Path(cfg.kanban_db(board))


def _connect(cfg, board: str):
    """Соединение ``mode=ro`` или None, если БД нет (доска не создана — не ошибка)."""
    db = _db(cfg, board)
    if not db.exists():
        return None
    try:
        con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=5)
    except sqlite3.Error:
        return None
    con.row_factory = sqlite3.Row
    return con


def _rows(con, sql: str, params) -> list:
    try:
        return con.execute(sql, params).fetchall()
    except sqlite3.Error:
        return []


def _marks(values) -> str:
    return ",".join("?" * len(values))


def _json(value) -> dict:
    try:
        data = json.loads(value or "{}", strict=False)
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, TypeError, ValueError):
        return {}


def card_row(cfg, board: str, task_id: str) -> dict:
    """Строка карточки (status/assignee/title/ошибки) — только чтение."""
    con = _connect(cfg, board)
    if con is None:
        return {}
    try:
        rows = _rows(con, "SELECT * FROM tasks WHERE id = ?", (str(task_id),))
    finally:
        con.close()
    return dict(rows[0]) if rows else {}


# ---------------------------------------------------------------- подписи ролей

def _profiles(cfg) -> dict:
    """Ростер: {профиль: описание} (файлы профилей, без subprocess)."""
    try:
        from . import engine_write as ew
    except ImportError:  # pragma: no cover
        import engine_write as ew  # type: ignore
    try:
        items = ew.list_profiles(cfg) or []
    except Exception:  # noqa: BLE001 - ростер недоступен → показываем имя профиля
        return {}
    out = {}
    for item in items:
        if isinstance(item, dict) and item.get("name"):
            out[str(item["name"])] = str(item.get("description") or "")
    return out


def _display_name(profile: str, room: dict, roster: dict) -> str:
    """Имя человека из описания профиля («Антон — юрист …» → «Антон»), иначе профиль."""
    for member in (room or {}).get("members") or []:
        if isinstance(member, dict) and member.get("profile") == profile and member.get("title"):
            return str(member["title"])
    description = str(roster.get(profile) or "").strip()
    for dash in (" — ", " - ", " – "):
        if dash in description:
            head = description.split(dash, 1)[0].strip()
            if 0 < len(head) <= 40:
                return head
    return profile


def role_label(profile: str, room: dict) -> str:
    """Роль по-русски: руководитель комнаты / критик / исполнитель / наблюдатель."""
    name = str(profile or "").strip()
    if not name:
        return ""
    if name == str((room or {}).get("orchestrator") or ""):
        return ROLE_RU["orchestrator"]
    if name == str((room or {}).get("critic") or ""):
        return ROLE_RU["critic"]
    for member in (room or {}).get("members") or []:
        if isinstance(member, dict) and member.get("profile") == name:
            return ROLE_RU.get(str(member.get("role") or "worker"), "участник")
    return "участник"


def author_label(cfg, room: dict, profile: str, roster: dict | None = None) -> str:
    """Подпись автора: имя владельца из настройки или «Антон · исполнитель»."""
    name = str(profile or "").strip()
    if not name or name == "mikhail":
        return _owner_name(cfg)
    if name == "system":
        return "Диалог задачи"
    roster = _profiles(cfg) if roster is None else roster
    role = role_label(name, room)
    person = _display_name(name, room, roster)
    return f"{person} · {role}" if role else person


# ---------------------------------------------------------------- карточки «Уточнение»

def _note_cards(con, root_id: str, tenant: str, titles=None) -> list[dict]:
    """Карточки «Уточнение от …» этого запроса (не дочерние корня, tenant комнаты).

    Префикс ключа экранируется (`like_prefix`): `_` в id запроса — не «любой символ», иначе
    шаблон цеплял бы карточки чужих запросов с похожим id (B-49b).

    `titles` — оба допустимых заголовка: новый (имя владельца из настройки) и
    прежний «Уточнение от Михаила» (карточки, созданные до волны 34).
    """
    key_like = like_prefix(NOTE_KEY_PREFIX + root_id)
    rows = _rows(con, "SELECT id,title,body,status,assignee,created_at,idempotency_key "
                      "FROM tasks WHERE COALESCE(idempotency_key,'') LIKE ? ESCAPE '\\'", (key_like,))
    if not rows and tenant:
        want = tuple(titles or (NOTE_TITLE,))
        rows = _rows(con, "SELECT id,title,body,status,assignee,created_at,idempotency_key "
                          "FROM tasks WHERE title IN (%s) AND COALESCE(tenant,'') = ?"
                     % _marks(want), list(want) + [tenant])
    out = []
    for row in rows:
        body = str(row["body"] or "")
        if root_id not in body:      # чужая карточка с похожим ключом — не наша
            continue
        out.append(dict(row))
    return out


def _open_note(cfg, board: str, root_id: str, tenant: str) -> dict:
    """Незавершённая карточка «Уточнение» этого запроса (для пакетирования)."""
    con = _connect(cfg, board)
    if con is None:
        return {}
    try:
        cards = _note_cards(con, root_id, tenant, (note_title(cfg), NOTE_TITLE))
    finally:
        con.close()
    for card in cards:
        if str(card.get("status") or "") in ("triage", "todo", "ready", "running"):
            return card
    return {}


# ---------------------------------------------------------------- чтение ленты

def _decision_status_action(text) -> str:
    """«Снять — неактуально» / «Вернуть» из метки решения ('' — это не оно).

    W21-S2 (B-47): такие строки меняют только список решений и событием свода НЕ
    считаются — иначе автообновление будило руководителя из-за уборки списка.
    """
    value = str(text or "")
    if not answers.decision_kind_of(value):
        return ""
    tail = value.split("]", 1)[1].strip().lower() if "]" in value else ""
    if tail.startswith("снять"):
        return "dismiss"
    if tail.startswith("вернуть"):
        return "restore"
    return ""


def _anchor_label_of(text) -> str:
    """«[к пункту: Витрина] …» → «Витрина» (K4: метка видна в ленте)."""
    raw = str(text or "")
    if not raw.startswith(ANCHOR_PREFIX):
        return ""
    end = raw.find("]", len(ANCHOR_PREFIX))
    if end < 0:
        return ""
    return " ".join(raw[len(ANCHOR_PREFIX):end].split())


def _comment_item(cfg, room: dict, row, roster: dict) -> dict:
    author = str(row["author"] or "mikhail")
    mikhail = author in ("mikhail", "Михаил")
    body = str(row["body"] or "")
    item = {"id": "c%d" % int(row["id"]), "at": int(row["created_at"] or 0),
            "author_kind": "mikhail" if mikhail else "agent",
            "author": "mikhail" if mikhail else author,
            "author_label": _owner_name(cfg) if mikhail else author_label(cfg, room, author, roster),
            "text": body, "task_id": str(row["task_id"] or "") or None,
            "kind": "message" if mikhail else "comment"}
    if mikhail:
        anchor_label = _anchor_label_of(body)
        if anchor_label:
            item["anchor_label"] = anchor_label     # W36-P2 (K4)
        status_action = _decision_status_action(body)
        if status_action:
            item["svod_event"] = False          # B-47: не событие живого свода
            item["decision_action"] = status_action
        # W29-Q9: «Учёл» — не отдельное событие свода: ответ уже учтён меткой ответа.
        if body.startswith(ACK_MARK):
            item["svod_event"] = False
    # W14-D §1: ответ на вопрос — ОТДЕЛЬНЫЙ тип записи со ссылкой на вопрос,
    # а не обычное сообщение в общем чате.
    kind = answers.answer_kind_of(body) if mikhail else ""
    if kind:
        item["kind"] = "answer"
        item["answer_kind"] = kind
        item["question_id"] = answers.question_id_of(body) or None
        item["question_text"] = answers.question_text_of(body) or None
        item["text"] = answers.answer_text_of(body)
        item["text_mark"] = body
    return item


_EVENT_TEXT = {
    "decomposed": "Руководитель разложил задачу на карточки.",
    "blocked": "Карточка ждёт решения.",
    "unblocked": "Работа продолжена.",
    "completed": "Шаг готов.",
    "review_requested": "Карточка ушла на проверку.",
    "reclaimed": "Карточка возвращена в очередь.",
}
_EVENT_KINDS = tuple(_EVENT_TEXT)


def _event_item(row, titles: dict) -> dict | None:
    kind = str(row["kind"] or "")
    if kind not in _EVENT_TEXT:
        return None
    payload = _json(row["payload"])
    task_id = str(row["task_id"] or "")
    title = titles.get(task_id) or ""
    text = _EVENT_TEXT[kind]
    if kind == "decomposed":
        children = payload.get("child_ids")
        if isinstance(children, list) and children:
            text = "Руководитель разложил задачу: карточек — %d." % len(children)
    elif title:
        text = "%s «%s»" % (_EVENT_TEXT[kind].rstrip("."), _short(title, 80))
    return {"id": "e%d" % int(row["id"]), "at": int(row["created_at"] or 0),
            "author_kind": "system", "author": "system", "author_label": "Диалог задачи",
            "text": text, "task_id": task_id or None, "kind": "event"}


def _short(text: str, limit: int = 90) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


#: Размер части длинного сообщения. Режем ТОЛЬКО по границе части и с явной
#: пометкой «часть i из n» — текст человека не теряется (Д80, W34-C1).
PART_MAX = 3500


def _split_text(text: str, limit: int = PART_MAX) -> list:
    """Длинный текст → части без потери знаков (по строкам, затем по словам)."""
    value = str(text or "")
    if len(value) <= limit:
        return [value] if value else [""]
    parts, buf = [], ""
    for line in value.split("\n"):
        while len(line) > limit:                 # строка длиннее части — режем по словам
            cut = line.rfind(" ", 0, limit)
            cut = cut if cut > limit // 2 else limit
            piece, line = line[:cut], line[cut:].lstrip()
            if buf:
                parts.append(buf)
                buf = ""
            parts.append(piece)
        if buf and len(buf) + 1 + len(line) > limit:
            parts.append(buf)
            buf = line
        else:
            buf = (buf + "\n" + line) if buf else line
    if buf:
        parts.append(buf)
    return parts or [""]


def _owner_name(cfg) -> str:
    """Подпись владельца из настроек (Д79). Внутренний id `mikhail` не меняется."""
    try:
        try:
            from . import delivery as delivery_mod
        except ImportError:                      # pragma: no cover - плоский импорт
            import delivery as delivery_mod       # type: ignore
        return str(delivery_mod.owner(cfg).get("name") or "Вы")
    except Exception:                            # noqa: BLE001 - подпись вторична
        return "Вы"


def note_title(cfg) -> str:
    """Заголовок НОВОЙ карточки-сообщения — имя владельца из настройки (Д79).

    Внутренний id и прежний заголовок (`NOTE_TITLE`) остаются для поиска старых
    карточек. «Вы» — форма обращения, в заголовке она не читается («Уточнение от
    Вы»), поэтому по умолчанию — «Уточнение от человека».
    """
    name = str(_owner_name(cfg) or "").strip()
    if not name or name == "Вы":
        return NOTE_TITLE_ANON
    return NOTE_TITLE_PREFIX + "«%s»" % name


def _run_rows(con, ids: list) -> list:
    if not ids:
        return []
    return _rows(con, "SELECT id,task_id,profile,status,outcome,summary,ended_at,metadata "
                      "FROM task_runs WHERE task_id IN (%s) ORDER BY COALESCE(ended_at,0), id"
                 % _marks(ids), ids)


def _versions(con, root_id: str) -> list:
    """Завершённые run'ы корня → «Версия N готова» (счёт по порядку завершения)."""
    rows = _run_rows(con, [root_id])
    out, number = [], 0
    for row in rows:
        status = str(row["status"] or "")
        if not (status in ("done", "completed") or str(row["outcome"] or "") == "completed"):
            continue
        number += 1
        out.append({"id": "v%d" % int(row["id"]), "at": int(row["ended_at"] or 0),
                    "author_kind": "system", "author": "system",
                    "author_label": "Диалог задачи",
                    "text": "Версия %d готова." % number, "task_id": root_id, "kind": "event"})
    return out


def get_thread(cfg, root_id, *, room=None, board=None, limit: int = _MAX_ITEMS) -> list:
    """Лента диалога запроса ``ThreadItem[]`` по времени (см. договорённость волны 8)."""
    root = assert_task_id(root_id, "rid")
    room = _room(cfg, room)
    board = _board_of(room, board)
    con = _connect(cfg, board)
    if con is None:
        return []
    try:
        notes = _note_cards(con, root, _tenant(room), (note_title(cfg), NOTE_TITLE))
        tree = set(tree_ids(cfg, board, root)) or {root}
        tree |= {str(note["id"]) for note in notes}
        ids = sorted(tree)
        roster = _profiles(cfg)
        titles = {str(r["id"]): str(r["title"] or "")
                  for r in _rows(con, "SELECT id,title FROM tasks WHERE id IN (%s)" % _marks(ids), ids)}
        items: list = []
        for row in _rows(con, "SELECT id,task_id,author,body,created_at FROM task_comments "
                              "WHERE task_id IN (%s) ORDER BY created_at, id" % _marks(ids), ids):
            items.append(_comment_item(cfg, room, row, roster))
        for row in _rows(con, "SELECT id,task_id,kind,payload,created_at FROM task_events "
                              "WHERE task_id IN (%s) AND kind IN (%s) ORDER BY created_at, id"
                         % (_marks(ids), _marks(list(_EVENT_KINDS))), ids + list(_EVENT_KINDS)):
            item = _event_item(row, titles)
            if item:
                items.append(item)
        items.extend(_versions(con, root))
        for note in notes:      # «приняли уточнение» + итог карточки как сообщение команды
            items.append({"id": "n%s" % note["id"], "at": int(note["created_at"] or 0),
                          "author_kind": "system", "author": "system",
                          "author_label": "Диалог задачи",
                          "text": "Уточнение передано руководителю комнаты.",
                          "task_id": str(note["id"]), "kind": "event"})
            done = [r for r in _run_rows(con, [note["id"]])
                    if str(r["status"] or "") in ("done", "completed")
                    or str(r["outcome"] or "") == "completed"]
            summary = str((done[-1]["summary"] if done else "") or "").strip()
            if summary:
                lead = str(note.get("assignee") or "")
                items.append({"id": "s%s" % done[-1]["id"], "at": int(done[-1]["ended_at"] or 0),
                              "author_kind": "agent", "author": lead,
                              "author_label": author_label(cfg, room, lead, roster),
                              "text": summary, "task_id": str(note["id"]), "kind": "comment"})
    finally:
        con.close()
    items.sort(key=lambda item: (int(item.get("at") or 0), 0 if item.get("kind") != "event" else 1,
                                 str(item.get("id"))))
    return items[: max(1, int(limit))]


# ---------------------------------------------------------------- запись

def _validate_text(text) -> str:
    value = no_nul(text, "text")
    value = value.strip() if isinstance(value, str) else ""
    if not value:
        raise EngineWriteError("bad_request", "Пустое сообщение — напишите текст.",
                              detail={"field": "text"})
    if len(value) > MAX_TEXT:
        raise EngineWriteError("bad_request",
                              "Слишком длинное сообщение: %d знаков, а можно не больше %d."
                              % (len(value), MAX_TEXT),
                              detail={"field": "text", "length": len(value), "limit": MAX_TEXT})
    return value


def normalize_anchor(raw):
    """W36-P2 (K4): метка «к пункту» — ``{kind, ref, label}`` или ``None``.

    Старые клиенты поле не шлют — это норма. Кривое значение — отказ с понятным
    русским текстом (HTTP 400 на уровне маршрута), а не молчаливая потеря метки.
    """
    if raw in (None, "", {}):
        return None
    if not isinstance(raw, dict):
        raise EngineWriteError("bad_request",
                              "Метка «к пункту»: ожидается объект {kind, ref, label}.",
                              detail={"field": "anchor"})
    kind = str(raw.get("kind") or "").strip().lower()
    if kind not in ANCHOR_KINDS:
        raise EngineWriteError(
            "bad_request",
            "Метка «к пункту»: неизвестное место «%s». Допустимо: ТЗ (spec), "
            "свод (svod), план (plan)." % (kind or "—"),
            detail={"field": "anchor", "allowed": list(ANCHOR_KINDS)})
    ref = raw.get("ref")
    if not isinstance(ref, str) or not ref.strip():
        raise EngineWriteError("bad_request",
                              "Метка «к пункту»: не указан пункт — передайте ref.",
                              detail={"field": "anchor", "part": "ref"})
    label = raw.get("label")
    if not isinstance(label, str) or not label.strip():
        raise EngineWriteError("bad_request",
                              "Метка «к пункту»: не указана подпись пункта — передайте label.",
                              detail={"field": "anchor", "part": "label"})
    ref = ref.strip()
    label = label.strip()
    if "\x00" in ref or "\x00" in label:
        raise EngineWriteError("bad_request", "Метка «к пункту»: недопустимый символ.",
                              detail={"field": "anchor"})
    if len(ref) > ANCHOR_MAX_REF:
        raise EngineWriteError("bad_request",
                              "Метка «к пункту»: ref длиннее %d знаков." % ANCHOR_MAX_REF,
                              detail={"field": "anchor", "part": "ref",
                                      "length": len(ref), "limit": ANCHOR_MAX_REF})
    if len(label) > ANCHOR_MAX_LABEL:
        raise EngineWriteError("bad_request",
                              "Метка «к пункту»: подпись длиннее %d знаков." % ANCHOR_MAX_LABEL,
                              detail={"field": "anchor", "part": "label",
                                      "length": len(label), "limit": ANCHOR_MAX_LABEL})
    return {"kind": kind, "ref": ref, "label": label}


def anchor_comment(anchor) -> str:
    """Первая строка сообщения руководителю: «[к пункту: <label>]»."""
    if not isinstance(anchor, dict):
        return ""
    label = " ".join(str(anchor.get("label") or "").split())
    return (ANCHOR_PREFIX + label + "]") if label else ""


def _attach_paths(cfg, attach) -> list:
    """Пути вложений: «файл существует, это файл, читается» (W28-A).

    Белого списка папок и расширений здесь больше нет (дефект 4): если человек
    приложил файл, доступ одобрен им, а агент всё равно читает файл своими
    инструментами. Секреты (`.env`, ключи, токены) требуют явного подтверждения —
    ``AttachmentError`` с кодом ``needs_confirm``. ``cfg`` остался в подписи ради
    совместимости вызовов.
    """
    if attach in (None, ""):
        return []
    try:
        return attachments.check_all(attach, limit=attachments.MAX_ATTACH)
    except attachments.AttachmentError as exc:
        raise EngineWriteError(exc.code, exc.message, detail=dict(exc.detail),
                               http_status=exc.status) from exc


def _lead(room: dict, row: dict) -> str:
    """Руководитель комнаты; если он не задан — исполнитель корня."""
    lead = str(room.get("orchestrator") or row.get("assignee") or "").strip()
    if not lead:
        raise EngineWriteError("conflict",
                              "У комнаты не назначен руководитель, а у запроса — исполнитель: "
                              "сообщение некому передать.",
                              detail={"reason": "no_lead"})
    return lead


def _team_line(cfg, room: dict) -> str:
    """Кого касается: профили комнаты с ролями по-русски."""
    roster, seen, parts = _profiles(cfg), set(), []
    lead = str(room.get("orchestrator") or "")
    for name in [lead] + [m.get("profile") for m in (room.get("members") or []) if isinstance(m, dict)] \
            + [room.get("critic")]:
        name = str(name or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        parts.append("%s (%s)" % (name, role_label(name, room)))
    return "; ".join(parts)


def note_contract_path(cfg, room: dict, root: str) -> str:
    """Путь к файлу подробной инструкции «Уточнения» в папке проекта комнаты (W29-Q9).

    ``""`` — папки проекта нет: в карточке останется краткая инструкция, которой
    достаточно для работы (все правила в ней есть, файл — только подробности).
    """
    name = str(root or "").strip()
    if not name:
        return ""
    try:
        try:
            from . import contract as contract_mod
        except ImportError:  # pragma: no cover - плоский импорт
            import contract as contract_mod  # type: ignore
        project, _mirror = contract_mod.files_places(room, cfg)
    except Exception:  # noqa: BLE001 - путь не должен мешать создать карточку
        return ""
    if not project:
        return ""
    try:
        return str(Path(project) / ("УТОЧНЕНИЕ-%s.md" % name))
    except (TypeError, ValueError):        # pragma: no cover - экзотический путь
        return ""


def note_contract_text(cfg, room: dict, root: str, lead: str, urgent: bool = False) -> str:
    """Подробная инструкция руководителю (то, что раньше целиком лежало в карточке).

    W29-Q9: тело «Уточнения» было 1 780 знаков, из них 1 583 — инструкция а–е.
    Теперь в карточке — краткая инструкция (`build_note_instruction`), а подробности
    (форматы metadata, перечень состава, примеры) живут файлом в папке проекта.
    """
    tenant = _tenant(room)
    team = _team_line(cfg, room)
    lines = [
        "Подробная инструкция к карточке «%s» (краткая версия — в карточке)." % note_title(cfg),
        "Запрос: %s. Руководитель комнаты: %s." % (root, lead),
        "Что сделать:",
        "а) Перечитай корень и все карточки запроса: kanban_show(task_id=\"%s\") — статусы, тела, "
        "комментарии; дочерние карточки видны в parents/children." % root,
        "б) Реши, кого это касается по компетенции, а кого — нет. Состав комнаты: %s."
        % (team or "—"),
        "в) Каждому затронутому — комментарий на ЕГО карточку: "
        "kanban_comment(task_id=\"<карточка>\", body=\"[Руководитель → <роль>] <что учесть и что "
        "сделать>\"). Если нужной карточки нет — создай её: kanban_create(title=…, "
        "assignee=<профиль>, parents=[\"%s\"], tenant=\"%s\", body=…), при необходимости свяжи "
        "kanban_link. Переназначить существующую карточку инструментом нельзя — создавай новую."
        % (root, tenant),
        "г) Остальных не трогай, работу не останавливай: kanban_block — только если без ответа "
        "владельца продолжать нельзя.",
        "д) На корне оставь комментарий: kanban_comment(task_id=\"%s\", body=\"Принял; передал: "
        "<кому и что>\")." % root,
        "е) Заверши СВОЮ карточку: kanban_complete(summary=<короткий свод: что учтено и кому "
        "передано, по-русски>, metadata={\"relayed\":[{\"to\":\"<профиль>\",\"what\":\"…\"}], "
        "\"acknowledged\":[\"…\"]}). В своде обязательно блок «Учтено из уточнений».",
    ]
    if urgent:
        lines.insert(2, "Срочность: " + URGENT_LINE)
    if bool(room.get("project_mode")):
        lines += [
            "ж) Проектный режим включён: если сообщение меняет карту проекта, приложи к своей "
            "карточке блок plan_patch и кратко объясни причину — "
            "metadata={\"plan_patch\":{\"add\":[{\"title\":\"…\",\"goal\":\"…\",\"owner\":\"<профиль>\","
            "\"members\":[\"<профиль>\"],\"depends_on\":[\"<id>\"],\"due\":\"YYYY-MM-DD\","
            "\"reason\":\"…\"}], \"change\":[{\"id\":\"s1\",\"fields\":{\"due\":\"YYYY-MM-DD\","
            "\"owner\":\"<профиль>\"}}], \"drop\":[{\"id\":\"s1\",\"reason\":\"почему\"}], "
            "\"note\":\"почему меняешь карту\"}}. Поля направления те же, что в карте: title, goal, "
            "owner, members, depends_on, due, reason (и status). Правки текста, сроков, "
            "исполнителей и статуса приложение применит само; новые направления и перезапуск "
            "сделанного ждут «Запустить» у владельца. Исполнители — только из состава комнаты.",
        ]
    lines += [
        "Твой свод и комментарии попадут в диалог запроса автоматически. Работать можно только "
        "инструментами канбана (%s) и своими обычными навыками Hermes." % ", ".join(LEAD_TOOLS),
    ]
    return "\n".join(lines)


def ensure_note_contract_file(cfg, room: dict, root: str, lead: str, urgent: bool = False) -> str:
    """Положить подробную инструкцию файлом в папку проекта и вернуть путь (W29-Q9).

    Пишем только если папка проекта уже существует (как `contract.ensure_contract_file`):
    создавать каталоги из сборки карточки нельзя. Ошибка записи не мешает карточке.
    """
    path = note_contract_path(cfg, room, root)
    if not path:
        return ""
    target = Path(path)
    try:
        if not target.parent.is_dir():
            return ""
        text = note_contract_text(cfg, room, root, lead, urgent)
        if target.is_file():
            try:
                if target.read_text(encoding="utf-8", errors="replace") == text:
                    return path
            except OSError:
                pass
        target.write_text(text, encoding="utf-8")
        return path
    except (OSError, ValueError):
        return ""


def build_note_instruction(cfg, room: dict, root: str, lead: str, urgent: bool = False,
                           file_path: str = "") -> str:
    """Краткая инструкция руководителю (W29-Q9): все правила, без повторов и примеров.

    Смысловые правила сохранены: перечитать корень, передать только затронутым,
    не останавливать работу, блокировать лишь при невозможности продолжать,
    отметить на корне, завершить свою карточку с «Учтено из уточнений», plan_patch
    в проектном режиме. Подробности (форматы, состав) — файлом по ``file_path``.
    """
    tenant = _tenant(room)
    lines = [
        "Ты — руководитель комнаты «%s» (%s); сообщение пришло ТЕБЕ, не остальным."
        % (str(room.get("title") or room.get("id") or "комната"), lead),
    ]
    if urgent:
        lines.append(URGENT_LINE)
    lines += [
        "Что сделать:",
        "1) Перечитай корень и карточки: kanban_show(task_id=\"%s\") — статусы, тела, "
        "комментарии." % root,
        "2) Передай затронутым: kanban_comment(task_id=\"…\", body=\"[Руководитель → <роль>] "
        "что учесть и что сделать\"). Нет карточки — kanban_create(assignee, "
        "parents=[\"%s\"], tenant=\"%s\") + kanban_link при связи; переназначить "
        "существующую нельзя." % (root, tenant),
        "3) Остальных не трогай, работу не останавливай; kanban_block — только если без "
        "ответа продолжать нельзя. На корне: kanban_comment(task_id=\"%s\", "
        "body=\"Принял; передал: …\")." % root,
        "4) Заверши свою: kanban_complete(summary=<что учтено и кому передано>, "
        "metadata={relayed, acknowledged}); в своде блок «Учтено из уточнений».",
    ]
    if bool(room.get("project_mode")):
        lines.append(
            "5) Проектный режим: меняешь карту — metadata.plan_patch {add, change, drop, "
            "note} + причина; правки приложение применит само, новое и перезапуск ждут "
            "«Запустить», исполнители — из состава.")
    lines.append("Свод и комментарии попадут в диалог автоматически. Работай инструментами "
                 "канбана и своими навыками Hermes.")
    if file_path:
        lines.append("Подробная инструкция (форматы metadata, частые ошибки): %s" % file_path)
    return "\n".join(lines)


def build_note_body(cfg, room: dict, root: str, row: dict, text: str, attach=None,
                    lead: str = "", urgent: bool = False) -> str:
    """Тело карточки «Уточнение от Михаила»: текст + краткая инструкция (W29-Q9)."""
    title = str(row.get("title") or "")
    status = _STATUS_RU.get(str(row.get("status") or ""), str(row.get("status") or ""))
    lines = [
        "СООБЩЕНИЕ ВЛАДЕЛЬЦА (дословно, передано приложением «Комната команды»):",
        "<<<УТОЧНЕНИЕ>>>", text, "<<<КОНЕЦ УТОЧНЕНИЯ>>>", "",
        "Запрос: %s «%s» (сейчас %s)." % (root, _short(title, 120), status or "неизвестно"),
    ]
    if attach:
        lines.append("Приложенные файлы: " + "; ".join(attach))
    lines.append("")
    path = ensure_note_contract_file(cfg, room, root, lead, urgent)
    lines.append(build_note_instruction(cfg, room, root, lead, urgent, path))
    return "\n".join(lines)



def _comment(cfg, board: str, task_id: str, text: str, author: str = "mikhail") -> int:
    """Комментарий CLI: id идёт позиционально, текст — после `--` (без инъекций опций)."""
    _out, ms = _run(cfg, board, ["comment", task_id, opt("author", author), "--", text])
    return int(ms or 0)


def _paused_now(cfg, room, root: str) -> bool:
    """1.18.0 (B): корень на паузе — новые карточки-уведомления не создаются.

    Ответы и сообщения владельца при этом уже сохранены (комментарий/реестр),
    работа не будится до «Пуск».
    """
    try:
        try:
            from . import root_control as _rc
        except ImportError:  # pragma: no cover
            import root_control as _rc  # type: ignore
        return _rc.is_paused(cfg, room, root)
    except Exception:  # noqa: BLE001
        return False


def clarify_window_s(room) -> int:
    """Окно накопления уточнений: 60…120 с (по умолчанию 90), 0 — выключено явно."""
    raw = (room or {}).get("clarify_window_s") if isinstance(room, dict) else None
    if raw is None:
        return CLARIFY_WINDOW_S
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return CLARIFY_WINDOW_S
    if value <= 0:
        return 0
    return max(60, min(120, value))


def _pending_path(cfg, room_id: str) -> Path:
    base = getattr(cfg, "state_dir", None)
    if base is None:
        data_dir = getattr(cfg, "data_dir", None)
        base = (Path(data_dir) / "state") if data_dir is not None else Path("data/state")
    return Path(base) / str(room_id or "") / PENDING_FILE


def load_pending(cfg, room_id: str) -> dict:
    try:
        try:
            from . import statefiles as _sf
        except ImportError:  # pragma: no cover
            import statefiles as _sf  # type: ignore
        data = _sf.read_json(_pending_path(cfg, room_id), {}) or {}
    except Exception:  # noqa: BLE001
        data = {}
    return data if isinstance(data, dict) else {}


def save_pending(cfg, room_id: str, data: dict) -> None:
    try:
        try:
            from . import statefiles as _sf
        except ImportError:  # pragma: no cover
            import statefiles as _sf  # type: ignore
        path = _pending_path(cfg, room_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        _sf.write_json_atomic(path, data)
    except Exception:  # noqa: BLE001
        pass


def _already_answered(cfg, room, root: str, text: str) -> bool:
    """Не будить руководителя, если ответ на вопрос уже дан (A5).

    Смотрим реестр ответов комнаты: если сообщение уверенно отвечает на вопрос,
    по которому ответ уже записан (``answered``), новая карточка не нужна.
    """
    try:
        import registry as _reg
        rec = _reg.get(cfg, str((room or {}).get("id") or ""), root) or {}
    except Exception:  # noqa: BLE001
        return False
    answers = rec.get("answers") if isinstance(rec.get("answers"), dict) else {}
    if not answers:
        return False
    try:
        from . import question_gate as gate_mod
    except ImportError:  # pragma: no cover
        import question_gate as gate_mod  # type: ignore
    for _qid, record in answers.items():
        if not isinstance(record, dict) or not record.get("answered"):
            continue
        qtext = str(record.get("question_text") or "").strip()
        if not qtext:
            continue
        try:
            found = gate_mod.match_answer({"text": qtext}, text)
        except Exception:  # noqa: BLE001
            found = None
        if found and found.get("level") == "confident":
            return True
    return False


def flush_pending(cfg, room, now=None, detail=None, log=None) -> dict:
    """Волна 40 (A5): выпустить накопленные уточнения, у которых вышло окно.

    Вызывается из сторожа. Одно уточнение на задачу — из всех накопленных
    сообщений; открытая карточка «Уточнение» по-прежнему пакетирует.
    """
    now = int(time.time() if now is None else now)
    room = _room(cfg, room)
    if not room:
        return {"created": 0, "items": []}
    room_id = str(room.get("id") or "")
    board = _board_of(room)
    data = load_pending(cfg, room_id)
    roots = data.get("roots") if isinstance(data.get("roots"), dict) else {}
    created = []
    changed = False
    for root, node in list(roots.items()):
        if not isinstance(node, dict):
            continue
        items = [x for x in (node.get("items") or []) if isinstance(x, dict)]
        if not items:
            roots.pop(root, None)
            changed = True
            continue
        due_at = min(int(x.get("due_at") or 0) for x in items)
        if now < due_at:
            continue
        row = card_row(cfg, board, root)
        if not row:
            roots.pop(root, None)
            changed = True
            continue
        try:
            from . import autorun_policy as _policy
            ok, why = _policy.may_autorun(cfg, room, root, "clarification",
                                          detail=detail if isinstance(detail, dict)
                                          and str((detail or {}).get("id") or root) == root
                                          else {"id": root, "status": str(row.get("status") or "")},
                                          now=now)
        except Exception:  # noqa: BLE001
            ok, why = True, "ok"
        if not ok:
            if str(why).startswith("frozen_"):
                roots.pop(root, None)       # замерла — накопленное не будим
                changed = True
            continue
        note = _open_note(cfg, board, root, _tenant(room))
        value = "\n\n".join(str(x.get("text") or "") for x in items if str(x.get("text") or "").strip())
        attach = []
        for x in items:
            attach.extend(x.get("attach") or [])
        if not value:
            roots.pop(root, None)
            changed = True
            continue
        if note:
            card_id = str(note["id"])
            _comment(cfg, board, card_id, NOTE_MARK + " " + value)
            _comment(cfg, board, root, NOTE_MARK + " " + value)
            merged = True
        else:
            card_id = _create_note(cfg, room, board, root, row, value, attach or None,
                                   _lead(room, row), bool(node.get("urgent")))
            merged = False
        created.append({"root_id": root, "card_id": card_id, "merged": merged,
                        "count": len(items), "at": now})
        roots.pop(root, None)
        changed = True
    if changed:
        data["roots"] = roots
        save_pending(cfg, room_id, data)
    return {"created": len(created), "items": created}


def _create_note(cfg, room: dict, board: str, root: str, row: dict, text: str, attach,
                  lead: str, urgent: bool, body: str | None = None,
                  key_seed: str = "") -> str:
    body = body or build_note_body(cfg, room, root, row, text, attach, lead, urgent)
    key = NOTE_KEY_PREFIX + root + "-" + hashlib.sha1(
        (text + "|" + str(int(urgent)) + "|" + key_seed).encode("utf-8")).hexdigest()[:10]
    path = _write_body(cfg, body, "note-" + root)
    # W29-P10: карточка «Уточнение» уходит РУКОВОДИТЕЛЮ — модель комнаты нужна сразу в
    # `create`, иначе она стартует на модели профиля (единственный путь создания карточек
    # вне `engine_write`, который этого не делал). W29-Q9: у «Уточнения» своя рутина —
    # модель для рутинного сведения, если комната её выбрала, иначе модель руководителя.
    model_args, settings = _routine_args(cfg, room, lead)
    try:
        args = ["create", note_title(cfg), opt("assignee", lead), opt("tenant", _tenant(room)),
                opt("created-by", CREATED_BY), *model_args, opt("idempotency-key", key),
                opt("body-file", path), "--json"]
        data, _ms = _run_json(cfg, board, args)
    finally:
        try:
            path.unlink()          # временное тело не оставляем
        except OSError:
            pass
    card_id = str((data or {}).get("id") or "")
    if not card_id:
        raise EngineWriteError("engine_error", "Канбан не вернул id карточки «Уточнение».",
                              json.dumps(data, ensure_ascii=False)[:400])
    _push_reasoning(cfg, board, card_id, str((settings or {}).get("reasoning") or ""))
    return card_id


def _revise(cfg, room: dict, board: str, root: str, text: str) -> dict:
    """«На доработку» готового запроса (существующий revise → версия N+1)."""
    try:
        from . import critic_loop as loop
        from . import engine_read as reader
        from . import registry as reg
    except ImportError:  # pragma: no cover
        return {"ok": False, "warning": "Модуль доработки недоступен — отправьте «На доработку» вручную."}
    try:
        record = reg.get(cfg, str(room.get("id") or ""), root) or {}
        detail = reader.request_detail(cfg, board, root, room, record.get("extra_cards") or [],
                                       record.get("critic"))
        res = loop.manual_revision(cfg, room, record, detail, text) or {}
    except EngineWriteError as exc:
        return {"ok": False, "code": exc.code, "message": str(exc)}
    except Exception as exc:  # noqa: BLE001 - сообщение уже передано, доработка вторична
        return {"ok": False, "warning": "Доработку не удалось запустить: %s" % exc}
    return {"ok": True, "task_id": res.get("task_id"), "version": res.get("version")}


def _failed(row: dict) -> bool:
    """Запрос упал: явная ошибка карточки при незавершённом статусе."""
    status = str(row.get("status") or "")
    if status in ("done", "archived", "running"):
        return False
    return bool(row.get("last_failure_error")) or int(row.get("consecutive_failures") or 0) > 0


def _retry(cfg, board: str, root: str) -> dict:
    """«Повторить с уточнением»: существующий retry (promote/unblock/reopen-review)."""
    try:
        from . import engine_write as ew
    except ImportError:  # pragma: no cover
        return {"ok": False, "warning": "Модуль записи недоступен — повторите действие вручную."}
    try:
        res = ew.act(cfg, board, root, "retry", task_id=root)
    except EngineWriteError as exc:
        if exc.code == "conflict":
            return {"ok": False, "code": "conflict", "message": str(exc)}
        raise
    return {"ok": True, "detail": res.get("detail"), "task_id": res.get("task_id")}


def _last_comment_text(cfg, board: str, root: str) -> dict:
    """Комментарий, который только что записали на корень (для ``message``)."""
    con = _connect(cfg, board)
    if con is None:
        return {}
    try:
        rows = _rows(con, "SELECT id,task_id,author,body,created_at FROM task_comments "
                          "WHERE task_id = ? ORDER BY id DESC LIMIT 1", (root,))
    finally:
        con.close()
    if not rows or NOTE_MARK not in str(rows[0]["body"] or ""):
        return {}
    row = rows[0]
    return {"id": "c%d" % int(row["id"]), "at": int(row["created_at"] or 0),
            "author_kind": "mikhail", "author": "mikhail", "author_label": _owner_name(cfg),
            "text": str(row["body"] or ""), "task_id": root, "kind": "message"}


def post_message(cfg, room, rid, text, attach=None, urgent: bool = False, anchor=None) -> dict:
    """Сообщение Михаила руководителю комнаты (Д1).

    Возвращает ``{message, thread, routed_to, merged}`` + диагностику ``created``:
    комментарий на корень всегда, карточка «Уточнение от Михаила» — если открытой нет
    (иначе новый текст дописывается комментарием к ней). Готовый запрос дополнительно
    уходит «На доработку», упавший — повторяется с уточнением.

    W36-P2 (K4): необязательная метка ``anchor {kind, ref, label}`` дописывает в
    начало текста для руководителя строку ``[к пункту: <label>]``; та же метка
    видна в ленте. Кривая метка — отказ ``bad_request`` до записи.
    """
    root = assert_task_id(rid, "rid")
    room = _room(cfg, room)
    if not room:
        raise EngineWriteError("not_found", "Комната запроса не найдена.",
                              detail={"reason": "room_not_found"}, http_status=404)
    board = _board_of(room)
    value = _validate_text(text)
    anchor = normalize_anchor(anchor)
    row = card_row(cfg, board, root)
    if not row:
        raise EngineWriteError("not_found", "Запрос не найден на доске комнаты.",
                              detail={"reason": "no_card", "rid": root}, http_status=404)
    attach = _attach_paths(cfg, attach)
    lead = _lead(room, row)
    comment = NOTE_MARK + " " + value
    if attach:
        comment += "\n\nПриложенные файлы:\n" + "\n".join("- " + path for path in attach)
    if anchor:
        comment = anchor_comment(anchor) + "\n" + comment   # «[к пункту: …]» — первой строкой
    # 1.18.0 (A5): короткое подтверждение — «Учёл» без карточки и без сессии.
    if not attach and answers.is_simple_ack(value) and not urgent:
        ack = post_ack(cfg, room, rid, {}, value)
        thread = get_thread(cfg, root, room=room, board=board)
        now_at = int(time.time())
        return {
            "routed_to": lead, "merged": False, "task_id": None,
            "status": str(row.get("status") or ""), "anchor": anchor,
            "ack": True, "created": False,
            "message": {"id": "c0", "at": now_at, "author_kind": "mikhail",
                        "author": "mikhail", "author_label": _owner_name(cfg),
                        "text": str(ack.get("text") or comment), "task_id": root,
                        "kind": "message"},
            "thread": thread,
        }
    # 1.18.0 (A5): если ответ на вопрос уже записан — не будим руководителя.
    if _already_answered(cfg, room, root, value):
        thread = get_thread(cfg, root, room=room, board=board)
        now_at = int(time.time())
        return {
            "routed_to": lead, "merged": False, "task_id": None,
            "status": str(row.get("status") or ""), "anchor": anchor,
            "answered_already": True, "created": False,
            "message": {"id": "c0", "at": now_at, "author_kind": "mikhail",
                        "author": "mikhail", "author_label": _owner_name(cfg),
                        "text": value, "task_id": root, "kind": "message"},
            "thread": thread,
        }
    comment_id = _comment(cfg, board, root, comment)   # 1) сразу видно в диалоге
    # W38 K6: «замри» — в «На проверке»/«Готово»/«Архиве» автокарточка не создаётся
    # (комментарий в корне остаётся, работу никто не будит).
    policy_mod, policy_ok, policy_why = None, True, "ok"
    try:
        from . import autorun_policy as _policy
        policy_ok, policy_why = _policy.may_autorun(
            cfg, room, root, "clarification",
            detail={"id": root, "status": str(row.get("status") or "")},
            now=int(time.time()))
        policy_mod = _policy
    except Exception:  # noqa: BLE001 - политика не должна ронять сообщение
        policy_ok, policy_why = True, "ok"
    blocked_reason = ""
    pending = False
    pending_due = 0
    if not policy_ok:
        card_id, merged, blocked_reason = "", False, policy_why
    else:
        note = _open_note(cfg, board, root, _tenant(room))  # 2) пакетирование
        if note:                                                 #    открытая — дописываем
            card_id = assert_task_id(str(note["id"]), "task_id")
            _comment(cfg, board, card_id, comment)
            merged = True
        else:                                                    #    иначе — новая карточка
            window = clarify_window_s(room)
            if not urgent and window > 0:
                # 1.18.0 (A5): окно накопления 60–120 с — не будим на каждое сообщение.
                room_id = str(room.get("id") or "")
                data = load_pending(cfg, room_id)
                roots = data.get("roots") if isinstance(data.get("roots"), dict) else {}
                node = roots.get(root) if isinstance(roots.get(root), dict) else {}
                items = [x for x in (node.get("items") or []) if isinstance(x, dict)]
                now_ts = int(time.time())
                items.append({"text": value, "attach": list(attach or []), "at": now_ts,
                              "due_at": now_ts + window})
                roots[root] = {"items": items, "due_at": items[0]["due_at"]}
                save_pending(cfg, room_id, {"roots": roots, "updated_at": now_ts})
                card_id, merged, pending = "", bool(items[1:]), True
                pending_due = items[0]["due_at"]
            else:
                card_id = _create_note(cfg, room, board, root, row, value, attach, lead, urgent)
                merged = False
            if policy_mod is not None and not pending:
                try:
                    policy_mod.record(cfg, room, root, "clarification",
                                      detail={"id": root, "status": str(row.get("status") or ""),
                                              "thread": [{"author_kind": "mikhail", "id": "c%d" % int(comment_id or 0),
                                                          "at": int(time.time()), "text": value}]},
                                      now=int(time.time()))
                except Exception:  # noqa: BLE001
                    pass
    result = {"routed_to": lead, "merged": merged, "task_id": card_id or None,
              "status": str(row.get("status") or ""), "anchor": anchor}
    def _reassess(msg):
        """Переоценка открытых вопросов после сообщения владельца (без моделей)."""
        try:
            try:
                from . import question_gate as gate_mod
            except ImportError:                     # pragma: no cover - плоский импорт
                import question_gate as gate_mod    # type: ignore
            re = gate_mod.reassess(cfg, room, rid,
                                   {"kind": "message",
                                    "message_id": str((msg or {}).get("id") or ""),
                                    "text": value, "at": int((msg or {}).get("at") or time.time()),
                                    "author": "mikhail"})
            for entry in (re or {}).get("closed") or []:
                gate_mod.deliver_answer(cfg, room, rid, str(entry.get("id") or ""), value,
                                        at=(msg or {}).get("at"))
        except Exception:                           # noqa: BLE001 - переоценка вторична
            pass

    if pending:
        result["pending"] = True
        result["due_at"] = pending_due
        message = _last_comment_text(cfg, board, root) or {
            "id": "c0", "at": int(time.time()), "author_kind": "mikhail", "author": "mikhail",
            "author_label": _owner_name(cfg), "text": comment, "task_id": root, "kind": "message"}
        result["message"] = message
        result["thread"] = get_thread(cfg, root, room=room, board=board)
        _reassess(message)
        return result
    if blocked_reason:
        result["policy_blocked"] = blocked_reason
        result["warning"] = ("Карточка руководителю не создана: задача замерла "
                             "(«На проверке»/«Готово»/«Архив»). Верните её в работу.")
        result["message"] = _last_comment_text(cfg, board, root) or {
            "id": "c0", "at": int(time.time()), "author_kind": "mikhail", "author": "mikhail",
            "author_label": _owner_name(cfg), "text": comment, "task_id": root, "kind": "message"}
        result["thread"] = get_thread(cfg, root, room=room, board=board)
        return result
    # W34-C1 (Д77 б): журнал доставки — что и сколько знаков реально ушло.
    try:
        try:
            from . import delivery as delivery_mod
        except ImportError:                      # pragma: no cover - плоский импорт
            import delivery as delivery_mod       # type: ignore
        delivery_mod.record(cfg, root, "c%d" % int(comment_id or 0), card_id=card_id,
                            chars=len(comment), chars_delivered=len(comment),
                            truncated=False, kind="message")
    except Exception:                            # noqa: BLE001 - журнал вторичен
        pass
    if result["status"] == "done":                            # 3) готово → на доработку
        result["revision"] = _revise(cfg, room, board, root, value)
    elif _failed(row):                                       #    упало → повтор
        result["retry"] = _retry(cfg, board, root)
    thread = get_thread(cfg, root, room=room, board=board)
    message = _last_comment_text(cfg, board, root) or {
        "id": "c0", "at": int(time.time()), "author_kind": "mikhail", "author": "mikhail",
        "author_label": _owner_name(cfg), "text": comment, "task_id": root, "kind": "message"}
    if anchor and isinstance(message, dict):
        message["anchor"] = anchor          # K4: метка видна и в ответе, и в ленте
    result["message"], result["thread"] = message, thread
    # W38-P2 (K3, Д119): сообщение владельца — событие для переоценки открытых
    # вопросов (авто-закрытие/подсказка «похоже, ответ уже дан»). Без моделей.
    _reassess(message)
    _sync_vault(cfg, room, root)
    return result


def post_ack(cfg, room, rid, question: dict, text: str) -> dict:
    """«Учёл» без запуска руководителя (W29-Q9, п.3).

    Короткое подтверждение («спасибо», «понял», «принято») не меняет план: ответ
    уже лежит в реестре и комментарием на корне, а здесь — ОДНА запись в ленте,
    чтобы человек видел, что услышан. Карточка «Уточнение» не создаётся, сессия
    руководителя не поднимается.
    """
    root = assert_task_id(rid, "rid")
    room = _room(cfg, room)
    if not room:
        raise EngineWriteError("not_found", "Комната запроса не найдена.",
                               detail={"reason": "room_not_found"}, http_status=404)
    board = _board_of(room)
    qid = str((question or {}).get("id") or "").strip()
    body = ACK_MARK + (" Учёл ответ на вопрос %s — работа не меняется." % qid if qid
                       else " Учёл — работа не меняется.")
    answer = " ".join(str(text or "").split())[:200]
    if answer:
        body += " «%s»" % answer
    _comment(cfg, board, root, body)
    return {"task_id": root, "text": body}


def build_answer_body(cfg, room: dict, root: str, row: dict, question: dict, text: str,
                      lead: str, need_explanation: bool = False) -> str:
    """Тело карточки «Уточнение» для ОТВЕТА НА ВОПРОС (W14-D §1–§3).

    Отличие от обычного уточнения: руководитель обязан ответить короткой реакцией
    в ветке (её видит Михаил у вопроса) и учесть ответ в работе; встречный вопрос
    ответом не считается.
    """
    qid = str((question or {}).get("id") or "").strip() or "q_0"
    qtext = _short((question or {}).get("text") or "", 200)
    title = str(row.get("title") or "")
    status = _STATUS_RU.get(str(row.get("status") or ""), str(row.get("status") or ""))
    marker, caption = (("<<<ПРОСЬБА ПОЯСНИТЬ>>>", "МИХАИЛ ПРОСИТ ПОЯСНЕНИЕ (это НЕ ответ)")
                       if need_explanation else
                       ("<<<ОТВЕТ>>>", "ОТВЕТ МИХАИЛА НА ВОПРОС (отвечено именно на этот вопрос)"))
    lines = [
        "СООБЩЕНИЕ ВЛАДЕЛЬЦА (дословно, передано приложением «Комната команды»):",
        caption + ":",
        "Вопрос: %s «%s»" % (qid, qtext),
        marker, text, "<<<КОНЕЦ>>>", "",
        "Запрос: %s «%s» (сейчас %s)." % (root, _short(title, 120), status or "неизвестно"),
        "",
        "Ты — руководитель комнаты «%s» (%s). Ответ пришёл ТЕБЕ; остальные участники "
        "его не получали." % (str(room.get("title") or room.get("id") or "комната"), lead),
    ]
    if need_explanation:
        lines += [
            "Что сделать (по шагам):",
            "а) Вопрос %s ОСТАЁТСЯ ОТКРЫТЫМ: Михаил просит пояснить, а не ответил. Не считай "
            "его решённым и не выбирай за него." % qid,
            "б) Ответь ПОЯСНЕНИЕМ в ветке простым русским языком, 2–4 предложения, без жаргона: "
            "kanban_comment(task_id=\"%s\", body=\"[Руководитель · пояснение по вопросу %s] …\") — "
            "что это такое, зачем нужно и какие есть варианты выбора." % (root, qid),
            "в) После пояснения снова жди решения владельца; остальную работу не останавливай.",
            "г) Заверши свою карточку: kanban_complete(summary=<что пояснил и по-русски>, "
            "metadata={\"explained\":[\"%s\"]})." % qid,
        ]
    else:
        lines += [
            "Что сделать (по шагам):",
            "а) Перечитай корень и все карточки запроса: kanban_show(task_id=\"%s\") — статусы, "
            "тела, комментарии." % root,
            "б) СРАЗУ ответь короткой РЕАКЦИЕЙ на корне — её Михаил видит у вопроса "
            "(один из трёх вариантов):",
            "   • принял, ничего не меняем: kanban_comment(task_id=\"%s\", "
            "body=\"%s %s] Принято: <что именно>; ничего менять не нужно\")"
            % (root, answers.REACTION_MARK, qid),
            "   • принял, работа пересматривается: kanban_comment(task_id=\"%s\", "
            "body=\"%s %s] Работа пересмотрена: карточки t_… — <что переделать>\")"
            % (root, answers.REACTION_MARK, qid),
            "   • принял и уже учёл: «%s %s] Принято: <что>; учтено в карточках t_…»"
            % (answers.REACTION_MARK, qid),
            "в) Учти ответ в работе: комментарии на карточки участников, при необходимости — "
            "новые карточки (kanban_create) и доработка уже сделанного. Если ответ меняет "
            "готовое — поставь доработку сразу, это должно быть видно в карточках.",
            "г) СНАЧАЛА сверься с ответом, потом создавай шаги: шаг, противоречащий ответу "
            "(по этому вопросу), создавать нельзя; при ответе «нет/не нужно» связанные шаги "
            "снимаются приложением автоматически.",
            "д) В своде укажи блок «Учтено из ответов»: вопрос → что сделано.",
            "е) Заверши СВОЮ карточку с ЯВНЫМ исходом реакции — по нему приложение "
            "показывает «ответ отправлен → руководитель прочитал → учтено» "
            "(не угадывает по словам):",
            "   kanban_complete(summary=<короткий свод по-русски>, metadata={\"reaction\": "
            "{\"question_id\":\"%s\", \"outcome\":\"read|applied|no_change\", "
            "\"cards\":[\"t_…\"], \"changes\":<сколько карточек изменено>}, "
            "\"acknowledged\":[\"…\"]})." % qid,
            "   outcome: read — прочитал; applied — учтено, карточки изменены; "
            "no_change — учтено, менять ничего не нужно.",
        ]
    if bool(room.get("project_mode")):
        lines += [
            "ж) Проектный режим: если ответ меняет карту проекта, приложи блок plan_patch "
            "(add/change/drop) и кратко объясни причину; у нового направления укажи "
            "\"from_question\":\"%s\"." % qid,
        ]
    lines += [
        "",
        "Твой комментарий-реакция и свод попадут в диалог запроса автоматически. Работать "
        "можно только инструментами канбана (%s) и своими обычными навыками Hermes."
        % ", ".join(LEAD_TOOLS),
    ]
    return "\n".join(lines)


def post_answer_note(cfg, room, rid, question: dict, text: str,
                     need_explanation: bool = False) -> dict:
    """Передать ответ руководителю карточкой «Уточнение» с контрактом реакции.

    Комментарий в ветке пишет вызывающий (``engine_write.act("answer")`` — он же
    разблокирует карточки); здесь только рабочая карточка руководителю: одна на
    запрос, повторный ответ дописывается комментарием (``merged``).
    """
    root = assert_task_id(rid, "rid")
    room = _room(cfg, room)
    if not room:
        raise EngineWriteError("not_found", "Комната запроса не найдена.",
                              detail={"reason": "room_not_found"}, http_status=404)
    board = _board_of(room)
    row = card_row(cfg, board, root)
    if not row:
        raise EngineWriteError("not_found", "Запрос не найден на доске комнаты.",
                              detail={"reason": "no_card", "rid": root}, http_status=404)
    lead = _lead(room, row)
    # W21-Q1 (B-44): «Пояснить» без текста — стандартная просьба (одна на всю систему).
    if need_explanation and not str(text or "").strip():
        text = answers.DEFAULT_EXPLAIN_TEXT
    value = _validate_text(text)
    qid = str((question or {}).get("id") or "").strip() or "q_0"
    mark = (answers.explanation_comment(qid, (question or {}).get("text") or "", value)
            if need_explanation else answers.answer_comment(qid, (question or {}).get("text") or "", value))
    if _paused_now(cfg, room, root):
        return {"routed_to": lead, "merged": False, "task_id": None, "paused": True,
                "message": "Задача на паузе — ответ сохранён, карточка руководителю не создана."}
    note = _open_note(cfg, board, root, _tenant(room))
    if note:
        card_id = assert_task_id(str(note["id"]), "task_id")
        _comment(cfg, board, card_id, mark)
        merged = True
    else:
        body = build_answer_body(cfg, room, root, row, question or {}, value, lead, need_explanation)
        card_id = _create_note(cfg, room, board, root, row, value, None, lead, False,
                               body=body, key_seed=qid)
        merged = False
    return {"task_id": card_id, "merged": merged, "routed_to": lead, "question_id": qid}


def build_decision_body(cfg, room: dict, root: str, row: dict, decision: dict, outcome: str,
                        text: str, lead: str) -> str:
    """Тело карточки «Уточнение» для решения, которое ждало слова Михаила (W19-D2, B-20).

    Руководитель получает ровно то, что нужно: какое решение, что с ним сделал
    Михаил и как отметить исход. Исход — ``metadata.reaction.outcome`` (B-21), а не
    догадка по словам ответа.
    """
    did = str(decision.get("id") or "d_0")
    what = {"accept": "принял это решение", "reject": "отклонил это решение",
            "discuss": "просит обсудить это решение"}.get(str(outcome), "ответил по решению")
    title = str(row.get("title") or "")
    status = _STATUS_RU.get(str(row.get("status") or ""), str(row.get("status") or ""))
    lines = [
        "СООБЩЕНИЕ МИХАИЛА (передано приложением «Комната команды»):",
        "ЕГО РЕШЕНИЕ ПО ВАШЕМУ ПРЕДЛОЖЕНИЮ:",
        "Решение: %s «%s»" % (did, _short(decision.get("text") or "", 200)),
    ]
    if decision.get("why"):
        lines.append("Почему предлагалось: %s" % _short(decision.get("why") or "", 300))
    lines += ["Что сделал Михаил: %s." % what]
    if text:
        lines += ["<<<ОТВЕТ>>>", text, "<<<КОНЕЦ>>>"]
    lines += [
        "",
        "Запрос: %s «%s» (сейчас %s)." % (root, _short(title, 120), status or "неизвестно"),
        "",
        "Ты — руководитель комнаты «%s» (%s). Это решение касается ТОЛЬКО этого "
        "запроса; остальные участники сообщение не получали."
        % (str(room.get("title") or room.get("id") or "комната"), lead),
        "Что сделать (по шагам):",
        "а) Учти решение в работе: перечитай корень и карточки запроса "
        "(kanban_show(task_id=\"%s\")) и при необходимости поставь доработку." % root,
    ]
    if str(outcome) == "discuss":
        lines += [
            "б) Михаил просит ОБСУДИТЬ: ответь в ветке простым русским языком, 2–4 "
            "предложения — что предлагаешь и почему; само решение остаётся за ним.",
            "в) Ответ: kanban_comment(task_id=\"%s\", body=\"%s %s] …\") — коротко, по делу."
            % (root, answers.DECISION_REACTION_MARK, did),
        ]
    else:
        lines += [
            "б) Ответь короткой РЕАКЦИЕЙ на решение в ветке — её Михаил видит у решения: "
            "kanban_comment(task_id=\"%s\", body=\"%s %s] Учтено: изменено 2 карточки — "
            "t_…, t_…\") или «… Учтено: менять ничего не нужно»."
            % (root, answers.DECISION_REACTION_MARK, did),
        ]
    lines += [
        "в) Заверши СВОЮ карточку с явным исходом (по нему приложение показывает "
        "статус — «ответ отправлен → руководитель прочитал → учтено»):",
        "   kanban_complete(summary=<что сделал, по-русски>, metadata={\"reaction\": "
        "{\"decision_id\": \"%s\", \"outcome\": \"read|applied|no_change\", "
        "\"cards\": [\"t_…\"], \"changes\": <сколько карточек изменено>}})." % did,
        "   outcome: read — прочитал; applied — учтено, карточки изменены; "
        "no_change — учтено, менять ничего не нужно.",
        "",
        "Работать можно только инструментами канбана (%s) и своими обычными навыками Hermes."
        % ", ".join(LEAD_TOOLS),
    ]
    return "\n".join(lines)


def post_decision_note(cfg, room, rid, decision: dict, outcome: str, text: str = "",
                       quiet_merge: bool = False) -> dict:
    """Передать решение руководителю карточкой «Уточнение» (W19-D2, B-20).

    Одна карточка на запрос: если незавершённая карточка «Уточнение» уже есть,
    сообщение дописывается в неё комментарием (``merged``), как у ответов на вопросы.

    W32-A1 §3 (Д50): при ``quiet_merge`` в открытую карточку НЕ дописывается метка
    решения. Причина: «Принять» уже записано в корень задачи, а вторая копия в
    «Уточнение» давала 15 записей на 8 решений. Тело карточки и так перечисляет
    решения, а корень — единственная запись на каждое «Принять».
    """
    root = assert_task_id(rid, "rid")
    room = _room(cfg, room)
    if not room:
        raise EngineWriteError("not_found", "Комната запроса не найдена.",
                               detail={"reason": "room_not_found"}, http_status=404)
    board = _board_of(room)
    row = card_row(cfg, board, root)
    if not row:
        raise EngineWriteError("not_found", "Запрос не найден на доске комнаты.",
                               detail={"reason": "no_card", "rid": root}, http_status=404)
    lead = _lead(room, row)
    did = str((decision or {}).get("id") or "").strip() or "d_0"
    mark = answers.decision_comment(outcome, did, (decision or {}).get("text") or "", text)
    if _paused_now(cfg, room, root):
        return {"task_id": None, "merged": False, "routed_to": lead, "decision_id": did,
                "paused": True, "message": "Задача на паузе — решение сохранено, карточка не создана."}
    note = _open_note(cfg, board, root, _tenant(room))
    if note:
        card_id = assert_task_id(str(note["id"]), "task_id")
        if quiet_merge:
            # Д50: запись о «Принять» уже в корне — вторая копия в «Уточнении» не нужна
            return {"task_id": card_id, "merged": True, "routed_to": lead,
                    "decision_id": did, "skipped": "note_open"}
        _comment(cfg, board, card_id, mark)
        merged = True
    else:
        body = build_decision_body(cfg, room, root, row, decision or {}, outcome, text, lead)
        card_id = _create_note(cfg, room, board, root, row, text or mark, None, lead, False,
                               body=body, key_seed=did)
        merged = False
    return {"task_id": card_id, "merged": merged, "routed_to": lead, "decision_id": did}


def build_answers_digest_body(cfg, room: dict, root: str, row: dict, items: list,
                              lead: str) -> str:
    """Тело карточки «Уточнение» для НАКОПЛЕННЫХ ответов (W17-B §3, аудит B6).

    Пять ответов Михаила висели без реакции руководителя 6+ часов: они пришли до
    контракта 1.0.2. Автоматически такие ответы не отправляются (это запускает
    настоящего агента) — только по кнопке. Здесь руководитель получает ОДНУ карточку
    со всеми ответами и требованием отреагировать на каждый.
    """
    title = str(row.get("title") or "")
    status = _STATUS_RU.get(str(row.get("status") or ""), str(row.get("status") or ""))
    rows = [item for item in items or [] if isinstance(item, dict)]
    lines = [
        "СООБЩЕНИЕ МИХАИЛА (передано приложением «Комната команды» по его кнопке):",
        "НАКОПЛЕННЫЕ ОТВЕТЫ БЕЗ ВАШЕЙ РЕАКЦИИ — %d:" % len(rows),
        "<<<ОТВЕТЫ>>>",
    ]
    for number, item in enumerate(rows, start=1):
        lines.append("%d) вопрос %s «%s»" % (number, str(item.get("question_id") or "q_0"),
                                            _short(item.get("question_text") or "", 200)))
        lines.append("   ответ: %s" % str(item.get("answer") or "")[:1200])
    lines += [
        "<<<КОНЕЦ>>>", "",
        "Запрос: %s «%s» (сейчас %s)." % (root, _short(title, 120), status or "неизвестно"),
        "",
        "Ты — руководитель комнаты «%s» (%s). Эти ответы уже ЕСТЬ в работе — Михаил их "
        "дал, но реакции он не видел." % (str(room.get("title") or room.get("id") or "комната"), lead),
        "", "Что сделать (по шагам):",
        "а) Перечитай корень и карточки запроса: kanban_show(task_id=\"%s\")." % root,
        "б) На КАЖДЫЙ пункт выше ответь короткой реакцией на корне — её Михаил видит "
        "у вопроса: kanban_comment(task_id=\"%s\", body=\"%s q_x] Принято: …\") — "
        "«Ничего менять не нужно» или «Работа пересмотрена: карточки t_…»."
        % (root, answers.REACTION_MARK),
        "в) Если ответ меняет уже сделанное — поставь доработку сразу; если отменяет шаг — "
        "шаг должен быть снят (приложение снимает его само при ответе «нет»).",
        "г) В своде добавь блок «Учтено из ответов»: вопрос → что сделано.",
        "д) Заверши свою карточку: kanban_complete(summary=<короткий свод по-русски>, "
        "metadata={\"acknowledged\":[\"q_…\"]}).",
        "",
        "Работать можно только инструментами канбана (%s) и своими обычными навыками Hermes."
        % ", ".join(LEAD_TOOLS),
    ]
    return "\n".join(lines)


def post_answers_digest(cfg, room, rid, items) -> dict:
    """Одна карточка руководителю со всеми накопленными ответами (W17-B §3).

    Вызывается ТОЛЬКО действием ``answers_resend`` по клику пользователя: любая
    автопересылка запускает настоящего агента-руководителя. Комментарий в ветке
    (``[Михаил · накопленные ответы] …``) пишется здесь же, карточка «Уточнение» —
    одна на запрос: открытая дописывается, иначе создаётся новая.
    """
    root = assert_task_id(rid, "rid")
    room = _room(cfg, room)
    if not room:
        raise EngineWriteError("not_found", "Комната запроса не найдена.",
                              detail={"reason": "room_not_found"}, http_status=404)
    rows = [item for item in items or [] if isinstance(item, dict) and item.get("question_id")]
    if not rows:
        raise EngineWriteError("bad_request", "Нечего отправлять: руководитель уже учёл все ответы.",
                              detail={"reason": "nothing_to_resend"}, http_status=409)
    board = _board_of(room)
    row = card_row(cfg, board, root)
    if not row:
        raise EngineWriteError("not_found", "Запрос не найден на доске комнаты.",
                              detail={"reason": "no_card", "rid": root}, http_status=404)
    lead = _lead(room, row)
    text = answers.digest_comment(rows)
    _comment(cfg, board, root, text)
    if _paused_now(cfg, room, root):
        return {"task_id": None, "merged": False, "routed_to": lead, "text": text,
                "count": len(rows), "paused": True, "at": int(time.time()),
                "message": "Задача на паузе — ответы сохранены, карточка не создана."}
    note = _open_note(cfg, board, root, _tenant(room))
    if note:
        card_id = assert_task_id(str(note["id"]), "task_id")
        _comment(cfg, board, card_id, text)
        merged = True
    else:
        body = build_answers_digest_body(cfg, room, root, row, rows, lead)
        card_id = _create_note(cfg, room, board, root, row, text, None, lead, False,
                               body=body, key_seed="digest-" + str(len(rows)))
        merged = False
    return {"task_id": card_id, "merged": merged, "routed_to": lead, "text": text,
            "count": len(rows), "at": int(time.time())}


def remind_lead(cfg, room, rid, question: dict, ago_min: int = 0) -> dict:
    """«Напомнить руководителю»: короткий сигнал в ветке, что ждём реакцию на ответ.

    Ответ уже записан, реакции нет — Михаил напоминает. Комментарий идёт и на
    корень, и в открытую карточку «Уточнение» (если она есть), чтобы руководитель
    увидел его при следующем проходе.
    """
    root = assert_task_id(rid, "rid")
    room = _room(cfg, room)
    if not room:
        raise EngineWriteError("not_found", "Комната запроса не найдена.",
                              detail={"reason": "room_not_found"}, http_status=404)
    board = _board_of(room)
    row = card_row(cfg, board, root)
    if not row:
        raise EngineWriteError("not_found", "Запрос не найден на доске комнаты.",
                              detail={"reason": "no_card", "rid": root}, http_status=404)
    lead = _lead(room, row)
    qid = str((question or {}).get("id") or "").strip() or "q_0"
    text = answers.remind_text(qid, (question or {}).get("text") or "", int(ago_min or 0))
    _comment(cfg, board, root, text)
    note = _open_note(cfg, board, root, _tenant(room))
    if note:
        _comment(cfg, board, assert_task_id(str(note["id"]), "task_id"), text)
    return {"task_id": root, "routed_to": lead, "text": text, "question_id": qid}


def _sync_vault(cfg, room: dict, root: str) -> None:
    """Зеркало Obsidian (модуль соседа может быть не готов — молча пропускаем)."""
    try:
        from . import vault_mirror as mirror
    except ImportError:
        return
    try:
        sync = getattr(mirror, "sync_request", None)
        if callable(sync):
            sync(cfg, str(room.get("id") or ""), root)
    except Exception:  # noqa: BLE001 - заметка вторична, сообщение уже записано
        pass


def build_svod_feedback_body(cfg, room: dict, root: str, row: dict, items: list,
                             version: int = 0, lead: str = "",
                             intent: str = "feedback", attachments=None) -> str:
    """Тело карточки «Уточнение» для замечаний к своду (волна 33, K3).

    Руководитель получает ровно то, что нужно: замечания человека с якорями
    (блок / абзац / решение / файл), версию свода и понятный список шагов.
    Ни решений, ни вопросов карточка не создаёт — она только передаёт слова.
    """
    title = str(row.get("title") or "")
    status = _STATUS_RU.get(str(row.get("status") or ""), str(row.get("status") or ""))
    rows = [item for item in items or [] if isinstance(item, dict)]
    picture = str(intent or "feedback") == "build_picture"
    head = ("ПРОСЬБА СОБРАТЬ КАРТИНУ СВОДА" if picture
            else "ЗАМЕЧАНИЯ ЧЕЛОВЕКА К СВОДУ")
    lines = [
        "СООБЩЕНИЕ ЧЕЛОВЕКА (передано приложением «Комната команды» из обсуждения свода):",
        "%s — версия свода %d, замечаний: %d:" % (head, max(0, int(version or 0)), len(rows)),
        "<<<ЗАМЕЧАНИЯ>>>",
    ]
    for number, item in enumerate(rows, start=1):
        anchor = item.get("anchor") if isinstance(item.get("anchor"), dict) else {}
        where = ""
        if anchor:
            kind_ru = {"block": "блок", "paragraph": "абзац", "decision": "решение",
                       "file": "файл"}.get(str(anchor.get("kind") or ""), "место свода")
            where = "%s «%s»" % (kind_ru, anchor.get("title") or anchor.get("id") or "")
        lines.append("%d)%s" % (number, (" " + where) if where else ""))
        # W34-C1 (Д80): не режем молча на 4000 знаках — длинное делим на части
        # с явной пометкой «часть i из n»; текст человека доходит целиком.
        parts = _split_text(item.get("text") or "")
        for part_no, part in enumerate(parts, start=1):
            mark = ("   (часть %d из %d)" % (part_no, len(parts))) if len(parts) > 1 else ""
            lines.append("   %s%s" % (part, mark))
    files = [str(path) for path in (attachments or []) if str(path or "").strip()]
    if files:
        lines.append("вложения человека: " + ", ".join(files[:10]))
    lines += [
        "<<<КОНЕЦ>>>", "",
        "Задача: %s «%s» (сейчас %s)." % (root, _short(title, 120), status or "неизвестно"),
        "",
        "Ты — руководитель комнаты «%s» (%s). Замечания относятся ТОЛЬКО к этому своду."
        % (str(room.get("title") or room.get("id") or "комната"), lead),
        "", "Что сделать (по шагам):",
        "а) Перечитай корень и карточки задачи: kanban_show(task_id=\"%s\")." % root,
        "б) Учти КАЖДОЕ замечание по его якорю. Если замечание ШИРЕ исходной задачи — "
        "допиши ТЗ новой версией и скажи об этом явно («добавлено по вашему замечанию…»).",
        "в) Выпусти НОВУЮ версию свода от той же точки (не переписывай старую): "
        "схема блоков, краткое «что получилось», действующие решения, 1–3 главных файла.",
        "г) Итоговые файлы держи ЧИСТЫМИ: без хода обсуждения, отвергнутых вариантов и "
        "«агент предложил»; история — отдельным журналом.",
        "д) Ответь короткой реакцией в ветке: kanban_comment(task_id=\"%s\", "
        "body=\"[Руководитель · свод] Учтено в версии N: …\")." % root,
        "е) Заверши карточку с явным исходом: kanban_complete(summary=<что изменено, "
        "по-русски>, metadata={\"svod_feedback\": {\"ids\": [%s], \"version\": %d}})."
        % (", ".join('"%s"' % str(item.get("id") or "") for item in rows) or '"sf_0"',
           max(0, int(version or 0))),
        "",
        "Ничего молча: что сделано иначе, чем просили, или пропущено — назови вслух.",
        "Работать можно только инструментами канбана (%s) и своими обычными навыками Hermes."
        % ", ".join(LEAD_TOOLS),
    ]
    return "\n".join(lines)


def post_svod_feedback(cfg, room, rid, items, version: int = 0,
                       intent: str = "feedback", attachments=None) -> dict:
    """ОДНО сообщение руководителю по замечаниям к своду (волна 33, K3).

    Комментарий в ленте задачи пишется всегда (человек видит свои слова там же),
    карточка «Уточнение» — одна на задачу: открытая дописывается комментарием
    (``merged``), иначе создаётся новая. Серия замечаний внутри 60 с приходит
    человеку как одно сообщение — это решает ``server/svod_feedback.py``.
    """
    root = assert_task_id(rid, "rid")
    room = _room(cfg, room)
    if not room:
        raise EngineWriteError("not_found", "Комната запроса не найдена.",
                               detail={"reason": "room_not_found"}, http_status=404)
    board = _board_of(room)
    row = card_row(cfg, board, root)
    if not row:
        raise EngineWriteError("not_found", "Запрос не найден на доске комнаты.",
                               detail={"reason": "no_card", "rid": root}, http_status=404)
    rows = [item for item in items or [] if isinstance(item, dict) and str(item.get("text") or "").strip()]
    if not rows:
        raise EngineWriteError("bad_request", "Пустое замечание отправлять некуда.",
                               detail={"reason": "empty_text"}, http_status=400)
    lead = _lead(room, row)
    head = ("[сборка картины свода v%d]" % max(0, int(version or 0))
            if str(intent) == "build_picture" else
            "[обсуждение свода v%d]" % max(0, int(version or 0)))
    lines = [head]
    for number, item in enumerate(rows, start=1):
        parts = _split_text(item.get("text") or "", limit=1200)
        where = ("%s: " % _svod_anchor_ru(item.get("anchor"))) if item.get("anchor") else ""
        for part_no, part in enumerate(parts, start=1):
            mark = (" (часть %d из %d)" % (part_no, len(parts))) if len(parts) > 1 else ""
            lines.append("%d) %s%s%s" % (number, where if part_no == 1 else "", part, mark))
    text = "\n".join(lines)
    comment_id = _comment(cfg, board, root, text)
    try:                                         # W34-C1 (Д77 б): журнал доставки
        try:
            from . import delivery as delivery_mod
        except ImportError:                      # pragma: no cover - плоский импорт
            import delivery as delivery_mod       # type: ignore
        delivery_mod.record(cfg, root, "c%d" % int(comment_id or 0),
                            chars=len(text), chars_delivered=len(text),
                            truncated=False, kind="svod_feedback", version=int(version or 0))
    except Exception:                            # noqa: BLE001 - журнал вторичен
        pass
    if _paused_now(cfg, room, root):
        return {"task_id": None, "merged": False, "routed_to": lead, "text": text,
                "paused": True, "at": int(time.time()),
                "message": "Задача на паузе — замечание сохранено, карточка не создана."}
    note = _open_note(cfg, board, root, _tenant(room))
    if note:
        card_id = assert_task_id(str(note["id"]), "task_id")
        _comment(cfg, board, card_id, text)
        merged = True
    else:
        body = build_svod_feedback_body(cfg, room, root, row, rows, version=version,
                                        lead=lead, intent=intent, attachments=attachments)
        card_id = _create_note(cfg, room, board, root, row, text, None, lead, False,
                               body=body, key_seed="svod-%d" % max(0, int(version or 0)))
        merged = False
    return {"task_id": card_id, "merged": merged, "routed_to": lead, "text": text,
            "count": len(rows), "version": max(0, int(version or 0)),
            "at": int(time.time())}


def _svod_anchor_ru(anchor) -> str:
    """«к блоку «Витрина»» — короткая подпись якоря для ленты задачи."""
    if not isinstance(anchor, dict):
        return ""
    kind_ru = {"block": "к блоку", "paragraph": "к абзацу", "decision": "к решению",
               "file": "к файлу"}.get(str(anchor.get("kind") or ""), "к месту свода")
    title = str(anchor.get("title") or anchor.get("id") or "").strip()
    return "%s «%s»" % (kind_ru, title) if title else kind_ru


__all__ = ["NOTE_MARK", "ACK_MARK", "LEAD_MARK", "NOTE_TITLE", "NOTE_TITLE_PREFIX",
           "NOTE_TITLE_ANON", "note_title", "URGENT_LINE", "LEAD_TOOLS", "ROLE_RU",
           "ANCHOR_KINDS", "ANCHOR_KIND_RU", "ANCHOR_PREFIX", "normalize_anchor",
           "anchor_comment", "get_thread", "post_message", "post_ack", "build_note_body",
           "build_note_instruction",
           "note_contract_path", "ensure_note_contract_file", "author_label", "role_label",
           "card_row", "NOTE_KEY_PREFIX",
           # W14-D: ответ на вопрос — своя метка, свой бриф, своя карточка руководителю
           # W17-B §3: накопленные ответы — одна карточка по кнопке
           # W33-S3 (K3): обсуждение внутри свода — одно сообщение с якорями
           "build_answer_body", "post_answer_note", "remind_lead",
           "build_answers_digest_body", "post_answers_digest",
           "build_svod_feedback_body", "post_svod_feedback",
           "clarify_window_s", "flush_pending", "load_pending", "save_pending"]
