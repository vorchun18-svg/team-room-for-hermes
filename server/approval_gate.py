"""Привратник одобрений и предложенные ответы (волна 38, 1.15.2).

Зачем
-----
Владелец сказал: «если одобрение запрашивается, а оно ранее было выдано, зачем
его по новой запрашивать? Автоматом подтверждается». Здесь — детерминированные
правила БЕЗ вызова моделей:

* :func:`proposed_answers` — предложенные ответы к вопросу: из `options` /
  `recommendation` вопроса, из размеченных вариантов в тексте («А) …»,
  «рекомендуется …»), для вопросов «да/нет» — «Да» / «Нет», и всегда отдельная
  кнопка «На ваше усмотрение, действуйте».
* :func:`apply_gate` — перед показом пунктов «Согласовать» (шаги, решения,
  разрешения):
  - понятность (как у вопросов: суть, без «см. свод/выше»); непонятное не
    показывается владельцу, а возвращается автору (`approvals_returned`);
  - если такое же одобрение уже выдано раньше (шаг согласован, решение принято,
    разрешение разрешено — в этой задаче или в истории комнаты), пункт
    автоподтверждается: `auto_confirmed`, `auto_confirm_text`
    «подтверждено автоматически: вы уже согласились <дата>», в счётчик не
    входит, кнопка «Вернуть» снимает автоподтверждение (`consent_undo`);
  - дубли шагов/решений схлопываются со ссылкой на основной
    (`duplicate_of`, `linked_duplicates`);
  - сомнительное совпадение (низкая уверенность) НЕ закрывается молча, а
    показывается одной строкой-вопросом (`gate_suspect`);
  - сообщение владельца с явным согласием по теме пункта закрывает шаг/решение
    (`auto_closed_by`, «закрыто вашим сообщением от <дата>»).

Состояние (снятые вручную автоподтверждения) хранится в
``data/state/<room>/question_gate.json`` в разделе запроса (`consent_undo`),
отдельного файла и записи в доску нет.
"""
from __future__ import annotations

import re
import time

try:  # пакетный и «плоский» импорт
    from . import question_gate as gate
except ImportError:  # pragma: no cover
    import question_gate as gate  # type: ignore

AUTO_LABEL = "подтверждено автоматически: вы уже согласились %s"
OWNER_LABEL = "закрыто вашим сообщением от %s"
DISCRETION_TEXT = "На ваше усмотрение, действуйте"
DISCRETION_ANSWER = "на усмотрение руководителя"
DISCRETION_WHY = "Агент решит сам — вы доверяете выбор руководителю"

_OPTION_MARK_RE = re.compile(r"(?:(?<=^)|(?<=[\s;.]))(?:[А-ЯA-Z]\)|\d+[\).])\s*")
_RECOMMEND_CUE = re.compile(
    r"(?:рекоменд\w*|советую|лучше\s+(?:всего\s+)?выбрать|предлагаю\s+выбрать|оптимальн\w*)",
    re.IGNORECASE)
_NEG_YES = re.compile(
    r"^\s*(?:не\s+|отмен|запрет|отклон|удал\w*\s+ли|не\s+стоит)", re.IGNORECASE)
_NEG_ANSWER = re.compile(
    r"\b(?:нет|не\s+соглас\w*|не\s+надо|не\s+нужно|не\s+делай|не\s+удаля\w*|"
    r"не\s+слива\w*|не\s+став\w*|отклон\w*|отказ\w*|запрещ\w*)\b", re.IGNORECASE)
_ID_RE = re.compile(r"\b(?:ns_[0-9A-Za-z_\-]+|d_[0-9A-Za-z_\-]+|ap_[0-9A-Za-z_\-]+)\b")


# ------------------------------------------------------------------ утилиты ---

def _now() -> int:
    return int(time.time())


def _clip(text, limit: int = 240) -> str:
    value = " ".join(str(text or "").split())
    if len(value) <= limit:
        return value
    return value[: max(1, limit - 1)].rstrip() + "…"


def date_ru(at) -> str:
    """Дата по-русски: ``19.12.2026`` (пусто, если времени нет)."""
    try:
        moment = int(at or 0)
    except (TypeError, ValueError):
        moment = 0
    if moment <= 0:
        return ""
    return time.strftime("%d.%m.%Y", time.localtime(moment))


def auto_confirm_text(at) -> str:
    when = date_ru(at)
    return AUTO_LABEL % when if when else "подтверждено автоматически: вы уже согласились ранее"


def owner_closed_text(at) -> str:
    when = date_ru(at)
    return OWNER_LABEL % when if when else "закрыто вашим сообщением"


# ------------------------------------------------------- предложенные ответы ---

def _norm_label(text) -> str:
    return " ".join(str(text or "").replace("ё", "е").lower().split())


def parse_text_options(text) -> list[dict]:
    """Варианты, размеченные прямо в тексте вопроса: «А) … Б) …» или «1) …»."""
    raw = str(text or "")
    marks = list(_OPTION_MARK_RE.finditer(raw))
    out: list[dict] = []
    for index, match in enumerate(marks):
        end = marks[index + 1].start() if index + 1 < len(marks) else len(raw)
        label = " ".join(raw[match.end():end].split()).strip(" ;,.")
        if len(label) < 2:
            continue
        recommended = bool(_RECOMMEND_CUE.search(label))
        if recommended:
            label = _RECOMMEND_CUE.sub("", label)
            label = re.sub(r"\(\s*\)", "", label).strip(" —-–:;,")
        if label:
            out.append({"label": label, "recommended": recommended})
        if len(out) >= 4:
            break
    return out


def _normalize_proposed(raw) -> list[dict]:
    out: list[dict] = []
    seen: set = set()
    for index, item in enumerate(raw or []):
        if isinstance(item, str):
            text, recommended, why, option_id, kind = item, False, "", "", ""
        elif isinstance(item, dict):
            text = str(item.get("text") or item.get("label") or "").strip()
            recommended = bool(item.get("recommended"))
            why = str(item.get("why") or item.get("consequence") or "").strip()
            option_id = str(item.get("option_id") or "").strip()
            kind = str(item.get("kind") or "").strip()
        else:
            continue
        if not text or _norm_label(text) in seen:
            continue
        seen.add(_norm_label(text))
        ident = str((item or {}).get("id") or "p%d" % (index + 1)) if isinstance(item, dict) else "p%d" % (index + 1)
        row = {"id": ident, "text": _clip(text, 200), "recommended": bool(recommended),
               "why": _clip(why, 200)}
        if option_id:
            row["option_id"] = option_id
        if kind:
            row["kind"] = kind
        out.append(row)
    return out


def proposed_answers(question: dict) -> list[dict]:
    """Предложенные ответы к вопросу — детерминированно, без моделей.

    Источники по порядку: готовое поле ``proposed_answers``; ``options`` вопроса
    (с ``recommended``); размеченные варианты в тексте; ``recommendation``;
    для вопросов «да/нет» — «Да» / «Нет». В конце всегда отдельная кнопка
    «На ваше усмотрение, действуйте» (``kind: "discretion"``).
    """
    q = dict(question) if isinstance(question, dict) else {"text": str(question or "")}
    existing = q.get("proposed_answers")
    if isinstance(existing, list) and existing:
        rows = _normalize_proposed(existing)
        if rows and not any(row.get("kind") == "discretion" for row in rows):
            rows.append({"id": "discretion", "text": DISCRETION_TEXT, "recommended": False,
                         "why": DISCRETION_WHY, "kind": "discretion"})
        return rows
    text = str(q.get("text") or q.get("question_text") or "").strip()
    rec_text = str(q.get("recommendation") or "").strip()
    out: list[dict] = []

    def add(label, recommended=False, why="", option_id="", kind="", generated=False):
        value = _clip(label, 200)
        if not value or any(_norm_label(value) == _norm_label(x["text"]) for x in out):
            return
        row = {"id": "p%d" % (len(out) + 1), "text": value, "recommended": bool(recommended),
               "why": _clip(why, 200)}
        if option_id:
            row["option_id"] = option_id
        if kind:
            row["kind"] = kind
        if generated:
            # 1.17.0: автоматически предложенные «Да/Нет» — не рекомендация
            # руководителя; автоматика не вправе отвечать по ним за владельца.
            row["generated"] = True
        out.append(row)

    options = [o for o in (q.get("options") or []) if isinstance(o, dict) and (o.get("label") or o.get("text"))]
    matched_rec = False
    for index, option in enumerate(options):
        label = str(option.get("label") or option.get("text") or "").strip()
        if not label:
            continue
        recommended = bool(option.get("recommended"))
        if rec_text and not recommended:
            key = _norm_label(rec_text)
            if key in (_norm_label(label), _norm_label(option.get("id")), _norm_label(str(option.get("id") or ""))):
                recommended = True
        if recommended:
            matched_rec = True
        add(label, recommended, option.get("consequence") or "", str(option.get("id") or "o%d" % (index + 1)))

    if not out:
        for index, parsed in enumerate(parse_text_options(text)):
            add(parsed["label"], parsed["recommended"], "", "t%d" % (index + 1))

    if rec_text and not matched_rec:
        add(rec_text, True, "рекомендация руководителя")

    if not options and not out and gate.is_yes_no_question(text):
        leans_no = bool(_NEG_YES.search(text))
        # «Да» рекомендуется, если вопрос про подтверждение/одобрение/запуск и
        # нет отрицания; «Нет» — если контекст про отмену/запрет.
        add("Да", not leans_no, "согласиться и продолжить", generated=True)
        add("Нет", leans_no, "отказаться", generated=True)

    if not out:
        add(DISCRETION_TEXT, False, DISCRETION_WHY, kind="discretion")
        return out
    add(DISCRETION_TEXT, False, DISCRETION_WHY, kind="discretion")
    return out


# ------------------------------------------------------------- сбор одобрений ---

def _is_open_step(step: dict) -> bool:
    if not isinstance(step, dict) or not step.get("id"):
        return False
    if step.get("auto_confirmed") or step.get("gate_duplicate") or step.get("gate_unclear"):
        return False
    state = str(step.get("state") or "open").lower()
    if state not in ("open", "asked", ""):
        return False
    if step.get("returned_no_reply") or step.get("done"):
        return False
    return True


def _is_open_decision(item: dict) -> bool:
    if not isinstance(item, dict) or not item.get("id"):
        return False
    if item.get("auto_confirmed") or item.get("gate_duplicate") or item.get("gate_unclear"):
        return False
    if item.get("echo") or item.get("duplicate_of"):
        return False
    status = str(item.get("status") or "proposed").lower()
    if status not in ("proposed", "discuss"):
        return False
    return item.get("open") is not False


def _item_text(kind: str, item: dict) -> str:
    if kind == "approval":
        return str(item.get("description") or item.get("title") or item.get("command") or "").strip()
    return str(item.get("text") or item.get("title") or "").strip()


def _item_why(kind: str, item: dict) -> str:
    why = str(item.get("why") or item.get("context") or "").strip()
    if why:
        return why
    if kind == "step":
        return "Это шаг плана задачи: согласитесь с ним или уберите его."
    if kind == "decision":
        return "Это предложенное решение по задаче: примите его или отклоните."
    return "Это разрешение участнику на команду в карточке задачи."


def collect_grants(cfg, room, rid: str, rec: dict, detail: dict) -> list[dict]:
    """Ранее выданные одобрения: эта задача + история комнаты (без моделей)."""
    out: list[dict] = []
    seen: set = set()

    def add(kind, ident, text, at, source="", key=""):
        value = str(text or "").strip()
        if not value:
            return
        marker = (kind, _norm_label(value), int(at or 0))
        if marker in seen:
            return
        seen.add(marker)
        row = {"kind": kind, "id": str(ident or ""), "text": value,
               "at": int(at or 0) or None, "source": source}
        if key:
            row["key"] = str(key)
        out.append(row)

    def from_record(record: dict, source: str):
        if not isinstance(record, dict):
            return
        answers = record.get("answers") if isinstance(record.get("answers"), dict) else {}
        for ident, entry in answers.items():
            if not isinstance(entry, dict):
                continue
            if str(entry.get("kind") or "") != "decision":
                continue
            history = entry.get("history") if isinstance(entry.get("history"), list) else []
            last = str((history[-1] or {}).get("action") or entry.get("action") or "").lower() if history else str(entry.get("action") or "").lower()
            if last != "accept":
                continue
            text = entry.get("decision_text") or entry.get("question_text") or entry.get("text") or ""
            add("decision", ident, text, entry.get("at"), source)
        for entry in record.get("consents") or []:
            if not isinstance(entry, dict):
                continue
            kind = str(entry.get("kind") or "").lower()
            if kind not in ("step", "decision", "approval"):
                continue
            add(kind, entry.get("id"), entry.get("text"), entry.get("at"), source,
                key=str(entry.get("key") or ""))
        # старые записи: действия по шагам без текста — текст шага есть только у
        # этой задачи (в detail), для истории комнаты используем consents выше.
        if record is rec:
            actions = record.get("step_actions") if isinstance(record.get("step_actions"), dict) else {}
            for step in detail.get("next_steps") or []:
                if not isinstance(step, dict):
                    continue
                action = actions.get(str(step.get("id") or ""))
                if not isinstance(action, dict):
                    continue
                if str(action.get("kind") or "").lower() == "agree" and not action.get("undone"):
                    add("step", step.get("id"), step.get("text"), action.get("at"), source)

    from_record(rec if isinstance(rec, dict) else {}, "request")
    room_id = _id_of(room)
    if cfg is not None and room_id:
        try:
            try:
                from . import registry as reg
            except ImportError:  # pragma: no cover
                import registry as reg  # type: ignore
            room_id = str(room.get("id") or "")
            for record in reg.list_requests(cfg, room_id, limit=None) or []:
                if not isinstance(record, dict) or str(record.get("root_id") or "") == str(rid or ""):
                    continue
                from_record(record, "room")
            # разрешения комнаты (реестр разрешений): постоянные и временные
            try:
                try:
                    from . import approvals as approvals_mod
                except ImportError:  # pragma: no cover
                    import approvals as approvals_mod  # type: ignore
                for grant in (approvals_mod.grants(cfg, room) or {}).get("items") or []:
                    if not isinstance(grant, dict):
                        continue
                    desc = str(grant.get("description") or "").strip()
                    add("approval", grant.get("pattern_key") or "", desc,
                        grant.get("granted_at"), "room", key=str(grant.get("pattern_key") or ""))
            except Exception:  # noqa: BLE001 - история разрешений вторична
                pass
        except Exception:  # noqa: BLE001 - история комнаты вторична
            pass
    # разрешения этой задачи из реестра/сессий (уже решённые)
    for item in detail.get("approvals") or []:
        if not isinstance(item, dict):
            continue
        state = str(item.get("state") or "").lower()
        if state in ("granted_once", "granted_always"):
            add("approval", item.get("id"), _item_text("approval", item),
                item.get("decided_at") or item.get("at"), "request",
                key=str(item.get("pattern_key") or ""))
    return out


def _best_grant(kind: str, item: dict, grants: list, settings: dict):
    text = _item_text(kind, item)
    if not text:
        return None, None
    confident = float(settings.get("confident_threshold") or 0.52)
    suggest = float(settings.get("suggest_threshold") or 0.30)
    item_key = str(item.get("pattern_key") or "") if kind == "approval" else ""
    best_same = None
    best_suggest = None
    for grant in grants:
        if grant.get("kind") != kind:
            continue
        score = 0.0
        reasons: list = []
        same = False
        if kind == "approval" and item_key and grant.get("key") and item_key == grant.get("key"):
            same, score, reasons = True, 1.0, ["то же разрешение (pattern_key)"]
        else:
            same, detail = gate.same_question(text, grant.get("text"), confident)
            score = float(detail.get("score") or 0.0)
            reasons = detail.get("reasons") or []
        if same:
            if best_same is None or score > best_same["score"]:
                best_same = dict(grant, score=score, reasons=reasons)
            continue
        if kind != "approval":
            near, near_detail = gate.same_question(text, grant.get("text"), suggest)
            if near:
                near_score = float(near_detail.get("score") or 0.0)
                if best_suggest is None or near_score > best_suggest["score"]:
                    best_suggest = dict(grant, score=near_score, reasons=near_detail.get("reasons") or [])
    return best_same, best_suggest


def _owner_match(kind: str, item: dict, events: list, settings: dict) -> dict | None:
    """Явное согласие владельца текстом по теме шага/решения (не молча)."""
    if kind not in ("step", "decision"):
        return None
    text = _item_text(kind, item)
    ident = str(item.get("id") or "")
    if not text:
        return None
    qterms = gate.terms(text)
    if not qterms:
        return None
    suggest = float(settings.get("suggest_threshold") or 0.30)
    for event in events or []:
        if not isinstance(event, dict):
            continue
        answer_id = str(event.get("answer_id") or "")
        if kind == "decision" and answer_id and answer_id == ident:
            # ответ на это же решение уже закрыт другим путём
            continue
        base = str(event.get("text") or "").strip()
        qtext = str(event.get("question_text") or "").strip()
        if not base:
            continue
        candidates = [base]
        if qtext:
            candidates.append(qtext + ". " + base)
        for chunk in gate.split_chunks(" \n ".join(candidates)):
            if ident and _ID_RE.search(chunk) and ident in chunk:
                return {"event": event, "excerpt": _clip(chunk, 240), "score": 1.0,
                        "reasons": ["в сообщении назван id %s" % ident]}
            if not gate._EXPLICIT_ANSWER_CUE.search(chunk):
                continue
            if _NEG_ANSWER.search(chunk):
                continue
            cterms = gate.terms(chunk)
            shared = qterms & cterms
            specific = shared - gate._GENERIC_TOPIC
            if len(specific) < 2:
                continue
            coverage = len(shared) / float(len(qterms) or 1)
            same, detail = gate.same_question(text, chunk, suggest)
            if coverage >= 0.45 or same:
                return {"event": event, "excerpt": _clip(chunk, 240),
                        "score": float(detail.get("score") or coverage),
                        "reasons": detail.get("reasons") or ["явное согласие и тема пункта"]}
    return None


# ------------------------------------------------------------------- gate ---

def mark_undo(cfg, room, rid: str, kind: str, ident: str) -> int:
    """Запомнить «Вернуть» для автоподтверждённого/схлопнутого пункта."""
    if cfg is None or not (_id_of(room)):
        return 0
    room_id = _id_of(room)
    state = gate.read_state(cfg, room_id)
    req = gate._ensure_req(state, rid)
    undo = req.get("consent_undo")
    if not isinstance(undo, dict):
        undo = {}
        req["consent_undo"] = undo
    moment = _now()
    undo["%s|%s" % (kind, ident)] = moment
    gate._write_state(cfg, room_id, state)
    return moment


def _id_of(room) -> str:
    if isinstance(room, dict):
        return str(room.get("id") or room.get("room_id") or "")
    return str(room or "")


# --------------------------------------------------- 1.16.0: три строки согласования ---

_ID_TOKEN_RE = re.compile(r"\b(?:t_[0-9a-fA-F]{4,}|q_[0-9a-fA-F]{4,}|d_[0-9A-Za-z_-]{2,}"
                          r"|ns_[0-9A-Za-z_-]{2,}|ap_[0-9A-Za-z_-]{2,})\b")


def _clean_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return "; ".join(_clean_text(x) for x in value if _clean_text(x))
    if isinstance(value, dict):
        for key in ("text", "title", "label", "reason", "value"):
            if value.get(key):
                return _clean_text(value[key])
        return ""
    text = " ".join(str(value).split())
    return "" if text.lower() in ("none", "null", "undefined") else text


def _name_map(detail: dict) -> dict:
    """``{id: человеческое название}`` для замены сырых id в видимом тексте."""
    names: dict = {}
    detail = detail if isinstance(detail, dict) else {}

    def put(ident, text):
        ident = str(ident or "").strip()
        text = _clean_text(text)
        if ident and text and ident not in names:
            names[ident] = _clip(text, 80)

    for node in list(detail.get("tree") or []) + list(detail.get("subtasks") or []):
        if isinstance(node, dict):
            put(node.get("id"), node.get("title"))
    for key in ("questions_open", "open_questions", "questions"):
        for q in detail.get(key) or []:
            if isinstance(q, dict):
                put(q.get("id"), q.get("text") or q.get("question_text"))
    for d in detail.get("decisions") or []:
        if isinstance(d, dict):
            put(d.get("id"), d.get("text") or d.get("title"))
    for ns in detail.get("next_steps") or []:
        if isinstance(ns, dict):
            put(ns.get("id"), ns.get("text") or ns.get("title"))
    for ap in detail.get("approvals") or []:
        if isinstance(ap, dict):
            put(ap.get("id"), ap.get("description") or ap.get("title"))
    for row in detail.get("blocked_waiting") or []:
        if isinstance(row, dict):
            put(row.get("card_id") or row.get("id"), row.get("title"))
    for block in (detail.get("proposal"), detail.get("project")):
        if isinstance(block, dict):
            put(block.get("id"), block.get("title") or block.get("headline"))
    return names


def humanize_ids(text, names: dict) -> str:
    """Заменить сырые id (``t_…``, ``q_…``) на названия; неизвестный — «связанный пункт»."""
    raw = _clean_text(text)
    if not raw:
        return ""
    names = names if isinstance(names, dict) else {}

    def repl(match):
        token = match.group(0)
        found = names.get(token)
        if found:
            return "«%s»" % found
        return "связанный пункт"

    return " ".join(_ID_TOKEN_RE.sub(repl, raw).split())


def _first_text(*values) -> str:
    for value in values:
        text = _clean_text(value)
        if text:
            return text
    return ""


def _consequence_from_fields(kind: str, item: dict, detail: dict) -> str:
    raw = item if isinstance(item, dict) else {}
    explicit = _first_text(raw.get("consequence"), raw.get("consequences"), raw.get("effect"),
                            raw.get("if_yes"), raw.get("if_no"), raw.get("impact"),
                            raw.get("outcome"))
    if explicit:
        if raw.get("if_yes") or raw.get("if_no"):
            yes = _clean_text(raw.get("if_yes"))
            no = _clean_text(raw.get("if_no"))
            parts = []
            if yes:
                parts.append("если согласиться — " + yes)
            if no:
                parts.append("если нет — " + no)
            if parts:
                return "; ".join(parts)
        return explicit
    if kind == "step":
        parts = []
        for key, verb in (("creates", "создастся"), ("creates_cards", "создастся"),
                          ("starts", "запустится"), ("stops", "остановится"),
                          ("cards", "карточки"), ("actions", "действия")):
            value = _clean_text(raw.get(key))
            if value:
                parts.append("%s: %s" % (verb, value))
        if raw.get("if_yes") or raw.get("if_no"):
            parts.append("если согласиться — %s; если нет — %s" % (
                _clean_text(raw.get("if_yes")) or "шаг пойдёт в работу",
                _clean_text(raw.get("if_no")) or "руководитель пересмотрит план"))
        if parts:
            return "; ".join(parts)
        linked = raw.get("question") if isinstance(raw.get("question"), dict) else None
        if linked:
            options = linked.get("options") if isinstance(linked.get("options"), list) else []
            consequences = [_clean_text(o.get("consequence") or o.get("effect"))
                            for o in options if isinstance(o, dict)]
            consequences = [c for c in consequences if c]
            if consequences:
                return "; ".join(consequences[:3])
            if _clean_text(linked.get("consequence")):
                return _clean_text(linked.get("consequence"))
    if kind == "decision":
        hint = _clean_text(raw.get("status_hint"))
        if hint and "подтверждено автоматически" not in hint.lower():
            return hint
    if kind == "approval":
        command = _clean_text(raw.get("command") or raw.get("description") or raw.get("title"))
        if command:
            return ("если разрешить — команда «%s» выполнится в карточке; "
                    "если запретить — участник ищет другой способ" % _clip(command, 120))
    return ""


def _why_from_sources(kind: str, item: dict, detail: dict) -> str:
    raw = item if isinstance(item, dict) else {}
    detail = detail if isinstance(detail, dict) else {}
    why = _first_text(raw.get("why"), raw.get("context"), raw.get("reason"),
                      raw.get("purpose"), raw.get("rationale"), raw.get("goal"))
    if why:
        return why
    linked = raw.get("question") if isinstance(raw.get("question"), dict) else None
    if linked:
        why = _first_text(linked.get("why"), linked.get("context"), linked.get("reason"))
        if why:
            return why
    for source in (detail.get("spec"), detail.get("proposal"), detail.get("project")):
        if isinstance(source, dict):
            why = _first_text(source.get("goal"), source.get("why"), source.get("purpose"),
                              source.get("headline"))
            if why:
                return why
    title = _first_text(detail.get("title_short"), detail.get("title"), detail.get("goal"))
    if title:
        return "чтобы задача «%s» дошла до результата" % _clip(title, 100)
    return ""


def explain_item(kind: str, item: dict, detail: dict | None = None) -> dict:
    """Детерминированные три строки согласования — без LLM и без сырых id.

    ``{what, why, consequence, missing: [...]}``. Источники: текст шага/решения/
    разрешения, связанные карточки и вопросы, поля why/context/reason,
    цель/название задачи, ТЗ/предложение/свод. Если чего-то не хватает — пункт
    не показывается владельцу и возвращается руководителю привратником.
    """
    detail = detail if isinstance(detail, dict) else {}
    names = _name_map(detail)
    raw = item if isinstance(item, dict) else {}
    what_raw = _first_text(raw.get("text"), raw.get("title"), raw.get("description"),
                           raw.get("label"))
    what = humanize_ids(what_raw, names)
    why = humanize_ids(_why_from_sources(kind, raw, detail), names)
    consequence = humanize_ids(_consequence_from_fields(kind, raw, detail), names)
    missing = []
    if not what:
        missing.append("что предлагается")
    if not why:
        missing.append("зачем")
    if not consequence:
        missing.append("что будет, если согласиться / если нет")
    return {"what": what, "why": why, "consequence": consequence, "missing": missing,
            "ids": names}


def apply_gate(cfg, room, rid: str, detail: dict, rec: dict | None = None) -> dict:
    """Наложить привратник одобрений на деталь задачи (перед sтале-разметкой)."""
    if not isinstance(detail, dict):
        return detail
    rid = str(rid or detail.get("id") or detail.get("root_id") or "")
    rec = rec if isinstance(rec, dict) else {}
    room_id = _id_of(room)
    settings = gate.get_settings(cfg, room)
    state = gate.read_state(cfg, room_id) if (cfg is not None and room_id) else gate._empty_state()
    req = gate._ensure_req(state, rid)
    undo = req.get("consent_undo") if isinstance(req.get("consent_undo"), dict) else {}
    grants = collect_grants(cfg, room, rid, rec, detail)
    events: list = []
    try:
        events = gate._owner_events(detail, rec.get("answers") if isinstance(rec.get("answers"), dict) else {})
        # к ответам реестра добавляем текст вопроса — иначе «да» не с чем сравнить
        answers = rec.get("answers") if isinstance(rec.get("answers"), dict) else {}
        for event in events:
            if event.get("kind") != "answer":
                continue
            qid = str(event.get("question_id") or "")
            entry = answers.get(qid) if isinstance(answers.get(qid), dict) else {}
            event["question_text"] = str(entry.get("question_text") or "")[:400]
    except Exception:  # noqa: BLE001 - события вторичны
        events = []
    out = {"auto_confirmed": [], "duplicates": [], "unclear": [], "suspect": [],
           "auto_closed": [], "checked": 0, "grants": len(grants)}
    now = _now()
    threshold = float(settings.get("threshold") or 0.45)
    pending: list = []

    def add_item(kind, item):
        out["checked"] += 1
        ident = str(item.get("id") or "")
        key = "%s|%s" % (kind, ident)
        text = _item_text(kind, item)
        # 1.16.0: три строки согласования (что предлагается / зачем / что будет).
        # Сырые id в видимом тексте заменяются названиями; нет данных — пункт
        # не показывается владельцу и возвращается руководителю.
        explain = explain_item(kind, item, detail)
        item["explain"] = explain
        if explain.get("what"):
            item["what"] = explain["what"]
            if kind == "step":
                item["text"] = explain["what"]
            elif kind == "decision":
                item["text"] = explain["what"]
            else:
                item["description"] = explain["what"]
            text = explain["what"]
        if explain.get("why"):
            item["why"] = explain["why"]
        if explain.get("consequence"):
            item["consequence"] = explain["consequence"]
        if explain.get("missing"):
            issues = ["не хватает: " + ", ".join(explain["missing"])]
            item["clear"] = False
            item["clear_issues"] = issues
            item["gate_unclear"] = True
            item["gate_hidden"] = True
            item["needs_you"] = False
            item["gate_note"] = "Пункт непонятен: " + "; ".join(issues)
            out["unclear"].append({"kind": kind, "id": ident, "text": _clip(text, 160),
                                   "issues": list(issues), "comment": item["gate_note"],
                                   "missing": list(explain["missing"])})
            return
        # 2) понятность — как у вопросов
        ok, issues = gate.clear_check({"text": text, "why": _item_why(kind, item)}, settings)
        if not ok:
            item["clear"] = False
            item["clear_issues"] = list(issues)
            item["gate_unclear"] = True
            item["gate_hidden"] = True
            item["needs_you"] = False
            item["gate_note"] = "Пункт непонятен: " + "; ".join(issues)
            out["unclear"].append({"kind": kind, "id": ident, "text": _clip(text, 160),
                                   "issues": list(issues), "comment": item["gate_note"]})
            return
        item["clear"] = True
        item["clear_issues"] = []
        # 2) ранее выданное одобрение → автоподтверждение (если не «Вернуть»)
        if key not in undo:
            same, near = _best_grant(kind, item, grants, settings)
            if same:
                item["auto_confirmed"] = True
                item["auto_confirmed_at"] = now
                item["auto_confirm_text"] = auto_confirm_text(same.get("at"))
                item["auto_confirm_source"] = {"kind": kind, "text": _clip(same.get("text"), 200),
                                               "at": same.get("at"), "score": same.get("score"),
                                               "source": same.get("source") or ""}
                item["needs_you"] = False
                if kind == "step":
                    item["state"] = "done"
                    item["state_label"] = "согласовано ранее"
                    item["can_agree"] = False
                    item["can_drop"] = False
                elif kind == "decision":
                    item["status"] = "accepted"
                    item["status_label"] = "принято — подтверждено автоматически"
                    item["status_hint"] = item["auto_confirm_text"]
                    item["open"] = False
                    item["needs_answer"] = False
                    item["can_accept"] = False
                    item["can_reject"] = False
                    item["can_discuss"] = False
                else:
                    item["state"] = "granted_always" if same.get("key") else "granted_once"
                    item["needs_you"] = False
                    item["actionable"] = False
                    item["actions"] = []
                    item["state_label"] = item["auto_confirm_text"]
                item["actions"] = [{"id": "restore", "label": "Вернуть", "kind": "restore"}]
                out["auto_confirmed"].append({"kind": kind, "id": ident, "text": _clip(text, 160),
                                              "at": same.get("at"), "label": item["auto_confirm_text"]})
                return
            if near:
                item["gate_suspect"] = {
                    "text": _clip(near.get("text"), 200), "at": near.get("at"),
                    "score": near.get("score"),
                    "line": "Похоже, вы уже согласовали это %s: «%s». Если это другое — согласуйте ещё раз."
                            % (date_ru(near.get("at")) or "ранее", _clip(near.get("text"), 90)),
                }
                out["suspect"].append({"kind": kind, "id": ident, "text": _clip(text, 160),
                                       "similar_to": _clip(near.get("text"), 160),
                                       "at": near.get("at"), "score": near.get("score")})
        # 3) авто-закрытие по ТЕКСТУ ВЛАДЕЛЬЦА (явное согласие по теме)
        if key not in undo:
            found = _owner_match(kind, item, events, settings)
            if found:
                event = found["event"]
                closed_by = {"at": event.get("at"), "excerpt": found.get("excerpt") or "",
                             "reasons": found.get("reasons") or []}
                if event.get("message_id"):
                    closed_by["message_id"] = str(event.get("message_id"))
                if event.get("answer_id"):
                    closed_by["answer_id"] = str(event.get("answer_id"))
                item["auto_closed_by"] = closed_by
                item["auto_close_text"] = owner_closed_text(event.get("at"))
                item["needs_you"] = False
                if kind == "step":
                    item["state"] = "done"
                    item["state_label"] = "согласовано вашим сообщением"
                    item["can_agree"] = False
                    item["can_drop"] = False
                else:
                    item["status"] = "accepted"
                    item["status_label"] = "принято — по вашему сообщению"
                    item["open"] = False
                    item["needs_answer"] = False
                    item["can_accept"] = False
                    item["can_reject"] = False
                    item["can_discuss"] = False
                item["actions"] = [{"id": "restore", "label": "Вернуть", "kind": "restore"}]
                out["auto_closed"].append({"kind": kind, "id": ident, "text": _clip(text, 160),
                                           "closed_by": closed_by})
                return
        pending.append((kind, item))

    for step in detail.get("next_steps") or []:
        if _is_open_step(step):
            add_item("step", step)
    for decision in detail.get("decisions") or []:
        if _is_open_decision(decision):
            add_item("decision", decision)
    for approval in detail.get("approvals") or []:
        if not isinstance(approval, dict):
            continue
        if str(approval.get("state") or "").lower() != "pending":
            continue
        if approval.get("actionable") is False:
            continue
        if not approval.get("id"):
            continue
        add_item("approval", approval)

    # 4) дубли среди оставшихся — схлопнуть со ссылкой на основной
    primaries: list = []
    for kind, item in pending:
        ident = str(item.get("id") or "")
        key = "%s|%s" % (kind, ident)
        if key in undo:
            primaries.append((kind, item))
            continue
        text = _item_text(kind, item)
        dup_of = None
        for pkind, primary in primaries:
            if pkind != kind:
                continue
            same, detail_sim = gate.same_question(text, _item_text(pkind, primary), threshold)
            if same:
                dup_of = (primary, float(detail_sim.get("score") or 0.0))
                break
        if dup_of:
            primary, score = dup_of
            item["gate_duplicate"] = True
            item["gate_hidden"] = True
            item["needs_you"] = False
            item["duplicate_of"] = str(primary.get("id") or "")
            item["duplicate_of_text"] = _clip(_item_text(kind, primary), 140)
            item["duplicate_link"] = "То же, что основной пункт: %s" % _clip(_item_text(kind, primary), 120)
            links = primary.get("linked_duplicates")
            if not isinstance(links, list):
                links = []
            links.append({"id": ident, "text": _clip(text, 140), "score": score})
            primary["linked_duplicates"] = links
            out["duplicates"].append({"kind": kind, "id": ident, "duplicate_of": str(primary.get("id") or ""),
                                      "text": _clip(text, 140), "score": score})
            continue
        primaries.append((kind, item))

    detail["approval_gate"] = out
    detail["approvals_returned"] = out["unclear"]
    if any(out[key] for key in ("auto_confirmed", "duplicates", "unclear", "suspect", "auto_closed")):
        # W42: журнал причин — только когда наборы правда изменились. Раньше
        # запись добавлялась на каждом чтении детали (журнал пух на каждый GET).
        sig_lists = {key: [x["id"] for x in out[key]]
                     for key in ("auto_confirmed", "duplicates", "suspect", "unclear", "auto_closed")}
        sig = repr(sorted((key, sorted(str(v) for v in values))
                          for key, values in sig_lists.items()))
        if req.get("gate_log_sig") != sig:
            req["gate_log_sig"] = sig
            try:
                gate.log_decision(cfg, room_id, {"rid": rid, "kind": "approval_gate",
                                                 "auto_confirmed": sig_lists["auto_confirmed"],
                                                 "duplicates": sig_lists["duplicates"],
                                                 "suspect": sig_lists["suspect"],
                                                 "unclear": sig_lists["unclear"],
                                                 "auto_closed": sig_lists["auto_closed"]})
            except Exception:  # noqa: BLE001 - журнал вторичен
                pass
    if cfg is not None and room_id:
        gate._write_state(cfg, room_id, state)
    return detail


__all__ = ["AUTO_LABEL", "DISCRETION_TEXT", "DISCRETION_ANSWER", "auto_confirm_text",
           "owner_closed_text", "date_ru", "parse_text_options", "proposed_answers",
           "collect_grants", "apply_gate", "mark_undo"]
