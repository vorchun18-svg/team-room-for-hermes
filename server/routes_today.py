"""Экран «Сегодня»: маршруты `GET /api/today` и `POST /api/today/seen` (W24 §3.1).

Здесь только HTTP-слой: собрать настоящие источники (``LiveSources``), отдать
ответ из короткого кэша и записать отметку захода. Сами правила «что ждёт
человека» живут в ``server/today.py`` и проверяются без сервера.

Источники — существующее чтение, ничего нового:

* ``registry.list_requests`` — запросы комнаты (через ``App._records``);
* ``ingest.backlog_view`` — пункты «От вас нужно» (через ``App._backlog``, с
  наложением ответов);
* сам запрос — точные пункты «ждёт вас» тем же расчётом, что ``needs_you_count``
  страницы (`_detail` → ``_answers_view`` → ``_approvals_view`` → ``stale.decorate``);
  дорогая деталь собирается только там, где в ``metadata`` карточек дерева правда
  есть вопросы или решения (``engine_read.waiting_candidates``);
* ``engine_read.today_states`` — состояние корней на доске одним-двумя запросами;
* ``approvals.collect`` — блокировки, только у корней со статусом ``needs_you``
  (не больше :data:`APPROVAL_SCAN_MAX` на комнату: экран не должен перечитывать
  сессии всех участников);
* ``plan.load`` — черновик карты проекта.

Ответ кэшируется на ``today.CACHE_TTL_S`` (≤ 10 с): экран обновляется раз в
20 секунд, а «Кэш ≤ 10 с, ответ ≤ 200 мс» — требование контракта.

Подключение — одним блоком в ``server/app.py``::

    from server.routes_today import install_today_routes
    install_today_routes(App, ROUTES)
"""
from __future__ import annotations

import copy as _copy
import re as _re
import threading
import time

try:  # пакетный и «плоский» импорт
    from . import read_cache as _read_cache
    from . import today as today_mod
    from .app_common import err
except ImportError:  # pragma: no cover
    import read_cache as _read_cache  # type: ignore
    import today as today_mod  # type: ignore
    from app_common import err  # type: ignore

#: 1.18.2: один расчёт «Сегодня» за раз. Три одновременных GET после истечения
#: кэша раньше считали ответ трижды (на боевом 3×25 с); остальные ждут готовое.
_TODAY_LOCK = threading.RLock()

#: Сколько корней со статусом «ждёт вас» просматривать на предмет блокировок.
#: Блокировка — редкое событие, а чтение сессий участников дорогое: ограничение
#: держит ответ быстрым на больших комнатах (см. отчёт N2, замер).
APPROVAL_SCAN_MAX = 8

#: 1.18.4: «ждёт вас» в «Сегодня» не старше 20 с (окно state.db 20 с + свежесть
#: ответа 10 с = максимум устаревания 30 с). Дольше — пересчёт в фоне.
WAITING_FRESH_S = 20.0

ROUTES = [
    ("GET", r"/api/today", "h_today"),
    ("POST", r"/api/today/seen", "h_today_seen"),
]


def waiting_items(app, room: dict, rec: dict) -> list[dict]:
    """Точные пункты «ждёт вас» одного запроса (W27-FIX).

    Один расчёт на страницу запроса и на «Сегодня»: деталь запроса → вопросы из
    ветки и ответы из реестра (`_answers_view`) → разрешения и единые состояния
    пунктов (`_approvals_view` → ``stale.decorate``). Берём только пункты с
    ``needs_you`` (состояние ``open``/``proposed``/``pending`` и есть действие);
    отвеченные, снятые и закрытые остаются на странице, но не «ждут вас».

    Шаги сюда не входят: у них своё место — «Просрочено/Ближайшие». Разрешения —
    отдельный источник экрана (`LiveSources.approvals`, тот же `approvals.collect`,
    что и на странице): считать их ещё и здесь значило бы посчитать дважды.
    """
    rid = str((rec or {}).get("root_id") or "")
    if not rid:
        return []
    rec = rec if isinstance(rec, dict) else {}
    detail = app._detail(room, rid, rec.get("extra_cards"), rec.get("critic"), rec.get("answers"))
    detail["thread"] = app._thread(room, rid)
    # W38 фикс «без тупиков»: принятая/архивная задача заморожена — тот же признак,
    # что на странице задачи (`_accepted_view`), до подсчёта пунктов.
    try:
        accepted_view = getattr(app, "_accepted_view", None)
        if callable(accepted_view):
            accepted_view(room, detail)
    except Exception:  # noqa: BLE001 - отметка вторична
        pass
    # W38 крит-фикс: подзадачи K2 (в т.ч. сироты) и их блокировки/лимиты нужны и
    # здесь — «От вас нужно», счётчик и доска берут пункты из этого расчёта.
    try:
        view = getattr(app, "_project_view", None)
        if callable(view):
            view(room, rid, rec, detail)
    except Exception:  # noqa: BLE001 - подзадачи вторичны
        pass
    app._answers_view(room, rec, detail)
    app._limits_view(room, rec, detail)
    app._approvals_view(room, rec, detail)      # ставит needs_you и needs_you_count
    if detail.get("accepted") or detail.get("archived"):
        return []                                # заморожена — ждать некому
    out: list[dict] = []
    for key, kind in (("open_questions", "question"), ("decisions", "decision")):
        for item in detail.get(key) or []:
            if not isinstance(item, dict) or not item.get("needs_you"):
                continue
            out.append({"kind": kind, "id": str(item.get("id") or ""),
                        "text": _item_text(kind, item),
                        "since": _item_since(item, rec),
                        # W30-D1: блокирует ли пункт работу — колонка «Ждёт вас»
                        # на доске задач считает то же, что и страница запроса.
                        "blocking": bool(item.get("blocking"))})
    # W28-F: заблокированная карточка — тоже «ждёт человека»: у неё есть действие
    # («Ответить, что делать дальше» → `action: unblock`), и вкладка «От вас нужно»
    # считала её всегда, а «Сегодня» — нет. W38 K5(а): вид «action» с инструкцией
    # и кнопкой «Сделано / да».
    limit_ids = {str(x.get("card_id") or "") for x in detail.get("limits") or []
                 if isinstance(x, dict) and x.get("card_id")}
    seen_blocked: set = set()
    for node in detail.get("tree") or []:
        if not isinstance(node, dict) or str(node.get("status") or "") != "blocked":
            continue
        if isinstance(node.get("hold"), dict):
            continue
        cid = str(node.get("id") or "")
        if cid and cid in limit_ids:
            continue
        if cid:
            seen_blocked.add(cid)
        diag = node.get("executor_not_starting") \
            if isinstance(node.get("executor_not_starting"), dict) else None
        if diag:
            reason = str(diag.get("reason") or "причина не распознана")
            what = str(diag.get("what_to_do") or "")
            out.append({"kind": "action", "id": cid, "card_id": cid,
                        "title": str(diag.get("title") or "Исполнитель не запускается"),
                        "text": str(node.get("title") or "Исполнитель не запускается"),
                        "instruction": ("Причина: %s. %s" % (reason, what)).strip(),
                        "who": "owner", "done_button": False,
                        "custom_answer": False, "yes_label": "", "no_label": "",
                        "block_kind": "executor_not_starting",
                        "assignee": str(diag.get("assignee") or node.get("assignee") or ""),
                        "executor_not_starting": True,
                        "reason_kind": str(diag.get("kind") or "unknown"),
                        "reason": reason, "exception": str(diag.get("exception") or ""),
                        "what_to_do": what, "failures": int(diag.get("failures") or 0),
                        "limit": int(diag.get("limit") or 0),
                        "readiness": dict(diag.get("readiness") or {}),
                        "ready_profiles": [x for x in (diag.get("ready_profiles") or [])
                                           if isinstance(x, dict) and x.get("profile")],
                        "actions": [{"id": "reassign"}, {"id": "retry_after_fix"}],
                        "since": _item_since(node, rec), "blocking": True})
            continue
        reason = str(node.get("last_failure_error") or "").strip()
        block_kind = str(node.get("block_kind") or "needs_input")
        instruction = reason or ("Ответьте, что делать дальше — карточка продолжится." if
                                 ("input" in block_kind.lower() or "human" in block_kind.lower())
                                 else "Карточка остановлена — скажите, продолжать ли и что сделать.")
        out.append({"kind": "action", "id": cid,
                    "card_id": cid,
                    "title": str(node.get("title") or "Заблокированная задача"),
                    "text": str(node.get("title") or "Заблокированная задача"),
                    "instruction": instruction, "who": "owner", "done_button": True,
                    "block_kind": block_kind,
                    "since": _item_since(node, rec), "blocking": True})
    # W38 крит-фикс: заблокированные подзадачи K2 (в т.ч. сироты) — тоже ждут вас.
    for sub in detail.get("subtasks") or []:
        if not isinstance(sub, dict) or not isinstance(sub.get("blocked"), dict):
            continue
        cid = str(sub.get("id") or "")
        if not cid or cid in seen_blocked or cid in limit_ids:
            continue
        seen_blocked.add(cid)
        blocked = sub.get("blocked") or {}
        reason = str(blocked.get("reason") or "").strip()
        block_kind = str(blocked.get("kind") or "needs_input")
        instruction = reason or ("Ответьте, что делать дальше — карточка продолжится." if
                                 ("input" in block_kind.lower() or "human" in block_kind.lower())
                                 else "Карточка остановлена — скажите, продолжать ли и что сделать.")
        out.append({"kind": "action", "id": cid, "card_id": cid,
                    "title": str(sub.get("title") or "Заблокированная задача"),
                    "text": str(sub.get("title") or "Заблокированная задача"),
                    "instruction": instruction, "who": "owner", "done_button": True,
                    "block_kind": block_kind,
                    "since": int(sub.get("updated_at") or 0) or _item_since(sub, rec),
                    "blocking": True})
    for item in detail.get("limits") or []:
        if not isinstance(item, dict):
            continue
        out.append(dict(item, text=str(item.get("title") or item.get("text") or ""),
                        since=int(item.get("since") or _item_since(item, rec)),
                        blocking=True))
    return out


def _item_text(kind: str, item: dict) -> str:
    """Текст пункта так, как его читает человек: у разрешения — описание запроса."""
    if kind == "approval":
        return str(item.get("description") or item.get("note") or "")
    return str(item.get("text") or "")


#: W38 K5(б): признаки остановки по лимиту/биллингу провайдера.
_LIMIT_MARKERS = (
    "rate_limited", "rate limited", "rate-limit", "too many requests",
    "exit_code 75", "exit code 75", "exit_code=75", "exit code: 75",
    "http 402", "http error 402", "error 402", "статус 402",
    "billing or credits exhausted", "credits exhausted", "credit exhausted",
    "quota wall", "insufficient_quota", "exceeded your current quota",
    "prompt tokens limit exceeded", "tokens limit exceeded",
    "лимит провайдера", "кончился лимит", "превышен лимит",
)
_PROVIDER_LABEL = {
    "openrouter": "OpenRouter", "anthropic": "Anthropic", "openai": "OpenAI",
    "ollama-cloud": "Ollama Cloud", "ollamacloud": "Ollama Cloud",
    "llamacpp": "llama.cpp", "google": "Google", "gemini": "Gemini",
}


def _limit_signal(node: dict) -> str:
    """Текст ошибки карточки/попыток, если это остановка по лимиту (иначе '')."""
    node = node if isinstance(node, dict) else {}
    if str(node.get("status") or "") in ("done", "archived"):
        return ""
    chunks = []
    error = node.get("error")
    if isinstance(error, dict):
        chunks += [str(error.get("message") or ""), str(error.get("code") or "")]
    elif error:
        chunks.append(str(error))
    chunks.append(str(node.get("last_failure_error") or ""))
    for run in node.get("runs") or []:
        if not isinstance(run, dict):
            continue
        chunks += [str(run.get("error") or ""), str(run.get("outcome") or ""),
                   str(run.get("summary") or "")]
        meta = run.get("metadata")
        if meta:
            try:
                import json as _json
                chunks.append(_json.dumps(meta, ensure_ascii=False))
            except Exception:  # noqa: BLE001
                chunks.append(str(meta))
    text = " \n ".join(chunks)
    low = text.lower()
    if not any(marker in low for marker in _LIMIT_MARKERS):
        return ""
    return text.strip()


def _limit_model(node: dict, signal: str = "") -> tuple:
    """(provider, model) остановки — из факта «ушло на» или подписи карточки."""
    sent = node.get("model_sent") if isinstance(node.get("model_sent"), dict) else {}
    provider = str(sent.get("provider") or node.get("provider") or "")
    model = str(sent.get("model") or node.get("model") or "")
    if not (provider or model):
        parts = [p.strip() for p in str(node.get("model_label") or "").split("·") if p.strip()]
        if parts:
            provider = parts[0]
        if len(parts) > 1:
            model = parts[1]
    if not provider and signal:
        low_signal = str(signal).lower()
        for key, label in _PROVIDER_LABEL.items():
            if key in low_signal:
                provider = label
                break
    low = provider.lower().replace(" ", "-")
    pretty = _PROVIDER_LABEL.get(low) or (provider[:1].upper() + provider[1:] if provider else "провайдер")
    return pretty, model


def detect_limits(detail: dict) -> list[dict]:
    """K5(б): остановки по лимитам/биллингу → пункты ``kind:"limit"`` (без LLM)."""
    detail = detail if isinstance(detail, dict) else {}
    out: list[dict] = []
    seen: set = set()
    candidates: list = [n for n in (detail.get("tree") or []) if isinstance(n, dict)]
    # W38 крит-фикс: подзадачи K2 (в т.ч. сироты вне task_links) тоже проверяем:
    # их факты несут последнюю попытку/ошибку (task_facts).
    for sub in detail.get("subtasks") or []:
        if not isinstance(sub, dict):
            continue
        runs = []
        if sub.get("run_error") or sub.get("run_outcome") or sub.get("run_status"):
            runs.append({"status": sub.get("run_status") or "",
                         "outcome": sub.get("run_outcome") or "",
                         "error": sub.get("run_error") or ""})
        candidates.append({"id": sub.get("id"), "title": sub.get("title"),
                            "assignee": sub.get("assignee"),
                            "status": sub.get("status") or "",
                            "last_failure_error": sub.get("last_error") or "",
                            "provider": sub.get("provider") or "",
                            "model": sub.get("model") or "",
                            "runs": runs})
    for node in candidates:
        if not isinstance(node, dict):
            continue
        card_id = str(node.get("id") or "")
        if not card_id or card_id in seen:
            continue
        signal = _limit_signal(node)
        if not signal:
            continue
        seen.add(card_id)
        provider, model = _limit_model(node, signal)
        profile = str(node.get("assignee") or "Участник")
        title = "%s остановлен: кончился лимит провайдера %s" % (profile, provider)
        excerpt = " ".join(signal.split())[:160]
        text = ("%s не может продолжить: у провайдера %s закончился лимит%s. "
                "Смените модель участника или модели карточки — работа продолжится с того же места. "
                "Что ответил провайдер: «%s»." % (
                    profile, provider,
                    (" (модель %s)" % model) if model else "", excerpt))
        out.append({"kind": "limit", "id": "limit:" + card_id, "card_id": card_id,
                    "title": title, "text": text, "instruction": text,
                    "who": "owner", "profile": profile, "model": model or None,
                    "provider": provider, "change_model": True, "blocking": True,
                    "since": (int(node.get("started_at") or node.get("finished_at") or 0) or None)})
    return out


def _item_since(item: dict, rec: dict) -> int:
    """С какого времени пункт ждёт: своё время пункта, иначе время запроса."""
    for key in ("at", "asked_at", "answered_at", "created_at"):
        try:
            value = int((item or {}).get(key) or 0)
        except (TypeError, ValueError):
            value = 0
        if value > 0:
            return value
    try:
        return int((rec or {}).get("created_at") or 0)
    except (TypeError, ValueError):
        return 0


def _waiting_compute(app, cfg, room: dict, room_id: str, records: list, board: str,
                     epoch: int | None = None) -> dict:
    """Собрать «ждёт вас» по запросам комнаты и положить в кэш под отпечаток.

    1.18.4: вынесено из ``LiveSources.waiting``, чтобы тем же кодом пересчитывал
    фоновый поток stale-while-revalidate (пока он считает, человек получает
    прошлый ответ мгновенно).
    """
    records = [rec for rec in (records or []) if isinstance(rec, dict) and rec.get("root_id")]
    if not records:
        return {}
    roots = [str(rec.get("root_id")) for rec in records]
    mark = ""
    try:
        mark = _read_cache.fingerprint(cfg, room, records, board)
    except Exception:                      # noqa: BLE001 — кэш вторичен, точность важнее
        mark = ""
    try:
        candidates = app.call("engine_read", "waiting_candidates", ((cfg, board, roots), {}))
    except Exception:                      # noqa: BLE001 — отбор вторичен, точность важнее
        candidates = set(roots)
    if not isinstance(candidates, (set, frozenset, list, tuple)):
        candidates = set(roots)
    candidates = {str(rid) for rid in candidates}
    out: dict = {}
    for rec in records:
        root_id = str(rec.get("root_id"))
        if root_id not in candidates:
            continue
        try:
            items = waiting_items(app, room, rec)
        except Exception:                  # noqa: BLE001 — один запрос не валит экран
            continue
        # Ключ есть и у пустого списка: доска должна знать, что задача
        # проверена (0 видимых вопросов), а не брать старый счёт из сводки.
        out[root_id] = items
    if mark:
        try:
            _read_cache.store("today_waiting", room_id, mark, out, epoch=epoch)
        except Exception:                  # noqa: BLE001 — кэш вторичен
            pass
    return out


class LiveSources(today_mod.Sources):
    """Настоящие источники экрана: комнаты, реестр, бэклог, доска, разрешения.

    Читает каждый источник ровно один раз на комнату за запрос (``_memo``):
    ``build`` спрашивает состояние корней и разрешения в разных местах, а диск и
    доску дважды за один ответ трогать незачем.
    """

    def __init__(self, app) -> None:
        self.app = app
        self.cfg = app.cfg
        self._memo: dict = {}
        self._states: dict = {}

    # --- служебное ---
    def _once(self, key: tuple, build):
        if key in self._memo:
            return self._memo[key]
        value = build()
        self._memo[key] = value
        return value

    def _room_id(self, room) -> str:
        return str((room or {}).get("id") or "")

    # --- источники ---
    def rooms(self) -> list[dict]:
        return [room for room in self.app._rooms(include_archived=False)
                if isinstance(room, dict) and room.get("id") and not room.get("archived")]

    def requests(self, room: dict) -> list[dict]:
        room_id = self._room_id(room)
        return self._once(("requests", room_id),
                          lambda: self.app._records(room_id, quiet=True) or [])

    def states(self, room: dict) -> dict:
        room_id = self._room_id(room)
        if room_id in self._states:
            return self._states[room_id]
        records = self.requests(room)
        root_ids = [str(rec.get("root_id")) for rec in records if rec.get("root_id")]
        board = room.get("board") or getattr(self.app, "board", None)
        result: dict = {}
        if root_ids:
            found = self.app.call("engine_read", "today_states", ((self.cfg, board, root_ids), {}))
            result = found if isinstance(found, dict) else {}
        self._states[room_id] = result
        return result

    def backlog(self, room: dict) -> list[dict]:
        room_id = self._room_id(room)
        view = self._once(("backlog", room_id), lambda: self.app._backlog(room_id))
        items = (view or {}).get("items") if isinstance(view, dict) else view
        return [item for item in (items or []) if isinstance(item, dict)]

    def waiting(self, room: dict) -> dict | None:
        """Точные пункты «ждёт вас» по запросам комнаты (W27-FIX).

        Источник — тот же расчёт, что отдаёт `needs_you_count` страницы запроса:
        `_detail` → вопросы из ветки и ответы из реестра (`_answers_view`) →
        разрешения и единые состояния (`_approvals_view` → ``stale.decorate``).
        В «Ждёт вас» идут только вопрос, решение и разрешение; шаги остаются в
        «Просрочено/Ближайшие».

        Дешёво по времени: дорогая деталь собирается не для всех запросов комнаты,
        а только для тех, где в `metadata` карточек дерева правда есть вопросы или
        решения (`engine_read.waiting_candidates`, один проход по доске). На
        комнате из 50 запросов без вопросов деталей не собирается вовсе.
        """
        room_id = self._room_id(room)

        def build() -> dict:
            records = [rec for rec in self.requests(room) if isinstance(rec, dict) and rec.get("root_id")]
            if not records:
                return {}
            room_id = self._room_id(room)
            board = room.get("board") or getattr(self.app, "board", None)
            # 1.18.2: «ждёт вас» по запросам комнаты — самый дорогой пересчёт на
            # чтении (деталь+лента+ответы+разрешения по каждому запросу). Кэш по
            # отпечатку доски и файлов комнаты: пока на доске ничего не изменилось,
            # /api/today не пересчитывает это заново (TTL_LONG — только страховка).
            mark = ""
            try:
                mark = _read_cache.fingerprint(self.cfg, room, records, board)
                hit = _read_cache.lookup("today_waiting", room_id, mark,
                                         ttl=min(_read_cache.TTL_LONG, WAITING_FRESH_S))
                if isinstance(hit, dict):
                    return _copy.deepcopy(hit)
            except Exception:                  # noqa: BLE001 — кэш вторичен, точность важнее
                mark = ""
            if mark:
                # 1.18.4: отпечаток сменился — отдаём прошлый ответ мгновенно и
                # пересчитываем в одном фоновом потоке (не дольше swr_max).
                try:
                    stale = _read_cache.lookup_stale("today_waiting", room_id,
                                                     max_age=WAITING_FRESH_S)
                except Exception:              # noqa: BLE001
                    stale = None
                if isinstance(stale, dict):
                    started = _read_cache.epoch()

                    def refresh(_app=self.app, _cfg=self.cfg, _room=room,
                                _room_id=room_id, _board=board, _ep=started):
                        try:
                            fresh = _app._records(_room_id, quiet=True) or []
                        except Exception:      # noqa: BLE001
                            fresh = []
                        _waiting_compute(_app, _cfg, _room, _room_id, fresh, _board,
                                         epoch=_ep)

                    _read_cache.schedule("today_waiting:%s" % room_id, refresh)
                    return _copy.deepcopy(stale)
            return _waiting_compute(self.app, self.cfg, room, room_id, records, board)

        return self._once(("waiting", room_id), build)

    def approvals(self, room: dict) -> list[dict]:
        """Блокировки, которые правда ждут человека: только «можно разрешить» (W26-D1).

        W26-D1 (T1): недоговорная блокировка (`grantable:false`/execute_code) и жёсткий
        запрет (`floor`) в «Сегодня» не попадают — у них нет решения, которое человек
        может нажать, поэтому это не «ждёт вас», а статус. Закрытые автозакрытием
        (карточка завершилась) сюда тоже не идут.
        """
        room_id = self._room_id(room)

        def build() -> list[dict]:
            try:
                mod = self.app.mod("approvals")
            except Exception:                      # noqa: BLE001 — модуль может быть не готов
                return []
            states = self.states(room)
            roots = [str(root_id) for root_id, state in states.items()
                     if str((state or {}).get("status") or "") == "needs_you"]
            roots.sort()
            out: list[dict] = []
            for root_id in roots[:APPROVAL_SCAN_MAX]:
                try:
                    found = mod.collect(self.cfg, room, root_id)
                    waiting = mod.pending(found)   # состояние pending + есть действие
                except Exception:                  # noqa: BLE001 — блокировки вторичны
                    continue
                for item in waiting:
                    out.append({"request_id": root_id,
                                "profile": item.get("profile"),
                                "member_title": item.get("member_title"),
                                "description": item.get("description") or item.get("note") or "",
                                "at": item.get("at"),
                                "state": item.get("state"),
                                "mode": item.get("mode"),
                                "actionable": bool(item.get("actions")),
                                "closed": bool(item.get("closed_reason"))})
            return out

        return self._once(("approvals", room_id), build)

    def plan(self, room: dict) -> dict | None:
        room_id = self._room_id(room)
        return self._once(("plan", room_id),
                          lambda: self.app.call("plan", "load", ((self.cfg, room_id), {})))

    def stalled(self, room: dict) -> list[dict]:
        """Карточки без признаков жизни — из состояния сторожа зависаний (W25-M2).

        Читается только файл `data/state/<room>/watchdog.json`: доска в «Сегодня»
        не трогается, экран не ждёт sqlite.
        """
        room_id = self._room_id(room)

        def build() -> list[dict]:
            try:
                mod = self.app.mod("watchdog")
            except Exception:                      # noqa: BLE001 — модуль может быть не готов
                return []
            try:
                return mod.stalled(self.cfg, room) or []
            except Exception:                      # noqa: BLE001 — сторож вторичен
                return []

        return self._once(("stalled", room_id), build)


class TodayRoutes:
    """Обработчики экрана «Сегодня» (``self`` — экземпляр ``server.app.App``)."""

    def _limits_view(self, room: dict, rec: dict, detail: dict) -> None:
        """W38 K5(б): ``limits[]`` — остановки по лимитам/биллингу провайдера."""
        if not isinstance(detail, dict):
            return
        if detail.get("accepted") or detail.get("archived"):
            detail["limits"] = []
            detail["needs_you_limits"] = 0
            return
        try:
            items = detect_limits(detail)
        except Exception:  # noqa: BLE001 - лимиты вторичны для страницы
            items = []
        detail["limits"] = items
        detail["needs_you_limits"] = len(items)
        if items:
            detail["needs_you"] = True

    def _today_cache(self) -> dict:
        cache = getattr(self, "__today_cache", None)
        if not isinstance(cache, dict):
            cache = {}
            setattr(self, "__today_cache", cache)
        return cache

    def _today_mark(self, rooms) -> str:
        """Отпечаток данных всех комнат «Сегодня» (доска + файлы состояния).

        Пока он не изменился, готовый ответ отдаётся из кэша без пересборки;
        после смены доски/файлов ключ меняется, и ответ собирается заново
        (раньше ключом был только штамп последнего захода и TTL 10 с).
        """
        parts = []
        for room in rooms or []:
            room_id = str((room or {}).get("id") or "")
            if not room_id:
                continue
            try:
                records = self._records(room_id, quiet=True) or []
            except Exception:                  # noqa: BLE001 — отпечаток вторичен
                records = []
            try:
                parts.append(_read_cache.fingerprint(
                    self.cfg, room, records, room.get("board") or self.board))
            except Exception:                  # noqa: BLE001
                parts.append("")
        return "|".join(parts)

    def _invalidate_read_cache(self, room_id=None, keep_store: bool = False) -> None:
        """Сбросить кэш чтения и «Сегодня» после действия (ответ сразу свежий)."""
        try:
            if keep_store:
                _read_cache.bump_epoch()
            else:
                _read_cache.invalidate(room_id)
        except Exception:                      # noqa: BLE001 — кэш вторичен
            pass
        cache = getattr(self, "__today_cache", None)
        if isinstance(cache, dict):
            cache.clear()

    def h_today(self, query, body):
        """`GET /api/today` — что ждёт человека по всем комнатам (контракт §3.1).

        1.18.4: stale-while-revalidate. Если отпечаток сменился (шум живой
        системы, чужие сессии), отдаём прошлый ответ мгновенно и пересчитываем
        в одном фоновом потоке; дольше ``SWR_MAX_S`` (30 с) старый ответ не
        живёт. Действия пользователя сбрасывают кэш немедленно (``dispatch`` →
        ``_invalidate_read_cache``), поэтому после них ответ всегда свежий.
        """
        mod = self.mod("today")
        now = int(time.time())
        last = mod.last_visit(self.cfg)
        cache = self._today_cache()
        started = time.monotonic()
        rooms = [room for room in self._rooms(include_archived=False)
                 if isinstance(room, dict) and room.get("id") and not room.get("archived")]
        mark = self._today_mark(rooms)
        key = "%s|%s" % (last, mark)
        ttl = float(getattr(mod, "CACHE_TTL_S", 10.0))
        swr_max = float(getattr(_read_cache, "SWR_MAX_S", 30.0))
        hit = cache.get(key)
        if hit and started - hit[0] < ttl:
            return 200, hit[1], {"Cache-Control": "no-store"}
        # Прошлый ответ под другим отпечатком/устаревший по TTL: показать сразу,
        # пересчитать в фоне (один поток, без накладки; ключ "today" не дублируется).
        stale = None
        for entry in cache.values():
            if isinstance(entry, tuple) and len(entry) >= 2 and (
                    stale is None or entry[0] > stale[0]):
                stale = entry
        if stale is not None and 0 <= started - stale[0] <= swr_max:
            started_epoch = _read_cache.epoch()

            def rebuild(_mod=mod, _last=last, _key=key, _epoch=started_epoch, _cache=cache):
                with _TODAY_LOCK:
                    with self.engine():
                        payload = _mod.build(LiveSources(self), last_visit_at=_last,
                                             now=int(time.time()))
                    if _read_cache.epoch() != _epoch:
                        return                 # действие сбросило кэш — старый ответ не вернём
                    _cache.clear()
                    _cache[_key] = (time.monotonic(), payload)

            _read_cache.schedule("today", rebuild)
            return 200, stale[1], {"Cache-Control": "no-store"}
        with _TODAY_LOCK:                      # один расчёт на всех одновременных
            hit = cache.get(key)
            if hit and started - hit[0] < ttl:
                return 200, hit[1], {"Cache-Control": "no-store"}
            with self.engine():
                payload = mod.build(LiveSources(self), last_visit_at=last, now=now)
            spent = time.monotonic() - started
            if spent > 0.2:                     # контракт: ответ ≤ 200 мс — честно предупреждаем
                self.log.warning("сегодня: сборка ответа %.0f мс" % (spent * 1000))
            cache.clear()
            cache[key] = (time.monotonic(), payload)
        return 200, payload, {"Cache-Control": "no-store"}

    def h_today_seen(self, query, body):
        """`POST /api/today/seen` — отметить заход; идемпотентно, не чаще раза в 60 с."""
        mod = self.mod("today")
        with self.engine():
            result = mod.mark_seen(self.cfg)
        if not result.get("ok"):
            raise err(503, result.get("warning") or "Не удалось отметить заход",
                      code="state_unavailable")
        self._invalidate_read_cache(keep_store=True)   # «изменилось» — от новой отметки
        return 200, result, {"Cache-Control": "no-store"}


def install_today_routes(app_cls, routes: list) -> None:
    """Подключить экран «Сегодня» к ``App``: методы + строки таблицы маршрутов."""
    for name, value in vars(TodayRoutes).items():
        if name.startswith("__") or not callable(value):
            continue
        setattr(app_cls, name, value)
    existing = {(method, pattern) for method, pattern, _handler in routes}
    for method, pattern, handler in ROUTES:
        if (method, pattern) in existing:
            continue
        routes.append((method, _re.compile(pattern), handler))
