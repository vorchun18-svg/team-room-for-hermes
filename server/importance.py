"""Классификатор важности решений и шкала доверия руководителю (волна 39, 1.17.0).

Принцип владельца: «сначала жёсткие правила, нейронка — только на остатке».
Модуль детерминированный: НИ ОДНОГО вызова модели. Каждый пункт раздела
«Вопросы и одобрения» (вопрос, шаг, решение, разрешение, блокировка) получает
уровень важности:

* ``routine``   — рутина/техническое (простое);
* ``medium``    — обратимые продуктовые/архитектурные выборы (среднее);
* ``important`` — бизнес-цели, объём, деньги/лимиты, внешние контакты, право (важное);
* ``critical``  — необратимое: удаление, force-push, публикация наружу, секреты,
  оплата, письма/сообщения людям, изменение профилей/конфигов Hermes (необратимое).

У каждого пункта — ``importance = {level, rule_id, why}``: правило таблицы и
человеческое «почему». Если ни одно правило не подошло, уровень повышается до
``medium`` («лучше спросить лишнего, чем пропустить опасное»).

Шкала доверия комнаты (``room["decision_trust"]``, 0…4; переопределение на задачу —
``rec["decision_trust"]``):

    0 — «Всё решаю я»
    1 — «Простое решает руководитель»
    2 — «Простое и среднее» (по умолчанию)
    3 — «Всё, кроме важного и необратимого»
    4 — «Всё, кроме необратимого»

Пол безопасности: ``critical`` ВСЕГДА остаётся у владельца на любом уровне.

Решение руководителя без нейронки: пункт уровня ≤ порога и не critical решается
автоматически «от имени руководителя» (``actor = leader_auto``) тем же путём, что
и у владельца (шаг/решение/разрешение — согласить, вопрос — рекомендуемый ответ
или «Да» для да/нет с рекомендацией). Если рекомендации нет и вариантов >1 —
это не рутина: уровень ``medium``, пункт попадает в «двухуровневую очередь» —
одна карточка «Решить за владельца: …» руководителю-агенту (лимит по
``autorun_policy``, вид ``leader_decision``), с минимальным контекстом и
требованием ответить только кодом решения из списка. Всё, что выше порога и всё
critical, остаётся владельцу в блоке.

Прозрачность и возврат: ``detail["leader_decided_items"]`` — что решил
руководитель (пункт, решение, правило, время, кнопка «Изменить» →
``leader_undo``), отдельный счётчик ``leader_decided_count``; ``needs_you_count``
считает только то, что реально ждёт владельца. Журнал — в ``timeline`` задачи
(``kind: "leader_auto"``) и в ``journal.jsonl`` комнаты.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path

try:  # пакетный и «плоский» импорт
    from . import statefiles as sf
except ImportError:  # pragma: no cover
    import statefiles as sf  # type: ignore

# --------------------------------------------------------------- константы ---

LEVELS = ("routine", "medium", "important", "critical")
RANK = {"routine": 0, "medium": 1, "important": 2, "critical": 3}
LEVEL_RU = {"routine": "простое", "medium": "среднее",
            "important": "важное", "critical": "необратимое"}
LEVEL_HINT = {
    "routine": "Техническое и обратимое: слияния/PR, проверки и тесты, карточки, "
               "порядок шагов, переименования, пуш в приватный репозиторий после "
               "проверки секретов, выбор при готовой рекомендации.",
    "medium": "Обратимые продуктовые и архитектурные выборы, правки ТЗ без смены "
              "цели, выбор между вариантами без рекомендации.",
    "important": "Бизнес-цели и объём работ, смена направления, траты денег и "
                 "лимитов, внешние контакты и рассылки, юридическое и налоговое.",
    "critical": "Необратимое: удаление данных/файлов/worktree/веток, force-push, "
                "публикация наружу, секреты и доступы, оплата, письма и сообщения "
                "людям, изменение профилей/конфигов Hermes. Всегда у владельца.",
}

TRUST_LEVELS = (0, 1, 2, 3, 4)
DEFAULT_TRUST = 2
TRUST_LABELS = {
    0: "Всё решаю я",
    1: "Простое решает руководитель",
    2: "Простое и среднее",
    3: "Всё, кроме важного и необратимого",
    4: "Всё, кроме необратимого",
}
TRUST_HINTS = {
    0: "Руководитель только предлагает — любой пункт ждёт вашего решения.",
    1: "Рутина (слияния, проверки, карточки, переименования) решается сама; "
       "среднее, важное и необратимое — у вас.",
    2: "Рутина и обратимые выборы решаются сами; важное и необратимое — у вас.",
    3: "Всё обратимое решается само; важное (цели, деньги, внешние контакты) и "
       "необратимое — у вас.",
    4: "Руководитель решает и важное; необратимое (удаление, оплата, секреты, "
       "письма людям, публикация) — всегда у вас.",
}
#: Ранг важности, который ещё разрешено решать руководителю на уровне доверия.
ALLOWED_RANK = {0: -1, 1: 0, 2: 1, 3: 1, 4: 2}
SAFETY_FLOOR = "critical"
ACTOR = "leader_auto"
STATE_FILE = "importance.json"
LOG_NAME = "journal.jsonl"

#: Подписи решений руководителя (авто) по видам пунктов.
DECISION_LABELS = {
    "step": "согласовано руководителем",
    "decision": "принято руководителем",
    "approval": "разрешено руководителем (один раз)",
    "question": "отвечено руководителем",
}

#: Какой код решения уходит в карточку «Решить за владельца» по виду пункта.
QUEUE_CODES = {
    "step": ["agree", "drop"],
    "decision": ["accept", "reject"],
    "approval": ["once", "deny"],
    "question": ["answer"],
}

#: Табличные правила классификации. Порядок важен: critical → important → medium →
#: routine. Каждое правило — данные: id, уровень, человеческое название и regex-ы.
RULES = [
    # ---------------------------- critical: необратимое ----------------------
    {"id": "critical_delete", "level": "critical",
     "title": "удаление данных, файлов, веток или worktree",
     "patterns": [r"\bудал(?:ить|ение|ять|яем|яет|и|ю)\b", r"\bснести\b", r"\bстереть\b",
                  r"\bdrop\s+table\b", r"\brm\s+-[rf]", r"\bуборк\w*\s+(?:worktree|ветк)"]},
    {"id": "critical_force_push", "level": "critical",
     "title": "принудительный push (force-push)",
     "patterns": [r"force[-\s]?push", r"push\s+--force", r"git\s+push\s+.*-f\b",
                  r"принудительн\w*\s+пуш"]},
    {"id": "critical_publish", "level": "critical",
     "title": "публикация наружу",
     "patterns": [r"\bопублик\w*", r"\bпубликац\w*", r"\bвыложить\b", r"\bвыпустить\s+релиз",
                  r"\bсоздать\s+релиз", r"\bgh\s+release\b", r"\bnpm\s+publish\b",
                  r"\bdocker\s+push\b", r"push\s+в\s+(?:публичн|открыт|общий|github)",
                  r"\bсделать\s+публичн"]},
    {"id": "critical_secrets", "level": "critical",
     "title": "секреты, доступы и токены",
     "patterns": [r"\bсекрет\w*", r"\bтокен\w*", r"\bпарол\w*", r"\bapi[_\s-]?key\b",
                  r"\bcredentials\b", r"\.env\b", r"\bid_rsa\b", r"\bправа\s+доступа",
                  r"\bдоступ\w*\s+к\s+(?:сервер|баз|аккаунт|репозитор|профил)"],
     # «проверка секретов» — это как раз безопасная рутина, а не работа с секретами
     "unless": [r"(?:провер\w*|поиск\w*|скан\w*)\s+(?:на\s+)?секрет"]},
    {"id": "critical_payment", "level": "critical",
     "title": "оплата и покупки",
     "patterns": [r"\bоплат\w*", r"\bплат[её]ж\w*", r"\bоплатить\b", r"\bкупить\b",
                  r"\bпокупк\w*", r"\bсписать\s+деньг", r"\bперевод\s+деньг",
                  r"\bсч[её]т\s+на\s+оплат"]},
    {"id": "critical_outbound", "level": "critical",
     "title": "отправка писем и сообщений людям",
     "patterns": [r"\b(?:отправить|отправка|отправь|выслать|разослать)\b.*"
                  r"(?:письм|сообщени|рассылк|клиент|подрядчик|людям|почт)",
                  r"\bнаписать\s+(?:клиент|подрядчик|людям|в\s+почт)",
                  r"\bemail\b.*\bотправ", r"\btelegram\b.*\bотправ"]},
    {"id": "critical_hermes_config", "level": "critical",
     "title": "изменение профилей или конфигов Hermes",
     "patterns": [r"config\.yaml", r"hermes_home", r"профил\w*\s+hermes",
                  r"hermes\s+профил", r"настройк\w*\s+(?:профил|hermes)",
                  r"измен\w*\s+профил"]},
    # ---------------------------- important: важное --------------------------
    {"id": "important_goal", "level": "important",
     "title": "бизнес-цель, объём работ или смена направления",
     "patterns": [r"\bбизнес[-\s]?цел\w*", r"\bцель\s+(?:работ|проект|задач)",
                  r"\bобъ[её]м\s+работ", r"\bсмен\w*\s+направлен", r"\bизмен\w*\s+направлен",
                  r"\bизмен\w*\s+цел", r"\bотказаться\s+от\s+(?:направлен|цел|продукт)",
                  r"\bстратег\w*", r"\bприоритет\w*"]},
    {"id": "important_money", "level": "important",
     "title": "траты денег или лимитов",
     "patterns": [r"\bбюджет\w*", r"\bсмет\w*", r"\bстоимост\w*", r"\bцен[аыу]\b",
                  r"\bлимит\w*\s+(?:расход|затрат|бюджет)", r"\bпотрат\w*",
                  r"\bрасход\w*\s+(?:денег|средств|лимит)", r"\bденьг\w*"]},
    {"id": "important_legal", "level": "important",
     "title": "юридическое или налоговое",
     "patterns": [r"\bюридическ\w*", r"\bналог\w*", r"\bдоговор\w*", r"\bконтракт\w*",
                  r"\bбухгалтер\w*", r"\bпретенз\w*", r"\bсуд\w*\b"]},
    {"id": "important_contacts", "level": "important",
     "title": "внешние контакты и рассылки",
     "patterns": [r"\bвнешн\w*\s+контакт", r"\bрассылк\w*", r"\bсвязаться\s+с\b",
                  r"\bдоговориться\s+с\b", r"\bпартн[её]р\w*", r"\bподрядчик\w*",
                  r"\bклиент\w*"]},
    # ---------------------------- routine: рутина ---------------------------
    {"id": "routine_merge", "level": "routine",
     "title": "слияние/PR/merge и проверка CI",
     "patterns": [r"\bmerge\b", r"\bмерж\w*", r"\bсмерж\w*", r"\bслиян\w*",
                  r"\bслить\s+ветк", r"\bвлить\s+(?:pr|ветк|изменен|правк)",
                  r"pull\s+request", r"\bPR\b", r"\bпроверить\s+main",
                  r"\bmain\s+после\s+зел[её]н\w*\s+ci"]},
    {"id": "routine_cards", "level": "routine",
     "title": "нарезка и создание карточек",
     "patterns": [r"\bнарезать\s+карточк", r"\bнарезк\w*\s+карточ",
                  r"\bсоздать\s+карточк", r"\bсозда\w*\s+(?:подзадач|карточк|шаг)",
                  r"\bразбить\s+на\s+(?:карточк|подзадач|шаги)",
                  r"\bзавести\s+карточк", r"\bдобавить\s+карточк"]},
    {"id": "routine_checks", "level": "routine",
     "title": "запуск проверок и тестов",
     "patterns": [r"\bзапустить\s+(?:проверк|тест|сборк|линт|lint)",
                  r"\bпрогнать\s+(?:тест|проверк|сборк)",
                  r"\bпровер\w*\s+(?:ci|тест|сборк)", r"\bзел[её]н\w*\s+(?:ci|тест|сборк)",
                  r"\bci\b", r"\blint\b", r"\bюнит[-\s]?тест", r"\bпроверить\s+main"]},
    {"id": "routine_order", "level": "routine",
     "title": "порядок шагов и очерёдность",
     "patterns": [r"\bпорядок\s+(?:шаг|работ|задач)", r"\bочер[её]дност\w*",
                  r"\bпереставить\s+(?:шаг|пункт)", r"\bпоменять\s+(?:порядок|местами)",
                  r"\bсортировк\w*"]},
    {"id": "routine_rename", "level": "routine",
     "title": "переименование и косметика",
     "patterns": [r"\bпереименова\w*", r"\bдать\s+другое\s+(?:имя|название)",
                  r"\bпоправить\s+назван", r"\bкосметик\w*", r"\bопечатк\w*",
                  r"\bформатирован\w*"]},
    {"id": "routine_push_private", "level": "routine",
     "title": "пуш в приватный репозиторий после проверки секретов",
     "patterns": [r"\bпуш\w*\s+в\s+приватн", r"git\s+push.*приватн",
                  r"\bзапуш\w*.*приватн", r"\bpush\s+в\s+(?:свою|нашу)\s+приватн",
                  r"\bпуш\w*.*после\s+проверки\s+секрет"]},
    # ---------------------------- medium: среднее ----------------------------
    {"id": "medium_spec", "level": "medium",
     "title": "правка ТЗ без смены цели",
     "patterns": [r"\bправк\w*\s+(?:в\s+)?тз", r"\bуточн\w*\s+(?:в\s+)?тз",
                  r"\bдополн\w*\s+(?:в\s+)?тз", r"\bизменить\s+формулировк",
                  r"\bпоправить\s+тз"]},
    {"id": "medium_arch", "level": "medium",
     "title": "обратимый продуктовый или архитектурный выбор",
     "patterns": [r"\bархитектур\w*", r"\bвыбор\s+(?:структур|подход|вариант)",
                  r"\bрефактор\w*", r"\bизменить\s+(?:интерфейс|схем|структур|формат)",
                  r"\bперестроить\b", r"\bдизайн\w*", r"\bмакет\w*", r"\bв[её]рстк\w*"]},
]

_COMPILED = []
for _rule in RULES:
    _COMPILED.append({
        "id": _rule["id"], "level": _rule["level"], "title": _rule["title"],
        "patterns": [re.compile(p, re.IGNORECASE | re.UNICODE) for p in _rule["patterns"]],
        "unless": [re.compile(p, re.IGNORECASE | re.UNICODE)
                   for p in (_rule.get("unless") or [])],
    })

_ID_RE = re.compile(r"\b(?:t_[0-9a-fA-F]{3,}|q_[0-9A-Za-z_-]{2,}|d_[0-9A-Za-z_-]{2,}"
                     r"|ns_[0-9A-Za-z_-]{1,}|ap_[0-9A-Za-z_-]{1,})\b")


# ------------------------------------------------------------------ утилиты ---

def _now() -> int:
    return int(time.time())


def _clip(text, limit: int = 240) -> str:
    value = " ".join(str(text or "").split())
    if len(value) <= limit:
        return value
    return value[: max(1, limit - 1)].rstrip() + "…"


def _room_id(room) -> str:
    if isinstance(room, dict):
        return str(room.get("id") or room.get("room_id") or "")
    return str(room or "")


def clean_title(text, limit: int = 160) -> str:
    """Заголовок для видимого текста: сырые id заменяются словом «пункт»."""
    value = _ID_RE.sub("пункт", " ".join(str(text or "").split()))
    return _clip(value, limit)


def rank(level) -> int:
    return RANK.get(str(level or "").strip().lower(), 1)


def level_label(level) -> str:
    return LEVEL_RU.get(str(level or "").strip().lower(), "среднее")


def label_of(level) -> str:
    return level_label(level)


def allowed_rank(trust_level) -> int:
    """Максимальный ранг важности, который решает руководитель на уровне 0…4."""
    try:
        value = int(trust_level)
    except (TypeError, ValueError):
        value = DEFAULT_TRUST
    value = max(0, min(4, value))
    return int(ALLOWED_RANK.get(value, 1))


def normalize_level(value) -> int:
    """Уровень доверия 0…4; мусор → умолчание 2 («Простое и среднее»)."""
    if isinstance(value, bool) or value is None or value == "":
        return DEFAULT_TRUST
    try:
        number = int(value)
    except (TypeError, ValueError):
        return DEFAULT_TRUST
    if number < 0 or number > 4:
        return DEFAULT_TRUST
    return number


def room_level(room) -> int:
    if isinstance(room, dict) and "decision_trust" in room:
        return normalize_level(room.get("decision_trust"))
    return DEFAULT_TRUST


def trust_level(room, rec=None) -> int:
    """Действующий уровень доверия: переопределение задачи сильнее комнаты."""
    if isinstance(rec, dict) and rec.get("decision_trust") is not None \
            and rec.get("decision_trust") != "":
        return normalize_level(rec.get("decision_trust"))
    return room_level(room)


def level_info(level, rule_id: str, why: str) -> dict:
    lvl = str(level or "medium").lower()
    if lvl not in RANK:
        lvl = "medium"
    return {"level": lvl, "label": LEVEL_RU[lvl], "rule_id": str(rule_id or ""),
            "why": _clip(why, 260)}


# ------------------------------------------------------------- классификация ---

def _item_text(kind: str, item: dict) -> str:
    parts = []
    for key in ("text", "title", "description", "command", "what", "instruction",
                "reason", "block_reason", "blocked_reason", "note", "context"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            parts.append(value.strip())
    if kind == "approval":
        linked = item.get("card_title")
        if linked:
            parts.append(str(linked))
    q = item.get("question")
    if isinstance(q, dict):
        for key in ("text", "why"):
            if isinstance(q.get(key), str) and q.get(key).strip():
                parts.append(q[key].strip())
    return " \n ".join(dict.fromkeys(parts))


def _options(item: dict) -> list:
    raw = item.get("options")
    return [o for o in raw if isinstance(o, dict) and (o.get("label") or o.get("text"))] \
        if isinstance(raw, list) else []


def recommendation_of(item: dict) -> tuple[str, str]:
    """``(текст рекомендации, option_id)`` — из recommendation/options/proposed_answers."""
    q = item if isinstance(item, dict) else {}
    proposed = q.get("proposed_answers")
    rows = proposed if isinstance(proposed, list) and proposed else []
    if not rows:
        try:
            try:
                from . import approval_gate as agate
            except ImportError:  # pragma: no cover
                import approval_gate as agate  # type: ignore
            rows = agate.proposed_answers(q)
        except Exception:  # noqa: BLE001 - таблица важнее
            rows = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if row.get("generated"):
            continue          # авто-предложенные «Да/Нет» — не рекомендация руководителя
        if row.get("recommended") and str(row.get("kind") or "") != "discretion":
            text = str(row.get("text") or "").strip()
            if text and "на ваше усмотрение" not in text.lower():
                return text, str(row.get("option_id") or "")
    options = _options(q)
    rec_text = str(q.get("recommendation") or "").strip()
    for option in options:
        if option.get("recommended"):
            return str(option.get("label") or option.get("text") or "").strip(), \
                str(option.get("id") or "")
    if rec_text and "на ваше усмотрение" not in rec_text.lower():
        for option in options:
            label = str(option.get("label") or option.get("text") or "").strip()
            if label and (label.lower() in rec_text.lower() or rec_text.lower() in label.lower()):
                return label, str(option.get("id") or "")
        return rec_text, ""
    return "", ""


def has_options_without_recommendation(item: dict) -> bool:
    q = item if isinstance(item, dict) else {}
    text = _item_text("question", q).lower()
    try:
        try:
            from . import question_gate as gate
        except ImportError:  # pragma: no cover
            import question_gate as gate  # type: ignore
        yes_no = gate.is_yes_no_question(text)
    except Exception:  # noqa: BLE001
        yes_no = False
    options = _options(q)
    proposed = q.get("proposed_answers") if isinstance(q.get("proposed_answers"), list) else []
    choice_count = len(options) or len([r for r in proposed if isinstance(r, dict)
                                        and not r.get("generated")
                                        and str(r.get("kind") or "") != "discretion"
                                        and "на ваше усмотрение" not in str(r.get("text") or "").lower()])
    if choice_count <= 1:
        # «Да/нет» без вариантов и открытый вопрос — не выбор из нескольких;
        # рекомендация для них берётся из proposed_answers/recommendation.
        return False
    return not recommendation_of(q)[0]


def classify(kind: str, item: dict, detail: dict | None = None) -> dict:
    """Уровень важности пункта — детерминированно, с правилом и «почему»."""
    kind = str(kind or "").strip().lower()
    item = item if isinstance(item, dict) else {}
    text = _item_text(kind, item)
    low = text.lower()

    for rule in _COMPILED:
        for pattern in rule["patterns"]:
            found = pattern.search(text)
            if not found:
                continue
            if any(u.search(text) for u in rule["unless"]):
                continue
            why = "правило «%s»: в тексте есть «%s»" % (rule["title"], _clip(found.group(0), 60))
            return level_info(rule["level"], rule["id"], why)

    # Разрешение: смотрим на класс команды (без LLM), как в автономии профилей.
    if kind == "approval":
        command = str(item.get("command") or item.get("description") or item.get("title") or "")
        pattern_key = str(item.get("pattern_key") or "")
        floor = bool(item.get("floor"))
        try:
            try:
                from . import autonomy as autonomy_mod
            except ImportError:  # pragma: no cover
                import autonomy as autonomy_mod  # type: ignore
            severity = autonomy_mod.severity_of(pattern_key, command, floor)
        except Exception:  # noqa: BLE001
            severity = "critical" if floor else ""
        if floor or severity == "critical":
            return level_info("critical", "critical_approval_command",
                              "команда в разрешении — разрушительная или наружу "
                              "(класс Hermes), поэтому необратимо")
        if severity == "routine" and command:
            return level_info("routine", "routine_approval_command",
                              "разрешение на техническую команду (запуск скрипта/чтение)")

    # Варианты и рекомендации — по правилу владельца.
    options = _options(item)
    recommendation, _option_id = recommendation_of(item)
    proposed = item.get("proposed_answers") if isinstance(item.get("proposed_answers"), list) else []
    choice_rows = [r for r in proposed if isinstance(r, dict)
                   and not r.get("generated")
                   and str(r.get("kind") or "") != "discretion"
                   and "на ваше усмотрение" not in str(r.get("text") or "").lower()]
    has_choice = bool(options) or bool(choice_rows) or has_options_without_recommendation(item)

    if kind == "question" and has_choice and not recommendation:
        return level_info("medium", "medium_choice_no_rec",
                          "вариантов несколько, а рекомендации нет — выбор не рутинный")
    if recommendation and has_choice:
        return level_info("routine", "routine_choice_recommended",
                          "есть помеченная рекомендация — выбор по ней технический "
                          "(«%s»)" % _clip(recommendation, 80))
    if recommendation and kind == "question":
        return level_info("routine", "routine_choice_recommended",
                          "у вопроса есть рекомендация — ответ по ней («%s»)"
                          % _clip(recommendation, 80))

    # Тип пункта: без явных признаков — среднее (лучше спросить лишнего).
    why = "правила не нашли признаков риска — по умолчанию «среднее» (лучше спросить лишнего)"
    return level_info("medium", "medium_default", why)


# ------------------------------------------------------ детерминированный ответ ---

def deterministic_decision(kind: str, item: dict, detail: dict | None = None) -> dict | None:
    """Однозначное решение для пункта без нейронки или ``None`` (нужна рекомендация)."""
    kind = str(kind or "").strip().lower()
    item = item if isinstance(item, dict) else {}
    if kind == "step":
        return {"decision": "agree", "decision_label": "Согласен",
                "decision_text": DECISION_LABELS["step"]}
    if kind == "decision":
        return {"decision": "accept", "decision_label": "Принять",
                "decision_text": DECISION_LABELS["decision"]}
    if kind == "approval":
        if item.get("actionable") is False or item.get("floor"):
            return None
        actions = [str((a or {}).get("id") or "") if isinstance(a, dict) else str(a or "")
                   for a in (item.get("actions") or [])]
        if actions and "once" not in actions and "always" not in actions:
            return None
        return {"decision": "once", "decision_label": "Разрешить один раз",
                "decision_text": DECISION_LABELS["approval"]}
    if kind == "question":
        text, option_id = recommendation_of(item)
        if not text:
            return None
        if "на ваше усмотрение" in text.lower():
            return None
        return {"decision": "answer", "decision_label": "Ответ: " + _clip(text, 80),
                "decision_text": text, "answer_text": text, "option_id": option_id}
    return None


# ------------------------------------------------------------- состояние ---

def state_path(cfg, room_id) -> Path:
    return Path(getattr(cfg, "state_dir")) / str(room_id or "_") / STATE_FILE


def _empty_state() -> dict:
    return {"version": 1, "requests": {}, "events": {}}


_STATE_SIGS: dict = {}


def _digest(data: dict) -> str:
    body = {k: v for k, v in (data or {}).items() if k != "updated_at"}
    return hashlib.sha1(json.dumps(body, ensure_ascii=False, sort_keys=True,
                                   default=str).encode("utf-8")).hexdigest()


def read_state(cfg, room_id) -> dict:
    if cfg is None or not room_id:
        return _empty_state()
    path = state_path(cfg, room_id)
    try:
        data = sf.read_json(path, {})
    except Exception:  # noqa: BLE001
        return _empty_state()
    if not isinstance(data, dict):
        return _empty_state()
    if not isinstance(data.get("requests"), dict):
        data["requests"] = {}
    if not isinstance(data.get("events"), dict):
        data["events"] = {}
    _STATE_SIGS[str(path)] = _digest(data)
    return data


def _write_state(cfg, room_id, state: dict) -> bool:
    if cfg is None or not room_id:
        return False
    path = state_path(cfg, room_id)
    data = dict(state or {})
    data["version"] = 1
    key = str(path)
    if _STATE_SIGS.get(key) == _digest(data) and path.is_file():
        return False
    data["updated_at"] = _now()
    path.parent.mkdir(parents=True, exist_ok=True)
    with sf.lock_for(path):
        sf.write_json_atomic(path, data)
    _STATE_SIGS[key] = _digest(data)
    return True


def _req_state(state: dict, rid: str) -> dict:
    rooms = state.setdefault("requests", {})
    req = rooms.get(str(rid))
    if not isinstance(req, dict):
        req = {}
        rooms[str(rid)] = req
    for key, default in (("decisions", {}), ("undone", {}), ("queue", {})):
        if not isinstance(req.get(key), type(default)):
            req[key] = default
    return req


def _journal(cfg, room_id, text: str, *, root_id: str = "", actor: str = ACTOR) -> None:
    """Строка в журнал комнаты (``journal.jsonl``) — формат как у надзора."""
    try:
        path = Path(getattr(cfg, "state_dir")) / str(room_id or "_") / LOG_NAME
        with sf.lock_for(path):
            number = 0
            for event in sf.read_jsonl(path):
                ident = str(event.get("id") or "")
                if ident.startswith("j_") and ident[2:].isdigit():
                    number = max(number, int(ident[2:]))
            sf.append_jsonl(path, {"id": "j_%04d" % (number + 1), "room": str(room_id or ""),
                                   "at": _now(), "kind": "leader_auto", "actor": actor,
                                   "root_id": str(root_id or ""),
                                   "text": " ".join(str(text or "").split())[:600]})
    except Exception:  # noqa: BLE001 - журнал вторичен
        pass


def _event(state: dict, rid: str, now: int, text: str, task_id: str = "") -> None:
    bucket = state.setdefault("events", {}).setdefault(str(rid), [])
    bucket.append({"at": int(now), "kind": "leader_auto", "task_id": str(task_id or rid),
                   "actor": ACTOR, "text": " ".join(str(text or "").split())[:400]})
    if len(bucket) > 80:
        del bucket[:-80]


def _time_text(at) -> str:
    try:
        moment = int(at or 0)
    except (TypeError, ValueError):
        moment = 0
    if moment <= 0:
        return ""
    return time.strftime("%d.%m в %H:%M", time.localtime(moment))


def _key(kind: str, ident: str) -> str:
    return "%s|%s" % (kind, ident)


# ------------------------------------------------------------- применение политики ---

def _open_questions(detail: dict) -> list[dict]:
    rows = detail.get("questions_open")
    if not isinstance(rows, list) or not rows:
        rows = detail.get("open_questions")
    out = []
    for q in rows or []:
        if not isinstance(q, dict) or not q.get("id"):
            continue
        if q.get("answered") or q.get("dismissed") or q.get("gate_hidden") \
                or q.get("auto_confirmed") or q.get("duplicate_of"):
            continue
        state = str(q.get("answer_state") or q.get("state") or "open").lower()
        if state in ("answered", "dismissed", "postponed", "replied_text", "applied",
                     "sent", "received", "no_change"):
            continue
        out.append(q)
    return out


def _open_steps(detail: dict) -> list[dict]:
    out = []
    for step in detail.get("next_steps") or []:
        if not isinstance(step, dict) or not step.get("id"):
            continue
        if step.get("done") or step.get("auto_confirmed") or step.get("gate_hidden") \
                or step.get("gate_duplicate"):
            continue
        state = str(step.get("state") or "open").lower()
        if state not in ("open", "asked", ""):
            continue
        out.append(step)
    return out


def _open_decisions(detail: dict) -> list[dict]:
    out = []
    for d in detail.get("decisions") or []:
        if not isinstance(d, dict) or not d.get("id"):
            continue
        if d.get("echo") or d.get("duplicate_of") or d.get("gate_hidden") \
                or d.get("auto_confirmed"):
            continue
        status = str(d.get("status") or "proposed").lower()
        if status not in ("proposed", "discuss"):
            continue
        if d.get("open") is False:
            continue
        out.append(d)
    return out


def _open_approvals(detail: dict) -> list[dict]:
    out = []
    for a in detail.get("approvals") or []:
        if not isinstance(a, dict) or not a.get("id"):
            continue
        if str(a.get("state") or "").lower() != "pending":
            continue
        if a.get("actionable") is False or a.get("gate_hidden"):
            continue
        out.append(a)
    return out


def _blocked_nodes(detail: dict) -> list[dict]:
    out = []
    seen = set()
    for node in detail.get("tree") or []:
        if not isinstance(node, dict) or str(node.get("status") or "") != "blocked":
            continue
        if node.get("supervision_closed") or node.get("hold"):
            continue
        cid = str(node.get("id") or "")
        if cid and cid not in seen:
            seen.add(cid)
            out.append({"kind": "blocked", "id": cid, "item": node,
                        "text": " ".join(str(node.get("title") or "").split()) +
                                " " + " ".join(str(node.get("summary_md") or "")[:400].split())})
    for sub in detail.get("subtasks") or []:
        if not isinstance(sub, dict) or not isinstance(sub.get("blocked"), dict):
            continue
        cid = str(sub.get("id") or "")
        if not cid or cid in seen or sub.get("supervision_closed"):
            continue
        seen.add(cid)
        blocked = sub.get("blocked") or {}
        out.append({"kind": "blocked", "id": cid, "item": sub,
                    "text": " ".join(str(sub.get("title") or "").split()) + " "
                            + str(blocked.get("reason") or "")})
    return out


def _classify_item(kind: str, item: dict, detail: dict) -> dict:
    return classify(kind, item, detail)


def _apply_record(kind: str, item: dict, record: dict) -> None:
    """Применить сохранённое решение руководителя к пункту (вид как у владельца)."""
    at = int(record.get("at") or 0)
    decision = str(record.get("decision") or "").lower()
    item["leader_auto"] = True
    item["leader_auto_at"] = at
    item["leader_auto_decision"] = decision
    item["leader_auto_label"] = str(record.get("decision_label") or
                                    DECISION_LABELS.get(kind, "решено руководителем"))
    item["leader_auto_rule"] = str(record.get("rule_id") or "")
    item["leader_auto_why"] = str(record.get("why") or "")
    item["actor"] = ACTOR
    item["needs_you"] = False
    item["needs_answer"] = False
    if kind == "step":
        item["state"] = "answered"
        item["state_label"] = "согласовано руководителем (авто)"
        item["user_action"] = {"kind": "agree", "at": at or None, "text": None,
                               "label": "Согласен", "actor": ACTOR}
        item["user_action_label"] = "согласовано"
        item["user_action_at"] = at or None
        item["consent_at"] = at or None
        item["reaction_label"] = "решено руководителем (авто)"
        item["can_agree"] = False
        item["can_drop"] = False
    elif kind == "decision":
        item["status"] = "accepted"
        item["status_label"] = "принято руководителем (авто)"
        item["status_hint"] = str(record.get("decision_text") or DECISION_LABELS["decision"])
        item["open"] = False
        item["needs_answer"] = False
        item["can_accept"] = False
        item["can_reject"] = False
        item["can_discuss"] = False
        item["answer_action"] = "accept"
        item["answered_at"] = at or None
        item["answer_text"] = str(record.get("decision_text") or DECISION_LABELS["decision"])
    elif kind == "approval":
        item["state"] = "granted_once"
        item["state_label"] = "разрешено руководителем (авто, один раз)"
        item["actionable"] = False
        item["actions"] = []
        item["decided_at"] = at or None
        item["decision_note"] = "решено автоматически от имени руководителя"
    elif kind == "question":
        text = str(record.get("answer_text") or record.get("decision_text") or "").strip()
        item["answered"] = True
        item["answer"] = text
        item["answer_text"] = text
        item["answered_at"] = at or None
        item["answer_state"] = "answered"
        item["answer_label"] = "отвечено руководителем (авто)"
        item["needs_answer"] = False
        item["gate_hidden"] = True
        item["leader_answer_text"] = text
    item["actions"] = []


def _remove_question(detail: dict, qid: str) -> None:
    for key in ("questions_open", "open_questions", "questions"):
        rows = detail.get(key)
        if isinstance(rows, list):
            detail[key] = [x for x in rows
                           if not (isinstance(x, dict) and str(x.get("id") or "") == qid)]
    summary = detail.get("questions_summary")
    if isinstance(summary, dict):
        rows = detail.get("questions_open")
        if not isinstance(rows, list) or not rows:
            rows = detail.get("open_questions")
        if isinstance(rows, list):
            summary["open"] = len(rows)
            summary["blocking"] = len([q for q in rows
                                       if isinstance(q, dict) and q.get("blocking")])


def _queue_body(room: dict, rid: str, detail: dict, items: list[dict]) -> str:
    """Минимальный контекст для руководителя: пункт, рекомендация/варианты, 3 строки."""
    title = clean_title(detail.get("title") or detail.get("title_short") or rid, 120)
    lines = ["Задача «%s». Реши пункт за владельца — одним кодом решения из списка." % title,
             "Ответь ТОЛЬКО кодом (без рассуждений): например `agree` или `accept`.", ""]
    for idx, item in enumerate(items, 1):
        lines.append("%d) %s: %s" % (idx, item.get("kind_label") or item.get("kind") or "пункт",
                                    clean_title(item.get("title") or item.get("id") or "", 120)))
        opts = item.get("options") or []
        if opts:
            lines.append("   Варианты: " + "; ".join(
                "%s%s" % (str(o.get("id") or ""), " = " + str(o.get("label") or o.get("text") or ""))
                for o in opts if isinstance(o, dict))[:400])
        if item.get("recommendation"):
            lines.append("   Рекомендация: " + _clip(item.get("recommendation"), 160))
        lines.append("   Почему этот уровень: " + _clip(item.get("why"), 200))
        lines.append("   Коды: " + ", ".join(QUEUE_CODES.get(str(item.get("kind")), ["answer"])))
    return "\n".join(lines)


def _queue_signature(items: list[dict]) -> str:
    payload = json.dumps([[str(i.get("kind") or ""), str(i.get("id") or ""),
                           str(i.get("level") or "")] for i in items],
                         ensure_ascii=False, sort_keys=True)
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]


def apply_policy(cfg, room, rid: str, detail: dict, rec: dict | None = None,
                 now: int | None = None, card_creator=None) -> dict:
    """Наложить шкалу доверия на деталь задачи (вызывается на чтении, до stale.decorate).

    Классифицирует все видимые пункты, применяет сохранённые/новые автоматические
    решения руководителя (actor=leader_auto), ставит неоднозначные в очередь
    «Решить за владельца», отдаёт прозрачные списки ``leader_decided_items`` /
    ``leader_auto_queue`` и события в ``timeline``. В доску и профили Hermes не
    пишет; карточка очереди создаётся только переданным ``card_creator`` и только
    когда ``autorun_policy`` разрешает (в песочнице доставка выключена).
    """
    if not isinstance(detail, dict):
        return {}
    now = int(time.time() if now is None else now)
    rid = str(rid or detail.get("id") or detail.get("root_id") or "")
    room = room if isinstance(room, dict) else {"id": _room_id(room)}
    room_id = _id_of(room)
    task_override = rec.get("decision_trust") if isinstance(rec, dict) else None
    effective = trust_level(room, rec if isinstance(rec, dict) else None)
    limit_rank = allowed_rank(effective)
    state = read_state(cfg, room_id) if (cfg is not None and room_id) else _empty_state()
    req = _req_state(state, rid)
    decisions = req["decisions"]
    undone = req["undone"]

    classified = []
    leader_rows: list[dict] = []
    queue_items: list[dict] = []
    frozen = bool(detail.get("accepted") or detail.get("archived"))

    def handle(kind: str, item: dict) -> None:
        ident = str(item.get("id") or "")
        if not ident:
            return
        info = _classify_item(kind, item, detail)
        item["importance"] = info
        item["importance_label"] = info["label"]
        classified.append({"kind": kind, "id": ident, "level": info["level"]})
        key = _key(kind, ident)
        if frozen:
            return
        if key in undone:
            item["importance_undone"] = True
            item["review_state"] = "пересмотреть"
            item["review_label"] = "пересмотреть"
            return
        # Согласие владельца уже было, но руководитель не ответил — не решаем
        # автоматически снова (иначе шаг возвращался бы по кругу); метка важности
        # уже стоит, пункт остаётся владельцу.
        if kind == "step" and item.get("returned_no_reply"):
            return
        level = info["level"]
        if level == SAFETY_FLOOR or RANKS_SAFE(level) > limit_rank:
            return
        decision = deterministic_decision(kind, item, detail)
        if decision is None:
            if not has_options_without_recommendation(item):
                # открытый вопрос без вариантов — не рутина и не очередь:
                # остаётся владельцу (уровень medium, метка важности уже стоит).
                return
            # Неоднозначно: не рутина → medium и очередь руководителю-агенту.
            if info["level"] == "routine":
                info = level_info("medium", "medium_choice_no_rec",
                                  "однозначного ответа по правилам нет — выбор не рутинный")
                item["importance"] = info
                item["importance_label"] = info["label"]
                classified[-1]["level"] = "medium"
            item["leader_queue"] = True
            item["needs_you"] = False
            item["needs_answer"] = False
            if kind == "question":
                _remove_question(detail, ident)
            queue_items.append({
                "kind": kind, "kind_label": _kind_label(kind), "id": ident,
                "title": clean_title(item.get("text") or item.get("title")
                                     or item.get("description") or item.get("id"), 140),
                "level": info["level"], "level_label": info["label"],
                "why": info["why"], "rule_id": info["rule_id"],
                "options": _options(item),
                "recommendation": recommendation_of(item)[0],
                "explain": item.get("explain") if isinstance(item.get("explain"), dict) else {},
                "codes": list(QUEUE_CODES.get(kind, ["answer"])),
            })
            return
        record = decisions.get(key)
        if not isinstance(record, dict):
            record = {
                "kind": kind, "id": ident, "at": now, "actor": ACTOR,
                "decision": decision["decision"],
                "decision_label": decision.get("decision_label") or DECISION_LABELS.get(kind),
                "decision_text": decision.get("decision_text") or "",
                "answer_text": decision.get("answer_text") or "",
                "option_id": decision.get("option_id") or "",
                "rule_id": info["rule_id"], "why": info["why"], "level": info["level"],
                "level_label": info["label"],
                "title": clean_title(item.get("text") or item.get("title")
                                     or item.get("description") or item.get("id"), 160),
                "task_title": clean_title(detail.get("title") or detail.get("title_short")
                                          or rid, 120),
            }
            decisions[key] = record
            text = "Решил руководитель (авто): %s «%s» — %s [%s]" % (
                _kind_label(kind), record["title"], record["decision_label"], info["why"])
            _event(state, rid, now, text)
            _journal(cfg, room_id, text, root_id=rid)
        _apply_record(kind, item, record)
        if kind == "question":
            _remove_question(detail, ident)
        leader_rows.append(record)

    if not frozen:
        for q in _open_questions(detail):
            handle("question", q)
        for step in _open_steps(detail):
            handle("step", step)
        for d in _open_decisions(detail):
            handle("decision", d)
        for a in _open_approvals(detail):
            handle("approval", a)
        # Блокировки: только классификация (решение по карточке — не авто).
        for row in detail.get("blocked_waiting") or []:
            if isinstance(row, dict) and row.get("card_id"):
                info = classify("blocked", row, detail)
                row["importance"] = info
                row["importance_label"] = info["label"]
                classified.append({"kind": "blocked", "id": str(row.get("card_id")),
                                   "level": info["level"]})
        seen_blocked = {str(x.get("id")) for x in classified if x.get("kind") == "blocked"}
        for node in detail.get("tree") or []:
            if not isinstance(node, dict) or str(node.get("status") or "") != "blocked":
                continue
            cid = str(node.get("id") or "")
            if not cid or node.get("supervision_closed") or node.get("hold"):
                continue
            info = classify("blocked", node, detail)
            node["importance"] = info
            node["importance_label"] = info["label"]
            if cid not in seen_blocked:
                seen_blocked.add(cid)
                classified.append({"kind": "blocked", "id": cid, "level": info["level"]})
        for sub in detail.get("subtasks") or []:
            if not isinstance(sub, dict) or not isinstance(sub.get("blocked"), dict):
                continue
            cid = str(sub.get("id") or "")
            if not cid or cid in seen_blocked or sub.get("supervision_closed"):
                continue
            info = classify("blocked", sub, detail)
            sub["importance"] = info
            sub["importance_label"] = info["label"]
            classified.append({"kind": "blocked", "id": cid, "level": info["level"]})
        # Плашки лимитов/действий (K5) — тоже пункты блока: метка важности им.
        for key in ("limits", "needs_you_items", "needs_you_list"):
            rows = detail.get(key)
            if not isinstance(rows, list):
                continue
            for row in rows:
                if not isinstance(row, dict):
                    continue
                if row.get("importance") and isinstance(row.get("importance"), dict):
                    continue
                info = classify("blocked", row, detail)
                row["importance"] = info
                row["importance_label"] = info["label"]
                classified.append({"kind": "blocked",
                                   "id": str(row.get("id") or row.get("card_id") or ""),
                                   "level": info["level"]})

        # Очередь неоднозначных: одна карточка «Решить за владельца: …» на задачу.
        queue_state = req.get("queue") if isinstance(req.get("queue"), dict) else {}
        signature = _queue_signature(queue_items) if queue_items else ""
        if queue_items:
            same = str(queue_state.get("signature") or "") == signature
            queue_state["items"] = queue_items
            queue_state["at"] = int(queue_state.get("at") or now) if same else now
            queue_state["signature"] = signature
            queue_state["card_id"] = str(queue_state.get("card_id") or "") if same else ""
            if not same or not queue_state.get("card_id"):
                queue_state["policy"] = ""
                created_id = ""
                allowed, policy_why = True, "ok"
                policy = None
                if card_creator is not None:
                    try:
                        try:
                            from . import autorun_policy as policy_mod
                        except ImportError:  # pragma: no cover
                            import autorun_policy as policy_mod  # type: ignore
                        policy = policy_mod
                        allowed, policy_why = policy_mod.may_autorun(
                            cfg, room, rid, "leader_decision", detail=detail, now=now)
                    except Exception:  # noqa: BLE001 - политика вторична
                        allowed, policy_why = True, "ok"
                    if allowed:
                        leader = str(room.get("orchestrator") or "").strip()
                        title = "Решить за владельца: " + clean_title(
                            queue_items[0].get("title") or detail.get("title") or rid, 80)
                        try:
                            created_id = str(card_creator(
                                title, _queue_body(room, rid, detail, queue_items),
                                "leader-decision-%s-%s" % (rid, signature)) or "")
                        except Exception:  # noqa: BLE001 - карточка не создалась
                            created_id = ""
                        if created_id:
                            try:
                                policy.record(cfg, room, rid, "leader_decision",
                                              detail=detail, now=now)
                            except Exception:  # noqa: BLE001
                                pass
                queue_state["card_id"] = created_id or queue_state.get("card_id") or ""
                queue_state["policy"] = policy_why if not queue_state["card_id"] else "ok"
            req["queue"] = queue_state
        elif queue_state and (queue_state.get("items") or queue_state.get("signature")
                              or queue_state.get("card_id") or queue_state.get("policy")):
            # W42: пустая очередь с прежним ``at`` — уже каноническая запись.
            # Раньше сюда попадало любое непустое словарь-состояние, и чтение
            # переписывало importance.json с новым ``at`` на каждом GET: mtime
            # менялся → отпечаток read_cache менялся → «Сегодня» пересобиралась
            # заново на каждом запросе (тёплый ответ 3,4 с вместо 0,01 с).
            req["queue"] = {"at": now, "items": [], "signature": "", "card_id": "", "policy": ""}

    # --- прозрачный список «Решил руководитель (N)» ---------------------------
    leader_list = []
    for key, record in decisions.items():
        if not isinstance(record, dict):
            continue
        if str(record.get("kind") or "") + "|" + str(record.get("id") or "") != key:
            continue
        leader_list.append({
            "kind": str(record.get("kind") or ""),
            "kind_label": _kind_label(record.get("kind")),
            "id": str(record.get("id") or ""),
            "title": clean_title(record.get("title") or record.get("id"), 160),
            "decision": str(record.get("decision") or ""),
            "decision_label": str(record.get("decision_label") or ""),
            "decision_text": str(record.get("answer_text") or record.get("decision_text") or ""),
            "rule_id": str(record.get("rule_id") or ""),
            "why": str(record.get("why") or ""),
            "level": str(record.get("level") or "medium"),
            "level_label": level_label(record.get("level")),
            "at": int(record.get("at") or 0),
            "time_text": _time_text(record.get("at")),
            "actor": ACTOR,
            "undo": {"action": "leader_undo",
                     "target": {"kind": str(record.get("kind") or ""),
                                "id": str(record.get("id") or "")}},
        })
    leader_list.sort(key=lambda row: -int(row.get("at") or 0))

    queue_view = []
    queue_state = req.get("queue") if isinstance(req.get("queue"), dict) else {}
    for row in queue_state.get("items") or []:
        if isinstance(row, dict) and row:
            queue_view.append(dict(row))

    # события — в хронологию задачи
    timeline = detail.get("timeline")
    events = state.get("events", {}).get(rid) or []
    if isinstance(timeline, list) and events:
        existing = {(str(e.get("kind") or ""), int(e.get("at") or 0), str(e.get("text") or ""))
                    for e in timeline if isinstance(e, dict)}
        added = False
        for event in events:
            mark = ("leader_auto", int(event.get("at") or 0), str(event.get("text") or ""))
            if mark in existing:
                continue
            timeline.append({"at": mark[1], "kind": "leader_auto",
                             "task_id": str(event.get("task_id") or rid),
                             "actor": ACTOR, "text": str(event.get("text") or "")})
            added = True
        if added:
            timeline.sort(key=lambda e: (int((e or {}).get("at") or 0)
                                         if isinstance(e, dict) else 0))

    by_level = {k: 0 for k in LEVELS}
    for row in classified:
        by_level[row["level"]] = by_level.get(row["level"], 0) + 1
    summary = {
        "room_level": room_level(room),
        "task_level": normalize_level(task_override) if task_override not in (None, "") else None,
        "effective_level": effective,
        "level_label": TRUST_LABELS.get(effective, TRUST_LABELS[DEFAULT_TRUST]),
        "allowed_rank": limit_rank,
        "allowed_levels": [lvl for lvl in LEVELS if rank(lvl) <= limit_rank],
        "safety_floor": SAFETY_FLOOR,
        "by_level": by_level,
        "classified": len(classified),
        "leader_decided": len(leader_list),
        "leader_queue": len(queue_view),
        "owner": 0,
    }
    detail["importance_summary"] = summary
    detail["leader_decided_items"] = leader_list
    detail["leader_decided_count"] = len(leader_list)
    detail["leader_auto_queue"] = {
        "at": int(queue_state.get("at") or 0),
        "card_id": str(queue_state.get("card_id") or ""),
        "signature": str(queue_state.get("signature") or ""),
        "policy": str(queue_state.get("policy") or ""),
        "items": queue_view,
        "count": len(queue_view),
    }
    detail["leader_queue_count"] = len(queue_view)
    detail["decision_trust"] = {
        "room": room_level(room),
        "task": normalize_level(task_override) if task_override not in (None, "") else None,
        "effective": effective,
        "label": TRUST_LABELS.get(effective, ""),
        "hint": TRUST_HINTS.get(effective, ""),
        "floor": SAFETY_FLOOR,
        "levels": [
            {"level": n, "label": TRUST_LABELS[n], "hint": TRUST_HINTS[n],
             "allowed": [lvl for lvl in LEVELS if rank(lvl) <= allowed_rank(n) and lvl != SAFETY_FLOOR]}
            for n in TRUST_LEVELS
        ],
        "criteria": [
            {"level": lvl, "label": LEVEL_RU[lvl], "hint": LEVEL_HINT[lvl]} for lvl in LEVELS
        ],
    }
    if cfg is not None and room_id:
        _write_state(cfg, room_id, state)
    else:
        # без хранилища (чистые юнит-тесты на словарях) состояние не сохраняем
        pass
    return summary


def RANKS_SAFE(level) -> int:
    return RANK.get(str(level or "").strip().lower(), 1)


def _kind_label(kind) -> str:
    return {"step": "Шаг", "decision": "Решение", "approval": "Разрешение",
            "question": "Вопрос", "blocked": "Блокировка"}.get(str(kind or "").lower(), "Пункт")


def _id_of(room) -> str:
    if isinstance(room, dict):
        return str(room.get("id") or room.get("room_id") or "")
    return str(room or "")


# ------------------------------------------------------------------- undo ---

def undo(cfg, room, rid: str, kind: str, ident: str, now: int | None = None) -> dict:
    """«Изменить»: вернуть пункт владельцу со статусом «пересмотреть»."""
    now = int(time.time() if now is None else now)
    room = room if isinstance(room, dict) else {"id": _id_of(room)}
    room_id = _id_of(room)
    kind = str(kind or "").strip().lower()
    ident = str(ident or "").strip()
    if not kind or not ident:
        raise ValueError("Нужны kind и id пункта")
    state = read_state(cfg, room_id)
    req = _req_state(state, rid)
    key = _key(kind, ident)
    record = req["decisions"].pop(key, None) if isinstance(req["decisions"], dict) else None
    req["undone"][key] = {"at": now, "by": "owner"}
    # убрать из очереди, если пункт там был
    queue = req.get("queue") if isinstance(req.get("queue"), dict) else {}
    items = [x for x in (queue.get("items") or [])
             if not (isinstance(x, dict) and str(x.get("kind") or "") == kind
                     and str(x.get("id") or "") == ident)]
    if isinstance(queue, dict):
        queue["items"] = items
        queue["signature"] = _queue_signature(items) if items else ""
        if not items:
            queue["card_id"] = ""
        req["queue"] = queue
    title = clean_title((record or {}).get("title") or ident, 120)
    text = "Возвращено владельцу для пересмотра: %s «%s» (решение руководителя отменено)" % (
        _kind_label(kind), title)
    _event(state, rid, now, text)
    _journal(cfg, room_id, text, root_id=rid, actor="owner")
    _write_state(cfg, room_id, state)
    return {"ok": True, "action": "leader_undo", "restored": True,
            "target": {"kind": kind, "id": ident},
            "review_state": "пересмотреть",
            "message": "Пункт возвращён вам — статус «пересмотреть»."}


# ------------------------------------------------------------------ просмотр ---

def _preview_items(detail: dict) -> list[dict]:
    rows = []
    for q in _open_questions(detail):
        rows.append(("question", q, clean_title(q.get("text") or q.get("title") or "", 120)))
    for s in _open_steps(detail):
        rows.append(("step", s, clean_title(s.get("text") or s.get("title") or "", 120)))
    for d in _open_decisions(detail):
        rows.append(("decision", d, clean_title(d.get("text") or d.get("title") or "", 120)))
    for a in _open_approvals(detail):
        rows.append(("approval", a, clean_title(a.get("description") or a.get("title")
                                                 or a.get("command") or "", 120)))
    for idx, node in enumerate(_blocked_nodes(detail)):
        rows.append(("blocked", node["item"], clean_title(node.get("text") or node.get("id"), 120)))
    return rows


def preview_detail(detail: dict, room_lvl: int | None = None) -> dict:
    """Числа «что попадёт к вам / что решит руководитель» по открытым пунктам детали."""
    detail = detail if isinstance(detail, dict) else {}
    base_level = normalize_level(room_lvl) if room_lvl is not None else DEFAULT_TRUST
    rows = _preview_items(detail)
    levels = []
    for lvl in TRUST_LEVELS:
        limit = allowed_rank(lvl)
        owner = leader = queue = 0
        owner_samples: list[str] = []
        leader_samples: list[str] = []
        for kind, item, title in rows:
            info = classify(kind, item, detail)
            # Блокировки карточек не решаются автоматически (ответ по карточке —
            # штатным путём владельца); в примерах они всегда «останутся вам».
            if info["level"] == SAFETY_FLOOR or kind == "blocked" \
                    or rank(info["level"]) > limit:
                owner += 1
                if len(owner_samples) < 4:
                    owner_samples.append(title or _kind_label(kind))
                continue
            if deterministic_decision(kind, item, detail) is not None:
                leader += 1
                if len(leader_samples) < 4:
                    leader_samples.append(title or _kind_label(kind))
            else:
                queue += 1
        levels.append({"level": lvl, "label": TRUST_LABELS[lvl], "hint": TRUST_HINTS[lvl],
                       "owner": owner, "leader": leader, "queue": queue,
                       "owner_samples": owner_samples, "leader_samples": leader_samples})
    return {"total": len(rows), "current": base_level,
            "levels": levels,
            "criteria": [{"level": lvl, "label": LEVEL_RU[lvl], "hint": LEVEL_HINT[lvl]}
                         for lvl in LEVELS],
            "safety_floor": SAFETY_FLOOR,
            "note": "Числа — по открытым пунктам задач комнаты (последние задачи). "
                    "Необратимое (critical) всегда остаётся у владельца."}


def preview_counts(detail: dict) -> dict:
    """Классификация открытых пунктов детали: ``{уровень: сколько}`` (для отчётов)."""
    detail = detail if isinstance(detail, dict) else {}
    counts = {lvl: 0 for lvl in LEVELS}
    rows = []
    for kind, item, title in _preview_items(detail):
        info = classify(kind, item, detail)
        counts[info["level"]] = counts.get(info["level"], 0) + 1
        rows.append({"kind": kind, "id": str(item.get("id") or ""), "title": title,
                     "level": info["level"], "rule_id": info["rule_id"],
                     "why": info["why"],
                     "deterministic": deterministic_decision(kind, item, detail) is not None})
    return {"counts": counts, "total": len(rows), "items": rows}


def finalize(detail: dict) -> dict:
    """После ``stale.decorate``: владельцу — только реально ждущие его пункты."""
    if not isinstance(detail, dict):
        return {}
    summary = detail.get("importance_summary")
    if not isinstance(summary, dict):
        summary = {}
        detail["importance_summary"] = summary
    counter = detail.get("needs_you_count")
    owner = int(counter.get("total") or 0) if isinstance(counter, dict) else 0
    summary["owner"] = owner
    summary["leader_decided"] = int(detail.get("leader_decided_count") or 0)
    summary["leader_queue"] = int(detail.get("leader_queue_count") or 0)
    summary["leader_total"] = summary["leader_decided"] + summary["leader_queue"]
    return summary


__all__ = ["LEVELS", "RANK", "LEVEL_RU", "LEVEL_HINT", "TRUST_LEVELS", "DEFAULT_TRUST",
           "TRUST_LABELS", "TRUST_HINTS", "ALLOWED_RANK", "SAFETY_FLOOR", "ACTOR",
           "STATE_FILE", "RULES", "classify", "deterministic_decision", "recommendation_of",
           "has_options_without_recommendation", "trust_level", "room_level", "allowed_rank",
           "normalize_level", "level_info", "level_label", "label_of", "clean_title",
           "apply_policy", "undo", "preview_detail", "preview_counts", "finalize",
           "read_state", "state_path", "DECISION_LABELS", "QUEUE_CODES"]
