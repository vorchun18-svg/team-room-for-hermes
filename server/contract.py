"""Тексты карточек для агентов: запрос, критика, доработка (ARCH §5, §12.4).

Единственное место, где собираются тела карточек, которые приложение кладёт
в канбан. Чистые функции: ничего не читают и не пишут, только форматируют
переданные данные и пути из `cfg`.

Тело запроса = текст Михаила ДОСЛОВНО + строка «Команда комнаты…» +
контекст-файлы + огороженный блок КОМНАТА-КОНТРАКТ с реальными путями.
Тело критика = исходный запрос + ответ директора + контракт вердикта.
Тело доработки = запрос + предыдущий ответ + замечания + тот же контракт ответа.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import time
from pathlib import Path

try:  # пакетный и «плоский» импорт (python server/app.py)
    from . import card_budget as budget
    from . import contract_project as project_rules          # W30-B §2: правила проекта
    from .config import room_vault_dir as _room_vault_dir
    from .config import state_md_path as _state_md_path
    from .config import vault_root_dir as _vault_root_dir
except ImportError:  # pragma: no cover
    import card_budget as budget  # type: ignore
    import contract_project as project_rules  # type: ignore  # W30-B §2
    from config import room_vault_dir as _room_vault_dir  # type: ignore
    from config import state_md_path as _state_md_path  # type: ignore
    from config import vault_root_dir as _vault_root_dir  # type: ignore

MAX_NOTE_LEN = 70

#: B-27/B-34 (WAVE19): жёсткое правило мест сохранения файлов. Одно место текста —
#: его берут и контракт руководителя, и блок контекста исполнителя.
FILES_RULE_OPEN = "Правило мест сохранения файлов (обязательно):"

#: B-35 (WAVE19): «Правила комнаты» — служебный блок контракта руководителя.
#: Создаётся приложением, Михаил его не редактирует; внутри — места сохранения
#: файлов (B-27/B-34) и обязанность оценки работы участников (B-35).
ROOM_RULES_OPEN = ("Правила комнаты (проверяет приложение):")
LEADER_DUTY_OPEN = "После завершённой задачи и значимой доработки — оцени работу участников:"

# роли комнаты → русские подписи в теле карточки
ROLE_RU = {"worker": "исполнитель", "critic": "критик", "observer": "наблюдатель", "orchestrator": "директор"}

CONTRACT_OPEN = "<<<КОМНАТА-КОНТРАКТ  (относится ТОЛЬКО к финальному ответу корневой карточки; в подзадачи не копировать)"
CONTRACT_CLOSE = "КОМНАТА-КОНТРАКТ>>>"
CRITIC_OPEN = "<<<КОНТРАКТ-КРИТИКА  (относится ТОЛЬКО к этой карточке; в подзадачи не копировать)"
CRITIC_CLOSE = "КОНТРАКТ-КРИТИКА>>>"

#: режим БРИФ (волна 9, §2): инструкция «не исследуй глубоко, выдай карту».
#: Своя пара маркеров, чтобы блок можно было вырезать на чтении, не трогая
#: служебную «шапку» и не теряя текст Михаила.
BRIEF_OPEN = ("<<<РЕЖИМ БРИФ  (главная задача комнаты: сначала карта проекта, исследование — "
              "в направлениях; в подзадачи не копировать)")
BRIEF_CLOSE = "РЕЖИМ БРИФ>>>"
#: начало блока «КОНТЕКСТ КОМНАТЫ» (context_pack) — тоже служебный, режется на чтении
CONTEXT_BLOCK_MARK = "<<<КОНТЕКСТ КОМНАТЫ"

#: статусы направления (WAVE9 §1) и поля, которые вообще бывают у направления
PLAN_STATUSES = ("proposed", "queued", "running", "waiting_quota", "review", "done", "dropped")
STREAM_FIELDS = ("id", "title", "goal", "owner", "members", "depends_on", "due", "reason")
PATCH_FIELDS = ("title", "goal", "owner", "members", "depends_on", "due", "reason", "status")
MAX_STREAMS = 8
MAX_TITLE = 120
MIN_TITLE = 3

#: строки, которые `build_request_body` дописывает ПОСЛЕ текста Михаила
#: (контракт — отдельно, ниже); на чтении они не показываются пользователю
SERVICE_HEAD_PREFIXES = (
    "Команда комнаты (назначай подзадачи только этим профилям): ",
    "Контекст проекта (файлы комнаты, читать первыми): ",
    "Приложенные файлы (копии, читать при необходимости): ",
)


def _service_markers(marker: str) -> tuple[str, ...]:
    """Маркеры, с которых начинаются служебные блоки (их в интерфейс не показываем)."""
    marks = [BRIEF_OPEN, CONTEXT_BLOCK_MARK]
    if marker:
        marks.insert(0, marker)
    return tuple(m for m in marks if m)


def _leading_service_len(text: str) -> int:
    """Сколько знаков в начале занимают служебные блоки (если они стоят ДО текста).

    Нужно, чтобы «вырезать по первому маркеру» не съело текст Михаила, когда
    служебный блок (контекст комнаты, бриф) оказался выше него: сначала снимаем
    такой блок целиком до закрывающего маркера, и только потом режем остальное.
    """
    start = 0
    while True:
        probe = text[start:].lstrip()
        if not probe:
            return start
        offset = len(text[start:]) - len(probe)
        head = next((m for m in (BRIEF_OPEN, CONTEXT_BLOCK_MARK, CONTRACT_OPEN)
                     if probe.startswith(m)), None)
        if head is None:
            return start
        close = {BRIEF_OPEN: BRIEF_CLOSE, CONTRACT_OPEN: CONTRACT_CLOSE}.get(head, "КОНТЕКСТ КОМНАТЫ>>>")
        end = probe.find(close)
        if end < 0:
            return start          # блока не закрыли — режем как есть, по первому маркеру
        start = start + offset + end + len(close)


def visible_text(body, marker: str = CONTRACT_OPEN) -> str:
    """Текст запроса для интерфейса: только то, что написал Михаил.

    В теле карточки лежит ещё служебная часть для агентов: блок ``КОМНАТА-КОНТРАКТ``,
    режим ``БРИФ`` (волна 9) и блок ``КОНТЕКСТ КОМНАТЫ`` (волна 8), а также
    дописанная «шапка» (команда комнаты, контекст, вложения). Пользователю они не
    нужны, поэтому режем их ТОЛЬКО здесь, на чтении: в самой карточке тело остаётся
    полным, иначе агенты не увидят контракт.

    Режем по ПЕРВОМУ служебному маркеру — но если служебный блок стоит в начале
    тела (перед текстом Михаила), сначала снимаем его целиком, чтобы текст не
    потерялся. Старые карточки режутся по тому же маркеру контракта, так что
    контракт не всплывает и в них. Пользовательский текст, где встретилось слово
    «КОМНАТА-КОНТРАКТ» без полного маркера, не обрезается.
    """
    text = body if isinstance(body, str) else ""
    if not text:
        return ""
    start = _leading_service_len(text)
    if start:
        text = text[start:].lstrip("\n")
    index = -1
    for mark in _service_markers(marker):
        pos = text.find(mark)
        if pos >= 0 and (index < 0 or pos < index):
            index = pos
    if index >= 0:
        text = text[:index]
    lines = text.rstrip("\n").split("\n")
    cut = len(lines)
    while cut > 0:
        line = lines[cut - 1].strip()
        if not line or line.startswith(SERVICE_HEAD_PREFIXES):
            cut -= 1
            continue
        break
    service = any(lines[i].strip().startswith(SERVICE_HEAD_PREFIXES) for i in range(cut, len(lines)))
    if service:
        lines = lines[:cut]
    return "\n".join(lines).rstrip()


# ---------------------------------------------------------------- утилиты

def _p(value) -> str:
    """Путь в нативном для ОС виде (Windows — обратные слэши), пусто → ''."""
    if value is None or value == "":
        return ""
    try:
        return str(Path(value))
    except (TypeError, ValueError):
        return str(value)


def room_id(room: dict) -> str:
    return str(room.get("id") or "")


def room_title(room: dict) -> str:
    return str(room.get("title") or room_id(room) or "Комната")


def state_path(room: dict, cfg) -> str:
    """Путь к STATE.md комнаты — тот же, куда пишет ingest (`config.state_md_path`)."""
    return _p(_state_md_path(cfg, room_id(room)))


def reports_dir(room: dict, slug: str, cfg) -> str:
    """Каталог отчётов конкретного запроса: data/reports/<комната>/<slug>/."""
    return _p(Path(cfg.reports_dir) / room_id(room) / str(slug or ""))


def reportkit_spec(cfg) -> str:
    return _p(Path(cfg.reportkit_dir) / "SPEC.md")


def context_files(room: dict) -> list[str]:
    """Абсолютные пути контекст-файлов комнаты (как есть, без проверки существования)."""
    out: list[str] = []
    for item in room.get("context_files") or []:
        path = _p(item)
        if path and path not in out:
            out.append(path)
    return out


def _short(text: str, limit: int = MAX_NOTE_LEN) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def files_places(room: dict, cfg) -> tuple[str, str]:
    """(папка проекта, зеркальная папка комнаты в Vault) — как их показывает контракт."""
    room = room if isinstance(room, dict) else {}
    project = _p(room.get("project_dir") or "")
    mirror = ""
    try:
        if room_id(room) and _vault_root_dir(cfg) is not None:
            mirror = _p(_room_vault_dir(cfg, room_id(room)))
    except Exception:                          # noqa: BLE001 — cfg может быть неполным
        mirror = ""
    return project, mirror


def files_place_rule(room: dict, cfg, text: str = "", short: bool = False) -> str:
    """Жёсткое правило мест сохранения файлов для контракта (B-27/B-34).

    Одна строка: куда можно, куда нельзя, что будет, если нарушить. Без блокировок —
    приложение только предупреждает и пишет в журнал комнаты.
    """
    project, mirror = files_places(room, cfg)
    tail = ("В другие места — только с разрешения Михаила; иначе пометка «Файл сохранён "
            "вне папки проекта» и журнал.")
    if project and mirror and short:
        # W28-E: в карточке — путь папки проекта; путь зеркала длинный и уже есть в блоке
        # «КОНТЕКСТ КОМНАТЫ», поэтому в короткой версии правила он не повторяется.
        where = (f"итоговые файлы — в папку проекта {project} (подпапка «ГГГГ-ММ-ДД название») "
                 f"и в зеркало комнаты в Obsidian («Материалы»).")
    elif project and mirror:
        where = (f"итоговые файлы — в папку проекта комнаты {project} (подпапка «ГГГГ-ММ-ДД название») "
                 f"и в зеркало комнаты в Obsidian — {mirror}.")
    elif project:
        where = (f"итоговые файлы — в папку проекта комнаты {project} "
                 f"(подпапка «ГГГГ-ММ-ДД название»).")
    elif mirror:
        where = (f"папка проекта не задана — итоговые файлы в зеркало комнаты в Obsidian — {mirror} "
                 f"(подпапка «Материалы»).")
    else:
        where = ("итоговые файлы — только в папку проекта комнаты (она не задана — спроси Михаила, "
                 "где держать результаты, и укажи пути в artifacts).")
    return " ".join([FILES_RULE_OPEN, where, tail])


def leader_duty_rule() -> str:
    """Обязанность руководителя оценить работу и решить про «Особенности» (B-35).

    Один абзац в «Правилах комнаты». W25-M2: сжат до сути (1020 → ~430 знаков) — этот
    абзац уезжает в каждую карточку, а требование к агенту в нём одно: оценить работу и
    оставить отметку `leader_review`. W28-E: ещё короче (≈330), все требования сохранены.
    """
    return " ".join([
        LEADER_DUTY_OPEN,
        "качество работы КАЖДОГО: что получилось, где слабо, что учесть дальше.",
        "Запись в «Особенности» — сам, без согласования с Михаилом (24 записи "
        "и 8 000 знаков; записи Михаила не удаляешь и не переписываешь).",
        'Отметка в metadata: {"leader_review":{"outcome":"no_change|note_added","profiles":[],'
        '"summary":"оценил, записей не нужно"}}; без неё приложение один раз напомнит.', 
    ])


def roster(room: dict) -> list[dict]:
    """Состав комнаты для карточки: [{profile, role, label, note}] без повторов.

    Порядок: руководитель комнаты, участники, критик. Роли — по-русски
    (ключи профилей не меняем, меняем только подписи).
    """
    out: list[dict] = []
    seen: set[str] = set()
    orchestrator = (room.get("orchestrator") or "").strip()
    if orchestrator:
        out.append({"profile": orchestrator, "role": "orchestrator",
                    "label": "руководитель комнаты", "note": ""})
        seen.add(orchestrator)
    for member in room.get("members") or []:
        profile = (member.get("profile") or "").strip() if isinstance(member, dict) else str(member).strip()
        if not profile or profile in seen:
            continue
        seen.add(profile)
        role = str((member.get("role") if isinstance(member, dict) else None) or "worker")
        note = _short(member.get("note") or "") if isinstance(member, dict) else ""
        out.append({"profile": profile, "role": role, "label": ROLE_RU.get(role, role), "note": note})
    critic = (room.get("critic") or "").strip()
    if critic and critic not in seen:
        out.append({"profile": critic, "role": "critic", "label": "критик", "note": ""})
    return out


def team_line(room: dict) -> str:
    """«Команда комнаты (назначай подзадачи только этим профилям): …»."""
    parts: list[str] = []
    for item in roster(room):
        label = "директор комнаты" if item["role"] == "orchestrator" else item["label"]
        tail = f" ({item['note']})" if item["note"] else ""
        parts.append(f"{item['profile']} — {label}{tail}")
    if not parts:
        return ""
    return "Команда комнаты (назначай подзадачи только этим профилям): " + "; ".join(parts)


def critic_settings_line(room: dict) -> str:
    """Строка контракта про критика: настройка комнаты, спрашивать не нужно (W13-E §7).

    Возвращает '' если критика в комнате нет. Руководитель не должен задавать Михаилу
    вопрос «сколько раундов/прогонов критика делать» — это свойство комнаты.
    """
    room = room if isinstance(room, dict) else {}
    critic = str(room.get("critic") or "").strip()
    if not critic:
        return ""
    mode = str(room.get("critic_mode") or "").strip()
    if mode == "until_approved":
        cap = room.get("critic_round_cap") or 12
        value = "проверяет ответ, пока не одобрит полностью (страховочный потолок — %s раундов)" % cap
    else:
        try:
            rounds = max(1, min(5, int(room.get("max_rounds") or 1)))
        except (TypeError, ValueError):
            rounds = 1
        value = "максимум %d раунд(а) проверки" % rounds
    return (f"Проверка критиком ({critic}) настроена в комнате: {value}. Не спрашивай Михаила, "
            "сколько раундов делать, и не добавляй такой вопрос в open_questions.")


def approval_rule(room: dict | None = None) -> str:
    """«Упёрся в блокировку — не обходи» (W22-AP1 §3, контракт руководителя).

    Hermes в карточке комнаты (``-q``) блокирует «опасные» команды сразу, окна
    разрешения у участника нет. Обход запрещён: пользователь решает сам, а запрос
    разрешения приложение находит само. W25-M2: сжато до 3 строк.
    W26-D1: добавлена строка «скрипты — файлом и терминалом, `execute_code` недоступен»:
    без неё агенты снова упирались в недоговорную блокировку.
    W27-E5 §2: правило учитывает уровень автономии комнаты — на «Рабочем» скрипты
    разрешены как класс, на «Свободном» блокируется только список «только с моего да».

    W28-E: сжато до сути (≈700 → ≈300 знаков). Подробный разбор блокировок и уровней
    остаётся в файле устава комнаты (``ensure_contract_file``), карточка несёт правило.
    """
    lines = [
        "«BLOCKED …» в ответе инструмента — НЕ повод обходить запрет другой формулировкой, "
        "другим инструментом или обходным путём: приложение само находит блокировку и "
        "спрашивает Михаила, тебе нужна одна строка — какая команда и зачем.",
        "Скрипты пиши файлом и запускай терминалом (`write_file` + `python файл.py`): "
        "`execute_code` в карточках комнаты недоступен.",
    ]
    level = ""
    try:
        level = str(((room or {}).get("autonomy") or {}).get("level") or "").strip().lower()
    except AttributeError:              # комната может быть не словарём
        level = ""
    if level == "working":
        lines.append("Уровень «Рабочий»: свои скрипты и работа в папке комнаты разрешены; "
                     "удаление, реестр, `sudo`, отправка наружу — вопрос к Михаилу.")
    elif level == "free":
        lines.append("Уровень «Свободный»: почти всё разрешено само, но запрещённое нельзя "
                     "ни обойти, ни согласовать — задай вопрос в `open_questions`.")
    return " ".join(lines)


def svod_rule(room: dict | None = None) -> str:
    """«Свод обновляет приложение» (W20-S1 §1.1, B-36; усилено в B-49).

    Руководителю ЗАПРЕЩЕНО советовать Михаилу «переоткрыть/пере-завершить корень»:
    такого способа нет, версию свода выпускает приложение. W25-M2: три повтора про
    `metadata.svod` сведены в один (текст 1561 → ~560 знаков).
    W28-E: сжато до ≈300 знаков — в карточке остаётся правило, подробности — в файле.
    """
    return " ".join([
        "Свод команды обновляет ПРИЛОЖЕНИЕ, а не ты: карточку обновления оно ставит само.",
        "После доработки ОБЯЗАТЕЛЬНО metadata.svod = "
        '{"note":"<что учтено>","changes":["<что изменилось>"]} — иначе Михаил не увидит правку.',
        "НИКОГДА не советуй Михаилу «переоткрыть» или «пере-завершить» корень; свод вручную "
        "не публикуй.",
        "Решения — дополнение к прежним (сверил весь список — decisions_full: true).",
    ])


#: Предел «Коротко» в metadata свода (W28b, дефект 9) — как в web/js/svod-format.js.
#: 700 знаков хватает на 2–4 законченных предложения (ответ, вывод, что делать);
#: клиент режет по границам предложений и не ставит «…».
SVOD_SHORT_MAX = 700


def svod_public_metadata(meta) -> dict:
    """Поля свода, которые нужны интерфейсу: ``{short, headline}`` (W28b).

    ``metadata.svod`` руководителя живёт в каноне в ``extra`` и целиком в карточку
    ответа не идёт (там заметки версии, список изменений, служебные флаги).
    Интерфейсу из него нужна одна вещь — готовая резолюция ``short``; ``headline``
    оставлен для старых сводов, где поле называлось иначе. Ничего не бросает и не
    придумывает: нет поля — пустой словарь, и клиент собирает «Коротко» сам.

    :param meta: сырой ``metadata.svod`` (словарь или что угодно)
    :returns: ``{}`` или ``{"short": "…"}`` / ``{"headline": "…"}``
    """
    if not isinstance(meta, dict):
        return {}
    out = {}
    for key in ("short", "headline"):
        value = meta.get(key)
        if isinstance(value, str) and value.strip():
            out[key] = value.strip()[:SVOD_SHORT_MAX]
    return out


def summary_format_rule() -> str:
    """«Как оформлять итог» — один короткий блок для любой карточки (W24-N1 §2.5).

    Замечание Михаила 18.11: свод приходил «наскальной живописью» — сплошной
    абзац, перечни «1) … 2) … 3) …» внутри строки, пути в тексте. Приложение
    теперь нормализует текст само (`web/js/svod-format.js`), но писать структуру
    всё равно дешевле, чем разбирать: этот блок объясняет ФОРМАТ ответа.

    Умышленно короткий: он попадает в каждую карточку (руководителя, доработки,
    направления), поэтому его вклад в тело не должен быть больше 900 знаков.
    W28-E: сжато до ≈480 знаков (было ≈900): перечень разделов и правила вёрстки
    остались, пояснения к ним — в файле устава.
    W28b (дефект 9): в блок добавлено поле ``metadata.short`` — готовая резолюция:
    интерфейс показывает её в «Коротко» как есть (раньше собирал сам из первого
    абзаца и обрывал троеточием).
    """
    return " ".join([
        "Как оформлять итог: в metadata.short — 2–4 предложения (ответ, вывод, "
        "что делать), до %d знаков;" % SVOD_SHORT_MAX,
        "«Коротко» — первой строкой, другими словами;",
        "дальше — только нужные разделы («## Что сделано» и подобные);",
        "перечни — списками, по пункту в строке;",
        "числа и сроки — таблицей, пути — в обратных кавычках (`C:/папка/файл.md`): приложение "
        "сделает кнопки;",
        "поиск — раздел «## Найдено» (блок ```найдено: название, тип, где, описание, отношение```);",
        "не писать HTML, не повторять вопрос целиком.",
    ])


#: W33 (K1/K2): правила ТЗ и картины свода — для карточки выжимка, в файл устава
#: полные тексты пакетов (`contract_w33_spec`, `contract_w33_picture`). Выжимка
#: умышленно короткая: короткий устав уже упирается в `card_budget.CONTRACT_SHORT_MAX`,
#: и рост текста вытесняет перечень полей `metadata` (tests/test_card_budget.py).
W33_CARD_RULES = (
    "ТЗ — блок `tz` (строка «Что будет результатом» обязательна: `result`: "
    "kind document|answer|changes|action, what, path; новая версия — только с ним), "
    "картина — `picture`, сверка — `final_check`; детали — в файле устава.")


def w33_rules(short: bool = True) -> str:
    """Правила волны 33: короткая выжимка в карточку или полный текст в файл устава.

    ``short=False`` — тексты `SECTION_TEXT` пакетов S1/S2 целиком (имя модуля
    спрашивается лениво: без пакета правило просто не добавляется).
    """
    if short:
        return W33_CARD_RULES
    parts = []
    for name in ("contract_w33_spec", "contract_w33_picture"):
        try:
            module = importlib.import_module("server." + name)
        except ImportError:                      # pragma: no cover - устав без пакета
            continue
        text = str(getattr(module, "SECTION_TEXT", "") or "").strip()
        if text:
            parts.append(text)
    return "\n\n".join(parts)


DUTY_RESULT_OPEN = "Блок «результат» (обязателен для дежурства комнаты):"


def duty_result_block() -> str:
    """Контракт исполнителя дежурства — машинный блок `результат` (W27-E7 §3).

    Его читает `server/duty_rules.parse_result`: без блока Team Room не знает,
    что нашло дежурство и что предлагать человеку. Держим коротко: текст попадает
    в задание крона, а не в карточку.
    """
    return "\n".join([
        DUTY_RESULT_OPEN,
        "```результат",
        "изменилось: да|нет",
        "сделано: <одной строкой, что сделано>",
        "обнаружено: <одной строкой, что нашли; «ничего» — если пусто>",
        "предложения:",
        "  - что: <что предлагаешь сделать>",
        "    почему: <почему это важно>",
        "    действие: <создать дело|шаг|вопрос|ничего>",
        "ссылки:",
        "  - <путь или адрес>",
        "```",
        "«изменилось: нет» — тихая строка в журнале: ничего не создаётся и никто не ждёт. "
        "Наружу (письмо, платёж, задача в чужой системе) ничего не отправляй — только "
        "предлагай: отправку решает человек.",
    ])


def duty_proposal_rule() -> str:
    """Необязательное предложение дежурства от руководителя (W27-E7 §3).

    Руководитель видит повторяющуюся работу — и предлагает регулярную проверку.
    Это предложение, а не создание: крон появляется только по «Создать».
    """
    return " ".join([
        "Если в комнате одна и та же работа повторялась 2–3 раза или важна по срокам, "
        "предложи регулярную проверку (дежурство) — необязательный блок:",
        "```предлагаю дежурство, название: <…>, зачем: <…>, когда: <0 9 * * 1-5>, "
        "что проверять: <…>, при изменении: <что делать>```",
        "Это только предложение: создание — по кнопке человека, не больше двух в неделю, "
        "и отказ запоминается.",
    ])


def _metadata_lines(slug: str = "") -> list[str]:
    """Перечень полей `metadata` — один раз, в корневой карточке (W25-M2).

    Раньше это был рассказ на 5 124 знака в КАЖДОЙ карточке: у руководителя он
    нужен (он заполняет поля), у доработки — нет (там важны `changes`,
    `version_reason` и `svod`). Поэтому описание сжато до «поле + форма + одна
    ремарка»: смысл полей живёт в `docs/AGENT-GUIDE.md`, здесь — форма.
    """
    base = [
        "metadata (все поля необязательны; форма — здесь, смысл — docs/AGENT-GUIDE.md):",
        '  title: "<название, 3–60 знаков>";  next_steps: [{"text","owner","due","from_question"?}]',
        '  open_questions: [{"text","why","context","options":[{"id","label","consequence"}],'
        '"blocking":true|false,"for":"mikhail|<профиль>"}];  future_questions: ["…"]',
        '  decisions: [{"text","why","status":"proposed|accepted|rejected","q_id"?,"id"?}];  '
        'decisions_retracted: ["d_…"]',
        '    # решение — по ТЕМЕ и q_id: повтор темы обновляет прежнее, нового не создаёт; '
        '«— принято/закрыто/снято/отклонено» — не «предложено»; карточка свода перечисляет '
        'только {"id","status"} и новых решений не заводит (W32-A1).',
        '  reaction: {"question_id"|"decision_id","outcome":"read|applied|no_change","cards":["t_…"],'
        '"changes":N}   # реакции на ответ',
        '  leader_review: {"outcome":"no_change|note_added","profiles":[],"summary"}',
        '  svod:         {"note","changes":[],"decisions_full":true|false}',
        '  stage:        {"current":"<id фазы>","phases":[{"id","title","status","note"}]}',
        '  artifacts:    [{"path","title","kind"}]',
    ]
    extra = [
        '  phases_proposal: [{"title","description"}]   # 3–8 этапов: предложение, решает человек',
    ]
    return base, extra


CONTRACT_FILE_NAME = "КОМНАТА-КОНТРАКТ.md"

#: потолок блокирующих вопросов на задачу (W30-A §1, правило продукта)
MAX_BLOCKING_QUESTIONS = 3


def _w34_questions_rule(short: bool = False) -> str:
    """Правило «не спрашивать о том, что уже отвечено» (волна 34, Д78).

    Текст живёт в своём модуле `contract_w34_questions`; здесь только ленивое
    подключение — без пакета правило просто не добавляется.
    """
    try:
        try:
            from . import contract_w34_questions as mod
        except ImportError:                     # pragma: no cover - «плоский» импорт
            import contract_w34_questions as mod  # type: ignore
    except Exception:                           # noqa: BLE001 - контракт важнее правила
        return ""
    try:
        return mod.section_text(short=short).strip()
    except Exception:                           # noqa: BLE001
        return ""


def questions_rule(short: bool = False) -> str:
    """Как задавать вопросы Михаилу (W30-A §2): форма, язык, объём, потолок.

    Дефект 13: вопросы писались «для себя» — с кодами D19/G1/ISIC, без «зачем» и
    «откуда взялось», и человек не понимал, о чём его спрашивают. Здесь правило
    одной строкой для карточки (``short=True``) и с примерами — для полного
    устава файлом. Примеры нейтральные (химчистка/грузоперевозки).
    """
    if short:
        # Одна строка, но приоритет 0: без неё руководитель снова пишет «D19: …?»,
        # и человек не понимает вопроса (дефект 13). Подробности и примеры — файлом.
        text = ("Вопросы Михаилу — по-человечески: без кодов (D19, G1, ISIC, номера) без "
                "расшифровки в скобках, с «зачем» и «откуда взялось», варианты — с последствиями; "
                "блокирующих — не больше %d на задачу, остальное одним пакетом решений; дубли по "
                "смыслу не задавай." % MAX_BLOCKING_QUESTIONS)
        extra = _w34_questions_rule(short=True)
        return text + (" " + extra if extra else "")
    parts = [
        "Как задавать вопросы Михаилу (он не специалист и не помнит кодов):",
        "1) Форма — `open_questions` в metadata, у каждого пункта: text (вопрос, до 300 "
        "знаков), why (зачем нужен ответ и что от него зависит), context (откуда взялось — "
        "2–4 предложения, до 600 знаков), options (0–4 варианта {id, label, consequence}: "
        "что будет при каждом), blocking (true — без ответа работа стоит; по умолчанию false).",
        "2) Язык — как объяснил бы знакомому: без внутренних кодов (D19, G1, ISIC, номера "
        "классификаторов) либо с расшифровкой в скобках: «микропредприятие (VAT)». Одна мысль "
        "— один вопрос; не диссертация.",
        "3) Потолок: блокирующих — не больше %d на задачу, остальное уходит одним «пакетом "
        "решений» (blocking:false). Дубли по смыслу не задавай: сервер их скроет и посчитает "
        "в hidden_duplicates." % MAX_BLOCKING_QUESTIONS,
        "4) Хорошо: «Отдаём деликатную стирку подрядчику (дешевле на 12 зн. за кг, но +1 день) "
        "или стираем сами? Зачем: от этого зависит цена в прайсе. Варианты: подрядчик — "
        "дешевле, дольше; сами — дороже, срок держим.» Плохо: «Применяем ли D19 к G1?» — коды "
        "без расшифровки, непонятно, о чём речь и что решать.",
        "5) Пояснение к вопросу (когда человек нажал «Пояснить» или видно, что непонятно) — "
        "строкой `[Руководитель · пояснение по вопросу <id>] <простыми словами>`: оно "
        "показывается ПРЯМО под вопросом, текст вопроса не меняется.",
    ]
    extra = _w34_questions_rule()
    if extra:
        parts.append(extra)
    return "\n".join(parts)


#: метка блока плана в metadata руководителя (W32-B1)
PLAN_STAGES_OPEN = "План задачи (этапы работы):"


def stages_rule(short: bool = False) -> str:
    """Раздел «этапы» (W32-B1, дефекты 36/42/45): изучение → предварительная карта.

    Человек проходит карту ПУНКТ ЗА ПУНКТОМ, поэтому руководитель обязан выдать план
    предложением и не запускать исполнителей до согласования. Пункты — `plan_items` в
    metadata (JSON в тексте комментария, как `[Руководитель · оценка задачи]`); форма
    одна на сервер и интерфейс. Короткая версия — в карточку, подробная — в устав файлом.
    """
    if short:
        return (PLAN_STAGES_OPEN + " изучение → предварительная карта (что сделано, что нет, "
                "шаги, вопросы) — ПРЕДЛОЖЕНИЕ: исполнителей не запускай до согласования. "
                "Пункты — `plan_items` в metadata ([{id, text, kind: step|question|decision|risk}]); "
                "человек отвечает по каждому (согласен / не согласен со своим вариантом / "
                "нужен материал / обсудить); ветки и подзадачи — только предложением.")
    return "\n".join((
        PLAN_STAGES_OPEN,
        "1) Порядок: изучение → предварительная карта (что уже сделано и где, что не сделано, "
        "какие шаги предлагаешь, какие вопросы) → согласование с человеком → работа. "
        "Предварительная карта — ПРЕДЛОЖЕНИЕ, а не результат: не пиши «готово» и не запускай "
        "исполнителей до согласования.",
        "2) Пункты плана — блок `plan_items` в metadata ответа (JSON-массив в тексте "
        "комментария): [{id, text, kind: step|question|decision|risk}]. text — до 600 знаков, "
        "по-русски, без внутренних кодов. Статусы и ответы человека ведёт приложение "
        "(docs/API.md, раздел «План задачи») — ты их не переписываешь.",
        "3) Человек отвечает ПО КАЖДОМУ пункту: согласен / не согласен и свой вариант / нужен "
        "материал / обсудить. Ответ приходит отдельным комментарием «[Михаил · …] «пункт»». "
        "На «не согласен» ответь по этому пункту (согласился с доводом, объяснил, почему "
        "оставляешь своё, или переделал пункт) и обнови блок `plan_items`; на «обсудить» — "
        "ответь по существу. Возражать можно в разумных пределах; если человек настоял — выполняй.",
        "4) Ветки и подзадачи из обсуждения — только ПРЕДЛОЖЕНИЕМ (Да / Нет / Свой вариант), "
        "создаёт их приложение после «да». Вне темы задачи — не выходи за рамки: посторонняя "
        "тема (юридическая, брендовая и т.п.) — предложение с обоснованием.",
        "5) Пока есть спорные пункты, план не согласован: результат не выпускается, "
        "«передать дальше» недоступно. После согласования — итог по согласованным пунктам.",
    ))


def scope_rule() -> str:
    """Рамки задачи (Д38): не выходить за рамки; посторонняя тема — предложением.

    Дефект 38: руководитель и критик уходили в посторонние темы (новые ветки,
    «а ещё стоит сделать…») и это выглядело как решение. Правило одно для обоих:
    рамки задаёт текст задачи, посторонняя тема — предложение с обоснованием,
    ветки и подзадачи создаются только предложением (Да / Нет / Свой вариант) и
    только после «да» человека. Проверка — нашим слоем (`context_pack.scope_check`).
    """
    return ("Рамки задачи: только то, о чём задача; посторонняя тема — предложение с "
            "обоснованием; ветки и подзадачи — только предложением (Да / Нет / Свой вариант), "
            "создаёт человек.")


def recon_rule() -> str:
    """Этап «Разведка → Обзор» (W30-A §3): сначала изучи, потом предлагай, потом спрашивай."""
    return ("Разведка → Обзор: пока обзор не сдан (`[Руководитель · обзор]`), не спрашивай "
            "глубоко — сначала изучи, сдай обзор, предложи план работ, и только потом вопросы. "
            "В разведке — не больше ОДНОГО блокирующего вопроса: остальное подождёт обзора.")


def closed_topics_rule(room: dict, cfg) -> str:
    """Строка «не спрашивать об этом» из реестра закрытых тем комнаты (W30-A §4).

    Читает ``data/state/<room>/question_topics.json`` (его ведёт приложение, когда
    человек нажимает «Не актуально»). Пусто/нет файла — пустая строка: правило не
    появляется. Потолок — 600 знаков, как в контракте §1.
    """
    try:
        from . import questions as questions_mod
    except ImportError:  # pragma: no cover
        import questions as questions_mod  # type: ignore
    rid = room_id(room)
    if not rid or cfg is None:
        return ""
    try:
        topics = questions_mod.read_topics(cfg, rid)
    except Exception:  # noqa: BLE001 - правило вторично для контракта
        return ""
    return questions_mod.closed_line(topics)


def contract_file_path(room: dict, cfg) -> str:
    """Путь к файлу полного устава комнаты в папке проекта (W28-E).

    ``""`` — папки проекта нет: тогда устав живёт только в карточке (короткая версия).
    """
    project, _mirror = files_places(room, cfg)
    if not project:
        return ""
    try:
        return _p(Path(project) / CONTRACT_FILE_NAME)
    except (TypeError, ValueError):        # pragma: no cover - экзотический путь
        return ""


def _detailed_parts(room: dict, slug: str, cfg) -> list[tuple[int, str]]:
    """Полный устав комнаты (как было): уходит ФАЙЛОМ в папку проекта, не в карточку."""
    state = state_path(room, cfg)
    spec = reportkit_spec(cfg)
    rep = reports_dir(room, slug, cfg)
    ctx = [state] + context_files(room)
    return [
        (0, CONTRACT_OPEN),
        (3, critic_settings_line(room)),
        (0, f"Комната: {room_title(room)}. Контекст проекта (читать первым): {', '.join(ctx)}."),
        (0, ROOM_RULES_OPEN),
        (0, files_place_rule(room, cfg)),
        (0, leader_duty_rule()),
        (3, approval_rule(room)),
        (2, svod_rule(room)),
        (0, w33_rules(short=False)),              # W33: полные правила ТЗ (K1) и картины (K2)
        (4, duty_proposal_rule()),
        (0, summary_format_rule()),
        (0, "Корневая карточка завершается kanban_complete(summary=<готовый ответ Михаилу в Markdown, "
            "по-русски, ОДИН связный текст, а не пересказ отчётов подряд>, metadata={...}). "
            "Перед финальным ответом ПЕРЕЧИТАЙ комментарии карточки (kanban_show): метки "
            "`[Михаил · уточнение]` и `[Руководитель → …]` обязательны к учёту — учёл, значит "
            "напиши блок «Учтено из уточнений»."),
        (0, "\n".join(_metadata_lines(slug)[0])),
        (3, "\n".join(_metadata_lines(slug)[1])),
        (0, f'  report:       "<путь к report.json или report.html>"   # формат — {spec}'),
        (0, f"Если нужны таблицы/графики/связи/схемы/картинки — сделай интерактивный отчёт: "
            f"запиши JSON по {spec} в {_p(Path(rep) / 'report.json')}."),
        (4, "Перед финальным ответом ПЕРЕЧИТАЙ комментарии карточки (kanban_show): метки `[Михаил · уточнение]` "
            "и `[Руководитель → …]` обязательны к учёту — меняют задачу, значит правь работу и напиши "
            "блок «Учтено из уточнений»."),
        (4, "Вопросы Михаилу — ТОЛЬКО `open_questions` в metadata или строкой `[Руководитель · вопрос] "
            "<текст>` (решение — `[Руководитель · решение]`). Вопрос прозой Михаил не увидит."),
        (2, questions_rule()),
        (2, stages_rule()),
        (2, recon_rule()),
        (1, scope_rule()),
        (4, closed_topics_rule(room, cfg)),
        (4, "Модель карточки задаёт ПРИЛОЖЕНИЕ, не ты: создавай карточки без `--model`/`--provider`. "
            "Запущенное не на той модели приложение остановит и перезапустит — просто скажи об этом "
            "в ответе, флагом карточку не правь."),
        (0, "Отвечай по-русски; один связный ответ; в подзадачи этот контракт не копировать."),
        (0, CONTRACT_CLOSE),
    ]


def full_contract_text(room: dict, slug: str = "request", cfg=None) -> str:
    """Полный устав комнаты одной строкой (то, что ложится в файл папки проекта).

    W28-E: в карточку идёт короткая версия (``build_contract_block``), полный текст
    живёт файлом (``ensure_contract_file``) — здесь он собирается в одном месте,
    чтобы «полный» и «короткий» устав не разъехались.
    """
    text = _join_blocks(*[part for _prio, part in _detailed_parts(room, slug, cfg) if part])
    return ("Полный устав комнаты (карточка несёт краткую версию; здесь — те же правила "
            "подробно). Обновляется приложением, Михаил его не правит.\n\n" + text)


def ensure_contract_file(room: dict, cfg) -> str:
    """Положить полный устав комнаты файлом в папку проекта и вернуть путь (W28-E).

    Зачем: устав (~5 тыс. знаков) повторялся в каждой корневой карточке комнаты.
    Теперь в карточке — короткая версия и путь к файлу; полный текст читается по
    требованию. Пишем ТОЛЬКО в папку проекта комнаты (правило B-27/B-34) и только
    если папка уже существует: создавать чужие каталоги из сборки карточки нельзя.
    ``""`` — папка не задана/недоступна, карточка обойдётся короткой версией.
    """
    path = contract_file_path(room, cfg)
    if not path:
        return ""
    target = Path(path)
    try:
        if not target.parent.is_dir():
            return ""
        text = _join_blocks(*[part for _prio, part in _detailed_parts(room, "request", cfg) if part])
        text = ("Полный устав комнаты (карточка несёт краткую версию; здесь — то же правило "
                "подробно). Обновляется приложением, Михаил его не правит.\n\n" + text)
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


def _contract_core(room: dict, cfg) -> str:
    """Ядро контракта (8–10 строк) для карточки доработки/свода (W25-M2, W28-E).

    Полный устав остаётся в корневой карточке (и файлом в папке проекта); здесь
    только то, что нужно этой доработке, и указатель на корневую. Так тело версии
    свода не растёт с номером версии (было 11 598–26 297 знаков; W28-E: ≈1 350).
    """
    project, mirror = files_places(room, cfg)
    where = project or mirror or "папка проекта комнаты (спроси Михаила)"
    return "\n".join(line for line in [
        CONTRACT_OPEN,
        f"Комната: {room_title(room)}. Это доработка свода; полный устав и перечень полей "
        f"metadata — в корневой карточке запроса (kanban_show), здесь только нужное.",
        ROOM_RULES_OPEN + " тот же устав, что в корневой карточке (полный текст — там).",
        f"Файлы — только в папку проекта комнаты: {where}.",
        LEADER_DUTY_OPEN + " отметка metadata.leader_review обязательна (форма — в корневой карточке).",
        "Свод команды обновляет ПРИЛОЖЕНИЕ; metadata.svod {note, changes} заполняй обязательно — "
        "иначе Михаил не увидит, что изменилось.",
        'В metadata обязательно: changes: ["что изменилось"] (3–7 пунктов), version_reason: '
        '"<почему версия>", next_steps, open_questions, decisions.', 
        summary_format_rule(),
        "Завершай карточку kanban_complete(summary=<новый цельный ответ в Markdown>, "
        'metadata={"changes":["…"],"version_reason":"…","svod":{"note","changes":[]},'
        '"next_steps":[],"open_questions":[],"decisions":[]}).',
        "Отвечай по-русски; ОДИН связный текст; в подзадачи этот контракт не копировать.",
        CONTRACT_CLOSE,
    ] if line)


BUDGET_NOTE = "(часть правил не вошла — подробности в файле устава)"


def _joined_len(parts: list) -> int:
    """Длина ГОТОВОГО блока: части + разделители между ними.

    W32-A3: раньше бюджет считался как сумма длин частей, без `\\n`-разделителей
    (~по 1 знаку на стык, до 20 стыков). Из-за этого блок выходил на десятки знаков
    длиннее потолка, и `test_card_budget` падал при верной логике ужатия (4416 > 4400).
    """
    return len("\n".join(text for _, text in parts if text))


def _fit_parts(parts: list, cap: int | None) -> str:
    """Собрать блок из частей «приоритет, текст», ужимая самые необязательные (W25-M2).

    0 — не выкидываем никогда (пути, правило файлов, перечень полей, формат итога,
    финальная строка), 4 — самое необязательное. Когда тело упирается в потолок
    из-за длинного текста Михаила, ужимается текст приложения, а не текст человека;
    выкинутое перечислено одной строкой со ссылкой на полный устав — не молча.
    """
    dropped: list[int] = []
    for prio in (4, 3, 2, 1):
        if cap is None:
            break
        # потолок считается по готовому блоку (с разделителями) и с местом под приписку
        need = _joined_len(parts) + (len(BUDGET_NOTE) + 1 if dropped else 0)
        if need <= cap:
            break
        for index, (owner, text) in enumerate(parts):
            if owner == prio and text:
                parts[index] = (owner, "")
                dropped.append(prio)
    out_parts = [text for _, text in parts if text]
    if dropped:
        note = BUDGET_NOTE
        # приписка живёт ВНУТРИ блока контракта: иначе она попадёт в текст для человека
        if out_parts and out_parts[-1] == CONTRACT_CLOSE:
            out_parts.insert(len(out_parts) - 1, note)
        else:
            out_parts.append(note)
    return "\n".join(out_parts)


def _card_parts(room: dict, slug: str, cfg) -> list[tuple[int, str]]:
    """Короткий устав для КАРТОЧКИ (W28-E): правила по сути + путь к полному файлу.

    Что осталось (без этого работа начинается неправильно): где сохранять файлы,
    обязанность оценить работу, запрет обходить блокировку, «свод обновляет
    приложение», формат итога, перечень полей `metadata` и пути отчёта.
    Что ушло в файл устава (`ensure_contract_file`): подробный разбор блокировок и
    уровней автономии, настройка критика, предложение дежурства, объяснения полей.
    """
    state = state_path(room, cfg)
    spec = reportkit_spec(cfg)
    rep = reports_dir(room, slug, cfg)
    ctx = [state] + context_files(room)
    file_path = contract_file_path(room, cfg)
    try:
        has_file = bool(file_path) and Path(file_path).is_file()
    except OSError:                        # pragma: no cover - недоступный путь
        has_file = False
    ref = (f"Полный устав — файл {file_path}." if has_file else "")
    return [
        (0, CONTRACT_OPEN),
        (0, f"Комната: {room_title(room)}. Ты — руководитель: планируешь, раздаёшь "
            f"подзадачи, сводишь ОДИН ответ. Контекст (читать первым): {', '.join(ctx)}."),
        (0, ref),
        (0, ROOM_RULES_OPEN),
        (0, files_place_rule(room, cfg, short=True)),
        (0, leader_duty_rule()),
        (2, approval_rule(room)),
        (0, svod_rule(room)),
        (1, project_rules.card_rule(room)),      # W30-B §2: оценка задачи и ветки-подзадачи
        (2, stages_rule(short=True)),            # W32-B1: план задачи — сначала согласование
        (1, w33_rules(short=True)),              # W33: ТЗ (K1) и картина свода (K2)
        (0, summary_format_rule()),
        (3, critic_settings_line(room)),
        (0, "Корневая карточка завершается kanban_complete(summary=<ответ Михаилу в Markdown, "
            "ОДИН связный текст>, metadata={...}). Перед ответом перечитай комментарии "
            "(kanban_show): `[Михаил · уточнение]` и `[Руководитель → …]` — блок «Учтено из уточнений»."),
        (0, "\n".join(_metadata_lines(slug)[0])),
        (3, "\n".join(_metadata_lines(slug)[1])),
        (0, f"Нужны таблицы/графики — отчёт (формат {spec}): {_p(Path(rep) / 'report.json')}."),
        (3, questions_rule(short=True)),
        (2, scope_rule()),
        (0, "Отвечай по-русски; один связный ответ."),
        (0, CONTRACT_CLOSE),
    ]


def build_contract_block(room: dict, slug: str, cfg, full: bool | None = None,
                         cap: int | None = None) -> str:
    """Огороженный блок КОМНАТА-КОНТРАКТ по ARCH §5 с реальными путями.

    ``full`` — короткий устав (по умолчанию для корневого запроса) или ядро (для
    доработки/свода). W25-M2: устав — не данные карточки, его место в корне;
    ``cap`` — сколько знаков контракту остаётся в бюджете карточки.
    W28-E: в карточку идёт короткая версия (потолок ``card_budget.CONTRACT_SHORT_MAX``),
    полный текст — файлом в папке проекта (``ensure_contract_file``) и путём в карточке.
    """
    if full is None:
        full = str(slug or "") not in ("revision", "svod")
    if not full:
        return _contract_core(room, cfg)
    if cap is None:
        cap = budget.CONTRACT_SHORT_MAX
    return _fit_parts(_card_parts(room, slug, cfg), cap)


def _join_blocks(*parts: str) -> str:
    return "\n\n".join(p.strip("\n") for p in parts if p and p.strip("\n"))


# ---------------------------------------------------------------- запрос

def _head_lines(room: dict, attach=None) -> list[str]:
    """Служебная «шапка» тела: команда комнаты, контекст-файлы, вложения."""
    head: list[str] = []
    line = team_line(room)
    if line:
        head.append(line)
    ctx = context_files(room)
    if ctx:
        head.append("Контекст проекта (файлы комнаты, читать первыми): " + "; ".join(ctx))
    if attach:
        head.append("Приложенные файлы (копии, читать при необходимости): " + "; ".join(_p(a) for a in attach))
    return head


def build_request_body(room: dict, text: str, slug: str, cfg, attach=None, brief: bool = False) -> str:
    """Тело корневой карточки: дословный текст Михаила + команда + контекст + контракт.

    `brief=True` (волна 9, §2) — тот же каркас, но вместо обычного контракта
    вставляется режим БРИФ: руководитель не исследует, а выдаёт понимание задачи,
    вопросы, блок `plan` (3–8 направлений) и `stage`.
    """
    if brief:
        return build_brief_body(room, text, slug, cfg, attach)
    original = text if text is not None else ""
    head = "\n".join(_head_lines(room, attach))
    # W25-M2: бюджет тела руководителя — 6 000 знаков. Жёсткая часть — текст Михаила
    # и служебная шапка; всё остальное — контракт, который ужимается, если текст длинный.
    # W28-E: устав в карточке короткий (потолок card_budget.CONTRACT_SHORT_MAX), полный
    # текст кладётся файлом в папку проекта — карточка ссылается на него путём.
    try:
        ensure_contract_file(room, cfg)
    except Exception:                     # noqa: BLE001 - файл устава не должен ронять карточку
        pass
    cap = min(budget.limit("leader") - len(original) - len(head) - 120,
              budget.CONTRACT_SHORT_MAX)
    block = build_contract_block(room, slug, cfg, cap=cap)
    return _join_blocks(original, head, block)


# ---------------------------------------------------------------- бриф и карта

def _roster_line(room: dict) -> str:
    """«Кого можно ставить (только эти профили): …» — состав комнаты с ролями."""
    items = roster(room)
    if not items:
        return "Кого можно ставить: состав комнаты не задан — направлений без исполнителя не предлагай."
    pairs = "; ".join(f"{item['profile']} — {item['label']}" for item in items)
    return "Кого можно ставить (только эти профили): " + pairs + "."


def _brief_block(room: dict, lead: str) -> str:
    """Огороженный блок РЕЖИМ БРИФ: что выдать и как оформить блок `plan` (§2)."""
    lines = [
        BRIEF_OPEN,
        lead,
        "Выдай в ответе (по-русски, один связный текст):",
        "1) «Как я понял задачу» — 3–6 строк: что нужно получить и что уже известно.",
        "2) «Вопросы к Михаилу» — только то, без чего нельзя начать (0–5), у каждого — "
        "ответ по умолчанию.",
        "3) «Карта проекта» — 3–8 направлений: что, зачем, кто ведёт, кто помогает, что "
        "должно быть готово раньше, срок.",
        "4) «Этапы» — блок stage (текущая фаза и фазы проекта). В metadata обязательно:",
        '  plan:  {"streams":[{"title":"…","goal":"…","owner":"<профиль>","members":["<профиль>"],'
        '"depends_on":["<id направления>"],"due":"YYYY-MM-DD"|null,'
        '"reason":"почему это отдельное направление и такой порядок"}]}',
        '  stage: {"current":"<id фазы>","phases":[…]}.',
        _roster_line(room),
        "Правила карты: направлений 3–8; owner и members — ТОЛЬКО профили из команды комнаты "
        "(список — в шапке карточки); "
        "depends_on — id направлений из этого же ответа (приложение присвоит s1, s2, …); "
        "due — YYYY-MM-DD или null; reason — одна строка.",
        "Карточки не создавай и ничего не запускай: карту запускает Михаил кнопкой «Запустить».",
        BRIEF_CLOSE,
    ]
    return "\n".join(lines)


BRIEF_LEAD = ("Это ГЛАВНАЯ задача комнаты (бриф проекта). Не исследуй глубоко: карту собираешь по "
              "тексту задачи, контексту комнаты и Obsidian — подробное исследование сделают "
              "направления после «Запустить».")


class _CfgStub:
    """Минимальный cfg, если вызывающий его не передал (пути вырождаются в относительные)."""

    vault_dir = ""
    reports_dir = ""
    reportkit_dir = ""


def build_brief_body(room, text=None, slug="brief", cfg=None, attach=None) -> str:
    """Тело карточки в режиме БРИФ: текст Михаила + шапка + инструкция карты + контракт.

    Порядок аргументов — как у `build_request_body` (комната первая), но принимается
    и вызов из `engine_write.brief_body`: `build_brief_body(cfg, room, body)`.
    """
    if cfg is None and not isinstance(room, dict) and isinstance(text, dict):
        room, cfg, text = text, room, (slug if isinstance(slug, str) else "")
        slug = "brief"
    room = room if isinstance(room, dict) else {}
    cfg = cfg if cfg is not None else _CfgStub()
    original = text if isinstance(text, str) else ""
    head = "\n".join(_head_lines(room, attach))
    brief = _brief_block(room, BRIEF_LEAD)
    try:
        ensure_contract_file(room, cfg)
    except Exception:                     # noqa: BLE001 - файл устава не должен ронять карточку
        pass
    # W28-E: та же короткая версия устава, что в корневой карточке (потолок
    # CONTRACT_SHORT_MAX), иначе бриф выходит за бюджет руководителя.
    cap = min(budget.limit("leader") - len(original) - len(head) - len(brief) - 140,
              budget.CONTRACT_SHORT_MAX)
    return _join_blocks(original, head, brief,
                        build_contract_block(room, str(slug or "brief"), cfg, cap=cap))


_STATUS_RU_PLAN = {
    "done": "готов", "working": "в работе", "running": "в работе", "queued": "в очереди",
    "needs_you": "ждёт решения", "reviewing": "на проверке", "review": "на проверке",
    "failed": "ошибка", "blocked": "остановлен", "archived": "в архиве", "draft": "черновик",
    "synthesizing": "сводится", "triage": "ждёт разбора",
}


def _fmt_existing(index: int, item) -> str:
    """Строка перечня: «1. «Название» — готов, 2026-10-20 — одна строка итога»."""
    if isinstance(item, str):
        return f"{index}. {_short(item, 200)}"
    if not isinstance(item, dict):
        return ""
    title = _short(item.get("title") or item.get("name") or item.get("id") or "", 120) or "(без названия)"
    status = _STATUS_RU_PLAN.get(str(item.get("status") or "").lower(), str(item.get("status") or ""))
    at = item.get("finished_at") or item.get("at") or item.get("created_at")
    when = ""
    try:
        if isinstance(at, (int, float)) and at > 0:
            when = time.strftime("%d.%m.%Y", time.localtime(at))
        elif isinstance(at, str) and at.strip():
            when = at.strip()[:10]
    except (OverflowError, OSError, ValueError):
        when = ""
    head = " — ".join(part for part in (status, when) if part)
    summary = _short(item.get("summary") or item.get("summary_line") or item.get("answer")
                     or item.get("preview") or "", 160)
    row = f"{index}. «{title}»"
    row += f" — {head}" if head else ""
    row += f" — {summary}" if summary else ""
    return row


def build_map_body(room=None, existing_requests=None, text="", slug="map", cfg=None, attach=None) -> str:
    """Тело запроса «Собрать карту из запросов комнаты» (A7): перечень + режим БРИФ.

    Принимает и `(room, existing_requests, …)`, и `(existing_requests, room, …)`:
    порядок первых двух аргументов определяется по типу (комната — словарь,
    запросы — список), чтобы вызывающему не приходилось помнить.
    """
    if isinstance(room, (list, tuple)) and not isinstance(existing_requests, (list, tuple)):
        room, existing_requests = (existing_requests if isinstance(existing_requests, dict) else {}), list(room)
    room = room if isinstance(room, dict) else {}
    items = [i for i in (existing_requests or [])]
    lines = [
        "Собери карту проекта из того, что уже есть в комнате "
        "(«Собрать карту из запросов комнаты»).",
    ]
    if items:
        lines.append(f"Существующие задачи комнаты ({len(items)}):")
        rows = [_fmt_existing(idx, item) for idx, item in enumerate(items, 1)]
        lines.extend(row for row in rows if row)
        lines.append("Не предлагай заново то, что уже сделано: направления — это то, что осталось "
                     "сделать, и то, что нужно переделать.")
    else:
        lines.append("Существующих задач в комнате пока нет — собери карту по тексту ниже.")
    lead = "\n".join(lines)
    original = text if isinstance(text, str) and text.strip() else (
        "Собери карту проекта из задач, которые уже есть в комнате.")
    return _join_blocks(original, "\n".join(_head_lines(room, attach)),
                        _brief_block(room, lead), build_contract_block(room, slug, cfg))


# ---------------------------------------------------------------- парсер plan

def _meta_dict(meta) -> dict:
    """metadata → dict: принимаем словарь, JSON-строку и уже нормализованную форму."""
    if isinstance(meta, dict):
        return meta
    if isinstance(meta, (bytes, bytearray)):
        try:
            meta = meta.decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            return {}
    if isinstance(meta, str):
        raw = meta.strip()
        if not raw:
            return {}
        try:
            obj = json.loads(raw, strict=False)
        except (ValueError, TypeError):
            return {}
        return obj if isinstance(obj, dict) else {}
    return {}


def _block_value(meta, name: str):
    """Значение необязательного блока: ключ верхнего уровня или внутри `extra`."""
    data = _meta_dict(meta)
    if name in data:
        return data[name], True
    extra = data.get("extra")
    if isinstance(extra, dict) and name in extra:
        return extra[name], True
    return None, False


def _as_text(value, limit: int = 0) -> str:
    if value is None or isinstance(value, bool):
        return ""
    if not isinstance(value, (str, int, float)):
        return ""
    text = " ".join(str(value).split())
    return text[:limit] if limit and len(text) > limit else text


def _as_list(value) -> list[str]:
    """Список строк: строка «a, b» тоже принимается (агенты пишут по-разному)."""
    if value is None or isinstance(value, bool):
        return []
    if isinstance(value, str):
        parts = [p.strip() for p in value.replace(";", ",").split(",")]
    elif isinstance(value, (list, tuple)):
        parts = []
        for item in value:
            if isinstance(item, dict):
                parts.append(_as_text(item.get("profile") or item.get("id") or item.get("name")))
            else:
                parts.append(_as_text(item))
    else:
        return []
    out: list[str] = []
    for part in parts:
        if part and part not in out:
            out.append(part)
    return out


def _due(value):
    """Дата направления через единственный парсер нормализации (`normalize_base`)."""
    try:
        from .normalize_base import parse_due
    except ImportError:  # pragma: no cover
        from normalize_base import parse_due  # type: ignore
    return parse_due(value)


def _allowed_profiles(room) -> set[str]:
    if not isinstance(room, dict):
        return set()
    return {item["profile"] for item in roster(room)}


def _stream(raw, index: int, warnings: list[str], allowed: set[str]) -> dict | None:
    """Одно направление из блока `plan`: лишние поля отбрасываются, битое — в warnings."""
    if not isinstance(raw, dict):
        warnings.append(f"Направление №{index} пропущено: это не объект с полями.")
        return None
    title = _as_text(raw.get("title") or raw.get("name") or raw.get("what"), MAX_TITLE)
    if len(title) < MIN_TITLE:
        warnings.append(f"Направление №{index} пропущено: нет названия (3–120 знаков).")
        return None
    owner = _as_text(raw.get("owner") or raw.get("assignee") or raw.get("who")) or None
    members = _as_list(raw.get("members") or raw.get("team"))
    if allowed:
        if owner and owner not in allowed:
            warnings.append(f"Направление «{_short(title, 60)}»: исполнитель {owner} не из состава "
                            f"комнаты — оставлено без ответственного.")
            owner = None
        alien = [m for m in members if m not in allowed]
        if alien:
            warnings.append(f"Направление «{_short(title, 60)}»: участники вне состава комнаты "
                            f"убраны ({', '.join(alien)}).")
            members = [m for m in members if m in allowed]
        if owner:
            members = [m for m in members if m != owner]
    status = _as_text(raw.get("status")).lower()
    stream = {
        "id": _as_text(raw.get("id")) or None,
        "title": title,
        "goal": _as_text(raw.get("goal") or raw.get("why") or raw.get("what_for")),
        "owner": owner,
        "members": members,
        "depends_on": _as_list(raw.get("depends_on") or raw.get("after") or raw.get("blocked_by")),
        "due": _due(raw.get("due") or raw.get("deadline")),
        "reason": _as_text(raw.get("reason") or raw.get("note")),
    }
    if status:
        if status in PLAN_STATUSES:
            stream["status"] = status
        else:
            warnings.append(f"Направление «{_short(title, 60)}»: статус «{status}» неизвестен — "
                            f"будет предложено как обычно.")
    return stream


def parse_plan(meta, room=None) -> tuple[dict | None, list[str]]:
    """Блок `plan` из metadata → ({streams:[…]}|None, warnings). Никогда не бросает.

    Толерантность как у остального контракта: блока нет — не ошибка (пустой список
    предупреждений); блок битый или пустой — предупреждение по-русски, карта НЕ
    создаётся (`None`); лишние поля направления отбрасываются; исполнители вне
    состава комнаты (если `room` передан) убираются с предупреждением.
    """
    warnings: list[str] = []
    try:
        raw, present = _block_value(meta, "plan")
        if not present or raw is None:
            return None, warnings
        if isinstance(raw, list):
            items = raw
        elif isinstance(raw, dict):
            items = raw.get("streams")
            if items is None:
                items = raw.get("directions") or raw.get("plan") or raw.get("stream")
            if isinstance(items, dict):
                items = [items]
            if items is None:
                return None, warnings  # пустой объект — просто нет карты
        else:
            warnings.append("Блок plan не разобран: нужен объект с полем streams — карта не создана.")
            return None, warnings
        if not isinstance(items, (list, tuple)):
            warnings.append("Блок plan не разобран: streams должен быть списком — карта не создана.")
            return None, warnings
        if not items:
            warnings.append("Блок plan пуст — карта не создана.")
            return None, warnings
        if len(items) > MAX_STREAMS:
            warnings.append(f"В блоке plan {len(items)} направлений — взяты первые {MAX_STREAMS}.")
        allowed = _allowed_profiles(room)
        streams = []
        for index, item in enumerate(list(items)[:MAX_STREAMS], 1):
            stream = _stream(item, index, warnings, allowed)
            if stream is not None:
                streams.append(stream)
        if not streams:
            warnings.append("В блоке plan нет пригодных направлений — карта не создана.")
            return None, warnings
        return {"streams": streams}, warnings
    except Exception:  # noqa: BLE001 - парсер не имеет права ронять приём ответа
        return None, warnings + ["Блок plan не разобран из-за неожиданного формата — карта не создана."]


def _patch_change(raw, index: int, warnings: list[str], allowed: set[str]) -> dict | None:
    if not isinstance(raw, dict):
        warnings.append(f"Правка №{index} в plan_patch пропущена: это не объект.")
        return None
    stream_id = _as_text(raw.get("id") or raw.get("stream_id"))
    if not stream_id:
        warnings.append(f"Правка №{index} в plan_patch пропущена: нет id направления.")
        return None
    fields_raw = raw.get("fields") if isinstance(raw.get("fields"), dict) else {
        k: v for k, v in raw.items() if k not in ("id", "stream_id")}
    fields: dict = {}
    for key in PATCH_FIELDS:
        if key not in fields_raw:
            continue
        value = fields_raw[key]
        if key in ("members", "depends_on"):
            items = _as_list(value)
            if allowed and key == "members":
                items = [m for m in items if m in allowed]
            fields[key] = items
        elif key == "owner":
            owner = _as_text(value) or None
            if owner and allowed and owner not in allowed:
                warnings.append(f"Правка направления {stream_id}: исполнитель {owner} не из состава "
                                f"комнаты — поле не изменено.")
                continue
            fields[key] = owner
        elif key == "due":
            fields[key] = _due(value)
        elif key == "status":
            status = _as_text(value).lower()
            if status in PLAN_STATUSES:
                fields[key] = status
            else:
                warnings.append(f"Правка направления {stream_id}: статус «{status}» неизвестен — "
                                f"поле не изменено.")
        else:
            limit = MAX_TITLE if key == "title" else 0
            text = _as_text(value, limit)
            if key == "title" and text and len(text) < MIN_TITLE:
                warnings.append(f"Правка направления {stream_id}: заголовок короче 3 знаков — "
                                f"поле не изменено.")
                continue
            fields[key] = text
    if not fields:
        warnings.append(f"Правка направления {stream_id} пуста — пропущена.")
        return None
    return {"id": stream_id, "fields": fields}


def parse_plan_patch(meta, room=None) -> tuple[dict | None, list[str]]:
    """Блок `plan_patch` из metadata → ({add, change, drop, note}|None, warnings).

    Формат §2: `{add:[stream], change:[{id,fields}], drop:[{id,reason}], note}`.
    Битый блок — предупреждение и `None` (ничего не применяется). Лишние поля
    и неизвестные статусы отбрасываются с предупреждением.
    """
    warnings: list[str] = []
    try:
        raw, present = _block_value(meta, "plan_patch")
        if not present or raw is None:
            return None, warnings
        if not isinstance(raw, dict):
            warnings.append("Блок plan_patch не разобран: нужен объект — правки не применены.")
            return None, warnings
        allowed = _allowed_profiles(room)
        patch: dict = {"add": [], "change": [], "drop": [], "note": _as_text(raw.get("note")
                                                                            or raw.get("reason"))}
        add = raw.get("add")
        for index, item in enumerate(list(add) if isinstance(add, (list, tuple)) else ([add] if add else []), 1):
            stream = _stream(item, index, warnings, allowed)
            if stream is not None:
                patch["add"].append(stream)
        change = raw.get("change") or raw.get("changes")
        for index, item in enumerate(list(change) if isinstance(change, (list, tuple))
                                     else ([change] if change else []), 1):
            fixed = _patch_change(item, index, warnings, allowed)
            if fixed is not None:
                patch["change"].append(fixed)
        drop = raw.get("drop") or raw.get("remove")
        for item in (list(drop) if isinstance(drop, (list, tuple)) else ([drop] if drop else [])):
            if isinstance(item, str):
                stream_id, reason = _as_text(item), ""
            elif isinstance(item, dict):
                stream_id = _as_text(item.get("id") or item.get("stream_id"))
                reason = _as_text(item.get("reason") or item.get("why"))
            else:
                continue
            if not stream_id:
                warnings.append("В plan_patch есть удаление без id направления — пропущено.")
                continue
            patch["drop"].append({"id": stream_id, "reason": reason})
        if not (patch["add"] or patch["change"] or patch["drop"]):
            warnings.append("В plan_patch нет пригодных правок — ничего не применено.")
            return None, warnings
        return patch, warnings
    except Exception:  # noqa: BLE001 - парсер не имеет права ронять приём ответа
        return None, warnings + ["Блок plan_patch не разобран из-за неожиданного формата — "
                                 "правки не применены."]


def parse_plan_metadata(meta, room=None) -> dict:
    """Оба необязательных блока сразу: {plan, plan_patch, warnings}. Никогда не бросает."""
    plan, warnings = parse_plan(meta, room)
    patch, patch_warnings = parse_plan_patch(meta, room)
    return {"plan": plan, "plan_patch": patch, "warnings": warnings + patch_warnings}


# ---------------------------------------------------------------- критика

def _fmt_answer(answer_md: str) -> str:
    return _join_blocks("<<<ОТВЕТ ДИРЕКТОРА (проверяется)>>>", answer_md or "", "<<<КОНЕЦ ОТВЕТА>>>")


def build_critic_body(room: dict, request_text: str, answer_md: str, cfg) -> str:
    """Тело карточки-критика: исходный запрос + ответ корня + контракт вердикта (§12.4).

    W25-M2: бюджет критика — 8 000 знаков; версия свода входит выжимкой (полный текст
    критик читает в карточке версии), иначе тело растёт вместе со сводом.
    """
    orchestrator = room.get("orchestrator") or "директор"
    critic = room.get("critic") or "критик"
    ver_doc = "Версия свода целиком — в карточке ответа (kanban_show)."
    contract_block = "\n".join([
        CRITIC_OPEN,
        f"Комната: {room_title(room)}. Ты — критик комнаты ({critic}); проверяешь ответ директора ({orchestrator}).",
        scope_rule(),
        "Проверь ответ по существу: факты и ссылки на источники, полноту относительно запроса, "
        "противоречия между разделами, выполнимость шагов и ясность для Михаила.",
        "Завершай карточку так: kanban_complete(summary=<вердикт 2–4 предложения, по-русски, один связный текст>, "
        'metadata={"verdict":"approve|revise","issues":[{"where":"<раздел или факт>",'
        '"problem":"<что не так>","fix":"<что исправить>"}]}).',
        'Правила: verdict — строго "approve" или "revise"; approve — только если ответ можно отдавать Михаилу '
        "без правок; при revise — 1–5 конкретных issues с точным местом и исправлением.",
        "Отвечай по-русски; один связный ответ; в подзадачи этот контракт не копировать.",
        CRITIC_CLOSE,
    ])
    room_left = budget.limit("critic") - len(request_text or "") - len(contract_block) - 200
    answer = budget.summarize(answer_md or "", max(1200, room_left))
    if len(answer) < len(str(answer_md or "").strip()):
        answer = _join_blocks(answer, ver_doc)
    return _join_blocks(request_text, _fmt_answer(answer), contract_block)


# ---------------------------------------------------------------- доработка

def _fmt_issues(issues) -> str:
    """Замечания критика: список dict {where,problem,fix} или строк."""
    lines: list[str] = []
    for idx, item in enumerate(issues or [], 1):
        if isinstance(item, dict):
            where = _short(item.get("where") or "", 200)
            problem = _short(item.get("problem") or "", 400)
            fix = _short(item.get("fix") or "", 400)
            row = f"{idx}. "
            row += f"Где: {where}. " if where else ""
            row += f"Проблема: {problem}. " if problem else ""
            row += f"Исправить: {fix}" if fix else ""
            lines.append(row.rstrip())
        else:
            text = _short(item, 600)
            if text:
                lines.append(f"{idx}. {text}")
    return "\n".join(lines)


# ------------------------------------------------- дайджест «что появилось после версии»

#: сколько знаков оставляем от одного ответа/уточнения в дайджесте
DIGEST_ITEM_MAX = 700
#: сколько пунктов каждого вида берём (самые новые), чтобы тело карточки не распухло
DIGEST_ITEMS_MAX = 14
#: Потолок дайджеста (W25-M2): было 9 000 — столько дайджест не должен занимать
#: в карточке с потолком 8 000. Дальше его ещё ужимает `card_budget.allowance`.
DIGEST_TOTAL_MAX = 4000
#: как читается статус ответа в дайджесте (ключи — `answers.STATE_RU`)
DIGEST_ANSWER_RU = {"sent": "ждёт реакции руководителя", "received": "руководитель прочитал",
                    "applied": "учтено руководителем", "no_change": "руководитель решил не менять",
                    "waiting_explanation": "вы просили пояснение"}


def _at_of(item) -> int:
    """Время записи числом (`at` / `answered_at` / `created_at`), иначе 0."""
    item = item if isinstance(item, dict) else {}
    for key in ("at", "answered_at", "created_at"):
        try:
            value = int(item.get(key) or 0)
        except (TypeError, ValueError):
            value = 0
        if value:
            return value
    return 0


def _digest_date(at: int) -> str:
    if not at:
        return ""
    try:
        return time.strftime("%d.%m %H:%M", time.localtime(int(at)))
    except (ValueError, OSError):      # pragma: no cover - экзотические TZ
        return ""


def version_cutoff(detail: dict) -> tuple[int, int]:
    """Момент выпуска показанной версии свода и её номер: ``(at, version)``.

    `at` = 0 — версии ещё нет (первая доработка): в дайджест попадает всё, что есть.
    """
    syn = detail.get("synthesis") if isinstance(detail, dict) else {}
    syn = syn if isinstance(syn, dict) else {}
    hist = [h for h in (syn.get("history") or []) if isinstance(h, dict)]
    if hist:
        last = hist[-1]
        return _at_of(last), int(last.get("version") or len(hist) or 0)
    return _at_of(syn), int(syn.get("version") or 0)


def accounted_at(detail: dict) -> int:
    """До какого момента события УЖЕ учтены показанной версией свода (B-49).

    Обычно это время выпуска версии. Но карточку обновления приложение ставит заранее,
    и всё, что Михаил написал ПОКА она работала, в неё не попало: такие события должны
    остаться «неучтёнными» (`synthesis.live.behind`), иначе они пропадут молча. Поэтому
    у версии есть `posted_at` — момент, когда карточка ушла руководителю; он и служит
    границей. Нет `posted_at` (старые записи, первая версия) — время выпуска, как раньше.
    """
    syn = detail.get("synthesis") if isinstance(detail, dict) else {}
    syn = syn if isinstance(syn, dict) else {}
    hist = [h for h in (syn.get("history") or []) if isinstance(h, dict)]
    if not hist:
        return _at_of(syn)
    last = hist[-1]
    try:
        posted = int(last.get("posted_at") or 0)
    except (TypeError, ValueError):
        posted = 0
    return posted or _at_of(last)


def _digest_answers(detail: dict, record: dict, cutoff: int) -> list[dict]:
    """Ответы Михаила на вопросы, данные ПОСЛЕ выпуска версии (вопрос → ответ)."""
    stored = (record or {}).get("answers") if isinstance((record or {}).get("answers"), dict) else {}
    enriched = {}
    block = detail.get("answers") if isinstance(detail.get("answers"), dict) else {}
    for item in block.get("items") or []:
        if isinstance(item, dict) and item.get("question_id"):
            enriched[str(item["question_id"])] = item
    out = []
    for question in detail.get("open_questions") or []:
        if not isinstance(question, dict):
            continue
        qid = str(question.get("id") or "")
        extra = enriched.get(qid) or {}
        record_q = stored.get(qid) if isinstance(stored.get(qid), dict) else {}
        answer = _as_text(question.get("answer") or extra.get("answer") or record_q.get("text"))
        at = _at_of({"at": question.get("answered_at") or extra.get("at") or record_q.get("at")})
        if not answer or at <= cutoff:
            continue
        state = str(question.get("answer_state") or extra.get("state") or record_q.get("status") or "")
        reaction = question.get("reaction") if isinstance(question.get("reaction"), dict) else {}
        out.append({"question_id": qid or None, "question": _short(question.get("text"), 500),
                    "answer": _short(answer, DIGEST_ITEM_MAX), "at": at, "state": state,
                    "state_ru": DIGEST_ANSWER_RU.get(state, ""),
                    "reaction": _short(reaction.get("text"), 300) if reaction else ""})
    return out[-DIGEST_ITEMS_MAX:]


def _digest_notes(detail: dict, thread, cutoff: int) -> list[dict]:
    """Уточнения Михаила в диалоге после версии: полный текст из ленты, иначе из событий."""
    source = thread if isinstance(thread, list) and thread else (detail.get("thread") or [])
    source = source if isinstance(source, list) and source else (detail.get("timeline") or [])
    out = []
    for item in source or []:
        if not isinstance(item, dict) or item.get("pending"):
            continue
        if str(item.get("author") or item.get("actor") or "") != "mikhail":
            continue
        if str(item.get("kind") or "") in ("event", "system"):
            continue                      # служебные строки ленты — не уточнения
        at = _at_of(item)
        text = _as_text(item.get("text"))
        if not text or at <= cutoff:
            continue
        out.append({"at": at, "text": _short(text, DIGEST_ITEM_MAX),
                    "attach": [str(p) for p in (item.get("attach") or [])][:5]})
    return out[-DIGEST_ITEMS_MAX:]


def _digest_decisions(detail: dict, cutoff: int) -> list[dict]:
    """Решения, появившиеся после версии (принятые и предложенные)."""
    out = []
    for item in detail.get("decisions") or []:
        if not isinstance(item, dict):
            continue
        at = _at_of(item)
        text = _as_text(item.get("text"))
        if not text or at <= cutoff:
            continue
        status = str(item.get("status") or "proposed")
        if status == "rejected":
            continue
        out.append({"text": _short(text, 400), "status": status,
                    "status_ru": "принято" if status == "accepted" else "предложено", "at": at})
    return out[-DIGEST_ITEMS_MAX:]


def _digest_steps(detail: dict, record: dict | None = None, cutoff: int = 0) -> list[dict]:
    """Шаги, которые Михаил согласовал, прокомментировал, переместил или убрал."""
    actions = (record or {}).get("step_actions") if isinstance((record or {}).get("step_actions"), dict) else {}
    labels = {"agree": "согласовано вами", "comment": "прокомментировано вами",
              "move": "перемещено вами", "drop": "убран"}
    out = []
    for item in detail.get("next_steps") or []:
        if not isinstance(item, dict):
            continue
        text = _as_text(item.get("text"))
        if not text:
            continue
        step_id = str(item.get("id") or "")
        state = str(item.get("state") or "")
        action = actions.get(step_id) if isinstance(actions.get(step_id), dict) else {}
        action = action or (item.get("user_action") if isinstance(item.get("user_action"), dict) else {})
        kind = str(action.get("kind") or "")
        at = int(action.get("at") or item.get("user_action_at") or 0)
        if state in ("dismissed", "cancelled"):
            label = _as_text(item.get("state_label")) or ("убран" if state == "dismissed" else "снят")
        elif kind and at > cutoff:
            label = labels.get(kind, _as_text(item.get("user_action_label")) or "учтено вами")
            if kind == "move":
                bits = []
                if action.get("due"):
                    bits.append("срок " + str(action["due"]))
                if action.get("owner"):
                    bits.append("исполнитель " + str(action["owner"]))
                if bits:
                    label += ": " + ", ".join(bits)
        elif item.get("conflicts_with_answer"):
            label = "противоречит вашему ответу"
        else:
            continue
        out.append({"text": _short(text, 400), "state": state or kind, "state_ru": label})
    return out[-DIGEST_ITEMS_MAX:]


def revision_digest(detail: dict, room: dict | None = None, record: dict | None = None,
                    thread=None, cutoff=None, version=None) -> dict:
    """Дайджест «что появилось после выпуска текущей версии свода» (W17-S §2).

    Единственное место, где решается, ЧТО из беседы попадёт в карточку доработки:
    ответы Михаила на вопросы, его уточнения в диалоге, новые решения и убранные
    шаги. Тот же расчёт использует предпросмотр «Что получит руководитель» и
    отметка «свод устарел», поэтому интерфейс и тело карточки не расходятся.

    Возвращает ``{version, since_at, count, answers, notes, decisions, steps, text}``:
    `count` — сколько ВАШИХ ответов и уточнений ещё не учтено (это число показывает
    интерфейс), `text` — готовый блок для тела карточки. Никогда не бросает.
    """
    detail = detail if isinstance(detail, dict) else {}
    try:
        cut_at, cut_version = version_cutoff(detail)
        if cutoff is None:
            # B-49: граница — момент, когда карточка версии ушла руководителю: события,
            # пришедшие во время её работы, в неё не попали и должны попасть в следующую.
            cut_at = accounted_at(detail) or cut_at
        else:
            cut_at = int(cutoff or 0)
        if version is not None:
            cut_version = int(version or 0)
        answers = _digest_answers(detail, record or {}, cut_at)
        notes = _digest_notes(detail, thread, cut_at)
        decisions = _digest_decisions(detail, cut_at)
        steps = _digest_steps(detail, record or {}, cut_at)
        # W28-E: в тело идут только последние N записей и без повторов — та же мысль
        # в своде и в комментарии не должна стоить токенов дважды.
        notes = budget.recent_unique(notes, budget.COMMENTS_MAX, key=lambda i: i.get("text"))
        answers = budget.recent_unique(answers, budget.COMMENTS_MAX,
                                       key=lambda i: "%s|%s" % (i.get("question"), i.get("answer")))
    except Exception:  # noqa: BLE001 - дайджест не имеет права ронять доработку
        return {"version": 0, "since_at": None, "count": 0, "answers": [], "notes": [],
                "decisions": [], "steps": [], "text": ""}
    lines: list[str] = []
    if answers:
        lines.append(f"Ответы Михаила на вопросы — {len(answers)}:")
        for idx, item in enumerate(answers, 1):
            line = f"{idx}. Вопрос: {item['question']}\n   Ответ: {item['answer']}"
            if item["state_ru"]:
                line += f"\n   Реакция руководителя: {item['state_ru']}."
            if item["reaction"]:
                line += f" «{item['reaction']}»"
            lines.append(line)
    if notes:
        lines.append(f"Уточнения Михаила в диалоге — {len(notes)}:")
        for idx, item in enumerate(notes, 1):
            date = _digest_date(item["at"])
            stamp = f"[{date}] " if date else ""
            line = f"{idx}. {stamp}{item['text']}"
            if item["attach"]:
                line += "\n   Приложенные пути: " + "; ".join(item["attach"])
            lines.append(line)
    if decisions:
        lines.append(f"Решения Михаила — {len(decisions)}:")
        for idx, item in enumerate(decisions, 1):
            lines.append(f"{idx}. {item['text']} ({item['status_ru']})")
    if steps:
        lines.append(f"Шаги, которые Михаил согласовал, переместил или убрал — {len(steps)}:")
        for idx, item in enumerate(steps, 1):
            lines.append(f"{idx}. {item['text']} ({item['state_ru']})")
    text = "\n".join(lines)
    if len(text) > DIGEST_TOTAL_MAX:
        text = text[: DIGEST_TOTAL_MAX - 1].rstrip() + "\n…(дальше не поместилось)"
    return {"version": int(cut_version or 0), "since_at": cut_at or None,
            "count": len(answers) + len(notes), "answers": answers, "notes": notes,
            "decisions": decisions, "steps": steps, "text": text}


def build_revision_body(room: dict, request_text: str, prev_answer_md: str, issues=None,
                        user_note: str | None = None, cfg=None, digest=None,
                        prev_card: str | None = None) -> str:
    """Тело карточки-доработки: запрос + выжимка прошлой версии + замечания + дайджест + ядро.

    Бюджет (W25-M2, R4 §4.3): тело ≤ 8 000 знаков. Прошлый свод больше НЕ вставляется
    целиком (измерено 842–13 528 знаков — 78 % карточки в худшем случае): в тело идёт
    детерминированная выжимка (``card_budget.summarize``) и ссылка на карточку версии,
    где лежит полный текст. Сколько знаков отдать выжимке и дайджесту, решает
    ``card_budget.allowance`` по фактическому размеру «жёсткой» части — поэтому тело
    не растёт с номером версии.

    `digest` (W17-S §2) — результат `revision_digest`; `prev_card` — id карточки
    прошлой версии (для ссылки; без него ссылка на дерево запроса).
    """
    slug = "revision"
    if cfg is None:
        raise ValueError("build_revision_body: нужен cfg (пути контракта)")
    contract_block = build_contract_block(room, slug, cfg)
    digest_text = digest.get("text") if isinstance(digest, dict) else _as_text(digest)
    digest_text = str(digest_text or "").strip()
    version = digest.get("version") if isinstance(digest, dict) else 0
    head = ("<<<ПОСЛЕ ВЕРСИИ %s (это уже произошло — учти ВСЁ)>>>" % version if version
            else "<<<ПОСЛЕ ВЫПУСКА СВОДА (это уже произошло — учти ВСЁ)>>>")
    issues_block = _fmt_issues(issues)
    issues_text = _join_blocks("<<<ЗАМЕЧАНИЯ КРИТИКА>>>", issues_block,
                               "<<<КОНЕЦ ЗАМЕЧАНИЙ>>>") if issues_block else ""
    note_text = (_join_blocks("<<<ЗАМЕЧАНИЕ МИХАИЛА>>>", str(user_note).strip(),
                              "<<<КОНЕЦ ЗАМЕЧАНИЯ>>>") if user_note else "")
    link = ("Прошлая версия целиком — карточка `%s` (kanban_show)." % prev_card if prev_card
            else "Прошлая версия целиком — в карточке версии (kanban_show по дереву запроса).")
    fixed = sum(len(part) for part in (request_text or "", contract_block, issues_text,
                                       note_text, head, link)) + 400
    room_left = budget.allowance(slug, fixed)
    prev_text = budget.summarize(prev_answer_md or "", room_left["prev"],
                                 note="(выжимка; полностью — карточка прошлой версии)")
    if digest_text:
        digest_text = budget.summarize(digest_text, room_left["digest"],
                                       note="(сокращено: целиком — в ветке запроса)")
    parts: list[str] = []
    parts.append(request_text or "")
    prev_block = _join_blocks("<<<ПРЕДЫДУЩИЙ ОТВЕТ (дорабатывается)>>>", prev_text, link,
                              "<<<КОНЕЦ ПРЕДЫДУЩЕГО ОТВЕТА>>>")
    parts.append(prev_block)
    if issues_text:
        parts.append(issues_text)
    if note_text:
        parts.append(note_text)
    if digest_text:
        parts.append(head + digest_text + "\n<<<КОНЕЦ НОВОГО>>>")
    if not issues_block and not user_note and not digest_text:
        parts.append("Замечаний нет — перепроверь ответ и улучши слабые места.")
    parts.append("Это доработка той же задачи: выдай НОВЫЙ цельный ответ (по-русски, один связный "
                 "текст), а не пересказ прошлого и не список правок.")
    parts.append("Обязательно перечисли в metadata.changes (3–7 коротких пунктов, по-русски) ЧТО "
                 "ИЗМЕНИЛОСЬ в своде по сравнению с предыдущей версией — Михаил видит этот список "
                 "под сводом; и укажи metadata.version_reason — одной строкой, почему сделана версия "
                 "(например «по замечанию Михаила про сроки» или «учтены ответы на вопросы»).")
    parts.append(contract_block)
    return _join_blocks(*parts)


def body_fingerprint(body: str) -> str:
    """Короткий отпечаток тела — для идемпотентного ключа карточек критика/доработки."""
    return hashlib.sha1((body or "").encode("utf-8")).hexdigest()[:10]
