"""Нормализация полей ответа (шаги, вопросы, решения, артефакты, замечания) и markdown-фолбэк.

Часть `server/normalize.py`; зависит только от `normalize_base`.
"""
from __future__ import annotations

import difflib
import json
import re
from typing import Any

try:  # пакетный и «плоский» импорт (python server/app.py)
    from .normalize_base import (STATES, _dedupe_ids, _items, _text, artifact_kind, parse_due,
                                 stable_id)
except ImportError:  # pragma: no cover
    from normalize_base import (STATES, _dedupe_ids, _items, _text, artifact_kind,  # type: ignore
                                parse_due, stable_id)

# ---------------------------------------------------------------- поля ответа


def _next_steps(raw: Any) -> list[dict]:
    out: list[dict] = []
    for item in _items(raw):
        owner: Any = None
        due: Any = None
        from_question = None
        state = "open"
        extra: dict = {}
        if isinstance(item, dict):
            text = _text(item.get("text") or item.get("step") or item.get("title") or item.get("what"))
            owner = item.get("owner") or item.get("assignee") or item.get("who")
            due = item.get("due") if item.get("due") is not None else item.get("deadline")
            # W14-D §4: ЗАЧЕМ шаг нужен — из какого вопроса/ответа он возник
            from_question = _text(item.get("from_question") or item.get("question_id")) or None
            raw_state = _text(item.get("state")).lower()
            if raw_state in STATES:
                state = raw_state
            # 1.16.0: три строки согласования и последствия шага — сохраняем.
            for key in ("why", "context", "reason", "consequence", "effect", "if_yes", "if_no",
                        "creates", "creates_cards", "starts", "stops", "cards"):
                value = _text(item.get(key))
                if value:
                    extra[key] = value
        elif isinstance(item, str):
            text = _text(item)
        else:
            continue
        if not text:
            continue
        out.append({"text": text, "owner": _text(owner) or None,
                    "due": parse_due(due), "state": state, "from_question": from_question,
                    **extra})
    ids = _dedupe_ids("ns", [s["text"] for s in out])
    return [{"id": i, **s} for i, s in zip(ids, out)]


def _open_questions(raw: Any) -> list[dict]:
    out: list[dict] = []
    for item in _items(raw):
        # W30-A §1: поля вопроса есть у КАЖДОЙ формы (строка/словарь) — иначе
        # нормализация перестаёт быть идемпотентной (второй проход добавил бы их).
        extra: dict = {"why": None, "context": None, "blocking": False, "options": [],
                       "explanation": None, "topic_key": None,
                       "recommendation": None, "from": None, "asked_at": None,
                       "card_id": None}
        if isinstance(item, dict):
            text = _text(item.get("text") or item.get("question") or item.get("q"))
            target = _text(item.get("for") or item.get("for_") or item.get("to")
                           or item.get("addressee") or item.get("assignee")) or "mikhail"
            answered = bool(item.get("answered"))
            # W30-A §1: вопрос человеку — с «зачем», «откуда взялось», вариантами
            # и пометкой «блокирует». Поля необязательные: старый формат работает
            # как раньше (why/context отсутствуют, plain_ok считает сервер).
            asked_at = item.get("asked_at") if item.get("asked_at") is not None else item.get("at")
            if isinstance(asked_at, bool) or not isinstance(asked_at, (int, float)):
                asked_at = None
            extra = {"why": _text(item.get("why") or item.get("reason")) or None,
                     "context": _text(item.get("context") or item.get("background")
                                      or item.get("origin")) or None,
                     "blocking": bool(item.get("blocking")),
                     "options": _question_options(item.get("options")),
                     "explanation": _text(item.get("explanation")) or None,
                     "topic_key": _text(item.get("topic_key")) or None,
                     # W38-P2 (K3): рекомендация и происхождение вопроса
                     "recommendation": _text(item.get("recommendation")
                                             or item.get("recommended")) or None,
                     "from": _text(item.get("from") or item.get("asked_by")
                                   or item.get("agent")) or None,
                     "asked_at": int(asked_at) if asked_at is not None else None,
                     "card_id": _text(item.get("card_id") or item.get("task_id")) or None}
        elif isinstance(item, str):
            text, target, answered = _text(item), "mikhail", False
        else:
            continue
        if not text:
            continue
        out.append({"text": text, "for": target, "answered": answered, **extra})
    ids = _dedupe_ids("q", [q["text"] for q in out])
    return [{"id": i, **q} for i, q in zip(ids, out)]


def _question_options(raw: Any) -> list[dict]:
    """Варианты ответа вопроса: ``[{id, label, consequence, recommended}]`` (контракт §1)."""
    out: list[dict] = []
    for index, item in enumerate(_items(raw)):
        if isinstance(item, str):
            label, consequence, recommended = _text(item), "", False
        elif isinstance(item, dict):
            label = _text(item.get("label") or item.get("text") or item.get("title"))
            consequence = _text(item.get("consequence") or item.get("effect"))
            recommended = bool(item.get("recommended") or item.get("is_recommended")
                               or item.get("recommendation") is True
                               or str(item.get("recommended") or "").lower() in ("true", "1", "yes"))
        else:
            continue
        if not label:
            continue
        ident = _text(item.get("id")) if isinstance(item, dict) else ""
        out.append({"id": ident or "o%d" % (index + 1), "label": label,
                    "consequence": consequence, "recommended": bool(recommended)})
    return out[:4]


# ---------------------------------------------------------------- тема решения (W32-A1, Д57)
#
# Дефект 57: решение определялось ТЕКСТОМ. Руководитель сдавал свод строками
# «Telegram первым… (q_f57d9472) — принято», нормализатор считал такую строку новой
# («номер по тексту», статус «предложено») — и 8 принятых решений возвращались
# «предложенными» после каждого обновления свода. Здесь одна дверь: тема и номер
# вопроса. Словарь и правила общие для приёма (`ingest_merge`), чтения
# (`read_view`), вкладки «От вас нужно» (`answers.backlog_overlay`) и очистки
# (`tools/cleanup_decision_echoes.py`).

#: Служебное слово → статус решения (RU + EN, что встречается в сводах агентов).
DECISION_WORD_STATUS = {
    "принято": "accepted", "принят": "accepted", "принята": "accepted",
    "закрыто": "accepted", "закрыт": "accepted", "закрыта": "accepted",
    "утверждено": "accepted", "утверждён": "accepted", "утверждена": "accepted",
    "accepted": "accepted", "approved": "accepted", "closed": "accepted",
    "снято": "dismissed", "снят": "dismissed", "снята": "dismissed",
    "dismissed": "dismissed",
    "отклонено": "rejected", "отклонён": "rejected", "отклонена": "rejected",
    "rejected": "rejected",
}
#: Слова, которые НЕ бывают «предложением» (правило Д57).
DECISION_CLOSED_WORDS = tuple(DECISION_WORD_STATUS)

_DECISION_WORDS_RE = "|".join(sorted(DECISION_WORD_STATUS, key=len, reverse=True))
_TAIL_STATUS_RE = re.compile(r"[\s—–\-–:;,.·]*\b(%s)\b[\s.!…,]*$" % _DECISION_WORDS_RE,
                             re.IGNORECASE)
_PAREN_RE = re.compile(r"\(([^()]{1,120})\)")
_QID_RE = re.compile(r"\b(q_[0-9A-Za-z_\-]{2,})\b")
_PUNCT_RE = re.compile(r"[^\w\s]+", re.UNICODE)
#: сходство тем, при котором это ОДНО решение. 0.8 склеивал «Цена 55»/«Цена 65»
#: (0.944), даты (0.933) и «менять»/«НЕ менять» (0.919) — W32-критик P1-1.
DECISION_SIMILARITY = 0.95

_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*")
_NEGATION_RE = re.compile(r"(?:^|\s)(?:не|нет|без|никогда)(?=\s|$)")


def decision_numbers(value: Any) -> tuple:
    """Значимые числа/даты темы — «55» и «65», «12.03.2026» и «15.03.2026»."""
    text = decision_text(value).replace(",", ".")
    return tuple(sorted(_NUMBER_RE.findall(text)))


def decision_negated(value: Any) -> bool:
    """Есть ли в теме отрицание: «не менять» ≠ «менять»."""
    return bool(_NEGATION_RE.search(decision_topic(value)))


def decision_compatible(first: Any, second: Any) -> bool:
    """Можно ли сравнивать темы: числа/даты и отрицание должны совпасть."""
    return (decision_numbers(first) == decision_numbers(second)
            and decision_negated(first) == decision_negated(second))


def decision_qid(value: Any) -> str:
    """Номер вопроса из текста решения (`q_f57d9472`) или ''."""
    match = _QID_RE.search(_text(value).lower())
    return match.group(1) if match else ""


def _decoration_paren(content: str) -> bool:
    """Скобка — служебная дописка, а не часть темы: «(предложено)», «(владелец…)», «(q_…)».

    P2: «статус/status/решение» снимаются ТОЛЬКО когда вся скобка — статус
    («(статус: принято)»), а не содержательное уточнение («(решение по срокам: до пятницы)»).
    """
    low = content.strip().lower()
    if not low:
        return False
    if _QID_RE.search(low):
        return True
    if low in DECISION_WORD_STATUS:
        return True
    if low.startswith(("владел", "owner")):
        return True
    match = re.match(r"^(статус|status|решение)\b\s*[:=—-]?\s*(.*)$", low)
    if match:
        rest = match.group(2).strip()
        return (not rest or rest in DECISION_WORD_STATUS
                or rest.startswith(("принят", "закрыт", "снят", "отклон", "утвержд", "предложен")))
    return low.startswith(("предложен", "принят", "закрыт", "снят", "отклон", "утвержд", "статус", "status"))


def decision_text(value: Any) -> str:
    """Текст решения без служебных дописок: «— принято», «(предложено)», «(владелец…)», «(q_…)»."""
    text = _text(value)
    if not text:
        return ""
    text = _PAREN_RE.sub(lambda m: "" if _decoration_paren(m.group(1)) else m.group(0), text)
    for _ in range(3):                       # «— закрыто, принято» и подобное
        trimmed = _TAIL_STATUS_RE.sub("", text)
        if trimmed == text:
            break
        text = trimmed
    return re.sub(r"\s{2,}", " ", text).strip(" —–-:;,.")


def decision_status_from_text(value: Any) -> str | None:
    """Статус из служебной дописки («… — принято» → accepted); None — дописки нет."""
    text = _text(value)
    if not text:
        return None
    tail = _TAIL_STATUS_RE.search(text)
    if tail:
        return DECISION_WORD_STATUS.get(tail.group(1).lower())
    for match in _PAREN_RE.finditer(text):
        content = match.group(1).strip().lower()
        if content in DECISION_WORD_STATUS:
            return DECISION_WORD_STATUS[content]
    return None


def decision_topic(value: Any) -> str:
    """Тема решения: текст без дописок, в нижнем регистре, без пунктуации и номеров."""
    text = decision_text(value).lower().replace("ё", "е")
    text = _QID_RE.sub(" ", text)
    text = _PUNCT_RE.sub(" ", text.replace("_", " "))
    return " ".join(text.split())


def decision_similarity(first: Any, second: Any) -> float:
    """Сходство двух решений ПО ТЕМЕ (0…1); пустое — 0."""
    left, right = decision_topic(first), decision_topic(second)
    if not left or not right:
        return 0.0
    return difflib.SequenceMatcher(None, left, right).ratio()


def decision_key(value: Any, q_id: Any = "") -> str:
    """Основа id решения: номер вопроса, а если его нет — тема (НЕ сырой текст)."""
    qid = _text(q_id).lower() or decision_qid(value)
    if qid:
        return "q:" + qid
    return "t:" + decision_topic(value)


def same_decision(first: Any, second: Any, q_id: Any = "") -> bool:
    """Это одно и то же решение? Сначала номер вопроса, затем тема со сходством ≥ 0.8."""
    left_q, right_q = decision_qid(first), decision_qid(second)
    wanted = _text(q_id).lower()
    if wanted and wanted in (left_q, right_q):
        return True
    if left_q and right_q:
        if left_q != right_q:
            return False                     # разные вопросы — разные решения
        return True
    left, right = decision_topic(first), decision_topic(second)
    if not left or not right:
        return False
    if left == right:
        return True
    if not decision_compatible(first, second):
        return False                         # разные числа/даты/отрицание — разные решения
    return difflib.SequenceMatcher(None, left, right).ratio() >= DECISION_SIMILARITY


def _decisions(raw: Any) -> list[dict]:
    """Решения: ТЕМА и номер вопроса вместо текста (W32-A1 §1, дефект 57).

    Правила:

    * служебные дописки («— принято», «(предложено)», «(владелец: …)», «(q_…)»)
      снимаются с текста: они не меняют тему, а несут статус;
    * «принято/закрыто/снято/отклонено» в дописке задают статус — такая строка
      НЕ БЫВАЕТ «предложенной» (дефект 57: «… — принято» возвращалось как новое
      предложение после каждого обновления свода);
    * `q_id` берётся из поля или из скобок текста; id решения считается по номеру
      вопроса, а если его нет — по теме, а не по сырому тексту;
    * запись только с номером (`{"id":"d_3f2a…","status":"accepted"}`, так пишет
      карточка обновления свода) новых решений не создаёт — её разбирает
      `ingest_merge._merge_decisions` как обновление статуса известного решения.
    """
    out: list[dict] = []
    for item in _items(raw):
        id_hint = ""
        q_id = ""
        extra: dict = {}
        if isinstance(item, dict):
            text = _text(item.get("text") or item.get("decision") or item.get("title"))
            why = _text(item.get("why") or item.get("reason") or item.get("rationale")) or None
            # 1.16.0: последствия решения для блока «Согласовать».
            for key in ("consequence", "effect", "if_yes", "if_no", "context"):
                value = _text(item.get(key))
                if value:
                    extra[key] = value
            status = _text(item.get("status")).lower()
            if status in ("accepted", "accept", "approved", "approve", "принято", "утверждено"):
                status = "accepted"
            elif status in ("rejected", "reject", "отклонено"):
                status = "rejected"
            elif status in ("dismissed", "dismiss", "снято", "superseded", "устарело"):
                status = "dismissed" if status in ("dismissed", "dismiss", "снято") else "superseded"
            else:
                status = "proposed"
            q_id = _text(item.get("q_id") or item.get("question_id")).lower()
            hint = _text(item.get("id"))
            if not text and re.fullmatch(r"(?:[A-Za-z0-9_\-]+:)?d_[0-9A-Za-z_\-]{1,60}", hint or ""):
                id_hint = hint
        elif isinstance(item, str):
            text, why, status = _text(item), None, "proposed"
        else:
            continue
        if not text and not id_hint:
            continue
        q_id = q_id or decision_qid(text)
        implied = decision_status_from_text(text)
        if implied:
            status = implied                  # «— принято» не бывает «предложено»
        clean = decision_text(text) or text
        explicit = ""
        if isinstance(item, dict):
            given = _text(item.get("id"))
            if text and re.fullmatch(r"(?:[A-Za-z0-9_\-]+:)?d_[0-9A-Za-z_\-]{1,60}", given or ""):
                explicit = given
        out.append({"text": clean, "why": why, "status": status,
                    "q_id": q_id or None, "topic": decision_topic(clean),
                    **extra,
                    **({"_explicit_id": explicit} if explicit else {}),
                    **({"id_hint": id_hint} if id_hint else {})})
    # id: имя, которое дал руководитель (d_1), а иначе — тема/номер вопроса (Д57)
    ids: list[str] = []
    seen: dict[str, int] = {}
    for row in out:
        given = str(row.pop("_explicit_id", "") or "")
        base = given or stable_id("d", decision_key(row["text"], row.get("q_id") or "")
                                  if row["text"] else str(row.get("id_hint") or ""))
        number = seen.get(base, 0)
        seen[base] = number + 1
        ids.append(base if number == 0 else f"{base}_{number + 1}")
    return [{"id": i, **row} for i, row in zip(ids, out)]


def _future_questions(raw: Any) -> list[str]:
    out: list[str] = []
    for item in _items(raw):
        if isinstance(item, dict):
            text = _text(item.get("text"))
        elif isinstance(item, str):
            text = _text(item)
        else:
            continue
        if text:
            out.append(text)
    return out


def _artifacts(raw: Any) -> list[dict]:
    out: list[dict] = []
    for item in _items(raw):
        if isinstance(item, dict):
            path = _text(item.get("path") or item.get("file") or item.get("url"))
            title = _text(item.get("title") or item.get("name"))
            kind = _text(item.get("kind")).lower()
        elif isinstance(item, str):
            path = _text(item)
            title, kind = "", ""
        else:
            continue
        if not path:
            continue
        name = path.replace("\\", "/").rsplit("/", 1)[-1]
        out.append({"path": path,
                    "title": title or name or path,
                    "kind": kind or artifact_kind(path)})
    return out


def _issues(raw: Any) -> list[dict]:
    out: list[dict] = []
    for item in _items(raw):
        if isinstance(item, dict):
            problem = _text(item.get("problem") or item.get("issue") or item.get("text"))
            where = _text(item.get("where") or item.get("task") or item.get("location"))
            fix = _text(item.get("fix") or item.get("how") or item.get("solution"))
        elif isinstance(item, str):
            problem, where, fix = _text(item), "", ""
        else:
            continue
        if not problem and not where:
            continue
        out.append({"where": where, "problem": problem, "fix": fix})
    return out


def _verdict(raw: Any) -> str | None:
    low = _text(raw).lower()
    if low in ("approve", "approved", "accept", "accepted", "ok", "lgtm", "утвержд", "принято"):
        return "approve"
    if low in ("revise", "revised", "revision", "changes", "changes_requested",
               "request_changes", "reject", "rejected", "переделать", "доработка"):
        return "revise"
    return None


def _report(raw: Any) -> str | None:
    if isinstance(raw, dict):
        raw = raw.get("path") or raw.get("report") or raw.get("file") or raw.get("url")
    text = _text(raw)
    return text or None


# ---------------------------------------------------------------- markdown-фолбэк

_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
_BOLD_RE = re.compile(r"^\s{0,3}\*\*(.{1,120}?)\*\*:?\s*$")
_ITEM_RE = re.compile(r"^\s*(?:[-*•+—]|\d{1,2}[.)])\s+(.*\S)\s*$")
_SECTION_PATTERNS = (
    ("next_steps", ("след", "дальше", "next step")),
    ("open_questions", ("вопрос",)),
    ("decisions", ("решени",)),
)


def _section_kind(heading: str) -> str | None:
    low = heading.lower()
    for kind, needles in _SECTION_PATTERNS:
        if any(n in low for n in needles):
            return kind
    return None


def _strip_md(text: str) -> str:
    return re.sub(r"\*\*(.+?)\*\*|__(.+?)__|`(.+?)`",
                  lambda m: m.group(1) or m.group(2) or m.group(3) or "", text).strip()


def _parse_markdown(summary_md: Any) -> dict:
    """Разделы summary → черновые списки. Только для отсутствующих ключей."""
    if not isinstance(summary_md, str) or not summary_md.strip():
        return {}
    found: dict[str, list[str]] = {}
    current: str | None = None
    for raw_line in summary_md.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw_line.rstrip()
        heading = None
        m = _HEADING_RE.match(line)
        if m:
            heading = m.group(2)
        else:
            mb = _BOLD_RE.match(line)
            if mb:
                heading = mb.group(1)
        if heading is not None:
            current = _section_kind(heading)
            if current:
                found.setdefault(current, [])
            continue
        if current is None:
            continue
        mi = _ITEM_RE.match(line)
        if mi:
            text = _strip_md(mi.group(1))
            if text:
                found[current].append(text)
        elif line.strip() and found[current]:
            # продолжение пункта на следующей строке
            found[current][-1] = f"{found[current][-1]} {_strip_md(line)}".strip()
    return found


# ---------------------------------------------------------------- свод-картина (W33-S2, K2)
def _picture_block(raw: Any) -> dict | None:
    """Блок ``picture`` свода-картины: мягкая форма, без усечения и без подписей.

    Полные правила K2 (лимиты, подписи по ``result_kind``, чистота главных файлов)
    применяет ``server/picture.py`` на странице задачи. Здесь одно: блок не должен
    теряться при нормализации и не должен ломать разбор остального ответа.
    Нет блока — ``None``: старая задача работает как раньше.
    """
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    if not isinstance(raw, dict):
        return None
    try:
        version = int(raw.get("version") or 0)
    except (TypeError, ValueError):
        version = 0
    kinds = {}
    for key in ("blocks", "edges", "decisions", "key_files"):
        value = raw.get(key)
        kinds[key] = value if isinstance(value, list) else []
    return {"present": True, "version": max(0, version),
            "result_kind": _text(raw.get("result_kind") or raw.get("kind")).lower(),
            "headline": _text(raw.get("headline") or raw.get("what")),
            "summary_md": _text(raw.get("summary_md") or raw.get("summary")),
            **kinds}


def attach_picture(out: dict, data: dict) -> None:
    """Положить разобранный блок ``picture`` в ``extra`` канонической формы.

    Только добавление: ключи ответа не меняются, разбор остального — тоже. Сырой
    блок руководителя остаётся в ``extra`` заменённым разобранной формой (поля те
    же, плюс ``present``). Сбой разбора не должен ронять нормализацию.
    """
    if not isinstance(out, dict) or not isinstance(data, dict) or "picture" not in data:
        return
    try:
        block = _picture_block(data.get("picture"))
    except Exception:                            # noqa: BLE001 - картина вторична
        return
    if block is not None:
        extra = out.get("extra")
        if not isinstance(extra, dict):
            extra = out["extra"] = {}
        extra["picture"] = block

