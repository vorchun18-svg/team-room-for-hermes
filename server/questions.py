"""Вопросы человеку: понятный язык, тема, дедупликация, закрытые темы (W30-A).

Зачем модуль: руководитель писал вопросы «для себя» — с внутренними кодами
(``D19``, ``G1``, ``ISIC 56.10``), без «зачем это нужно» и «откуда взялось»,
и одной теме могло быть посвящено десять почти одинаковых вопросов. Человек
видел 52 пункта и не понимал, что от него хотят (дефекты 13, 14).

Здесь три вещи, все — БЕЗ вызова моделей (правила и ключевые слова):

* :func:`plain_check` — прошёл ли вопрос проверку «понятно неспециалисту»:
  нет голых внутренних кодов и сокращений без расшифровки в скобках, объём в
  норме (W31-A2: полнота формы «зачем»/«откуда» — отдельный признак, иначе
  проверка красила в «плохие» читаемые вопросы, у которых просто нет этих строк);
* :func:`humanize` — переписать машинный вопрос для ПОКАЗА, без вызова моделей:
  снять код-префикс («D19 — », «Q3. »), убрать внутренние коды из середины
  текста, развернуть частые сокращения, разложить «А) … Б) …» в варианты с
  последствиями, дописать знак вопроса и строку «откуда взялось»;
* :func:`topic_key` и :func:`dedupe` — устойчивая тема вопроса и схлопывание
  смысловых дублей (ключевые слова/идентификаторы/числа). Дубль не попадает в
  основной список: у него ``duplicate_of`` и он считается в ``hidden_duplicates``;
* :func:`close_topic`/:func:`reopen_topic` — реестр закрытых тем комнаты
  (``data/state/<room>/question_topics.json``): сказал «не актуально» — об этом
  больше не спрашиваем, а строка «не спрашивать об этом» уходит в контракт
  руководителя.

Ещё здесь :func:`shape` — одно место, которое доводит список вопросов запроса
до контракта W30 §1: ``why/context/options/blocking/plain_ok/plain_issues/
topic_key/duplicate_of``, потолок блокирующих (3), ``questions_summary`` и
``stage_hint``. Модуль чистый (никаких sqlite/сети); файл реестра пишется через
``statefiles`` — атомарно и с блокировкой по пути.
"""
from __future__ import annotations

import re
import time
from functools import lru_cache

try:  # пакетный и «плоский» импорт (python server/app.py)
    from . import statefiles as sf
    from .answers import text_key as _text_key
except ImportError:  # pragma: no cover
    import statefiles as sf                    # type: ignore
    from answers import text_key as _text_key  # type: ignore

#: потолок блокирующих вопросов на задачу (контракт §1, правило продукта)
MAX_BLOCKING = 3
#: объёмы из контракта §1 — длиннее человек не читает
MAX_TEXT = 300
MAX_WHY = 300
MAX_CONTEXT = 600
MAX_CONSEQUENCE = 160
MAX_OPTIONS = 4
#: порог схожести тем: доля общих значимых слов от меньшего вопроса
SIM_MIN = 0.6
#: минимум значимых слов, чтобы вообще сравнивать смысл (короткие — не сравниваем)
SIM_MIN_TOKENS = 2
#: сколько закрытых тем отдаём в контракт руководителя (знаков)
CLOSED_LINE_MAX = 600
TOPICS_FILE = "question_topics.json"

#: слова, которые есть почти в каждом вопросе и темой не являются
_STOP = frozenset((
    "или", "если", "как", "что", "это", "для", "при", "над", "без", "про", "они", "она", "оно",
    "мы", "вы", "ты", "он", "нас", "вас", "мне", "меня", "его", "её", "их", "так", "все", "всё",
    "еще", "ещё", "уже", "где", "когда", "чтобы", "надо", "можно", "нужно", "будем", "буду",
    "есть", "было", "были", "быть", "тоже", "также", "этот", "эта", "эти", "того", "ли", "же",
    "бы", "не", "ни", "на", "по", "из", "от", "до", "за", "во", "со", "то", "чем", "кто", "какой",
    "какая", "какие", "сколько", "да", "нет", "пока", "сразу", "только", "себе", "себя", "весь",
    "вся", "этом", "этого", "надо", "стоит", "нужен", "нужна", "нужны", "важно", "лучше",
))

#: внутренние коды: ``D19``, ``G1``, ``Q3`` (буква + 1–3 цифры)
_CODE_RE = re.compile(r"(?<![\w\-])([A-ZА-ЯЁ]\d{1,3})(?![\w])")
#: латинские сокращения 2–6 букв (``ISIC``, ``VAT``, ``CPF``), не часть слова
_ABBR_RE = re.compile(r"(?<![\w])([A-Z]{2,6})(?![\w])")
#: то же сокращение вместе с хвостом слова (``VAT-скидка``) — для отсева «терминов»
_ABBR_TOKEN_RE = re.compile(r"(?<![\w])([A-Z]{2,6})(?![A-Za-z])")
#: классификационные номера вида ``56.10``
_CLASS_RE = re.compile(r"(?<![\w])(\d{3,5}-\d/\d{2})(?![\w])")
#: латинские идентификаторы (ники, бренды, домены): ``leto``, ``glpbox``
_LATIN_RE = re.compile(r"[@#]?([A-Za-z][A-Za-z0-9._\-]{2,})")
_NUM_RE = re.compile(r"(?<![\w])(\d{3,})(?![\w])")
_WORD_RE = re.compile(r"[0-9a-zA-Zа-яёА-ЯЁ\-]{3,}")
_PAREN_AFTER = re.compile(r"\s*\(([^()]{2,120})\)")

#: латинские слова, которые не идентификатор, а обычное слово/валюта
_LATIN_SKIP = frozenset(("the", "and", "for", "with", "from", "www", "http", "https", "com",
                         "org", "net", "pdf", "doc", "docx", "xls", "xlsx", "png", "jpg", "csv"))


@lru_cache(maxsize=8192)
def _norm_cached(text: str) -> str:
    return " ".join(text.split())


def norm(text) -> str:
    """Схлопнуть пробелы (``""`` для None) — как в остальном приложении."""
    return _norm_cached(str(text or ""))


def clip(text, limit: int) -> str:
    """Обрезать по границе слова с многоточием."""
    value = norm(text)
    if len(value) <= limit:
        return value
    cut = value[: max(1, limit - 1)]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" ,;:—-") + "…"


# ------------------------------------------------------------ понятный язык ---

#: частые сокращения сферы документов → человеческое пояснение (первое упоминание)
#: в вопросе. Список нарочно короткий: только то, в чём нельзя сомневаться.
#: Неизвестное сокращение (бренд, ник, термин комнаты) НЕ делает вопрос плохим —
#: оно уходит в мягкое замечание «проверьте, не название ли это».
GLOSSARY = {
    "ИП": "микро-предприниматель",
    "ИНН": "номер юрлица",
    "CPF": "номер физлица",
    "ОКВЭД": "классификатор видов деятельности",
    "PJ": "юрлицо",
    "PF": "физлицо",
    "ISIC": "классификатор видов деятельности",
    "VAT": "налог на добавленную стоимость",
}

#: код в НАЧАЛЕ вопроса: «D19 — », «Q3. », «G1) », «V2: »
_CODE_HEAD = re.compile(r"^\s*(?P<code>[A-ZА-ЯЁ]\d{1,3})\s*(?:[—–\-:.\)]|\s)\s*")
#: метка варианта внутри текста: «А) …», «Б) …», «A) …»
_OPTION_MARK = re.compile(r"(?:(?<=\s)|^)(?P<letter>[А-ЕA-E])\)\s*")
#: «Последствие: …» — что будет, если выбрать этот вариант
_CONSEQ = re.compile(r"\bПоследствие\s*:\s*", re.IGNORECASE)
#: «Что выбираем?» / «Что выбрать?» — служебный хвост машинной формулировки
_CHOOSE = re.compile(r"\bЧто\s+(?:выбираем|выберем|выбрать|берём|берем|делаем)\s*\?", re.IGNORECASE)
#: признаки вопроса в утвердительной формулировке (для знака «?»)
_QUESTION_CUE = re.compile(r"\b(?:или|ли|да\s*/\s*нет|сколько|какой|какая|какие|каком|кто|где|когда|"
                           r"зачем|почему|хватает|подходит|принимает|запрещает|оформлен)\b", re.IGNORECASE)


def _expanded(text: str, match) -> bool:
    """Сокращение расшифровано рядом: ``VAT (микро-предприниматель)`` или ``(VAT)``."""
    before = text[max(0, match.start() - 120): match.start()]
    after = text[match.end(): match.end() + 140]
    if before.rstrip().endswith("(") and after.lstrip().startswith(")"):
        return True                       # «(ISIC)» — стоим внутри скобок
    if _PAREN_AFTER.match(after):
        return True                       # «ISIC (классификатор видов деятельности)»
    if re.search(r"\([^()]{0,120}" + re.escape(match.group(1)) + r"[^()]{0,120}\)", text):
        return True                       # «классификатор видов деятельности (ISIC)»
    return False


def _class_expanded(text: str, match) -> bool:
    """Номер классификатора пояснён сразу за номером: ``56.10 (код вида деятельности)``."""
    return bool(_PAREN_AFTER.match(text[match.end(): match.end() + 140]))


def _dedupe(items) -> list:
    seen, out = set(), []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _glossary_mentioned(text: str, abbr: str) -> bool:
    """Сокращение расшифровано в этом же тексте: ``ИП (микро-предприниматель)``.

    Одного раза достаточно: человек прочитал расшифровку выше, повторять её у
    каждого упоминания — шум.
    """
    return bool(re.search(r"(?<![\w\-])" + re.escape(abbr) + r"\s*\([^()]{2,80}\)", text)
                or re.search(r"\([^()]{0,40}" + re.escape(abbr) + r"[^()]{0,40}\)", text))


def code_issues(text) -> list[str]:
    """Жёсткие причины «человек не поймёт»: голые коды, известные сокращения, классификатор."""
    value = norm(text)
    out: list[str] = []
    if not value:
        return out
    for match in _CODE_RE.finditer(value):
        out.append("Внутренний код «%s» — человек не знает, что это" % match.group(1))
    for match in _CLASS_RE.finditer(value):
        if _class_expanded(value, match):
            continue
        out.append("Номер классификатора «%s» без пояснения" % match.group(1))
    for match in _ABBR_RE.finditer(value):
        abbr = match.group(1)
        if len(abbr) < 2 or abbr in ("OK", "ID", "RU", "EN") or abbr.lower() in _LATIN_SKIP:
            continue
        if abbr in GLOSSARY and not _expanded(value, match) and not _glossary_mentioned(value, abbr):
            out.append("Сокращение «%s» без расшифровки в скобках" % abbr)
    return _dedupe(out)


def soft_issues(text) -> list[str]:
    """Мягкие замечания: незнакомое сокращение может быть названием — проверить, не гасить.

    W31-A2: раньше ЛЮБОЕ слово капсом (``PIXIE``, ``AMI``, ``VEG``, ``городе``) считалось
    «сокращением без расшифровки» и красило вопрос в «непонятные». На живой задаче
    Лето это давало ложные срабатывания на названиях знака и бренда: человек видел
    «проверка простоты не пройдена» там, где всё понятно.
    """
    value = norm(text)
    out: list[str] = []
    for match in _ABBR_RE.finditer(value):
        abbr = match.group(1)
        if len(abbr) < 2 or abbr in ("OK", "ID", "RU", "EN") or abbr.lower() in _LATIN_SKIP:
            continue
        if abbr in GLOSSARY or _expanded(value, match):
            continue
        out.append("Сокращение «%s» — проверьте: если это не название, расшифруйте" % abbr)
    return _dedupe(out)


def plain_form_ok(why=None, context=None) -> bool:
    """Заполнена ли форма вопроса: есть «зачем» и «откуда взялось» (контракт §1)."""
    return bool(norm(why)) and bool(norm(context))


def plain_check(text, why=None, context=None, options=None) -> tuple[bool, list[str]]:
    """(понятен ли человеку САМ ТЕКСТ вопроса, причины).

    W31-A2: проверка разделена на два разных вопроса — раньше они были смешаны
    и мерили не то. Замер 27.11 на живой задаче Лето: 41 из 41 вопроса помечены
    «плохими», а на экране половина читается нормально — потому что отсутствие
    строк «зачем»/«откуда» само по себе давало ``plain_ok=false``. Из 46 вопросов
    копии 24 не имели НИ ОДНОЙ текстовой проблемы.

    * ``plain_ok`` — понятен ли текст: нет голых внутренних кодов, известных
      сокращений без расшифровки, номера классификатора без пояснения; объём в
      норме; вариантов не больше четырёх. Это то, что человек видит;
    * полнота формы (``why``/``context``) — отдельный признак
      :func:`plain_form_ok` и мягкие замечания в списке. Они не делают понятный
      вопрос «непонятным», но остаются в ``plain_issues`` для руководителя.
    """
    value = norm(text)
    hard: list[str] = []
    soft: list[str] = []
    hard.extend(code_issues(value))
    if not value:
        hard.append("Пустой вопрос")
    elif len(value) > MAX_TEXT:
        hard.append("Слишком длинный вопрос: %d знаков (норма — до %d)" % (len(value), MAX_TEXT))
    if isinstance(options, list) and len(options) > MAX_OPTIONS:
        hard.append("Вариантов больше %d — человек не выберет" % MAX_OPTIONS)
    soft.extend(soft_issues(value))
    if not norm(why):
        soft.append("Нет строки «зачем этот вопрос» (why)")
    elif len(norm(why)) > MAX_WHY:
        soft.append("«Зачем» длиннее %d знаков" % MAX_WHY)
    if not norm(context):
        soft.append("Нет строки «откуда взялось» (context)")
    elif len(norm(context)) > MAX_CONTEXT:
        soft.append("«Откуда взялось» длиннее %d знаков" % MAX_CONTEXT)
    plain_ok = bool(value) and not hard
    return plain_ok, _dedupe(hard + soft)


# ------------------------------------------------- переписывание при показе ---

def _tidy(text: str) -> str:
    """Убрать следы вырезанных кодов: двойные пробелы, пробелы перед знаками, пустые «/»."""
    value = re.sub(r"\s{2,}", " ", text)
    value = re.sub(r"\s+([,;:.!?])", r"\1", value)
    value = re.sub(r"([(])\s+", r"\1", value)
    value = re.sub(r"\(\s*\)", "", value)
    value = re.sub(r"(?:\s*/\s*){2,}", " / ", value)
    value = re.sub(r"^\s*/\s*", "", value)
    value = re.sub(r"\s*/\s*$", "", value)
    return value.strip(" ,;—-")


def _is_list_label(text: str, match) -> bool:
    """Код подписывает пункт перечисления: ``V1 бот / V2 QR``, ``G1,``, ``(G2)``."""
    before = text[:match.start()]
    after = text[match.end():]
    word_then_sep = bool(re.match(r"\s+[^\s/(),;]+[\s]*[/,]", after))
    if word_then_sep:
        return True
    return bool(re.search(r"[(/,]\s*$", before)
                and re.match(r"\s+[^\s/(),;]+[\s]*[/,)]", after))


def _strip_codes(text: str) -> tuple[str, list]:
    """Убрать внутренние коды из середины текста: ``(D19)`` → «пункт плана».

    Код, который подписывает пункт перечисления (``V1 бот / V2 QR / V3 вручную``)
    или стоит один в скобках (``(G1)``), вырезается целиком: человеку нужны слова
    «бот / QR / вручную», а не номера пунктов. Одиночный код заменяется на
    «пункт плана»: выдумывать, что именно значит ``D19``, нельзя — расшифровки у
    сервера нет.
    """
    matches = list(_CODE_RE.finditer(text))
    if not matches:
        return text, []
    codes = _dedupe([match.group(1) for match in matches])
    out = text
    for match in sorted(matches, key=lambda item: item.start(), reverse=True):
        start, end = match.start(), match.end()
        bare_paren = start > 0 and end < len(text) and text[start - 1] == "(" and text[end] == ")"
        if bare_paren:
            start, end, repl = start - 1, end + 1, ""
        elif _is_list_label(text, match):
            repl = ""
        else:
            repl = "пункт плана"
        out = out[:start] + repl + out[end:]
    return _tidy(out), codes


def _expand_glossary(text: str) -> str:
    """Развернуть ПЕРВОЕ упоминание частого сокращения: «ИП (микро-предприниматель)»."""
    out = text
    for abbr in sorted(GLOSSARY, key=len, reverse=True):
        if abbr not in out:
            continue
        match = re.search(r"(?<![\w\-])(" + re.escape(abbr) + r")(?![\w])", out)
        if match is None or _expanded(out, match):
            continue
        out = out[:match.end()] + " (%s)" % GLOSSARY[abbr] + out[match.end():]
    return out


def _label_classifiers(text: str) -> str:
    """Пояснить номер классификатора: ``56.10`` → ``56.10 (код вида деятельности)``.

    Расшифровки конкретного кода у сервера нет, но ЧТО это за номер — известно
    из формы записи, и это уже снимает вопрос «а что такое 56.10».
    """
    out = text
    for match in reversed(list(_CLASS_RE.finditer(text))):
        if _class_expanded(text, match):
            continue
        out = out[:match.end()] + " (код вида деятельности)" + out[match.end():]
    return out


def _ensure_question(text: str) -> str:
    """Дописать «?», если машинная формулировка потеряла знак вопроса.

    Только для короткой формулировки без тире-вставки: у длинного текста с
    «— пояснением» знак вопроса в конце приклеивался к пояснению и читался как
    ошибка («…— без этого нельзя планировать публикации?»).
    """
    value = text.strip()
    if not value or value.endswith(("?", "!", "…", ".", ":")):
        return value
    if len(value) > 200 or "—" in value:
        return value
    first = re.match(r"^[А-Яа-яЁёA-Za-z]+", value)
    if first and (first.group(0).lower().endswith(("ть", "ться"))):
        return value                      # «Позвонить…», «Проверить…» — поручение, не вопрос
    return value + "?" if _QUESTION_CUE.search(value) else value


def _option_index(letter: str, count: int) -> int:
    """«А»/«Б»/«В» (и латиница) → номер варианта, иначе -1."""
    letter = str(letter or "").upper()
    for alphabet in ("АБВГДЕ", "ABCDEF"):
        if letter in alphabet:
            index = alphabet.index(letter)
            return index if index < count else -1
    return -1


def _parse_options(text: str):
    """Разложить машинное «А) … Б) … Что выбираем? Последствие: …» в вопрос + варианты.

    Правило простое и обратимое: подписи вариантов — то, что стоит между «А)»,
    «Б)», «В)»; «Последствие:» внутри варианта становится его последствием, а
    хвостовое «Последствие: при Б …» приписывается тому варианту, который назван.
    Если разметки нет или она неполная — возвращаем ``None``: текст не трогаем.
    """
    marks = list(_OPTION_MARK.finditer(text))
    if len(marks) < 2:
        return None
    stem = text[:marks[0].start()].strip(" ,;:—-")
    if len(stem) < 6:
        return None
    bodies = []
    for index, mark in enumerate(marks):
        end = marks[index + 1].start() if index + 1 < len(marks) else len(text)
        bodies.append(text[mark.end():end].strip(" ,;"))
    note = ""
    last = bodies[-1]
    choose = _CHOOSE.search(last)
    if choose:
        tail = last[choose.end():].strip(" ,;")
        bodies[-1] = last[:choose.start()].strip(" ,;")
        if tail:
            consequence = _CONSEQ.search(tail)
            note = _CONSEQ.sub("", tail, count=1).strip(" .,;") if consequence else tail.strip(" .,;")
    options = []
    for index, body in enumerate(bodies):
        consequence = ""
        found = _CONSEQ.search(body)
        if found:
            consequence = body[found.end():].strip(" .,;")
            body = body[:found.start()].strip(" ,;")
        body = body.strip(" .,;")
        options.append({"id": "o%d" % (index + 1), "label": clip(body, 120),
                        "consequence": clip(consequence, MAX_CONSEQUENCE)})
    if note:
        letters = re.findall(r"\bпри\s+([А-ЕA-E])\b", note)
        index = _option_index(letters[0], len(options)) if len(letters) == 1 else -1
        if index >= 0:
            options[index]["consequence"] = clip(
                (options[index]["consequence"] + " " + note).strip(), MAX_CONSEQUENCE)
            note = ""
    if not stem.endswith("?"):
        stem = stem.rstrip(" .,;:—-") + " — что выбираем?"
    return {"text": stem, "options": options[:MAX_OPTIONS], "note": note}


def humanize(text, options=None) -> dict:
    """Переписать машинный вопрос для показа человеку — без вызова моделей.

    Что делают правила (дефект 24):

    * «D19 — отправляете 5–10 сообщений вручную или готовым текстом» → «Отправляете
      5–10 сообщений вручную или готовым текстом?»: код-префикс снимается и
      остаётся в поле ``code`` (для отладки), в видимом тексте кодов нет;
    * «Q1. Доставка: А) …; Б) … Что выбираем?» → вопрос + варианты (``options``);
    * «Канал связи (V1 бот / V2 QR / V3 вручную)» → «Канал связи (бот / QR / вручную)»;
    * «Оформлен ли ИП/ИНН…» → «Оформлен ли ИП (микро-предприниматель) / ИНН
      (номер юрлица)…» — только первое упоминание, только известные сокращения;
    * потерянный «?» возвращается, если формулировка вопросительная.

    Возвращает ``{raw, text, code, codes, options, note, changed}``. Функция чистая
    и идемпотентная: на уже переписанном тексте ничего не меняет.
    """
    raw = norm(text)
    out = {"raw": raw, "text": raw, "code": "", "codes": [], "options": [], "note": "",
           "changed": False}
    if not raw:
        return out
    value = raw
    code = ""
    head = _CODE_HEAD.match(value)
    if head and not re.match(r"^\s*[A-ZА-ЯЁ]\d{1,3}[А-Яа-яA-Za-z]", value):
        code = head.group("code")
        value = value[head.end():].strip()
    value, mid_codes = _strip_codes(value)
    value = _expand_glossary(value)
    value = _label_classifiers(value)
    parsed = _parse_options(value) if not (isinstance(options, list) and options) else None
    note, new_options = "", []
    if parsed:
        value = parsed["text"]
        new_options = parsed["options"]
        note = parsed["note"]
    value = _ensure_question(value)
    if value and value[0].islower():
        value = value[0].upper() + value[1:]
    out.update(text=value or raw, code=code, codes=mid_codes or ([code] if code else []),
               options=new_options, note=note, changed=bool(value and value != raw))
    return out


def source_line(task_title="", card_title="", kind="card") -> str:
    """Строка «откуда вопрос» для человека: задача + карточка (дефект 24).

    Правило контракта §1 — у вопроса есть «откуда взялось». Старые вопросы этой
    строки не имеют, и придумывать мотив нельзя; зато известно происхождение:
    карточка исполнителя в задаче (или сообщение руководителя в ленте).
    """
    task = clip(task_title, 100)
    card = clip(card_title, 70)
    where = "Из сообщения руководителя" if str(kind) == "comment" else "Из карточки"
    if card and task:
        return "%s «%s» в задаче «%s»." % (where, card, task)
    if card:
        return "%s «%s»." % (where, card)
    if task:
        return ("%s исполнителя в задаче «%s»." % (where, task) if str(kind) != "comment"
                else "%s в задаче «%s»." % (where, task))
    return ""


# ------------------------------------------------------------------- тема ---

#: частые русские окончания: снимаются ДО обрезки, чтобы «цена/цены/цене/цену»
#: и «срок/сроки/сроков» были одной основой (иначе падеж делал слова разными)
_RU_ENDINGS = ("иями", "ями", "ами", "ыми", "ими", "ого", "его", "ому", "ему",
               "ых", "их", "ую", "юю", "ая", "яя", "ое", "ее", "ые", "ие",
               "ой", "ей", "ий", "ый", "ов", "ев", "ам", "ям", "ах", "ях",
               "ом", "ем", "ум", "ю", "у", "а", "я", "о", "е", "ы", "и", "ь")


@lru_cache(maxsize=8192)
def _stem(word: str) -> str:
    """Грубая основа русского слова: «стирку»/«стирки» → «стирк», «обычной» → «обычн».

    Сначала снимаем частое окончание (падеж/род), затем берём 5 знаков у длинных
    слов. Этого хватает, чтобы формы одного слова совпали, и мало, чтобы склеить
    разные темы («курьер» и «доставка» — нет).
    """
    # беглая гласная: «конец»/«конца», «отец»/«отца» → одна основа «конц»/«отц»
    if len(word) > 4 and word.endswith("ец"):
        word = word[:-2] + "ц"
    for ending in _RU_ENDINGS:
        if len(word) - len(ending) >= 3 and word.endswith(ending):
            word = word[:-len(ending)]
            break
    if len(word) > 5:
        return word[:5]
    return word


@lru_cache(maxsize=8192)
def _stems_cached(text: str) -> frozenset:
    out: set = set()
    for word in _WORD_RE.findall(text.lower().replace("ё", "е")):
        if word in _STOP or len(word) < 4:
            continue
        out.add(_stem(word))
    return frozenset(out)


def stems(text) -> set:
    """Значимые основы слов: «доставка»/«доставки» → «доста»."""
    return set(_stems_cached(norm(text)))


def _ids_raw(text) -> set:
    """Идентификаторы темы: латинские слова/ники, внутренние коды, номера классификаторов.

    Числа-количества (``210``, ``42 000``) сюда НЕ входят: они встречаются в
    половине вопросов комнаты и сделали бы «одной темой» цену и зарплату.
    """
    value = norm(text)
    out: set = set()
    for match in _LATIN_RE.finditer(value):
        word = match.group(1).lower().strip("._-")
        if len(word) < 3 or word in _LATIN_SKIP or word.isdigit():
            continue
        out.add(word.split(".")[0])
    for pattern in (_CODE_RE, _CLASS_RE):
        for match in pattern.finditer(value):
            out.add(match.group(1).lower())
    return out


@lru_cache(maxsize=8192)
def _ids_cached(text: str) -> frozenset:
    return frozenset(_ids_raw(text))


def ids(text) -> set:
    """Идентификаторы темы (с кэшем по тексту — сравнение вопросов идёт парами)."""
    return set(_ids_cached(str(text or "")))


def ids_cached(text) -> set:
    """Прежнее имя кэшированного :func:`ids` (совместимость)."""
    return ids(text)


@lru_cache(maxsize=8192)
def _strong_ids_cached(text: str) -> frozenset:
    value = norm(text)
    weak = {match.group(1).lower().strip("._-") for match in _ABBR_TOKEN_RE.finditer(value)}
    return frozenset(item for item in ids(text) if item not in weak)


def strong_ids(text) -> set:
    """Идентификаторы, которые НАЗЫВАЮТ объект: ник, бренд, код с цифрой, номер.

    Голое сокращение капсом (``VAT``, ``ISIC``, ``WIPO``) — термин сферы, а не имя:
    под ним живут разные вопросы («какой статус регистрации» и «в каком классе
    подавать»), и склейка по нему прячет от человека живой вопрос. Такие слова
    остаются обычной темой и сравниваются по значимым словам.
    """
    return set(_strong_ids_cached(str(text or "")))


def signature(text) -> tuple[set, set]:
    """(идентификаторы, значимые слова) — подпись темы вопроса.

    Порядок важен: в :func:`similarity` и :func:`topic_key` первым идёт набор
    идентификаторов (ник, код, номер) — он «сильнее» обычных слов.
    """
    return ids(text), stems(text)


# ---------------------------------------------------- полярность и значения ---
# Критик волны 34 (C-10): «Доставка на старте бесплатная?» и «…платная?» — НЕ
# один вопрос. Совпадение темы (доставка+старт) не должно склеивать
# противоположные по смыслу формулировки. Здесь — признаки, которые меняют
# ответ: отрицание, антонимы (бесплатно/платно, до/после), разные значения
# одного признака (карта/наличные, январь/февраль) и разные числа (210/250).
# Правило «в сомнении — не склеивать»: при конфликте признаков вопрос ДРУГОЙ.

#: отрицания: «включать» и «не включать» — противоположные вопросы. «Нет» сюда
#: НЕ входит: в утверждении «данных нет» это не полярность вопроса, а факт;
#: «да/нет» как ответы — отдельная группа значений ниже.
_NEG_WORDS = frozenset(("не", "ни", "нельзя", "никогда", "никак"))
#: значения одного признака: (группа, ((метка, префиксы), …)). Разные
#: НЕПЕРЕСЕКАЮЩИЕСЯ метки одной группы — разные вопросы.
_VALUE_GROUPS = (
    ("yes_no", (("yes", ("да",)), ("no", ("нет", "нету")))),
    ("cost", (("free", ("бесплат", "даром", "безвозмезд")),
              ("paid", ("платн", "оплачива", "заплат")))),
    ("handover", (("pickup", ("самовывоз", "самовынос", "выдач")),
                  ("courier", ("курьер", "почт", "перевозчик")))),
    ("pay_method", (("card", ("картой", "карта", "карты", "карте", "карту", "карточкой")),
                    ("cash", ("наличн", "кэш")),
                    ("transfer", ("перевод", "перечислен")))),
    ("before_after", (("before", ("до", "раньше", "прежд")),
                      ("after", ("после", "позже", "поздн", "потом")))),
    ("include", (("include", ("включ", "входит", "добав")),
                 ("exclude", ("выключ", "исключ", "убрат")))),
    ("open_close", (("open", ("открыт", "открыва")),
                    ("close", ("закрыт", "закрыва")))),
    ("up_down", (("up", ("увелич", "повыс", "поднят", "выше", "высок")),
                 ("down", ("уменьш", "сниж", "снизи", "ниже", "низк")))),
    ("unit", (("kg", ("килограмм", "кг")), ("piece", ("штук", "шт")),
              ("liter", ("литр", "л")), ("meter", ("метр", "м")))),
    ("month_edge", (("start", ("начал", "начат", "старт")),
                    ("middle", ("середин",)),
                    ("end", ("конец", "конча", "конц", "заверш", "финал")))),
    ("period", (("jan", ("январ",)), ("feb", ("феврал",)), ("mar", ("март",)),
                ("apr", ("апрел",)), ("may", ("май", "мае")), ("jun", ("июн",)),
                ("jul", ("июл",)), ("aug", ("август",)), ("sep", ("сентябр",)),
                ("oct", ("октябр",)), ("nov", ("ноябр",)), ("dec", ("декабр",)))),
    ("day", (("today", ("сегодня",)), ("tomorrow", ("завтра",)),
             ("yesterday", ("вчера",)))),
)
#: служебные уточнения («на старте», «первые недели»): сами по себе тему не
#: подтверждают — иначе «Доставка на старте: самовывоз?» склеивалась бы с любым
#: вопросом «Доставка на старте…»
_GENERIC_STEMS = frozenset(("старт", "перв", "недел", "сейча"))
_RAW_TOKEN_RE = re.compile(r"[0-9a-zA-Zа-яёА-ЯЁ\-]+")
_ANY_NUMBER_RE = re.compile(r"\d+")
#: ответ, который НЕ является решением: «не знаю» откладывает вопрос, а не
#: закрывает тему (критик C-13; поведение — «не повторять до новой версии ТЗ»)
_UNKNOWN_ANSWERS = ("не знаю", "пока не знаю", "не уверен", "не уверена",
                    "затрудняюсь ответить", "затрудняюсь", "неизвестно",
                    "нет данных", "не решил", "не решила", "хз")


def _value_hit(token: str, value: str) -> bool:
    """Слово несёт значение признака: короткие («до», «май») — только целиком."""
    if len(value) <= 3:
        return token == value
    return token.startswith(value)


@lru_cache(maxsize=8192)
def _polarity_cached(text: str) -> dict:
    value = _norm_cached(text).lower().replace("ё", "е")
    # Внутренние коды (D19, Q3) — метка, а не содержание: их номер не должен
    # делать «D19: …» и «D20: …» разными вопросами (сам код сравнивает ids).
    value = _CODE_RE.sub(" ", value)
    tokens = set(_RAW_TOKEN_RE.findall(value))
    out: dict = {}
    for group, options in _VALUE_GROUPS:
        found = set()
        for label, prefixes in options:
            for prefix in prefixes:
                if len(prefix) <= 3:
                    hit = prefix in tokens
                else:
                    hit = any(token.startswith(prefix) for token in tokens)
                if hit:
                    found.add(label)
                    break
        if found:
            out[group] = frozenset(found)
    numbers = frozenset(_ANY_NUMBER_RE.findall(value))
    if numbers:
        out["numbers"] = numbers
    if any(token in _NEG_WORDS for token in tokens):
        out["neg"] = frozenset(("neg",))
    return out


def polarity(text) -> dict:
    """Признаки, меняющие смысл вопроса: ``{группа: значения}``.

    ``neg`` — есть отрицание (булево); ``numbers`` — числа вопроса; остальные
    группы — значения признака (``cost``: free/paid, ``period``: январь/февраль…).
    Пустой словарь — нейтральный вопрос. Значения — неизменяемые frozenset;
    результат кэшируется по тексту (сравнение вопросов идёт парами).
    """
    return dict(_polarity_cached(str(text or "")))


@lru_cache(maxsize=32768)
def _polarity_conflict_cached(left: str, right: str) -> bool:
    left_p, right_p = _polarity_cached(left), _polarity_cached(right)
    if bool(left_p.get("neg")) != bool(right_p.get("neg")):
        return True
    for group in set(left_p) & set(right_p):
        if group == "neg":
            continue
        if not (left_p[group] & right_p[group]):
            return True
    return False


def polarity_conflict(left, right) -> bool:
    """Вопросы противоположны/различны по признаку — склеивать НЕЛЬЗЯ.

    * отрицание есть только с одной стороны — разный смысл («включать»/«не включать»);
    * у обеих сторон назван один признак, но значения не пересекаются
      (бесплатно/платно, карта/наличные, январь/февраль, 210/250).

    Если признак назван только с одной стороны — это не спор: «Доставка
    бесплатная?» и «Доставка на старте — как?» решает совпадение слов.
    """
    if not isinstance(left, str) or not isinstance(right, str):
        return False
    return _polarity_conflict_cached(left, right)


#: тип вопроса: «когда/срок» (сроки) против «ли/есть/оформлен» (да-нет, статус).
#: Тип назван у обеих сторон и разный — это РАЗНЫЕ вопросы: «Когда оформляем
#: ИП?» и «Оформлен ли ИП?» нельзя склеивать (критик C-11: закрытый вопрос о
#: сроке прятал живой вопрос о статусе).
_TIMING_RE = re.compile(r"\b(когда|срок[а-я]*|дедлайн[а-я]*|дата|дату|даты)\b", re.IGNORECASE)
_STATUS_RE = re.compile(r"\b(ли|оформлен[а-я]*|есть|нужен|нужна|нужно|можно|будет|является)\b",
                        re.IGNORECASE)


@lru_cache(maxsize=8192)
def _question_kind_cached(text: str) -> frozenset:
    value = re.sub(r"\([^()]*\)", " ", _norm_cached(text).lower().replace("ё", "е"))
    out = set()
    if _TIMING_RE.search(value):
        out.add("timing")
    if _STATUS_RE.search(value):
        out.add("status")
    return frozenset(out)


def question_kind(text) -> frozenset:
    """Тип вопроса: ``timing`` (сроки) и/или ``status`` (да-нет, состояние).

    Скобки не участвуют: «Оформлен ли ИП (дата, ОКВЭД…)?» — вопрос о статусе,
    а не о сроке.
    """
    return _question_kind_cached(str(text or ""))


@lru_cache(maxsize=32768)
def _question_kind_conflict_cached(left: str, right: str) -> bool:
    left_kind, right_kind = _question_kind_cached(left), _question_kind_cached(right)
    return bool(left_kind and right_kind and not (left_kind & right_kind))


def question_kind_conflict(left, right) -> bool:
    """Типы вопросов названы и не пересекаются — склеивать нельзя."""
    if not isinstance(left, str) or not isinstance(right, str):
        left_kind, right_kind = question_kind(left), question_kind(right)
        return bool(left_kind and right_kind and not (left_kind & right_kind))
    return _question_kind_conflict_cached(left, right)


def answer_is_unknown(text) -> bool:
    """Ответ «не знаю»/«не уверен» — не решение: вопрос откладывается (C-13).

    Такой ответ НЕ закрывает тему и не становится прежним ответом для повторов:
    руководитель не получил решения, и новый вопрос того же смысла должен быть
    виден человеку (до новой версии ТЗ).
    """
    value = norm(text).lower().replace("ё", "е").strip(" .,!?;:…—-")
    if not value:
        return False
    if value in _UNKNOWN_ANSWERS:
        return True
    return bool(re.match(r"^(пока\s+)?не\s+зна(ю|ем)\b", value))


@lru_cache(maxsize=8192)
def _stems_in_order_cached(text: str) -> tuple:
    out: list = []
    for word in _WORD_RE.findall(_norm_cached(text).lower().replace("ё", "е")):
        if word in _STOP or len(word) < 4:
            continue
        stem = _stem(word)
        if stem not in out:
            out.append(stem)
    return tuple(out)


def stems_in_order(text) -> list:
    """Значимые основы в порядке появления (для выбора темы вопроса)."""
    return list(_stems_in_order_cached(str(text or "")))


@lru_cache(maxsize=8192)
def _topic_key_cached(text: str) -> str:
    word_ids, _words = signature(text)
    if word_ids:
        return sorted(word_ids, key=lambda item: (-len(item), item))[0][:24]
    ordered = _stems_in_order_cached(text)
    if ordered:
        head = ordered[:3]
        return max(head, key=len)[:24]
    return ""


def topic_key(text) -> str:
    """Устойчивый ключ темы: идентификатор, иначе тема из начала вопроса.

    Ключ нужен для группировки в интерфейсе и для реестра закрытых тем; он
    считается из текста, не меняется между чтениями и не зависит от порядка
    вопросов. Из обычных слов берём самое длинное среди первых трёх значимых —
    в русском вопросе тема стоит в начале («Доставка на старте…» → ``достав``),
    а не «городу» из хвоста. Пустой ключ — в вопросе нет значимых слов (тогда
    ключом станет id).
    """
    return _topic_key_cached(str(text or ""))


def _head(text, count: int = 2) -> list:
    """Первые значимые основы вопроса (тема в русском вопросе стоит в начале)."""
    return stems_in_order(text)[:count]


def similarity(left, right) -> float:
    """Насколько два вопроса об одном: доля общих значимых слов от меньшего.

    Правила по старшинству:

    * общий называющий объект (ник, код, номер) И хотя бы одно общее значимое
      слово — та же тема. Один ник/код БЕЗ общего слова — не тема: «Когда платить
      налог по ИНН за январь?» и «Оформлен ли ИП/ИНН на Женю?» — разные
      вопросы (критик C-11);
    * одинаковое НАЧАЛО вопроса и хотя бы два общих НЕслужебных слова («Цена за
      килограмм…»): руководитель переписывает вопрос другими словами, а тема та же;
    * иначе — минимум три общих слова и доля :data:`SIM_MIN` от меньшего
      вопроса. Без этого «доставка» и «смена курьера» схлопнулись бы в один;
    * противоположный смысл (отрицание, бесплатно/платно, до/после, разные
      числа/месяцы) — не тема вовсе (критик C-10).
    """
    left_ids, left_words = signature(left) if isinstance(left, str) else left
    right_ids, right_words = signature(right) if isinstance(right, str) else right
    if isinstance(left, str) and isinstance(right, str):
        if polarity_conflict(left, right) or question_kind_conflict(left, right):
            return 0.0
        left_ids, right_ids = strong_ids(left), strong_ids(right)
    if left_ids and right_ids and left_ids & right_ids:
        if left_words & right_words:
            return 1.0
        return 0.0
    if len(left_words) < SIM_MIN_TOKENS or len(right_words) < SIM_MIN_TOKENS:
        return 0.0
    shared = left_words & right_words
    if len(shared) >= 2 and isinstance(left, str) and isinstance(right, str):
        left_head, right_head = _head(left), _head(right)
        if left_head and left_head == right_head and len(shared - _GENERIC_STEMS) >= 2:
            return 1.0
    if len(shared) < 3:
        return 0.0
    return len(shared) / float(min(len(left_words), len(right_words)))


def is_same_topic(left, right) -> bool:
    """Один и тот же вопрос по смыслу (см. :func:`similarity`)."""
    if isinstance(left, str) and isinstance(right, str) and (
            polarity_conflict(left, right) or question_kind_conflict(left, right)):
        return False
    if _text_key(left) and _text_key(left) == _text_key(right):
        return True
    return similarity(left, right) >= SIM_MIN


def same_answer_topic(left, right) -> bool:
    """Один и тот же вопрос по смыслу — для реестра ОТВЕТОВ (Д78, волна 34).

    :func:`is_same_topic` сравнивает темы по значимым словам и не видит вопроса,
    переписанного с новым уточнением в скобках: «Оформлен ли ИП/ИНН?» и
    «Оформлен ли ИП (микро-предприниматель)/ИНН (номер юрлица) на Женю (дата,
    ОКВЭД, контадор)» — один вопрос, но во втором появились новые слова.

    Правила (по старшинству; критик C-10 ужесточил порог):

    * противоположный смысл (отрицание, бесплатно/платно, до/после, карта/
      наличные, январь/февраль, 210/250) — НЕ один вопрос, даже если слова
      совпадают;
    * дословный текст (``text_key``) — та же тема;
    * общий НАЗЫВАЮЩИЙ объект (ник, код, номер — :func:`ids`, сокращения сферы
      входят) И не меньше двух общих значимых слов при доле ≥ 0.6 от меньшего
      вопроса;
    * ТРИ и больше общих значимых слова при доле ≥ :data:`SIM_MIN` — высокая
      доля совпадения;
    * одинаковое ПЕРВОЕ значимое слово И два общих НЕслужебных слова при доле
      ≥ 0.5 («Канал для проверки спроса…» / «Канал связи…»). Служебные
      уточнения («на старте», «первые недели») тему не подтверждают: иначе
      «Доставка на старте: самовывоз?» склеивалась бы с любым вопросом о
      доставке на старте.

    Голое совпадение сокращения («ИП» в «Какие документы для ИП?» и «Оформлен
    ли ИП?») без общих слов темой не считается — иначе ответ на один вопрос
    молча закрывал бы другой.
    """
    left_text, right_text = norm(left), norm(right)
    if not left_text or not right_text:
        return False
    # Полярность проверяем ДО точного текста: text_key срезает скобки, и
    # «Доставка (бесплатная)?» / «Доставка (платная)?» иначе совпали бы.
    if polarity_conflict(left_text, right_text) or question_kind_conflict(left_text, right_text):
        return False
    if _text_key(left_text) and _text_key(left_text) == _text_key(right_text):
        return True
    left_named, right_named = ids(left_text), ids(right_text)
    named = left_named & right_named
    # Два и больше ОДИНАКОВЫХ называющих объекта и одно начало темы — та же
    # тема, даже если глагол переписан другой формой: «Можно ли подать запрос в
    # СЭС до появления ИНН?» / «Можно ли подавать в СЭС до ИНН?» — один
    # вопрос (закрытая тема не оживает). Голое совпадение одного id сюда НЕ
    # входит: «Когда платить налог по ИНН…» не прячется (критик C-11).
    if len(left_named) >= 2 and left_named == right_named:
        left_head = stems_in_order(left_text)[:1]
        right_head = stems_in_order(right_text)[:1]
        if left_head and right_head and left_head[0][:4] == right_head[0][:4]:
            return True
    # Слова сравниваем БЕЗ самих идентификаторов и БЕЗ содержимого скобок:
    # «VAT (налог)» и «ISIC (классификатор)» — расшифровки, а не тема вопроса.
    # «оквэд» к тому же и id, и слово в stems — голого совпадения id не хватает.
    def words(value, own_ids, strip_parens: bool):
        flat = re.sub(r"\([^()]*\)", " ", value) if strip_parens else value
        return stems(flat) - own_ids

    left_words = words(left_text, left_named, True)
    right_words = words(right_text, right_named, True)
    shared = left_words & right_words
    # Короткий вопрос без уточнений: совпал весь набор значимых слов (порядок и
    # служебные слова не важны) — это тот же вопрос («Нужна ли предоплата?» /
    # «Предоплата нужна?»). Полярность уже проверена выше.
    if left_words and left_words == right_words:
        return True
    if not shared:
        # Один называющий объект без общего значимого слова темой не делает.
        return False
    smaller = min(len(left_words), len(right_words)) or 1
    ratio = len(shared) / float(smaller)
    if named and len(shared) >= 2 and (ratio >= 0.8 or (ratio >= 0.6 and len(shared) >= 4)):
        return True
    if len(shared) >= 3 and ratio >= SIM_MIN:
        # Три общих слова сами по себе слабы: у двух РАЗНЫХ вопросов одной
        # комнаты («задачи», «агенты», имя системы) их тоже три. Подтверждение —
        # одно слово темы в начале, четыре общих слова или вложенность набора
        # (одна формулировка короче и целиком входит в другую).
        left_head = stems_in_order(left_text)[:1]
        right_head = stems_in_order(right_text)[:1]
        if (left_head and left_head == right_head) or len(shared) >= 4 \
                or left_words <= right_words or right_words <= left_words:
            return True
    # Оба вопроса начинаются с одного слова темы и делят ещё хотя бы одно
    # НЕслужебное значимое слово: «Канал для проверки спроса: бот, QR или
    # вручную?» и «Канал связи (бот / QR / вручную)…» — одна тема. Здесь скобки
    # НЕ срезаем: перечень способов часто и стоит в скобках. Долю ограничиваем,
    # чтобы длинный хвост не склеивал разные вопросы по общему первому слову.
    shared_all = words(left_text, left_named, False) & words(right_text, right_named, False)
    stronger = shared_all - _GENERIC_STEMS
    if len(shared_all) >= 2 and len(stronger) >= 2:
        left_head = stems_in_order(left_text)[:1]
        right_head = stems_in_order(right_text)[:1]
        smaller_all = min(len(words(left_text, left_named, False)),
                          len(words(right_text, right_named, False))) or 1
        if left_head and left_head == right_head and len(shared_all) / float(smaller_all) >= 0.5:
            return True
    return False


def _answered_entries(questions, stored=None) -> list:
    """Реестр ОТВЕТОВ по задаче: тема → прежний ответ (Д78, волна 34).

    Два источника, оба только чтение: вопросы текущей детали, у которых уже есть
    ответ (по ним работает тематическое сравнение), и реестр ответов задачи
    (``rec["answers"]``) — для вопросов, вернувшихся в новой версии свода. У
    записи реестра нет надёжной связи «ответ → вопрос», поэтому она закрывает
    только дословного близнеца; тематическое сравнение — по вопросам детали.
    """
    out: list = []
    seen: set = set()

    def add(question_id, text, answer, at, source: str) -> None:
        text, answer = norm(text), norm(answer)
        if not text or not answer:
            return
        # «Не знаю» — не решение: такой ответ не закрывает тему и не служит
        # прежним ответом для новых вопросов (C-13, отложено до новой версии ТЗ).
        if answer_is_unknown(answer):
            return
        key = (str(question_id or ""), _text_key(text))
        if key in seen:
            return
        seen.add(key)
        out.append({"id": str(question_id or ""), "text": text, "answer": answer,
                    "answered_at": int(at or 0) or None, "source": source})

    for item in questions or []:
        if isinstance(item, dict):
            add(item.get("id"), raw_text(item), answer_text(item), item.get("answered_at"), "question")
    records = stored if isinstance(stored, dict) else {}
    for qid, record in records.items():
        if not isinstance(record, dict):
            continue
        state = str(record.get("status") or "").lower()
        if record.get("dismissed") or state in ("dismissed", "postponed", "waiting_explanation"):
            continue
        answer = norm(record.get("text"))
        text = norm(record.get("question_text") or record.get("question"))
        if not answer or not text:
            continue            # старая запись без текста вопроса — сравнивать не с чем
        add(qid, text, answer, record.get("at"), "record")
    return out


def not_repeat_ids(stored=None) -> set:
    """Вопросы, про которые человек сказал «это не повтор» (W34-G3, P1-5).

    Отметка живёт в реестре ответов задачи (``rec["answers"][qid]``) и сильнее
    автоматического правила темы: повтор, который человек вернул в список, больше
    не прячется и не считается в «Скрыто повторов».
    """
    out: set = set()
    records = stored if isinstance(stored, dict) else {}
    for qid, record in records.items():
        if isinstance(record, dict) and record.get("not_repeat"):
            out.add(str(qid))
    return out


def find_repeat(question, entries) -> dict | None:
    """Прежний ответ, который закрывает этот вопрос как повтор (или None).

    Свой собственный id повтор не закрывает (это тот же вопрос), и уже снятый
    человеком вопрос повтором не считается.
    """
    if not isinstance(question, dict) or not isinstance(entries, list):
        return None
    if question.get("answered") or question.get("dismissed"):
        return None
    text = raw_text(question) or norm(question.get("text"))
    if not text:
        return None
    own_id = str(question.get("id") or "")
    key = _text_key(text)
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        entry_id = str(entry.get("id") or "")
        if entry_id and entry_id == own_id:
            continue
        other = norm(entry.get("text"))
        if not other or not answer_text({"answered": True, "answer": entry.get("answer")}):
            continue
        # «Не знаю» — не решение: такой ответ не делает вопрос повтором (C-13).
        if answer_is_unknown(entry.get("answer")):
            continue
        if key and key == _text_key(other):
            return entry
        if entry.get("source") == "record":
            # Ответ живёт только в реестре записи: там нет надёжной связи «ответ →
            # вопрос», поэтому закрываем лишь дословного близнеца. Тематический
            # повтор ищем по вопросам САМОЙ детали — это ответы этой задачи.
            continue
        if same_answer_topic(text, other):
            return entry
    return None


def repeat_item(question) -> dict:
    """Пункт ``questions_repeat.items`` контракта K2: что скрыто и чей это ответ."""
    return {"id": str(question.get("id") or ""),
            "text": norm(question.get("text")) or raw_text(question),
            "answered_ref": str(question.get("repeat_of") or "") or None,
            "answered_at": question.get("answered_at") or None}


def _is_waiting(question: dict) -> bool:
    """Вопрос ещё ждёт ответа (не отвечен, не снят, не отложен)."""
    if question.get("answered") or question.get("dismissed"):
        return False
    state = str(question.get("answer_state") or question.get("state") or "").lower()
    return state not in ("answered", "applied", "no_change", "received", "sent", "replied_text",
                         "dismissed", "postponed")


def raw_text(question) -> str:
    """Текст вопроса, который написал руководитель (до переписывания при показе)."""
    if not isinstance(question, dict):
        return ""
    return str(question.get("text_raw") or question.get("text") or "")


def answer_text(question) -> str:
    """Текст ответа человека по вопросу; пусто — ответа нет (Д37).

    Отвеченным считается только вопрос с состоянием ответа и НЕПУСТЫМ текстом:
    снятый («это не вопрос») и отложенный ответом не являются, иначе новый вопрос
    той же темы закрылся бы пустотой — человек остался бы без ответа.
    """
    if not isinstance(question, dict):
        return ""
    if question.get("dismissed") or not question.get("answered"):
        return ""
    for key in ("answer", "answer_text"):
        value = norm(question.get(key))
        if value:
            return value
    closed = question.get("closed_by_answer")
    if isinstance(closed, dict):
        return norm(closed.get("text"))
    return ""


def close_by_answer(question: dict, answered: dict, repeat: bool = False) -> dict:
    """Закрыть вопрос ответом, который человек уже дал по ТОЙ ЖЕ теме (Д37).

    Правило продукта: «ответ не переспрашивается». Руководитель задаёт тот же
    вопрос второй раз (другими словами или с новым ``q_id``) — человек не должен
    отвечать заново: вопрос получает ``answered``, текст прежнего ответа и
    ссылку ``closed_by_answer`` на вопрос, ответивший на тему.

    W34-B (Д78): ``repeat=True`` — это ПОВТОР уже отвеченной темы: вопрос не
    публикуется вовсе, получает ``repeat_of`` (id прежнего вопроса) и попадает
    в ``questions_repeat`` (контракт K2). Повтор — окончательный ответ: он не
    «оживает» при новой версии свода.
    """
    question = question if isinstance(question, dict) else {}
    answer = answer_text(answered)
    if not answer:
        return question
    twin_id = str(answered.get("id") or "")
    question["answered"] = True
    question["answer_state"] = "answered"
    question["answer"] = norm(question.get("answer")) or answer
    question["answered_at"] = answered.get("answered_at") or answered.get("at")
    question["closed_by_answer"] = {"question_id": twin_id, "text": clip(answer, 300),
                                    "at": answered.get("answered_at") or answered.get("at")}
    question["auto_closed"] = "topic_answered"
    question["needs_answer"] = False
    if repeat:
        question["repeat_of"] = twin_id or None
        question["repeat_reason"] = "answered_topic"
    return question


def dedupe(questions, closed_topics=None) -> tuple[list, list]:
    """Схлопнуть смысловые дубли: ``(видимые, скрытые)``.

    ``closed_topics`` — реестр :func:`read_topics`: вопрос о теме, которую человек
    закрыл как «не актуально», не показывается (``duplicate_of`` = id того
    вопроса, ``duplicate_reason`` = ``closed_topic``). Порядок видимых — как был;
    дубли — копии с полями ``duplicate_of``/``topic_key``.

    Правило «не потерять живой вопрос»: ЖДУЩИЙ вопрос скрывается только в пользу
    другого ЖДУЩЕГО того же смысла. Если такой же вопрос уже отвечен или снят,
    новый остаётся видимым — иначе руководитель спросил бы снова, а человек
    вопроса не увидел. История (отвеченные/снятые копии) скрывается всегда: её
    место в «Ответах», а не в списке.
    """
    visible: list = []
    hidden: list = []
    closed = closed_topics if isinstance(closed_topics, dict) else {}
    for question in questions or []:
        if not isinstance(question, dict):
            continue
        text = raw_text(question)
        key = topic_key(text)
        own_id = str(question.get("id") or "")
        waiting = _is_waiting(question)
        found = None
        # 1) тема уже закрыта человеком — «об этом не спрашивать».
        #    W34-F2 (C-11): совпадения ОДНОГО названного объекта НЕДОСТАТОЧНО.
        #    Закрытый вопрос «Оформлен ли ИП/ИНН на Женю?» не прячет «Когда
        #    платить налог по ИНН за январь?» и «Какой ОКВЭД указывать при
        #    регистрации?» — это другие вопросы. Скрываем только тот же вопрос
        #    по смыслу и полярности (same_answer_topic). История (отвеченные и
        #    снятые) остаётся видимой — человек должен видеть свой ответ/снятие.
        if not question.get("answered") and not question.get("dismissed"):
            for entry in closed.values():
                if not isinstance(entry, dict):
                    continue
                if own_id and str(entry.get("question_id") or "") == own_id:
                    continue
                if same_answer_topic(text, str(entry.get("text") or "")):
                    found = (str(entry.get("question_id") or ""), "closed_topic",
                             str(entry.get("topic_key") or key))
                    break
        # 2) такой же вопрос уже показан выше
        if found is None:
            for kept in visible:
                kept_id = str(kept.get("id") or "")
                # Д37: один вопрос — одна тема. Сначала q_id: руководитель переписал
                # текст вопроса, но это ТОТ ЖЕ вопрос (тот же id) — второй карточки нет.
                if own_id and kept_id and own_id == kept_id:
                    found = (kept_id, "duplicate", str(kept.get("topic_key") or key))
                    break
                if not is_same_topic(text, raw_text(kept)):
                    continue
                if not waiting or _is_waiting(kept):
                    found = (kept_id, "duplicate", str(kept.get("topic_key") or key))
                    break
                # Д37: тема уже отвечена — ответ не переспрашивается. Живой вопрос
                # закрывается прежним ответом (не прячется молча: у него есть
                # `closed_by_answer` с текстом ответа).
                # W34-B (Д78): у повтора есть `repeat_of` — он не публикуется.
                if not answer_text(kept):
                    continue          # снятый/отложенный близнец живого вопроса не прячет
                close_by_answer(question, kept, repeat=True)
                waiting = False
                found = (kept_id, "answered_topic", str(kept.get("topic_key") or key))
                break
        if found is None:
            question["topic_key"] = key or ("q_" + str(question.get("id") or ""))
            question.pop("duplicate_of", None)
            visible.append(question)
            continue
        duplicate_of, reason, topic = found
        item = dict(question)
        item["topic_key"] = topic or (key or ("q_" + str(question.get("id") or "")))
        item["duplicate_of"] = duplicate_of or None
        item["duplicate_reason"] = reason
        hidden.append(item)
    return visible, hidden


# --------------------------------------------------------- потолок блокирующих ---

def cap_blocking(questions, cap: int = MAX_BLOCKING) -> int:
    """Оставить не больше ``cap`` блокирующих; остальные — «пакет решений».

    Порядок вопросов не меняется (человек видит те же 3 первых блокирующих, что
    и руководитель задумал). Снятые с блокировки получают ``decision_package:
    true``: интерфейс показывает их компактным списком, работа из-за них не стоит.
    Возвращает число блокирующих после ужима.
    """
    blocking = 0
    for question in questions or []:
        if not isinstance(question, dict):
            continue
        question.pop("decision_package", None)
        if not question.get("blocking"):
            continue
        if blocking < cap:
            blocking += 1
            continue
        question["blocking"] = False
        question["decision_package"] = True
    return blocking


def blocking_count(questions) -> int:
    """Сколько БЛОКИРУЮЩИХ вопросов реально ждёт ответа.

    W30-QA2: раньше считались все вопросы с `blocking:true`, включая уже
    отвеченные и отправленные руководителю. Тогда `questions_summary.blocking`
    расходился с подписью этапа (`stale.stage_hint`, он считает только ждущие), и
    человек видел «3 блокирующих» при двух ждущих. Один признак — `_waiting()`.
    """
    return sum(1 for item in questions or []
               if isinstance(item, dict) and item.get("blocking") and _waiting(item))


#: Состояния, в которых вопрос уже НЕ ждёт ответа человека.
_NOT_WAITING = ("dismissed", "postponed", "answered", "applied", "no_change",
                "received", "sent", "replied_text")


def _waiting(item: dict) -> bool:
    """Ждёт ли вопрос ответа: не снят, не отложен, не отвечен (один признак)."""
    if not isinstance(item, dict):
        return False
    if item.get("dismissed") or item.get("answered"):
        return False
    state = str(item.get("answer_state") or item.get("state") or "").lower()
    return state not in _NOT_WAITING


def open_count(questions) -> int:
    """Сколько вопросов реально ждут ответа (не сняты, не отложены, не отвечены)."""
    return sum(1 for item in questions or [] if _waiting(item))


def summary(questions, hidden=None, closed_topics=None) -> dict:
    """``questions_summary`` контракта §1 (плюс понятные дополнительные счётчики)."""
    visible = [item for item in questions or [] if isinstance(item, dict)]
    states = {}
    for item in visible:
        state = str(item.get("answer_state") or "open")
        states[state] = states.get(state, 0) + 1
    return {"open": open_count(visible),
            "blocking": blocking_count(visible),
            "hidden_duplicates": len([item for item in hidden or [] if isinstance(item, dict)]),
            "closed_topics": len(closed_topics or {}),
            # дополнительные (контракт разрешает добавлять поля):
            "total": len(visible),
            "explained": states.get("explained", 0),
            "postponed": states.get("postponed", 0),
            "dismissed": states.get("dismissed", 0),
            # W31-A2: `plain_bad` — только реальные проблемы ТЕКСТА (коды, известные
            # сокращения, объём). Отсутствие «зачем»/«откуда» считается отдельно:
            # раньше именно оно красило в «плохие» читаемые вопросы (41 из 41 в Лето).
            "plain_bad": len([item for item in visible if item.get("plain_ok") is False]),
            "plain_incomplete": len([item for item in visible if item.get("plain_form_ok") is False]),
            "rewritten": len([item for item in visible if item.get("text_rewritten")]),
            # Д37: вопросы, закрытые прежним ответом по той же теме (второй раз не спрашиваем)
            "closed_by_answer": len([item for item in visible
                                     if item.get("auto_closed") == "topic_answered"])
                                + len([item for item in hidden or []
                                       if isinstance(item, dict)
                                       and item.get("auto_closed") == "topic_answered"])}


# ------------------------------------------------------------ закрытые темы ---

def topics_path(cfg, room_id):
    """Путь реестра закрытых тем комнаты: ``data/state/<room>/question_topics.json``."""
    from pathlib import Path
    return Path(getattr(cfg, "state_dir")) / str(room_id) / TOPICS_FILE


def read_topics(cfg, room_id) -> dict:
    """Реестр закрытых тем: ``{topic_key: {text, question_id, closed_at, reason}}``."""
    if cfg is None or not room_id:
        return {}
    try:
        data = sf.read_json(topics_path(cfg, room_id), {})
    except Exception:  # noqa: BLE001 - реестр тем вторичен для чтения вопросов
        return {}
    items = data.get("topics") if isinstance(data, dict) else None
    if not isinstance(items, dict):
        return {}
    return {str(key): value for key, value in items.items() if isinstance(value, dict)}


def _write_topics(cfg, room_id, topics: dict) -> dict:
    data = {"room": str(room_id), "topics": topics,
            "updated_at": int(time.time())}
    path = topics_path(cfg, room_id)
    with sf.lock_for(path):
        sf.write_json_atomic(path, data)
    return topics


def close_topic(cfg, room_id, question, reason: str = "", at: int | None = None) -> dict:
    """Запомнить закрытую тему («об этом не спрашивать»). Возвращает запись."""
    if not isinstance(question, dict) or cfg is None or not room_id:
        return {}
    text = str(question.get("text") or "")
    key = str(question.get("topic_key") or topic_key(text) or ("q_" + str(question.get("id") or "")))
    entry = {"topic_key": key, "text": clip(text, 200),
             "question_id": str(question.get("id") or "") or None,
             "closed_at": int(at or time.time()), "reason": clip(reason or "", 200) or None,
             "request": question.get("request_id") or None}
    topics = read_topics(cfg, room_id)
    topics[key] = entry
    _write_topics(cfg, room_id, topics)
    return entry


def reopen_topic(cfg, room_id, question) -> bool:
    """Убрать тему из реестра закрытых (человек нажал «Вернуть»). True — было."""
    if cfg is None or not room_id:
        return False
    text = str((question or {}).get("text") or "")
    key = str((question or {}).get("topic_key") or topic_key(text) or "")
    topics = read_topics(cfg, room_id)
    removed = False
    for name in ([key] if key else []):
        if name in topics:
            topics.pop(name, None)
            removed = True
    if not removed and text:
        for name, entry in list(topics.items()):
            if is_same_topic(text, str(entry.get("text") or "")):
                topics.pop(name, None)
                removed = True
    if removed:
        _write_topics(cfg, room_id, topics)
    return removed


def closed_line(topics, limit: int = CLOSED_LINE_MAX) -> str:
    """Строка «не спрашивать об этом» для контракта руководителя (≤ ``limit``)."""
    if not isinstance(topics, dict) or not topics:
        return ""
    items = [entry for entry in topics.values() if isinstance(entry, dict) and entry.get("text")]
    items.sort(key=lambda item: int(item.get("closed_at") or 0))
    texts = [clip(item.get("text"), 120) for item in items]
    line = "Об этом Михаил уже сказал «не актуально» — повторно не спрашивай: " + "; ".join(texts) + "."
    return line if len(line) <= limit else clip(line, limit)


# ------------------------------------------------------- общая форма списка ---

def _norm_options(raw) -> list[dict]:
    out: list[dict] = []
    for index, item in enumerate(raw or []):
        if isinstance(item, str):
            label, consequence, recommended = item, "", False
        elif isinstance(item, dict):
            label = str(item.get("label") or item.get("text") or "").strip()
            consequence = norm(item.get("consequence") or item.get("effect") or "")
            # K3 (волна 38): рекомендуемый вариант помечается в контракте
            recommended = bool(item.get("recommended") or item.get("is_recommended")
                               or item.get("recommendation") is True
                               or str(item.get("recommended") or "").lower() in ("true", "1", "yes"))
        else:
            continue
        if not label:
            continue
        out.append({"id": str((item or {}).get("id") or "o%d" % (index + 1))
                    if isinstance(item, dict) else "o%d" % (index + 1),
                    "label": clip(label, 120),
                    "consequence": clip(consequence, MAX_CONSEQUENCE),
                    "recommended": bool(recommended)})
    return out[:MAX_OPTIONS]


def decorate(question, closed_topics=None, source=None) -> dict:
    """Проставить вопросу поля контракта §1 (``why/context/options/blocking/…``).

    W31-A2: перед проверкой текст переписывается для человека (:func:`humanize`),
    исходник остаётся в ``text_raw`` — по нему считаются тема и дубли, и он же
    уходит в ``plain_source_*``, чтобы руководитель видел свою формулировку.
    ``source`` — ``{"task": …, "card": …, "kind": "card"|"comment"}``: из него
    собирается строка «откуда взялось», если её не заполнил руководитель.
    """
    question = question if isinstance(question, dict) else {}
    stored_raw = norm(question.get("text_raw") or "")
    current = str(question.get("text") or "")
    human = {"code": str(question.get("code") or ""), "codes": [], "options": [], "note": ""}
    if stored_raw:
        raw_text, text = stored_raw, current          # уже переписан раньше
    else:
        raw_text = norm(current)
        human = humanize(raw_text, question.get("options"))
        text = human["text"]
        if text and text != raw_text:
            question["text_raw"] = raw_text
            question["text_rewritten"] = True
            question["text"] = text
        if human.get("code") and not question.get("code"):
            question["code"] = human["code"]
    why = clip(question.get("why"), MAX_WHY)
    context = clip(question.get("context"), MAX_CONTEXT)
    options = _norm_options(question.get("options"))
    if not options and human.get("options"):
        options = _norm_options(human["options"])
    if not context and isinstance(source, dict):
        auto = source_line(source.get("task") or "", source.get("card") or "",
                           source.get("kind") or "card")
        if auto:
            context = auto
            question["context_source"] = "provenance"
    plain_ok, issues = plain_check(text, why, context, options)
    question["why"] = why or None
    question["context"] = context or None
    question["options"] = options
    recommendation = clip(question.get("recommendation"), 160)
    if recommendation:
        for option in options:
            if str(option.get("id") or "") == recommendation \
                    or norm(option.get("label")).lower() == recommendation.lower():
                option["recommended"] = True
                recommendation = str(option.get("label") or recommendation)
                break
    if not recommendation:
        recommended = [option.get("label") for option in options if option.get("recommended")]
        recommendation = recommended[0] if recommended else ""
    question["recommendation"] = recommendation or None
    question["blocking"] = bool(question.get("blocking"))
    question.setdefault("topic_key", topic_key(raw_text or text) or ("q_" + str(question.get("id") or "")))
    question["plain_ok"] = plain_ok
    question["plain_issues"] = issues
    question["plain_form_ok"] = plain_form_ok(why, context)
    if raw_text and raw_text != text:
        src_ok, src_issues = plain_check(raw_text, why, context, options)
        question["plain_source_ok"] = src_ok
        question["plain_source_issues"] = src_issues
    if human.get("note"):
        question["consequence_note"] = clip(human["note"], MAX_CONSEQUENCE)
    question.setdefault("explanation", None)
    question.pop("duplicate_of", None)
    return question


def _tree_titles(detail: dict) -> list:
    """Заголовки карточек дерева задачи — для строки «откуда вопрос» (W31-A2).

    Корневую карточку (её заголовок — сама задача) пропускаем: приписать вопрос
    задаче, из которой он и так пришёл, значит не сказать ничего.
    """
    out: list = []
    task_title = norm((detail or {}).get("title") or (detail or {}).get("title_short") or "")

    def walk(nodes):
        for node in nodes or []:
            if not isinstance(node, dict):
                continue
            title = norm(node.get("title"))
            if (title and title != task_title and len(title) <= 90
                    and str(node.get("role") or "") not in ("root", "lead", "dir")):
                out.append((title, stems(title)))
            walk(node.get("children"))

    walk((detail or {}).get("tree"))
    return out


def card_title_of(text, titles) -> str:
    """Карточка, из которой пришёл вопрос: заголовок с максимумом общих слов.

    Связи «вопрос → карточка» в ответе движка нет (у вопросов только ``source:
    card``), поэтому сопоставляем по значимым словам и требуем минимум два общих:
    одно общее слово — это совпадение темы комнаты, а не происхождение, и
    приписывать вопрос чужой карточке нельзя.
    """
    words = stems(text)
    best, score = "", 0
    for title, title_stems in titles or []:
        shared = len(words & title_stems)
        if shared > score:
            best, score = title, shared
    return best if score >= 2 else ""


def shape(detail: dict, room_id: str = "", cfg=None, stored=None, persist: bool = True) -> dict:
    """Довести вопросы запроса до контракта W30 §1 (одно место для всех чтений).

    Делает: переписывание машинных формулировок для показа (:func:`humanize`),
    строку «откуда взялось» из происхождения вопроса, поля формы у каждого
    вопроса, скрытие смысловых дублей и вопросов закрытых тем, потолок
    блокирующих (3), ``questions_summary`` и ``stage_hint``.
    Ничего не пишет (кроме чтения реестра тем) и не вызывает моделей; повторный
    вызов на уже обработанной детали не ломает её, а пересчитывает то же самое.
    """
    if not isinstance(detail, dict):
        return detail
    questions = [item for item in (detail.get("open_questions") or []) if isinstance(item, dict)]
    if not questions:
        detail["questions_summary"] = summary([], [], read_topics(cfg, room_id) if cfg else {})
        detail["questions_summary"]["repeats"] = 0
        detail["questions_repeat"] = {"hidden_count": 0, "items": []}
        detail["stage_hint"] = ""
        _attach_question_gate(detail, room_id, cfg, stored, persist=persist)
        return detail
    topics = read_topics(cfg, room_id) if (cfg is not None and room_id) else {}
    task_title = detail.get("title_short") or detail.get("title") or ""
    titles = _tree_titles(detail)
    decorated = []
    for question in questions:
        item = dict(question)
        item.setdefault("request_id", detail.get("id"))
        kind = str(item.get("source") or "card")
        source = {"task": task_title,
                  "card": card_title_of(raw_text(item), titles) if kind == "card" else "",
                  "kind": kind}
        decorated.append(decorate(item, topics, source))
    # C-13: «не знаю»/«не уверен» — не решение. Вопрос откладывается (не ждёт
    # ответа и не считается отвеченным), а его тема НЕ закрывает новые вопросы:
    # спросить ту же тему снова можно в новой версии ТЗ (повтор не склеиваем).
    for item in decorated:
        if item.get("answered") and answer_is_unknown(answer_text(item)):
            item["answered"] = False
            item["answer_state"] = "postponed"
            item["answer_unknown"] = True
            item["needs_answer"] = False
    # W34-B (Д78): реестр ответов задачи. Вопрос, чья тема уже отвечена (пусть и
    # под другим id и другими словами), НЕ публикуется: он закрывается прежним
    # ответом и уходит в `questions_repeat` (контракт K2). Проверка до dedupe —
    # чтобы ответ, живущий только в реестре записи, тоже закрывал повтор.
    answered = _answered_entries(decorated, stored)
    # W34-G3 (P1-5): «Это не повтор, показать» — человек вернул вопрос в список.
    # Отметка в реестре ответов задачи сильнее автоматического сравнения темы.
    not_repeat = not_repeat_ids(stored)
    if answered:
        for item in decorated:
            if item.get("answered") or not _is_waiting(item):
                continue
            if str(item.get("id") or "") in not_repeat:
                continue
            twin = find_repeat(item, answered)
            if not twin:
                continue
            close_by_answer(item, {"id": twin.get("id"), "answered": True,
                                   "answer": twin.get("answer"),
                                   "answered_at": twin.get("answered_at")}, repeat=True)
    visible, hidden = dedupe(decorated, topics)
    # W34-G3 (P1-5): «это не повтор» сильнее и склейки темы в dedupe. Вопрос,
    # который человек вернул, снова виден; следы автоматического закрытия снимаем.
    if not_repeat:
        kept = [it for it in hidden if isinstance(it, dict)
                and str(it.get("id") or "") in not_repeat]
        if kept:
            hidden = [it for it in hidden if it not in kept]
            for it in kept:
                for field in ("duplicate_of", "duplicate_reason", "repeat_of",
                              "repeat_reason", "closed_by_answer", "auto_closed"):
                    it.pop(field, None)
                it["answered"] = False
                it["answer_state"] = "open"
                it["needs_answer"] = True
                it.pop("answer", None)
                it.pop("answered_at", None)
            visible.extend(kept)
    repeats: list = []
    shown: list = []
    for item in visible:
        if item.get("repeat_of") and str(item.get("id") or "") not in not_repeat:
            repeats.append(repeat_item(item))
            continue
        shown.append(item)
    for item in hidden:
        if isinstance(item, dict) and item.get("repeat_of") \
                and str(item.get("id") or "") not in not_repeat:
            repeats.append(repeat_item(item))
    visible = shown
    cap_blocking(visible)
    detail["open_questions"] = visible
    detail["hidden_duplicate_questions"] = hidden
    # K2: счётчик «скрыто повторов: N» с раскрытием. Поле есть всегда (0 — тоже
    # ответ), старые клиенты его не читают и работают как раньше.
    # W34-G3: у пункта есть задача — вкладка «От вас нужно» складывает повторы
    # всех задач комнаты и обязана показать ту же цифру, что и деталь.
    for entry in repeats:
        if detail.get("id"):
            entry.setdefault("request_id", str(detail.get("id")))
    detail["questions_repeat"] = {"hidden_count": len(repeats), "items": repeats}
    if isinstance(detail.get("questions"), list):
        detail["questions"] = visible
    detail["questions_summary"] = summary(visible, hidden, topics)
    detail["questions_summary"]["repeats"] = len(repeats)
    _attach_question_gate(detail, room_id, cfg, stored, persist=persist)
    try:
        from . import stale as stale_mod
    except ImportError:  # pragma: no cover
        import stale as stale_mod  # type: ignore
    detail["stage_hint"] = stale_mod.stage_hint(detail)
    return detail


def _attach_question_gate(detail: dict, room_id: str, cfg, stored, persist: bool = True) -> None:
    """W38-P2 (K3, Д119): привратник вопросов — понятность, дубли, автозакрытие.

    Модуль отдельный (``server/question_gate.py``), вызов безопасный: сбой
    привратника не должен ронять страницу задачи; старые поля вопроса остаются.
    """
    try:
        try:
            from . import question_gate as gate_mod
        except ImportError:  # pragma: no cover - «плоский» импорт
            import question_gate as gate_mod  # type: ignore
        gate_mod.attach(detail, room_id=room_id, cfg=cfg, stored=stored, persist=persist)
    except Exception:  # noqa: BLE001 - привратник вторичен для чтения задачи
        detail.setdefault("questions_open", [])
        detail.setdefault("questions_closed_auto", [])
        detail.setdefault("questions_returned", [])
        if isinstance(detail.get("questions_summary"), dict):
            detail["questions_summary"].setdefault("auto_closed", 0)
            detail["questions_summary"].setdefault("linked_duplicates", 0)


def option_answer(question: dict, option_id) -> str:
    """Текст ответа по выбранному варианту: подпись + последствие (для ветки)."""
    wanted = str(option_id or "")
    for option in (question or {}).get("options") or []:
        if not isinstance(option, dict) or str(option.get("id")) != wanted:
            continue
        label = str(option.get("label") or "").strip()
        effect = str(option.get("consequence") or "").strip()
        return label + (" — " + effect if effect else "")
    return ""


__all__ = ["MAX_BLOCKING", "MAX_TEXT", "MAX_WHY", "MAX_CONTEXT", "MAX_CONSEQUENCE", "MAX_OPTIONS",
           "SIM_MIN", "TOPICS_FILE", "CLOSED_LINE_MAX", "GLOSSARY",
           "norm", "clip", "code_issues", "soft_issues", "plain_check", "plain_form_ok",
           "stems", "stems_in_order", "ids",
           "signature", "polarity", "polarity_conflict", "question_kind",
           "question_kind_conflict", "answer_is_unknown",
           "humanize", "source_line", "raw_text", "answer_text", "close_by_answer",
           "same_answer_topic", "find_repeat", "repeat_item",
           "card_title_of",
           "topic_key", "similarity", "is_same_topic", "dedupe", "cap_blocking",
           "blocking_count", "open_count", "summary", "decorate", "shape", "option_answer",
           "topics_path", "read_topics", "close_topic", "reopen_topic", "closed_line"]
