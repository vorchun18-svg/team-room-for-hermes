"""Контроль моделей: запрос уходит ТОЛЬКО на ту модель, которая ожидается (WAVE23 §2).

Причина пакета (проверено на живых данных 17.11): карточка `t_375d5a5f` комнаты `fn`
(исполнитель `team-local`, локальная Qwen) выполнилась на `anthropic/claude-sonnet-5-5` за
$2,45. Приложение при создании корневой карточки писало `model_override` модели
**руководителя** (`status='triage'`, `assignee=null`), а когда Hermes назначал
исполнителя, переопределение оставалось. Сверки «модель карточки ↔ ожидаемая модель
исполнителя» не было нигде — только подпись «проверьте».

Что делает модуль:

* ``expected_model`` — **единственный** источник правды, какая модель ожидается у
  участника: выбор человека для карточки → переопределение комнаты → `config.yaml`
  профиля Hermes → «неизвестно»;
* ``override_for_card`` — что вообще можно писать в карточку при создании (только выбор
  комнаты; модель профиля не «пинится»);
* ``tick`` — быстрый сторож (свой цикл ≤ 3 с, `server/watcher.py`): до запуска исправляет
  переопределение штатной функцией движка, а запущенное на чужой модели **останавливает
  и перезапускает** на верной; «неизвестно» — только предупреждение;
* ``model_check`` — `GET /api/rooms/{id}/model-check`: что ожидается, что записано в
  карточке, на чём был последний запуск, сколько исправлений/остановок за сутки;
* ``card_stop`` / ``card_resume`` / ``card_set_model`` — те же три действия, что кнопки
  остановки в Hermes, для одной карточки (остановить без потери работы, продолжить,
  сменить модель и продолжить);
* ``attach`` — лента `model_guard[]` в деталях запроса; ``diag_item`` — пункт «Проверки
  системы».

Правила безопасности: реальные профили и `state.db` — только чтение (`sqlite mode=ro`);
в доску пишем только CLI `hermes kanban` и штатным мостом `tools/kb_bridge.py`; чужие
tenant и доски не трогаем; при неопределённой модели работу не убиваем.

    from server.model_guard import tick, expected_model, model_check
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

try:                                        # import server.model_guard
    from . import agent_models as models
    from . import statefiles as sf
except ImportError:                          # python server/app.py (плоский импорт)
    import agent_models as models            # type: ignore
    import statefiles as sf                  # type: ignore

#: режимы контроля: `enforce` — исправляем сами (по умолчанию), `warn` — только предупреждаем
MODES = ("enforce", "warn")
DEFAULT_MODE = "enforce"
MODE_LABELS = {"enforce": "Строго: неверную модель исправляю сам",
               "warn": "Только предупреждать — решаю я"}
MODE_HINTS = {
    "enforce": "Расхождение исправляется до запуска; запущенное на чужой модели "
               "останавливается и перезапускается",
    "warn": "Приложение только показывает расхождение — останавливать и перезапускать "
            "ничего не будет",
}
#: свой быстрый цикл сторожа (секунды) — отдельно от общего тика наблюдателя
GUARD_TICK = 3.0
#: карточку моложе этого возраста не останавливаем: воркер мог ещё не записать сессию
GUARD_MIN_AGE = 15
#: сколько раз одна карточка перезапускается автоматически (защита от петли)
GUARD_MAX_RESTARTS = 2
#: сколько секунд после парковки карточку не паркуем и не спрашиваем человека повторно
PARK_QUIET_S = 6 * 3600
#: как часто повторять НЕУДАВШУЮСЯ остановку (W34-F1): карточка снова в очереди, но
#: спамить журнал/ветку каждую секунду нельзя. Человек видит попытки и статус.
STOP_RETRY_S = 180
#: как часто писать новую строку о неудаче, если она повторяется (журнал не копим)
STOP_LOG_S = 3600
#: сколько раз preflight может снимать карточку с чужой модели (на новую попытку — снова)
RECLAIM_MAX = 3
#: как часто повторять одно и то же предупреждение по одной карточке (журнал не копим)
WARN_TTL = 1800
#: статусы «ещё не запущена» — здесь правится переопределение
#: `review` — тоже «ещё не запущена»: Hermes отдаёт такую карточку рецензенту (воркер берёт её
#: со статусом `running`, `source_status=review`). Без переопределения модели она шла на модель
#: профиля, сторож убивал её, она возвращалась в `review` и всё повторялось каждую минуту.
PENDING_STATUSES = ("triage", "todo", "ready", "blocked", "queued", "scheduled", "review")
#: статусы «пошла» — здесь сверяется факт из сессии воркера
RUNNING_STATUSES = ("running",)
#: карточки этих статусов не трогаем никогда
LOCKED_STATUSES = ("done", "archived")
#: статусы, в которых сторож не переставляет модель: `blocked` ждёт решения
#: человека (перестановка туда бесполезна и только крутит доску), `done`/`archived`
#: завершены. W44: именно `blocked` давала 500 перестановок одной карточки.
SKIP_STATUSES = ("blocked", "done", "archived")
#: стоп-кран: столько перестановок модели/мышления на одной карточке за окно
#: считаются петлёй (W44). Больше `SWITCH_MAX` за `SWITCH_WINDOW_S` — сторож
#: перестаёт трогать карточку и поднимает пункт руководителю «модель не применяется».
SWITCH_MAX = 3
SWITCH_WINDOW_S = 10 * 60
#: сколько секунд после стоп-крана карточку не трогаем (потом можно снова, если
#: человек не выбрал модель заново — выбор заново снимает стоп-кран сразу)
SWITCH_PAUSE_S = 3600
#: кольцо событий в состоянии комнаты (журнал комнаты — полный, это только для ленты)
MAX_EVENTS = 200
#: как часто повторять предупреждение «модель неизвестна» по одной карточке
UNKNOWN_TTL = 86400
TENANT_PREFIX = "room:"
#: префикс служебных сообщений приложения в ветке запроса
NOTE_PREFIX = "[Контроль моделей]"
#: слова, которыми человек просит продолжить (сообщение возобновляет остановленную карточку)
RESUME_WORDS = ("продолжай", "продолжи", "продолжайте", "продолжаем", "продолжить",
                "дальше", "поехали", "возобнови", "возобновить", "go on", "continue")
#: маркер вопроса «От вас нужно» (тот же, что читает `server/answers.py`)
LEAD_QUESTION_MARK = "[Руководитель · вопрос]"

#: алиасы моделей: только реальные пары «одно и то же имя по-разному».
#: Похожие имена (qwen36 / qwen36v, glm-5.3 / glm-5.3-flash) — РАЗНЫЕ модели.
#: (W34-A1: единственное место разбора — `agent_models.model_key`; ALIASES оставлен
#:  псевдонимом для старых импортов.)
ALIASES = models.MODEL_ALIASES
#: алиасы провайдеров (только написание одного и того же слага)
PROVIDER_ALIASES = models.PROVIDER_ALIASES


# ---------------------------------------------------------------- нормализация

def canon_model(value) -> str:
    """Имя модели для сравнения — ЕДИНЫЙ разбор `agent_models.model_key` (W34-A1).

    Отбрасываются только не-модельные части: регистр, `провайдер/`, `:latest`, номер
    сборки (`:1017`, `-1017`). `qwen36v` не превращается в `qwen36`.
    """
    return models.model_key(value)


def canon_provider(value) -> str:
    """Имя провайдера для сравнения — тот же единый разбор (алиасы написания)."""
    return models.provider_key(value)


def _qualified(value) -> tuple[str, str]:
    """`провайдер/модель` → (провайдер, модель); иначе пусто (двоеточие не режем)."""
    text = str(value or "").strip()
    if "/" not in text:
        return "", ""
    left, right = text.split("/", 1)
    if not left.strip() or not right.strip():
        return "", ""
    return canon_provider(left), canon_model(right)


def same_model(expected, actual) -> bool:
    """Одна и та же модель? Пустая модель — «неизвестно», а не «совпало»."""
    exp = expected if isinstance(expected, dict) else {}
    got = actual if isinstance(actual, dict) else {}
    exp_model = canon_model(exp.get("model"))
    got_model = canon_model(got.get("model"))
    if not exp_model or not got_model:
        return False
    q_provider, q_model = _qualified(got.get("model"))
    got_provider = canon_provider(got.get("provider"))
    if q_model:
        got_model = q_model
        got_provider = got_provider or q_provider
    if got_model != exp_model:
        return False
    exp_provider = canon_provider(exp.get("provider"))
    if exp_provider and got_provider and exp_provider != got_provider:
        return False              # та же модель у платного провайдера — это те же деньги
    return True


def short(provider, model, reasoning="") -> str:
    """«провайдер · модель · мышление» без лишних пустых частей."""
    parts = [p for p in (str(provider or ""), str(model or "")) if p]
    if reasoning:
        parts.append(models.EFFORT_SHORT.get(str(reasoning).lower(), str(reasoning)))
    return " · ".join(parts)


def _one_line(text) -> str:
    return " ".join(str(text or "").split())


# ---------------------------------------------------------------- режим комнаты

def normalize_mode(value) -> str:
    mode = str(value or "").strip().lower()
    return mode if mode in MODES else DEFAULT_MODE


def mode_of(room) -> str:
    """Режим контроля комнаты: `enforce` (по умолчанию) или `warn`."""
    room = room if isinstance(room, dict) else {}
    return normalize_mode(room.get("model_guard"))


def mode_block(room) -> dict:
    """Готовая строка настройки для карточки комнаты (W23.7)."""
    name = mode_of(room)
    return {"mode": name, "on": True, "label": MODE_LABELS[name], "hint": MODE_HINTS[name],
            "modes": [{"id": m, "label": MODE_LABELS[m]} for m in MODES]}


# ---------------------------------------------------------------- ожидаемая модель

def _scalar(text: str, section: str, key: str) -> str:
    """`section:` → `key: value` первого уровня вложенности (без PyYAML)."""
    inside = False
    level: int | None = None
    for raw in (text or "").splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        line = raw.strip()
        if indent == 0:
            inside = line.split(":", 1)[0].strip() == section
            level = None
            continue
        if not inside or line.startswith("-"):
            continue
        if level is None:
            level = indent
        if indent != level:
            continue
        name = line.split(":", 1)[0]
        if name != key:
            continue
        rest = line[len(name):].lstrip()
        if rest[:1] in (":", "="):
            rest = rest[1:]
        value = rest.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        return value
    return ""


def _config_text(path: Path) -> str:
    try:
        return Path(path).read_text("utf-8", "replace")
    except OSError:
        return ""


def base_url_of(cfg, profile, *, shared: bool = False) -> str:
    """`model.base_url` профиля (для локального провайдера) — только чтение."""
    path = (Path(getattr(cfg, "hermes_home", "") or "") / "config.yaml") if shared \
        else models.config_path(cfg, profile)
    return _scalar(_config_text(path), "model", "base_url")


def expected_model(cfg, room, profile, card_id=None, card=None) -> dict:
    """Ожидаемая модель участника (W23.1): user → room → profile → none.

    `card_id` учитывает выбор человека для КОНКРЕТНОЙ карточки (`card_model`): он
    сильнее настроек комнаты, сторож такой выбор не «исправляет».

    1.18.0 (часть A1): для служебных (рутинных) карточек — свод, уточнение,
    итоговая сверка — ожидаемая модель берётся из ``routine_model`` комнаты, а
    если она не выбрана, карточку не трогаем (``routine_keep``).
    """
    out = {"provider": "", "model": "", "reasoning": "", "source": "none",
           "base_url": "", "label": ""}
    name = str(profile or "").strip()
    room = room if isinstance(room, dict) else {}
    routine = models.routine_card_model(cfg, room, card, card_id=card_id)
    if routine:
        if routine.get("keep"):
            out.update(provider=routine.get("provider") or "",
                       model=routine.get("model") or "",
                       reasoning=routine.get("reasoning") or "",
                       source="routine_keep", routine=True)
            out["label"] = short(out["provider"], out["model"])
            return out
        out.update(provider=routine.get("provider") or "",
                   model=routine.get("model") or "",
                   reasoning=routine.get("reasoning") or "",
                   source="routine", routine=True)
        out["label"] = short(out["provider"], out["model"], out.get("reasoning"))
        return out
    if not name:
        return out
    room_id = str(room.get("id") or "")
    if card_id and room_id:
        chosen = (user_models(cfg, room_id).get(str(card_id)) or {})
        if chosen.get("model"):
            out.update(provider=str(chosen.get("provider") or ""),
                       model=str(chosen.get("model") or ""), source="user")
            out["label"] = short(out["provider"], out["model"])
            return out
    settings = models.settings_of(room).get(name) or {}
    if settings.get("provider") and settings.get("model"):
        out.update(provider=settings["provider"], model=settings["model"],
                   reasoning=str(settings.get("reasoning") or ""), source="room")
        out["label"] = short(out["provider"], out["model"], out["reasoning"])
        return out
    info = models.default_info(cfg, name)
    if info.get("provider") and info.get("model"):
        out.update(provider=info["provider"], model=info["model"],
                   reasoning=str(info.get("reasoning") or ""), source="profile",
                   base_url=base_url_of(cfg, name, shared=(info.get("source") == "global")))
        out["label"] = short(out["provider"], out["model"], out["reasoning"])
    return out


def override_for_card(room, profile) -> dict:
    """Что можно записать в карточку при создании: ТОЛЬКО выбор комнаты.

    Модель профиля не переносим: она и так действует (движок читает `config.yaml`), а
    «пин» навсегда перекрыл бы будущую смену настроек агента. Именно перенос модели
    руководителя на корневую карточку и сжёг $2,45 у `team-local`.
    """
    out = {"provider": "", "model": "", "reasoning": ""}
    settings = models.settings_of(room).get(str(profile or "").strip()) or {}
    if settings.get("provider") and settings.get("model"):
        out.update(provider=settings["provider"], model=settings["model"],
                   reasoning=str(settings.get("reasoning") or ""))
    return out


def _want_for(cfg, room, profile, card_id=None, card=None) -> dict:
    """Желаемое состояние карточки: выбор человека для неё, иначе выбор комнаты.

    1.18.0: рутинные карточки (свод, уточнение, итоговая сверка) идут на
    ``routine_model`` комнаты; без выбранной рутинной модели их модель сохраняется
    как есть (сторож не снимает переопределение).

    W44: единый расчёт для обоих циклов сторожа (`tick` и `preflight`). Раньше
    `preflight` считал желаемую модель без рутинной ветки и спорил с `tick`:
    один ставил модель участника, другой — рутинную, и на заблокированной карточке
    это давало 500 перестановок.
    """
    room_id = str((room or {}).get("id") or "") if isinstance(room, dict) else ""
    user = user_models(cfg, room_id) if room_id else {}
    return _want_with(user, room, profile, card_id=card_id, card=card, cfg=cfg)


def needs_update(card: dict, want: dict) -> bool:
    """Расходится ли запись карточки с желаемой (по нормализации, не по буквам)."""
    card = card if isinstance(card, dict) else {}
    want = want if isinstance(want, dict) else {}
    have = {"provider": card.get("provider") or "", "model": card.get("model") or ""}
    if not want.get("model"):
        return bool(have["model"] or have["provider"])
    return not same_model(want, have)


def _change_effort(card_effort, want_effort) -> bool:
    """Отличается ли уровень мышления (сравнение по нормализованной строке)."""
    return str(card_effort or "").strip().lower() != str(want_effort or "").strip().lower()


def _card_changed(before: dict, after: dict) -> bool:
    """Изменилось ли хоть что-то из модели/провайдера/мышления после записи."""
    before = before if isinstance(before, dict) else {}
    after = after if isinstance(after, dict) else {}
    if canon_model(before.get("model")) != canon_model(after.get("model")):
        return True
    if canon_provider(before.get("provider")) != canon_provider(after.get("provider")):
        return True
    return _change_effort(before.get("reasoning"), after.get("reasoning"))


def _apply_want(cfg, board: str, card: dict, want: dict):
    """Записать модель/мышление карточке штатным мостом (одно место записи).

    W44: `push_model` сам передаёт и уровень мышления (`--effort`/`--clear-effort`),
    поэтому отдельный второй вызов `push_effort` не нужен — он писал лишнее событие
    `reasoning_effort_set` даже тогда, когда мышление уже стояло нужное.
    """
    push = getattr(models, "push_model", None)
    if not callable(push):
        return [], [{"id": card.get("id"), "reason": "мост к Hermes недоступен"}]
    return push(cfg, board, [card], want)


# ---------------------------------------------------------------- состояние комнаты

def state_path(cfg, room_id) -> Path:
    return Path(cfg.state_dir) / str(room_id) / "model_guard.json"


def _blank_state() -> dict:
    return {"updated_at": 0, "restarts": {}, "user_model": {}, "stopped": {},
            "unknown": {}, "warned": {}, "events": [], "pins": {}, "holds": {},
            "reclaimed": {}, "attempts": {}, "pin_cursor": 0, "incidents": [], "effort": {},
            # W34-F1: карточки, которые сторож пытался остановить и НЕ СМОГ удержать.
            # Это не «остановлено»: карточка снова в очереди и может работать на чужой
            # модели. Храним попытки/статус/ошибку, чтобы человек видел правду.
            "stop_failed": {},
            # W29-I1: карточки, которые сторож УЖЕ ставил на паузу по нашей причине —
            # второй раз не блокируем никогда (иначе «блок ↔ снять» и размыкатель петель
            # Hermes уводит карточку в triage, где её подхватывает чужой specifier).
            "park_once": {},
            # W44: счётчик перестановок модели/мышления по карточкам (окно 10 минут)
            # и карточки, на которых сработал стоп-кран «модель не применяется».
            "switches": {}, "stalled": {}}


def _prune_incidents(items, *, now=None) -> list:
    """Журнал инцидентов: только окно счётчика (7 суток) и не больше ``MAX_INCIDENTS``.

    Старые записи бесполезны: ``incidents(days=7)``/``incidents_count`` их не видят,
    а файл ``model_guard.json`` без ротации растёт вечно. Сортировка не нужна —
    ``incident()`` пишет по времени в конец.
    """
    since = int(now or time.time()) - INCIDENT_WINDOW
    fresh = []
    for item in items or []:
        try:
            at = int(item.get("at") or 0)
        except (TypeError, ValueError):
            continue
        if at >= since:
            fresh.append(item)
    if len(fresh) <= MAX_INCIDENTS:
        return fresh
    # W34-F1 (C-06): сначала сохраняем РЕАЛЬНЫЕ случаи, служебные (`pinned`/`held`)
    # вытесняются первыми — иначе 500 пинов могут выкинуть настоящую чужую модель.
    real = [i for i in fresh if str(i.get("kind") or "") in INCIDENT_KINDS]
    service = [i for i in fresh if str(i.get("kind") or "") not in INCIDENT_KINDS]
    if len(real) >= MAX_INCIDENTS:
        kept = real[-MAX_INCIDENTS:]
    else:
        kept = service[-(MAX_INCIDENTS - len(real)):] + real
    kept.sort(key=lambda i: int(i.get("at") or 0))
    return kept


def read_state(cfg, room_id) -> dict:
    """Состояние сторожа комнаты (мусор и старые файлы не роняют чтение)."""
    try:
        raw = sf.read_json(state_path(cfg, room_id), {})
    except Exception:                        # noqa: BLE001 - файл вторичен
        raw = {}
    data = _blank_state()
    if not isinstance(raw, dict):
        return data
    for key in ("restarts", "user_model", "stopped", "unknown", "warned",
                "pins", "holds", "reclaimed", "attempts", "effort", "park_once",
                "stop_failed", "switches", "stalled"):
        value = raw.get(key)
        if isinstance(value, dict):
            data[key] = {str(k): v for k, v in value.items() if isinstance(v, dict)}
    events = raw.get("events")
    data["events"] = [e for e in (events or []) if isinstance(e, dict)][-MAX_EVENTS:]
    incidents = raw.get("incidents")
    # Ротация журнала: записи старше окна счётчика (7 суток) не храним — счётчики
    # `incidents_count*` их и так не видят, а файл состояния рос бы бесконечно.
    data["incidents"] = _prune_incidents([i for i in (incidents or []) if isinstance(i, dict)])
    for key in ("updated_at", "pin_cursor"):
        try:
            data[key] = int(raw.get(key) or 0)
        except (TypeError, ValueError):
            data[key] = 0
    return data


def _mutate(cfg, room_id, change) -> dict:
    """Прочитать → изменить → записать под замком (одно место записи состояния)."""
    path = state_path(cfg, room_id)
    with sf.lock_for(path):
        data = read_state(cfg, room_id)
        change(data)
        data["updated_at"] = int(time.time())
        data["events"] = [e for e in data.get("events") or [] if isinstance(e, dict)][-MAX_EVENTS:]
        # ротация и на записи: файл не копит инциденты старше 7 суток
        data["incidents"] = _prune_incidents([i for i in data.get("incidents") or []
                                              if isinstance(i, dict)])
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            sf.write_json_atomic(path, data)
        except Exception:                    # noqa: BLE001 - состояние вторично
            pass
    return data


def user_models(cfg, room_id) -> dict:
    """Выбор модели человеком для конкретных карточек: `{task_id: {provider, model, at}}`."""
    return dict(read_state(cfg, room_id).get("user_model") or {})


def set_user_model(cfg, room_id, card_id, provider="", model="") -> dict:
    """Запомнить (или снять) выбор человека для карточки."""
    card_id = str(card_id or "")
    entry = {"provider": str(provider or ""), "model": str(model or ""),
             "at": int(time.time())} if model else None

    def change(data):
        # выбор человека снимает стоп-кран: карточку снова можно вести к цели
        data["stalled"].pop(card_id, None)
        if entry is None:
            data["user_model"].pop(card_id, None)
        else:
            data["user_model"][card_id] = entry

    _mutate(cfg, room_id, change)
    return entry or {}


def stopped_by(cfg, room_id, card_id) -> str:
    """Кто остановил карточку: `user` | `guard` | `""`."""
    item = (read_state(cfg, room_id).get("stopped") or {}).get(str(card_id)) or {}
    return str(item.get("by") or "")


def mark_stopped(cfg, room_id, card_id, *, by: str = "user", reason: str = "", model: str = "",
                 provider: str = "", cost_usd=None) -> dict:
    """Запомнить остановку карточки (W23.8 + W23-ST).

    `model`/`provider`/`cost_usd` — что было в работе на момент остановки: интерфейсу
    нужна строка «Остановлено вами в 10:41 · модель: …, сэкономлено ≈ $…», а взять её
    больше неоткуда — прогон к этому моменту уже снят (`reclaim`). Нет данных —
    `""`/`None`, без выдумывания.
    """
    item = {"by": str(by or "user"), "at": int(time.time()), "reason": _one_line(reason)[:200],
            "model": _one_line(model)[:120], "provider": _one_line(provider)[:60], "cost_usd": None}
    try:
        if cost_usd not in (None, ""):
            item["cost_usd"] = round(float(cost_usd), 4)
    except (TypeError, ValueError):
        item["cost_usd"] = None

    def change(data):
        data["stopped"][str(card_id)] = item

    _mutate(cfg, room_id, change)
    return item


def clear_stopped(cfg, room_id, card_id) -> bool:
    removed = {"value": False}

    def change(data):
        removed["value"] = data["stopped"].pop(str(card_id), None) is not None

    _mutate(cfg, room_id, change)
    return bool(removed["value"])


def stopped_by_user(cfg, room_id) -> dict:
    """`{task_id: {...}}` — карточки, остановленные человеком и ещё не продолженные."""
    items = read_state(cfg, room_id).get("stopped") or {}
    return {str(k): v for k, v in items.items() if str((v or {}).get("by") or "") == "user"}


# ---------------------------------------------------------------- стоп-кран петель (W44)

def _stalled_active(item, stamp) -> bool:
    """Действует ли запись стоп-крана (пауза ещё не вышла)."""
    if not isinstance(item, dict):
        return False
    try:
        at = int(item.get("at") or 0)
    except (TypeError, ValueError):
        return False
    return bool(at) and (int(stamp) - at) < SWITCH_PAUSE_S


def _is_stalled(state: dict, card_id, stamp) -> bool:
    """Карточка на стоп-кране «модель не применяется» — не переставляем её."""
    item = ((state or {}).get("stalled") or {}).get(str(card_id or "")) or {}
    return _stalled_active(item, stamp)


def not_applied_text(card_id, profile="", count=0, title="") -> str:
    """Понятный человеку текст пункта «модель не применяется» (без жаргона)."""
    what = ("«%s»" % str(title).strip()) if str(title or "").strip() else "карточка"
    where = " (%s" % str(card_id or "—")
    if str(profile or "").strip():
        where += ", исполнитель %s" % str(profile).strip()
    where += ")"
    times = max(1, int(count or 0))
    return ("Модель не применяется: у %s%s модель менялась %d %s за 10 минут и каждый раз "
            "возвращалась обратно. Я перестал её переставлять, чтобы не крутить одно и то же. "
            "Проверьте, не меняет ли модель другая программа или настройка, и выберите модель "
            "карточки заново."
            % (what, where, times, models_ru(times, "раз", "раза", "раз")))


def not_applied(cfg, room_id, *, now=None) -> list:
    """Карточки, на которых сейчас действует стоп-кран «модель не применяется»."""
    stamp = int(now or time.time())
    items = read_state(cfg, room_id).get("stalled") or {}
    out = []
    for cid, item in items.items():
        if not _stalled_active(item, stamp):
            continue
        out.append({"card_id": str(cid), "at": int(item.get("at") or 0),
                    "count": int(item.get("count") or 0),
                    "profile": str(item.get("profile") or ""),
                    "root_id": str(item.get("root_id") or ""),
                    "title": str(item.get("title") or ""),
                    "text": str(item.get("text") or not_applied_text(
                        cid, item.get("profile") or "", item.get("count") or 0,
                        item.get("title") or ""))})
    out.sort(key=lambda i: -int(i.get("at") or 0))
    return out


def _record_switch(cfg, room_id, card_id, *, profile="", root_id="", title="",
                   now=None) -> dict:
    """Записать перестановку модели/мышления карточке и взвести стоп-кран при петле.

    Возвращает `{count, new}`: `count` — сколько перестановок за окно 10 минут,
    `new` — стоп-кран сработал именно сейчас (нужно поднять пункт руководителю).
    """
    stamp = int(now or time.time())
    cid = str(card_id or "")
    result = {"count": 0, "new": False}

    def change(data):
        cut = stamp - SWITCH_WINDOW_S
        entry = data["switches"].setdefault(cid, {"times": [], "at": 0})
        times = []
        for value in entry.get("times") or []:
            try:
                moment = int(value)
            except (TypeError, ValueError):
                continue
            if moment >= cut:
                times.append(moment)
        times.append(stamp)
        entry["times"] = times[-20:]
        entry["at"] = stamp
        result["count"] = len(times)
        prev = (data.get("stalled") or {}).get(cid)
        if len(times) > SWITCH_MAX and not _stalled_active(prev, stamp):
            data.setdefault("stalled", {})[cid] = {
                "at": stamp, "count": len(times), "profile": str(profile or ""),
                "root_id": str(root_id or ""), "title": str(title or ""),
                "text": not_applied_text(cid, profile, len(times), title)}
            result["new"] = True

    _mutate(cfg, room_id, change)
    return result


def _announce_stalled(cfg, room, card_id, *, root_id="", profile="", title="",
                      now=None) -> str:
    """Поднять пункт руководителю «модель не применяется» (один раз на стоп-кран)."""
    room = room if isinstance(room, dict) else {}
    room_id = str(room.get("id") or "")
    cid = str(card_id or "")
    item = ((read_state(cfg, room_id).get("stalled") or {}).get(cid) or {})
    text = str(item.get("text") or not_applied_text(cid, profile, item.get("count") or 0,
                                                     title))
    target = str(root_id or item.get("root_id") or cid)
    _note(cfg, room, target, "%s %s" % (LEAD_QUESTION_MARK, text))
    record(cfg, room_id, "not_applied", card_id=cid, root_id=target,
           profile=str(profile or item.get("profile") or ""), text=text)
    try:
        incident(cfg, room_id, "not_applied", card_id=cid,
                 profile=str(profile or item.get("profile") or ""), root_id=target,
                 path="guard", text=text, at=now)
    except Exception:                        # noqa: BLE001 - журнал вторичен
        pass
    return text


def _restarts(cfg, room_id, card_id) -> int:
    try:
        return int((read_state(cfg, room_id).get("restarts") or {}).get(str(card_id), {}).get("count") or 0)
    except (TypeError, ValueError):
        return 0


def _clear_restarts(cfg, room_id, card_id) -> bool:
    """Сбросить бюджет перезапусков: карточка поехала на верной модели — проблема решена.

    Иначе два старых расхождения «съедали» весь лимит навсегда, и следующая (новая)
    проблема сразу парковала карточку в `blocked` без единой попытки.
    """
    removed = {"value": False}

    def change(data):
        removed["value"] = data["restarts"].pop(str(card_id), None) is not None

    _mutate(cfg, room_id, change)
    return bool(removed["value"])


def _bump_restarts(cfg, room_id, card_id, model="") -> int:
    count = {"value": 0}

    def change(data):
        item = data["restarts"].setdefault(str(card_id), {})
        item["count"] = int(item.get("count") or 0) + 1
        item["at"] = int(time.time())
        item["model"] = str(model or "")
        count["value"] = item["count"]

    _mutate(cfg, room_id, change)
    return count["value"]


def _journal(cfg, room_id, text: str, *, kind: str = "model_guard", actor: str = "app") -> None:
    """Строка в журнал комнаты (`journal.jsonl`) — как у `agent_models._journal`."""
    try:
        path = Path(cfg.state_dir) / str(room_id) / "journal.jsonl"
        with sf.lock_for(path):
            events = sf.read_jsonl(path)
            number = 0
            for event in events:
                ident = str((event or {}).get("id") or "")
                if ident.startswith("j_") and ident[2:].isdigit():
                    number = max(number, int(ident[2:]))
            sf.append_jsonl(path, {"id": "j_%04d" % (number + 1), "room": str(room_id),
                                   "at": int(time.time()), "kind": kind, "actor": actor,
                                   "text": _one_line(text)[:400]})
    except Exception:                        # noqa: BLE001 - журнал вторичен
        pass


def record(cfg, room_id, kind: str, *, card_id="", root_id="", profile="",
           expected=None, actual=None, cost_usd=None, text="", keep_journal: bool = False,
           actor: str = "app") -> dict:
    """Событие контроля: кольцо в состоянии комнаты + (по умолчанию) журнал комнаты."""
    event = {"at": int(time.time()), "kind": str(kind), "card_id": str(card_id or ""),
             "root_id": str(root_id or ""), "profile": str(profile or ""),
             "expected": {"provider": str((expected or {}).get("provider") or ""),
                          "model": str((expected or {}).get("model") or "")},
             "actual": {"provider": str((actual or {}).get("provider") or ""),
                        "model": str((actual or {}).get("model") or "")},
             "cost_usd": (None if cost_usd in (None, "") else round(float(cost_usd), 4)),
             "text": _one_line(text)}

    def change(data):
        data["events"] = (data.get("events") or []) + [event]

    _mutate(cfg, room_id, change)
    if not keep_journal and event["text"]:
        # `actor` — кто действовал: приложение (`app`) или человек (`mikhail`).
        _journal(cfg, room_id, event["text"], kind="model_guard_" + str(kind),
                 actor=str(actor or "app"))
    return event


def events(cfg, room_id, root_id=None, *, limit: int = 50) -> list:
    """События контроля комнаты (новые первыми); `root_id` — только по одному запросу.

    `root_id` пишется в событие в момент вмешательства (подъём по `task_links`), поэтому
    фильтр по нему дешёвый и не требует чтения доски на странице запроса.
    """
    items = [e for e in read_state(cfg, room_id).get("events") or [] if isinstance(e, dict)]
    if root_id:
        wanted = str(root_id)
        items = [e for e in items if str(e.get("root_id") or "") == wanted]
    items = sorted(items, key=lambda e: int(e.get("at") or 0), reverse=True)
    return items[:max(1, int(limit))]


# ---------------------------------------------------------------- инциденты сторожа
#
# W29-P1 п.6: сторож — редкая страховка, цель — 0 вмешательств. Поэтому КАЖДОЕ его
# вмешательство (пин, пауза, снятие паузы, остановка) — запись с фактами: карточка, кто её
# создал, через сколько секунд после создания сторож вмешался и каким путём. Счётчик
# «вмешательств контроля моделей за 7 дней» уходит в `/api/health` и в «Проверку системы»:
# пока он растёт, корень (пин при создании) не закрыт.


def _card_meta(con, card_id) -> dict:
    """Кто и когда создал карточку: `{created_by, created_at}` (для журнала вмешательств)."""
    if con is None or not str(card_id or "").strip():
        return {}
    try:
        row = con.execute("SELECT created_by, created_at FROM tasks WHERE id = ?",
                          (str(card_id),)).fetchone()
    except sqlite3.Error:
        return {}
    if row is None:
        return {}
    text = row["created_by"] if "created_by" in row.keys() else ""
    try:
        created = int(row["created_at"] or 0)
    except (TypeError, ValueError):
        created = 0
    return {"created_by": str(text or ""), "created_at": created}


def incident(cfg, room_id, kind: str, *, card_id="", profile="", root_id="", path="",
             con=None, meta=None, expected=None, actual=None, text="", at=None) -> dict:
    """Записать вмешательство сторожа (карточка, создатель, секунды после создания, путь)."""
    stamp = int(at or time.time())
    info = meta if isinstance(meta, dict) and meta else _card_meta(con, card_id)
    created = 0
    try:
        created = int((info or {}).get("created_at") or 0)
    except (TypeError, ValueError):
        created = 0
    item = {"at": stamp, "kind": str(kind or ""), "path": str(path or ""),
            "card_id": str(card_id or ""), "profile": str(profile or ""),
            "root_id": str(root_id or ""),
            "created_by": str((info or {}).get("created_by") or ""),
            "age_s": (stamp - created) if created else None,
            "expected": {"provider": str((expected or {}).get("provider") or ""),
                         "model": str((expected or {}).get("model") or "")},
            "actual": {"provider": str((actual or {}).get("provider") or ""),
                       "model": str((actual or {}).get("model") or "")},
            "text": _one_line(text)[:300]}

    def change(data):
        data["incidents"] = (data.get("incidents") or []) + [item]

    _mutate(cfg, room_id, change)
    return item


def incidents(cfg, room_id, *, days: float = 7, limit: int = 100) -> list:
    """Вмешательства сторожа за период (новые первыми)."""
    since = int(time.time()) - int(days * 86400)
    items = [i for i in (read_state(cfg, room_id).get("incidents") or [])
             if int(i.get("at") or 0) >= since]
    items.sort(key=lambda i: int(i.get("at") or 0), reverse=True)
    return items[:max(1, int(limit))]


#: какие виды вмешательств считаются «карточка реально шла не на той модели» (W34, Д83).
#: `parked` — удержание после того, как карточка УЖЕ шла на чужой модели (это не
#: «собственная работа сторожа», а обнаруженный настоящий случай: так было с 288
#: удержаниями `t_cf08e0ca`); `stop_failed` — попытка остановить не удалась, карточка
#: осталась в работе — тем более настоящий случай. Счётчик считает КАРТОЧКИ, а не
#: события: повторы одной карточки — это `attempts`, а не новые случаи.
INCIDENT_KINDS = ("fixed", "stopped", "reclaimed", "parked", "stop_failed")
#: собственная работа сторожа (ставит модель, держит паузу) — в честный счётчик не входит
SERVICE_INCIDENT_KINDS = ("pinned", "held", "released", "released_by_ceiling")


def _incident_cards(cfg, room_id, *, days: float = 7, now=None, kinds=INCIDENT_KINDS) -> dict:
    """`{card_id: {attempts, kinds}}` по реальным случаям за период (без повторов карточки)."""
    since = int(now or time.time()) - int(days * 86400)
    allowed = {str(k) for k in (kinds or ())}
    out: dict = {}
    try:
        items = read_state(cfg, room_id).get("incidents") or []
    except Exception:                        # noqa: BLE001 - реестр нечитаем
        return out
    for item in items:
        try:
            if int(item.get("at") or 0) < since:
                continue
        except (TypeError, ValueError):
            continue
        kind = str(item.get("kind") or "")
        cid = str(item.get("card_id") or "")
        if not cid:
            # старые/служебные записи без карточки: не теряем событие, но и не склеиваем
            cid = "_row_%s_%s" % (item.get("at") or 0, kind)
        if allowed and kind not in allowed:
            continue
        slot = out.setdefault(cid, {"attempts": 0, "kinds": {}, "at": 0,
                                    "profile": "", "root_id": ""})
        slot["attempts"] = int(slot.get("attempts") or 0) + 1
        slot["kinds"][kind] = int(slot["kinds"].get(kind) or 0) + 1
        slot["at"] = max(int(slot.get("at") or 0), int(item.get("at") or 0))
        slot["profile"] = str(item.get("profile") or slot.get("profile") or "")
        slot["root_id"] = str(item.get("root_id") or slot.get("root_id") or "")
    # Попытки, которые сторож сделал, но не записал событием (повторы с паузой),
    # всё равно видны человеку числом: берём максимум из событий и состояния.
    try:
        state = read_state(cfg, room_id)
    except Exception:                        # noqa: BLE001
        state = {}
    for cid, entry in (state.get("stop_failed") or {}).items():
        if not isinstance(entry, dict):
            continue
        try:
            at = int(entry.get("at") or 0)
        except (TypeError, ValueError):
            at = 0
        if at < since:
            continue
        slot = out.setdefault(str(cid), {"attempts": 0, "kinds": {}, "at": 0,
                                         "profile": "", "root_id": ""})
        slot["attempts"] = max(int(slot.get("attempts") or 0), int(entry.get("attempts") or 0))
        slot["kinds"].setdefault("stop_failed", 0)
        slot["kinds"]["stop_failed"] = max(int(slot["kinds"].get("stop_failed") or 0),
                                           int(entry.get("attempts") or 0))
        slot["at"] = max(int(slot.get("at") or 0), at)
        slot["profile"] = str(entry.get("profile") or slot.get("profile") or "")
        slot["root_id"] = str(entry.get("root_id") or slot.get("root_id") or "")
    return out


def incidents_count(cfg, room_id, *, days: float = 7, now=None, kinds=INCIDENT_KINDS) -> int:
    """Сколько КАРТОЧЕК реально шло не на той модели за период.

    Считаются все виды, где карточка действительно работала на чужой модели:
    `fixed` (поймана до запуска), `stopped`/`reclaimed` (остановлена), `parked`
    (удержана уже во время чужой работы) и `stop_failed` (остановить не удалось).
    `pinned`/`held`/`released` — собственная работа сторожа, в счётчик НЕ входят.
    Повторы одной карточки дают одно значение; их число — `attempts` в
    `incidents_breakdown`. Именно так 288 `parked` по `t_cf08e0ca` перестают прятаться
    за «21», но и не раздувают счётчик до 354 событий.
    """
    return len(_incident_cards(cfg, room_id, days=days, now=now, kinds=kinds))


def incidents_count_all(cfg, rooms=None, *, days: float = 7, kinds=INCIDENT_KINDS) -> int:
    """То же по всем комнатам (строка «вмешательств за 7 дней» в `/api/health`)."""
    total = 0
    for room in rooms or []:
        if not isinstance(room, dict) or not room.get("id"):
            continue
        try:
            total += incidents_count(cfg, room.get("id"), days=days, kinds=kinds)
        except Exception:                    # noqa: BLE001 - счётчик не валит отчёт
            continue
    return total


def incidents_by_kind(cfg, room_id, *, days: float = 7, now=None) -> dict:
    """Сколько событий каждого вида в журнале сторожа за период (все виды)."""
    since = int(now or time.time()) - int(days * 86400)
    out: dict = {}
    try:
        items = read_state(cfg, room_id).get("incidents") or []
    except Exception:                        # noqa: BLE001 - реестр нечитаем
        return out
    for item in items:
        try:
            if int(item.get("at") or 0) < since:
                continue
        except (TypeError, ValueError):
            continue
        kind = str(item.get("kind") or "other")
        out[kind] = int(out.get(kind) or 0) + 1
    return out


#: как называть виды событий в человеческой подписи (без голой цифры)
INCIDENT_LABELS = {
    "fixed": "исправлено до запуска",
    "stopped": "остановлено",
    "reclaimed": "снято с чужой модели",
    "parked": "удержано после чужой модели",
    "stop_failed": "не удалось остановить",
    "pinned": "назначена модель",
    "parked_service": "удержано",
    "held": "на паузе",
    "released": "пауза снята",
    "released_by_ceiling": "пауза снята по потолку",
    "not_applied": "модель не применяется",
}


def incidents_breakdown(cfg, rooms=None, *, days: float = 7, now=None) -> dict:
    """Раскладка «вмешательств за 7 дней»: карточки, попытки, служебные события.

    Живой пример 02.12: 324 события, из них 288 `parked` — это ОДНА карточка
    `t_cf08e0ca`, которая пять часов шла на чужой модели. Старый счётчик показывал
    «21» и прятал её; счётчик событий показывал бы 354 и раздувал. Поэтому:
    `count` — число РАЗНЫХ карточек с реальным случаем, `attempts` — число попыток
    (повторов) по ним, `by_kind` — события по видам, `cards` — до 20 карточек.
    """
    by_kind: dict = {}
    cards: dict = {}
    for room in rooms or []:
        if not isinstance(room, dict) or not room.get("id"):
            continue
        rid = str(room.get("id"))
        try:
            found = incidents_by_kind(cfg, rid, days=days, now=now)
        except Exception:                    # noqa: BLE001 - одна комната не валит подпись
            continue
        for kind, count in found.items():
            by_kind[kind] = int(by_kind.get(kind) or 0) + int(count or 0)
        try:
            room_cards = _incident_cards(cfg, rid, days=days, now=now)
        except Exception:                    # noqa: BLE001
            room_cards = {}
        for cid, item in room_cards.items():
            slot = cards.setdefault(cid, {"card_id": cid, "room": rid,
                                          "attempts": 0, "kinds": {}, "at": 0,
                                          "profile": "", "root_id": ""})
            slot["attempts"] = int(slot.get("attempts") or 0) + int(item.get("attempts") or 0)
            for kind, number in (item.get("kinds") or {}).items():
                slot["kinds"][kind] = int(slot["kinds"].get(kind) or 0) + int(number or 0)
            slot["at"] = max(int(slot.get("at") or 0), int(item.get("at") or 0))
            slot["profile"] = str(item.get("profile") or slot.get("profile") or "")
            slot["root_id"] = str(item.get("root_id") or slot.get("root_id") or "")
    total = sum(int(v or 0) for v in by_kind.values())
    allowed = {str(k) for k in INCIDENT_KINDS}
    service = sum(int(v or 0) for k, v in by_kind.items() if k not in allowed)
    data = {"count": len(cards), "attempts": sum(int(c.get("attempts") or 0)
                                                 for c in cards.values()),
            "total": total, "service": service, "by_kind": by_kind,
            "cards": sorted(cards.values(), key=lambda c: (-int(c.get("at") or 0)))[:20]}
    data["text"] = incidents_text(data)
    return data


def incidents_text(count) -> str:
    """Готовая строка счётчика: карточки + попытки + объяснение служебных событий.

    Принимает и число (старые вызовы), и словарь `incidents_breakdown`.
    Пример: «Вмешательств контроля моделей за 7 дней: 22 карточки, попыток: 354
    (исправлено до запуска: 20, удержано после чужой модели: 288, …). Ещё 45 —
    собственная работа сторожа: назначена модель: 45».
    """
    if not isinstance(count, dict):
        return ("Вмешательств контроля моделей за 7 дней: %d" % int(count or 0))
    data = count
    honest = int(data.get("count") or 0)
    attempts = int(data.get("attempts") or 0)
    by_kind = data.get("by_kind") or {}
    text = "Вмешательств контроля моделей за 7 дней: %d %s" % (
        honest, models_ru(honest, "карточка", "карточки", "карточек"))
    if attempts:
        text += ", попыток: %d" % attempts
    parts = []
    for kind in INCIDENT_KINDS:
        number = int(by_kind.get(kind) or 0)
        if number:
            parts.append("%s: %d" % (INCIDENT_LABELS.get(kind, kind), number))
    if parts:
        text += " (" + ", ".join(parts) + ")"
    service = int(data.get("service") or 0)
    if service > 0:
        service_parts = []
        for kind, label in INCIDENT_LABELS.items():
            if kind in INCIDENT_KINDS:
                continue
            number = int(by_kind.get(kind) or 0)
            if number:
                service_parts.append("%s: %d" % (label, number))
        text += ". Ещё %d — собственная работа сторожа" % service
        if service_parts:
            text += ": " + ", ".join(service_parts)
    return text


def counters(cfg, room_id, *, now=None, window: int = 86400) -> dict:
    """Счётчики сторожа за сутки: исправления, остановки, оценка сэкономленного."""
    since = int(now or time.time()) - int(window)
    items = [e for e in read_state(cfg, room_id).get("events") or []
             if int(e.get("at") or 0) >= since]
    fixed = sum(1 for e in items if e.get("kind") == "fixed")
    stopped = sum(1 for e in items if e.get("kind") == "stopped")
    warned = sum(1 for e in items if e.get("kind") == "warned")
    saved = 0.0
    for event in items:
        if event.get("kind") in ("stopped", "stopped_by_user") and event.get("cost_usd"):
            saved += float(event["cost_usd"])
    return {"fixed_24h": fixed, "stopped_24h": stopped, "warned_24h": warned,
            "saved_usd_est": round(saved, 2),
            "incidents_7d": incidents_count(cfg, room_id, now=now)}


def counters_text(data: dict, mode: str) -> str:
    """Человеческая строка: «Строгий контроль: 3 исправления и 1 остановка за сутки…»."""
    fixed = int((data or {}).get("fixed_24h") or 0)
    stopped = int((data or {}).get("stopped_24h") or 0)
    saved = float((data or {}).get("saved_usd_est") or 0)
    lead = "Строгий контроль" if mode == "enforce" else "Только предупреждения"
    if not fixed and not stopped:
        return lead + ": расхождений за сутки не было"
    parts = []
    if fixed:
        parts.append("%d %s" % (fixed, models_ru(fixed, "исправление", "исправления", "исправлений")))
    if stopped:
        parts.append("%d %s" % (stopped, models_ru(stopped, "остановка", "остановки", "остановок")))
    text = lead + ": " + " и ".join(parts) + " за сутки"
    if saved > 0:
        text += ", сэкономлено ≈ $%s" % ("%.2f" % saved)
    return text


def models_ru(count: int, one: str, few: str, many: str) -> str:
    """Русская форма слова по числу (1 исправление, 2 исправления, 5 исправлений)."""
    count = abs(int(count))
    if count % 10 == 1 and count % 100 != 11:
        return one
    if 2 <= count % 10 <= 4 and count % 100 not in (12, 13, 14):
        return few
    return many


# ---------------------------------------------------------------- сессии и доска

def _board_db_path(cfg, board: str):
    """Путь к базе доски (для loop_guard, только чтение)."""
    try:
        return Path(cfg.kanban_db(board))
    except Exception:                        # noqa: BLE001 - доски нет
        return None


def _connect(cfg, board: str):
    try:
        db = Path(cfg.kanban_db(board))
    except Exception:                        # noqa: BLE001 - доски нет
        return None
    if not db.exists():
        return None
    try:
        con = sqlite3.connect("file:%s?mode=ro" % db.as_posix(), uri=True, timeout=5)
    except sqlite3.Error:
        return None
    con.row_factory = sqlite3.Row
    return con


def _columns(con, table: str) -> set:
    try:
        return {str(row[1]) for row in con.execute("PRAGMA table_info(%s)" % table)}
    except sqlite3.Error:
        return set()


_SESSIONS: dict = {}


def session_info(cfg, profile, session_id) -> dict:
    """Факт запуска из `state.db` профиля: модель, провайдер, стоимость (`mode=ro`).

    `estimated_cost_usd` есть не во всех версиях Hermes — читаем только существующие
    колонки. Нет файла/сессии — пустой словарь («неизвестно», не выдумываем).
    """
    sid = str(session_id or "").strip()
    if not sid:
        return {}
    path = models.state_path(cfg, profile)
    key = (str(path), sid)
    now = time.time()
    hit = _SESSIONS.get(key)
    if hit and now - float(hit[0] or 0) < 120:
        return dict(hit[1])
    out: dict = {}
    try:
        if Path(path).exists():
            con = sqlite3.connect("file:%s?mode=ro" % Path(path).as_posix(), uri=True, timeout=5)
            try:
                con.row_factory = sqlite3.Row
                cols = _columns(con, "sessions")
                if cols:
                    wanted = [c for c in ("model", "billing_provider", "estimated_cost_usd")
                              if c in cols]
                    row = con.execute("SELECT %s FROM sessions WHERE id = ?"
                                      % ", ".join(wanted), (sid,)).fetchone()
                    if row is not None:
                        data = dict(row)
                        out = {"model": str(data.get("model") or "").strip(),
                               "provider": str(data.get("billing_provider") or "").strip()}
                        cost = data.get("estimated_cost_usd")
                        if cost not in (None, ""):
                            try:
                                out["cost_usd"] = round(float(cost), 4)
                            except (TypeError, ValueError):
                                pass
            finally:
                con.close()
    except Exception:                        # noqa: BLE001 - нет файла/схемы: «неизвестно»
        out = {}
    if len(_SESSIONS) > 500:
        _SESSIONS.clear()
    _SESSIONS[key] = (now, dict(out))
    return out


def same_name(expected, actual) -> bool:
    """Та же МОДЕЛЬ, если не смотреть на написание провайдера.

    Один и тот же локальный адрес Hermes подписывает по-разному: в реальных `sessions`
    профиля `team-local` модель `qwen36v` встречается и как `llamacpp`, и как `custom` (и как
    `openai` у OpenAI-совместимых серверов). Расхождение ярлыка провайдера — НЕ повод
    убивать нормальный запуск; это только предупреждение.
    """
    exp = expected if isinstance(expected, dict) else {}
    got = actual if isinstance(actual, dict) else {}
    exp_model = canon_model(exp.get("model"))
    got_model = canon_model(got.get("model"))
    return bool(exp_model) and exp_model == got_model


def _root_of(con, card_id, *, limit: int = 20) -> str:
    """Корень дерева запроса для карточки (подъём по `task_links.parent_id`)."""
    current = str(card_id or "")
    seen: set = set()
    for _ in range(max(1, int(limit))):
        if not current or current in seen:
            break
        seen.add(current)
        try:
            row = con.execute("SELECT parent_id FROM task_links WHERE child_id = ? "
                              "ORDER BY parent_id LIMIT 1", (current,)).fetchone()
        except sqlite3.Error:
            break
        parent = str((row["parent_id"] if row is not None else "") or "")
        if not parent:
            break
        current = parent
    return current


def _card_row(con, card_id) -> dict:
    try:
        row = con.execute("SELECT id, title, status, assignee, model_override, "
                          "provider_override, reasoning_effort FROM tasks WHERE id = ?",
                          (str(card_id),)).fetchone()
    except sqlite3.Error:
        return {}
    return dict(row) if row is not None else {}


def _ew():
    """Модуль записи в канбан (ленивый импорт — циклов между модулями нет)."""
    try:
        from . import engine_write as mod
    except ImportError:                      # pragma: no cover - плоский импорт
        import engine_write as mod           # type: ignore
    return mod


def _note(cfg, room, root_id, text) -> str:
    """Сообщение приложения в ветку запроса (автор — руководитель комнаты).

    Так же делает `agent_notes` и напоминание об оценке: служебный комментарий пишет
    приложение, но в ветке он от лица руководителя комнаты — иначе агенты его не увидят
    в своей истории. Текст начинается с `[Контроль моделей]`, чтобы человек видел автора.
    """
    lead = str((room or {}).get("orchestrator") or "").strip()
    target = str(root_id or "").strip()
    if not lead or not target:
        return ""
    try:
        _ew().act(cfg, str((room or {}).get("board") or ""), target, "comment",
                  text="%s %s" % (NOTE_PREFIX, _one_line(text)), task_id=target, author=lead)
    except Exception:                        # noqa: BLE001 - сообщение вторично
        return ""
    return text


# ---------------------------------------------------------------- быстрый сторож

def _actual_of(cfg, con, card: dict) -> dict:
    """Факт запуска карточки: `{provider, model, cost_usd, session_id, run_id, started_at}`.

    Берём ТОЛЬКО открытый прогон: закрытый (`ended_at`) — это прошлый запуск, и его
    сессия ничего не говорит о текущем. Иначе сторож мог остановить свежий запуск по
    устаревшей сессии предыдущей попытки.
    """
    try:
        run, sid = models._run_session(con, card.get("id"))       # noqa: SLF001 - общий код
    except Exception:                        # noqa: BLE001 - старая схема
        run, sid = {}, ""
    if isinstance(run, dict) and run.get("ended_at"):
        run, sid = {}, ""
    out = {"provider": "", "model": "", "cost_usd": None, "session_id": sid,
           "run_id": (run or {}).get("id"), "started_at": int((run or {}).get("started_at") or 0),
           "profile": str((run or {}).get("profile") or card.get("assignee") or "")}
    if not sid:
        return out
    got = session_info(cfg, out["profile"], sid)
    out["model"] = str(got.get("model") or "")
    out["provider"] = str(got.get("provider") or "")
    out["cost_usd"] = got.get("cost_usd")
    return out


def _warn_once(cfg, room_id, card_id, *, key="", profile="", expected=None, actual=None,
               cost_usd=None, text="") -> bool:
    """Предупреждение по одной карточке — не чаще раза в `WARN_TTL` на тот же повод.

    Без этого в режиме «только предупреждать» каждый проход (3 с) писал новую строку в
    журнал комнаты: за сутки — десятки тысяч строк, в которых тонут настоящие события.
    """
    now = int(time.time())
    seen = (read_state(cfg, room_id).get("warned") or {}).get(str(card_id)) or {}
    if (now - int(seen.get("at") or 0) < WARN_TTL
            and str(seen.get("key") or "") == str(key or "")):
        return False

    def change(data):
        data["warned"][str(card_id)] = {"at": now, "key": str(key or "")}

    _mutate(cfg, room_id, change)
    record(cfg, room_id, "warned", card_id=card_id, profile=profile, expected=expected,
           actual=actual, cost_usd=cost_usd, text=text)
    return True


def _unknown_once(cfg, room_id, card_id, *, profile, expected, text) -> bool:
    """Предупреждение «модель неизвестна» — не чаще раза в сутки на карточку."""
    now = int(time.time())
    seen = read_state(cfg, room_id).get("unknown") or {}
    if now - int((seen.get(str(card_id)) or {}).get("at") or 0) < UNKNOWN_TTL:
        return False

    def change(data):
        data["unknown"][str(card_id)] = {"at": now, "profile": str(profile or "")}

    _mutate(cfg, room_id, change)
    record(cfg, room_id, "unknown", card_id=card_id, profile=profile, expected=expected,
           text=text, keep_journal=True)
    return True


def tick(cfg, room, *, now=None, log=None, limit: int = 80) -> dict:
    """Один проход быстрого сторожа по комнате (W23.3).

    Возвращает счётчики и списки карточек: `fixed`, `stopped`, `warned`, `unknown`,
    `skipped`. Ничего не делает в демо/моке, без доски, без карточек tenant комнаты.
    """
    room = room if isinstance(room, dict) else {}
    out = {"room": str(room.get("id") or ""), "mode": mode_of(room), "checked": 0,
           "fixed": [], "stopped": [], "warned": [], "unknown": 0, "skipped": 0,
           "stop_failed": [], "errors": [], "skipped_reason": ""}
    room_id = out["room"]
    if not room_id or room.get("archived"):
        out["skipped_reason"] = "no_room"
        return out
    if getattr(cfg, "mock", False) or getattr(cfg, "demo", False):
        out["skipped_reason"] = "demo"
        return out
    tenant = str(room.get("tenant") or (TENANT_PREFIX + room_id))
    if not tenant.startswith(TENANT_PREFIX):
        out["skipped_reason"] = "not_room_tenant"
        return out
    board = str(room.get("board") or getattr(cfg, "board", "") or "team")
    stopped_by_board = _board_blocked(cfg, board)
    if stopped_by_board:                     # W29-I1: песочница не пишет на реальную доску
        out["skipped_reason"] = "sandbox_real_board"
        out["errors"].append(stopped_by_board)
        return out
    if "agent_models" not in room:
        # W29-I1: в реестре комнаты нет записей о моделях вовсе (старая/свежая копия
        # реестра). Ни пинов, ни пауз: чужие карточки не трогаем.
        out["skipped_reason"] = "no_agent_models"
        return out
    con = _connect(cfg, board)
    if con is None:
        out["skipped_reason"] = "no_board"
        return out
    stamp = int(now or time.time())
    gmode = mode_of(room)
    try:
        try:
            cards = models.card_map(cfg, room)
        except Exception as exc:             # noqa: BLE001 - чтение доски вторично
            out["errors"].append("карточки: %s" % str(exc)[:120])
            out["skipped_reason"] = "cards_unreadable"
            return out
        for card in list(cards.values())[:max(1, int(limit))]:
            status = str(card.get("status") or "")
            profile = str(card.get("assignee") or "")
            cid = str(card.get("id") or "")
            if not cid or not profile:
                continue
            if status in SKIP_STATUSES:
                out["skipped"] += 1       # blocked ждёт решения, done/archived завершены
                continue
            if status not in PENDING_STATUSES and status not in RUNNING_STATUSES:
                continue
            # состояние комнаты читаем ОДИН раз на карточку (в нём и «кто остановил», и бюджет)
            state = read_state(cfg, room_id)
            if _is_stalled(state, cid, stamp):
                out["skipped"] += 1       # стоп-кран «модель не применяется» (W44)
                continue
            stopper = str(((state.get("stopped") or {}).get(cid) or {}).get("by") or "")
            try:
                tries = int(((state.get("restarts") or {}).get(cid) or {}).get("count") or 0)
            except (TypeError, ValueError):
                tries = 0
            # Человек остановил — сторож не поднимает. Сторож сам запарковал (после 2
            # перезапусков) — тоже не трогает, пока карточку не поднимут заново.
            if stopper == "user" or (stopper == "guard" and status == "blocked"):
                out["skipped"] += 1
                continue
            try:
                expected = expected_model(cfg, room, profile, card_id=cid, card=card)
            except Exception as exc:         # noqa: BLE001 - конфиг не читается
                out["errors"].append("модель %s: %s" % (profile, str(exc)[:120]))
                continue
            if expected.get("source") == "routine_keep":
                # 1.18.0: рутинная карточка без выбранной routine-модели — не трогаем.
                out["checked"] += 1
                out["skipped"] += 1
                continue
            if expected.get("source") == "none" or not expected.get("model"):
                out["unknown"] += 1
                _unknown_once(cfg, room_id, cid, profile=profile, expected=expected,
                              text="Модель для «%s» неизвестна — сверить не с чем "
                                   "(в профиле и в комнате модель не задана)" % profile)
                continue
            if status in PENDING_STATUSES:
                want = _want_for(cfg, room, profile, cid, card=card)
                if want.get("keep") or not needs_update(card, want):
                    out["checked"] += 1
                    continue
                # 1.18.0 (A2): стоп-кран петель — ≥3 возвратов/перезапусков за сутки
                # → пауза (block), а не очередной «ready» через перезапуск.
                try:
                    from . import loop_guard as _loops
                except ImportError:          # pragma: no cover
                    import loop_guard as _loops  # type: ignore
                loop_info = _loops.should_block(_board_db_path(cfg, board), cid,
                                                now=stamp)
                if loop_info.get("block"):
                    parked = _park(cfg, room, card, room_id=room_id, root_id=_root_of(con, cid),
                                   profile=profile, expected=expected,
                                   actual={"provider": card.get("provider"), "model": card.get("model")},
                                   gmode=gmode, con=con)
                    _loops.record_block(cfg, room_id, cid, loop_info, now=stamp)
                    if parked:
                        out["stopped"].append(cid)
                    else:
                        out["skipped"] += 1
                    continue
                if gmode != "enforce":
                    out["warned"].append(cid)
                    _warn_once(cfg, room_id, cid,
                               key="pending|%s|%s" % (short(card.get("provider"), card.get("model")),
                                                       short(expected["provider"], expected["model"])),
                               profile=profile, expected=expected,
                               actual={"provider": card.get("provider"), "model": card.get("model")},
                               text="Карточка «%s» пойдёт на %s, а ожидается %s — править не буду "
                                    "(режим «только предупреждать»)"
                                    % (profile, short(card.get("provider"), card.get("model"))
                                       or "модель профиля", short(expected["provider"],
                                                                 expected["model"])))
                    continue
                done, failed = _apply_want(cfg, board, card, want)
                if failed:
                    out["errors"].append("мост: %s" % str((failed or [{}])[0].get("reason"))[:120])
                    continue
                root_id = _root_of(con, cid)
                fresh = _cards_by_ids(con, [cid]).get(cid) or {}
                if not _card_changed(card, fresh):
                    # W44: значение уже такое же — событие не пишем и в «исправлено» не считаем
                    out["checked"] += 1
                    continue
                was = short(card.get("provider"), card.get("model")) or "не задана"
                now_label = short(want.get("provider"), want.get("model"),
                                  want.get("reasoning")) or \
                    "модель профиля (%s)" % short(expected["provider"], expected["model"])
                out["fixed"].append(cid)
                record(cfg, room_id, "fixed", card_id=cid, root_id=root_id, profile=profile,
                       expected=expected,
                       actual={"provider": card.get("provider"), "model": card.get("model")},
                       text="Модель карточки исправлена до запуска: %s → %s" % (was, now_label))
                incident(cfg, room_id, "fixed", card_id=cid, profile=profile, root_id=root_id,
                         path="tick", con=con, expected=expected,
                         actual={"provider": card.get("provider"), "model": card.get("model")},
                         text="Модель карточки исправлена до запуска: %s → %s" % (was, now_label))
                # W44: больше 3 перестановок за 10 минут — стоп-кран и пункт руководителю
                sw = _record_switch(cfg, room_id, cid, profile=profile, root_id=root_id,
                                    title=str(card.get("title") or ""), now=stamp)
                if sw.get("new"):
                    _announce_stalled(cfg, room, cid, root_id=root_id, profile=profile,
                                      title=str(card.get("title") or ""), now=stamp)
                continue
            # --- карточка уже идёт: сверяем ФАКТ из сессии воркера
            got = _actual_of(cfg, con, card)
            if not got.get("model"):
                out["unknown"] += 1          # воркер ещё не записал сессию — не трогаем
                continue
            out["checked"] += 1
            expected_pair = {"provider": expected["provider"], "model": expected["model"]}
            if same_model(expected_pair, got):
                if tries:
                    _clear_restarts(cfg, room_id, cid)   # поехали верно — бюджет снова полный
                continue
            root_id = _root_of(con, cid)
            actual_label = short(got.get("provider"), got.get("model"))
            expected_label = short(expected["provider"], expected["model"])
            if same_name(expected_pair, got):
                # модель ТА ЖЕ, расходится только ярлык провайдера (custom/llamacpp/openai у
                # одного локального адреса) — нормальный запуск не убиваем (W23 §2.3)
                _warn_once(cfg, room_id, cid, key="provider|%s|%s" % (actual_label, expected_label),
                           profile=profile, expected=expected, actual=got,
                           cost_usd=got.get("cost_usd"),
                           text="Запуск идёт на модели %s, провайдер записан как «%s» вместо "
                                "«%s» — модель та же, работу не останавливаю"
                                % (expected["model"], got.get("provider") or "—",
                                   expected.get("provider") or "—"))
                continue
            if gmode != "enforce":
                out["warned"].append(cid)
                _warn_once(cfg, room_id, cid, key="running|%s|%s" % (actual_label, expected_label),
                           profile=profile, expected=expected, actual=got,
                           cost_usd=got.get("cost_usd"),
                           text="Запуск идёт на %s вместо ожидаемой %s — останавливать не буду "
                                "(режим «только предупреждать»)" % (actual_label, expected_label))
                continue
            started = int(got.get("started_at") or card.get("started_at") or 0)
            if started and stamp - started < GUARD_MIN_AGE:
                out["skipped"] += 1          # только что взяли — дадим воркеру шанс
                continue
            # Размыкатель петли: карточку уже парковали недавно, а она снова идёт на не той
            # модели (пауза не встала — из `review` `block` не принимается). Второй раз не
            # убиваем и не пишем человеку: журнал и ветка не копят повторов, а причина
            # (переопределение модели) чинится в `preflight` до запуска.
            po = (state.get("park_once") or {}).get(cid) or {}
            if po and stamp - int(po.get("at") or 0) < PARK_QUIET_S:
                out["skipped"] += 1
                continue
            if tries >= GUARD_MAX_RESTARTS or (state.get("reclaimed") or {}).get(cid):
                # W28-C1 п.4: быстрый сторож уже останавливал эту карточку ОДИН раз — второй
                # раз не убиваем (иначе «ошибки» в интерфейсе растут из наших же остановок):
                # парковка и вопрос человеку.
                parked = _park(cfg, room, card, room_id=room_id, root_id=root_id,
                               profile=profile, expected=expected, actual=got, gmode=gmode, con=con)
                if parked:
                    out["stopped"].append(cid)
                elif (read_state(cfg, room_id).get("stop_failed") or {}).get(cid):
                    # карточка НЕ остановлена: это не «пропущено», а настоящий случай,
                    # который человек должен увидеть (health/«Проверки»/деталь)
                    out["stop_failed"].append(cid)
                    out["errors"].append("не удалось остановить %s" % cid)
                else:
                    # карточку уже завершили/увели из работы — парковка отменена (A3 W32)
                    out["skipped"] += 1
                continue
            want = _want_for(cfg, room, profile, cid)
            # Уровень мышления пишем ДО снятия работы: его читают при запуске воркера.
            effort = str(want.get("reasoning") or "")
            if effort != str(card.get("reasoning") or ""):
                try:
                    models.push_effort(cfg, board, [cid], effort)
                except Exception:            # noqa: BLE001 - мышление вторично
                    pass
            # Один процесс (W23-AT1): `set_model` и `reclaim` подряд, без окна `ready` между
            # двумя вызовами — иначе диспетчер подхватил бы карточку со старым переопределением.
            try:
                restarted = _ew().card_restart_on_model(
                    cfg, board, cid, model=want.get("model") or None,
                    provider=str(want.get("provider") or ""),
                    reason="контроль моделей: неверная модель")
            except Exception as exc:         # noqa: BLE001 - одна карточка не рушит проход
                out["errors"].append("остановка %s: %s" % (cid, str(exc)[:120]))
                continue
            if not restarted.get("ok"):
                out["errors"].append("не удалось остановить %s" % cid)
                continue
            _bump_restarts(cfg, room_id, cid, model=str(got.get("model") or ""))
            out["stopped"].append(cid)
            record(cfg, room_id, "stopped", card_id=cid, root_id=root_id, profile=profile,
                   expected=expected, actual=got, cost_usd=got.get("cost_usd"),
                   text="Запуск шёл на %s вместо %s — остановлено и перезапущено на %s"
                        % (actual_label, expected_label, expected_label))
            incident(cfg, room_id, "stopped", card_id=cid, profile=profile, root_id=root_id,
                     path="tick", con=con, expected=expected, actual=got,
                     text="Запуск шёл на %s вместо %s — остановлено и перезапущено"
                          % (actual_label, expected_label))
            _note(cfg, room, root_id or cid,
                  "Запуск шёл на %s вместо %s — остановила и перезапустила на %s"
                  % (actual_label, expected_label, expected_label))
    finally:
        con.close()
    return out


def _status_now(con, cid: str) -> str:
    """Статус карточки НА МОМЕНТ решения: снимок тика к этому времени мог устареть."""
    if con is None or not cid:
        return ""
    try:
        row = con.execute("SELECT status FROM tasks WHERE id=?", (cid,)).fetchone()
    except Exception:                        # noqa: BLE001 - не читается: решает снимок
        return ""
    if row is None:
        return ""
    try:
        return str(row["status"] or "")
    except (KeyError, IndexError, TypeError):
        try:
            return str(row[0] or "")
        except Exception:                    # noqa: BLE001
            return ""


def _stop_failed_text(cid, profile, expected, actual, status, error, attempts) -> str:
    """Человеческая строка «не удалось остановить» — без слова «остановлено»."""
    exp = short(expected.get("provider"), expected.get("model"))
    got = short(actual.get("provider"), actual.get("model")) or "неизвестная модель"
    where = ("карточка снова в очереди (%s)" % status) if status else "статус карточки неизвестен"
    text = ("НЕ УДАЛОСЬ остановить карточку %s (%s): она идёт на %s вместо %s, %s"
            % (cid, profile or "—", got, exp or "выбранной модели", where))
    if error:
        text += "; ошибка: %s" % error
    if attempts > 1:
        text += "; попыток: %d" % attempts
    return _one_line(text)[:400]


def _set_stop_failed(cfg, room_id, cid, *, profile, root_id, expected, actual, status,
                     error, attempts, logged_at=None, now=None) -> dict:
    stamp = int(now or time.time())
    entry = {"at": stamp, "since": 0, "attempts": int(attempts or 1),
             "status": str(status or ""), "error": _one_line(error)[:200],
             "profile": str(profile or ""), "root_id": str(root_id or ""),
             "expected": {"provider": str((expected or {}).get("provider") or ""),
                          "model": str((expected or {}).get("model") or "")},
             "actual": {"provider": str((actual or {}).get("provider") or ""),
                        "model": str((actual or {}).get("model") or "")},
             "logged_at": int(logged_at or stamp),
             "text": _stop_failed_text(cid, profile, expected or {}, actual or {},
                                       status, error, attempts)}

    def change(data):
        prev = (data.get("stop_failed") or {}).get(str(cid)) or {}
        entry["since"] = int((prev or {}).get("since") or stamp)
        data.setdefault("stop_failed", {})[str(cid)] = entry

    _mutate(cfg, room_id, change)
    return entry


def _clear_stop_failed(cfg, room_id, cid) -> None:
    def change(data):
        (data.get("stop_failed") or {}).pop(str(cid), None)

    _mutate(cfg, room_id, change)


def stop_failures(cfg, room_id, *, now=None, days: float = 7) -> list:
    """Карточки, которые сторож пытался остановить и не смог — для health/«Проверок»."""
    since = int(now or time.time()) - int(days * 86400)
    out = []
    try:
        items = read_state(cfg, room_id).get("stop_failed") or {}
    except Exception:                        # noqa: BLE001 - состояние вторично
        return out
    for cid, entry in items.items():
        if not isinstance(entry, dict):
            continue
        if int(entry.get("at") or 0) < since:
            continue
        out.append({"card_id": str(cid), "at": int(entry.get("at") or 0),
                    "since": int(entry.get("since") or 0),
                    "attempts": int(entry.get("attempts") or 0),
                    "status": str(entry.get("status") or ""),
                    "error": str(entry.get("error") or ""),
                    "profile": str(entry.get("profile") or ""),
                    "root_id": str(entry.get("root_id") or ""),
                    "text": str(entry.get("text") or "")})
    out.sort(key=lambda i: -int(i.get("at") or 0))
    return out


def stop_failed_summary(cfg, rooms=None, *, now=None) -> dict:
    """Сводка «не удалось остановить» по комнатам: сколько карточек и попыток."""
    cards: list = []
    for room in rooms or []:
        if not isinstance(room, dict) or not room.get("id"):
            continue
        try:
            items = stop_failures(cfg, str(room.get("id")), now=now)
        except Exception:                    # noqa: BLE001 - одна комната не валит сводку
            continue
        for item in items:
            item["room"] = str(room.get("id"))
            cards.append(item)
    count = len(cards)
    attempts = sum(int(c.get("attempts") or 0) for c in cards)
    if not count:
        text = "Неудачных остановок нет"
    else:
        text = ("Не удалось остановить: %d %s, попыток: %d — карточки могут работать "
                "на чужой модели" % (count, models_ru(count, "карточка", "карточки", "карточек"),
                                     attempts))
    return {"count": count, "attempts": attempts, "cards": cards[:20], "text": text}


def _park(cfg, room, card, *, room_id, root_id, profile, expected, actual, gmode,
          con=None) -> bool:
    """После 2 перезапусков: остановить, поставить на паузу, спросить человека.

    Остановка и пауза — одно действие (`card_stop`, W23-AT1): карточка ни на миг не остаётся
    в очереди. Дальше карточку ведёт человек (`card_model` / `card_resume`).

    W34-F1 (Д83, P0): результат остановки ПРОВЕРЯЕТСЯ. Раньше исключение глушилось и
    `mark_stopped` писалось всегда — карточка `t_cf08e0ca` из `review` не удерживалась,
    каждую минуту поднималась снова и 288 раз попадала в «parked», а человек видел
    «остановлено». Теперь:
      * удержали (`blocked`/`todo`) — только тогда `mark_stopped` и `parked`;
      * не удержали — НЕ «остановлено», а `stop_failed` (health/«Проверки»/деталь),
        повтор не чаще `STOP_RETRY_S`, новая строка в журнал не чаще `STOP_LOG_S`.

    Возвращает True, только если карточка действительно остановлена и удержана.
    """
    cid = str(card.get("id") or "")
    now_status = _status_now(con, cid)
    if now_status in LOCKED_STATUSES:
        return False
    if now_status and now_status not in PENDING_STATUSES and now_status not in RUNNING_STATUSES:
        return False
    stamp = int(time.time())
    state = read_state(cfg, room_id)
    failed = (state.get("stop_failed") or {}).get(cid) or {}
    if failed and stamp - int(failed.get("at") or 0) < STOP_RETRY_S:
        return False                         # уже пробовали недавно — не долбим каждую секунду
    board = str((room or {}).get("board") or getattr(cfg, "board", "") or "team")
    res: dict = {}
    error = ""
    try:
        # Остановка и пауза — ОДНО действие (W23-AT1): воркер завершается и карточка сразу
        # удерживается, поэтому диспетчер не подхватывает её между `reclaim` и `block`.
        res = _ew().card_stop(cfg, board, cid, reason="модель не совпадает, нужно решение",
                              kind="needs_input") or {}
    except Exception as exc:                 # noqa: BLE001 - пауза не встала: человек увидит
        error = str(exc)[:200]
        res = {}
    status = _status_now(con, cid) or str(res.get("status") or "")
    held = bool(res.get("held")) or status in ("blocked", "todo")
    if not held:
        if status in LOCKED_STATUSES:
            return False                     # карточку уже завершили — это не наша неудача
        attempts = int(failed.get("attempts") or 0) + 1
        logged_at = int(failed.get("logged_at") or 0)
        first = not failed
        entry = _set_stop_failed(cfg, room_id, cid, profile=profile, root_id=root_id,
                                 expected=expected, actual=actual, status=status,
                                 error=error or str(res.get("detail") or ""),
                                 attempts=attempts, logged_at=logged_at, now=stamp)
        if first or stamp - logged_at >= STOP_LOG_S:
            text = entry["text"]
            record(cfg, room_id, "stop_failed", card_id=cid, root_id=root_id, profile=profile,
                   expected=expected, actual=actual, cost_usd=(actual or {}).get("cost_usd"),
                   text=text)
            incident(cfg, room_id, "stop_failed", card_id=cid, profile=profile, root_id=root_id,
                     path="tick", con=con, expected=expected, actual=actual, text=text)
            _set_stop_failed(cfg, room_id, cid, profile=profile, root_id=root_id,
                             expected=expected, actual=actual, status=status,
                             error=error or str(res.get("detail") or ""), attempts=attempts,
                             logged_at=stamp, now=stamp)
            if first:                        # в ветку — один раз, без спама
                _note(cfg, room, root_id or cid,
                      "%s Повторю остановку через %d мин; если не выйдет — увидите в "
                      "«Проверках системы»." % (text, max(1, STOP_RETRY_S // 60)))
        return False
    # Удержали: только теперь это действительно «остановлено».
    _clear_stop_failed(cfg, room_id, cid)
    mark_stopped(cfg, room_id, cid, by="guard", reason="модель не совпадает")
    try:
        _mutate(cfg, room_id, lambda data: data.setdefault("park_once", {}).__setitem__(
            cid, {"at": int(time.time()), "reason": "tick"}))
    except Exception:                        # noqa: BLE001 - память вторична
        pass
    text = ("Карточка %s (%s) идёт на %s вместо ожидаемой %s. Перезапускала %d раза — "
            "остановлена, нужно решение"
            % (cid, profile, short(actual.get("provider"), actual.get("model")),
               short(expected.get("provider"), expected.get("model")), GUARD_MAX_RESTARTS))
    record(cfg, room_id, "stopped", card_id=cid, root_id=root_id, profile=profile,
           expected=expected, actual=actual, cost_usd=actual.get("cost_usd"), text=text)
    incident(cfg, room_id, "parked", card_id=cid, profile=profile, root_id=root_id,
             path="tick", con=con, expected=expected, actual=actual, text=text)
    if gmode != "enforce":
        return True
    _note(cfg, room, root_id or cid,
          "%s Модель не совпадает: ожидалась %s, запущено %s. Автоматически перезапускала %d "
          "раза и остановила — нужен ваш выбор: сменить модель карточки или поправить "
          "настройки агента."
          % (LEAD_QUESTION_MARK, short(expected.get("provider"), expected.get("model")),
             short(actual.get("provider"), actual.get("model")), GUARD_MAX_RESTARTS))
    return True


# ---------------------------------------------------------------- модель до старта (W28-C1)
#
# Дефект 5 (19.11): карточки `auto-decomposer` появлялись БЕЗ `model_override`, диспетчер
# Hermes брал их сразу после завершения родителя, и только через ~15 с `tick` видел, что
# работа идёт на модели профиля, ставил переопределение и убивал воркера. 26 487 входных
# токенов ушли на `glm-5.3-flash`, ~$0,17 — на `claude-sonnet-5-5`. Требование Михаила:
# «выбранная в комнате модель — единственная, на которой карточка может стартовать».
#
# Поэтому у сторожа есть ВТОРОЙ, быстрый цикл (1–2 с, `server/watcher.py`):
#
# * `preflight` — один дешёвый проход: дельта `task_events` (`kind='created'`) плюс проход
#   по ВСЕМ карточкам комнаты в `triage/todo/ready/blocked` — модель ставится ДО старта
#   (у зависимых карточек окно в минуты, пока не завершён родитель);
# * если поставить не удалось, карточка в `ready` **не отдаётся диспетчеру**: штатная
#   пауза (`block`) на время, пока модель не встанет; затем `unblock` — и диспетчер видит
#   её уже с переопределением;
# * если карточку всё-таки взяли на чужой модели — остановить **один раз**, попытку
#   закрыть записью в журнале комнаты (`ended_at`/`end_reason=guard_reclaimed`, исход
#   `guard_reclaimed`). Реальный `state.db` профиля не пишется никогда: приложение его
#   только читает (`mode=ro`);
# * `wrong_model_spend` — счётчик «ушло на не ту модель» по запросу (вызовы, токены,
#   деньги) из `state.db` (копия/профиль, `mode=ro`) — для пакета C2 и для интерфейса;
# * `room_model_table` — готовая короткая строка для контракта руководителя (пакет E).

#: свой цикл «модель до старта» (секунды): быстрее общего сторожа (3 с), чем и закрываем гонку
PREFLIGHT_TICK = 1.0
#: карточки этого статуса ещё не у воркера — здесь ставим модель с запасом.
#: `review` обязателен (W34-F1): после раунда проверки движок возвращает карточку
#: проверяющему и НЕ меняет `model_override` — именно так `t_cf08e0ca` осталась с
#: моделью юриста (`deepseek`) и пять часов стартовала на ней.
#: W44: `blocked` сюда не входит — заблокированная карточка ждёт решения человека,
#: переставлять ей модель бессмысленно (это и давало 500 перестановок на одной карточке).
PREFLIGHT_SCAN_STATUSES = ("triage", "todo", "ready", "queued", "scheduled", "review")
#: сколько карточек комнаты смотрим за один проход (одно чтение доски)
PREFLIGHT_LIMIT = 300
#: сколько карточек обновляем одним вызовом моста
PREFLIGHT_BATCH = 40
#: сколько событий `created` разбираем за проход (дельта)
PREFLIGHT_EVENTS = 500
#: исход и причина закрытия попытки, убитой контролем моделей (журнал комнаты)
ATTEMPT_OUTCOME = "guard_reclaimed"
ATTEMPT_REASON = "guard_reclaimed"
PARK_REASON = "модель не подтверждена — карточка ждёт простановки модели"
#: потолок автоматической паузы сторожа (W29-P1 п.2): дольше карточка на паузе не держится
HOLD_MAX_S = 60
#: как часто пробовать записать мышление карточке, где расходится ТОЛЬКО оно
EFFORT_RETRY_S = 300
#: окно счётчика «вмешательств контроля моделей»
INCIDENT_WINDOW = 7 * 86400
#: сколько вмешательств храним в состоянии комнаты
MAX_INCIDENTS = 500
#: по этим словам узнаём СВОЮ паузу (причину пишем мы сами — см. `_hold_card`)
OUR_PAUSE_MARKERS = ("модель не подтверждена",)


def _want_with(user, room, profile, card_id=None, *, card=None, cfg=None) -> dict:
    """Желаемое переопределение без чтения состояния на каждую карточку.

    `user` — уже прочитанный выбор человека по карточкам (`user_models`), поэтому проход
    по комнате не читает `model_guard.json` по разу на карточку. W44: рутинная ветка
    та же, что у `_want_for` — оба цикла сторожа считают одну желаемую модель.
    """
    room = room if isinstance(room, dict) else {}
    if cfg is not None:
        routine = models.routine_card_model(cfg, room, card, card_id=card_id)
        if routine:
            if routine.get("keep"):
                return {"provider": routine.get("provider") or "",
                        "model": routine.get("model") or "",
                        "reasoning": routine.get("reasoning") or "", "keep": True}
            return {"provider": routine.get("provider") or "",
                    "model": routine.get("model") or "",
                    "reasoning": routine.get("reasoning") or ""}
    chosen = (user or {}).get(str(card_id or "")) or {}
    if chosen.get("model"):
        return {"provider": str(chosen.get("provider") or ""), "model": str(chosen.get("model") or ""),
                "reasoning": ""}
    return override_for_card(room, profile)


def _outdated(card: dict, want: dict) -> bool:
    """Расходится ли карточка с желаемым ПО МОДЕЛИ И ПРОВАЙДЕРУ (W29-P1 п.1).

    Уровень мышления здесь не учитывается сознательно: расхождение только по нему не имеет
    права держать карточку на паузе. Раньше `_outdated` считал и мышление, а `preflight`
    писал только модель — пауза «модель не подтверждена» не снималась никогда (реальная
    карточка `t_b48b4883`). Мышление пишется вместе с моделью, ошибка — предупреждение.
    """
    return needs_update(card, want)


def _effort_differs(card: dict, want: dict) -> bool:
    """Расходится ли только уровень мышления (не повод ни паузы, ни остановки)."""
    if not isinstance(want, dict) or not want.get("model"):
        return False
    return str((card or {}).get("reasoning") or "") != str(want.get("reasoning") or "")


def _chunks(items, size: int):
    size = max(1, int(size))
    for start in range(0, len(items), size):
        yield items[start:start + size]


def _created_since(con, cursor, *, limit: int = PREFLIGHT_EVENTS):
    """Дельта доски: карточки, созданные после `cursor` (`task_events` kind='created').

    Возвращает `(id карточек, новый курсор)`. Курсор двигается всегда — иначе одно и то же
    событие разбиралось бы каждый проход.
    """
    ids: list = []
    last = int(cursor or 0)
    try:
        rows = con.execute("SELECT id, task_id FROM task_events WHERE kind = 'created' "
                           "AND id > ? ORDER BY id LIMIT ?",
                           (int(cursor or 0), max(1, int(limit)))).fetchall()
    except sqlite3.Error:
        return ids, last
    for row in rows:
        last = max(last, int(row["id"] or 0))
        task_id = str(row["task_id"] or "")
        if task_id and task_id not in ids:
            ids.append(task_id)
    return ids, last


def _card_row_of_tenant(con, card_id, tenant: str) -> dict:
    """Карточка ТОЛЬКО своего tenant (чужие карточки сторож не трогает никогда)."""
    try:
        row = con.execute("SELECT id, assignee, status, tenant, model_override, provider_override, "
                          "reasoning_effort FROM tasks WHERE id = ?", (str(card_id),)).fetchone()
    except sqlite3.Error:
        return {}
    if row is None or str(row["tenant"] or "") != str(tenant or ""):
        return {}
    return {"id": str(row["id"]), "assignee": str(row["assignee"] or ""),
            "status": str(row["status"] or ""), "model": str(row["model_override"] or ""),
            "provider": str(row["provider_override"] or ""),
            "reasoning": str(row["reasoning_effort"] or "")}


def _cards_by_ids(con, ids) -> dict:
    """Карточки по id (одно чтение): что реально записано в доске после правки."""
    out: dict = {}
    ids = [str(i) for i in ids if str(i or "").strip()]
    for part in _chunks(ids, 200):
        marks = ",".join("?" * len(part))
        try:
            rows = con.execute("SELECT id, assignee, status, model_override, provider_override, "
                               "reasoning_effort FROM tasks WHERE id IN (%s)" % marks,
                               part).fetchall()
        except sqlite3.Error:
            continue
        for row in rows:
            out[str(row["id"])] = {
                "id": str(row["id"]), "assignee": str(row["assignee"] or ""),
                "status": str(row["status"] or ""),
                "model": str(row["model_override"] or ""),
                "provider": str(row["provider_override"] or ""),
                "reasoning": str(row["reasoning_effort"] or "")}
    return out


def _hold_card(cfg, board: str, card: dict, *, reason: str = PARK_REASON) -> bool:
    """Удержать карточку от диспетчера штатной паузой (`block`), пока модель не встанет.

    Это и есть «не отдавать диспетчеру» (W28-C1 п.5): без переопределения карточка не
    должна быть видна диспетчеру в `ready`. Пауза ставится только на время — после
    успешной простановки модели `preflight` её снимает.
    """
    cid = str((card or {}).get("id") or "")
    if not cid:
        return False
    try:
        _ew().card_block(cfg, board, cid, reason=_one_line(reason)[:200], kind="needs_input")
    except Exception:                        # noqa: BLE001 - пауза вторична: человека не будим
        return False
    return True


def _release_card(cfg, board: str, card: dict) -> bool:
    """Снять удержание: модель уже стоит — карточка снова в очереди. Другие паузы не трогаем."""
    cid = str((card or {}).get("id") or "")
    if not cid:
        return False
    try:
        res = _ew().card_unblock(cfg, board, cid, reason="модель проставлена — продолжаем")
    except Exception:                        # noqa: BLE001 - пауза не снялась: следующий проход
        return False
    return bool(res)


def _blocked_by_us(con, card_id) -> bool:
    """Пауза поставлена нами? (последнее событие `blocked` — с причиной нашего сторожа).

    ВНИМАНИЕ (W29-I1): как решающего признака больше не используется. Причина должна
    совпасть ТОЧНО (``_our_block_since``), иначе сторож мог снять паузу человека.
    """
    return _our_block_since(con, str(card_id or "")) is not None


def _our_block_since(con, card_id) -> int | None:
    """Когда поставлена НАША пауза по доске: точное совпадение причины, иначе None.

    ``PARK_REASON`` — фиксированный текст сторожа. Человек и другие механизмы пишут свои
    причины, поэтому точное сравнение (а не «маркер внутри текста») — граница между
    «наша пауза» и «чужая»: чужую сторож не снимает никогда.
    """
    if con is None or not str(card_id or "").strip():
        return None
    try:
        row = con.execute("SELECT payload, created_at FROM task_events "
                          "WHERE task_id = ? AND kind = 'blocked' ORDER BY id DESC LIMIT 1",
                          (str(card_id),)).fetchone()
    except sqlite3.Error:
        return None
    if row is None:
        return None
    raw = row["payload"]
    try:
        data = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        data = {}
    text = str((data or {}).get("reason") or "") if isinstance(data, dict) else str(raw or "")
    if text.strip() != PARK_REASON:
        return None
    try:
        return int(row["created_at"] or 0) or None
    except (TypeError, ValueError, IndexError):
        return None


def _room_models(room) -> dict:
    """Выбор моделей комнаты в канонической форме (пусто — комната моделей не задавала)."""
    try:
        raw = models.settings_of(room or {})
    except Exception:                                     # noqa: BLE001 - реестр вторичен
        raw = {}
    if not isinstance(raw, dict):
        return {}
    return {str(name): item for name, item in raw.items()
            if isinstance(item, dict) and (item.get("model") or item.get("provider"))}


def _board_blocked(cfg, board: str) -> str:
    """Причина «писать в доску нельзя» (W29-I1) или пустая строка."""
    try:
        try:
            from . import board_guard as guard
        except ImportError:                                   # pragma: no cover
            import board_guard as guard                       # type: ignore
        found = guard.check(cfg, board)
    except Exception:                                         # noqa: BLE001 - защита вторична
        return ""
    return str((found or {}).get("message") or "")



def close_attempt(cfg, room_id, card_id, session_id, *, profile="", model="", provider="",
                  outcome: str = ATTEMPT_OUTCOME, reason: str = ATTEMPT_REASON,
                  cost_usd=None, calls=None, input_tokens=None, output_tokens=None) -> dict:
    """Закрыть попытку, убитую контролем моделей (W28-C1 п.4).

    Реальный `state.db` профиля приложение НЕ пишет (только `mode=ro`) — поэтому
    `ended_at`/`end_reason`/`outcome` живут в состоянии комнаты (`attempts`) и в журнале
    комнаты: интерфейс (C2/E) берёт оттуда строку «Попытка остановлена контролем
    моделей: была не та модель» и счётчик «потрачено на ошибочных запусках».
    """
    stamp = int(time.time())
    item = {"card_id": str(card_id or ""), "session_id": str(session_id or ""),
            "profile": str(profile or ""), "model": str(model or ""), "provider": str(provider or ""),
            "at": stamp, "ended_at": stamp, "end_reason": str(reason or ATTEMPT_REASON),
            "outcome": str(outcome or ATTEMPT_OUTCOME), "cost_usd": None,
            "calls": None, "input_tokens": None, "output_tokens": None}
    for key, value in (("cost_usd", cost_usd), ("calls", calls),
                       ("input_tokens", input_tokens), ("output_tokens", output_tokens)):
        if value in (None, ""):
            continue
        try:
            item[key] = round(float(value), 4) if key == "cost_usd" else int(value)
        except (TypeError, ValueError):
            item[key] = None

    def change(data):
        data["attempts"][str(session_id or card_id or "%s-%d" % (card_id, stamp))] = item

    _mutate(cfg, room_id, change)
    _journal(cfg, room_id,
             "Попытка карточки %s (%s) остановлена контролем моделей: была модель %s, "
             "сессия %s закрыта (ended_at %d, end_reason=%s, outcome=%s)"
             % (str(card_id or "—"), str(profile or "—"), str(model or "неизвестно"),
                str(session_id or "—"), stamp, item["end_reason"], item["outcome"]),
             kind="guard_reclaimed")
    return item


def _claimed_wrong(cfg, con, room, room_id, board: str, card: dict, want: dict,
                   out: dict, *, prior: int = 0) -> bool:
    """Карточка уже взята на чужой модели: остановить и закрыть попытку.

    W34-F1: остановка разрешена на КАЖДУЮ новую попытку (не «один раз за жизнь»):
    раньше запись `reclaimed` навсегда закрывала карточку, и после первого снятия
    `t_cf08e0ca` ещё 953 раза стартовала на `deepseek` — сторож её больше не трогал.
    Ограничение — `RECLAIM_MAX` попыток на карточку в окне; каждая новая попытка
    (новый run) снова проверяется.
    """
    cid = str((card or {}).get("id") or "")
    profile = str((card or {}).get("assignee") or "")
    if not cid or not want.get("model"):
        return False
    if prior >= RECLAIM_MAX:
        return False
    got = _actual_of(cfg, con, card)
    if not got.get("model"):
        return False                         # воркер ещё не записал сессию: мерить нечего
    if same_model(want, got) or same_name(want, got):
        return False
    try:
        res = _ew().card_restart_on_model(cfg, board, cid, model=want.get("model"),
                                          provider=str(want.get("provider") or ""),
                                          reason="контроль моделей: карточка взята на чужой модели")
    except Exception as exc:                 # noqa: BLE001 - одна карточка не рушит проход
        out["errors"].append("остановка %s: %s" % (cid, str(exc)[:120]))
        return False
    if not res.get("ok"):
        out["errors"].append("не удалось остановить %s" % cid)
        status = _status_now(con, cid)
        _set_stop_failed(cfg, room_id, cid, profile=profile,
                         root_id=str((card or {}).get("root_id") or ""),
                         expected=want, actual=got, status=status,
                         error=str(res.get("detail") or "движок не удержал карточку"),
                         attempts=prior + 1)
        if not prior:
            text = _stop_failed_text(cid, profile, want, got, status,
                                     str(res.get("detail") or ""), prior + 1)
            record(cfg, room_id, "stop_failed", card_id=cid,
                   root_id=str((card or {}).get("root_id") or ""), profile=profile,
                   expected=want, actual=got, text=text)
            incident(cfg, room_id, "stop_failed", card_id=cid, profile=profile,
                     root_id=str((card or {}).get("root_id") or ""), path="preflight",
                     con=con, expected=want, actual=got, text=text)
            _note(cfg, room, cid, text)
        return False
    out["reclaimed"].append(cid)
    actual_label = short(got.get("provider"), got.get("model"))
    expected_label = short(want.get("provider"), want.get("model"))
    close_attempt(cfg, room_id, cid, got.get("session_id"), profile=profile,
                  model=str(got.get("model") or ""), provider=str(got.get("provider") or ""),
                  cost_usd=got.get("cost_usd"))
    record(cfg, room_id, "stopped", card_id=cid, root_id=str((card or {}).get("root_id") or ""),
           profile=profile, expected=want, actual=got, cost_usd=got.get("cost_usd"),
           text="Карточку взяли на %s вместо %s — остановлено, попытка закрыта "
                "(guard_reclaimed)" % (actual_label or "модель профиля", expected_label))
    incident(cfg, room_id, "reclaimed", card_id=cid, profile=profile,
             root_id=str((card or {}).get("root_id") or ""), path="preflight", con=con,
             expected=want, actual=got,
             text="Карточку взяли на %s вместо %s — остановлено"
                  % (actual_label or "модель профиля", expected_label))
    _note(cfg, room, cid, "Попытка остановлена контролем моделей: работа пошла на %s вместо %s. "
                          "Дальше карточка пойдёт на выбранной в комнате модели."
          % (actual_label or "модели профиля", expected_label))
    return True


def preflight(cfg, room, *, now=None, limit: int = PREFLIGHT_LIMIT) -> dict:
    """Один быстрый проход «модель до старта» (W28-C1 п.1, 4, 5).

    Никаких запусков моделей и агентов: одно чтение доски (`mode=ro`), дельта
    `task_events`, при необходимости — запись модели штатным мостом и пауза/снятие паузы
    штатными глаголами `block`/`unblock`. Возвращает счётчики для `/api/health`.

    Порядок (важен): сначала модель, потом «отдать диспетчеру»; если модель поставить не
    удалось — карточку в `ready` удерживаем паузой, чтобы не тратить токены на модель
    профиля; взятую на чужой модели останавливаем ОДИН раз.
    """
    room = room if isinstance(room, dict) else {}
    room_id = str(room.get("id") or "")
    out = {"room": room_id, "at": int(now or time.time()), "checked": 0, "delta": 0,
           "pinned": [], "reclaimed": [], "held": [], "released": [], "stop_failed": [],
           "errors": [], "warnings": [], "skipped_reason": "",
           "not_applied": [], "skipped_stalled": 0}
    if not room_id or room.get("archived"):
        out["skipped_reason"] = "no_room"
        return out
    if getattr(cfg, "mock", False) or getattr(cfg, "demo", False):
        out["skipped_reason"] = "demo"
        return out
    tenant = str(room.get("tenant") or (TENANT_PREFIX + room_id))
    if not tenant.startswith(TENANT_PREFIX):
        out["skipped_reason"] = "not_room_tenant"
        return out
    if mode_of(room) != "enforce":
        out["skipped_reason"] = "warn_mode"
        return out
    board = str(room.get("board") or getattr(cfg, "board", "") or "team")
    stopped_by_board = _board_blocked(cfg, board)
    if stopped_by_board:
        # W29-I1: в песочнице с реальной доской сторож не пишет НИЧЕГО (ни пинов, ни пауз).
        out["skipped_reason"] = "sandbox_real_board"
        out["errors"].append(stopped_by_board)
        return out
    if not _room_models(room):
        # Реестр комнаты пуст (рассинхрон/свежая копия): не снимаем пины с доски — именно
        # это 21.11 снесло пины и паузы у восьми боевых карточек.
        out["skipped_reason"] = "no_agent_models"
        return out
    con = _connect(cfg, board)
    if con is None:
        out["skipped_reason"] = "no_board"
        return out
    stamp = out["at"]
    state = read_state(cfg, room_id)
    changes = {"pins": {}, "holds": {}, "drop": [], "reclaimed": {}, "cursor": None,
               "effort": {}}
    try:
        new_ids, cursor = _created_since(con, int(state.get("pin_cursor") or 0))
        out["delta"] = len(new_ids)
        cards: dict = {}
        try:
            cards = models.tenant_cards(cfg, board, tenant, limit=max(1, int(limit)))
        except Exception as exc:             # noqa: BLE001 - чтение доски вторично
            out["errors"].append("карточки: %s" % str(exc)[:120])
        for cid in new_ids:                  # новые карточки — даже вне окна tenant_cards
            if cid in cards:
                continue
            row = _card_row_of_tenant(con, cid, tenant)
            if not row:
                continue
            cards[cid] = {"id": cid, "assignee": str(row.get("assignee") or ""),
                          "status": str(row.get("status") or ""),
                          "model": str(row.get("model_override") or ""),
                          "provider": str(row.get("provider_override") or ""),
                          "reasoning": str(row.get("reasoning_effort") or "")}
        user = user_models(cfg, room_id)
        wants: dict = {}
        groups: dict = {}
        effort_only: dict = {}
        new_stalled: list = []

        def _switched(cid, card=None):
            """W44: учесть перестановку и взвести стоп-кран, если их больше 3 за 10 минут."""
            card = card if isinstance(card, dict) else {}
            sw = _record_switch(cfg, room_id, cid, profile=str(card.get("assignee") or ""),
                                root_id=_root_of(con, cid), title=str(card.get("title") or ""),
                                now=stamp)
            if sw.get("new"):
                new_stalled.append(str(cid))

        for cid, card in cards.items():
            status = str(card.get("status") or "")
            profile = str(card.get("assignee") or "")
            if not profile or status in LOCKED_STATUSES:
                continue
            own_hold = False
            if status in SKIP_STATUSES:
                # blocked/done/archived не переставляем (W44). Исключение — наша
                # собственная временная пауза «модель не подтверждена»: её надо
                # довести до модели и снять, иначе карточка застрянет без модели.
                if status != "blocked":
                    continue
                own_hold = (str(((state.get("holds") or {}).get(cid) or {}).get("reason")
                                or "") == PARK_REASON
                            or _our_block_since(con, cid) is not None)
                if not own_hold:
                    continue
            if _is_stalled(state, cid, stamp):
                out["skipped_stalled"] += 1
                continue
            want = _want_with(user, room, profile, cid, card=card, cfg=cfg)
            wants[cid] = want
            pinned = bool(card.get("model") or card.get("provider"))
            if not want.get("model") and not pinned:
                # W34-F1: модель не определена ни комнатой, ни карточкой. Не молчим:
                # пишем человеку в ветку/журнал (раз в сутки) и называем в health.
                try:
                    exp = expected_model(cfg, room, profile, card_id=cid)
                except Exception:            # noqa: BLE001 - конфиг не читается
                    exp = {}
                if not exp.get("model"):
                    out["warnings"].append("%s: модель не определена — запуск без модели" % cid)
                    _unknown_once(cfg, room_id, cid, profile=profile, expected=exp,
                                  text=("Карточка %s (%s) не запускается: модель не определена "
                                        "ни в комнате, ни в профиле. Выберите модель в комнате."
                                        % (cid, profile)))
                continue                 # комната не выбирала и пина нет — нечего делать
            # Пустой реестр комнаты целиком (рассинхрон/свежая копия) отсечён выше
            # (`no_agent_models`): именно он 21.11 снёс пины. Остаток — устаревший пин
            # участника, которому комната модель не выбрала, снимается как и раньше.
            if status not in PREFLIGHT_SCAN_STATUSES and not own_hold:
                continue
            out["checked"] += 1
            if not _outdated(card, want):
                # W29-P1 п.1: расходится только мышление — это НЕ пауза и не удержание.
                # Пробуем записать его (не чаще EFFORT_RETRY_S), ошибка — предупреждение.
                if _effort_differs(card, want):
                    effort_only.setdefault(str(want.get("reasoning") or ""), []).append(card)
                continue
            key = (str(want.get("provider") or ""), str(want.get("model") or ""),
                   str(want.get("reasoning") or ""))
            groups.setdefault(key, []).append(card)
        for key, group in groups.items():
            want = {"provider": key[0], "model": key[1], "reasoning": key[2]}
            for chunk in _chunks(group, PREFLIGHT_BATCH):
                try:
                    done, failed = models.push_model(cfg, board, chunk, want)
                except Exception as exc:     # noqa: BLE001 - мост может отказать
                    out["errors"].append("мост: %s" % str(exc)[:120])
                    done, failed = [], [{"id": c["id"], "reason": "мост недоступен"} for c in chunk]
                for cid in done:
                    before = cards.get(cid) or {}
                    if not _card_changed(before, want):
                        # значение уже такое же — событие не пишем (идемпотентность, W44)
                        continue
                    out["pinned"].append(cid)
                    changes["pins"][cid] = {"model": want["model"], "provider": want["provider"],
                                            "reasoning": want["reasoning"], "at": stamp,
                                            "source": "preflight"}
                    incident(cfg, room_id, "pinned", card_id=cid,
                             profile=str(before.get("assignee") or ""),
                             path="preflight", con=con, expected=want,
                             actual={"provider": before.get("provider"),
                                      "model": before.get("model")},
                             text="Модель проставлена до старта")
                    _switched(cid, before)
                for item in failed or []:
                    cid = str(item.get("id") or "")
                    # Мост мог записать модель и отказать только на мышлении: пауза не нужна —
                    # сверяем по доске, расхождение по мышлению остаётся предупреждением.
                    fresh = _cards_by_ids(con, [cid]).get(cid) if cid else {}
                    if cid and fresh and not _outdated(fresh, want):
                        out["pinned"].append(cid)
                        changes["pins"][cid] = {"model": want["model"],
                                                "provider": want["provider"],
                                                "reasoning": str(fresh.get("reasoning") or ""),
                                                "at": stamp, "source": "preflight"}
                        out["warnings"].append(
                            "%s: модель записана, мышление — нет (%s)"
                            % (cid, str(item.get("reason") or "")[:120]))
                        _switched(cid, cards.get(cid) or {})
                        continue
                    out["errors"].append("не удалось: %s" % str(item.get("reason") or "")[:100])
        # Мышление — отдельно и без паузы: ошибка здесь ничего не блокирует (W29-P1 п.1).
        if effort_only:
            tried = state.get("effort") or {}
            for effort, group in effort_only.items():
                due = [c for c in group
                       if stamp - int(((tried.get(c["id"]) or {}) or {}).get("at") or 0)
                       >= EFFORT_RETRY_S and not _is_stalled(state, c["id"], stamp)]
                if not due:
                    continue
                for card in due:
                    changes["effort"][str(card["id"])] = {"at": stamp}
                for chunk in _chunks(due, PREFLIGHT_BATCH):
                    try:
                        done, failed = models.push_effort(cfg, board,
                                                          [c["id"] for c in chunk], effort)
                    except Exception as exc:  # noqa: BLE001 - мышление вторично
                        out["warnings"].append("мышление: %s" % str(exc)[:120])
                        continue
                    for cid in done or []:
                        _switched(str(cid), cards.get(str(cid)) or {})
                    for item in failed or []:
                        out["warnings"].append(
                            "мышление %s: %s" % (str(item.get("id") or ""),
                                                 str(item.get("reason") or "")[:100]))
        for cid in new_stalled:
            out["not_applied"].append(cid)
            card = cards.get(cid) or {}
            _announce_stalled(cfg, room, cid, root_id=_root_of(con, cid),
                              profile=str(card.get("assignee") or ""),
                              title=str(card.get("title") or ""), now=stamp)
        # Проверка по доске (мост мог ответить «ок», а запись не встать) и удержание:
        # карточка в `ready` без верной модели диспетчеру не отдаётся (п.5).
        written = {str(cid) for cid in out["pinned"]}
        watch = list(out["pinned"]) + [c["id"] for group in groups.values() for c in group
                                       if str(c.get("id")) not in written]
        if watch:
            fresh = _cards_by_ids(con, watch)
            for cid in watch:
                card = fresh.get(cid) or {}
                if not card or str(card.get("status")) != "ready":
                    continue
                if not _outdated(card, wants.get(cid) or {}):
                    continue
                # W29-I1: карточку НАШЕЙ причиной держим ОДИН раз за жизнь. Второй
                # «блок ↔ снять» — это цикл, на котором размыкатель петель Hermes
                # (`block_loop_detected`) уводит карточку в triage, и её подхватывает
                # чужой specifier (так и вышло 21.11). Второй попытки не делаем.
                parked_before = (cid in (state.get("park_once") or {})
                                 or _our_block_since(con, cid) is not None)
                if parked_before:
                    out["warnings"].append(
                        "%s: карточка уже стояла на паузе контроля моделей — второй раз не "
                        "блокирую (иначе цикл «блок ↔ снять» и размыкатель петель Hermes)"
                        % cid)
                    continue
                if _hold_card(cfg, board, card):
                    out["held"].append(cid)
                    changes["holds"][cid] = {"at": stamp, "reason": PARK_REASON}
                    changes.setdefault("park_once", {})[cid] = {"at": stamp,
                                                                "reason": PARK_REASON}
                    changes["pins"].pop(cid, None)
                    incident(cfg, room_id, "held", card_id=cid,
                             profile=str(card.get("assignee") or ""), path="preflight",
                             con=con, expected=wants.get(cid) or {},
                             actual={"provider": card.get("provider"), "model": card.get("model")},
                             text="Карточка удержана: модель не встала, диспетчеру не отдаём")
                    # W34-A1 п.3: причина видна человеку в ветке задачи, а не только в
                    # состоянии доски: карточка НЕ запускается, пока модель не встанет.
                    _note(cfg, room, cid,
                          "Карточка не запущена: не удалось записать модель комнаты (%s). "
                          "Диспетчеру не отдаю, пока модель не встанет; причина паузы — «%s»."
                          % (short((wants.get(cid) or {}).get("provider"),
                                   (wants.get(cid) or {}).get("model")) or "не задана",
                             PARK_REASON))
        # Паузы снимаются ТОЛЬКО свои (W29-I1): карточка в НАШИХ `holds` с точной причиной
        # `PARK_REASON` — или пауза, у которой последнее событие `blocked` несёт ТУ ЖЕ причину
        # дословно (пауза до W29). Пауза человека и других механизмов не трогается никогда.
        ours = {str(cid): item for cid, item in (state.get("holds") or {}).items()}
        for cid, card in cards.items():
            if str(card.get("status") or "") != "blocked":
                continue
            hold = ours.get(cid)
            if hold is not None:
                if str((hold or {}).get("reason") or "") != PARK_REASON:
                    continue                 # наша запись, но причина другая — не трогаем
            else:
                since = _our_block_since(con, cid)
                if not since:
                    continue                 # пауза человека/другого механизма — не наше дело
                hold = {"at": since, "reason": PARK_REASON}
            fresh = _cards_by_ids(con, [cid]).get(cid) or card
            if str(fresh.get("status") or "") != "blocked":
                continue
            want = wants.get(cid) or _want_for(cfg, room, str(fresh.get("assignee") or ""),
                                               cid, card=fresh)
            ok = not _outdated(fresh, want)
            age = (stamp - int((hold or {}).get("at") or 0)) if hold else 0
            if not ok and (not hold or age < HOLD_MAX_S):
                continue                     # модель ещё не встала — следующий проход попробует
            if _release_card(cfg, board, fresh):
                out["released"].append(cid)
                changes["drop"].append(cid)
                incident(cfg, room_id, "released" if ok else "released_by_ceiling",
                         card_id=cid, profile=str(fresh.get("assignee") or ""),
                         path="preflight", con=con, expected=want,
                         actual={"provider": fresh.get("provider"),
                                 "model": fresh.get("model")},
                         text=("Пауза снята сама: модель верна" if ok else
                               "Пауза снята по потолку %d с: модель так и не встала"
                               % HOLD_MAX_S))
        # Взятые на чужой модели — остановить (каждую новую попытку, W34-F1).
        reclaimed_state = state.get("reclaimed") or {}
        failed_state = state.get("stop_failed") or {}
        for cid, card in cards.items():
            if str(card.get("status") or "") not in ("running", "review"):
                continue
            fail = failed_state.get(cid) or {}
            if fail and int(stamp) - int(fail.get("at") or 0) < STOP_RETRY_S:
                continue                     # недавно не удалось — не долбим каждую секунду
            entry = reclaimed_state.get(cid) or {}
            prior = int((entry or {}).get("count") or 0)
            if prior >= RECLAIM_MAX:
                continue
            want = wants.get(cid) or _want_for(cfg, room, str(card.get("assignee") or ""),
                                               cid, card=card)
            done = _claimed_wrong(cfg, con, room, room_id, board, card, want, out, prior=prior)
            if done:
                changes["reclaimed"][cid] = {"at": stamp, "count": prior + 1}
            elif cid in (read_state(cfg, room_id).get("stop_failed") or {}):
                out["stop_failed"].append(cid)
        changes["cursor"] = cursor
        if out["pinned"]:
            record(cfg, room_id, "pinned", card_id=", ".join(out["pinned"][:5]),
                   text="Модель проставлена до старта: %d %s"
                        % (len(out["pinned"]), models_ru(len(out["pinned"]), "карточка",
                                                         "карточки", "карточек")),
                   keep_journal=True)
    finally:
        con.close()
        _apply_changes(cfg, room_id, changes)
    return out


def _apply_changes(cfg, room_id, changes) -> None:
    """Записать итог прохода одним обновлением состояния (курсор, пины, удержания)."""
    if not isinstance(changes, dict):
        return

    def change(data):
        for cid, item in (changes.get("pins") or {}).items():
            data["pins"][str(cid)] = item
        for cid, item in (changes.get("holds") or {}).items():
            data["holds"][str(cid)] = item
        for cid in changes.get("drop") or []:
            data["holds"].pop(str(cid), None)
            data["pins"].pop(str(cid), None)
        for cid, item in (changes.get("reclaimed") or {}).items():
            data["reclaimed"][str(cid)] = item
        for cid, item in (changes.get("effort") or {}).items():
            data["effort"][str(cid)] = item
        for cid, item in (changes.get("park_once") or {}).items():
            data["park_once"][str(cid)] = item
        if changes.get("cursor") is not None:
            try:
                data["pin_cursor"] = int(changes["cursor"])
            except (TypeError, ValueError):
                pass

    _mutate(cfg, room_id, change)


# ---------------------------------------------------------------- счётчик «ушло не туда»

_SPEND_CACHE: dict = {}


def _session_spend(cfg, profile, session_id) -> dict:
    """Вызовы, токены и деньги сессии воркера из `state.db` профиля (`mode=ro`).

    Читаются только существующие колонки: набор полей у версий Hermes разный.
    """
    sid = str(session_id or "").strip()
    if not sid:
        return {}
    path = models.state_path(cfg, profile)
    key = (str(path), sid)
    now = time.time()
    hit = _SPEND_CACHE.get(key)
    if hit and now - float(hit[0] or 0) < 120:
        return dict(hit[1])
    out: dict = {}
    try:
        if Path(path).exists():
            con = sqlite3.connect("file:%s?mode=ro" % Path(path).as_posix(), uri=True, timeout=5)
            try:
                con.row_factory = sqlite3.Row
                cols = _columns(con, "sessions")
                wanted = [c for c in ("model", "billing_provider", "estimated_cost_usd", "api_call_count",
                                      "input_tokens", "output_tokens", "cache_read_tokens",
                                      "cache_write_tokens") if c in cols]
                if wanted:
                    row = con.execute("SELECT %s FROM sessions WHERE id = ?"
                                      % ", ".join(wanted), (sid,)).fetchone()
                    if row is not None:
                        data = dict(row)
                        out = {"model": str(data.get("model") or "").strip(),
                               "provider": str(data.get("billing_provider") or "").strip(),
                               "cost_usd": None, "calls": 0, "input_tokens": 0,
                               "output_tokens": 0, "cache_read_tokens": 0,
                               "cache_write_tokens": 0}
                        for name in ("calls", "input_tokens", "output_tokens",
                                     "cache_read_tokens", "cache_write_tokens"):
                            column = {"calls": "api_call_count"}.get(name, name)
                            try:
                                out[name] = int(data.get(column) or 0)
                            except (TypeError, ValueError):
                                out[name] = 0
                        if data.get("estimated_cost_usd") not in (None, ""):
                            try:
                                out["cost_usd"] = round(float(data["estimated_cost_usd"]), 4)
                            except (TypeError, ValueError):
                                out["cost_usd"] = None
            finally:
                con.close()
    except Exception:                        # noqa: BLE001 - нет файла/схемы: пусто
        out = {}
    if len(_SPEND_CACHE) > 800:
        _SPEND_CACHE.clear()
    _SPEND_CACHE[key] = (now, dict(out))
    return out


def wrong_model_spend(cfg, room, root_id=None) -> dict:
    """«Ушло на не ту модель» по задаче/комнате — ТОЛЬКО через `thread_usage` (K1).

    Раньше считался здесь своим сравнением по буквам; в волне 34 один расчёт на все
    экраны — `server/thread_usage.py`. Главное число — карточки с вердиктом ≠
    `label_only` (K1: `wrong` + `restart_waste`, настоящие перезапуски не скрываются);
    `wrong` — отдельно реально чужая модель, `verdicts` — раскладка по сессиям.
    """
    room = room if isinstance(room, dict) else {}
    room_id = str(room.get("id") or "")
    out = {"room": room_id, "root_id": str(root_id or ""), "cards": [], "items": [],
           "count": 0, "checked": 0, "calls": 0, "tokens": 0, "input_tokens": 0,
           "output_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0,
           "cost_usd": 0.0, "verdicts": {"wrong": 0, "label_only": 0, "restart_waste": 0},
           "wrong": 0, "restarts": 0, "label_only": 0, "wrong_calls": 0,
           "text": ""}
    if not room_id or getattr(cfg, "mock", False) or getattr(cfg, "demo", False):
        out["text"] = wrong_spend_text(out)
        return out
    try:
        from . import thread_usage as thread
    except ImportError:                      # pragma: no cover - плоский импорт
        import thread_usage as thread        # type: ignore
    ids = None
    if str(root_id or "").strip():
        ids = [str(root_id)]
        try:
            from .engine_write_guard import tree_ids
            ids = [str(i) for i in tree_ids(cfg, str(room.get("board") or ""), str(root_id))]
        except Exception:                    # noqa: BLE001 - дерева нет: только корень
            ids = [str(root_id)]
    try:
        data = thread.summarize(cfg, room, ids or thread.all_cards(cfg, room), fresh=True)
    except Exception:                        # noqa: BLE001 - счётчик не валит страницу
        out["text"] = wrong_spend_text(out)
        return out
    wrong = data.get("wrong_model") or {}
    items = list(wrong.get("items") or [])
    for item in items:
        out["verdicts"][str(item.get("verdict") or "wrong")] = \
            int(out["verdicts"].get(str(item.get("verdict") or "wrong")) or 0) + 1
    # K1: главное число — карточки с вердиктом ≠ label_only (перезапуски видны),
    # `wrong` — отдельно реально чужая модель.
    counted = [i for i in items if i.get("verdict") != "label_only"]
    only = [i for i in counted if i.get("verdict") == "wrong"]
    out["items"] = items
    out["cards"] = counted
    out["count"] = int(wrong.get("count") or 0)
    out["tokens"] = int(wrong.get("tokens") or 0)
    out["cost_usd"] = round(float(wrong.get("cost_usd") or 0), 2)
    out["wrong"] = int(wrong.get("wrong") if wrong.get("wrong") is not None
                       else len({i.get("card_id") for i in only}))
    out["restarts"] = int(wrong.get("restarts") or 0)
    out["label_only"] = int(wrong.get("label_only") or 0)
    for name in ("calls", "input_tokens", "output_tokens", "cache_read_tokens",
                 "cache_write_tokens"):
        out[name] = sum(int(i.get(name) or 0) for i in counted)
    out["wrong_calls"] = sum(int(i.get("calls") or 0) for i in only)
    out["checked"] = int((data.get("usage") or {}).get("by_card") and
                         len((data.get("usage") or {}).get("by_card") or []) or 0)
    out["text"] = wrong_spend_text(out)      # старая подпись функции сохранена
    return out


def wrong_spend_text(data) -> str:
    """Готовая строка «потрачено на ошибочных запусках» (для интерфейса и отчёта)."""
    data = data if isinstance(data, dict) else {}
    cards = int(data.get("count") or 0) or len(data.get("cards") or [])
    if not cards:
        return "Ошибочных запусков не было"
    tokens = int(data.get("input_tokens") or 0) + int(data.get("output_tokens") or 0)
    parts = ["%d %s" % (cards, models_ru(cards, "карточка", "карточки", "карточек")),
             "%d %s" % (int(data.get("calls") or 0),
                        models_ru(int(data.get("calls") or 0), "вызов", "вызова", "вызовов")),
             "%s %s" % ("{:,.0f}".format(tokens).replace(",", " "),
                        models_ru(tokens, "токен", "токена", "токенов"))]
    restarts = int(data.get("restarts") or 0)
    if restarts:
        parts.append("повторных запусков: %d" % restarts)
    text = "Потрачено на ошибочных запусках: " + ", ".join(parts)
    if float(data.get("cost_usd") or 0) > 0:
        text += ", ≈ $%.2f" % float(data.get("cost_usd") or 0)
    return text


def room_model_table(room) -> str:
    """Готовая короткая строка для контракта руководителя (W28-C1 п.3, пакет E).

    Значения — выбор комнаты (`agent_models`), а не модель профиля: именно их надо
    передавать в `hermes kanban create --model/--provider`. Пусто — в комнате ничего не
    выбрано, флаги не нужны.
    """
    room = room if isinstance(room, dict) else {}
    try:
        settings = models.settings_of(room)
        people = models.participants(room)
    except Exception:                        # noqa: BLE001 - реестр не прочитан: строки нет
        return ""
    parts: list = []
    for profile, _role in people:
        item = settings.get(str(profile)) or {}
        if not (item.get("provider") and item.get("model")):
            continue
        parts.append("%s — %s" % (profile, short(item["provider"], item["model"],
                                                  item.get("reasoning") or "")))
    if not parts:
        return ""
    return ("МОДЕЛИ КОМНАТЫ (в каждую подзадачу): %s. Флаги при создании карточки: "
            "--model=<модель> --provider=<провайдер>." % "; ".join(parts))


# ---------------------------------------------------------------- model-check

def _title_of(room, profile) -> str:
    """«Имя — роль» участника (подписи комнаты, как на экране «Команда»)."""
    name = str(profile or "")
    label = ""
    for member in (room or {}).get("members") or []:
        if isinstance(member, dict) and str(member.get("profile") or "") == name:
            label = str(member.get("label") or "")
            break
    if not label:
        roles = (room or {}).get("role_labels") or {}
        label = str(roles.get(name) or "")
    role = models.ROLE_RU.get(models.role_ru(room, name), "")
    if label and role:
        return "%s — %s" % (label, role)
    return label or role or name


def model_check(cfg, room) -> dict:
    """`GET /api/rooms/{id}/model-check` — «куда собирается уйти запрос» (W23.4)."""
    room = room if isinstance(room, dict) else {}
    room_id = str(room.get("id") or "")
    out = {"room": room_id, "at": int(time.time()), "members": [], "guard": {},
           "warnings": []}
    board = str(room.get("board") or getattr(cfg, "board", "") or "team")
    cards = {}
    try:
        cards = models.card_map(cfg, room)
    except Exception as exc:                 # noqa: BLE001 - доска вторична
        out["warnings"].append("Карточки не прочитаны: %s" % str(exc)[:120])
    con = _connect(cfg, board)
    try:
        for profile, _role in models.participants(room):
            expected = expected_model(cfg, room, profile)
            if expected.get("source") == "none":
                out["warnings"].append("У «%s» модель не задана — сверить не с чем" % profile)
            card_model = None
            last_run = None
            problem = None
            ok = True
            known = bool(expected.get("model"))
            mine = [c for c in cards.values() if str(c.get("assignee") or "") == profile]
            pinned = [c for c in mine if str(c.get("model") or "")]
            if pinned:
                card_model = {"provider": str(pinned[0].get("provider") or ""),
                              "model": str(pinned[0].get("model") or "")}
                if known and needs_update(pinned[0], {
                        "provider": expected["provider"], "model": expected["model"]}):
                    ok = False
                    problem = ("%s: карточка пойдёт на %s, а ожидается %s"
                               % (profile, short(card_model["provider"], card_model["model"]),
                                  short(expected["provider"], expected["model"])))
            if con is not None:
                for card in sorted(mine, key=lambda c: int(c.get("created_at") or 0), reverse=True):
                    got = _actual_of(cfg, con, card)
                    if got.get("model"):
                        last_run = {"provider": got.get("provider") or "",
                                    "model": got.get("model") or "",
                                    "at": int(got.get("started_at") or 0),
                                    "cost_usd": got.get("cost_usd"),
                                    "card_id": str(card.get("id") or "")}
                        break
                if last_run and known and not same_model(expected, last_run):
                    ok = False
                    problem = ("%s: ожидалась %s (%s), запущено %s (%s)"
                               % (profile, expected["model"], expected.get("provider") or "—",
                                  last_run["model"], last_run["provider"] or "—"))
            if not known:
                # модель участника определить нельзя: не «всё хорошо» и не «плохо»,
                # а «контроль не вмешивается» — интерфейс рисует нейтральный статус
                ok = None if not card_model else ok
                problem = problem or ("%s: модель участника не задана — контроль не вмешивается"
                                      % profile)
            out["members"].append({"profile": profile, "title": _title_of(room, profile),
                                   "expected": expected, "card_model": card_model,
                                   "last_run": last_run,
                                   "ok": None if ok is None else bool(ok), "problem": problem})
        guard = counters(cfg, room_id)
        gmode = mode_of(room)
        open_now = sum(1 for c in cards.values()
                       if str(c.get("assignee") or "") and str(c.get("status") or "") in PENDING_STATUSES
                       and needs_update(c, _want_for(cfg, room, str(c.get("assignee") or ""),
                                                     str(c.get("id") or ""))))
        guard.update({"mode": gmode, "open": open_now,
                      "text": counters_text(guard, gmode)})
        out["guard"] = guard
    finally:
        if con is not None:
            con.close()
    if not cards and room_id:
        out["warnings"].append("Карточки комнаты не прочитаны — проверьте доску канбана")
    return out


def stopped_nodes(detail, room, cfg) -> int:
    """Проставить `stopped` в узлы дерева, остановленные человеком (W23-ST).

    MG2 рисует по этому полю строку «Остановлено вами в 10:41 · модель: …» и кнопку
    «Продолжить»; в дереве статус карточки — `blocked`, а кто и когда её остановил,
    видно только в реестре сторожа (`data/state/<room>/model_guard.json: stopped`).
    Возвращает число размеченных узлов. Сбой реестра не портит страницу запроса.
    """
    if not isinstance(detail, dict):
        return 0
    room_id = str((room if isinstance(room, dict) else {}).get("id") or detail.get("room") or "")
    if not room_id:
        return 0
    try:
        paused = stopped_by_user(cfg, room_id)
    except Exception:                        # noqa: BLE001 - разметка вторична
        return 0
    if not paused:
        return 0
    marked = 0
    for node in detail.get("tree") or []:
        if not isinstance(node, dict):
            continue
        item = paused.get(str(node.get("id") or ""))
        if not isinstance(item, dict):
            continue
        node["stopped"] = {"by": "user", "at": int(item.get("at") or 0),
                           "model": str(item.get("model") or ""),
                           "provider": str(item.get("provider") or ""),
                           "cost_usd": item.get("cost_usd")}
        marked += 1
    return marked


def attach(detail, room, cfg) -> None:
    """Поле `model_guard[]` в деталях запроса (W23.5) — готовые русские тексты."""
    if not isinstance(detail, dict):
        return
    room = room if isinstance(room, dict) else {}
    room_id = str(room.get("id") or detail.get("room") or "")
    if not room_id:
        return
    try:
        items = events(cfg, room_id, detail.get("id"), limit=50)
    except Exception:                        # noqa: BLE001 - лента вторична
        items = []
    detail["model_guard"] = items
    stopped_nodes(detail, room, cfg)         # W23-ST: `stopped` у карточки в дереве
    # W34-F1: «не удалось остановить» — отдельное поле, НЕ `stopped`. Человек видит
    # в детали, что карточка не остановлена и может работать на чужой модели.
    try:
        failed = stop_failures(cfg, room_id)
    except Exception:                        # noqa: BLE001 - деталь важнее
        failed = []
    if failed:
        by_id = {str(item.get("card_id") or ""): item for item in failed}
        detail["model_guard_stop_failed"] = failed
        for node in detail.get("tree") or []:
            if not isinstance(node, dict):
                continue
            item = by_id.get(str(node.get("id") or ""))
            if item:
                node["model_guard_stop_failed"] = {
                    "at": int(item.get("at") or 0), "attempts": int(item.get("attempts") or 0),
                    "status": str(item.get("status") or ""), "text": str(item.get("text") or "")}


def diag_item(cfg, room=None, *, rooms=None) -> dict:
    """Пункт «Контроль моделей» для «Проверки системы» (W23.6)."""
    targets = [room] if isinstance(room, dict) else list(rooms or [])
    problems: list = []
    fixed = stopped = 0
    interventions = 0
    mode = DEFAULT_MODE
    checked_cards = 0
    for item in targets:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        mode = mode_of(item)
        data = counters(cfg, item.get("id"))
        fixed += int(data.get("fixed_24h") or 0)
        stopped += int(data.get("stopped_24h") or 0)
        interventions += int(data.get("incidents_7d") or 0)
        try:
            check = model_check(cfg, item)
        except Exception as exc:             # noqa: BLE001 - проверка не должна падать
            problems.append("проверка не удалась: %s" % str(exc)[:120])
            continue
        checked_cards += len(check.get("members") or [])
        problems += [str(m.get("problem")) for m in check.get("members") or []
                     if m.get("problem")]
    if not targets:
        return _item("off", "Строгий контроль: проверять нечего — комнат нет")
    status = "warn" if (problems or mode == "warn") else "ok"
    value = counters_text({"fixed_24h": fixed, "stopped_24h": stopped,
                           "saved_usd_est": 0}, mode)
    item = _item(status, value, problems)
    # W29-P1 п.6: цель сторожа — 0 вмешательств; счётчик за неделю рядом со строкой.
    # W34-A1 (доводчик): подпись объясняет состав (354 → 21), а не одна голая цифра.
    try:
        incidents = incidents_breakdown(cfg, targets)
    except Exception:                        # noqa: BLE001 - раскладка вторична
        incidents = {"count": interventions, "total": interventions, "service": 0,
                     "by_kind": {}, "text": incidents_text(interventions)}
    item["incidents_7d"] = int(incidents.get("count") or 0)
    item["incidents_total"] = int(incidents.get("total") or 0)
    item["incidents_by_kind"] = dict(incidents.get("by_kind") or {})
    # «Не на ту модель» — ТА ЖЕ цифра, что health и деталь задачи (снимок thread_usage).
    wrong_line = None
    try:
        from . import thread_usage as thread
    except ImportError:                      # pragma: no cover - плоский импорт
        import thread_usage as thread        # type: ignore
    try:
        wrong = thread.health_state(cfg, targets, wait=0.5)
        item["wrong_model"] = {"count": int(wrong.get("count") or 0),
                               "tokens": int(wrong.get("tokens") or 0),
                               "wrong": int(wrong.get("wrong") or 0),
                               "restarts": int(wrong.get("restarts") or 0),
                               "pending": bool(wrong.get("pending")),
                               "text": str(wrong.get("text") or "")}
        wrong_line = str(wrong.get("text") or "")
        restarts = int(wrong.get("restarts") or 0)
        if restarts:
            wrong_line += " · повторных запусков: %d — токены ушли дважды" % restarts
    except Exception:                        # noqa: BLE001 - строка вторична
        item.setdefault("wrong_model", {"count": 0, "tokens": 0, "wrong": 0,
                                        "restarts": 0, "pending": True, "text": ""})
    # W34-F1: «не удалось остановить» — отдельное состояние, не «остановлено».
    # Сюда попадают карточки, которые сторож пытался снять с чужой модели, но движок
    # вернул их в очередь (например, из `review`). Человек должен видеть их в «Проверках».
    try:
        failed = stop_failed_summary(cfg, targets)
    except Exception:                        # noqa: BLE001 - сводка вторична
        failed = {"count": 0, "attempts": 0, "cards": [], "text": ""}
    item["stop_failed"] = {"count": int(failed.get("count") or 0),
                           "attempts": int(failed.get("attempts") or 0),
                           "text": str(failed.get("text") or "")}
    if int(failed.get("count") or 0):
        status = "fail"
        item["status"] = status
        item["hint"] = ("Карточки, которые не удалось остановить, могут работать на чужой "
                        "модели. Откройте задачу, проверьте карточку и остановите её вручную "
                        "или смените модель.")
    # W44: стоп-кран «модель не применяется» — карточка не крутится, но человек должен знать.
    stalled_all: list = []
    for target in targets:
        if not isinstance(target, dict) or not target.get("id"):
            continue
        try:
            stalled_all += not_applied(cfg, str(target.get("id")))
        except Exception:                    # noqa: BLE001 - сводка вторична
            continue
    item["not_applied"] = {"count": len(stalled_all),
                           "text": (stalled_all[0]["text"] if stalled_all else "")}
    if stalled_all and item.get("status") != "fail":
        status = "warn"
        item["status"] = status
        item["hint"] = ("Одну карточку сторож больше не переставляет: модель не применяется. "
                        "Откройте задачу и выберите модель карточки заново.")
    details = [str(failed.get("text") or "") if int(failed.get("count") or 0) else "",
               str(incidents.get("text") or "")]
    for stalled in stalled_all[:1]:
        details.append(str(stalled.get("text") or ""))
    if wrong_line:
        details.append(wrong_line)
    details += list(item.get("details") or [])
    item["details"] = [line for line in details if line][:5]
    return item


def _item(status: str, value: str, problems=None) -> dict:
    return {"id": "model_guard", "title": "Контроль моделей", "status": status,
            "value": str(value or ""),
            "hint": "Запрос уходит только на модель из настроек агента — расхождения "
                    "исправляются до запуска",
            "fix": None, "details": [str(p)[:300] for p in (problems or [])][:5]}


# ---------------------------------------------------------------- карточка: действия

class GuardError(Exception):
    """Ошибка действия над карточкой: code = not_found|conflict|bad_request."""

    def __init__(self, message: str, code: str = "bad_request", detail: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail or {}


def _require_card(cfg, room, board: str, task_id: str) -> dict:
    """Карточка комнаты: только свой tenant и только «живая» работа (W23.8)."""
    room = room if isinstance(room, dict) else {}
    room_id = str(room.get("id") or "")
    tenant = str(room.get("tenant") or (TENANT_PREFIX + room_id))
    con = _connect(cfg, board)
    if con is None:
        raise GuardError("Доска канбана недоступна", "unavailable", {"board": board})
    try:
        row = con.execute("SELECT id, title, status, assignee, tenant, model_override, "
                          "provider_override FROM tasks WHERE id = ?",
                          (str(task_id or ""),)).fetchone()
        item = dict(row) if row is not None else {}
        root_id = _root_of(con, task_id) if item else ""
    finally:
        con.close()
    if not item or str(item.get("tenant") or "") != tenant:
        raise GuardError("Карточка не из этого запроса", "not_found",
                         {"task_id": str(task_id or ""), "room": room_id})
    item["root_id"] = root_id
    item["_tenant"] = tenant
    return item


def _status_ru(status: str) -> str:
    return {"running": "работает", "ready": "в очереди", "blocked": "остановлена",
            "todo": "ждёт других карточек", "triage": "ещё не разложена",
            "review": "ждёт проверки", "done": "завершена",
            "archived": "в архиве"}.get(str(status or ""), str(status or ""))


def _guard_status(status: str, action: str) -> None:
    """Разрешённые статусы: только там, где работа идёт или вот-вот пойдёт."""
    status = str(status or "")
    if status in ("done", "archived"):
        raise GuardError("Карточка уже %s" % _status_ru(status), "conflict",
                         {"status": status, "action": action})
    if status in ("triage", "todo"):
        raise GuardError("Карточка ещё не запускалась (%s) — модель применится при запуске"
                         % _status_ru(status), "conflict", {"status": status, "action": action})
    if status == "review":
        raise GuardError("Карточка ждёт проверки — останавливать и менять ей модель нечего",
                         "conflict", {"status": status, "action": action})
    if status not in ("running", "ready", "blocked"):
        raise GuardError("Действие недоступно в состоянии «%s»" % _status_ru(status),
                         "conflict", {"status": status, "action": action})


def _reread(cfg, board: str, task_id: str) -> dict:
    con = _connect(cfg, board)
    if con is None:
        return {}
    try:
        return _card_row(con, task_id)
    finally:
        con.close()


def card_stop(cfg, room, board: str, task_id: str, *, note: str = "") -> dict:
    """Остановить работу карточки, не теряя прогресс (W23.8)."""
    card = _require_card(cfg, room, board, task_id)
    status = str(card.get("status") or "")
    _guard_status(status, "card_stop")
    if status == "blocked":
        mark_stopped(cfg, room.get("id"), task_id, by="user", reason=note or "остановлено пользователем",
                     model=str(card.get("model_override") or ""),
                     provider=str(card.get("provider_override") or ""))
        return _card_result(cfg, room, board, task_id, action="card_stop",
                            message="Карточка уже остановлена — работа стоит, прогресс на месте",
                            detail={"paused": True})
    # W23-ST: что было в работе на момент остановки (модель и стоимость) — снимаем ДО
    # `reclaim`: после него открытого прогона нет, и взять эти данные будет неоткуда.
    actual = {}
    if status == "running":
        con = _connect(cfg, board)
        if con is not None:
            try:
                actual = _actual_of(cfg, con, card)
            except Exception:                 # noqa: BLE001 - подпись вторична, остановка важнее
                actual = {}
            finally:
                con.close()
    ew = _ew()                            # ленивый импорт: циклов между модулями нет
    # Остановка — ОДНО действие (W23-AT1): воркер завершается и карточка сразу удерживается,
    # окна `ready` между `reclaim` и `block` нет, результат проверяется по доске.
    res = {}
    error = ""
    stopped = False
    try:
        res = ew.card_stop(cfg, board, task_id, reason=note or "остановлено пользователем")
    except Exception as exc:              # noqa: BLE001 - уже снята/успела завершиться
        if str(getattr(exc, "code", "")) == "not_found":
            raise GuardError("Карточка не найдена в доске канбана", "not_found",
                             {"task_id": task_id}) from exc
        error = str(exc)[:200]
    stopped = bool(res.get("terminated")) or status == "running"
    # W34-F1: «пауза» — только реально удержанная карточка. `ok` у движка значит
    # «работу снял», а не «удержал»: из `review` карточка возвращается в очередь.
    paused = bool(res.get("held")) or str(res.get("status") or "") in ("blocked", "todo")
    if paused:
        mark_stopped(cfg, room.get("id"), task_id, by="user",
                     reason=note or "остановлено пользователем",
                     model=str(actual.get("model") or card.get("model_override") or ""),
                     provider=str(actual.get("provider") or card.get("provider_override") or ""),
                     cost_usd=actual.get("cost_usd"))
        record(cfg, room.get("id"), "stopped_by_user", card_id=task_id,
               root_id=card.get("root_id"), profile=str(card.get("assignee") or ""),
               expected=expected_model(cfg, room, card.get("assignee"), card_id=task_id, card=card),
               actual={"provider": card.get("provider_override"),
                       "model": card.get("model_override")},
               text="Карточка %s (%s) остановлена вами" % (task_id, card.get("assignee") or "—"),
               actor="mikhail")
    elif error or status not in LOCKED_STATUSES:
        # НЕ «остановлено»: карточка снова в работе/очереди. Человек увидит правду.
        text = _stop_failed_text(task_id, str(card.get("assignee") or ""),
                                 expected_model(cfg, room, card.get("assignee"), card_id=task_id, card=card),
                                 {"provider": card.get("provider_override"),
                                  "model": card.get("model_override")},
                                 str(res.get("status") or ""), error, 1)
        _set_stop_failed(cfg, room.get("id"), task_id,
                         profile=str(card.get("assignee") or ""),
                         root_id=str(card.get("root_id") or ""),
                         expected=expected_model(cfg, room, card.get("assignee"), card_id=task_id, card=card),
                         actual={"provider": card.get("provider_override"),
                                 "model": card.get("model_override")},
                         status=str(res.get("status") or ""), error=error, attempts=1)
        record(cfg, room.get("id"), "stop_failed", card_id=task_id,
               root_id=card.get("root_id"), profile=str(card.get("assignee") or ""),
               text=text, actor="mikhail")
        incident(cfg, room.get("id"), "stop_failed", card_id=task_id,
                 profile=str(card.get("assignee") or ""),
                 root_id=str(card.get("root_id") or ""), path="card_stop",
                 expected=expected_model(cfg, room, card.get("assignee"), card_id=task_id, card=card),
                 actual={"provider": card.get("provider_override"),
                         "model": card.get("model_override")},
                 text=text)
    if paused:
        message = ("Карточка остановлена. Работа и папка сохранены — «Продолжить» вернёт её "
                   "в очередь")
    elif res.get("worker_alive"):
        message = ("Работа снята с карточки, но процесс воркера ещё жив — нажмите «Остановить» "
                   "ещё раз (или проверьте разрешения на завершение процесса)")
    elif error:
        message = "Не удалось остановить работу: %s" % error
    else:
        message = "Работа снята, но поставить карточку на паузу не удалось — она снова в очереди"
    return _card_result(cfg, room, board, task_id, action="card_stop", message=message,
                        detail={"paused": bool(paused), "stopped": bool(stopped),
                                "worker_alive": bool(res.get("worker_alive")),
                                "path": str(res.get("path") or "")})


def card_resume(cfg, room, board: str, task_id: str, *, note: str = "", dispatch: bool = True) -> dict:
    """Продолжить карточку: вернуть в очередь (воркер стартует заново с контекстом)."""
    card = _require_card(cfg, room, board, task_id)
    status = str(card.get("status") or "")
    if status == "running":
        raise GuardError("Карточка уже работает", "conflict",
                         {"status": status, "action": "card_resume"})
    _guard_status(status, "card_resume")
    ew = _ew()
    steps = []
    if status == "blocked":
        try:
            res = ew.card_resume(cfg, board, task_id, reason=note or "продолжаем")
        except Exception as exc:          # noqa: BLE001 - например, статус успел измениться
            raise GuardError("Не удалось снять паузу: %s" % str(exc)[:160], "conflict",
                             {"status": status, "action": "card_resume"}) from exc
        steps.extend([str(step) for step in (res.get("steps") or [])])
        if not res.get("ok"):
            raise GuardError("Не удалось снять паузу: карточка в состоянии «%s»"
                             % _status_ru(str(res.get("status") or "")), "conflict",
                             {"status": str(res.get("status") or ""),
                              "action": "card_resume"})
    now_card = _reread(cfg, board, task_id) or card
    if str(now_card.get("status") or "") == "todo":
        try:
            ew.card_promote(cfg, board, task_id)
            steps.append("promote")
        except Exception:                 # noqa: BLE001 - пусть решает движок по родителям
            pass
    clear_stopped(cfg, room.get("id"), task_id)
    record(cfg, room.get("id"), "resumed", card_id=task_id, root_id=card.get("root_id"),
           profile=str(card.get("assignee") or ""),
           expected=expected_model(cfg, room, card.get("assignee"), card_id=task_id, card=card),
           text="Карточка %s (%s) продолжена" % (task_id, card.get("assignee") or "—"),
           actor="mikhail")
    if dispatch and not getattr(cfg, "sandbox", False):
        try:
            ew.dispatch_board(cfg, board, max_cards=1, confirm=True)
        except Exception:                 # noqa: BLE001 - диспетчер подхватит сам
            pass
    return _card_result(cfg, room, board, task_id, action="card_resume",
                        message="Карточка продолжает работу — агент вернётся к ней с того же места",
                        detail={"steps": steps})


def card_set_model(cfg, room, board: str, task_id: str, *, model=None, provider=None,
                   note: str = "") -> dict:
    """Сменить модель карточки (или вернуть к модели профиля) и продолжить (W23.8)."""
    card = _require_card(cfg, room, board, task_id)
    status = str(card.get("status") or "")
    _guard_status(status, "card_model")
    raw = "" if model is None else str(model).strip()
    clear = raw.lower() in ("", "none", "null", "-")
    provider = str(provider or "").strip()
    if not clear:
        if len(raw) > models.MAX_MODEL:
            raise GuardError("Слишком длинное имя модели — до %d знаков" % models.MAX_MODEL,
                             "bad_request", {"field": "model"})
        if raw.startswith("-"):
            raise GuardError("Некорректное имя модели", "bad_request", {"field": "model"})
        try:
            clean, _warnings = models.validate(cfg, provider or None, raw, None)
        except models.ModelError as exc:
            raise GuardError(str(exc.message), "bad_request",
                             dict(getattr(exc, "detail", {}) or {})) from exc
        raw = str(clean.get("model") or raw)
        provider = str(clean.get("provider") or provider)
    ew = _ew()
    steps: list = []
    resumed = False
    try:
        # Один процесс (W23-AT1): модель записывается и работа снимается/снимается пауза
        # подряд — диспетчер не успевает подхватить карточку со старым переопределением.
        res = ew.card_model_and_resume(
            cfg, board, task_id, model=None if clear else raw,
            provider="" if clear else provider,
            reason=note or "меняем модель и продолжаем")
    except Exception as exc:              # noqa: BLE001 - движок отказал по-русски
        raise GuardError(str(exc)[:200] or "Не удалось изменить модель карточки",
                         "conflict", {"status": status, "action": "card_model"}) from exc
    steps.extend([str(step) for step in (res.get("steps") or [])])
    if clear:
        set_user_model(cfg, room.get("id"), task_id, "", "")
    else:
        set_user_model(cfg, room.get("id"), task_id, provider, raw)
    resumed = bool(res.get("ok")) and status in ("running", "blocked")
    if not res.get("ok") and not res.get("worker_alive"):
        raise GuardError("Не удалось продолжить карточку на новой модели — она в состоянии «%s»"
                         % _status_ru(str(res.get("status") or "")), "conflict",
                         {"status": str(res.get("status") or ""), "action": "card_model"})
    if resumed:
        clear_stopped(cfg, room.get("id"), task_id)
    expected = expected_model(cfg, room, card.get("assignee"), card_id=task_id, card=card)
    label = short(expected.get("provider"), expected.get("model")) or "модель профиля"
    record(cfg, room.get("id"), "model_changed", card_id=task_id, root_id=card.get("root_id"),
           profile=str(card.get("assignee") or ""), expected=expected,
           actual={"provider": card.get("provider_override"), "model": card.get("model_override")},
           text="Модель карточки %s: %s → %s" % (
               task_id,
               short(card.get("provider_override"), card.get("model_override")) or "не задана",
               label),
           actor="mikhail")
    message = ("Модель карточки: %s. Работа перезапущена на ней" % label if resumed
               else "Модель карточки: %s. Применится при следующем запуске" % label)
    if resumed and not getattr(cfg, "sandbox", False):
        try:
            ew.dispatch_board(cfg, board, max_cards=1, confirm=True)
        except Exception:                 # noqa: BLE001 - диспетчер подхватит сам
            pass
    return _card_result(cfg, room, board, task_id, action="card_model", message=message,
                        detail={"steps": steps, "resumed": bool(resumed)},
                        model={"provider": expected.get("provider") or "",
                               "model": expected.get("model") or "",
                               "source": expected.get("source") or "none"})


def _card_result(cfg, room, board: str, task_id: str, *, action: str, message: str,
                 detail=None, model=None) -> dict:
    now_card = _reread(cfg, board, task_id) or {}
    if model is None:
        expected = expected_model(cfg, room, now_card.get("assignee") or "",
                                  card_id=task_id)
        model = {"provider": expected.get("provider") or "",
                 "model": expected.get("model") or "",
                 "source": expected.get("source") or "none"}
    return {"ok": True, "action": action, "task_id": str(task_id),
            "status": str(now_card.get("status") or ""), "model": model,
            "message": message, "detail": dict(detail or {})}


def resume_stopped(cfg, room, board: str, root_id: str, *, note: str = "") -> list:
    """Возобновить карточки запроса, остановленные человеком (после его сообщения)."""
    room = room if isinstance(room, dict) else {}
    room_id = str(room.get("id") or "")
    if not room_id:
        return []
    items = stopped_by_user(cfg, room_id)
    if not items:
        return []
    con = _connect(cfg, board)
    if con is None:
        return []
    try:
        ids = set()
        try:
            from .engine_write_guard import tree_ids
            ids = set(tree_ids(cfg, board, str(root_id)))
        except Exception:                 # noqa: BLE001 - без дерева смотрим по корню
            ids = {str(root_id)}
    finally:
        con.close()
    resumed = []
    for task_id in sorted(items):
        if ids and task_id not in ids:
            continue
        try:
            res = card_resume(cfg, room, board, task_id, note=note, dispatch=False)
        except Exception:                 # noqa: BLE001 - одна карточка не мешает другим
            continue
        if res.get("ok"):
            resumed.append(task_id)
    return resumed


def is_resume_text(text: str) -> bool:
    """Похоже ли сообщение на «продолжай» (только для текста журнала/подсказки)."""
    low = " ".join(str(text or "").lower().split())
    return any(word in low for word in RESUME_WORDS)


__all__ = ["MODES", "DEFAULT_MODE", "MODE_LABELS", "MODE_HINTS", "GUARD_TICK", "GUARD_MIN_AGE",
           "PREFLIGHT_TICK", "PREFLIGHT_SCAN_STATUSES", "ATTEMPT_OUTCOME", "ATTEMPT_REASON",
           "HOLD_MAX_S", "EFFORT_RETRY_S", "INCIDENT_WINDOW", "PARK_REASON",
           "preflight", "close_attempt", "wrong_model_spend", "wrong_spend_text",
           "room_model_table", "incident", "incidents", "incidents_count", "incidents_count_all",
           "incidents_text", "incidents_by_kind", "incidents_breakdown",
           "stop_failures", "stop_failed_summary", "INCIDENT_KINDS",
           "GUARD_MAX_RESTARTS", "PENDING_STATUSES", "RUNNING_STATUSES", "ALIASES",
           "SKIP_STATUSES", "SWITCH_MAX", "SWITCH_WINDOW_S", "SWITCH_PAUSE_S",
           "not_applied", "not_applied_text",
           "GuardError", "canon_model", "canon_provider", "same_model", "same_name", "short",
           "normalize_mode", "mode_of", "mode_block", "expected_model", "override_for_card",
           "needs_update", "state_path", "read_state", "events", "counters", "counters_text",
           "user_models", "set_user_model", "stopped_by", "stopped_by_user", "mark_stopped",
           "clear_stopped", "record", "tick", "model_check", "attach", "diag_item", "stopped_nodes",
           "session_info", "card_stop", "card_resume", "card_set_model", "resume_stopped",
           "is_resume_text", "base_url_of"]
