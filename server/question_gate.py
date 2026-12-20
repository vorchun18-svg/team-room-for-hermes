"""Привратник вопросов (волна 38, K3: Д119 + Д101).

Единая система оценки вопросов БЕЗ вызова моделей:

* :func:`assess` — проверка ДО показа вопроса владельцу: понятность
  (самодостаточность), дубль по смыслу (открытый или уже отвеченный вопрос
  задачи/проекта), актуальность (ответ уже есть в сообщениях/ответах/
  решениях). Нормализация текста, лёгкий русский стемминг, множество значимых
  терм, Жаккар и косинус по символьным триграммам; порог настраивается
  (``data/state/<room>/question_gate.json`` → ``settings`` или переменная
  ``TEAMROOM_QUESTION_GATE_THRESHOLD``). Причины каждого решения пишутся в
  ``question_gate_log.jsonl``.
* :func:`reassess` — переоценка открытых вопросов после события (сообщение
  владельца, ответ, новая версия ТЗ/свода): вопрос сопоставляется с частями
  текста (предложения/абзацы). Уверенное совпадение — авто-закрытие
  (``questions_closed_auto``), сомнительное — ``suggest_close`` («похоже,
  ответ уже дан — закрыть?»).
* :func:`attach` — наложение на деталь задачи: ``questions_open``,
  ``questions_closed_auto``, ``questions_returned`` и новые счётчики
  ``questions_summary``. Старые поля (``open_questions``, ``questions_repeat``)
  не ломаются.
* :func:`reopen` / :func:`confirm_close` — кнопки «вернуть» и «закрыть».

Связи дублей хранятся в состоянии комнаты (``question_gate.json``), а не в
доске: новый вопрос-дубль не создаётся, у основного растут ``linked`` и
``asks_count``; при ответе владельца ответ-комментарий уходит каждой
привязанной карточке (штатный ``engine_write.act(..., 'comment')``).
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import re
import time
from collections import Counter
from functools import lru_cache
from pathlib import Path

try:  # пакетный и «плоский» импорт (python server/app.py)
    from . import statefiles as sf
except ImportError:  # pragma: no cover
    import statefiles as sf  # type: ignore

# --------------------------------------------------------------- константы ---

GATE_FILE = "question_gate.json"
LOG_FILE = "question_gate_log.jsonl"

DEFAULT_MIN_TEXT = 20          # знаков «сути» вопроса (настраивается)
DEFAULT_THRESHOLD = 0.45       # порог сходства для дубля
DEFAULT_SUGGEST_THRESHOLD = 0.30
DEFAULT_CONFIDENT_THRESHOLD = 0.52
MAX_TEXT = 300                 # как в контракте вопросов

#: состояния, в которых вопрос уже НЕ ждёт ответа
_NOT_WAITING = ("dismissed", "postponed", "answered", "applied", "no_change",
                "received", "sent", "replied_text")

#: слова, которые есть почти в каждом вопросе и темой не являются
_STOP = frozenset("""
и в во не что он на я с со как а то все она так его но да ты к у же вы за бы по
только ее мне было вот от меня еще нет о из ему теперь когда даже ну вдруг ли
если или ни быть был него до вас нибудь опять уж вам ведь там потом себя ничего
ей может они тут где есть надо ней для мы те их чем была сам чтоб без будто чего
раз тоже себе под будет ж тогда кто этот того потому этого какой совсем ним
здесь этом один почти мой тем чтобы нее сейчас были куда зачем всех никогда можно
при наконец два об другой хоть после над больше тот через эти нас про всего них
какая много разве скажу три эту моя впрочем хорошо свою этой перед иногда лучше
чуть том нельзя такой им более всегда конечно всю между это эта эти этих тех то
есть если уж уже также тоже только лишь даже именно просто очень совсем этот
которая которые который которых которое которое чей чья чье чьи его ее их свой своя
свое свои нужно нужен нужна нужны важно стоит будет будем буду будешь такой
данный данная данное данные текущий сейчас теперь также также
""".split())

#: частые русские окончания (лёгкий стемминг)
_RU_ENDINGS = ("иями", "ями", "ами", "ыми", "ими", "иях", "ях", "ах", "ого", "его",
               "ому", "ему", "ых", "их", "ую", "юю", "ая", "яя", "ое", "ее", "ые",
               "ие", "ой", "ей", "ий", "ый", "ов", "ев", "ам", "ям", "ом", "ем",
               "ум", "ю", "у", "а", "я", "о", "е", "ы", "и", "ь", "ть", "тся",
               "ться")

#: смысловые канонизации (одно слово — одна основа): «принять»/«согласен»/
#: «подтверждаю» — это согласие, а не разные темы.
_CANON = (
    (re.compile(r"\b(?:прин(?:ять|има\w*|имет\w*)|соглас\w*|одобр\w*|подтверд\w*|"
                r"соглаш\w*)\b", re.IGNORECASE), " approve "),
    (re.compile(r"\b(?:отклон\w*|отказ\w*|запрет\w*)\b", re.IGNORECASE), " reject "),
    (re.compile(r"\b(?:не\s+соглас\w*)\b", re.IGNORECASE), " reject "),
    (re.compile(r"\b(?:не\s+знаю|затрудняюсь\w*|не\s+уверен\w*|неизвестно)\b",
                re.IGNORECASE), " unknown "),
    # действия-корни: «удалить/удалять», «вызывать/вызываем» — одна тема
    (re.compile(r"\bудал\w*", re.IGNORECASE), " deleteop "),
    (re.compile(r"\b(?:вызыв\w*|вызыва\w*)", re.IGNORECASE), " callop "),
    (re.compile(r"\b(?:слив\w*|слить)", re.IGNORECASE), " mergeop "),
    (re.compile(r"\b(?:почин\w*|чинить|чиним)", re.IGNORECASE), " fixop "),
)

#: служебные слова темы: одни они не подтверждают «это ответ на ЭТОТ вопрос»
_GENERIC_TOPIC = frozenset(("пунк", "план", "вопро", "задач", "тема", "решен",
                             "ответ", "дело", "слово", "форм", "резул"))

#: «зачем нужен ответ» — поле why или явная фраза в тексте
_WHY_CUE = re.compile(
    r"(чтобы|зачем|для\s+чего|от\s+этого\s+зависит|зависит\s+от|нужно\s+для|"
    r"нужен\s+для|понадобится|без\s+этого|иначе|потому\s+что|для\s+того\s+чтобы|"
    r"это\s+нужно|надо\s+для)", re.IGNORECASE)

#: отсылки вместо сути: «см. свод», «см. выше», «как в п. 3»
_VAGUE_RE = re.compile(
    r"(?:см\.?\s*(?:свод|выше|ниже|п\.?\s*\d|пункт|раздел|таблиц|файл|тз|примеч)|"
    r"смотри\s+(?:свод|выше|ниже)|смотр\w*\s+(?:в\s+)?свод|"
    r"как\s+в\s+п\.?\s*\d|как\s+выше|как\s+ниже|"
    r"в\s+своде\s+(?:сказано|указано|написано)|по\s+своду|из\s+свода|"
    r"см\.\s*[а-яa-z])", re.IGNORECASE)

#: признаки ответа в сообщении владельца
_ANSWER_CUE = re.compile(
    r"\b(?:да|нет|ага|конечно|согласен|согласна|принимаю|подтверждаю|"
    r"реши\s+сам|решай\s+сам|делай|сделай|готово|установлен\w*|сделано|"
    r"принято|учтено)\b",
    re.IGNORECASE)

#: вопрос «да/нет»: подтверждение, удаление, установка и т. п. (не любой «?»)
_YES_NO_START = re.compile(
    r"^\s*(?:подтверд|одобр|прин|соглас|удал|снять|снима|устан|вызыва|почин|"
    r"чинить|стоит|можно|нужно|делать|сделать|запуск|запуст|создат|включ|"
    r"выключ|открыт|закрыт|оставить|менять|проверять|отправ|перенес|перенос)",
    re.IGNORECASE)
_YES_NO_RE = re.compile(
    r"(?:\bли\b|\bда\s*/\s*нет\b|\bсогласны\b|\bподтверждаете\b|\bодобряете\b)",
    re.IGNORECASE)
#: вопросительные слова: если они есть, вопрос не «да/нет»
_QUESTION_WORD_RE = re.compile(
    r"\b(?:как|какой|какая|какое|какие|каком|какую|каких|когда|где|куда|откуда|"
    r"сколько|что|чем|почему|зачем|кто|кого|кому|чей|чья|каким)\b", re.IGNORECASE)

#: явное согласие/отказ владельца (нужно для блокирующих и «да/нет» вопросов)
_EXPLICIT_ANSWER_CUE = re.compile(
    r"(?<![0-9a-zа-я])(?:да|нет|ага|конечно|соглас(?:ен|на|ны)|принима(?:ю|ем)|"
    r"подтвержда(?:ю|ем)|одобря(?:ю|ем)|разреша(?:ю|ем)|запреща(?:ю|ем)|"
    r"отклоня(?:ю|ем)|отказыва(?:юсь|емся|ю)|делай|сделай|делаем|"
    r"реши\s+сам|решай\s+сам|реш[её]н[оа]?|решили|готово|принято|учтено|"
    r"можно|нельзя|не\s+соглас(?:ен|на|ны)|не\s+надо|не\s+нужно|не\s+делай|"
    r"не\s+вызыва\w*|не\s+удаля\w*|не\s+слива\w*|не\s+став\w*)(?![\w])",
    re.IGNORECASE)


def is_yes_no_question(text) -> bool:
    """Вопрос «да/нет»: подтвердить/удалить/... или короткий без «как/что»."""
    value = str(text or "").strip()
    if not value:
        return False
    if _YES_NO_START.search(value) or _YES_NO_RE.search(value):
        return True
    if " или " in value.lower() or "или" in value.lower().split():
        return False                      # выбор варианта — не «да/нет»
    if value.endswith("?") and not _QUESTION_WORD_RE.search(value) and len(value) <= 120:
        return True
    return False

#: служебные сообщения владельца (это не свободный ответ, а отметка действия)
_OWNER_SKIP = ("[михаил · закрыто", "[михаил · решение", "[михаил · ответ на вопрос",
               "[михаил · реакция", "[михаил · пояснение", "[михаил · отложено")

_QID_RE = re.compile(r"\bq_[A-Za-z0-9_]{2,40}\b")


# --------------------------------------------------------------- утилиты ---

def _now() -> int:
    return int(time.time())


def _clip(text, limit: int = 200) -> str:
    value = " ".join(str(text or "").split())
    if len(value) <= limit:
        return value
    cut = value[: max(1, limit - 1)]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" ,;:—-\u2026") + "\u2026"


def _room_id(room) -> str:
    if isinstance(room, dict):
        return str(room.get("id") or room.get("room_id") or "")
    return str(room or "")


@lru_cache(maxsize=8192)
def _normalize_cached(text: str) -> str:
    value = text.lower().replace("ё", "е")
    value = re.sub(r"[^\w\s]", " ", value, flags=re.UNICODE)
    return re.sub(r"\s+", " ", value).strip()


def normalize(text) -> str:
    """Нижний регистр, ё→е, пунктуация → пробел, лишние пробелы долой."""
    return _normalize_cached(str(text or ""))


def _canonical(value: str) -> str:
    out = " " + value + " "
    for pattern, replacement in _CANON:
        out = pattern.sub(" " + replacement.strip() + " ", out)
    return re.sub(r"\s+", " ", out).strip()


@lru_cache(maxsize=8192)
def _stem(word: str) -> str:
    """Лёгкая основа русского слова (до двух снятий окончания, затем 5 знаков)."""
    w = word
    if len(w) > 4 and w.endswith("ец"):
        w = w[:-2] + "ц"
    for _ in range(2):
        changed = False
        for ending in _RU_ENDINGS:
            if len(w) - len(ending) >= 3 and w.endswith(ending):
                w = w[:-len(ending)]
                changed = True
                break
        if not changed:
            break
    return w[:5] if len(w) > 5 else w


@lru_cache(maxsize=8192)
def _terms_cached(text: str) -> frozenset:
    value = _canonical(_normalize_cached(text))
    out: set = set()
    for word in re.findall(r"[0-9a-zа-я]+", value):
        if word in _STOP or len(word) < 3:
            continue
        if word.isdigit() and len(word) < 3:
            continue
        out.add(_stem(word))
    return frozenset(out)


def terms(text) -> set:
    """Множество значимых основ текста (стоп-слова и короткие слова отброшены)."""
    return set(_terms_cached(str(text or "")))


@lru_cache(maxsize=8192)
def _trigrams(text: str) -> Counter:
    value = _normalize_cached(text)
    padded = " " + value + " "
    return Counter(padded[i:i + 3] for i in range(max(0, len(padded) - 2)))


def trigram_cosine(left, right) -> float:
    """Косинус по символьным триграммам (устойчив к перестановке слов и падежам)."""
    a, b = _trigrams(left), _trigrams(right)
    if not a or not b:
        return 0.0
    dot = sum(count * b[key] for key, count in a.items() if key in b)
    na = math.sqrt(sum(v * v for v in a.values()))
    nb = math.sqrt(sum(v * v for v in b.values()))
    return dot / (na * nb) if na and nb else 0.0


def jaccard(left, right) -> float:
    """Жаккар по множествам значимых терм (принимает строки или множества)."""
    a = left if isinstance(left, set) else terms(left)
    b = right if isinstance(right, set) else terms(right)
    if not a or not b:
        return 0.0
    return len(a & b) / float(len(a | b))


def similarity_detail(left, right) -> dict:
    """Подробная оценка сходства: термины, Жаккар, триграммы, покрытие."""
    a, b = terms(left), terms(right)
    shared = a & b
    union = a | b
    jac = len(shared) / float(len(union)) if union else 0.0
    smaller = min(len(a), len(b))
    coverage = len(shared) / float(smaller) if smaller else 0.0
    cos = trigram_cosine(left, right)
    # Термы важнее триграмм: 0.45*покрытие + 0.30*Жаккар + 0.25*косинус
    combined = 0.45 * coverage + 0.30 * jac + 0.25 * cos
    score = max(jac, cos, combined)
    return {"score": round(score, 4), "jaccard": round(jac, 4),
            "cosine": round(cos, 4), "coverage": round(coverage, 4),
            "shared": sorted(shared), "terms_left": len(a), "terms_right": len(b),
            "reasons": [
                "общих основ: %d (Жаккар %.2f, покрытие %.2f, триграммы %.2f)"
                % (len(shared), jac, coverage, cos)]}


def _legacy_conflict(left: str, right: str) -> bool:
    """Противоположный смысл/разный тип вопроса — склеивать нельзя.

    Числа-детали (номер версии, HTTP 402, «60 из 61») в привратнике не считаем
    признаком противоположного вопроса: они часто встречаются в пересказе той же
    темы. Остальные признаки (бесплатно/платно, до/после, карта/наличные, месяц,
    отрицание) и тип вопроса (срок/статус) — по-прежнему разные вопросы.
    """
    try:
        try:
            from . import questions as qmod
        except ImportError:  # pragma: no cover
            import questions as qmod  # type: ignore
        if qmod.question_kind_conflict(left, right):
            return True
        lp, rp = qmod.polarity(left), qmod.polarity(right)
        if bool(lp.get("neg")) != bool(rp.get("neg")):
            return True
        for group in (set(lp) & set(rp)) - {"neg", "numbers"}:
            if not (lp[group] & rp[group]):
                return True
        return False
    except Exception:  # noqa: BLE001 - правило важнее, но не обязано быть
        return False


def _legacy_same(left: str, right: str) -> bool:
    """Проверенное старое правило темы ответа (осторожное, с полярностью)."""
    try:
        try:
            from . import questions as qmod
        except ImportError:  # pragma: no cover
            import questions as qmod  # type: ignore
        return bool(qmod.same_answer_topic(left, right))
    except Exception:  # noqa: BLE001
        return False


def _text_key(text) -> str:
    value = normalize(text)
    value = re.sub(r"[^0-9a-zа-я ]", "", value)
    return re.sub(r"\s+", " ", value).strip()


def same_question(left, right, threshold: float | None = None) -> tuple[bool, dict]:
    """Один и тот же вопрос по смыслу? ``(да/нет, подробности)``."""
    left_text, right_text = str(left or ""), str(right or "")
    detail = similarity_detail(left_text, right_text)
    thr = float(DEFAULT_THRESHOLD if threshold is None else threshold)
    if not normalize(left_text) or not normalize(right_text):
        return False, detail
    if _legacy_conflict(left_text, right_text):
        detail["reasons"].append("разный смысл/тип вопроса — не дубль")
        return False, detail
    if _text_key(left_text) and _text_key(left_text) == _text_key(right_text):
        detail["reasons"].append("дословный текст")
        return True, detail
    if _legacy_same(left_text, right_text):
        detail["reasons"].append("правило темы (старое) совпало")
        return True, detail
    score = float(detail["score"])
    shared = len(detail["shared"])
    if score >= thr and (shared >= 3 or (shared >= 2 and detail["coverage"] >= 0.8)):
        detail["reasons"].append("сходство %.2f ≥ порога %.2f" % (score, thr))
        return True, detail
    if score >= thr + 0.10 and shared >= 2:
        detail["reasons"].append("сходство %.2f ≥ усиленного порога %.2f" % (score, thr + 0.10))
        return True, detail
    detail["reasons"].append("сходство %.2f ниже порога %.2f" % (score, thr))
    return False, detail


def _qtext(question) -> str:
    if not isinstance(question, dict):
        return str(question or "")
    return str(question.get("text") or question.get("text_raw") or "").strip()


_TASK_ID_RE = re.compile(r"\bt_[0-9a-fA-F]{6,16}\b")


def _blocked_cards_map(detail) -> dict:
    """{id: title} заблокированных карточек, которые правда ждут человека."""
    out: dict = {}
    if not isinstance(detail, dict):
        return out
    for node in detail.get("tree") or []:
        if not isinstance(node, dict) or str(node.get("status") or "") != "blocked":
            continue
        hold = node.get("hold")
        if isinstance(hold, dict) and (hold.get("by") == "guard" or hold.get("auto") is True):
            continue
        cid = str(node.get("id") or "").strip()
        if cid:
            out[cid] = str(node.get("title") or cid)
    for sub in detail.get("subtasks") or []:
        if not isinstance(sub, dict) or not isinstance(sub.get("blocked"), dict):
            continue
        cid = str(sub.get("id") or "").strip()
        if cid and cid not in out:
            out[cid] = str(sub.get("title") or cid)
    return out


def _blocked_ids_from_context(context) -> set:
    ctx = context if isinstance(context, dict) else {}
    ids: set = set()
    raw = ctx.get("blocked_cards") or ctx.get("blocked_ids") or []
    if isinstance(raw, dict):
        ids.update(str(k) for k in raw.keys() if k)
    elif isinstance(raw, (list, tuple, set, frozenset)):
        ids.update(str(x) for x in raw if x)
    if isinstance(ctx.get("detail"), dict):
        ids.update(_blocked_cards_map(ctx["detail"]).keys())
    return ids


def _question_blocked_id(question, blocked_ids, links=None) -> str:
    """id связанной заблокированной карточки (или ''): card_id, привязки, текст."""
    if not blocked_ids:
        return ""
    q = question if isinstance(question, dict) else {}
    want: set = set()
    cid = str(q.get("card_id") or "").strip()
    if cid:
        want.add(cid)
    for link in links or []:
        if isinstance(link, dict):
            lid = str(link.get("card_id") or link.get("id") or "").strip()
            if lid:
                want.add(lid)
    text = " ".join(str(q.get(k) or "") for k in ("text", "text_raw", "context", "why"))
    want.update(_TASK_ID_RE.findall(text))
    for bid in want:
        if bid in blocked_ids:
            return bid
    return ""


def related_blocked(question, detail, links=None):
    """Связанная заблокированная карточка вопроса → ``{id, title}`` или None."""
    blocked = _blocked_cards_map(detail)
    if not blocked:
        return None
    bid = _question_blocked_id(question, set(blocked.keys()), links)
    if not bid:
        return None
    return {"id": bid, "title": blocked.get(bid) or bid}


def _is_owner_event(ev) -> bool:
    """Событие — текст владельца как ответ (а не свод/ТЗ/решение/агент)."""
    kind = str(ev.get("kind") or "message").strip().lower()
    if kind not in ("message", "answer"):
        return False
    author = str(ev.get("author") or ev.get("author_kind") or "").strip().lower()
    if author and author not in ("mikhail", "owner", "михаил", "mikhail (владелец)"):
        return False
    if ev.get("from_agent") or ev.get("agent"):
        return False
    return True


def _false_auto_close(entry) -> bool:
    """Старое автозакрытие по своду/ТЗ — не ответ владельца, вернуть вопрос."""
    if not isinstance(entry, dict):
        return False
    reason = str(entry.get("reason") or "")
    if reason in ("answer_in_svod", "answer_in_spec"):
        return True
    closed_by = entry.get("closed_by") if isinstance(entry.get("closed_by"), dict) else {}
    eid = str(closed_by.get("message_id") or closed_by.get("answer_id") or "")
    return eid.startswith("svod-") or eid.startswith("spec-")


def _is_waiting(question: dict) -> bool:
    if not isinstance(question, dict):
        return False
    if question.get("answered") or question.get("dismissed"):
        return False
    state = str(question.get("answer_state") or question.get("state") or "open").lower()
    return state not in _NOT_WAITING


def _answer_of(question: dict) -> str:
    if not isinstance(question, dict):
        return ""
    if question.get("answer"):
        return str(question.get("answer"))
    closed = question.get("closed_by_answer")
    if isinstance(closed, dict):
        return str(closed.get("text") or "")
    return ""


def _unknown_answer(text) -> bool:
    value = normalize(text)
    if not value:
        return False
    if "unknown" in terms(text):
        return True
    return bool(re.match(r"^(?:пока\s+)?не\s+зна", value))


def clear_check(question, settings: dict | None = None) -> tuple[bool, list]:
    """Понятность вопроса: суть, «зачем», без отсылок «см. свод/выше»."""
    settings = settings if isinstance(settings, dict) else {}
    q = question if isinstance(question, dict) else {"text": question}
    min_text = int(settings.get("min_text") or DEFAULT_MIN_TEXT)
    text = _qtext(q)
    clean = normalize(text)
    issues: list[str] = []
    if len(clean) < min_text:
        issues.append("Слишком коротко (%d знаков): непонятно, о чём вопрос — нужно не меньше %d"
                      % (len(clean), min_text))
    why = " ".join(str(q.get("why") or "").split())
    if not why and not _WHY_CUE.search(text):
        issues.append("Не сказано, зачем нужен ответ: добавьте поле why или фразу "
                      "«зачем это нужно»")
    vague = _VAGUE_RE.search(text)
    if vague:
        issues.append("Ссылка «%s» вместо сути: вопрос должен читаться без свода и "
                      "других мест" % _clip(vague.group(0), 60))
    return (not issues), issues


# --------------------------------------------------------------- настройки ---

def state_path(cfg, room_id) -> Path:
    return Path(getattr(cfg, "state_dir")) / str(room_id or "_") / GATE_FILE


def log_path(cfg, room_id) -> Path:
    return Path(getattr(cfg, "state_dir")) / str(room_id or "_") / LOG_FILE


def _empty_state() -> dict:
    return {"version": 1, "settings": {}, "requests": {}}


_STATE_SIGS: dict = {}


def _state_digest(data: dict) -> str:
    """Отпечаток содержимого состояния без служебного ``updated_at``."""
    body = {key: value for key, value in (data or {}).items() if key != "updated_at"}
    return hashlib.sha1(json.dumps(body, ensure_ascii=False, sort_keys=True,
                                   default=str).encode("utf-8")).hexdigest()


def read_state(cfg, room_id) -> dict:
    if cfg is None or not room_id:
        return _empty_state()
    path = state_path(cfg, room_id)
    try:
        data = sf.read_json(path, {})
    except Exception:  # noqa: BLE001 - состояние вторично для чтения
        return _empty_state()
    if not isinstance(data, dict):
        return _empty_state()
    data.setdefault("version", 1)
    data.setdefault("settings", {})
    if not isinstance(data.get("requests"), dict):
        data["requests"] = {}
    _STATE_SIGS[str(path)] = _state_digest(data)
    return data


def _write_state(cfg, room_id, state: dict) -> bool:
    """Записать состояние, только если оно изменилось (чтение не пишет на диск)."""
    if cfg is None or not room_id:
        return False
    path = state_path(cfg, room_id)
    data = dict(state or {})
    data["version"] = int(data.get("version") or 1)
    key = str(path)
    if _STATE_SIGS.get(key) == _state_digest(data) and path.is_file():
        return False
    data["updated_at"] = _now()
    with sf.lock_for(path):
        sf.write_json_atomic(path, data)
    _STATE_SIGS[key] = _state_digest(data)
    return True


def _ensure_req(state: dict, rid: str) -> dict:
    requests = state.setdefault("requests", {})
    req = requests.get(rid)
    if not isinstance(req, dict):
        req = {}
        requests[rid] = req
    for key, default in (("questions", {}), ("links", {}), ("closed_auto", {}),
                          ("suggest_close", {}), ("returned", {}), ("reopened", {}),
                          ("duplicates", {}), ("delivered", []), ("consent_undo", {})):
        if not isinstance(req.get(key), default.__class__):
            req[key] = default
    return req


def get_settings(cfg, room=None, state: dict | None = None, overrides: dict | None = None) -> dict:
    """Настройки привратника: умолчания ← файл комнаты ← переменные среды ← вызов."""
    out = {"threshold": DEFAULT_THRESHOLD, "suggest_threshold": DEFAULT_SUGGEST_THRESHOLD,
           "confident_threshold": DEFAULT_CONFIDENT_THRESHOLD, "min_text": DEFAULT_MIN_TEXT}
    room_id = _room_id(room)
    st = state if isinstance(state, dict) else (read_state(cfg, room_id) if (cfg is not None and room_id) else {})
    stored = st.get("settings") if isinstance(st, dict) else None
    if isinstance(stored, dict):
        for key in list(out):
            if stored.get(key) is not None:
                try:
                    out[key] = float(stored[key]) if key != "min_text" else int(stored[key])
                except (TypeError, ValueError):
                    pass
    env_map = {"threshold": "TEAMROOM_QUESTION_GATE_THRESHOLD",
               "suggest_threshold": "TEAMROOM_QUESTION_GATE_SUGGEST",
               "confident_threshold": "TEAMROOM_QUESTION_GATE_CONFIDENT",
               "min_text": "TEAMROOM_QUESTION_GATE_MIN_TEXT"}
    for key, env_name in env_map.items():
        raw = os.environ.get(env_name)
        if raw in (None, ""):
            continue
        try:
            out[key] = float(raw) if key != "min_text" else int(raw)
        except (TypeError, ValueError):
            pass
    if isinstance(overrides, dict):
        for key, value in overrides.items():
            if key in out and value is not None:
                try:
                    out[key] = float(value) if key != "min_text" else int(value)
                except (TypeError, ValueError):
                    pass
    return out


def set_settings(cfg, room, **values) -> dict:
    """Сохранить порог/минимум комнаты (настраиваемость из API/тестов)."""
    room_id = _room_id(room)
    if cfg is None or not room_id:
        return get_settings(cfg, room, overrides=values)
    state = read_state(cfg, room_id)
    settings = dict(state.get("settings") or {})
    for key in ("threshold", "suggest_threshold", "confident_threshold", "min_text"):
        if values.get(key) is not None:
            try:
                settings[key] = float(values[key]) if key != "min_text" else int(values[key])
            except (TypeError, ValueError):
                continue
    state["settings"] = settings
    _write_state(cfg, room_id, state)
    return get_settings(cfg, room_id, state=state)


def log_decision(cfg, room_id, record: dict) -> None:
    """Строка «почему такое решение» в ``question_gate_log.jsonl`` (ошибки не всплывают)."""
    if cfg is None or not room_id:
        return
    entry = dict(record or {})
    entry["at"] = int(entry.get("at") or _now())
    try:
        path = log_path(cfg, room_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        sf.append_jsonl(path, entry)
    except Exception:  # noqa: BLE001 - журнал причин вторичен
        pass


# ------------------------------------------------------- сопоставление с ответом ---

def split_chunks(text) -> list:
    """Части текста события: абзацы, предложения и окна из двух предложений."""
    raw = str(text or "")
    if not raw.strip():
        return []
    out: list = []
    seen: set = set()

    def add(value: str) -> None:
        value = " ".join(value.split())
        if len(value) < 2 or value in seen:
            return
        seen.add(value)
        out.append(value)

    for para in re.split(r"\n+", raw):
        para = para.strip()
        if not para:
            continue
        add(para)
        sentences = [s.strip() for s in re.split(r"(?<=[.!?…])\s+", para) if s.strip()]
        for sentence in sentences:
            add(sentence)
        for index in range(len(sentences) - 1):
            add(sentences[index] + " " + sentences[index + 1])
    return out


def _is_question_chunk(chunk: str) -> bool:
    """Кусок — сам вопрос (а не ответ): заканчивается «?» и без признака ответа."""
    return chunk.rstrip().endswith("?") and not _ANSWER_CUE.search(chunk)


def match_answer(question, event_text, settings: dict | None = None, qid: str = "") -> dict | None:
    """Сопоставить вопрос с частью текста события.

    Возвращает ``{level: confident|suggest, score, excerpt, reasons}`` или None.
    БЕЗ моделей: значимые основы + Жаккар/триграммы + признаки согласия/ответа.
    """
    settings = settings if isinstance(settings, dict) else {}
    qtext = _qtext(question) if isinstance(question, dict) else str(question or "")
    text = str(event_text or "")
    if not qtext.strip() or not text.strip():
        return None
    if qid and re.search(r"(?<![\w-])" + re.escape(qid) + r"(?![\w-])", text):
        return {"level": "confident", "score": 1.0, "excerpt": _clip(text, 200),
                "reasons": ["в тексте назван id вопроса %s" % qid]}
    qterms = terms(qtext)
    if not qterms:
        return None
    confident_thr = float(settings.get("confident_threshold") or DEFAULT_CONFIDENT_THRESHOLD)
    suggest_thr = float(settings.get("suggest_threshold") or DEFAULT_SUGGEST_THRESHOLD)
    ynn = is_yes_no_question(qtext)
    blocking = bool(isinstance(question, dict) and question.get("blocking"))
    strict = bool(ynn or blocking)      # нужно явное «да/нет» + тема
    best: dict | None = None

    def keep(candidate: dict) -> None:
        nonlocal best
        rank = {"confident": 2, "suggest": 1}
        if best is None or rank[candidate["level"]] > rank[best["level"]] \
                or (candidate["level"] == best["level"] and candidate["score"] > best["score"]):
            best = candidate

    for chunk in split_chunks(text):
        if _unknown_answer(chunk):
            continue
        chunk_terms = terms(chunk)
        if not chunk_terms:
            continue
        shared = qterms & chunk_terms
        if not shared:
            continue
        smaller = min(len(qterms), len(chunk_terms)) or 1
        coverage = len(shared) / float(len(qterms))
        jac = len(shared) / float(len(qterms | chunk_terms))
        cos = trigram_cosine(qtext, chunk)
        sim = max(jac, cos, 0.45 * (len(shared) / float(smaller)) + 0.30 * jac + 0.25 * cos)
        question_like = _is_question_chunk(chunk)
        cue = bool(_ANSWER_CUE.search(chunk))
        explicit = bool(_EXPLICIT_ANSWER_CUE.search(chunk))
        specific = [t for t in shared
                    if t not in _GENERIC_TOPIC and t not in ("appro", "rejec", "unknown")]
        score = 0.0 if question_like else max(sim, 0.5 * coverage + 0.5 * sim)
        reasons = ["часть «%s»: общих основ %d, покрытие %.2f, сходство %.2f"
                   % (_clip(chunk, 60), len(shared), coverage, score)]
        level = ""
        if not question_like:
            if strict:
                # K3/Д119: блокирующие и «да/нет» вопросы закрываются только по
                # явному ответу владельца (тема + да/нет/согласен/...), а цитата
                # или пересказ — максимум подсказка «закрыть?».
                topic_ok = bool(specific)
                if explicit and topic_ok:
                    level = "confident"
                    reasons.append("явный ответ (да/нет) и тема вопроса (%s)"
                                   % ", ".join(specific[:3]))
                elif ((score >= suggest_thr and len(shared) >= 2)
                      or (cue and len(shared) >= 1)
                      or (coverage >= 0.4 and len(shared) >= 1)
                      or (explicit and len(shared) >= 1)):
                    level = "suggest"
                    reasons.append("нужен явный ответ владельца — только подсказка")
            else:
                if ("appro" in shared or "rejec" in shared):
                    if specific:
                        level = "confident"
                        reasons.append("признак согласия/отказа и тема вопроса (%s)"
                                       % ", ".join(specific[:3]))
                if not level and cue and ynn and len(shared) >= 2:
                    level = "confident"
                    reasons.append("явный ответ владельца и тема вопроса")
                elif not level and score >= confident_thr and len(shared) >= 2:
                    level = "confident"
                    reasons.append("уверенное совпадение с ответом")
                elif not level and coverage >= 0.7 and len(shared) >= 2:
                    level = "confident"
                    reasons.append("почти все значимые слова вопроса есть в ответе")
                elif not level and ((score >= suggest_thr and len(shared) >= 2)
                                    or (cue and len(shared) >= 1)
                                    or (coverage >= 0.4 and len(shared) >= 1)):
                    level = "suggest"
        if level:
            candidate = {"level": level, "score": round(float(score), 4),
                         "excerpt": _clip(chunk, 240), "reasons": reasons}
            keep(candidate)
    return best


# --------------------------------------------------------------- состояние ---

def _question_snapshot(question: dict, extra: dict | None = None) -> dict:
    # W42: ``answer_state`` — представление реестра ответов, а не факт доски:
    # на одном и том же вопросе оно разное у пути бэклога и у пути детали
    # («sent»/«received»/«applied»/«open»). В снимок состояния его не кладём,
    # иначе question_gate.json переписывался на каждом чтении (mtime/размер
    # гуляли, состояние не сходилось).
    q = question if isinstance(question, dict) else {}
    row = {
        "id": str(q.get("id") or ""), "text": _qtext(q),
        "text_raw": str(q.get("text_raw") or ""),
        "why": str(q.get("why") or ""), "blocking": bool(q.get("blocking")),
        "source": str(q.get("source") or "card"),
        "answered": bool(q.get("answered")), "answer": str(q.get("answer") or ""),
        "answered_at": q.get("answered_at"),
        "agent": str(q.get("agent") or q.get("from") or ""),
        "card_id": str(q.get("card_id") or ""),
        "asked_at": q.get("asked_at") or q.get("at") or None,
        "seen_at": _now(),
    }
    if isinstance(extra, dict):
        row.update(extra)
    return row


def _provenance(question: dict, detail: dict) -> tuple:
    """(агент, id карточки) вопроса — из полей, дерева или ленты."""
    q = question if isinstance(question, dict) else {}
    agent = str(q.get("agent") or q.get("from") or "").strip()
    card_id = str(q.get("card_id") or "").strip()
    if agent and card_id:
        return agent, card_id
    thread_id = str(q.get("comment_id") or "")
    if thread_id:
        for item in (detail or {}).get("thread") or []:
            if isinstance(item, dict) and str(item.get("id") or "") == thread_id:
                agent = agent or str(item.get("author") or "")
                card_id = card_id or str(item.get("task_id") or "")
                break
    if not (agent and card_id):
        context = str(q.get("context") or "")
        title_match = re.search(r"Из карточки «([^»]{3,160})»", context)
        wanted = title_match.group(1).strip() if title_match else ""
        stack = list((detail or {}).get("tree") or [])
        while stack:
            node = stack.pop(0)
            if not isinstance(node, dict):
                continue
            title = str(node.get("title") or "").strip()
            if title and (wanted and (title == wanted or title in wanted or wanted in title)):
                agent = agent or str(node.get("assignee") or "")
                card_id = card_id or str(node.get("id") or "")
                break
            stack.extend(node.get("children") or [])
    if not agent:
        # вопрос из корневой карточки (или происхождение не распознано) — автор
        # руководитель задачи: берём assignee корня из дерева
        rid = str((detail or {}).get("id") or (detail or {}).get("root_id") or "")
        stack = list((detail or {}).get("tree") or [])
        while stack:
            node = stack.pop(0)
            if not isinstance(node, dict):
                continue
            if card_id and str(node.get("id") or "") == card_id:
                agent = str(node.get("assignee") or "")
                break
            if rid and str(node.get("id") or "") == rid:
                agent = str(node.get("assignee") or "")
                card_id = card_id or rid
                break
            stack.extend(node.get("children") or [])
    if not card_id:
        card_id = str((detail or {}).get("id") or "")
    return agent, card_id


def _owner_events(detail: dict, stored: dict | None) -> list:
    """События-ответы владельца: сообщения из ленты и записи реестра ответов."""
    events: list = []
    seen: set = set()
    for item in (detail or {}).get("thread") or []:
        if not isinstance(item, dict) or item.get("author_kind") != "mikhail":
            continue
        text = str(item.get("text") or "")
        clean = text.strip()
        if not clean or clean.lower().startswith(_OWNER_SKIP):
            continue
        low = clean.lower()
        # служебные уведомления приложения в ленте («[ТЗ и план согласованы] …»,
        # «[Михаил · план согласован] …») — не свободный ответ человека.
        if low.startswith("[") and not low.startswith("[михаил · уточнение]") \
                and not low.startswith("[к пункту:"):
            continue
        if clean.startswith("[Михаил · уточнение]"):
            body = clean.split("]", 1)[1].strip() if "]" in clean else clean
        else:
            body = clean
        if not body or _unknown_answer(body):
            continue
        eid = str(item.get("id") or ("m%d" % int(item.get("at") or 0)))
        if eid in seen:
            continue
        seen.add(eid)
        events.append({"kind": "message", "message_id": eid, "text": body,
                       "at": int(item.get("at") or 0) or None})
    records = stored if isinstance(stored, dict) else {}
    for qid, record in records.items():
        if not isinstance(record, dict):
            continue
        text = str(record.get("text") or "").strip()
        if not text or _unknown_answer(text):
            continue
        if record.get("status") in ("dismissed", "postponed", "waiting_explanation"):
            continue
        if not record.get("answered") and record.get("status") not in ("sent", "applied",
                                                                       "no_change", "received"):
            continue
        eid = str(record.get("answer_id") or qid)
        if eid in seen:
            continue
        seen.add(eid)
        events.append({"kind": "answer", "answer_id": eid, "question_id": str(qid),
                       "text": text, "at": record.get("at") or record.get("answered_at")})
    return events


def _state_question(state: dict, rid: str, qid: str) -> dict:
    req = _ensure_req(state, rid)
    item = req["questions"].get(qid)
    return item if isinstance(item, dict) else {}


# --------------------------------------------------------------- assess ---

def _existing_questions(cfg, room, rid, context: dict | None) -> list:
    ctx = context if isinstance(context, dict) else {}
    out: list = []
    for key in ("questions", "project_questions"):
        for item in ctx.get(key) or []:
            if isinstance(item, dict):
                out.append(item)
    if out:
        return out
    room_id = _room_id(room)
    if cfg is not None and room_id:
        state = read_state(cfg, room_id)
        req = (state.get("requests") or {}).get(rid)
        if isinstance(req, dict):
            for item in (req.get("questions") or {}).values():
                if isinstance(item, dict):
                    out.append(item)
        for other_id, other in (state.get("requests") or {}).items():
            if not isinstance(other, dict):
                continue
            if other_id == rid:
                continue
            # вопросы соседних задач комнаты — только если это явно один проект
            if ctx.get("project") and other.get("project") == ctx.get("project"):
                for item in (other.get("questions") or {}).values():
                    if isinstance(item, dict):
                        out.append(item)
    if not out and cfg is not None and room_id and rid:
        # состояние ещё не наполнено (первый вопрос до чтения детали) — читаем
        # вопросы задачи напрямую из детали (только чтение, без моделей)
        detail = _load_detail(cfg, room, rid)
        for key in ("open_questions", "hidden_duplicate_questions"):
            for item in detail.get(key) or []:
                if isinstance(item, dict):
                    out.append(item)
        if isinstance(ctx, dict) and not ctx.get("messages"):
            stored = None
            try:
                try:
                    from . import registry as reg
                except ImportError:  # pragma: no cover
                    import registry as reg  # type: ignore
                rec = reg.get(cfg, room_id, rid) or {}
                stored = rec.get("answers") if isinstance(rec.get("answers"), dict) else None
            except Exception:  # noqa: BLE001
                stored = None
            ctx["_fallback_messages"] = _owner_events(detail, stored)
    return out


def _answered_record(question: dict, records: dict | None) -> dict | None:
    """Запись реестра ответов по id или дословному тексту (если передана)."""
    if not isinstance(records, dict) or not isinstance(question, dict):
        return None
    qid = str(question.get("id") or "")
    if qid and isinstance(records.get(qid), dict):
        record = records[qid]
        if record.get("answered") or str(record.get("status") or "") in (
                "sent", "applied", "no_change", "received"):
            return record
    return None


def assess(cfg, room, rid, question, context=None, threshold: float | None = None,
           log: bool = True) -> dict:
    """Решение привратника по одному вопросу (без вызова моделей).

    ``verdict``: ``ok`` | ``unclear`` | ``duplicate`` | ``answered``.
    ``duplicate_of`` — id основного вопроса, ``answered_by`` — где уже есть ответ.
    """
    q = dict(question) if isinstance(question, dict) else {"text": str(question or "")}
    ctx = context if isinstance(context, dict) else {}
    room_id = _room_id(room)
    settings = get_settings(cfg, room, overrides=ctx.get("settings"))
    thr = float(threshold) if threshold is not None else float(settings["threshold"])
    qid = str(q.get("id") or "")
    text = _qtext(q)
    reasons: list = []

    clear, issues = clear_check(q, settings)
    if not clear:
        result = {"verdict": "unclear", "issues": list(issues), "duplicate_of": None,
                  "answered_by": None, "clear": False, "clear_issues": list(issues),
                  "score": 0.0, "threshold": thr, "reasons": ["понятность не пройдена"]}
        if log:
            log_decision(cfg, room_id, {"rid": rid, "qid": qid, "verdict": "unclear",
                                        "issues": issues, "reason": result["reasons"]})
        return result

    candidates = _existing_questions(cfg, room, rid, ctx)
    records = ctx.get("answers") if isinstance(ctx.get("answers"), dict) else None
    own_record = _answered_record(q, records)
    best_answered: dict | None = None
    best_dup: dict | None = None

    def consider(candidate: dict, source: str = "question") -> None:
        nonlocal best_answered, best_dup
        if not isinstance(candidate, dict):
            return
        cid = str(candidate.get("id") or "")
        if qid and cid and cid == qid:
            return
        ctext = _qtext(candidate)
        if not ctext:
            return
        answered = bool(candidate.get("answered")) or str(candidate.get("answer_state") or "") in (
            "answered", "applied", "no_change", "received", "replied_text")
        dismissed = bool(candidate.get("dismissed")) or str(candidate.get("answer_state") or "") == "dismissed"
        answer = _answer_of(candidate)
        if answered and answer and not _unknown_answer(answer):
            same, detail = same_question(text, ctext, thr)
            if same:
                score = float(detail.get("score") or 0.0)
                item = {"answer_id": cid or None, "at": candidate.get("answered_at"),
                        "excerpt": _clip(answer, 240), "text": _clip(answer, 240),
                        "source": source, "score": score,
                        "reasons": detail.get("reasons") or []}
                if best_answered is None or score > best_answered["score"]:
                    best_answered = item
            return
        if dismissed and not answered:
            return
        if answered and not answer:
            return
        same, detail = same_question(text, ctext, thr)
        if same:
            score = float(detail.get("score") or 0.0)
            item = {"id": cid or None, "score": score, "reasons": detail.get("reasons") or [],
                    "source": source}
            if best_dup is None or score > best_dup["score"]:
                best_dup = item

    for candidate in candidates:
        consider(candidate)
    if isinstance(records, dict):
        for rec_id, record in records.items():
            if not isinstance(record, dict):
                continue
            if rec_id == qid:
                continue
            answer = str(record.get("text") or "").strip()
            qtext = str(record.get("question_text") or record.get("question") or "").strip()
            if not qtext or not answer or _unknown_answer(answer):
                continue
            if record.get("status") in ("dismissed", "postponed", "waiting_explanation"):
                continue
            if record.get("answered") or record.get("status") in ("sent", "applied", "no_change", "received"):
                consider({"id": str(rec_id), "text": qtext, "answered": True, "answer": answer,
                          "answered_at": record.get("at") or record.get("answered_at"),
                          "answer_state": "answered"}, source="record")

    # ответ уже есть в сообщениях владельца / решениях / ТЗ (контекст)
    events = ctx.get("messages") if isinstance(ctx.get("messages"), list) else ctx.get("_fallback_messages")
    events = events if isinstance(events, list) else []
    blocked_ids_ctx = _blocked_ids_from_context(ctx)
    q_blocked = _question_blocked_id(q, blocked_ids_ctx)
    for event in events:
        if isinstance(event, dict):
            et = str(event.get("text") or event.get("answer") or "")
            eid = event.get("message_id") or event.get("answer_id") or event.get("id") or ""
            kind = str(event.get("kind") or "message")
        else:
            et, eid, kind = str(event or ""), "", "message"
        if not et.strip():
            continue
        if q_blocked:
            continue              # связанная карточка ещё ждёт — не закрывать молча
        found = match_answer(q, et, settings)
        if found and found.get("level") == "confident":
            key = "answer_id" if kind == "answer" or event.get("answer_id") else "message_id"
            answered_by = {key: str(eid or ""), "at": event.get("at"),
                           "excerpt": found.get("excerpt") or "",
                           "reasons": found.get("reasons") or []}
            if best_answered is None or float(found.get("score") or 0) > float(best_answered.get("score") or 0):
                best_answered = dict(answered_by, score=float(found.get("score") or 0),
                                      source="message")
    if own_record is not None and not best_answered:
        # сам вопрос уже отвечен в реестре — не дубль, а answered
        answer = str(own_record.get("text") or "")
        if answer and not _unknown_answer(answer):
            best_answered = {"answer_id": qid, "at": own_record.get("at"),
                             "excerpt": _clip(answer, 240), "score": 1.0,
                             "source": "own_record", "reasons": ["ответ в реестре по этому id"]}

    if best_answered:
        reasons = list(best_answered.get("reasons") or [])
        issues = ["Похожий вопрос уже отвечен: %s"
                  % (best_answered.get("answer_id") or best_answered.get("message_id") or "?")]
        ab: dict = {}
        if best_answered.get("message_id"):
            ab["message_id"] = str(best_answered.get("message_id"))
        if best_answered.get("answer_id"):
            ab["answer_id"] = str(best_answered.get("answer_id"))
        if not (ab.get("message_id") or ab.get("answer_id")):
            ab["answer_id"] = ""
        ab["at"] = best_answered.get("at")
        ab["excerpt"] = best_answered.get("excerpt") or ""
        result = {"verdict": "answered", "issues": issues,
                  "duplicate_of": None, "answered_by": ab,
                  "clear": True, "clear_issues": [], "score": best_answered.get("score") or 0.0,
                  "threshold": thr, "reasons": reasons}
        if log:
            log_decision(cfg, room_id, {"rid": rid, "qid": qid, "verdict": "answered",
                                        "answered_by": result["answered_by"],
                                        "reason": reasons})
        return result
    if best_dup:
        result = {"verdict": "duplicate", "issues": ["Дубль вопроса %s (тот же смысл)"
                                                       % (best_dup.get("id") or "?")],
                  "duplicate_of": best_dup.get("id"), "answered_by": None,
                  "clear": True, "clear_issues": [], "score": best_dup.get("score") or 0.0,
                  "threshold": thr, "reasons": best_dup.get("reasons") or []}
        if log:
            log_decision(cfg, room_id, {"rid": rid, "qid": qid, "verdict": "duplicate",
                                        "duplicate_of": result["duplicate_of"],
                                        "reason": result["reasons"]})
        return result
    result = {"verdict": "ok", "issues": [], "duplicate_of": None, "answered_by": None,
              "clear": True, "clear_issues": [], "score": 0.0, "threshold": thr,
              "reasons": ["дублей и готового ответа не найдено"]}
    if log:
        log_decision(cfg, room_id, {"rid": rid, "qid": qid, "verdict": "ok",
                                    "reason": result["reasons"]})
    return result


# --------------------------------------------------------------- reassess ---

def reassess_detail(cfg, room, rid, detail) -> dict:
    """Переоценить вопросы после новой версии ТЗ/свода в детали задачи.

    Срабатывает только когда номер версии изменился с прошлого чтения (первое
    чтение запоминает версию как базу). Текст события — свод ``text_md`` или
    ТЗ ``text_md``; вопросы сопоставляются по частям.
    """
    if not isinstance(detail, dict) or cfg is None:
        return {"closed": [], "suggested": [], "checked": 0}
    room_id = _room_id(room)
    if not room_id:
        return {"closed": [], "suggested": [], "checked": 0}
    state = read_state(cfg, room_id)
    req = _ensure_req(state, rid)
    out = {"closed": [], "suggested": [], "checked": 0}
    events: list = []
    svod = detail.get("synthesis") if isinstance(detail.get("synthesis"), dict) else {}
    svod_version = svod.get("version")
    if svod_version and req.get("last_svod") not in (None, svod_version):
        text = str(svod.get("text_md") or "")
        if text.strip():
            events.append({"kind": "svod", "message_id": "svod-v%s" % svod_version,
                           "text": text, "at": svod.get("at") or _now()})
        req["last_svod"] = svod_version
        req["_dirty_svod"] = True
    elif svod_version and req.get("last_svod") is None:
        req["last_svod"] = svod_version
        req["_dirty_svod"] = True

    spec = detail.get("spec") if isinstance(detail.get("spec"), dict) else {}
    spec_version = spec.get("version")
    if spec_version and req.get("last_spec") not in (None, spec_version):
        text = ""
        try:
            try:
                from . import task_spec as spec_mod
            except ImportError:  # pragma: no cover
                import task_spec as spec_mod  # type: ignore
            full = spec_mod.view(cfg, room, rid, detail.get("thread"), detail.get("metadata"))
            text = str(full.get("text_md") or "")
        except Exception:  # noqa: BLE001 - текст ТЗ вторичен
            text = " ".join(str(x.get("text") or "") for x in (spec.get("open_items") or [])
                            if isinstance(x, dict))
        if text.strip():
            events.append({"kind": "spec", "message_id": "spec-v%s" % spec_version,
                           "text": text, "at": _now()})
        req["last_spec"] = spec_version
        req["_dirty_spec"] = True
    elif spec_version and req.get("last_spec") is None:
        req["last_spec"] = spec_version
        req["_dirty_spec"] = True

    if not events:
        if req.pop("_dirty_svod", None) or req.pop("_dirty_spec", None):
            _write_state(cfg, room_id, state)
        return out
    for event in events:
        res = reassess(cfg, room, rid, event, context={"detail": detail})
        out["closed"].extend(res.get("closed") or [])
        out["suggested"].extend(res.get("suggested") or [])
        out["checked"] += int(res.get("checked") or 0)
    after = read_state(cfg, room_id)
    req2 = _ensure_req(after, rid)
    if req.get("last_svod") is not None:
        req2["last_svod"] = req.get("last_svod")
    if req.get("last_spec") is not None:
        req2["last_spec"] = req.get("last_spec")
    req2.pop("_dirty_svod", None)
    req2.pop("_dirty_spec", None)
    _write_state(cfg, room_id, after)
    return out


def _load_detail(cfg, room, rid: str) -> dict:
    """Деталь задачи для reassess, если её не передали (только чтение)."""
    try:
        try:
            from . import engine_read as reader
            from . import registry as reg
        except ImportError:  # pragma: no cover
            import engine_read as reader  # type: ignore
            import registry as reg  # type: ignore
        room_dict = room if isinstance(room, dict) else {}
        room_id = _room_id(room_dict)
        record = reg.get(cfg, room_id, rid) if room_id else None
        if not record:
            return {}
        board = str(room_dict.get("board") or "team")
        return reader.request_detail(cfg, board, rid, room_dict,
                                     record.get("extra_cards") or [], record.get("critic"),
                                     record.get("answers"))
    except Exception:  # noqa: BLE001 - переоценка не должна ронять запись
        return {}


def _normalize_event(event) -> dict:
    if isinstance(event, str):
        return {"kind": "message", "text": event}
    if not isinstance(event, dict):
        return {"kind": "message", "text": ""}
    out = dict(event)
    out["kind"] = str(out.get("kind") or "message").lower()
    out["text"] = str(out.get("text") or out.get("answer") or out.get("body") or "")
    if not out.get("at"):
        out["at"] = _now()
    if out["kind"] == "answer":
        out["answer_id"] = str(out.get("answer_id") or out.get("question_id") or out.get("id") or "")
    else:
        out["message_id"] = str(out.get("message_id") or out.get("id") or "")
    return out


def _kind_reason(kind: str) -> str:
    return {"message": "answer_in_message", "answer": "answer_in_answer",
            "spec": "answer_in_spec", "svod": "answer_in_svod"}.get(kind, "answer_in_message")


def reassess(cfg, room, rid, event, questions=None, context=None) -> dict:
    """Переоценить открытые вопросы после события (сообщение, ответ, ТЗ/свод)."""
    room_id = _room_id(room)
    ev = _normalize_event(event)
    text = ev.get("text") or ""
    eid = ev.get("answer_id") if ev.get("kind") == "answer" else ev.get("message_id")
    at = int(ev.get("at") or _now())
    state = read_state(cfg, room_id) if (cfg is not None and room_id) else _empty_state()
    req = _ensure_req(state, rid)
    settings = get_settings(cfg, room, state=state)
    ctx = context if isinstance(context, dict) else {}
    blocked_ids = _blocked_ids_from_context(ctx)
    if not blocked_ids and cfg is not None and room_id:
        # связанная карточка могла быть заблокирована — проверяем по детали (только чтение)
        try:
            blocked_ids = set(_blocked_cards_map(_load_detail(cfg, room, rid)).keys())
        except Exception:       # noqa: BLE001 - проверка вторична
            blocked_ids = set()

    items = questions if isinstance(questions, list) else None
    if items is None and isinstance(context, dict) and isinstance(context.get("questions"), list):
        items = context["questions"]
    if items is None:
        snapshot = req.get("questions")
        if isinstance(snapshot, dict) and snapshot:
            items = [dict(v) for v in snapshot.values() if isinstance(v, dict)]
    if items is None:
        detail = _load_detail(cfg, room, rid)
        items = [q for q in (detail.get("open_questions") or []) if isinstance(q, dict)]
    closed: list = []
    suggested: list = []
    checked = 0
    for raw in items or []:
        if not isinstance(raw, dict):
            continue
        qid = str(raw.get("id") or "")
        if not qid or not _is_waiting(raw):
            continue
        if qid in req["closed_auto"]:
            continue
        if eid and eid in (req["reopened"].get(qid) or []):
            continue
        checked += 1
        # прямой ответ на этот вопрос (кнопка «ответить») — не авто-закрытие
        if ev.get("kind") == "answer" and str(ev.get("question_id") or "") == qid:
            continue
        found = match_answer(raw, text, settings, qid="")
        if not found:
            continue
        owner_source = _is_owner_event(ev)
        blocked_id = _question_blocked_id(raw, blocked_ids, req["links"].get(qid))
        if found.get("level") == "confident" and not owner_source:
            # K3/Д119: свод, ТЗ, решение и текст агента — не ответ владельца:
            # такое совпадение даёт только подсказку «закрыть?», а не закрытие.
            found = dict(found, level="suggest",
                         reasons=list(found.get("reasons") or [])
                         + ["не ответ владельца (%s) — только подсказка" % ev.get("kind")])
        if found.get("level") == "confident" and blocked_id:
            found = dict(found, level="suggest",
                         reasons=list(found.get("reasons") or [])
                         + ["связанная карточка %s ещё заблокирована — не закрываем молча"
                            % blocked_id])
        excerpt = found.get("excerpt") or _clip(text, 200)
        reasons = found.get("reasons") or []
        if found.get("level") == "confident":
            closed_by = {("answer_id" if ev.get("kind") == "answer" else "message_id"): eid,
                         "at": at, "excerpt": excerpt}
            entry = {"id": qid, "text": _qtext(raw), "closed_by": closed_by,
                     "reason": _kind_reason(ev.get("kind")),
                     "at": _now()}
            req["closed_auto"][qid] = entry
            req["suggest_close"].pop(qid, None)
            closed.append(entry)
            log_decision(cfg, room_id, {"rid": rid, "qid": qid, "verdict": "auto_closed",
                                        "closed_by": closed_by, "reason": reasons})
        else:
            suggestion = {("answer_id" if ev.get("kind") == "answer" else "message_id"): eid,
                          "at": at, "excerpt": excerpt, "kind": ev.get("kind"),
                          "reasons": reasons}
            req["suggest_close"][qid] = suggestion
            suggested.append(dict(suggestion, id=qid, text=_qtext(raw)))
            log_decision(cfg, room_id, {"rid": rid, "qid": qid, "verdict": "suggest_close",
                                        "reason": reasons})
    if cfg is not None and room_id:
        _write_state(cfg, room_id, state)
    return {"ok": True, "closed": closed, "suggested": suggested, "checked": checked}


# --------------------------------------------------------------- действия ---

def reopen(cfg, room, rid, qid) -> dict:
    """«Вернуть»: снять авто-закрытие/подсказку; событие больше не закрывает вопрос."""
    qid = str(qid or "").strip()
    room_id = _room_id(room)
    state = read_state(cfg, room_id) if (cfg is not None and room_id) else _empty_state()
    req = _ensure_req(state, rid)
    entry = req["closed_auto"].pop(qid, None)
    suggestion = req["suggest_close"].pop(qid, None)
    reopened = bool(entry or suggestion)
    if entry:
        closed_by = entry.get("closed_by") if isinstance(entry.get("closed_by"), dict) else {}
        eid = str(closed_by.get("message_id") or closed_by.get("answer_id") or "")
        if eid:
            events = req["reopened"].setdefault(qid, [])
            if eid not in events:
                events.append(eid)
    if cfg is not None and room_id:
        _write_state(cfg, room_id, state)
    return {"ok": True, "action": "reopen", "question_id": qid, "reopened": reopened,
            "closed_by": (entry or {}).get("closed_by") if entry else None}


def confirm_close(cfg, room, rid, qid, message_id=None, answer_id=None, excerpt=None) -> dict:
    """«Похоже, ответ уже дан — закрыть?» → подтверждённое авто-закрытие."""
    qid = str(qid or "").strip()
    room_id = _room_id(room)
    state = read_state(cfg, room_id) if (cfg is not None and room_id) else _empty_state()
    req = _ensure_req(state, rid)
    suggestion = req["suggest_close"].pop(qid, None) or {}
    question = req["questions"].get(qid) if isinstance(req["questions"].get(qid), dict) else {}
    closed_by: dict = {}
    if answer_id or message_id:
        closed_by = {("answer_id" if answer_id else "message_id"):
                     str(answer_id or message_id), "at": int(suggestion.get("at") or _now()),
                     "excerpt": excerpt or suggestion.get("excerpt") or ""}
    elif suggestion:
        closed_by = {("answer_id" if suggestion.get("answer_id") else "message_id"):
                     str(suggestion.get("answer_id") or suggestion.get("message_id") or ""),
                     "at": int(suggestion.get("at") or _now()),
                     "excerpt": excerpt or suggestion.get("excerpt") or ""}
    confirmed = bool(suggestion or closed_by)
    entry = None
    if confirmed:
        entry = {"id": qid, "text": _qtext(question) or str(question.get("text") or ""),
                 "closed_by": closed_by, "reason": "confirmed_close", "at": _now()}
        req["closed_auto"][qid] = entry
    if cfg is not None and room_id:
        _write_state(cfg, room_id, state)
    return {"ok": True, "action": "confirm_close", "question_id": qid,
            "confirmed": confirmed, "closed": entry}


# ------------------------------------------------------------ доставка ---

def _board_of(room) -> str:
    if isinstance(room, dict):
        return str(room.get("board") or "team")
    return "team"


def _delivery_enabled(cfg) -> bool:
    raw = os.environ.get("TEAMROOM_GATE_DELIVER")
    if raw is not None and raw != "":
        return str(raw).strip().lower() not in ("0", "off", "false", "no", "none")
    return not bool(getattr(cfg, "sandbox", False))


def _post_comment(cfg, room, rid, card_id, text, author="mikhail") -> bool:
    """Комментарий штатным путём ``engine_write.act`` (только при включённой доставке)."""
    if cfg is None or not card_id:
        return False
    if not _delivery_enabled(cfg):
        return False
    try:
        try:
            from . import engine_write as ew
        except ImportError:  # pragma: no cover
            import engine_write as ew  # type: ignore
        ew.act(cfg, _board_of(room), str(rid), "comment", task_id=str(card_id),
               text=str(text), author=author)
        return True
    except Exception:  # noqa: BLE001 - доставка вторична для чтения
        return False


def deliver_answer(cfg, room, rid, primary_qid, text, at=None, answer_id=None) -> list:
    """Отправить ответ владельца каждой привязанной карточке (один раз на ответ)."""
    room_id = _room_id(room)
    state = read_state(cfg, room_id) if (cfg is not None and room_id) else _empty_state()
    req = _ensure_req(state, rid)
    links = req["links"].get(primary_qid) or []
    if not links:
        return []
    delivered: list = []
    stamp = "%s|%s|%s" % (primary_qid, str(at or ""), _clip(text, 120))
    changed = False
    for link in links:
        if not isinstance(link, dict):
            continue
        card_id = str(link.get("card_id") or "")
        agent = str(link.get("agent") or "")
        dup_qid = str(link.get("qid") or "")
        key = "%s|%s|%s" % (primary_qid, card_id or agent, dup_qid)
        if key in req["delivered"]:
            continue
        target = card_id or str(rid)
        body = ("[Привратник · ответ на общий вопрос %s] %s\n"
                "Тот же вопрос, ответ будет общим: %s"
                % (primary_qid, str(text or ""), primary_qid))
        ok = _post_comment(cfg, room, rid, target, body)
        if ok or not delivery_required():
            req["delivered"].append(key)
            delivered.append({"qid": dup_qid, "agent": agent, "card_id": target,
                              "delivered": bool(ok), "key": key})
            changed = True
    if changed and cfg is not None and room_id:
        _write_state(cfg, room_id, state)
    return delivered


def delivery_required() -> bool:
    """В песочнице тесты по умолчанию не дёргают CLI; вне песочницы — обязательно."""
    raw = os.environ.get("TEAMROOM_GATE_DELIVER")
    if raw is not None and raw != "":
        return str(raw).strip().lower() not in ("0", "off", "false", "no", "none")
    return True


def notify_returned(cfg, room, rid, qid, question, issues, card_id=None, agent=None) -> bool:
    """Вернуть непонятный вопрос автору комментарием «Вопрос непонятен: …»."""
    text = "Вопрос непонятен: %s" % "; ".join(str(i) for i in issues or [])
    target = card_id or str(rid)
    ok = _post_comment(cfg, room, rid, target, text)
    log_decision(cfg, _room_id(room), {"rid": rid, "qid": qid, "verdict": "returned",
                                       "issues": list(issues or []), "comment": text,
                                       "card_id": target, "agent": agent,
                                       "delivered": bool(ok)})
    return ok


def on_answer(cfg, room, rid, qid, text, at=None, question=None, answer_id=None) -> dict:
    """После ответа владельца: доставка привязанным и переоценка остальных вопросов."""
    at = int(at or _now())
    delivered = deliver_answer(cfg, room, rid, str(qid), text, at=at, answer_id=answer_id or qid)
    re = reassess(cfg, room, rid, {"kind": "answer", "answer_id": answer_id or str(qid),
                                   "question_id": str(qid), "text": text, "at": at})
    for entry in re.get("closed") or []:
        other = str(entry.get("id") or "")
        if other and other != str(qid):
            delivered.extend(deliver_answer(cfg, room, rid, other, text, at=at))
    re["delivered"] = delivered
    return re


# --------------------------------------------------------------- attach ---

_ATTACH_CACHE: dict = {}
_ATTACH_CACHE_MAX = 64


def _compact_thread(detail: dict) -> list:
    out = []
    for item in (detail or {}).get("thread") or []:
        if isinstance(item, dict):
            out.append((str(item.get("id") or ""), str(item.get("author") or ""),
                        str(item.get("task_id") or "")))
    return out


def _compact_tree(detail: dict) -> list:
    out = []
    stack = list((detail or {}).get("tree") or [])
    while stack:
        node = stack.pop(0)
        if not isinstance(node, dict):
            continue
        out.append((str(node.get("id") or ""), str(node.get("title") or ""),
                    str(node.get("assignee") or "")))
        stack.extend(node.get("children") or [])
    return out


def _req_key(req: dict) -> dict:
    return {key: req.get(key) for key in ("questions", "links", "closed_auto", "suggest_close",
                                          "returned", "reopened", "duplicates", "delivered")}


def _attach_cache_key(detail: dict, rid: str, room_id: str, all_items: list, stored,
                      req: dict, settings: dict, deliver, cfg) -> str:
    payload = {
        "rid": rid, "room": room_id, "cfg": cfg is not None, "deliver": bool(deliver),
        "items": all_items, "stored": stored if isinstance(stored, dict) else {},
        "req": _req_key(req), "settings": settings,
        "accepted": bool((detail or {}).get("accepted")),
        "archived": bool((detail or {}).get("archived")),
        "blocked": sorted(_blocked_cards_map(detail).keys()),
        "thread": _compact_thread(detail), "tree": _compact_tree(detail),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def _fill_proposed(all_items) -> None:
    """1.15.2: предложенные ответы у каждого вопроса (и в старых полях)."""
    try:
        try:
            from . import approval_gate as agate
        except ImportError:  # pragma: no cover
            import approval_gate as agate  # type: ignore
    except Exception:  # noqa: BLE001 - модуль вторичен
        return
    for item in all_items or []:
        if not isinstance(item, dict) or item.get("proposed_answers"):
            continue
        try:
            item["proposed_answers"] = agate.proposed_answers(item)
        except Exception:  # noqa: BLE001
            continue


def _apply_attach_result(detail: dict, all_items: list, result: dict) -> dict:
    hidden_ids = set(result.get("hidden_ids") or [])
    if hidden_ids:
        for item in all_items:
            if not isinstance(item, dict):
                continue
            if str(item.get("id") or "") in hidden_ids:
                item["needs_you"] = False
                item["gate_hidden"] = True
                item["blocking"] = False
    _fill_proposed(all_items)
    detail["questions_open"] = copy.deepcopy(result.get("questions_open") or [])
    detail["questions_closed_auto"] = copy.deepcopy(result.get("closed_auto") or [])
    detail["questions_returned"] = copy.deepcopy(result.get("returned") or [])
    summary = detail.get("questions_summary")
    if not isinstance(summary, dict):
        summary = {}
        detail["questions_summary"] = summary
    for key, value in (result.get("summary_updates") or {}).items():
        summary[key] = value
    linked_total = int(result.get("linked_total") or 0)
    if isinstance(summary.get("repeats"), int) and linked_total and not detail.get("questions_repeat"):
        summary["repeats"] = 0
    return detail


def attach(detail, room_id="", cfg=None, stored=None, deliver=None, persist: bool = True) -> dict:
    """Наложить привратника на деталь задачи (см. K3).

    Пишет только своё состояние комнаты (``question_gate.json``); в доску —
    только через ``notify_returned``/``deliver_answer`` и только если доставка
    включена (``TEAMROOM_GATE_DELIVER`` или не-песочница).
    """
    if not isinstance(detail, dict):
        return detail
    rid = str(detail.get("id") or detail.get("root_id") or "")
    room_id = str(room_id or "")
    state = read_state(cfg, room_id) if (cfg is not None and room_id) else _empty_state()
    req = _ensure_req(state, rid)
    settings = get_settings(cfg, room_id, state=state)
    if deliver is None:
        deliver = _delivery_enabled(cfg)

    # K3/Д119: старое автозакрытие по своду/ТЗ — не ответ владельца (цитата
    # текста агента/решения/свода). Возвращаем вопрос и запоминаем событие,
    # чтобы тот же свод не закрыл его снова.
    for old_qid, old_entry in list((req.get("closed_auto") or {}).items()):
        if not _false_auto_close(old_entry):
            continue
        req["closed_auto"].pop(old_qid, None)
        closed_by = old_entry.get("closed_by") if isinstance(old_entry.get("closed_by"), dict) else {}
        eid = str(closed_by.get("message_id") or closed_by.get("answer_id") or "")
        if eid:
            events_seen = req["reopened"].setdefault(str(old_qid), [])
            if eid not in events_seen:
                events_seen.append(eid)
        log_decision(cfg, room_id, {"rid": rid, "qid": str(old_qid),
                                    "verdict": "reopened",
                                    "reason": "автозакрытие по своду/ТЗ — не ответ владельца"})

    blocked_cards = _blocked_cards_map(detail)
    blocked_ids = set(blocked_cards.keys())
    all_items: list = []
    for key in ("open_questions", "hidden_duplicate_questions"):
        for item in detail.get(key) or []:
            if isinstance(item, dict):
                all_items.append(item)
    cache_key = _attach_cache_key(detail, rid, room_id, all_items, stored, req, settings,
                                  deliver, cfg)
    cached = _ATTACH_CACHE.get((room_id, rid))
    if isinstance(cached, tuple) and len(cached) == 2 and cached[0] == cache_key:
        return _apply_attach_result(detail, all_items, cached[1])
    prov_cache: dict = {}

    def prov(item: dict) -> tuple:
        qid = str(item.get("id") or "")
        if qid not in prov_cache:
            prov_cache[qid] = _provenance(item, detail)
        return prov_cache[qid]

    # снимок вопросов — для reassess, когда деталь не передана
    for item in all_items:
        qid = str(item.get("id") or "")
        if not qid:
            continue
        snap = _question_snapshot(item)
        if item.get("agent") is None or item.get("card_id") is None:
            agent, card_id = prov(item)
            snap["agent"] = agent or snap.get("agent") or ""
            snap["card_id"] = card_id or snap.get("card_id") or ""
        prev_snap = req["questions"].get(qid)
        if isinstance(prev_snap, dict) and prev_snap.get("seen_at"):
            # Время первого показа — не повод переписывать файл на каждом чтении.
            snap["seen_at"] = prev_snap.get("seen_at")
        req["questions"][qid] = snap

    # 1) понятность и возврат автору
    returned_now: dict = {}
    for item in all_items:
        qid = str(item.get("id") or "")
        if not qid or not _is_waiting(item):
            continue
        if qid in req["closed_auto"]:
            continue
        clear, issues = clear_check(item, settings)
        if clear:
            if qid in req["returned"]:
                req["returned"].pop(qid, None)
            continue
        agent, card_id = prov(item)
        comment = "Вопрос непонятен: %s" % "; ".join(issues)
        prev = req["returned"].get(qid) if isinstance(req["returned"].get(qid), dict) else {}
        entry = {"id": qid, "text": _qtext(item), "issues": list(issues), "comment": comment,
                 "at": prev.get("at") or _now(), "card_id": card_id, "agent": agent,
                 "delivered": bool(prev.get("delivered")),
                 "attempts": int(prev.get("attempts") or 0)}
        req["returned"][qid] = entry
        returned_now[qid] = entry
        if not entry["delivered"] and deliver and entry["attempts"] < 3:
            entry["attempts"] = entry["attempts"] + 1
            if notify_returned(cfg, room_id, rid, qid, item, issues, card_id=card_id,
                               agent=agent):
                entry["delivered"] = True
            req["returned"][qid] = entry
        if not prev:
            log_decision(cfg, room_id, {"rid": rid, "qid": qid, "verdict": "unclear",
                                        "issues": issues, "returned": True})

    # 2) отвеченные вопросы — кандидаты для «уже отвечено»
    answered_candidates: list = []
    for item in all_items:
        if not isinstance(item, dict):
            continue
        qid = str(item.get("id") or "")
        answer = _answer_of(item)
        answered = bool(item.get("answered")) or str(item.get("answer_state") or "") in (
            "answered", "applied", "no_change", "received", "replied_text")
        if answered and answer and not _unknown_answer(answer):
            answered_candidates.append({"id": qid, "text": _qtext(item),
                                        "answer": answer,
                                        "answered_at": item.get("answered_at") or item.get("at")})
    records = stored if isinstance(stored, dict) else {}
    for rec_id, record in records.items():
        if not isinstance(record, dict):
            continue
        answer = str(record.get("text") or "").strip()
        qtext = str(record.get("question_text") or record.get("question") or "").strip()
        if not answer or not qtext or _unknown_answer(answer):
            continue
        if record.get("status") in ("dismissed", "postponed", "waiting_explanation"):
            continue
        if record.get("answered") or record.get("status") in ("sent", "applied", "no_change",
                                                               "received"):
            if not any(c.get("id") == str(rec_id) for c in answered_candidates):
                answered_candidates.append({"id": str(rec_id), "text": qtext, "answer": answer,
                                            "answered_at": record.get("at") or
                                                           record.get("answered_at")})

    # 3) первичные, дубли и уже отвеченные
    primaries: list = []
    duplicate_of_map: dict = {}
    linked_now: list = []
    for item in all_items:
        qid = str(item.get("id") or "")
        if not qid or not _is_waiting(item):
            continue
        if qid in req["closed_auto"]:
            continue
        if qid in req["returned"]:
            # непонятный вопрос владельцу как открытый не показываем
            continue
        if qid in req["duplicates"]:
            continue
        text = _qtext(item)
        # (а) уже отвеченный вопрос задачи/проекта
        answered_found = None
        for cand in answered_candidates:
            cid = str(cand.get("id") or "")
            if cid and cid == qid:
                continue
            if cid and cid in (req["reopened"].get(qid) or []):
                continue   # человек нажал «вернуть» — этот ответ больше не закрывает
            same, detail_sim = same_question(text, cand.get("text"), settings["threshold"])
            if same:
                score = float(detail_sim.get("score") or 0.0)
                if answered_found is None or score > answered_found["score"]:
                    answered_found = {"cand": cand, "score": score,
                                      "reasons": detail_sim.get("reasons") or []}
        if answered_found:
            cand = answered_found["cand"]
            blocked_id = _question_blocked_id(item, blocked_ids, req["links"].get(qid))
            if blocked_id:
                # K3/Д119: связанная карточка ещё заблокирована — не закрываем молча;
                # вопрос остаётся владельцу (и карточка ждёт его ответа).
                log_decision(cfg, room_id, {"rid": rid, "qid": qid, "verdict": "kept_open",
                                            "reason": "связанная карточка %s заблокирована"
                                                      % blocked_id})
                primaries.append(item)
                continue
            entry = {"id": qid, "text": text,
                     "closed_by": {"answer_id": str(cand.get("id") or ""),
                                   "at": cand.get("answered_at"),
                                   "excerpt": _clip(cand.get("answer"), 240)},
                     "reason": "already_answered", "at": _now()}
            req["closed_auto"][qid] = entry
            log_decision(cfg, room_id, {"rid": rid, "qid": qid, "verdict": "answered",
                                        "answered_by": entry["closed_by"],
                                        "reason": answered_found["reasons"]})
            continue
        # (б) дубль открытого (первичного) вопроса
        dup_found = None
        for primary in primaries:
            pid = str(primary.get("id") or "")
            if pid == qid:
                continue
            same, detail_sim = same_question(text, _qtext(primary), settings["threshold"])
            if same:
                score = float(detail_sim.get("score") or 0.0)
                if dup_found is None or score > dup_found["score"]:
                    dup_found = {"id": pid, "score": score,
                                 "reasons": detail_sim.get("reasons") or []}
        if dup_found:
            agent, card_id = prov(item)
            link = {"qid": qid, "agent": agent, "card_id": card_id,
                    "source": str(item.get("source") or "card")}
            links = req["links"].setdefault(dup_found["id"], [])
            if not any(str(x.get("qid") or "") == qid for x in links if isinstance(x, dict)):
                links.append(link)
                linked_now.append({"primary": dup_found["id"], "qid": qid, "agent": agent,
                                   "card_id": card_id})
            req["duplicates"][qid] = dup_found["id"]
            log_decision(cfg, room_id, {"rid": rid, "qid": qid, "verdict": "duplicate",
                                        "duplicate_of": dup_found["id"],
                                        "reason": dup_found["reasons"]})
            continue
        primaries.append(item)

    # 4) переоценка после событий владельца (сообщения + ответы реестра)
    events = _owner_events(detail, stored)
    closed_now: list = []
    for item in list(primaries):
        qid = str(item.get("id") or "")
        best = None
        for event in events:
            eid = str(event.get("message_id") or event.get("answer_id") or "")
            if eid and eid in (req["reopened"].get(qid) or []):
                continue
            # свой прямой ответ — не авто-закрытие (он уже в реестре ответов)
            if event.get("kind") == "answer" and str(event.get("question_id") or "") == qid:
                continue
            found = match_answer(item, event.get("text"), settings, qid="")
            if not found:
                continue
            rank = {"confident": 2, "suggest": 1}
            if best is None or rank[found["level"]] > rank[best["level"]] \
                    or (found["level"] == best["level"] and found["score"] > best["score"]):
                best = dict(found, event=event)
        if not best:
            continue
        blocked_id = _question_blocked_id(item, blocked_ids, req["links"].get(qid))
        if best["level"] == "confident" and blocked_id:
            # связанная карточка всё ещё ждёт — не закрываем молча, только подсказка
            best = dict(best, level="suggest",
                        reasons=list(best.get("reasons") or [])
                        + ["связанная карточка %s заблокирована — не закрываем молча"
                           % blocked_id])
        excerpt = best.get("excerpt") or _clip(best["event"].get("text"), 200)
        if best["level"] == "confident":
            reason_map = {"message": "answer_in_message", "answer": "answer_in_answer"}
            closed_by = {("answer_id" if best["event"].get("kind") == "answer" else "message_id"):
                         str(best["event"].get("message_id") or best["event"].get("answer_id") or ""),
                         "at": best["event"].get("at"), "excerpt": excerpt}
            entry = {"id": qid, "text": _qtext(item), "closed_by": closed_by,
                     "reason": reason_map.get(best["event"].get("kind"), "answer_in_message"),
                     "at": _now()}
            req["closed_auto"][qid] = entry
            req["suggest_close"].pop(qid, None)
            closed_now.append(entry)
            log_decision(cfg, room_id, {"rid": rid, "qid": qid, "verdict": "auto_closed",
                                        "closed_by": closed_by, "reason": best.get("reasons")})
        else:
            suggestion = {("answer_id" if best["event"].get("kind") == "answer" else "message_id"):
                          str(best["event"].get("answer_id") or best["event"].get("message_id") or ""),
                          "at": best["event"].get("at"), "excerpt": excerpt,
                          "kind": best["event"].get("kind")}
            if qid not in req["suggest_close"]:
                req["suggest_close"][qid] = suggestion
                log_decision(cfg, room_id, {"rid": rid, "qid": qid, "verdict": "suggest_close",
                                            "reason": best.get("reasons")})

    # 5) собрать видимые вопросы владельцу
    questions_open: list = []
    for item in primaries:
        qid = str(item.get("id") or "")
        if qid in req["closed_auto"] or qid in req["duplicates"]:
            continue
        if qid in req["returned"]:
            continue
        agent, card_id = prov(item)
        links = [ {"agent": str(x.get("agent") or ""), "card_id": str(x.get("card_id") or "")}
                  for x in (req["links"].get(qid) or []) if isinstance(x, dict)]
        options = []
        for option in item.get("options") or []:
            if not isinstance(option, dict):
                continue
            recommended = bool(option.get("recommended"))
            options.append({"id": str(option.get("id") or ""),
                            "label": str(option.get("label") or ""),
                            "recommended": recommended,
                            "consequence": str(option.get("consequence") or "")})
        recommendation = str(item.get("recommendation") or "").strip()
        if not recommendation:
            for option in options:
                if option.get("recommended"):
                    recommendation = option.get("label") or ""
                    break
        suggestion = req["suggest_close"].get(qid)
        blocked_link = None
        if blocked_ids:
            bid = _question_blocked_id(item, blocked_ids, req["links"].get(qid))
            if bid:
                blocked_link = {"id": bid, "title": blocked_cards.get(bid) or bid}
        row = {
            "id": qid, "text": _qtext(item), "why": str(item.get("why") or ""),
            "options": options, "recommendation": recommendation or None,
            "from": agent or str(item.get("from") or "mikhail"),
            "asked_at": item.get("asked_at") or item.get("at") or None,
            "linked": links, "source": str(item.get("source") or "card"),
            "asks_count": 1 + len(links),
            "clear": True, "clear_issues": [],
            "blocking": bool(item.get("blocking")),
            "card_id": card_id or "",
        }
        # 1.15.2: у каждого вопроса — предложенные ответы (детерминированно).
        try:
            try:
                from . import approval_gate as agate
            except ImportError:  # pragma: no cover
                import approval_gate as agate  # type: ignore
            row["proposed_answers"] = agate.proposed_answers(row)
        except Exception:  # noqa: BLE001 - предложенные ответы вторичны
            row.setdefault("proposed_answers", [])
        if blocked_link:
            row["blocked_card"] = blocked_link
        if suggestion:
            row["suggest_close"] = suggestion
        questions_open.append(row)
    questions_open.sort(key=lambda row: (0 if row.get("blocking") else 1,
                                         -int(row.get("asked_at") or 0)))

    closed_auto = []
    for entry in (req["closed_auto"] or {}).values():
        if not isinstance(entry, dict):
            continue
        closed_auto.append({"id": str(entry.get("id") or ""),
                            "text": str(entry.get("text") or ""),
                            "closed_by": dict(entry.get("closed_by") or {}),
                            "reason": str(entry.get("reason") or "")})
    closed_auto.sort(key=lambda row: -int((row.get("closed_by") or {}).get("at") or 0))

    returned = []
    for entry in (req["returned"] or {}).values():
        if not isinstance(entry, dict):
            continue
        returned.append({"id": str(entry.get("id") or ""),
                         "text": str(entry.get("text") or ""),
                         "clear": False, "clear_issues": list(entry.get("issues") or []),
                         "issues": list(entry.get("issues") or []),
                         "comment": str(entry.get("comment") or ""),
                         "returned_to_author": True,
                         "delivered": bool(entry.get("delivered")),
                         "agent": str(entry.get("agent") or ""),
                         "card_id": str(entry.get("card_id") or "")})

    # Вопросы, скрытые привратником (непонятные — возвращены автору, дубли
    # привязаны, отвеченные закрыты), не должны оставаться «ждущими вас» в
    # старых полях open_questions / questions / needs_you_count / stage_hint:
    # владелец их не видит, число и список обязаны совпадать (K3, Д119).
    # Принятая/архивная задача заморожена (K1): открытых вопросов у неё нет —
    # иначе после принятия карточка вопроса оставалась на странице.
    frozen = bool(detail.get("accepted") or detail.get("archived"))
    hidden_ids = set()
    for key in ("returned", "closed_auto", "duplicates"):
        pool = req.get(key) if isinstance(req.get(key), dict) else {}
        hidden_ids.update(str(qid) for qid in pool.keys())
    if frozen:
        for item in all_items:
            if isinstance(item, dict) and _is_waiting(item):
                hidden_ids.add(str(item.get("id") or ""))
    if hidden_ids:
        for item in all_items:
            if not isinstance(item, dict):
                continue
            qid = str(item.get("id") or "")
            if qid in hidden_ids:
                item["needs_you"] = False
                item["gate_hidden"] = True
                item["blocking"] = False

    if frozen:
        questions_open = []
    _fill_proposed(all_items)
    detail["questions_open"] = questions_open
    detail["questions_closed_auto"] = closed_auto
    detail["questions_returned"] = returned
    summary = detail.get("questions_summary")
    if not isinstance(summary, dict):
        summary = {}
        detail["questions_summary"] = summary
    linked_total = sum(len(v) for v in (req["links"] or {}).values() if isinstance(v, list))
    summary_updates = {
        "auto_closed": len(closed_auto),
        "linked_duplicates": int(linked_total),
        "returned_unclear": len(returned),
        "suggested_close": len([1 for qid in (req["suggest_close"] or {})
                                if qid not in (req["closed_auto"] or {})]),
    }
    # Новый контракт: open/blocking считают ровно то, что видно владельцу
    # (questions_open). В старых тестах без хранилища комнаты (cfg=None)
    # оставляем прежнее поведение — там нет состояния привратника.
    if cfg is not None:
        summary_updates["open"] = len(questions_open)
        summary_updates["blocking"] = sum(1 for row in questions_open if row.get("blocking"))
    else:
        waiting_all = [item for item in all_items if _is_waiting(item)]
        if waiting_all and all(
                str(item.get("why") or "").strip()
                or _WHY_CUE.search(_qtext(item)) for item in waiting_all):
            summary_updates["open"] = len(questions_open)
            summary_updates["blocking"] = sum(1 for row in questions_open if row.get("blocking"))
    summary.update(summary_updates)
    # счётчик «скрыто повторов» для новых задач — 0: дубли привязаны, а не скрыты
    if isinstance(summary.get("repeats"), int) and linked_total and not detail.get("questions_repeat"):
        summary["repeats"] = 0

    if cfg is not None and room_id and persist:
        _write_state(cfg, room_id, state)
    result = {"questions_open": questions_open, "closed_auto": closed_auto, "returned": returned,
              "hidden_ids": sorted(hidden_ids), "summary_updates": summary_updates,
              "linked_total": int(linked_total)}
    _ATTACH_CACHE[(room_id, rid)] = (cache_key, copy.deepcopy(result))
    while len(_ATTACH_CACHE) > _ATTACH_CACHE_MAX:
        try:
            _ATTACH_CACHE.pop(next(iter(_ATTACH_CACHE)))
        except (StopIteration, KeyError):
            break
    return detail


def write_state(cfg, room_id, state: dict) -> None:
    """Публичная запись состояния (алиас ``_write_state`` для тестов/диагностики)."""
    _write_state(cfg, room_id, state)


__all__ = ["GATE_FILE", "LOG_FILE", "DEFAULT_THRESHOLD", "DEFAULT_MIN_TEXT",
           "normalize", "terms", "jaccard", "trigram_cosine", "similarity_detail",
           "same_question", "clear_check", "get_settings", "set_settings",
           "assess", "match_answer", "split_chunks", "reassess", "reassess_detail", "reopen",
           "confirm_close", "attach", "notify_returned", "deliver_answer", "on_answer",
           "state_path", "read_state", "write_state", "log_decision",
           "is_yes_no_question", "related_blocked"]
