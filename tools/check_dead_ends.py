#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Сторожевой обход «ждёт вас»: тупиков быть не должно (W26-D1, правило Михаила).

Зачем
-----
Михаил сформулировал правило (Requirements-Mikhail.md): всё, что приложение показывает
как «ждёт вашего решения», обязано иметь действие, которое реально что-то меняет.
Надпись «ждёт вашего решения» без единой кнопки — это тупик, а не вопрос. Второй
тупик — блокировка, которая висит `pending` у уже завершённой карточки: ждать её
некому.

Что проверяет
-------------
1. **у каждого пункта есть действие**: `approvals[]` со состоянием `pending` /
   `workaround` / `info` обязаны нести непустой список `actions[]` (кнопка, которая
   меняет состояние); пункты других видов с явным `actions: []` — тоже тупик;
2. **нет `pending` у завершённых карточек**: `card_state` в
   `done/archived/failed/cancelled` не может быть «ждёт решения»;
3. **счётчики честные**: `approvals_pending` не считает строки без действия,
   недоговорные блокировки и жёсткие запреты;
4. **надпись «ждёт вашего решения»** не стоит у строки без кнопок.

Режимы
------
    python tools/check_dead_ends.py --base http://127.0.0.1:8851
    python tools/check_dead_ends.py --base http://127.0.0.1:8851 --json out.json --quiet
    python tools/check_dead_ends.py --items dead_ends.json     # офлайн: массив approvals
    python tools/check_dead_ends.py --selftest                 # проверка самой проверки

Код возврата: 0 — тупиков нет, 1 — есть, 2 — не смог прочитать сервер/файл.

Публично: ``check_approval``, ``check_items``, ``check_detail``, ``walk``,
``selftest``, ``main``.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


try:  # Д86: локальные адреса — без системного прокси (build_opener(ProxyHandler({})))
    from local_http import urlopen
except ImportError:  # импорт как tools.<имя>
    from tools.local_http import urlopen

#: Статусы карточки, в которых ждать блокировку некому (как в ``server/approvals.py``).
CLOSED_CARDS = ("done", "archived", "failed", "cancelled")
#: Состояния строки разрешения, которые ещё не решены человеком.
UNDECIDED = ("pending", "workaround", "info")
#: Сколько запросов обходим по умолчанию (страховка от огромной комнаты).
MAX_REQUESTS = 120
#: Строки, которые обязаны иметь действие.
WAITING_TEXT = "ждёт вашего решения"


#: Состояния пункта по контракту W27 §1 (вопрос / решение / шаг).
ITEM_STATES = ("open", "answered", "accepted", "rejected", "dismissed", "done")
#: Вопрос дополнительно знает `postponed` — «Отложить» (W30-A §1): человек увидел
#: вопрос и просит вернуться позже. Это НЕ ответ и НЕ снятие: пункт не входит в
#: счётчики сейчас, но остаётся открытым и обязан иметь кнопку «Вернуть»
#: (`restore`) — иначе «Отложить» превращается в чёрную дыру.
QUESTION_STATES = ITEM_STATES + ("postponed",)
#: Состояния разрешения (§1). ``workaround``/``hint_agent`` — старые сборки W26.
APPROVAL_STATES = ("pending", "granted_once", "granted_always", "denied", "expired",
                   "closed", "dismissed", "workaround", "info", "hinted", "trusted")
#: Шаг дополнительно знает ``cancelled`` («снят по вашему ответу»).
STEP_STATES = ITEM_STATES + ("cancelled",)
#: Разделы запроса с пунктами «ждёт вас»: (ключ, вид, допустимые состояния).
ITEM_SECTIONS = (("open_questions", "question", QUESTION_STATES), ("questions", "question", QUESTION_STATES),
                 ("decisions", "decision", ITEM_STATES), ("next_steps", "step", STEP_STATES))
#: Ключи серверного счётчика запроса (§1).
COUNTER_KEYS = ("questions", "decisions", "approvals", "steps", "total")


def _actions(item: dict) -> list:
    """Кнопки пункта: ``actions[]`` / ``action`` / ``options[]`` — что найдётся."""
    for key in ("actions", "action", "buttons", "options"):
        value = item.get(key)
        if isinstance(value, list) and [v for v in value if v]:
            return value
        if isinstance(value, dict) and value:
            return [value]
        if isinstance(value, str) and value.strip():
            return [value]
    return []


def _action_ids(item: dict) -> list:
    """Имена кнопок пункта (``actions[]``/``options[]``) — то, что нажимает человек."""
    return [str((a or {}).get("id") or "") if isinstance(a, dict) else str(a or "")
            for a in _actions(item or {})]


def check_approval(item: dict) -> list[str]:
    """Проблемы одной строки ``approvals[]`` (пустой список — тупика нет)."""
    if not isinstance(item, dict):
        return []
    state = str(item.get("state") or "")
    mode = str(item.get("mode") or "")
    card = str(item.get("card_state") or "")
    actions = _actions(item)
    out: list[str] = []
    if not mode:
        # старая сборка без `mode`: считаем по `grantable`/`floor`
        mode = "floor" if item.get("floor") else ("grant" if item.get("grantable") else "workaround")
    if state == "pending" and not actions:
        out.append("тупик: состояние «ждёт вашего решения», а действий нет")
    if state == "pending" and card in CLOSED_CARDS:
        out.append("pending у завершённой карточки «%s»: ждать блокировку некому" % (card,))
    if mode == "floor" and state == "pending":
        out.append("жёсткий запрет Hermes показан как «ждёт вашего решения»")
    if mode == "workaround" and state == "pending":
        out.append("недоговорная блокировка показана как «ждёт вашего решения»")
    if state in UNDECIDED and mode in ("workaround", "floor") and not actions:
        out.append("нет действия: «%s» без единой кнопки" % (mode,))
    note = str(item.get("note") or "")
    if WAITING_TEXT in note and not actions:
        out.append("надпись «%s» у строки без кнопок" % WAITING_TEXT)
    return out


def check_items(items, request_id: str = "", card_state: str = "") -> list[dict]:
    """Проблемы массива ``approvals[]`` (офлайн-режим и тесты)."""
    problems: list[dict] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        for text in check_approval(item):
            problems.append({"request_id": str(request_id or item.get("root_id") or ""),
                             "kind": "approval", "id": str(item.get("id") or ""),
                             "card_state": str(item.get("card_state") or card_state or ""),
                             "why": text,
                             "text": str(item.get("description") or item.get("command") or "")[:160]})
    return problems


def _generic(kind: str, items, request_id: str) -> list[dict]:
    """Пункты других видов: если список кнопок задан явно и пуст — это тупик."""
    problems: list[dict] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        if "actions" not in item:
            continue                      # кнопки рисует интерфейс по типу пункта
        if _actions(item):
            continue
        problems.append({"request_id": request_id, "kind": kind,
                         "id": str(item.get("id") or ""), "card_state": "",
                         "why": "пункт ждёт человека, а действий у него нет",
                         "text": str(item.get("text") or "")[:160]})
    return problems


def _consent_and_block_problems(detail: dict, rid: str) -> list[dict]:
    """1.15.2: блок «Вопросы и одобрения» — у каждого пункта действие, согласие закрывает.

    Проверяем, не ослабляя прежние:
    * согласие/автоподтверждение/дубль/непонятное не могут остаться ``needs_you``;
    * у каждого ждущего пункта блока есть рабочее действие: у вопроса — предложенные
      ответы/варианты (или actions), у шага/решения/разрешения — ``actions``;
    * у строки «Принято, передано руководителю» есть кнопка «Вернуть» (``undo``).
    """
    problems: list[dict] = []
    if _is_frozen(detail):
        return problems
    for kind, key in (("step", "next_steps"), ("decision", "decisions")):
        for item in detail.get(key) or []:
            if not isinstance(item, dict):
                continue
            state = str(item.get("state") or "").lower()
            closed = bool(item.get("auto_confirmed") or item.get("auto_closed_by")
                          or item.get("gate_duplicate") or item.get("gate_unclear"))
            if kind == "step" and state in ("answered", "accepted"):
                closed = True
            if kind == "decision" and str(item.get("status") or "").lower() == "accepted" \
                    and str(item.get("answer_action") or "").lower() == "accept":
                closed = True
            if closed and item.get("needs_you"):
                problems.append({"request_id": rid, "kind": "consent", "id": str(item.get("id") or ""),
                                 "card_state": "",
                                 "why": "согласие/одобрение не закрыло пункт: needs_you остался true",
                                 "text": str(item.get("text") or "")[:160]})
    for item in detail.get("approvals") or []:
        if isinstance(item, dict) and item.get("auto_confirmed") and item.get("needs_you"):
            problems.append({"request_id": rid, "kind": "consent", "id": str(item.get("id") or ""),
                             "card_state": "",
                             "why": "автоподтверждённое разрешение осталось needs_you",
                             "text": str(item.get("description") or "")[:160]})
    seen: set = set()
    for key, kind in (("open_questions", "question"), ("questions", "question"),
                      ("decisions", "decision"), ("next_steps", "step")):
        for item in detail.get(key) or []:
            if not isinstance(item, dict) or not item.get("needs_you"):
                continue
            ident = str(item.get("id") or "")
            if ident and (kind, ident) in seen:
                continue
            if ident:
                seen.add((kind, ident))
            if kind == "question":
                has_action = bool(item.get("proposed_answers") or item.get("options")
                                  or _actions(item))
            else:
                has_action = bool(_actions(item))
            if not has_action:
                problems.append({"request_id": rid, "kind": "dead_end", "id": ident,
                                 "card_state": "",
                                 "why": "пункт блока «Вопросы и одобрения» без рабочего действия",
                                 "text": str(item.get("text") or item.get("description") or "")[:160]})
    for row in detail.get("consent_items") or []:
        if not isinstance(row, dict):
            continue
        undo = row.get("undo")
        ok = (isinstance(undo, dict) and undo.get("action") == "consent_undo"
              and isinstance(undo.get("target"), dict) and undo["target"].get("id"))
        if not ok:
            problems.append({"request_id": rid, "kind": "consent", "id": str(row.get("id") or ""),
                             "card_state": "",
                             "why": "строка «Принято, передано руководителю» без кнопки «Вернуть»",
                             "text": str(row.get("title") or "")[:160]})
    return problems


def check_detail(detail: dict, request_id: str = "") -> list[dict]:
    """Проблемы одного запроса: ``approvals[]``, счётчики, вопросы/решения/шаги."""
    if not isinstance(detail, dict):
        return []
    rid = str(request_id or detail.get("id") or "")
    problems = check_items(detail.get("approvals") or [], rid)
    for kind, key in (("question", "questions"), ("question", "open_questions"),
                      ("decision", "decisions"), ("step", "next_steps")):
        problems += _generic(kind, detail.get(key) or [], rid)
    items = [item for item in (detail.get("approvals") or []) if isinstance(item, dict)]
    waiting = [item for item in items
               if item.get("state") == "pending" and _actions(item)]
    counted = detail.get("approvals_pending")
    if isinstance(counted, int) and counted > len(waiting):
        problems.append({"request_id": rid, "kind": "counter", "id": "",
                         "card_state": "", "why": "счётчик «%d» больше числа строк с действием "
                                                  "(%d) — считает недоговорное" % (counted, len(waiting)),
                         "text": ""})
    if detail.get("needs_you") and not waiting and not _generic_any(detail):
        problems.append({"request_id": rid, "kind": "counter", "id": "", "card_state": "",
                         "why": "карточка «нужен ваш ответ», а решать нечего", "text": ""})
    problems += _state_problems(detail, rid)
    problems += _counter_problems(detail, rid)
    # W29-P2: заблокированная карточка — такой же пункт «ждёт вас»: кнопка обязана быть.
    problems += check_blocked_cards(detail, rid)
    # 1.15.2: блок «Вопросы и одобрения» — действие у каждого пункта, согласие закрывает.
    problems += _consent_and_block_problems(detail, rid)
    # 1.15.3: исполнитель каждой открытой карточки готов (нужные навыки на месте).
    problems += check_readiness(detail, rid)
    # 1.16.0: остановившаяся карточка > порога — с объяснением или записью надзора.
    problems += check_supervision(detail, rid)
    return problems


#: 1.16.0: статусы «карточка стоит» для проверки надзора.
SUPERVISION_STOPS = ("blocked", "failed", "crashed", "timed_out", "rate_limited", "gave_up")
SUPERVISION_STALE_S = 900


def check_supervision(detail: dict, request_id: str = "") -> list[dict]:
    """1.16.0: нет карточки, которая стоит > порога без объяснения и без записи надзора.

    Карточка «стоит» — blocked / failed / crashed / timed_out / rate_limited.
    Объяснение — видимая причина или действие у карточки (`executor_not_starting`,
    `blocked_reason`, `instruction`, `last_failure_error`, текст сводки, кнопки).
    Запись надзора — карточка в `detail.supervision.items[]` или в
    `detail.supervision.closed[]` (её разобрал или закрыл надзор). Если нет ни
    объяснения, ни записи надзора и карточка стоит дольше порога — находка.
    Замороженные задачи (принята/архив) не проверяются.
    """
    problems: list[dict] = []
    if not isinstance(detail, dict) or _is_frozen(detail):
        return problems
    rid = str(request_id or detail.get("id") or "")
    sup = detail.get("supervision") if isinstance(detail.get("supervision"), dict) else {}
    if sup.get("enabled") is False or sup.get("active") is False:
        return problems                       # надзор выключен (замри/всё выполнено)
    threshold = int(sup.get("stale_after_s") or SUPERVISION_STALE_S)
    now = int(sup.get("now") or time.time())
    recorded: set = set()
    for item in sup.get("items") or []:
        if isinstance(item, dict) and item.get("card_id"):
            recorded.add(str(item.get("card_id")))
    for item in sup.get("closed") or []:
        if isinstance(item, dict):
            cid = str(item.get("card_id") or item.get("id") or "")
            if cid:
                recorded.add(cid)
    cards = []
    for node in detail.get("tree") or []:
        if isinstance(node, dict):
            cards.append(node)
    for sub in detail.get("subtasks") or []:
        if isinstance(sub, dict):
            cards.append(sub)
    seen: set = set()
    for card in cards:
        cid = str(card.get("id") or "")
        if not cid or cid in seen:
            continue
        seen.add(cid)
        status = str(card.get("status") or "").strip().lower()
        if status not in SUPERVISION_STOPS:
            continue
        if card.get("supervision_closed") or cid in recorded:
            continue
        # Возраст остановки: started_at / created_at / updated_at / at.
        stamp = 0
        for key in ("started_at", "created_at", "updated_at", "at", "since"):
            value = card.get(key)
            try:
                stamp = max(stamp, int(value or 0))
            except (TypeError, ValueError):
                continue
            if stamp:
                break
        if not stamp or now - stamp < threshold:
            continue
        explained = bool(
            card.get("executor_not_starting")
            or str(card.get("blocked_reason") or card.get("block_reason") or "").strip()
            or str(card.get("instruction") or "").strip()
            or str(card.get("last_failure_error") or "").strip()
            or str(card.get("summary_md") or "").strip()
            or [a for a in (card.get("actions") or []) if isinstance(a, dict)])
        if explained:
            continue
        problems.append({"request_id": rid, "kind": "supervision", "id": cid,
                         "card_state": status,
                         "why": "карточка стоит дольше %d мин без объяснения и без записи "
                                "надзора — непонятно, кто и почему её разбирает" % (threshold // 60),
                         "text": str(card.get("title") or "")[:160]})
    return problems


def _state_problems(detail: dict, rid: str) -> list[dict]:
    """Пункт с состоянием не по словарю §1 — интерфейс нарисует его как «ждёт»."""
    problems: list[dict] = []
    seen: set = set()
    for key, kind, allowed in ITEM_SECTIONS:
        for item in detail.get(key) or []:
            if not isinstance(item, dict):
                continue
            ident = str(item.get("id") or "")
            if ident and (kind, ident) in seen:
                continue
            if ident:
                seen.add((kind, ident))
            state = item.get("state")
            if state is None:
                continue                      # старая сборка: состояние ещё не размечено
            if str(state) not in allowed:
                problems.append({"request_id": rid, "kind": "state", "id": ident,
                                 "card_state": "",
                                 "why": "состояние «%s» вне словаря §1 (%s)"
                                        % (state, ", ".join(allowed)),
                                 "text": str(item.get("text") or "")[:160]})
            elif str(state) == "open" and item.get("needs_you") and not _actions(item):
                problems.append({"request_id": rid, "kind": "dead_end", "id": ident,
                                 "card_state": "",
                                 "why": "открытый пункт «ждёт вас», а действия нет",
                                 "text": str(item.get("text") or "")[:160]})
            elif str(state) == "postponed" and "restore" not in _action_ids(item):
                # «Отложить» без «Вернуть» — чёрная дыра: пункт ушёл из счётчиков,
                # и вернуть его человеку нечем (правило «без тупиков»).
                problems.append({"request_id": rid, "kind": "dead_end", "id": ident,
                                 "card_state": "",
                                 "why": "отложенный вопрос без кнопки «Вернуть»: "
                                        "пункт нигде не ждёт и вернуться не может",
                                 "text": str(item.get("text") or "")[:160]})
    return problems


def _is_frozen(detail: dict) -> bool:
    """Задача заморожена (принята/в архиве) — её пункты ждать некому (W30-D1)."""
    return bool((detail or {}).get("accepted") or (detail or {}).get("archived"))


#: Статусы карточки, при которых она уже не «висит открытой» (1.15.3).
READINESS_CLOSED = ("done", "archived", "cancelled", "accepted", "done_system")


def check_readiness(detail: dict, request_id: str = "") -> list[dict]:
    """1.15.3: каждый исполнитель открытой карточки обязан быть готов (``readiness.ok``).

    Готовность считает сервер по навыкам профиля Hermes (``sdlc-review`` +
    ``tasks.skills``) и отдаёт картой ``detail["executor_readiness"]``. Если
    карты нет (старый сервер/старая фикстура) — проверка молчит, другие
    проверки не ослабляются. Также проверяется пункт «исполнитель не
    запускается» в ``blocked_waiting``: у него есть причина и две кнопки
    (``reassign`` / ``retry_after_fix``), а кнопки «Да/Сделано» нет.
    """
    problems: list[dict] = []
    if not isinstance(detail, dict) or _is_frozen(detail):
        return problems
    rid = str(request_id or detail.get("id") or "")
    map_ready = detail.get("executor_readiness")
    if not isinstance(map_ready, dict):
        map_ready = {}
    cards: list = []
    for node in detail.get("tree") or []:
        if isinstance(node, dict):
            cards.append(node)
    for sub in detail.get("subtasks") or []:
        if isinstance(sub, dict):
            cards.append(sub)
    seen: set = set()
    for card in cards:
        if card.get("supervision_closed"):
            continue                      # 1.16.0: закрыто надзором — не ждёт человека
        status = str(card.get("status") or "").strip().lower()
        if status in READINESS_CLOSED:
            continue
        assignee = str(card.get("assignee") or "").strip()
        if not assignee:
            continue
        info = map_ready.get(assignee)
        if not isinstance(info, dict):
            info = card.get("readiness") if isinstance(card.get("readiness"), dict) else None
        if not isinstance(info, dict):
            continue                      # нет данных о готовности — старые данные
        if info.get("ok") is True:
            continue
        missing = [str(x) for x in (info.get("missing") or []) if str(x).strip()]
        key = (assignee, tuple(missing))
        if key in seen:
            continue
        seen.add(key)
        problems.append({"request_id": rid, "kind": "readiness", "id": assignee,
                         "card_state": status, "card_id": str(card.get("id") or ""),
                         "why": "исполнитель «%s» на открытой карточке не готов: нет навыка %s"
                                % (assignee, ", ".join(missing) or "?"),
                         "text": str(card.get("title") or "")[:160]})
    for item in (detail.get("blocked_waiting") or []):
        if not isinstance(item, dict) or not item.get("executor_not_starting"):
            continue
        ident = str(item.get("card_id") or item.get("id") or "")
        actions = _action_ids(item)
        if "retry_after_fix" not in actions:
            problems.append({"request_id": rid, "kind": "dead_end", "id": ident,
                             "card_state": "blocked",
                             "why": "у пункта «исполнитель не запускается» нет кнопки "
                                    "«Повторить после исправления»",
                             "text": str(item.get("title") or "")[:160]})
        if not isinstance(item.get("actions"), (list, tuple)) or \
                not any((isinstance(a, dict) and a.get("id") == "reassign")
                        or str(a) == "reassign" for a in item.get("actions") or []):
            problems.append({"request_id": rid, "kind": "dead_end", "id": ident,
                             "card_state": "blocked",
                             "why": "у пункта «исполнитель не запускается» нет кнопки "
                                    "«Передать другому исполнителю»",
                             "text": str(item.get("title") or "")[:160]})
        if item.get("done_button") is True:
            problems.append({"request_id": rid, "kind": "dead_end", "id": ident,
                             "card_state": "blocked",
                             "why": "у пункта «исполнитель не запускается» осталась кнопка "
                                    "«Да/Сделано» (она повторяет цикл падений)",
                             "text": str(item.get("title") or "")[:160]})
        if not str(item.get("reason") or "").strip():
            problems.append({"request_id": rid, "kind": "state", "id": ident,
                             "card_state": "blocked",
                             "why": "пункт «исполнитель не запускается» без причины",
                             "text": str(item.get("title") or "")[:160]})
    return problems


def _blocked_subtasks(detail: dict) -> list[dict]:
    """Записи ``subtasks[]`` с блокировкой (W38 K2: сироты вне ``tree``)."""
    out: list[dict] = []
    for item in (detail or {}).get("subtasks") or []:
        if isinstance(item, dict) and isinstance(item.get("blocked"), dict) \
                and str(item.get("id") or ""):
            out.append(item)
    return out


def _limit_items(detail: dict) -> list[dict]:
    """Пункты остановки по лимиту (W38 K5, ``kind: limit``)."""
    return [item for item in (detail or {}).get("limits") or [] if isinstance(item, dict)]


def _limit_card_ids(detail: dict) -> set:
    """id карточек, по которым уже есть плашка лимита (их не дублирует blocked)."""
    return {str(item.get("card_id") or "") for item in _limit_items(detail)
            if item.get("card_id")}


def _counter_problems(detail: dict, rid: str) -> list[dict]:
    """`needs_you_count` должен совпадать с числом пунктов, которые правда ждут (§1).

    W31-FIX4: в наборе — и заблокированные карточки (`blocked`), тот же список, что
    в правой колонке и на доске. W38: тот же набор — из дерева, подзадач проекта
    (K2, в т.ч. сироты) и плашек лимитов (K5); у принятой/архивной задачи — 0.
    """
    counter = detail.get("needs_you_count")
    if not isinstance(counter, dict):
        return []
    problems: list[dict] = []
    missing = [key for key in COUNTER_KEYS if key not in counter]
    if missing:
        problems.append({"request_id": rid, "kind": "counter", "id": "", "card_state": "",
                         "why": "в счётчике нет полей: %s" % ", ".join(missing), "text": ""})
        return problems
    actual = {"questions": 0, "decisions": 0, "approvals": 0, "steps": 0, "blocked": 0}
    seen: set = set()
    for key, kind, _allowed in ITEM_SECTIONS:
        group = {"question": "questions", "decision": "decisions", "step": "steps"}[kind]
        for item in detail.get(key) or []:
            if not isinstance(item, dict) or not item.get("needs_you"):
                continue
            ident = str(item.get("id") or "")
            if ident and (kind, ident) in seen:
                continue
            if ident:
                seen.add((kind, ident))
            actual[group] += 1
    for item in detail.get("approvals") or []:
        if isinstance(item, dict) and item.get("needs_you"):
            actual["approvals"] += 1
    # Заблокированные карточки — один набор из дерева, подзадач проекта и лимитов
    # (W38 K2/K5). Системные паузы сторожа не ждут человека; у замороженной
    # задачи (принята/архив) не ждёт ни одна.
    if not _is_frozen(detail):
        blocked_ids: set = set()
        for node in _blocked_cards(detail):
            if is_system_pause(node):
                continue
            ident = str(node.get("id") or "")
            if ident:
                blocked_ids.add(ident)
        for sub in _blocked_subtasks(detail):
            ident = str(sub.get("id") or "")
            if ident:
                blocked_ids.add(ident)
        for item in _limit_items(detail):
            ident = str(item.get("card_id") or item.get("id") or "")
            if ident:
                blocked_ids.add(ident)
        actual["blocked"] = len(blocked_ids)
    for key in ("questions", "decisions", "approvals", "steps"):
        if counter.get(key) != actual[key]:
            problems.append({"request_id": rid, "kind": "counter", "id": "", "card_state": "",
                             "why": "счётчик «%s»=%s, а пунктов с действием %d"
                                    % (key, counter.get(key), actual[key]), "text": ""})
    if "blocked" in counter and counter.get("blocked") != actual["blocked"]:
        problems.append({"request_id": rid, "kind": "counter", "id": "", "card_state": "",
                         "why": "счётчик «blocked»=%s, а заблокированных карточек с действием %d"
                                % (counter.get("blocked"), actual["blocked"]), "text": ""})
    total = sum(actual.values())
    if counter.get("total") != total:
        problems.append({"request_id": rid, "kind": "counter", "id": "", "card_state": "",
                         "why": "итог счётчика «%s» не равен числу пунктов с действием (%d)"
                                % (counter.get("total"), total), "text": ""})
    return problems


def _blocked_cards(detail: dict) -> list[dict]:
    """Узлы дерева, которые стоят в `blocked` (все — и системные паузы тоже)."""
    out = []
    for node in detail.get("tree") or []:
        if not isinstance(node, dict):
            continue
        if str(node.get("status") or "") != "blocked":
            continue
        out.append(node)
    return out


def is_system_pause(node: dict) -> bool:
    """Системная пауза сторожа моделей (`hold.by = guard`) — снимается сама."""
    hold = (node or {}).get("hold")
    if not isinstance(hold, dict):
        return False
    return hold.get("by") == "guard" or hold.get("auto") is True


def check_blocked_cards(detail: dict, request_id: str = "") -> list[dict]:
    """W29-P2: каждая `blocked`-карточка обязана иметь кнопку, а число — совпадать.

    Два правила (их сформулировал руководитель): «пункт, ждущий человека, всегда
    имеет рабочую кнопку» и «число в счётчике = число пунктов в списке». Заблокированная
    карточка — такой же пункт: раньше она считалась в «1 задача ждёт вашего решения»,
    но не показывалась нигде, а в правой колонке была ссылка на пустую вкладку.

    W38 K2/K5: тот же пункт бывает подзадачей проекта (сиротой вне `tree`) и
    плашкой лимита (`kind: limit`). Их списки — `blocked_waiting[]` и `limits[]`.

    Что проверяется:

    * у узла `status == "blocked"` (дерево, не системная пауза) есть непустой `actions[]`;
    * у обычной карточки среди кнопок есть «дать указание» (`instruct`) — без неё
      человек не может сказать, что делать дальше;
    * у системной паузы сторожа есть «снять сейчас» (`resume`);
    * у заблокированной подзадачи проекта (вне `tree`) есть рабочее действие
      «Сделано» (`done_button` + `card_id`) в `blocked_waiting[]`;
    * у пункта лимита (`limits[]`) есть карточка и действие «Сменить модель»
      (`change_model`);
    * `needs_you_blocked` (серверное число) равно числу карточек без системной паузы;
    * `blocked_waiting[]`, если он есть, совпадает с этими карточками по id;
    * у замороженной задачи (принята/в архиве) заблокированные карточки не ждут
      человека: ни флага/кнопок, ни списка, ни счётчика.
    """
    rid = str(request_id or (detail or {}).get("id") or "")
    problems: list[dict] = []
    if not isinstance(detail, dict):
        return problems
    cards = _blocked_cards(detail)
    subs = _blocked_subtasks(detail)
    limits = _limit_items(detail)
    limit_ids = _limit_card_ids(detail)
    listed = detail.get("blocked_waiting")
    frozen = _is_frozen(detail)
    if frozen:
        for node in cards:
            ident = str(node.get("id") or "")
            if node.get("needs_you") or _actions(node):
                problems.append({"request_id": rid, "kind": "blocked", "id": ident,
                                 "card_state": "blocked",
                                 "why": "задача принята или в архиве — заморожена, "
                                        "а заблокированная карточка всё ещё предлагает действие",
                                 "text": str(node.get("title") or "")[:160]})
        for item in limits:
            problems.append({"request_id": rid, "kind": "limit",
                             "id": str(item.get("id") or ""), "card_state": "",
                             "why": "у замороженной задачи пункт лимита не должен ждать",
                             "text": str(item.get("title") or item.get("text") or "")[:160]})
        counted = detail.get("needs_you_blocked")
        if isinstance(counted, int) and counted != 0:
            problems.append({"request_id": rid, "kind": "blocked-counter", "id": "",
                             "card_state": "",
                             "why": "число заблокированных карточек «%d», а задача заморожена (0)"
                                    % (counted,), "text": ""})
        if isinstance(listed, list) and listed:
            problems.append({"request_id": rid, "kind": "blocked-counter", "id": "",
                             "card_state": "",
                             "why": "список «ждёт решения» (%d) у замороженной задачи должен быть пуст"
                                    % (len(listed),), "text": ""})
        return problems

    # Дерево: у каждой blocked-карточки — кнопки (кроме системных пауз — у них resume).
    for node in cards:
        ident = str(node.get("id") or "")
        actions = [str((a or {}).get("id") or "") for a in (node.get("actions") or [])
                   if isinstance(a, dict)]
        actions = [a for a in actions if a]
        if node.get("supervision_closed"):
            # 1.16.0: закрыто надзором — не ждёт владельца, но обязана иметь «Вернуть».
            if "supervision_restore" not in actions:
                problems.append({"request_id": rid, "kind": "supervision", "id": ident,
                                 "card_state": "blocked",
                                 "why": "карточка закрыта надзором, но без кнопки «Вернуть» — тупик",
                                 "text": str(node.get("title") or "")[:160]})
            continue
        system = is_system_pause(node)
        if not actions:
            problems.append({"request_id": rid, "kind": "blocked", "id": ident,
                             "card_state": "blocked",
                             "why": "заблокированная карточка без единой кнопки: тупик",
                             "text": str(node.get("title") or "")[:160]})
            continue
        if system and "resume" not in actions:
            problems.append({"request_id": rid, "kind": "blocked", "id": ident,
                             "card_state": "blocked",
                             "why": "системная пауза сторожа без кнопки «Снять паузу сейчас»",
                             "text": str(node.get("title") or "")[:160]})
        if not system and isinstance(node.get("executor_not_starting"), dict):
            if "reassign" not in actions or "retry_after_fix" not in actions:
                problems.append({"request_id": rid, "kind": "blocked", "id": ident,
                                 "card_state": "blocked",
                                 "why": "у карточки «исполнитель не запускается» нет пары кнопок "
                                        "«Передать другому исполнителю» и «Повторить после исправления»",
                                 "text": str(node.get("title") or "")[:160]})
        elif not system and "instruct" not in actions:
            problems.append({"request_id": rid, "kind": "blocked", "id": ident,
                             "card_state": "blocked",
                             "why": "нет кнопки «Дать указание / ответить» — карточку нечем двинуть",
                             "text": str(node.get("title") or "")[:160]})

    # Ожидающие blocked-карточки: дерево (без пауз) + подзадачи проекта (вне дерева),
    # кроме карточек, уже показанных плашкой лимита.
    tree_ids = {str(node.get("id") or "") for node in cards}
    waiting_ids: list[str] = []
    for node in cards:
        ident = str(node.get("id") or "")
        if is_system_pause(node) or node.get("supervision_closed") or ident in limit_ids:
            continue
        if ident not in waiting_ids:
            waiting_ids.append(ident)
    waiting_sub: list[str] = []
    for sub in subs:
        ident = str(sub.get("id") or "")
        if (not ident or ident in tree_ids or ident in limit_ids
                or sub.get("supervision_closed")):
            continue
        if ident not in waiting_ids:
            waiting_ids.append(ident)
        waiting_sub.append(ident)

    # Подзадача проекта (K2, сирота вне дерева): действие «Сделано» (unblock)
    # приходит в `blocked_waiting[]` полями `done_button` и `card_id`.
    listed_map: dict = {}
    if isinstance(listed, list):
        for card in listed:
            if not isinstance(card, dict):
                continue
            cid = str(card.get("card_id") or card.get("id") or "")
            if cid and cid not in listed_map:
                listed_map[cid] = card
    for ident in waiting_sub:
        card = listed_map.get(ident)
        has_action = bool(card) and (
            card.get("done_button") is True or bool(_actions(card))
        ) and str(card.get("card_id") or card.get("id") or "") == ident
        if not has_action:
            sub = next((s for s in subs if str(s.get("id") or "") == ident), {})
            problems.append({"request_id": rid, "kind": "action", "id": ident,
                             "card_state": "blocked",
                             "why": "заблокированная подзадача без действия «Сделано»: тупик",
                             "text": str(sub.get("title") or "")[:160]})

    # Лимит (K5): обязательна плашка с карточкой и кнопкой «Сменить модель».
    for item in limits:
        ident = str(item.get("id") or "")
        card_id = str(item.get("card_id") or "")
        text = str(item.get("title") or item.get("text") or "")[:160]
        if not card_id:
            problems.append({"request_id": rid, "kind": "limit", "id": ident, "card_state": "",
                             "why": "пункт лимита без карточки — «Сменить модель» нажать не на что",
                             "text": text})
            continue
        if item.get("change_model") is not True and not _actions(item):
            problems.append({"request_id": rid, "kind": "limit", "id": ident, "card_state": "",
                             "why": "пункт лимита без действия «Сменить модель»: тупик",
                             "text": text})

    counted = detail.get("needs_you_blocked")
    if isinstance(counted, int) and counted != len(waiting_ids):
        problems.append({"request_id": rid, "kind": "blocked-counter", "id": "", "card_state": "",
                         "why": "число заблокированных карточек «%d», а в списке %d"
                                % (counted, len(waiting_ids)), "text": ""})
    if isinstance(listed, list):
        ids_list = [str((c or {}).get("id") or (c or {}).get("card_id") or "")
                    for c in listed if isinstance(c, dict)]
        if ids_list != waiting_ids:
            problems.append({"request_id": rid, "kind": "blocked-counter", "id": "", "card_state": "",
                             "why": "список «ждёт решения» (%d) не совпадает с заблокированными карточками (%d)"
                                    % (len(ids_list), len(waiting_ids)), "text": ""})
    return problems


def _generic_any(detail: dict) -> bool:
    """Есть ли у запроса другие пункты, которые правда ждут человека.

    W31-FIX4: заблокированная карточка — такой же пункт «ждёт вас» («Продолжить» /
    «Дать указание»), как вопрос или разрешение: без неё проверка объявляла тупиком
    задачу, у которой все вопросы отвечены, а корень стоит заблокированным, хотя
    человеку есть что нажать. Системная пауза сторожа (``hold``) ждёт не человека —
    её не считаем.
    """
    for key in ("questions", "open_questions", "decisions", "next_steps"):
        for item in detail.get(key) or []:
            if not isinstance(item, dict):
                continue
            if key in ("questions", "open_questions"):
                if (item.get("for") or "mikhail") == "mikhail" and item.get("needs_answer"):
                    return True
            elif key == "decisions":
                if item.get("open") is not False:
                    return True
            elif not item.get("done") and not item.get("cancelled_by_answer"):
                return True
    for node in detail.get("tree") or []:
        if not isinstance(node, dict) or str(node.get("status") or "") != "blocked":
            continue
        if is_system_pause(node):
            continue
        if _actions(node):
            return True
    return False


# ---------------------------------------------------------------- HTTP-обход

def _get(base: str, path: str, timeout: float = 20.0) -> dict:
    url = base.rstrip("/") + path
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urlopen(request, timeout=timeout) as response:   # noqa: S310 - локальный сервер
        payload = json.loads(response.read().decode("utf-8", "replace") or "{}")
    return payload if isinstance(payload, dict) else {}


def _post(base: str, path: str, body: dict, timeout: float = 20.0) -> tuple:
    """POST на живой сервер: ``(код, тело)``. Ошибка — кодом и телом, не исключением.

    Нужен кнопкам «без тупиков» (W28-B): нажатие обязано либо изменить состояние
    (200), либо честно сказать, почему нет (4xx с причиной).
    """
    url = base.rstrip("/") + path
    data = json.dumps(body or {}, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(url, data=data, method="POST",
                                     headers={"Content-Type": "application/json",
                                              "Accept": "application/json"})
    try:
        with urlopen(request, timeout=timeout) as response:  # noqa: S310 - локальный сервер
            raw = response.read().decode("utf-8", "replace") or "{}"
            payload = json.loads(raw)
            return response.status, payload if isinstance(payload, dict) else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace") or "{}"
        try:
            payload = json.loads(raw)
        except ValueError:
            payload = {"raw": raw[:400]}
        return exc.code, payload if isinstance(payload, dict) else {}


def walk(base: str, room: str = "", limit: int = MAX_REQUESTS, timeout: float = 20.0,
         verbose: bool = False, log=None) -> dict:
    """Обойти «ждёт вас» на живом сервере и вернуть отчёт ``{problems, checked, …}``."""
    log = log or (lambda text: None)
    started = time.time()
    rooms = _get(base, "/api/rooms", timeout).get("rooms") or []
    rooms = [r for r in rooms if isinstance(r, dict) and r.get("id")]
    if room:
        rooms = [r for r in rooms if str(r.get("id")) == room]
    report = {"base": base, "rooms": [], "checked": 0, "approvals": 0,
              "problems": [], "at": int(started), "ms": 0, "errors": []}
    for row in rooms:
        room_id = str(row.get("id"))
        entry = {"room": room_id, "request_id": str(row.get("title") or room_id),
                 "requests": 0, "approvals": 0, "problems": 0}
        try:
            items = _get(base, "/api/rooms/%s/requests?limit=100" % room_id, timeout).get("items") or []
        except (urllib.error.URLError, OSError, ValueError) as exc:
            entry["error"] = str(exc)[:160]
            report["errors"].append({"room": room_id, "why": str(exc)[:160]})
            report["rooms"].append(entry)
            continue
        for summary in items:
            if not isinstance(summary, dict) or not summary.get("id"):
                continue
            if report["checked"] >= max(1, int(limit)):
                break
            if not summary.get("needs_you"):
                continue                    # не «ждёт вас» — тупику неоткуда взяться
            request_id = str(summary.get("id"))
            try:
                detail = _get(base, "/api/requests/%s" % request_id, timeout)
            except (urllib.error.URLError, OSError, ValueError) as exc:
                report["errors"].append({"request": request_id, "why": str(exc)[:160]})
                continue
            report["checked"] += 1
            entry["requests"] += 1
            found = check_detail(detail, request_id)
            count = len([a for a in (detail.get("approvals") or []) if isinstance(a, dict)])
            entry["approvals"] += count
            report["approvals"] += count
            entry["problems"] += len(found)
            for item in found:
                item["room"] = room_id
                item["request_title"] = str(summary.get("title") or "")
                report["problems"].append(item)
                log("  ! %s · %s — %s" % (request_id, item["kind"], item["why"]))
            if verbose:
                log("  · %s: блокировок %d, проблем %d" % (request_id, count, len(found)))
        report["rooms"].append(entry)
        if report["checked"] >= max(1, int(limit)):
            break
    report["ms"] = int((time.time() - started) * 1000)
    return report


# ---------------------------------------------------------------- W28-B: нажатия ---
#: Сколько нажатий за один обход (страховка «не разорить живую комнату»).
MAX_PRESS = 40
#: Действия, у которых тело своё (§W28-B: контракт карточки разрешения).
#: ``ack`` — только вид (серверу не шлётся), ``restore`` — возврат снятого пункта.
LOCAL_ONLY_ACTIONS = ("ack",)
#: Действия-решения: сервер ждёт `{action:"approval", decision:…}`.
DECISION_ACTIONS = ("once", "always", "deny")


def press_body(item: dict, action: str) -> dict:
    """Тело нажатия по контракту ручки ``POST /api/requests/{id}/actions``.

    Один контракт на все кнопки (W28-B): ``{action, approval_id, ttl?}`` для
    ``hint_agent``/``trust_profile``, ``{action:"approval", decision}`` для разрешения,
    ``{action:"dismiss"|"restore", target:{kind,id}}`` для снятия и возврата.
    """
    ident = str(item.get("id") or "")
    if action in ("dismiss", "restore"):
        return {"action": action, "target": {"kind": "approval", "id": ident}}
    if action in DECISION_ACTIONS:
        return {"action": "approval", "approval_id": ident, "decision": action}
    body = {"action": str(action), "approval_id": ident}
    if action == "trust_profile":
        # Срок обязателен: берём самый безопасный — «до конца карточки».
        body["ttl"] = "card"
    return body


def press_item(base: str, rid: str, item: dict, post=None, timeout: float = 20.0) -> dict:
    """Нажать первую кнопку пункта и проверить, что состояние правда изменилось.

    Кнопки пункта взаимоисключающие (одно решение на пункт), поэтому нажимаем ОДНУ —
    первую, которую показывает интерфейс (сервер отдаёт их в порядке важности).
    Остальные имена проверяются тем, что сервер их знает (`ACTION_ALLOWED`) — иначе
    они бы отвечали 400, а не меняли состояние.
    """
    post = post or _post
    ident = str(item.get("id") or "")
    before = str(item.get("state") or "")
    actions = [str((a or {}).get("id") or "") for a in _actions(item) if isinstance(a, dict)]
    actions = [a for a in actions if a and a not in LOCAL_ONLY_ACTIONS]
    out = {"request_id": rid, "id": ident, "from": before, "action": "", "to": "", "status": 0,
           "why": ""}
    if not actions:
        out["why"] = "у пункта нет кнопки, которая меняет состояние"
        return out
    out["action"] = actions[0]
    body = press_body(item, actions[0])
    try:
        status, payload = post(base, "/api/requests/%s/actions" % rid, body, timeout)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        out["why"] = "сервер не ответил на нажатие: %s" % str(exc)[:160]
        return out
    out["status"] = int(status)
    after = str(((payload or {}).get("approval") or {}).get("state") or "")
    out["to"] = after
    if status == 409:
        # Пункт уже решён (второй клик/параллельная вкладка) — состояние уже не «ждёт».
        out["already"] = True
        return out
    if status != 200:
        error = (payload or {}).get("error") or {}
        out["why"] = ("нажатие «%s» не изменило состояние: %s %s"
                      % (out["action"], status,
                         str(error.get("message") or error.get("code") or "")[:160]))
        return out
    if not after or after == before:
        out["why"] = ("нажатие «%s» вернуло 200, но состояние осталось «%s»"
                      % (out["action"], before or "?"))
    return out


def walk_press(base: str, room: str = "", limit: int = MAX_REQUESTS, timeout: float = 20.0,
               post=None, max_press: int = MAX_PRESS) -> dict:
    """Обойти «ждёт вас» и НАЖАТЬ кнопку каждого ждущего пункта (W28-B).

    Возвращает ``{checked, pressed, already, problems, presses}``. Проблема — кнопка,
    которая не меняет состояние: это и есть «мёртвая кнопка» из дефекта 6.
    """
    post = post or _post
    started = time.time()
    report = {"base": base, "room": room, "checked": 0, "pressed": 0, "already": 0,
              "problems": [], "presses": [], "errors": [], "ms": 0, "at": int(started)}
    try:
        rooms = _get(base, "/api/rooms", timeout).get("rooms") or []
    except (urllib.error.URLError, OSError, ValueError) as exc:
        report["errors"].append({"why": str(exc)[:160]})
        return report
    rooms = [r for r in rooms if isinstance(r, dict) and r.get("id")]
    if room:
        rooms = [r for r in rooms if str(r.get("id")) == room]
    for row in rooms:
        room_id = str(row.get("id"))
        try:
            items = _get(base, "/api/rooms/%s/requests?limit=100" % room_id, timeout)
            requests = items.get("items") or []
        except (urllib.error.URLError, OSError, ValueError) as exc:
            report["errors"].append({"room": room_id, "why": str(exc)[:160]})
            continue
        for summary in requests:
            if not isinstance(summary, dict) or not summary.get("id"):
                continue
            # Недоговорные пункты (`workaround`/`info`) не делают запрос «нужен ваш
            # ответ», но кнопка у них есть — поэтому смотрим ВСЕ запросы комнаты,
            # а решает фильтр по состоянию пункта ниже.
            if report["pressed"] + report["already"] >= max(1, int(max_press)):
                break
            rid = str(summary["id"])
            try:
                detail = _get(base, "/api/requests/%s" % rid, timeout)
            except (urllib.error.URLError, OSError, ValueError) as exc:
                report["errors"].append({"request": rid, "why": str(exc)[:160]})
                continue
            report["checked"] += 1
            for item in detail.get("approvals") or []:
                if not isinstance(item, dict):
                    continue
                if str(item.get("state") or "") not in UNDECIDED:
                    continue                        # решённое не нажимаем
                if not _actions(item):
                    report["problems"].append({"request_id": rid, "room": room_id,
                                               "id": str(item.get("id") or ""),
                                               "why": "у ждущего пункта нет кнопки"})
                    continue
                if report["pressed"] + report["already"] >= max(1, int(max_press)):
                    break
                result = press_item(base, rid, item, post=post, timeout=timeout)
                report["presses"].append(result)
                if result.get("already"):
                    report["already"] += 1
                elif result.get("why"):
                    report["problems"].append(dict(result, room=room_id))
                else:
                    report["pressed"] += 1
    report["ms"] = int((time.time() - started) * 1000)
    return report


# ------------------------------------------------------- W27-E3 «Сегодня» ---

#: Разделы «Сегодня», где строка — дело со сроком (дефект 2: «постер, не список»).
TODAY_LISTS = ("overdue", "due_soon")


def check_today_row(row: dict, kind: str = "") -> list[str]:
    """Проблемы одной строки «Просрочено»/«Ближайшие».

    У строки обязаны быть ДВА свойства, иначе это тупик (правило «без тупиков»):

    * **переход** — `room` (страница запроса с `?step=` или вкладка «От вас нужно»
      комнаты; адрес строится интерфейсом из этих полей);
    * **действие** — `item_id` пункта бэклога (по нему работают «Готово»,
      «Перенести срок», «Не актуально», «Поручить»).
    """
    if not isinstance(row, dict):
        return []
    out: list[str] = []
    if not str(row.get("room") or ""):
        out.append("строка без комнаты: переходить некуда")
    # Явный отказ сервера (`actionable: false`) или отсутствие id пункта —
    # значит «Готово» нажать не на что.
    if row.get("actionable") is False or not str(row.get("item_id") or ""):
        out.append("тупик: строку нельзя закрыть — нет действия")
    return out


def check_today(data: dict) -> list[dict]:
    """Проверить ответ ``GET /api/today``: переход, действие, честный счётчик."""
    if not isinstance(data, dict):
        return []
    problems: list[dict] = []
    for key in TODAY_LISTS:
        for row in data.get(key) or []:
            if not isinstance(row, dict):
                continue
            for why in check_today_row(row, key):
                problems.append({"request_id": str(row.get("request_id") or ""), "kind": "today",
                                 "id": str(row.get("item_id") or ""), "card_state": "",
                                 "section": key, "room": str(row.get("room") or ""),
                                 "why": why, "text": str(row.get("text") or "")[:160]})
    counters = data.get("counters") if isinstance(data.get("counters"), dict) else {}
    counted = counters.get("overdue")
    if isinstance(counted, int):
        only_over = sum(1 for row in (data.get("overdue") or [])
                        if isinstance(row, dict) and str(row.get("item_id") or "")
                        and row.get("actionable") is not False)
        if counted > only_over:
            problems.append({"request_id": "", "kind": "today-counter", "id": "", "card_state": "",
                             "section": "overdue", "room": "",
                             "why": "счётчик «просрочено» (%d) больше числа закрываемых строк (%d)"
                                    % (counted, only_over), "text": ""})
    return problems


def walk_today(base: str, timeout: float = 20.0) -> dict:
    """Прочитать ``/api/today`` живого сервера и проверить строки."""
    started = time.time()
    report = {"base": base, "rooms": [], "checked": 0, "approvals": 0,
              "problems": [], "at": int(started), "ms": 0, "errors": [],
              "today": {"overdue": 0, "due_soon": 0}}
    try:
        data = _get(base, "/api/today", timeout)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        report["errors"].append({"request": "/api/today", "why": str(exc)[:160]})
        report["ms"] = int((time.time() - started) * 1000)
        return report
    report["today"]["overdue"] = len(data.get("overdue") or [])
    report["today"]["due_soon"] = len(data.get("due_soon") or [])
    report["checked"] = 1
    for item in check_today(data):
        report["problems"].append(item)
    report["ms"] = int((time.time() - started) * 1000)
    return report


# ------------------------------------------------ оглавление отчёта (Д84)

#: Сколько ждём отрисовку интерактивного отчёта в браузере, мс.
TOC_WAIT_MS = 20000


def _toc_headings(blocks, depth: int = 0) -> int:
    """Сколько заголовков попадёт в содержание отчёта (как renderReport)."""
    count = 0
    if not isinstance(blocks, list) or depth > 3:
        return 0
    for block in blocks:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "heading" and (int(block.get("level") or 2) <= 2):
            count += 1
        elif block.get("type") == "columns" and isinstance(block.get("cols"), list):
            for col in block["cols"]:
                count += _toc_headings(col, depth + 1)
    return count


def report_pages(base: str, room: str = "", limit: int = 1, timeout: float = 20.0) -> list:
    """Найти задачи с готовым отчётом, у которого в содержании ≥ 2 пункта.

    Только чтение: ``GET /api/rooms`` → ``GET /api/rooms/<комната>/requests`` →
    ``GET /api/requests/<id>/report``. Возвращает список
    ``[{room, request_id, title}]``.
    """
    out = []
    rooms = _get(base, "/api/rooms", timeout).get("rooms") or []
    rooms = [r for r in rooms if isinstance(r, dict) and r.get("id")]
    if room:
        rooms = [r for r in rooms if str(r.get("id")) == room]
    for row in rooms:
        room_id = str(row["id"])
        try:
            items = _get(base, "/api/rooms/%s/requests?limit=100"
                         % urllib.parse.quote(room_id, safe=""), timeout).get("items") or []
        except (urllib.error.URLError, OSError, ValueError):
            continue                      # комната не прочиталась — идём дальше
        for summary in items:
            if not isinstance(summary, dict) or not summary.get("id"):
                continue
            rid = str(summary["id"])
            try:
                state = _get(base, "/api/requests/%s/report"
                             % urllib.parse.quote(rid, safe=""), timeout)
            except (urllib.error.URLError, OSError, ValueError):
                continue
            if str(state.get("state") or "") != "ready":
                continue
            spec = (state.get("report") or {}).get("spec") or {}
            if _toc_headings(spec.get("blocks")) < 2:
                continue                  # содержания нет — нажимать нечего
            out.append({"room": room_id, "request_id": rid,
                        "title": str(summary.get("title") or "")[:120]})
            if len(out) >= max(1, int(limit)):
                return out
    return out


_WAIT_TOC_JS = """
new Promise(resolve => {
  const started = Date.now();
  const tick = () => {
    const n = document.querySelectorAll('.report__toc-item a').length;
    if (n) return resolve(n);
    if (Date.now() - started > %d) return resolve(0);
    setTimeout(tick, 100);
  };
  tick();
})
""" % TOC_WAIT_MS

_CLICK_TOC_JS = """
(() => {
  const links = Array.from(document.querySelectorAll('.report__toc-item a'));
  const a = links[%d];
  if (!a) return {error: 'нет такого пункта содержания'};
  const href = String(a.getAttribute('href') || '');
  const title = String(a.textContent || '').trim();
  const before = String(location.hash || '');
  a.click();
  return {before: before, href: href, title: title, after: String(location.hash || '')};
})()
"""

#: Снимок экрана после клика: адрес, отчёт на месте, секция у шапки, фокус.
_INSPECT_TOC_JS = """
(() => {
  const target = document.getElementById(__ID__);
  const text = String(document.body ? document.body.innerText : '');
  return {
    hash: String(location.hash || ''),
    report: !!document.querySelector('.report'),
    notfound: text.indexOf('\u0422\u0430\u043a\u043e\u0439 \u0441\u0442\u0440\u0430\u043d\u0438\u0446\u044b \u043d\u0435\u0442') >= 0,
    targetTop: target ? Math.round(target.getBoundingClientRect().top) : null,
    active: (document.activeElement && document.activeElement.id)
      ? String(document.activeElement.id) : ''
  };
})()
"""


def _eval_js(browser, expression: str, await_promise: bool = False,
             timeout: float = 20.0, tries: int = 3):
    """eval_js в странице с повторами: контекст гибнет при навигации/перерисовке."""
    last = None
    for _ in range(max(1, int(tries))):
        try:
            return browser.cdp.eval_js(expression, await_promise=await_promise, timeout=timeout)
        except Exception as exc:  # noqa: BLE001
            last = exc
            time.sleep(0.4)
    raise last


def check_report_anchors(base: str, room: str = "", limit: int = 1, clicks: int = 0,
                         width: int = 1440, height: int = 900, timeout: float = 30.0,
                         chrome: str = "") -> dict:
    """Открыть задачу с отчётом и нажать КАЖДЫЙ пункт содержания в Chromium.

    Дефект Д84: пункт содержания был обычной ссылкой ``href="#rb-sec-N"``;
    клик подменял хэш-адрес приложения (``#/room/…/request/…``), и роутер
    показывал «Такой страницы нет». Проверка считается проваленной, если
    после клика изменился адрес, отчёт исчез или появился этот экран.

    ``clicks`` — сколько нажатий сделать (0 — по одному разу каждый пункт;
    для приёмки «20 кликов подряд» передайте 20).
    """
    started = time.time()
    report = {"base": base, "pages": [], "checked": 0, "clicks": 0,
              "problems": [], "errors": [], "at": int(started), "ms": 0}
    try:
        pages = report_pages(base, room=room, limit=limit, timeout=timeout)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        report["errors"].append({"why": "не прочитал сервер: %s" % str(exc)[:180]})
        report["ms"] = int((time.time() - started) * 1000)
        return report
    if not pages:
        report["errors"].append({"why": "нет задачи с готовым отчётом и содержанием ≥ 2 пунктов"})
        report["ms"] = int((time.time() - started) * 1000)
        return report

    try:
        from tools.cdp import Chrome        # запуск как tools.<имя>
    except ImportError:
        from cdp import Chrome              # запуск как «python tools/…»

    try:
        with Chrome.launch(width=width, height=height, chrome=chrome or None) as browser:
            for page in pages:
                rid, room_id = page["request_id"], page["room"]
                entry = {"room": room_id, "request_id": rid, "title": page.get("title") or "",
                         "items": 0, "clicks": 0, "problems": 0}
                url = "%s/#/room/%s/request/%s" % (
                    base.rstrip("/"), urllib.parse.quote(room_id, safe=""),
                    urllib.parse.quote(rid, safe=""))
                try:
                    browser.navigate(url, timeout=timeout)
                    time.sleep(0.8)       # страница успевает сменить контекст
                    items = int(_eval_js(browser, _WAIT_TOC_JS, await_promise=True,
                                         timeout=TOC_WAIT_MS / 1000 + 5) or 0)
                except Exception as exc:  # noqa: BLE001 — браузер/страница могли не подняться
                    entry["error"] = str(exc)[:200]
                    report["errors"].append({"request": rid, "why": str(exc)[:200]})
                    report["pages"].append(entry)
                    continue
                entry["items"] = items
                report["checked"] += 1
                if not items:
                    entry["error"] = "в отчёте нет пунктов содержания"
                    report["errors"].append({"request": rid,
                                             "why": "в отчёте нет пунктов содержания"})
                    report["pages"].append(entry)
                    continue
                total = max(items, int(clicks)) if clicks else items
                for n in range(total):
                    idx = n % items
                    try:
                        clicked = _eval_js(browser, _CLICK_TOC_JS % idx) or {}
                    except Exception as exc:  # noqa: BLE001
                        report["errors"].append({"request": rid,
                                                 "why": "клик не выполнился: %s" % str(exc)[:160]})
                        break
                    href = str(clicked.get("href") or "")
                    target_id = href[1:] if href.startswith("#") else ""
                    seen = {}
                    last_top = object()
                    deadline = time.time() + 3.0
                    while time.time() < deadline:
                        time.sleep(0.2)
                        try:
                            seen = _eval_js(
                                browser,
                                _INSPECT_TOC_JS.replace("__ID__", json.dumps(target_id))) or {}
                        except Exception as exc:  # noqa: BLE001
                            seen = {"error": str(exc)[:160]}
                            break
                        top = seen.get("targetTop")
                        if top is not None and -8 <= int(top) <= int(height * 0.8):
                            break              # секция уже у шапки — плавная прокрутка дошла
                        if top == last_top:
                            break              # встало: страница кончилась, ближе не поднять
                        last_top = top
                    entry["clicks"] += 1
                    report["clicks"] += 1
                    why = []
                    before = str(clicked.get("before") or "")
                    after = str(clicked.get("after") or "")
                    if before != after or str(seen.get("hash") or "") != before:
                        why.append("клик по «%s» сменил адрес: %s → %s"
                                   % (clicked.get("title") or target_id, before, after))
                    if seen.get("notfound"):
                        why.append("показан экран «Такой страницы нет»")
                    if not seen.get("report"):
                        why.append("отчёт исчез с экрана")
                    top = seen.get("targetTop")
                    if top is None:
                        why.append("целевая секция #%s не найдена" % target_id)
                    elif not (-8 <= int(top) <= int(height * 0.8)):
                        why.append("секция не прокручена к шапке (top=%s)" % top)
                    if target_id and str(seen.get("active") or "") != target_id:
                        why.append("фокус не на секции (активен «%s»)" % seen.get("active"))
                    if why:
                        entry["problems"] += 1
                        report["problems"].append({
                            "room": room_id, "request_id": rid, "kind": "report-toc",
                            "id": target_id, "why": "; ".join(why),
                            "text": clicked.get("title") or "",
                        })
                report["pages"].append(entry)
    except (urllib.error.URLError, OSError, RuntimeError, ValueError) as exc:
        report["errors"].append({"why": "браузер не запустился: %s" % str(exc)[:200]})
    report["ms"] = int((time.time() - started) * 1000)
    return report


# ---------------------------------------------------------------- самопроверка

_GOOD = {"id": "ap_1", "state": "pending", "mode": "grant", "grantable": True,
         "card_state": "running", "description": "запуск скрипта через heredoc",
         "note": "ждёт вашего решения", "actions": [{"id": "once"}, {"id": "deny"}]}
_BAD_DEAD_END = {"id": "ap_2", "state": "pending", "mode": "grant", "grantable": True,
                 "card_state": "running", "description": "запуск скрипта через heredoc",
                 "note": "ждёт вашего решения", "actions": []}
_BAD_FINISHED = {"id": "ap_3", "state": "pending", "mode": "grant", "grantable": True,
                 "card_state": "done", "description": "запуск скрипта через heredoc",
                 "note": "ждёт вашего решения", "actions": [{"id": "once"}]}
_BAD_NOTGRANT = {"id": "ap_4", "state": "pending", "mode": "workaround", "grantable": False,
                 "card_state": "running", "description": "execute_code — произвольный код",
                 "note": "ждёт вашего решения", "actions": []}
_GOOD_WORKAROUND = {"id": "ap_5", "state": "workaround", "mode": "workaround",
                    "grantable": False, "card_state": "running",
                    "description": "execute_code — произвольный код",
                    "note": "нельзя разрешить штатно", "actions": [{"id": "hint_agent"}]}


def selftest() -> list[str]:
    """Проверка самой проверки: хорошие строки молчат, плохие — ловятся."""
    bad: list[str] = []
    if check_items([_GOOD, _GOOD_WORKAROUND]):
        bad.append("здоровая строка не должна давать проблем")
    if not check_items([_BAD_DEAD_END]):
        bad.append("не поймал строку без действия")
    if not check_items([_BAD_FINISHED]):
        bad.append("не поймал pending у завершённой карточки")
    if not check_items([_BAD_NOTGRANT]):
        bad.append("не поймал недоговорную строку как «ждёт решения»")
    detail = {"id": "t_1", "approvals": [_BAD_DEAD_END], "approvals_pending": 1,
              "needs_you": True}
    if not check_detail(detail, "t_1"):
        bad.append("не поймал тупик в деталях запроса")
    detail_ok = {"id": "t_2", "approvals": [_GOOD], "approvals_pending": 1, "needs_you": True}
    if check_detail(detail_ok, "t_2"):
        bad.append("здоровый запрос дал ложную тревогу: %s" % check_detail(detail_ok, "t_2"))
    # W27-E3: у каждой строки «Сегодня» — переход и действие, счётчик честный.
    today_ok = {"overdue": [{"room": "r1", "item_id": "t_1:ns_1", "request_id": "t_1",
                             "text": "шаг", "actionable": True}],
                "due_soon": [], "counters": {"overdue": 1}}
    if check_today(today_ok):
        bad.append("здоровая строка «Сегодня» дала ложную тревогу: %s" % check_today(today_ok))
    today_bad = {"overdue": [{"room": "r1", "item_id": "", "text": "постер",
                              "actionable": False}],
                 "due_soon": [], "counters": {"overdue": 1}}
    if len(check_today(today_bad)) < 2:
        bad.append("не поймал строку «Сегодня» без действия и нечестный счётчик")
    # W28-B: кнопка обязана менять состояние; «200 без изменений» и отказ — проблема.
    pressable = {"id": "ap_1", "state": "workaround", "actions": [{"id": "hint_agent"}]}

    def _post_ok(base, path, body, timeout=0):
        return 200, {"ok": True, "approval": {"state": "hinted"}}

    def _post_same(base, path, body, timeout=0):
        return 200, {"ok": True, "approval": {"state": "workaround"}}

    def _post_refused(base, path, body, timeout=0):
        return 400, {"error": {"code": "bad_request", "message": "Неизвестное действие"}}

    if press_item("http://x", "t_1", pressable, post=_post_ok).get("why"):
        bad.append("здоровая кнопка дала ложную тревогу")
    if not press_item("http://x", "t_1", pressable, post=_post_same).get("why"):
        bad.append("не поймал кнопку, которая не меняет состояние")
    if not press_item("http://x", "t_1", pressable, post=_post_refused).get("why"):
        bad.append("не поймал кнопку с отказом сервера (400)")
    if press_body(pressable, "trust_profile").get("ttl") != "card":
        bad.append("у «доверять профилю» не подставлен обязательный срок")
    if press_body(pressable, "once").get("decision") != "once":
        bad.append("решение по разрешению уходит не полем decision")
    # W29-P2: заблокированная карточка без кнопки — тупик; число должно совпадать.
    good_card = {"id": "t_1", "status": "blocked", "title": "сверстать прайс",
                 "actions": [{"id": "resume"}, {"id": "instruct"}, {"id": "model"},
                             {"id": "reassign"}, {"id": "dismiss"}]}
    pause_card = {"id": "t_2", "status": "blocked", "title": "проверить склад",
                  "hold": {"by": "guard", "auto": True}, "actions": [{"id": "resume"}]}
    blocked_ok = {"id": "t_ok", "tree": [{"id": "t_0", "status": "done"}, good_card, pause_card],
                  "needs_you_blocked": 1, "blocked_waiting": [{"id": "t_1"}]}
    if check_blocked_cards(blocked_ok, "t_ok"):
        bad.append("здоровое дерево с blocked дало ложную тревогу: %s"
                   % check_blocked_cards(blocked_ok, "t_ok"))
    blocked_bad = {"id": "t_bad", "tree": [dict(good_card, actions=[])], "needs_you_blocked": 1}
    if not check_blocked_cards(blocked_bad, "t_bad"):
        bad.append("не поймал заблокированную карточку без кнопки")
    no_instruct = {"id": "t_b2", "tree": [dict(good_card, actions=[{"id": "resume"}])],
                   "needs_you_blocked": 1}
    if not check_blocked_cards(no_instruct, "t_b2"):
        bad.append("не поймал карточку без «дать указание»")
    wrong_count = {"id": "t_b3", "tree": [good_card, pause_card], "needs_you_blocked": 2}
    if not check_blocked_cards(wrong_count, "t_b3"):
        bad.append("не поймал число заблокированных, не равное списку")
    # W31-FIX4 №1: «Отложить» — законное состояние вопроса, если есть «Вернуть».
    postponed_ok = {"id": "t_p1", "status": "working", "needs_you": False,
                    "open_questions": [{"id": "q_p1", "state": "postponed", "needs_you": False,
                                        "actions": [{"id": "restore"}], "text": "прайс"}]}
    if check_detail(postponed_ok, "t_p1"):
        bad.append("отложенный вопрос с «Вернуть» дал ложную тревогу: %s"
                   % check_detail(postponed_ok, "t_p1"))
    postponed_bad = {"id": "t_p2", "status": "working", "needs_you": False,
                     "open_questions": [{"id": "q_p2", "state": "postponed", "needs_you": False,
                                         "actions": [], "text": "прайс"}]}
    if not [p for p in check_detail(postponed_bad, "t_p2") if p["kind"] == "dead_end"]:
        bad.append("не поймал отложенный вопрос без «Вернуть»")
    # W31-FIX4 №2: заблокированная карточка — пункт «ждёт вас» и в счётчике.
    blocked_point = {"id": "t_b4", "status": "needs_you", "needs_you": True,
                     "open_questions": [{"id": "q_b4", "state": "answered", "needs_you": False}],
                     "tree": [{"id": "t_b4", "status": "blocked", "title": "сверстать прайс",
                               "actions": [{"id": "resume"}, {"id": "instruct"}]}],
                     "needs_you_count": {"questions": 0, "decisions": 0, "approvals": 0,
                                         "steps": 0, "blocked": 1, "total": 1},
                     "needs_you_blocked": 1,
                     "blocked_waiting": [{"id": "t_b4", "actions": [{"id": "resume"}]}]}
    if check_detail(blocked_point, "t_b4"):
        bad.append("заблокированная карточка в счётчике дала ложную тревогу: %s"
                   % check_detail(blocked_point, "t_b4"))
    zero_counter = dict(blocked_point, needs_you_count={"questions": 0, "decisions": 0,
                                                        "approvals": 0, "steps": 0, "total": 0})
    if not [p for p in check_detail(zero_counter, "t_b5") if p["kind"] == "counter"]:
        bad.append("не поймал счётчик, не считающий заблокированную карточку")
    nothing_left = {"id": "t_e1", "status": "needs_you", "needs_you": True,
                    "open_questions": [{"id": "q_e1", "state": "answered", "needs_you": False}],
                    "needs_you_count": {"questions": 0, "decisions": 0, "approvals": 0,
                                        "steps": 0, "blocked": 0, "total": 0}}
    if not [p for p in check_detail(nothing_left, "t_e1") if "решать нечего" in p["why"]]:
        bad.append("не поймал «нужен ваш ответ» без единого пункта")
    # W38: заблокированная подзадача проекта (K2, сирота вне дерева) и лимит (K5).
    subtask_blocked = {"id": "t_s1", "status": "done",
                       "subtasks": [{"id": "t_sub1", "title": "Сверить склад",
                                     "status": "blocked", "blocked": {"kind": "needs_input",
                                                                      "reason": "окно UAC",
                                                                      "who_unblocks": "owner"}}],
                       "blocked_waiting": [{"id": "t_sub1", "card_id": "t_sub1",
                                            "kind": "action", "done_button": True,
                                            "who": "owner"}],
                       "needs_you_blocked": 1,
                       "needs_you_count": {"questions": 0, "decisions": 0, "approvals": 0,
                                           "steps": 0, "blocked": 1, "total": 1}}
    if check_detail(subtask_blocked, "t_s1"):
        bad.append("здоровая заблокированная подзадача дала ложную тревогу: %s"
                   % check_detail(subtask_blocked, "t_s1"))
    no_sub_action = dict(subtask_blocked, blocked_waiting=[])
    if not [p for p in check_detail(no_sub_action, "t_s2")
            if p["kind"] == "action" and "подзадача" in p["why"]]:
        bad.append("не поймал заблокированную подзадачу без действия «Сделано»")
    limit_ok = {"id": "t_l1", "status": "working",
                "limits": [{"id": "limit:t_lim1", "card_id": "t_lim1", "kind": "limit",
                            "title": "tester остановлен: кончился лимит провайдера OpenRouter",
                            "change_model": True}],
                "needs_you_count": {"questions": 0, "decisions": 0, "approvals": 0,
                                    "steps": 0, "blocked": 1, "total": 1}}
    if check_detail(limit_ok, "t_l1"):
        bad.append("здоровый пункт лимита дал ложную тревогу: %s"
                   % check_detail(limit_ok, "t_l1"))
    limit_dead = dict(limit_ok, limits=[dict(limit_ok["limits"][0], change_model=False)])
    if not [p for p in check_detail(limit_dead, "t_l2") if p["kind"] == "limit"]:
        bad.append("не поймал пункт лимита без действия «Сменить модель»")
    frozen_bad = {"id": "t_f1", "accepted": True,
                  "tree": [dict(good_card, needs_you=True)],
                  "needs_you_blocked": 1,
                  "blocked_waiting": [{"id": "t_1"}],
                  "needs_you_count": {"questions": 0, "decisions": 0, "approvals": 0,
                                      "steps": 0, "blocked": 0, "total": 0}}
    if not check_detail(frozen_bad, "t_f1"):
        bad.append("не поймал замороженную задачу с «ждущей» заблокированной карточкой")
    # 1.16.0: остановившаяся карточка > порога — объяснение или запись надзора.
    sup_old = int(time.time()) - 3600
    sup_bad = {"id": "t_sup1", "status": "working",
               "supervision": {"enabled": True, "active": True, "stale_after_s": 900,
                               "now": int(time.time()), "items": [], "closed": []},
               "tree": [{"id": "t_supc1", "status": "blocked", "title": "Сверить меню",
                         "created_at": sup_old}]}
    if not [p for p in check_supervision(sup_bad, "t_sup1") if p["kind"] == "supervision"]:
        bad.append("не поймал карточку, стоящую дольше порога без объяснения и без надзора")
    sup_ok = dict(sup_bad, supervision={"enabled": True, "active": True, "stale_after_s": 900,
                                        "now": int(time.time()),
                                        "items": [{"card_id": "t_supc1", "cause": "worker_died"}],
                                        "closed": []})
    if check_supervision(sup_ok, "t_sup1"):
        bad.append("запись надзора не сняла находку: %s" % check_supervision(sup_ok, "t_sup1"))
    sup_explained = dict(sup_bad, tree=[{"id": "t_supc1", "status": "blocked", "title": "Сверить меню",
                                         "created_at": sup_old, "blocked_reason": "ждёт «да»"}])
    if check_supervision(sup_explained, "t_sup1"):
        bad.append("объяснение карточки не сняло находку")
    sup_disabled = dict(sup_bad, accepted=True)
    if check_supervision(sup_disabled, "t_sup1"):
        bad.append("замороженная задача не должна проверяться надзором")
    frozen_ok = {"id": "t_f2", "accepted": True,
                 "tree": [dict(good_card, needs_you=False, actions=[])],
                 "needs_you_blocked": 0, "blocked_waiting": [], "limits": [],
                 "needs_you_count": {"questions": 0, "decisions": 0, "approvals": 0,
                                     "steps": 0, "blocked": 0, "total": 0}}
    if check_detail(frozen_ok, "t_f2"):
        bad.append("здоровая замороженная задача дала ложную тревогу: %s"
                   % check_detail(frozen_ok, "t_f2"))
    # 1.15.2: согласие закрывает шаг; у каждого пункта блока есть рабочее действие.
    block_ok = {
        "id": "t_bk1",
        "open_questions": [{"id": "q_1", "state": "open", "needs_you": True,
                            "actions": [{"id": "dismiss"}],
                            "proposed_answers": [{"id": "p1", "text": "Да", "recommended": True},
                                                 {"id": "discretion", "text": "На ваше усмотрение, действуйте",
                                                  "kind": "discretion"}]}],
        "next_steps": [{"id": "ns_1", "state": "answered", "needs_you": False}],
        "consent_items": [{"kind": "step", "id": "ns_1",
                           "undo": {"action": "consent_undo",
                                    "target": {"kind": "step", "id": "ns_1"}}}],
        "needs_you_count": {"questions": 1, "decisions": 0, "approvals": 0,
                            "steps": 0, "blocked": 0, "total": 1},
    }
    if check_detail(block_ok, "t_bk1"):
        bad.append("здоровый блок «Вопросы и одобрения» дал ложную тревогу: %s"
                   % check_detail(block_ok, "t_bk1"))
    block_bad_consent = {
        "id": "t_bk2",
        "next_steps": [{"id": "ns_1", "state": "answered", "needs_you": True}],
        "needs_you_count": {"questions": 0, "decisions": 0, "approvals": 0,
                            "steps": 1, "blocked": 0, "total": 1},
    }
    if not check_detail(block_bad_consent, "t_bk2"):
        bad.append("не поймал согласие, которое не закрыло шаг")
    block_bad_question = {
        "id": "t_bk3",
        "open_questions": [{"id": "q_1", "state": "open", "needs_you": True,
                            "actions": []}],
        "needs_you_count": {"questions": 1, "decisions": 0, "approvals": 0,
                            "steps": 0, "blocked": 0, "total": 1},
    }
    if not check_detail(block_bad_question, "t_bk3"):
        bad.append("не поймал вопрос без предложенных ответов/вариантов и действий")
    block_bad_undo = {
        "id": "t_bk4",
        "consent_items": [{"kind": "step", "id": "ns_1"}],
    }
    if not check_detail(block_bad_undo, "t_bk4"):
        bad.append("не поймал строку «Принято» без кнопки «Вернуть»")
    # 1.15.3: исполнитель открытой карточки обязан быть готов (навыки на месте),
    # а пункт «исполнитель не запускается» — с причиной и двумя честными кнопками.
    ready_ok = {
        "id": "t_rd1", "status": "working",
        "tree": [{"id": "t_card1", "status": "running", "assignee": "coder"}],
        "executor_readiness": {"coder": {"ok": True, "missing": []}},
    }
    if check_detail(ready_ok, "t_rd1"):
        bad.append("здоровая готовность исполнителя дала ложную тревогу: %s"
                   % check_detail(ready_ok, "t_rd1"))
    ready_bad = {
        "id": "t_rd2", "status": "working",
        "tree": [{"id": "t_card1", "status": "running", "assignee": "coder"}],
        "executor_readiness": {"coder": {"ok": False, "missing": ["sdlc-review"]}},
    }
    if not [p for p in check_detail(ready_bad, "t_rd2") if p["kind"] == "readiness"]:
        bad.append("не поймал исполнителя открытой карточки без навыка")
    ens_node = {"id": "t_card2", "status": "blocked", "title": "Сборка",
                "assignee": "coder", "needs_you": True,
                "executor_not_starting": {"kind": "missing_skill",
                                           "reason": "у исполнителя нет нужного навыка"},
                "actions": [{"id": "reassign"}, {"id": "retry_after_fix"}]}
    ens_item = {"id": "t_card2", "card_id": "t_card2", "kind": "action",
                "title": "Исполнитель не запускается",
                "action": "action", "actions": ["reassign", "retry_after_fix"],
                "done_button": False, "executor_not_starting": True,
                "reason": "у исполнителя нет нужного навыка"}
    ens_ok = {
        "id": "t_en1", "status": "working", "tree": [ens_node],
        "blocked_waiting": [ens_item], "needs_you_blocked": 1,
        "executor_readiness": {"coder": {"ok": False, "missing": ["sdlc-review"]}},
        "needs_you_count": {"questions": 0, "decisions": 0, "approvals": 0,
                            "steps": 0, "blocked": 1, "total": 1},
    }
    found = check_detail(ens_ok, "t_en1")
    if [p for p in found if p["kind"] == "readiness"]:
        pass                                  # готовность здесь намеренно fail — это ожидаемо
    else:
        bad.append("не поймал неготового исполнителя у карточки «не запускается»")
    ens_ready = dict(ens_ok, executor_readiness={"coder": {"ok": True, "missing": []}})
    if check_detail(ens_ready, "t_en2"):
        bad.append("здоровый пункт «исполнитель не запускается» дал ложную тревогу: %s"
                   % check_detail(ens_ready, "t_en2"))
    ens_bad_btn = dict(ens_ready, blocked_waiting=[dict(ens_item, done_button=True)],
                       needs_you_count={"questions": 0, "decisions": 0, "approvals": 0,
                                        "steps": 0, "blocked": 1, "total": 1})
    if not [p for p in check_detail(ens_bad_btn, "t_en3") if "Да/Сделано" in p["why"]]:
        bad.append("не поймал кнопку «Да/Сделано» у пункта «исполнитель не запускается»")
    ens_bad_tree = dict(ens_ready, tree=[dict(ens_node, actions=[{"id": "resume"},
                                                                 {"id": "instruct"}])])
    if not [p for p in check_detail(ens_bad_tree, "t_en4")
            if p["kind"] == "blocked" and "не запускается" in p["why"]]:
        bad.append("не поймал blocked-карточку «не запускается» без двух честных кнопок")
    return bad


def _print_report(report: dict, quiet: bool = False) -> None:
    rooms = len(report.get("rooms") or [])
    print("Проверка «без тупиков»: %s" % report.get("base") or "(офлайн)")
    print("Комнат: %d · запросов проверено: %d · блокировок: %d · проблем: %d · %d мс"
          % (rooms, report.get("checked") or 0, report.get("approvals") or 0,
             len(report.get("problems") or []), report.get("ms") or 0))
    if report.get("errors"):
        print("Не прочитано (пропущено): %d" % len(report["errors"]))
        if not quiet:
            for item in report["errors"][:10]:
                print("  ? %s — %s" % (item.get("room") or item.get("request"), item.get("why")))
    problems = report.get("problems") or []
    if not problems:
        print("Тупиков нет: у каждого пункта «ждёт вас» есть действие, "
              "у завершённых карточек pending нет.")
        return
    print("ТУПИКИ (%d):" % len(problems))
    for item in problems[:60]:
        print("  [%s] %s · %s%s — %s" % (
            item.get("room") or "-", item.get("request_id") or "-", item.get("kind") or "-",
            ("#" + item["id"]) if item.get("id") else "", item.get("why")))
        if not quiet and item.get("text"):
            print("      «%s»" % item["text"])


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Обход «ждёт вас»: не должно быть тупиков")
    parser.add_argument("--base", default="", help="адрес сервера, например http://127.0.0.1:8851")
    parser.add_argument("--room", default="", help="только одна комната")
    parser.add_argument("--limit", type=int, default=MAX_REQUESTS, help="сколько запросов обойти")
    parser.add_argument("--items", default="", help="офлайн: JSON-массив approvals[]")
    parser.add_argument("--json", default="", help="записать отчёт в файл")
    parser.add_argument("--quiet", action="store_true", help="только итог")
    parser.add_argument("--verbose", action="store_true", help="печатать каждый запрос")
    parser.add_argument("--selftest", action="store_true", help="проверить саму проверку")
    # W27-E3: отдельный обход «Сегодня» — у каждой строки срок должен быть
    # переход и действие (дефект 2: «постер, а не список»).
    parser.add_argument("--today", action="store_true",
                        help="проверить только строки «Просрочено/Ближайшие» (/api/today)")
    # W28-B: нажать кнопку каждого ждущего пункта и проверить, что состояние меняется.
    parser.add_argument("--press", action="store_true",
                        help="нажать кнопки ждущих пунктов и проверить смену состояния")
    parser.add_argument("--max-press", type=int, default=MAX_PRESS,
                        help="сколько нажатий за обход (по умолчанию %d)" % MAX_PRESS)
    # Д84 (волна 35): пункты содержания отчёта не должны уводить с задачи.
    parser.add_argument("--report-anchors", action="store_true",
                        help="открыть задачу с отчётом в Chromium и нажать каждый пункт содержания")
    parser.add_argument("--clicks", type=int, default=0,
                        help="сколько кликов по содержанию сделать (0 — по одному разу каждый пункт)")
    parser.add_argument("--chrome", default="", help="путь к chrome.exe (иначе автопоиск)")
    args = parser.parse_args(argv)

    if args.selftest:
        bad = selftest()
        for line in bad:
            print("СБОЙ: %s" % line)
        print("Самопроверка: %s" % ("ок" if not bad else "не прошла"))
        return 0 if not bad else 1

    if args.items:
        try:
            with open(args.items, "r", encoding="utf-8-sig") as fh:
                data = json.load(fh)
        except (OSError, ValueError) as exc:
            print("Не прочитал %s: %s" % (args.items, exc), file=sys.stderr)
            return 2
        items = data.get("approvals") if isinstance(data, dict) else data
        problems = check_items(items or [], str((data or {}).get("request_id") or "")
                               if isinstance(data, dict) else "")
        report = {"base": args.items, "rooms": [], "checked": 0, "approvals": len(items or []),
                  "problems": problems, "ms": 0, "errors": []}
        _print_report(report, args.quiet)
        if args.json:
            with open(args.json, "w", encoding="utf-8") as fh:
                json.dump(report, fh, ensure_ascii=False, indent=2)
        return 0 if not problems else 1

    if not args.base:
        parser.print_help()
        print("\nНужен --base http://127.0.0.1:ПОРТ (или --items ФАЙЛ, или --selftest).")
        return 2
    if args.report_anchors:
        # --limit в общем обходе по умолчанию 120; для отчётов по умолчанию одна
        # задача (иначе браузер нажимал бы содержание десятков задач подряд).
        anchors_limit = args.limit if args.limit < MAX_REQUESTS else 1
        report = check_report_anchors(args.base, room=args.room, limit=max(1, anchors_limit),
                                      clicks=args.clicks, chrome=args.chrome)
        print("Содержание отчёта: задач %d · пунктов нажато %d · проблем: %d · %d мс"
              % (report.get("checked") or 0, report.get("clicks") or 0,
                 len(report.get("problems") or []), report.get("ms") or 0))
        if report.get("errors"):
            for item in report["errors"][:5]:
                print("  ? %s — %s" % (item.get("request") or "сервер", item.get("why")))
        for item in report.get("problems") or []:
            print("  ТУПИК [%s] %s #%s — %s" % (item.get("request_id") or "-",
                                                item.get("text") or "-",
                                                item.get("id") or "-", item.get("why")))
        if not report.get("problems") and not report.get("errors"):
            print("Адрес и экран не меняются: каждый пункт содержания прокручивает к секции.")
        if args.json:
            with open(args.json, "w", encoding="utf-8") as fh:
                json.dump(report, fh, ensure_ascii=False, indent=2)
        return 0 if (not report.get("problems") and not report.get("errors")) else 1
    if args.press:
        try:
            report = walk_press(args.base, room=args.room, limit=args.limit,
                                max_press=args.max_press)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            print("Сервер не ответил (%s): %s" % (args.base, exc), file=sys.stderr)
            return 2
        print("Нажатия кнопок «ждёт вас»: проверено разделов %d · нажато %d · уже решено %d · "
              "проблем: %d · %d мс" % (report.get("checked") or 0, report.get("pressed") or 0,
                                       report.get("already") or 0,
                                       len(report.get("problems") or []), report.get("ms") or 0))
        if report.get("errors"):
            for item in report["errors"][:5]:
                print("  ? %s — %s" % (item.get("room") or item.get("request"), item.get("why")))
        for item in report.get("problems") or []:
            print("  ТУПИК [%s] %s — %s" % (item.get("action") or "-", item.get("id") or "-",
                                            item.get("why")))
        for item in report.get("presses") or []:
            print("  · %s: «%s» → %s (%s)" % (item.get("id") or "-", item.get("action") or "-",
                                              item.get("to") or "-", item.get("status")))
        if not report.get("problems"):
            print("Мёртвых кнопок нет: каждое нажатие изменило состояние пункта.")
        if args.json:
            with open(args.json, "w", encoding="utf-8") as fh:
                json.dump(report, fh, ensure_ascii=False, indent=2)
        return 0 if not report.get("problems") else 1
    if args.today:
        report = walk_today(args.base)
        rows = report.get("today") or {}
        print("Строки «Сегодня»: просрочено %d, ближайших %d · проблем: %d · %d мс"
              % (rows.get("overdue") or 0, rows.get("due_soon") or 0,
                 len(report.get("problems") or []), report.get("ms") or 0))
        if report.get("errors"):
            for item in report["errors"][:5]:
                print("  ? %s — %s" % (item.get("request"), item.get("why")))
        for item in report.get("problems") or []:
            print("  ТУПИК [%s] %s — %s" % (item.get("section") or "-",
                                            item.get("id") or "-", item.get("why")))
        if not report.get("problems"):
            print("Тупиков нет: у каждой строки есть переход и действие.")
        if args.json:
            with open(args.json, "w", encoding="utf-8") as fh:
                json.dump(report, fh, ensure_ascii=False, indent=2)
        return 0 if not report.get("problems") else 1
    try:
        report = walk(args.base, room=args.room, limit=args.limit, verbose=args.verbose,
                      log=(None if args.quiet else print))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print("Сервер не ответил (%s): %s" % (args.base, exc), file=sys.stderr)
        return 2
    _print_report(report, args.quiet)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=2)
    return 0 if not report["problems"] else 1


if __name__ == "__main__":
    sys.exit(main())
