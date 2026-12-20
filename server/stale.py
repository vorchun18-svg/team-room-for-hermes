"""Единые состояния пунктов «ждёт вас» (W27-E1, контракт `WAVE27-RULES.md` §1).

Зачем отдельный модуль
----------------------
Дефект 18.11.2026 (вечер): сервер отдавал `approvals[].state = "closed"`, а
интерфейс знал только `pending` — двадцать закрытых пунктов рисовались как
«ждёт вашего решения», счётчик не уменьшался, нажатие давало 409. Причина —
состояния жили в двух местах и сверялись «на глаз».

Здесь ОДИН источник правды:

* состояния пункта — :data:`ITEM_STATES` (вопрос / решение / шаг) и
  :data:`APPROVAL_STATES` (разрешение);
* ждёт человека **только** `open` (у решения — `proposed`, у разрешения — `pending`);
  всё остальное не считается и не подписывается «ждёт»;
* у каждого ожидающего пункта есть действие («Не актуально»), у снятого — «Вернуть»;
* `needs_you_count = {questions, decisions, approvals, steps, total}` — серверный
  счётчик запроса: клиент показывает это число, а не пересчитывает список;
* пункты завершённого запроса (``done``/``archived``) закрываются сами
  (`closed_reason: request_done`) — ждать их некому.

Модуль чистый: ничего не пишет и не читает диск. Запись снятия/возврата —
``routes_write`` (одно действие на все виды), массовое закрытие — `stale`-маршрут
в ``routes_approvals``.
"""
from __future__ import annotations

import re
import time

#: Состояния вопроса, решения и шага (контракт §1).
ITEM_STATES = ("open", "answered", "accepted", "rejected", "dismissed", "done")
#: Состояния разрешения (контракт §1).
APPROVAL_STATES = ("pending", "granted_once", "granted_always", "denied", "expired",
                   "closed", "dismissed")
#: Ещё состояния разрешения — из словаря ``approvals.STATES`` (W26-D1, W28-B):
#: «нельзя штатно» (`workaround`), жёсткий запрет (`info`), подсказка участнику
#: (`hinted`) и доверие профилю (`trusted`). Человеку они НЕ «ждут решения», поэтому
#: в счётчик не входят. Раньше эта дверь их не знала и молча превращала `state`
#: в `pending`: недоговорная блокировка попадала в «нужно от вас» и рисовалась как
#: вопрос с кнопками разрешения — то есть кнопки дефекта 6 не работали и по счётчику.
APPROVAL_EXTRA_STATES = ("workaround", "info", "hinted", "trusted")
#: Почему пункт закрыт. Один словарь на сервер, интерфейс и тексты.
CLOSED_REASONS = ("card_finished", "request_done", "request_archived", "request_accepted",
                  "dismissed", "superseded")
REASON_RU = {
    "card_finished": "работа завершена",
    "request_done": "задача завершена",
    # W29-P4: запрос в архиве — пункт не ждёт человека; после «Вернуть из архива»
    # он снова открывается сам (закрытие вычисляется из флага, а не пишется в карточку).
    "request_archived": "задача в архиве",
    # W30-D1: задача принята человеком — она заморожена, пункты ждать некому;
    # после «Вернуть в работу» открываются сами (из флага, без записи в данные).
    "request_accepted": "задача принята — заморожена",
    "dismissed": "закрыто как неактуальное",
    "superseded": "устарело: работа пошла иначе",
}
#: Единственное состояние, которое правда ждёт человека (у решения — `proposed`).
WAITING_ITEM_STATES = ("open",)


def waits(kind: str, state: str) -> bool:
    """Ждёт ли состояние человека: у разрешения это `pending`, у остальных `open`."""
    return str(state or "") in (("pending",) if kind == "approval" else WAITING_ITEM_STATES)


#: «Снят» у шага: `dismissed` — человек убрал, `cancelled` — снят его ответом.
STEP_CLOSED_STATES = ("dismissed", "cancelled")
#: Статус запроса, при котором пункты считаются неактуальными (контракт §1).
FINISHED_REQUESTS = ("done", "archived")
#: А вот САМИ закрываются только у убранного запроса (`archived`). У `done` бывает
#: открытый вопрос — это и есть «ждёт вашего слова», а не мусор: руководитель
#: завершает карточку ИМЕННО затем, чтобы спросить. Поэтому для `done` закрытие —
#: только явное действие человека («Не актуально» / «Закрыть все неактуальные»).
AUTO_CLOSE_REQUESTS = ("archived",)
#: Виды пунктов, к которым применимо «Не актуально» / «Вернуть».
KINDS = ("question", "decision", "approval", "step")
#: Подписи действий — одни на сервер, интерфейс и подсказки.
ACTION_LABELS = {"dismiss": "Не актуально", "restore": "Вернуть"}
#: Что значит снятие/возврат — простыми словами (для подсказки у кнопки).
ACTION_HINTS = {
    "dismiss": "Пункт уйдёт из «Нужен ваш ответ» и из счётчиков. Решение при этом "
               "не принимается — пункт можно вернуть.",
    "restore": "Пункт снова появится в «Нужен ваш ответ» и в счётчиках.",
}
#: Разделы запроса, где лежат пункты: (ключ детали, вид, поле id).
SECTIONS = (("open_questions", "question", "id"), ("questions", "question", "id"),
            ("decisions", "decision", "id"), ("next_steps", "step", "id"))
#: Действия, которые снимает массовое закрытие (только для завершённых запросов).
STALE_SCOPES = ("finished_requests",)

#: W29-P2 п.2: маркер системной паузы. Карточку остановил сторож моделей, а не
#: человек: сторож снимет её сам (≤ 60 с), кнопка «Снять паузу сейчас» — на случай,
#: если ждать не хочется. Такая пауза НЕ входит в число «ждёт вашего решения».
SYSTEM_PAUSE_LABEL = "Снимаю автоматически"
SYSTEM_PAUSE_DEFAULT_REASON = "модель не подтверждена — жду простановки модели"
#: Кнопки, которые обязана иметь заблокированная карточка (одно место правды для
#: сервера, интерфейса и `tools/check_dead_ends.py`). Снятие паузы есть у всех:
#: без него пункт «ждёт вашего решения» — тупик.
BLOCKED_ACTIONS = ("resume", "instruct", "model", "reassign", "dismiss")
#: У системной паузы сторожа — только «снять сейчас»: остальное сделает он сам.
SYSTEM_PAUSE_ACTIONS = ("resume",)

#: Состояния ответа на вопрос, которые уже не ждут человека (W20-D1).
_ANSWER_CLOSED = ("answered", "sent", "received", "applied", "no_change",
                  "replied_text", "dismissed")
#: Действия по шагу, которые считаются согласием/ответом (1.15.2): шаг уходит из
#: «Согласовать» сразу после нажатия, а не висит вечно.
CONSENT_STEP_KINDS = ("agree", "comment", "move")


def consent_wait_s() -> int:
    """Сколько ждём реакции руководителя на согласие: REACTION_WAIT_S * N.

    N = 10 (``answers.CONSENT_RETURN_FACTOR``): при REACTION_WAIT_S = 180 с это
    30 минут. После этого шаг возвращается в «Согласовать» с пометкой
    «руководитель не ответил» — не молча.
    """
    try:
        try:
            from . import answers as answers_mod
        except ImportError:  # pragma: no cover
            import answers as answers_mod  # type: ignore
        return int(answers_mod.REACTION_WAIT_S) * int(answers_mod.CONSENT_RETURN_FACTOR)
    except Exception:  # noqa: BLE001 - константа по умолчанию
        return 180 * 10


def step_consent(step: dict, now: int | None = None) -> str:
    """Состояние согласия по шагу: ``pending`` | ``done`` | ``overdue`` | ``""``.

    ``pending`` — владелец согласился/прокомментировал/переместил шаг, реакции
    руководителя ещё нет и срок ожидания не вышел: шаг НЕ ждёт владельца.
    ``done`` — руководитель отреагировал (шаг тоже не ждёт).
    ``overdue`` — реакции нет дольше ``consent_wait_s()``: шаг снова ждёт.
    """
    action = step.get("user_action") if isinstance(step, dict) else None
    kind = str((action or {}).get("kind") or "").lower() if isinstance(action, dict) else ""
    if kind not in CONSENT_STEP_KINDS:
        return ""
    if step.get("auto_confirmed") or step.get("auto_closed_by"):
        return ""
    if step.get("reaction"):
        return "done"
    at = int(step.get("user_action_at") or (action or {}).get("at") or 0)
    moment = int(now if now is not None else time.time())
    if at and moment - at >= consent_wait_s():
        return "overdue"
    return "pending"


def request_finished(status) -> bool:
    """Запрос завершён (``done``/``archived``): пункты ждать некому."""
    return str(status or "").strip().lower() in FINISHED_REQUESTS


def auto_closeable(status) -> bool:
    """Пункты такого запроса закрываются сами, без действия человека."""
    return str(status or "").strip().lower() in AUTO_CLOSE_REQUESTS


def question_state(item: dict) -> str:
    """Состояние вопроса: ``open | answered | dismissed`` (контракт §1).

    ``waiting_explanation`` («ждёт пояснения») — вопрос всё ещё открыт: человек
    попросил объяснить, а не ответил.
    """
    if not isinstance(item, dict):
        return "open"
    if item.get("dismissed"):
        return "dismissed"
    if item.get("gate_hidden"):
        # W38 K3: вопрос скрыт привратником (непонятен — возвращён автору, дубль
        # привязан, ответ уже дан) — владельцу он не показывается и не ждёт его.
        return "dismissed"
    # 1.17.0: вопрос решён руководителем автоматически — владельцу не ждёт.
    if item.get("leader_auto"):
        return "answered"
    answer = str(item.get("answer_state") or item.get("status") or "").strip().lower()
    if answer == "dismissed":
        return "dismissed"
    if answer in _ANSWER_CLOSED:
        return "answered"
    # W30-A §1: «Отложить» — человек увидел вопрос и попросил вернуться позже.
    # Это не «ждёт вас сейчас» и не ответ: пункт живёт до срока, затем снова open.
    if answer == "postponed":
        # W34 (C-13): «не знаю» — отложено без срока, пока человек не решит.
        if item.get("answer_unknown"):
            return "postponed"
        until = item.get("postpone_until")
        try:
            until = int(until) if until else 0
        except (TypeError, ValueError):
            until = 0
        if until and until > int(time.time()):
            return "postponed"
        return "open"
    if answer in ("open", "waiting_explanation", "explained", ""):
        return "open" if not item.get("answered") else "answered"
    return "answered" if item.get("answered") else "open"


def decision_state(item: dict) -> str:
    """Состояние решения: ``open (proposed) | answered (discuss) | accepted | rejected | dismissed``."""
    if not isinstance(item, dict):
        return "open"
    status = str(item.get("status") or "").strip().lower()
    if not status:
        status = "proposed" if item.get("open") is not False else "accepted"
    if status == "proposed":
        return "open"
    if status == "accept" or status == "accepted":
        return "accepted"
    if status == "reject" or status == "rejected":
        return "rejected"
    if status in ("dismissed", "superseded"):
        return "dismissed"
    if status == "done":
        return "done"
    return "open" if item.get("open") is True else "answered"


def step_state(item: dict) -> str:
    """Состояние шага: ``open | done | dismissed``.

    ``cancelled`` («снят по вашему ответу») — это тоже не «ждёт вас»: он попадает
    в `dismissed` с причиной `superseded`, а прежнее значение остаётся в
    ``legacy_state`` для подписи («снят по вашему ответу»).
    """
    if not isinstance(item, dict):
        return "open"
    state = str(item.get("state") or "open").strip().lower()
    if state in ("done", "answered", "accepted") + STEP_CLOSED_STATES:
        # `cancelled` («снят по вашему ответу») оставляем как есть: это подпись
        # интерфейса и значение, которым уже пользуются чтение и правка шагов.
        # 1.15.2: `answered` — владелец согласился/ответил, шаг не ждёт его;
        # `done` — принято руководителем или автоподтверждено.
        return state
    if item.get("done") is True:
        return "done"
    # 1.15.2: согласие = ответ. Даже если состояние не переставили (старые
    # данные/фикстуры), шаг с согласием не ждёт владельца, пока не вышел срок
    # ожидания реакции; после срока — снова ждёт, с пометкой «руководитель не ответил».
    consent = step_consent(item)
    if consent == "pending":
        return "answered"
    if consent == "done":
        return "answered"
    if consent == "overdue":
        return "open"
    return "open"


def item_state(kind: str, item: dict) -> str:
    """Состояние пункта по его виду — одна дверь для всех вызовов."""
    kind = str(kind or "").strip().lower()
    if kind == "question":
        return question_state(item)
    if kind == "decision":
        return decision_state(item)
    if kind == "step":
        return step_state(item)
    if kind == "approval":
        state = str((item or {}).get("state") or "").strip().lower()
        if state in APPROVAL_STATES or state in APPROVAL_EXTRA_STATES:
            # W28-B: недоговорные/информационные состояния — как есть. Иначе
            # `workaround`/`info`/`hinted`/`trusted` становились `pending` и попадали
            # в «нужно от вас», хотя разрешить их нельзя (правило «без тупиков»).
            return state
        return "pending"
    return "open"


def needs_you(kind: str, item: dict) -> bool:
    """Ждёт ли пункт человека: только `open`/`pending` И есть чем нажать."""
    state = item_state(kind, item)
    if kind == "approval":
        if state != "pending":
            return False
        if (item or {}).get("actionable") is False:
            return False
        return bool((item or {}).get("actions") or [])
    return waits(kind, state)


def closed_reason(kind: str, item: dict, state: str) -> str | None:
    """Почему пункт закрыт (``None`` — он ещё ждёт или закрыт человеком)."""
    item = item if isinstance(item, dict) else {}
    if waits(kind, state):
        return None
    if kind == "approval":
        return str(item.get("closed_reason") or "") or None
    legacy = str(item.get("legacy_state") or item.get("state") or "").strip().lower()
    if legacy == "cancelled":
        return "superseded"
    if state == "dismissed":
        return "dismissed"
    return None


def _actions_for(kind: str, state: str, item: dict | None = None) -> list[dict]:
    """Кнопки пункта: «Не актуально» у ожидающего, «Вернуть» у снятого/отложенного."""
    item = item if isinstance(item, dict) else {}
    if waits(kind, state):
        return [{"id": "dismiss", "label": ACTION_LABELS["dismiss"], "kind": "close"}]
    if state == "dismissed" and kind != "approval":
        return [{"id": "restore", "label": ACTION_LABELS["restore"], "kind": "restore"}]
    # W30-A §1: отложенный вопрос — не тупик: «Вернуть» возвращает его в работу.
    if state == "postponed" and kind == "question":
        return [{"id": "restore", "label": ACTION_LABELS["restore"], "kind": "restore"}]
    # 1.15.2: согласие закрывает шаг, но «Вернуть» отменяет согласие.
    if kind == "step" and state == "answered" and not item.get("actions"):
        return [{"id": "restore", "label": ACTION_LABELS["restore"], "kind": "restore"}]
    return []


def _apply(kind: str, item: dict, close: bool, archived: bool = False,
           accepted: bool = False) -> bool:
    """Проставить пункту единые поля. True — он ждёт человека."""
    state = item_state(kind, item)
    reason = closed_reason(kind, item, state)
    if waits(kind, state) and close:
        # Автозакрытие (контракт §1): у завершённого запроса пункт не ждёт никого.
        # W29-P4: у архивного запроса — своя причина, чтобы человек видел, почему
        # пункт закрыт, и после «Вернуть из архива» он открылся снова сам.
        # W30-D1: у принятой задачи — своя: «задача принята — заморожена».
        state = "dismissed"
        reason = ("request_accepted" if accepted else
                  "request_archived" if archived else "request_done")
        item["auto_closed"] = True
    item["state"] = state
    # 1.15.2: скрытое привратником (дубль/непонятное/автоподтверждённое) и
    # согласие с шагом не ждут владельца и не входят в счётчик.
    hidden = bool(item.get("gate_hidden") or item.get("gate_duplicate")
                  or item.get("gate_unclear") or item.get("auto_confirmed")
                  or item.get("leader_auto") or item.get("leader_queue"))
    waiting = (not hidden and waits(kind, state)
               and (kind != "approval" or bool(item.get("actions") or [])))
    item["needs_you"] = bool(waiting)
    item["closed"] = not waits(kind, state)
    if reason:
        item["closed_reason"] = reason
        item.setdefault("closed_reason_label", REASON_RU.get(reason, ""))
    if not item.get("actions"):
        actions = _actions_for(kind, state, item)
        if actions:
            item["actions"] = actions
    return bool(waiting)


def counts(detail: dict) -> dict:
    """Счётчик «нужно от вас» по разделам запроса (``needs_you_count`` контракта §1).

    W31-FIX4: кроме разделов считает ``blocked`` — заблокированные карточки, которые
    правда ждут человека (:func:`blocked_waiting`, тот же список, что в правой колонке
    задачи и на доске комнаты). Без них число расходилось с флагом «нужен ваш ответ»:
    у задачи, где все вопросы уже отвечены, а корневая карточка стоит заблокированной,
    статус говорил «ждёт вас», «Сегодня» и доска показывали один пункт, а счётчик
    запроса — ноль. Один набор пунктов на статус, счётчик, доску и «Сегодня».
    """
    out = {"questions": 0, "decisions": 0, "approvals": 0, "steps": 0, "blocked": 0,
           "total": 0}
    seen: set = set()
    for key, kind, id_field in SECTIONS:
        for item in (detail or {}).get(key) or []:
            if not isinstance(item, dict):
                continue
            ident = str(item.get(id_field) or item.get("id") or "")
            if ident and (kind, ident) in seen:
                continue          # `questions` и `open_questions` — один источник
            if ident:
                seen.add((kind, ident))
            if item.get("needs_you"):
                out[{"question": "questions", "decision": "decisions",
                     "step": "steps"}.get(kind, "questions")] += 1
    for item in (detail or {}).get("approvals") or []:
        if isinstance(item, dict) and item.get("needs_you"):
            out["approvals"] += 1
    blocked_ids = set()
    lim_items = [] if (detail or {}).get("accepted") or (detail or {}).get("archived") \
        else [x for x in ((detail or {}).get("limits") or []) if isinstance(x, dict)]
    for item in blocked_waiting(detail):
        bid = str(item.get("card_id") or item.get("id") or "")
        if bid:
            blocked_ids.add(bid)
    for item in lim_items:
        bid = str(item.get("card_id") or item.get("id") or "")
        if bid:
            blocked_ids.add(bid)
    out["blocked"] = len(blocked_ids)
    out["total"] = (out["questions"] + out["decisions"] + out["approvals"]
                    + out["steps"] + out["blocked"])
    return out


def stage_hint(detail: dict) -> str:
    """Подпись этапа запроса: ждёт человека работа или идёт (W30-A §7, контракт §1).

    «Работа ждёт вашего ответа» — ТОЛЬКО когда есть блокирующие вопросы (их не
    больше трёх): тогда работа правда стоит. Неблокирующие вопросы ответа ждут,
    но работу не останавливают — иначе человек видит «ждёт вас» у задачи, которая
    спокойно идёт (дефект 13). Пустая строка — ждать нечего.
    """
    detail = detail if isinstance(detail, dict) else {}
    if request_finished(detail.get("status")) or detail.get("archived"):
        return ""
    blocking = open_ = 0
    for item in detail.get("open_questions") or []:
        if not isinstance(item, dict):
            continue
        state = question_state(item)
        if state != "open":
            continue
        open_ += 1
        if item.get("blocking"):
            blocking += 1
    if blocking:
        return "Работа ждёт вашего ответа: %d %s без ответа" % (
            blocking, _plural(blocking, "блокирующий вопрос", "блокирующих вопроса",
                              "блокирующих вопросов"))
    if open_:
        return "Работа идёт, %d %s ждут вас" % (
            open_, _plural(open_, "вопрос", "вопроса", "вопросов"))
    return ""


def _plural(count: int, one: str, few: str, many: str) -> str:
    """Русская форма слова по числу (11–14 — всегда «много»)."""
    count = abs(int(count))
    if count % 100 in (11, 12, 13, 14):
        return many
    tail = count % 10
    if tail == 1:
        return one
    if tail in (2, 3, 4):
        return few
    return many


def stale_open(detail: dict) -> dict:
    """Сколько пунктов ещё можно снять у завершённого запроса (кнопка «Закрыть все»)."""
    out = {"questions": 0, "decisions": 0, "approvals": 0, "steps": 0, "total": 0}
    if not request_finished((detail or {}).get("status")):
        return out
    seen: set = set()
    for key, kind, id_field in SECTIONS:
        for item in (detail or {}).get(key) or []:
            if not isinstance(item, dict) or not item.get("needs_you"):
                continue
            ident = str(item.get(id_field) or item.get("id") or "")
            if ident and (kind, ident) in seen:
                continue
            if ident:
                seen.add((kind, ident))
            out[{"question": "questions", "decision": "decisions",
                 "step": "steps"}.get(kind, "questions")] += 1
    for item in (detail or {}).get("approvals") or []:
        if isinstance(item, dict) and item.get("needs_you"):
            out["approvals"] += 1
    out["total"] = out["questions"] + out["decisions"] + out["approvals"] + out["steps"]
    return out


def decorate(detail: dict, request_status=None, auto_close=None) -> dict:
    """Проставить единые поля всем пунктам запроса и серверный счётчик.

    Меняет ``detail`` на месте (так же, как остальные ``*_view`` приложения) и
    возвращает его. У убранного запроса (``archived``) пункты закрываются сами — с
    причиной ``request_done``, без записи в файлы: пункт не пропадает из данных, но
    и не числится за человеком. У ``done`` закрытие только явное: «руководитель
    завершил карточку, чтобы спросить» — рабочее состояние, а не мусор.
    """
    if not isinstance(detail, dict):
        return detail
    status = request_status if request_status is not None else detail.get("status")
    archived = bool(detail.get("archived"))
    # W30-D1: принятая задача заморожена — пункты закрываются сами, как у архивной.
    accepted = bool(detail.get("accepted"))
    finished = request_finished(status) or archived or accepted
    if auto_close is None:
        close = auto_closeable(status) or archived or accepted
    else:
        close = bool(auto_close)
    auto_closed = 0
    for key, kind, _id in SECTIONS:
        items = detail.get(key)
        if not isinstance(items, list):
            continue
        for item in items:
            if isinstance(item, dict):
                _apply(kind, item, close, archived, accepted)
                if item.get("auto_closed"):
                    auto_closed += 1
    for item in detail.get("approvals") or []:
        if isinstance(item, dict):
            _apply("approval", item, close, archived, accepted)
            if item.get("auto_closed"):
                auto_closed += 1
    # 1.15.2: шаг, чьё согласие просрочено (руководитель не ответил за
    # REACTION_WAIT_S*N), возвращается в «Согласовать» с явной пометкой.
    for step in detail.get("next_steps") or []:
        if not isinstance(step, dict):
            continue
        if step_consent(step) == "overdue" and str(step.get("state") or "") == "open":
            step["returned_no_reply"] = True
            step["no_reply_note"] = "руководитель не ответил"
            step["reaction_label"] = "руководитель не ответил"
            step["reaction_overdue"] = True
    # W38 фикс «без тупиков»: у принятой/архивной задачи (заморожена) ни один
    # заблокированный узел дерева не «ждёт вас» — ни флага, ни кнопок. Иначе
    # клиент рисовал «Сделано», а сервер отвечал 409 request_accepted, и счётчик
    # (0) расходился с деревом (1).
    if archived or accepted:
        detail["needs_you"] = False
        for node in detail.get("tree") or []:
            if not isinstance(node, dict):
                continue
            if str(node.get("status") or "") != "blocked":
                continue
            node["needs_you"] = False
            node["actions"] = []
        if isinstance(detail.get("limits"), list):
            detail["limits"] = []
    counter = counts(detail)
    detail["needs_you_count"] = counter
    # 1.15.2: «Принято, передано руководителю (N)» — свёрнутая строка с временем
    # и кнопкой «Вернуть». Сюда попадают согласия по шагам/решениям/разрешениям
    # и автоподтверждения (они уже НЕ ждут владельца и не в счётчике).
    accepted_items = _consent_items(detail) if not (archived or accepted) else []
    detail["consent_items"] = accepted_items
    detail["consent_count"] = len(accepted_items)
    # W29-P2 п.5 / W31-FIX4: число и список заблокированных карточек — один источник.
    # В счётчике они идут своим ключом `blocked` (и входят в `total`), потому что
    # статус «нужен ваш ответ» и «Сегодня» их считают; отдельными полями отдаём
    # число и список с кнопками — интерфейс не считает их сам, а
    # `tools/check_dead_ends.py` сверяет число со списком.
    waiting_cards = blocked_waiting(detail)
    detail["needs_you_blocked"] = len(waiting_cards)
    detail["blocked_waiting"] = waiting_cards
    detail["stale"] = {"request_finished": finished, "auto_close": close,
                       "open": stale_open(detail), "auto_closed": auto_closed,
                       "reasons": dict(REASON_RU), "labels": dict(ACTION_LABELS)}
    return detail


def _consent_items(detail: dict) -> list[dict]:
    """Согласия и автоподтверждения, которые уже не ждут владельца (1.15.2)."""
    out: list[dict] = []

    def add(kind, item, label, at, auto):
        ident = str((item or {}).get("id") or "")
        if not ident:
            return
        title = str((item or {}).get("text") or (item or {}).get("description")
                    or (item or {}).get("title") or "")
        row = {"kind": kind, "id": ident, "title": " ".join(title.split())[:200],
               "label": label, "auto": bool(auto),
               "at": int(at or 0) or None,
               "time_text": (time.strftime("%d.%m в %H:%M", time.localtime(int(at)))
                             if at else ""),
               "undo": {"action": "consent_undo", "target": {"kind": kind, "id": ident}}}
        out.append(row)

    for step in (detail or {}).get("next_steps") or []:
        if not isinstance(step, dict) or not step.get("id"):
            continue
        if step.get("leader_auto") or step.get("leader_queue"):
            continue
        state = str(step.get("state") or "")
        if step.get("auto_confirmed"):
            src = step.get("auto_confirm_source") if isinstance(step.get("auto_confirm_source"), dict) else {}
            add("step", step, step.get("auto_confirm_text") or "подтверждено автоматически",
                src.get("at") or step.get("auto_confirmed_at"), True)
        elif step.get("auto_closed_by"):
            closed = step.get("auto_closed_by") if isinstance(step.get("auto_closed_by"), dict) else {}
            add("step", step, step.get("auto_close_text") or "закрыто вашим сообщением",
                closed.get("at"), True)
        elif state == "answered":
            add("step", step, "Принято, передано руководителю",
                step.get("user_action_at")
                or (step.get("user_action") or {}).get("at"), False)
    for decision in (detail or {}).get("decisions") or []:
        if not isinstance(decision, dict) or not decision.get("id"):
            continue
        if decision.get("leader_auto") or decision.get("leader_queue"):
            continue
        status = str(decision.get("status") or "").lower()
        if status != "accepted":
            continue
        if decision.get("auto_confirmed"):
            src = decision.get("auto_confirm_source") if isinstance(decision.get("auto_confirm_source"), dict) else {}
            add("decision", decision, decision.get("auto_confirm_text") or "подтверждено автоматически",
                src.get("at") or decision.get("auto_confirmed_at"), True)
        elif decision.get("auto_closed_by"):
            closed = decision.get("auto_closed_by") if isinstance(decision.get("auto_closed_by"), dict) else {}
            add("decision", decision, decision.get("auto_close_text") or "закрыто вашим сообщением",
                closed.get("at"), True)
        elif str(decision.get("answer_action") or "").lower() == "accept":
            add("decision", decision, "Принято, передано руководителю",
                decision.get("answered_at"), False)
    for approval in (detail or {}).get("approvals") or []:
        if not isinstance(approval, dict) or not approval.get("id"):
            continue
        if approval.get("leader_auto") or approval.get("leader_queue"):
            continue
        state = str(approval.get("state") or "").lower()
        if state not in ("granted_once", "granted_always"):
            continue
        if approval.get("auto_confirmed"):
            src = approval.get("auto_confirm_source") if isinstance(approval.get("auto_confirm_source"), dict) else {}
            add("approval", approval, approval.get("auto_confirm_text") or "подтверждено автоматически",
                src.get("at") or approval.get("auto_confirmed_at"), True)
        else:
            add("approval", approval, "Принято, передано руководителю",
                approval.get("decided_at") or approval.get("at"), False)
    out.sort(key=lambda row: -int(row.get("at") or 0))
    return out


def open_targets(detail: dict) -> list[dict]:
    """Пункты, которые ещё ждут человека: ``[{kind, id, text}]`` (для массового закрытия)."""
    out: list[dict] = []
    seen: set = set()
    for key, kind, id_field in SECTIONS:
        for item in (detail or {}).get(key) or []:
            if not isinstance(item, dict) or not item.get("needs_you"):
                continue
            ident = str(item.get(id_field) or item.get("id") or "")
            if not ident or (kind, ident) in seen:
                continue
            seen.add((kind, ident))
            out.append({"kind": kind, "id": ident,
                        "text": str(item.get("text") or item.get("question_text") or "")[:200]})
    for item in (detail or {}).get("approvals") or []:
        if not isinstance(item, dict) or not item.get("needs_you"):
            continue
        ident = str(item.get("id") or "")
        if ident:
            out.append({"kind": "approval", "id": ident,
                        "profile": str(item.get("profile") or ""),
                        "text": str(item.get("description") or "")[:200]})
    return out


# ------------------------------------------------- системная пауза сторожа ---
# W29-P2 п.2. Карточка, остановленная контролем моделей, — это НЕ вопрос человеку:
# сторож поставил паузу сам и снимет её сам. Раньше такая карточка попадала в
# `today.waiting` (вид `blocked`) и человек видел «1 задача ждёт вашего решения»,
# хотя от него ничего не требовалось, а разблокировать её было нечем — тупик.
# Метка живёт только на чтении: `hold` в узле дерева (`engine_read._load`).
# Модель сторожа читается, но не правится (`read_state` — чистая функция чтения).


def is_system_pause(node) -> bool:
    """Узел дерева — системная пауза сторожа (снимается сама, не ждёт человека)."""
    hold = (node or {}).get("hold") if isinstance(node, dict) else None
    if not isinstance(hold, dict):
        return False
    return hold.get("by") == "guard" or hold.get("auto") is True


def guard_holds(cfg, room_id) -> dict:
    """``{task_id: {at, reason}}`` — карточки, удержанные сторожем моделей.

    Читает реестр ``data/state/<room>/model_guard.json`` через публичную
    ``model_guard.read_state``. Сбой чтения — пустой словарь: разметка вторична и
    не должна ломать страницу запроса.
    """
    room_id = str(room_id or "")
    if not cfg or not room_id:
        return {}
    try:
        try:
            from . import model_guard as guard          # пакетный импорт
        except ImportError:                             # pragma: no cover
            import model_guard as guard                   # type: ignore
        state = guard.read_state(cfg, room_id)
    except Exception:                                   # noqa: BLE001 - реестр вторичен
        return {}
    holds = state.get("holds") if isinstance(state, dict) else None
    if not isinstance(holds, dict):
        return {}
    return {str(k): v for k, v in holds.items() if isinstance(v, dict)}


def mark_system_pauses(cfg, room_id, nodes) -> int:
    """Проставить ``hold`` узлам, которые сторож остановил и снимет сам.

    Возвращает число размеченных узлов. Только чтение: ни карточка, ни реестр
    сторожа не меняются — это подпись для интерфейса и счётчиков.
    """
    holds = guard_holds(cfg, room_id)
    if not holds:
        return 0
    marked = 0
    for node in nodes or []:
        if not isinstance(node, dict):
            continue
        if str(node.get("status") or "") != "blocked":
            continue
        item = holds.get(str(node.get("id") or ""))
        if not isinstance(item, dict):
            continue
        # Запись в реестре сторожа бывает устаревшей: карточку потом остановил кто-то другой
        # (сторож зависаний, человек). Системной паузой считается только та, чья ТЕКУЩАЯ
        # причина - наша; иначе пауза ждёт человека и обязана иметь кнопки.
        if "модель не подтверждена" not in str(node.get("summary_md") or "").lower():
            continue
        node["hold"] = {"by": "guard", "auto": True,
                        "at": int(item.get("at") or 0),
                        "reason": str(item.get("reason") or SYSTEM_PAUSE_DEFAULT_REASON),
                        "label": SYSTEM_PAUSE_LABEL}
        marked += 1
    return marked


def mark_blocked_actions(nodes) -> int:
    """Проставить кнопки каждой заблокированной карточке (`node["actions"]`).

    Один список действий на сервер, интерфейс и проверку «без тупиков»: если у
    узла нет кнопок, `tools/check_dead_ends.py` это увидит. Системная пауза
    сторожа получает только «Снять паузу сейчас» — остальное сделает сторож.
    Карточка с диагнозом «исполнитель не запускается» вместо общих кнопок
    получает две честные: «Передать другому исполнителю» и «Повторить после
    исправления» (1.15.3).
    Возвращает число размеченных узлов.
    """
    marked = 0
    for node in nodes or []:
        if not isinstance(node, dict):
            continue
        if str(node.get("status") or "") != "blocked":
            continue
        if is_system_pause(node):
            node["actions"] = [{"id": "resume", "label": "Снять паузу сейчас", "kind": "system"}]
            node["needs_you"] = False
        elif isinstance(node.get("executor_not_starting"), dict):
            node["actions"] = [{"id": "reassign", "label": "Передать другому исполнителю"},
                               {"id": "retry_after_fix", "label": "Повторить после исправления"}]
            node["needs_you"] = True
        else:
            node["actions"] = [{"id": ident} for ident in BLOCKED_ACTIONS]
            node["needs_you"] = True
        marked += 1
    return marked


def _text_block_reason(*texts) -> str:
    """Короткая причина из текста карточки: предложение про «жду/нужно/подтверди»."""
    raw = " ".join(str(t or "").strip() for t in texts if str(t or "").strip())
    if not raw:
        return ""
    lines = [ln.strip("# ").strip() for ln in raw.splitlines() if ln.strip()]
    joined = " ".join(lines)
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", joined) if s.strip()]
    keyed = [s for s in sentences if re.search(
        r"(жду|ждёт|ждет|ждём|ждем|нужн|подтверд|«\s*да\s*»|\"да\")", s, re.I)]
    chosen = " ".join(keyed[:2]) if keyed else (sentences[0] if sentences else joined)
    chosen = " ".join(chosen.split())
    if len(chosen) > 260:
        chosen = chosen[:259].rstrip() + "…"
    return chosen


def _blocked_card_fields(title: str, instruction: str) -> dict:
    """Поля ответа заблокированной карточки: «Да/Нет/Свой ответ»."""
    text = (str(title or "") + " " + str(instruction or "")).lower()
    delete_like = ("удал" in text or ("worktree" in text and any(
        word in text for word in ("уборк", "влит", "списк", "копи"))))
    yes = "Да, удалять" if delete_like else "Да"
    return {"blocked_card": True, "yes_label": yes, "no_label": "Нет",
            "custom_answer": True}


def blocked_waiting(detail) -> list:
    """Заблокированные карточки, которые правда ждут человека (без пауз сторожа).

    Один источник числа и списка «ждёт вашего решения» по запросу: карточка без
    системной паузы. Возвращает ``[{id, title, assignee, actions, kind, card_id,
    instruction, who, done_button}]`` (W38 K5а — поля действия владельцу).
    """
    out = []
    if (detail or {}).get("accepted") or (detail or {}).get("archived"):
        return out                      # K1: принятая/архивная задача заморожена
    seen: set = set()
    limit_ids = {str(x.get("card_id") or "") for x in (detail or {}).get("limits") or []
                 if isinstance(x, dict) and x.get("card_id")}
    for node in (detail or {}).get("tree") or []:
        if not isinstance(node, dict):
            continue
        if str(node.get("status") or "") != "blocked" or is_system_pause(node):
            continue
        if node.get("supervision_closed"):
            continue                      # 1.16.0: закрыто надзором — владельцу не показываем
        cid = str(node.get("id") or "")
        if cid and cid in limit_ids:
            continue                      # по этой карточке уже есть плашка лимита
        if cid:
            seen.add(cid)
        diag = node.get("executor_not_starting") \
            if isinstance(node.get("executor_not_starting"), dict) else None
        if diag:
            reason = str(diag.get("reason") or "причина не распознана")
            what = str(diag.get("what_to_do") or "")
            title = str(diag.get("title") or "Исполнитель не запускается")
            instruction = ("Причина: %s. %s" % (reason, what)).strip()
            ready = [row for row in (diag.get("ready_profiles") or [])
                     if isinstance(row, dict) and row.get("profile")]
            row = {"id": cid, "title": title,
                   "assignee": str(diag.get("assignee") or node.get("assignee") or ""),
                   "actions": ["reassign", "retry_after_fix"], "kind": "action", "card_id": cid,
                   "instruction": instruction, "who": "owner", "done_button": False,
                   "custom_answer": False, "yes_label": "", "no_label": "",
                   "block_kind": "executor_not_starting",
                   "blocking": True,
                   "executor_not_starting": True,
                   "reason_kind": str(diag.get("kind") or "unknown"),
                   "reason": reason,
                   "exception": str(diag.get("exception") or ""),
                   "what_to_do": what,
                   "failures": int(diag.get("failures") or 0),
                   "limit": int(diag.get("limit") or 0),
                   "readiness": dict(diag.get("readiness") or {}),
                   "ready_profiles": ready}
            out.append(row)
            continue
        reason = str(node.get("last_failure_error") or "").strip()
        if not reason:
            reason = str(node.get("blocked_reason") or node.get("block_reason") or "").strip()
        if not reason:
            reason = _text_block_reason(node.get("summary_md") or "")
        block_kind = str(node.get("block_kind") or "needs_input")
        instruction = reason or ("Ответьте, что делать дальше — карточка продолжится." if
                                 ("input" in block_kind.lower() or "human" in block_kind.lower())
                                 else "Карточка остановлена — скажите, продолжать ли и что сделать.")
        title = str(node.get("title") or "")
        item = {"id": cid, "title": title,
                "assignee": str(node.get("assignee") or ""),
                "actions": [str((a or {}).get("id") or "") for a in (node.get("actions") or [])
                            if isinstance(a, dict)],
                "kind": "action", "card_id": cid,
                "instruction": instruction, "who": "owner", "done_button": True,
                "block_kind": block_kind}
        if isinstance(node.get("importance"), dict):
            item["importance"] = dict(node["importance"])
        item.update(_blocked_card_fields(title, instruction))
        out.append(item)
    # W38 крит-фикс: подзадачи проекта K2 (в т.ч. сироты) не входят в detail.tree,
    # но их блокировка тоже ждёт человека (иначе UAC/«да» на карточке проекта не видны).
    for item in (detail or {}).get("subtasks") or []:
        if not isinstance(item, dict):
            continue
        blocked = item.get("blocked")
        if not isinstance(blocked, dict):
            continue
        if item.get("supervision_closed"):
            continue                      # 1.16.0: закрыто надзором
        cid = str(item.get("id") or "")
        if not cid or cid in seen or cid in limit_ids:
            continue
        seen.add(cid)
        block_kind = str(blocked.get("kind") or "needs_input")
        reason = str(blocked.get("reason") or "").strip()
        instruction = reason or ("Ответьте, что делать дальше — карточка продолжится." if
                                 ("input" in block_kind.lower() or "human" in block_kind.lower())
                                 else "Карточка остановлена — скажите, продолжать ли и что сделать.")
        title = str(item.get("title") or "")
        row = {"id": cid, "title": title,
               "assignee": str(item.get("assignee") or ""),
               "actions": ["resume"], "kind": "action", "card_id": cid,
               "instruction": instruction, "who": "owner", "done_button": True,
               "block_kind": block_kind}
        if isinstance(item.get("importance"), dict):
            row["importance"] = dict(item["importance"])
        row.update(_blocked_card_fields(title, instruction))
        out.append(row)
    return out


__all__ = ["ITEM_STATES", "APPROVAL_STATES", "APPROVAL_EXTRA_STATES", "CLOSED_REASONS", "REASON_RU",
           "WAITING_ITEM_STATES", "CONSENT_STEP_KINDS", "consent_wait_s", "step_consent", "FINISHED_REQUESTS", "KINDS", "ACTION_LABELS",
           "ACTION_HINTS", "SECTIONS", "STALE_SCOPES",
           "SYSTEM_PAUSE_LABEL", "SYSTEM_PAUSE_DEFAULT_REASON",
           "BLOCKED_ACTIONS", "SYSTEM_PAUSE_ACTIONS",
           "AUTO_CLOSE_REQUESTS", "request_finished", "auto_closeable", "question_state", "decision_state", "step_state",
           "item_state", "needs_you", "closed_reason", "counts", "stale_open", "stage_hint",
           "decorate", "open_targets", "is_system_pause", "guard_holds", "mark_system_pauses",
           "mark_blocked_actions", "blocked_waiting"]
