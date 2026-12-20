"""POST/PATCH/DELETE-хендлеры «Комнаты команды» — миксин для ``App`` (server/app.py).

Здесь всё, что меняет домен: комнаты, участники, создание запросов, действия над
ними, бэклог, обслуживание и adopt. Каждая запись идёт через движок канбана.
"""
from __future__ import annotations

import hashlib
import re
import time

try:  # пакетный и «плоский» импорт
    from . import config
    from . import attachments
    from . import answers as answers_mod
    from . import questions as questions_mod
    from . import decision_registry as dec_reg
    from . import idempotency as idem_mod
    from . import stale as stale_mod
    from . import archive as archive_mod
    from . import passports as passports_mod
    from . import tasks_board as board_mod
    from . import engine_write as engine_write_mod
    from . import thread as thread_mod
    from .app_common import (ACTION_ALLOWED, ACTION_REQUIRED, ACTION_TEXT, AUTHOR_MAXIM, BACKLOG_STATUSES,
                             MAX_ATTACH, MAX_NOTE, MAX_TEXT, PATCH_FIELDS, REPORT_KEY_RE, TASK_ID_RE,
                             UNASSIGN_VALUES, derive_title, err, has_nul, make_slug, profile_ok,
                             task_id_ok, text_too_long, try_call)
    from .http_util import ApiError
    # Режим критика (W13-E §9): поля комнаты и значения — из одного источника.
    from .rooms import (CRITIC_MODES, MAX_CRITIC_ROUND_CAP, MIN_CRITIC_ROUND_CAP,
                        DEFAULT_CRITIC_ROUND_CAP)
except ImportError:  # pragma: no cover
    import config  # type: ignore
    import attachments  # type: ignore
    import answers as answers_mod  # type: ignore
    import questions as questions_mod  # type: ignore
    import decision_registry as dec_reg  # type: ignore
    import idempotency as idem_mod  # type: ignore
    import stale as stale_mod  # type: ignore
    import archive as archive_mod  # type: ignore
    import passports as passports_mod  # type: ignore
    import tasks_board as board_mod  # type: ignore
    import engine_write as engine_write_mod  # type: ignore
    import thread as thread_mod  # type: ignore
    from app_common import (ACTION_ALLOWED, ACTION_REQUIRED, ACTION_TEXT, AUTHOR_MAXIM,  # type: ignore
                            BACKLOG_STATUSES, MAX_ATTACH, MAX_NOTE, MAX_TEXT, PATCH_FIELDS,
                            REPORT_KEY_RE, TASK_ID_RE, UNASSIGN_VALUES, derive_title, err, has_nul,
                            make_slug, profile_ok, task_id_ok, text_too_long, try_call)
    from http_util import ApiError  # type: ignore
    from rooms import (CRITIC_MODES, MAX_CRITIC_ROUND_CAP, MIN_CRITIC_ROUND_CAP,  # type: ignore
                       DEFAULT_CRITIC_ROUND_CAP)

#: Поля комнаты сверх общего списка — только критик (W13-E §9).
CRITIC_PATCH_FIELDS = frozenset({"critic_mode", "critic_round_cap"})


def remember_decision(cfg, room: dict, root_id: str, decision_id: str, status: str,
                      text=None, why=None) -> dict:
    """Записать решение в реестр комнаты сразу после действия владельца (W25 M1).

    Паспорт комнаты и контекст-пакет читают решения из реестра, поэтому снятие
    («неактуально») и отклонение должны становиться новой строкой журнала, а не
    ждать следующего приёма ответа. Сбой реестра не отменяет действие: оно уже
    сохранено в реестре ответов комнаты.
    """
    room_id = str((room or {}).get("id") or "")
    if not room_id:
        return {}
    try:
        written = dec_reg.set_status(cfg, room_id, "%s:%s" % (root_id, decision_id), status,
                                     by="user", why=why, source_request=root_id, text=text)
        if written:
            dec_reg.project_decisions(cfg, room_id)
            dec_reg.write_snapshot(cfg, room_id)
            dec_reg.write_mirror(cfg, room_id)
        return {"rows": len(written), "status": status}
    except Exception as exc:  # noqa: BLE001 - реестр не важнее действия
        return {"error": str(exc)[:200]}


def message_fingerprint(text: str, attach, urgent: bool, anchor=None) -> str:
    """Отпечаток сообщения для дедупликации (W20-C1 §1.3, B-39).

    Один автор (Михаил), текст без лишних пробелов, вложения, «срочность» и
    метка «к пункту» (W36-P2 K4): тот же текст с другой меткой — другое сообщение.
    Тот же отпечаток в окне 120 с ⇒ это повтор, а не второе сообщение.
    """
    anchor = anchor if isinstance(anchor, dict) else {}
    body = "\u0001".join([
        str(AUTHOR_MAXIM),
        " ".join(str(text or "").split()),
        "\u0000".join(str(path) for path in (attach or [])),
        "1" if urgent else "0",
        "%s\u0000%s\u0000%s" % (anchor.get("kind") or "", anchor.get("ref") or "",
                               anchor.get("label") or ""),
    ])
    return hashlib.sha1(body.encode("utf-8")).hexdigest()[:20]


#: Где в детали запроса лежит пункт каждого вида (контракт §1, ``stale.SECTIONS``).
ITEM_FIELD = {"question": "open_questions", "decision": "decisions",
              "step": "next_steps", "approval": "approvals"}


def _mark_item_state(payload: dict, kind: str) -> None:
    """Обновлённый пункт в ответе несёт поля §1: ``state``, ``closed``, ``actions``.

    W27-QA1: клиент кладёт присланный пункт в стор как есть (`request-store`:
    `answeredItem`), поэтому без `state` строка после «Не актуально» теряла
    состояние — «Вернуть» появлялось только после перезагрузки. Поля считает тот
    же модуль, что и при чтении (`stale.decorate`) — второго мнения нет.
    """
    item = payload.get(kind)
    field = ITEM_FIELD.get(kind)
    if not isinstance(item, dict) or not field:
        return
    try:
        stale_mod.decorate({field: [item]})
    except Exception:                    # noqa: BLE001 - ответ действия важнее разметки
        return
    payload.setdefault("state", item.get("state"))


class WriteRoutes:
    """Обработчики записи (``self`` — экземпляр ``server.app.App``)."""

    def h_kick(self, query, body):
        body = dict(body or {})
        # W13-F (§8): {"preview": true} — только посмотреть доску, ничего не запускать.
        # Нужно интерфейсу, чтобы понять, осмысленна ли кнопка «Проверить доску сейчас»;
        # работает и в песочнице: чтение доски безопасно, CLI не зовётся.
        if body.get("preview") is True:
            return 200, {"ok": True, "preview": True, "report": self._kick_report({"preview": True}),
                         "at": int(time.time())}, {}
        res = self._dispatch(body)
        payload = {"ok": True, "spawned": int(res.get("spawned") or 0),
                   "reclaimed": int(res.get("reclaimed") or 0),
                   "promoted": int(res.get("promoted") or 0),
                   "planned": res.get("planned") or [], "max": res.get("max"),
                   "report": res.get("report") or self._kick_report(res),
                   "dispatcher": self._dispatcher_short(), "at": int(time.time())}
        return 200, payload, {}

    # --- итог прохода (W13-F, §8): «запущено N, остальные ждут …» ---
    def _kick_report(self, res: dict) -> dict:
        """Понятный итог прохода по состоянию доски (``server/kick_report.py``).

        Только чтение; любая ошибка — пустой итог, проход из-за него не падает.
        """
        try:
            report = self.mod("kick_report").report(self.cfg, self.board, dict(res or {}))
        except Exception as exc:  # noqa: BLE001 - итог не должен ломать сам проход
            self.log.warning("kick_report: %s" % exc)
            return {}
        return report if isinstance(report, dict) else {}

    def _with_report(self, res) -> dict:
        """Добавить к результату прохода поле ``report`` (если его ещё нет)."""
        res = res if isinstance(res, dict) else {}
        if not isinstance(res.get("report"), dict) or not res.get("report"):
            res["report"] = self._kick_report(res)
        return res

    # --- диспетчер (D2) ---
    def _dispatch(self, body: dict) -> dict:
        """Проход диспетчера: песочница → 409, частота → 429, dry-run + `--max` + confirm.

        Порог карточек и список «кого запустим» считает ``engine_write``: там же
        dry-run перед реальным вызовом и отказ, если в списке есть чужая работа.
        """
        body = body if isinstance(body, dict) else {}
        if getattr(self.cfg, "sandbox", False):
            # D2: в песочнице агенты работают на реальных профилях/ключах — отказ
            raise ApiError(409, "В песочнице диспетчер не запускается: агенты работают на "
                                "реальных профилях и ключах. Запуск — только на боевом Hermes.",
                           code="sandbox_no_dispatch",
                           detail={"reason": "sandbox_no_dispatch"})
        mod = self.mod("engine_write")
        board = self.board
        guard = getattr(mod, "dispatch_guard", None)
        if callable(guard):
            reason = guard(self.cfg, board)
            if reason:
                raise ApiError(int(reason.get("status") or 409),
                               str(reason.get("message") or "Диспетчер недоступен"),
                               code=reason.get("code") or None,
                               detail=reason.get("detail") or {})
        max_cards = body.get("max")
        confirm = body.get("confirm") is True
        runner = getattr(mod, "dispatch_board", None)
        if not callable(runner):
            with self.engine():
                res = self.call("engine_write", "act",
                                ((self.cfg, board, None, "dispatch"),
                                 {"max": max_cards, "confirm": confirm}))
            return self._with_report(res)
        try:
            res = runner(self.cfg, board, max_cards=max_cards, confirm=confirm)
        except ApiError:
            raise
        except Exception as exc:  # noqa: BLE001 - доменная ошибка движка
            raise self._engine_failure(exc) from exc
        return self._with_report(res)

    def _engine_failure(self, exc: Exception) -> ApiError:
        """EngineWriteError → ApiError с верным статусом (409/429/400/404/502)."""
        status = getattr(exc, "http_status", None)
        code = getattr(exc, "code", None)
        detail = getattr(exc, "detail", None)
        message = (getattr(exc, "message_ru", None) or getattr(exc, "message", None)
                   or str(exc) or "Ошибка движка канбана")
        if not status:
            status = {"bad_request": 400, "forbidden": 403, "not_found": 404,
                      "conflict": 409}.get(code, 500)
            code = code if status != 500 else "engine_error"
        if status >= 500:
            self.log.error("движок: %s" % message, exc)
        return ApiError(int(status), str(message), code=code,
                        detail=detail if isinstance(detail, dict) else {})

    # --- комнаты ---
    def h_room_check_dir(self, query, body):
        """POST /api/rooms/check-dir {path} — «можно ли положить сюда папку проекта».

        Ничего не создаёт (GET-подобная проверка): права смотрим у ближайшего
        существующего родителя. Ответ — `check_dir` из `server/project_dir.py`.
        """
        path = body.get("path") if isinstance(body, dict) else None
        if path is not None and not isinstance(path, str):
            raise err(400, "path: нужен путь строкой", field="path")
        text = (path or "").strip()
        if len(text) > 400:
            raise err(400, "Путь слишком длинный — до 400 знаков", field="path")
        if has_nul(text):
            raise err(400, "В пути есть непечатаемый символ", field="path")
        with self.engine():
            result = self.call("project_dir", "check_dir", ((self.cfg, text), {}),
                               ((self.cfg,), {"path": text}))
        if not isinstance(result, dict):
            raise ApiError(502, "Не удалось проверить папку", detail={"path": text})
        return 200, result, {}

    def h_room_create(self, query, body):
        with self.engine():
            room = self.call("rooms", "create_room", ((self.cfg, dict(body)), {}))
        if not isinstance(room, dict) or not room.get("id"):
            raise ApiError(502, "Комната создана, но ответ пуст", detail={})
        return 201, self._room_detail(room), {"Location": "/api/rooms/" + str(room["id"])}

    def h_room_patch(self, query, body, room_id):
        self._room(room_id)
        bad = sorted(set(body) - PATCH_FIELDS - CRITIC_PATCH_FIELDS)
        if bad:
            raise err(400, "Поля нельзя менять", fields=bad,
                      allowed=sorted(PATCH_FIELDS | CRITIC_PATCH_FIELDS))
        # Режим критика (W13-E §9): три варианта в интерфейсе, два значения в API.
        if "critic_mode" in body and body.get("critic_mode") not in CRITIC_MODES:
            raise err(400, "Режим критика: «rounds» или «until_approved»",
                      field="critic_mode", value=body.get("critic_mode"),
                      allowed=list(CRITIC_MODES))
        if "critic_round_cap" in body:
            cap = body.get("critic_round_cap")
            if isinstance(cap, bool) or not isinstance(cap, int) \
                    or not MIN_CRITIC_ROUND_CAP <= cap <= MAX_CRITIC_ROUND_CAP:
                raise err(400, "Потолок раундов: целое от %d до %d"
                          % (MIN_CRITIC_ROUND_CAP, MAX_CRITIC_ROUND_CAP),
                          field="critic_round_cap", value=cap)
        if body.get("mode_default") not in (None, "auto"):
            raise err(400, "Режим swarm не поддерживается — только auto", field="mode_default")
        with self.engine():
            updated = self.call("rooms", "update_room", ((self.cfg, room_id, dict(body)), {}))
        if not isinstance(updated, dict):
            updated = self._room(room_id)
        return 200, self._room_detail(updated), {}

    def h_room_archive(self, query, body, room_id):
        room = self._room(room_id)
        before = bool(room.get("archived"))
        with self.engine():
            res = self.call("rooms", "archive_room", ((self.cfg, room_id), {}))
        changed = res.get("changed") if isinstance(res, dict) else None
        if changed is None:
            changed = not before
        fresh = res.get("room") if isinstance(res, dict) and isinstance(res.get("room"), dict) else None
        if fresh is None:
            fresh = self._room(room_id)
        return 200, {"ok": True, "changed": bool(changed), "room": self._room_summary(fresh)}, {}

    # --- этапы проекта: предложение руководителя (W20 §1.7, F-2) --------------
    def h_phases_proposal(self, query, body, room_id):
        """``POST /api/rooms/{id}/phases/proposal`` — принять или отклонить этапы.

        Тело: ``{action:"accept"|"accept_selected"|"reject", ids?:[...]}``.

        Принятые этапы ДОПИСЫВАЮТСЯ в конец списка комнаты: порядок, названия и
        удаления, сделанные человеком, не меняются (совпавший этап пропускается).
        Решение меняет два поля комнаты (``phases`` и ``phases_proposal``) одним
        движением под замком реестра — ``rooms.set_phases_state``.
        """
        room = self._room(room_id)
        if room.get("archived"):
            raise err(409, "Комната в архиве — этапы не меняются", room=room_id)
        body = body if isinstance(body, dict) else {}
        phase_mod = self.mod("phase_book")
        action = str(body.get("action") or "").strip()
        if action not in phase_mod.PROPOSAL_ACTIONS:
            raise err(400, "Действие: accept, accept_selected или reject", field="action",
                      value=action, allowed=list(phase_mod.PROPOSAL_ACTIONS))
        raw_ids = body.get("ids")
        chosen: list = []
        if raw_ids is not None:
            if not isinstance(raw_ids, list) or not all(isinstance(x, str) for x in raw_ids):
                raise err(400, "ids: список идентификаторов этапов", field="ids")
            chosen = [x.strip() for x in raw_ids if x.strip()]
        if action == "accept_selected" and not chosen:
            raise err(400, "Выберите хотя бы один этап", field="ids")
        proposal = phase_mod.proposal_of(room)
        if proposal is None:
            raise err(409, "Руководитель ещё не предлагал этапы — принимать нечего",
                      reason="no_proposal", room=room_id)
        if proposal.get("state") != "proposed":
            wanted = "rejected" if action == "reject" else "accepted"
            if proposal.get("state") == wanted:      # повторный клик — не ошибка
                return 200, {"ok": True, "action": action, "changed": False,
                             "state": proposal["state"],
                             "phases": phase_mod.norm(room.get("phases")) or [],
                             "proposal": proposal, "added": [], "skipped": [],
                             "text": phase_mod.state_text(proposal),
                             "room": self._room_detail(room)}, {}
            word = "принято" if proposal.get("state") == "accepted" else "отклонено"
            raise err(409, "Предложение этапов уже %s — решение принято" % word,
                      reason="already_decided", state=proposal.get("state"))
        try:
            decided = phase_mod.decide(room.get("phases") or [], proposal, action, chosen)
        except phase_mod.PhaseError as exc:
            raise err(400, exc.message, **dict(exc.detail or {})) from exc
        with self.engine():
            res = self.call("rooms", "set_phases_state",
                            ((self.cfg, room_id),
                             {"phases": decided["phases"], "proposal": decided["proposal"]}))
        fresh = res.get("room") if isinstance(res, dict) else None
        if not isinstance(fresh, dict) or not fresh.get("id"):
            fresh = self._room(room_id)
        try:                       # журнал комнаты: что именно решили (вторично)
            self.call("ingest", "log_phases_decision",
                      ((self.cfg, room_id, fresh, decided, action), {}))
        except Exception as exc:  # noqa: BLE001 - решение уже сохранено
            self.log.warning("журнал этапов %s: %s" % (room_id, exc))
        current = fresh.get("phases_proposal") or decided["proposal"]
        payload = {"ok": True, "action": action,
                   "changed": bool(res.get("changed")) if isinstance(res, dict) else True,
                   "state": current.get("state"),
                   "phases": fresh.get("phases") or [],
                   "proposal": current,
                   "added": list(decided.get("added") or []),
                   "skipped": list(decided.get("skipped") or []),
                   "text": phase_mod.state_text(current),
                   "room": self._room_detail(fresh)}
        return 200, payload, {}

    def h_phases_propose(self, query, body, room_id):
        """``POST /api/rooms/{id}/phases/propose`` — карточка «предложи этапы».

        Тело: ``{note?}``. Пока предложение ждёт решения, вторую карточку не
        ставим (409): сначала «принять» или «отклонить», иначе руководитель будет
        присылать одно и то же. Модели запускает штатный диспетчер, как у любого
        запроса — приложение само ничего не запускает.
        """
        room = self._room(room_id)
        if room.get("archived"):
            raise err(409, "Комната в архиве — этапы не предлагаются", room=room_id)
        body = body if isinstance(body, dict) else {}
        note = body.get("note")
        if note is not None and not isinstance(note, str):
            raise err(400, "note: нужен текст строкой", field="note")
        if has_nul(note or ""):
            raise err(400, "В пояснении есть непечатаемый символ", field="note")
        if len(note or "") > 2000:
            raise err(400, "Пояснение: %d знаков, а можно не больше 2000"
                      % len(note or ""), field="note", length=len(note or ""), limit=2000)
        phase_mod = self.mod("phase_book")
        pending = phase_mod.proposal_of(room)
        if pending and pending.get("state") == "proposed":
            raise err(409, "Руководитель уже предложил этапы — сначала примите или отклоните",
                      reason="proposal_pending", at=pending.get("at"),
                      text=phase_mod.state_text(pending))
        try:
            res = phase_mod.propose(self.cfg, room, note or "")
        except phase_mod.PhaseError as exc:
            raise err(409, exc.message, **dict(exc.detail or {})) from exc
        root_id = str(res.get("root_id") or "")
        payload = {"ok": True, "action": "phases_propose", "root_id": root_id,
                   "title": res.get("title"), "warning": res.get("warning"),
                   "request": self._summary_or_local(room, root_id, res.get("body") or "",
                                                     res.get("title") or "", False, "auto")}
        return 201, payload, {"Location": "/api/requests/" + root_id}

    def h_member_add(self, query, body, room_id):
        room = self._room(room_id)
        profile = str(body.get("profile") or "").strip()
        if not profile:
            raise err(400, "Нужен profile", field="profile")
        if body.get("role") not in (None, "worker", "critic", "observer"):
            raise err(400, "role: worker|critic|observer", field="role")
        roster = self._roster_names()
        if roster and profile not in roster:
            raise err(400, "Профиля нет в ростере", profile=profile, available=sorted(roster))
        if any((m or {}).get("profile") == profile for m in room.get("members") or []) \
                or profile in (room.get("orchestrator"), room.get("critic")):
            raise err(409, "Профиль уже в комнате", profile=profile)
        with self.engine():
            res = self.call("rooms", "add_member", ((self.cfg, room_id, dict(body)), {}))
        if isinstance(res, dict) and "members" in res:
            payload = {"member": res.get("member"), "members": res.get("members") or []}
        else:
            fresh = self._room(room_id)
            payload = {"member": res if isinstance(res, dict) else {"profile": profile},
                       "members": fresh.get("members") or []}
        return 201, payload, {}

    def h_member_remove(self, query, body, room_id, profile):
        room = self._room(room_id)
        if profile in (room.get("orchestrator"), room.get("critic")):
            raise err(409, "Это директор или критик комнаты — сначала смените его",
                      reason="room_lead", profile=profile)
        with self.engine():
            res = self.call("rooms", "remove_member", ((self.cfg, room_id, profile), {}))
        members = res.get("members") if isinstance(res, dict) else None
        if members is None:
            members = self._room(room_id).get("members") or []
        return 200, {"ok": True, "members": members}, {}

    def h_agent_label_put(self, query, body, room_id, profile):
        """PUT /api/rooms/{id}/agents/{profile}/label — подпись участника (WAVE13 §11).

        Тело: `{label}` — «Анна — финансы и экономика (CFO)» или пустая строка
        (вернуться к описанию профиля Hermes). Меняется только реестр комнаты:
        `profile.yaml`, `SOUL.md` и прочие файлы профиля не трогаются.
        """
        room = self._room(room_id)
        body = body if isinstance(body, dict) else {}
        label = body.get("label")
        if label is not None and not isinstance(label, str):
            raise err(400, "Подпись: нужен текст строкой", field="label")
        if has_nul(label or ""):
            raise err(400, "В подписи есть непечатаемый символ", field="label")
        profile = str(profile or "").strip()
        in_room = profile in [str((m or {}).get("profile") or "") for m in room.get("members") or []]
        if not in_room and profile not in (room.get("orchestrator"), room.get("critic")):
            raise err(404, "Участника нет в комнате", profile=profile, room=room_id)
        with self.engine():
            res = self.call("rooms", "set_member_label", ((self.cfg, room_id, profile, label or ""), {}))
        if not isinstance(res, dict):
            raise ApiError(502, "Подпись не сохранена — приложение не ответило",
                           detail={"room": room_id, "profile": profile})
        members = res.get("members")
        if members is None:
            members = self._room(room_id).get("members") or []
        # B-17: подписи руководителя и критика — отдельная карта реестра комнаты.
        role_labels = res.get("role_labels")
        if role_labels is None:
            role_labels = self._room(room_id).get("role_labels") or {}
        return 200, {"ok": True, "profile": res.get("profile") or profile,
                     "label": res.get("label") or "", "members": members,
                     "role_labels": role_labels}, {}

    def h_agent_notes_put(self, query, body, room_id, profile):
        """PUT /api/rooms/{id}/agents/{profile}/notes — особые указания участнику (WAVE9 §9).

        Тело: `{text}`. Профиль обязан быть в составе комнаты (иначе 400 по-русски),
        текст ≤ 8 000 знаков, пустой текст — очистка. Файлы профиля (SOUL.md,
        config.yaml, skills) НЕ меняются: указания живут только в реестре комнаты.
        Секреты в тексте — предупреждение (маска), не блокировка.
        """
        self._room(room_id)
        body = body if isinstance(body, dict) else {}
        text = body.get("text")
        if text is not None and not isinstance(text, str):
            raise err(400, "Указания: нужен текст строкой", field="text")
        if has_nul(text or ""):
            raise err(400, "В указаниях есть непечатаемый символ", field="text")
        if len(text or "") > 8000:
            raise err(400, "Указания: %d знаков, а можно не больше 8000. Сократите текст."
                      % len(text or ""), field="text", length=len(text or ""), limit=8000)
        with self.engine():
            res = self.call("agent_notes", "set",
                            ((self.cfg, room_id, profile, text or ""), {}))
        if not isinstance(res, dict):
            raise ApiError(502, "Указания не сохранены — приложение не ответило",
                           detail={"room": room_id, "profile": profile})
        payload = {"ok": True, "profile": res.get("profile") or profile,
                   "text": res.get("text") or "", "cleared": bool(res.get("cleared")),
                   "agent_notes": res.get("agent_notes") or {},
                   "warnings": res.get("warnings") or []}
        return 200, payload, {}

    # --- запросы ---
    def h_request_create(self, query, body, room_id):
        room = self._room(room_id)
        if room.get("archived"):
            raise err(409, "Комната в архиве — новые задачи недоступны", room=room_id)
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            raise err(400, "Текст задачи пуст", field="text")
        if has_nul(text):
            raise err(400, "В тексте есть NUL-байт", field="text")
        if len(text) > MAX_TEXT:
            raise err(400, text_too_long("Текст запроса", len(text), MAX_TEXT),
                      field="text", length=len(text), limit=MAX_TEXT)
        mode = body.get("mode") or room.get("mode_default") or "auto"
        if mode != "auto":
            raise err(400, "Режим swarm не поддерживается — только auto", field="mode", value=mode)
        critic = body.get("critic")
        critic = bool(room.get("critic_pass")) if critic is None else bool(critic)
        attach = body.get("attach") or []
        if not isinstance(attach, list):
            raise err(400, "attach: список путей", field="attach")
        if len(attach) > MAX_ATTACH:
            raise err(400, "attach: не больше %d путей" % MAX_ATTACH, field="attach",
                      count=len(attach))
        for path in attach:
            if not isinstance(path, str) or has_nul(path):
                raise err(400, "attach: путь должен быть непустой строкой", field="attach",
                          path=str(path))
        # W28-A (дефект 4): вложение человека не проверяем белым списком папок и
        # расширений — только «файл есть, это файл, читается». Секреты (`.env`,
        # ключи, токены) требуют явного «Всё равно прикрепить»:
        # `confirm_secret=true` в теле повторного запроса.
        # подтверждение «Всё равно прикрепить» — только явное true
        allow_secret = body.get("confirm_secret") is True
        try:
            attach = attachments.check_all(attach, allow_secret, limit=MAX_ATTACH)
        except attachments.AttachmentError as exc:
            raise err(exc.status, exc.message, exc.code, **exc.detail) from None
        title = body.get("title")
        user_title = False
        if title is not None:
            if not isinstance(title, str) or not title.strip():
                raise err(400, "title пуст", field="title")
            title = title.strip()
            if has_nul(title):
                raise err(400, "В заголовке есть NUL-байт", field="title")
            if len(title) > 120:
                raise err(400, "title длиннее 120 символов", field="title", length=len(title))
            user_title = True          # W17-B §4: имя задал человек — не перезаписываем
        else:
            title = derive_title(text)
        brief = body.get("brief", False)
        if not isinstance(brief, bool):
            raise err(400, "brief: ожидается да/нет", field="brief", value=brief)
        # W13-E §9: третий вариант раундов выбирается и при постановке запроса.
        critic_mode = body.get("critic_mode")
        if critic_mode is not None:
            if not isinstance(critic_mode, str) or critic_mode not in CRITIC_MODES:
                raise err(400, "Режим критика: «rounds» или «until_approved»",
                          field="critic_mode", value=critic_mode, allowed=list(CRITIC_MODES))
            if not critic:
                raise err(400, "Режим критика без критика: сначала включите проверку",
                          field="critic_mode", value=critic_mode)
        req_rounds = body.get("max_rounds")
        if req_rounds is not None:
            if isinstance(req_rounds, bool) or not isinstance(req_rounds, int) \
                    or not 1 <= req_rounds <= 5:
                raise err(400, "max_rounds: целое от 1 до 5", field="max_rounds",
                          value=req_rounds)
        return self._create(room, text, title, critic, attach, mode="auto", brief=brief,
                            critic_mode=critic_mode, max_rounds=req_rounds,
                            user_title=user_title)

    def h_request_actions(self, query, body, rid):
        action = body.get("action")
        if action not in ACTION_ALLOWED:
            raise err(400, "Неизвестное действие", action=action, allowed=list(ACTION_ALLOWED))
        if action == "set_owner_name":
            # W34-C1 (Д79): подпись владельца — общая настройка, не работа задачи:
            # архив и «принята» её не блокируют (иначе имя не сменить на старой задаче).
            return self._owner_action(dict(body), action)
        room, rec = self._find_record(rid)
        # W29-P4: у архивного запроса работа стоит — будить агентов нельзя. Разрешены
        # только возврат из архива и повторная архивация (она честно ответит «уже»).
        # Проверка вспомогательная: нет состояния на доске — действуем как раньше.
        if action not in ("archive", "unarchive"):
            try:
                state = self.call("engine_read", "request_states",
                                  ((self.cfg, room.get("board") or self.board, [rid]), {})) or {}
            except Exception:  # noqa: BLE001 — защита не должна превращаться в 501
                state = {}
            if str((state.get(rid) or {}).get("status") or "") == "archived":
                raise err(409, "Задача в архиве — сначала верните её из архива",
                          code="request_archived", rid=rid)
        # W30-D1: «Принята» — полная заморозка. У принятой задачи разрешены только
        # «Вернуть в работу», повторное «Принять» (честно ответит «уже принята») и
        # комментарий человеку: всё остальное запустило бы работу и модели. Проверка
        # до разбора тела, чтобы ни одно действие не просочилось в движок.
        if action not in ("accept", "reopen_accepted", "comment", "move", "svod_feedback",
                          # W34-G3 (P1-5): «это не повтор» — только отметка чтения в
                          # реестре ответов, работа/модели не запускаются. Принятая
                          # задача остаётся замороженной.
                          "question_unrepeat"):
            try:
                frozen = bool(passports_mod.is_accepted(self.cfg, room, rid))
            except Exception:  # noqa: BLE001 — защита не должна превращаться в 501
                frozen = False
            if frozen:
                raise err(409, "Задача принята — она заморожена. Нажмите «Вернуть в работу», "
                               "чтобы продолжить", code="request_accepted", rid=rid)
        if action in ("plan_item", "plan_approve", "plan_reopen", "branch_decide"):
            # W32-B1: «План задачи» — ответ человека по пункту, согласование плана,
            # «открыть заново», решение по ветке. Домен — `server/task_plan.py`
            # (`routes_task_plan.py::_plan_action`): ответ пишется в тред ПУНКТА, а не
            # в общую ленту; руководителю уходит одно явное сообщение на нажатие.
            return self._plan_action(room, rec, rid, dict(body), action)
        if action in ("spec_comment", "spec_approve", "spec_reopen"):
            # W33-S1 (Д66/Д67): ТЗ задачи. `spec_approve` = `plan_approve` (одно
            # одобрение ТЗ и плана), замечание уходит руководителю одним сообщением —
            # server/task_spec.py, server/routes_spec.py::_spec_action.
            return self._spec_action(room, rec, rid, dict(body), action)
        if action == "final_check_run":
            # 1.18.0 (A3): итоговая сверка только по кнопке (GET — чистое чтение).
            return self._final_check_action(room, rec, rid, dict(body))
        if action in ("pause_root", "start_root"):
            # 1.18.0 (B): пауза/пуск всей работы корня. Состояние переживает
            # перезапуск сервера; карточки останавливаются штатным card_stop.
            try:
                from . import root_control as rc_mod
            except ImportError:  # pragma: no cover
                import root_control as rc_mod  # type: ignore
            detail = {}
            try:
                detail = self._detail(room, rid, rec.get("extra_cards") or [])
            except Exception:  # noqa: BLE001 - пауза важнее детали
                detail = {}
            try:
                if action == "pause_root":
                    result = rc_mod.pause_root(self.cfg, room, rid, detail=detail,
                                               engine=self.mod("engine_write"),
                                               by=body.get("by") or "owner",
                                               reason=body.get("reason") or "")
                else:
                    result = rc_mod.resume_root(self.cfg, room, rid, detail=detail,
                                                engine=self.mod("engine_write"),
                                                by=body.get("by") or "owner")
            except rc_mod.RootControlError as exc:
                raise err(400, exc.message, code=exc.code, **exc.detail) from exc
            except Exception as exc:  # noqa: BLE001 - движок может быть недоступен
                raise err(502, "Не удалось изменить паузу задачи: %s" % str(exc)[:160],
                          code="root_pause_failed") from exc
            return 200, result, {"Cache-Control": "no-store"}
        if action == "svod_feedback":
            # W33-S3 (K3, Д68): замечание человека внутри свода — ОДНО сообщение
            # руководителю с якорями, «ждёт руководителя», пробуждение остановленного
            # (server/svod_feedback.py, server/routes_svod_feedback.py).
            return self._svod_feedback_action(room, rec, rid, dict(body))
        if action == "picture_request":
            # W33-S2 (K2, Д75): «Собрать картину» — просьба руководителю собрать
            # картину из УЖЕ готовых файлов и результатов. Отправка — механизм K3
            # (`svod_feedback.send_to_lead`), пока его нет — сообщение от человека.
            return self._picture_action(room, rec, rid, dict(body), action)
        if action in ("report_build", "report_import", "report_set_source",
                      "report_ask_answer"):
            # W33-R (K5) + W35-B (Д85): интерактивный отчёт задачи — построить по
            # РЕЗУЛЬТАТУ (строка ТЗ, ключевой файл, свод), выбрать другой источник
            # («это не тот результат»), ответить «что считать результатом», либо
            # превратить Markdown в отчёт. Модели не вызываются, реестр не меняется —
            # server/result_source.py, server/report_from_result.py,
            # server/routes_report_task.py.
            return self._report_action(room, rec, rid, dict(body), action)
        if action in ("accept", "reopen_accepted"):
            # W30-D1 §3: «Принять» (только из «Готово (по мнению системы)») и
            # «Вернуть в работу». Логика — `passports.py`, остановка карточек —
            # общий механизм `archive.stop_work`; здесь только HTTP и паспорт.
            return self._accept_action(room, rec, rid, body, action)
        if action == "move":
            # W31-A1: перемещение карточки по доске одним действием (мышь на
            # клиенте и кнопки в шапке задачи). `review→done` — это то же
            # «Принять», `done→working` — «Вернуть в работу», `review→working` —
            # «Вернуть на доработку», `working→review` — «Отправить на проверку».
            return self._move_action(room, rec, rid, body)
        if action == "resume_leader":
            # W32-A2 (Д32): «Продолжить» для руководителя, который остановился (корень в
            # triage/blocked и работы не ведёт). Решение — `svod_live.leader_state`,
            # запуск — штатный `engine_write.resume_card`.
            return self._resume_leader_action(room, rec, rid, body)
        if action in ("answer_option", "answer_custom", "explain_more", "postpone"):
            # W30-A §1: кнопки-варианты, «Свой ответ», «Ещё пояснить», «Отложить».
            # Первые три идут в существующий механизм ответа (`answer` /
            # `need_explanation`) — второго источника ответов не заводим; «Отложить»
            # пишет только отметку в реестре ответов комнаты.
            return self._question_w30_action(room, rec, rid, dict(body), action)
        if action in ("hint_agent", "trust_profile"):
            # W28-B (дефект 6): карточка «нельзя штатно» шлёт действие СВОИМ именем —
            # `{action:"hint_agent"|"trust_profile", approval_id, ttl?, note?}`. Раньше
            # имя не было в ACTION_ALLOWED, и кнопки отвечали 400 «Неизвестное действие»
            # ещё до логики, хотя серверное действие (`approvals.decide` →
            # `act_block`) было написано и протестировано. Контракт ОДИН: те же имена
            # принимаются и полем `decision` при `action:"approval"`.
            body = dict(body) if isinstance(body, dict) else {}
            body["action"] = "approval"
            body["decision"] = action
            return self._approval_action(room, rec, rid, body)
        if action == "approval":
            # W22-AP1 §2.2: «разрешить один раз / разрешать всегда / запретить» —
            # блокировка «опасной» команды в карточке. Свой обработчик: тело другое
            # (approval_id, decision, note), текст в карточку пишет он же.
            return self._approval_action(room, rec, rid, body)
        if action == "split_to_tasks":
            # W30-B §2: «Разбить на задачи» — карточка руководителю с просьбой
            # предложить ветки-подзадачи (server/routes_projects.py). Сами задачи
            # появятся только после согласия человека. Ничего не запускается само.
            return self._split_action(room, rec, rid, body)
        if action in ("package_build", "package_handover"):
            # W32-B2 (Д40): «Утверждённый пакет» — сборка двух файлов и передача
            # в другую комнату задачей без запуска работы (server/routes_package.py,
            # server/package_export.py). Второго источника согласованного нет: пакет
            # собирается из плана, ответов, решений и ветвей этой же задачи.
            return self._package_action(room, rec, rid, body, action)
        if action in ("dismiss", "restore"):
            # W27-E1 §1: ОДНО действие «Не актуально» / «Вернуть» на все виды пунктов
            # запроса — цель в `target{kind,id}`. Ведёт к существующим механизмам
            # (реестр ответов, реестр разрешений, бэклог шагов), второго источника нет.
            return self._stale_action(room, rec, rid, body, action)
        if action == "consent_undo":
            # 1.15.2: «Вернуть» из свёрнутой строки «Принято, передано руководителю»
            # (согласие по шагу/решению/разрешению и автоподтверждение).
            return self._consent_undo_action(room, rec, rid, body)
        if action == "leader_undo":
            # 1.17.0: «Изменить» у пункта, решённого руководителем автоматически:
            # вернуть владельцу со статусом «пересмотреть».
            return self._leader_undo_action(room, rec, rid, body)
        if action == "supervision_restore":
            # 1.16.0: «Вернуть» из закрытых надзором (служебная блокировка/вопрос).
            # Только отметка в состоянии комнаты — в доску ничего не пишется.
            try:
                from . import supervision as sup_mod
            except ImportError:  # pragma: no cover
                import supervision as sup_mod  # type: ignore
            try:
                result = sup_mod.restore(self.cfg, room, rid, dict(body))
            except sup_mod.SupervisionError as exc:
                raise err(400 if exc.code == "bad_request" else 409, exc.message,
                          code=exc.code, **exc.detail) from exc
            payload = {"ok": True, "action": "supervision_restore", "root_id": rid}
            payload.update(result)
            return 200, payload, {"Cache-Control": "no-store"}
        if action in ("card_stop", "card_resume", "card_model"):
            # W23-MG1 §2.8: действия над ОДНОЙ карточкой — остановить работу, продолжить,
            # сменить модель. Свой обработчик: тело другое (task_id, model, provider, note).
            return self._card_action(room, rec, rid, body, action)
        if action == "retry_after_fix":
            # 1.15.3: «Повторить после исправления» — не делать работы, пока причина
            # «исполнитель не запускается» (нет навыка / профиль не готов) ещё есть.
            return self._retry_after_fix_action(room, rec, rid, dict(body))
        kw: dict = {}
        for field in ("task_id", "question_id", "profile", "step_id", "decision_id"):
            if field in body and body.get(field) is not None:
                value = body.get(field)
                if not isinstance(value, str) or not value.strip():
                    raise err(400, "Поле %s должно быть непустой строкой" % field, field=field)
        for field in ("task_id", "question_id", "profile", "step_id", "decision_id", "title", "author"):
            value = body.get(field)
            if isinstance(value, str) and value.strip():
                kw[field] = value.strip()
        missing = [field for field in ACTION_REQUIRED.get(action, ()) if field not in kw]
        if missing:
            raise err(400, "Нужны поля: " + ", ".join(missing), missing=missing)
        if action in ACTION_TEXT:
            text = body.get("text")
            if text is not None and not isinstance(text, str):
                # W21-REV2: мусор вместо строки (число, список, объект) — отказ, а не
                # «пустой текст». Иначе `text: 123` + need_explanation молча уходил бы
                # стандартной просьбой, и человек не понял бы, куда делись его слова.
                raise err(400, "Поле text должно быть строкой", field="text",
                          value=str(text)[:80])
            if not isinstance(text, str) or not text.strip():
                # W21-Q1 (B-44): «Пояснить» работает и без текста — вопрос бывает
                # просто непонятен, писать нечего. Ответ без текста — по-прежнему отказ.
                if not (action == "answer" and body.get("need_explanation") is True):
                    raise err(400, "Нужен текст", field="text")
                text = ""
            if len(text) > MAX_NOTE:
                raise err(400, text_too_long("Текст", len(text), MAX_NOTE),
                          field="text", length=len(text), limit=MAX_NOTE)
            if has_nul(text):
                raise err(400, "В тексте есть NUL-байт", field="text")
            kw["text"] = text
        if action == "revise" and "task_id" not in kw:
            kw.pop("task_id", None)
        self._check_action_values(room, rec, rid, action, kw)
        # W29-P4: архив и возврат из архива — свой путь: меняется доска (корень и
        # дети) и служебные поля реестра. Один и тот же модуль для кнопки на
        # странице и для массового действия в списке (см. routes_archive.py).
        if action in ("archive", "unarchive"):
            payload = self._archive_request(room, rec, rid, action, body)
            payload["request"] = self._summary_or_local(
                room, rid, rec.get("text") or "", rec.get("title") or "",
                bool(rec.get("critic")), rec.get("mode") or "auto", rec.get("answers"))
            return 200, payload, {}
        # B-25: ключ идемпотентности — повторная доставка того же нажатия «Повторить»
        # не запускает действие второй раз, а получает сохранённый ответ (`duplicate: true`).
        retry_slot = ""
        if action == "retry" and body.get("idempotency_key") is not None:
            try:
                idem_key = idem_mod.ensure_key(body.get("idempotency_key"))
            except idem_mod.IdempotencyError as exc:
                raise err(400, exc.message, field="idempotency_key",
                          value=str(body.get("idempotency_key"))[:120]) from exc
            retry_slot = "%s:%s:%s" % (rid, kw.get("task_id") or "", idem_key)
            replayed = idem_mod.GUARD.replay(retry_slot, scope="retry")
            if replayed is not None:
                replayed["duplicate"] = True
                return 200, replayed, {}
        if action == "clone":
            return self._clone(room, rec, kw.get("title"))
        if action in ("critique", "revise"):
            return self._critic_action(room, rec, rid, action, kw)
        if action == "dispatch":
            res = self._dispatch(kw)
            payload = {"ok": True, "action": "dispatch",
                       "spawned": int(res.get("spawned") or 0),
                       "promoted": int(res.get("promoted") or 0),
                       "reclaimed": int(res.get("reclaimed") or 0),
                       "planned": res.get("planned") or [], "max": res.get("max"),
                       # W13-F (§8): итог прохода простыми словами (панель в интерфейсе)
                       "report": res.get("report") or self._kick_report(res),
                       "dispatcher": self._dispatcher_short()}
            payload["request"] = self._summary_or_local(
                room, rid, rec.get("text") or "", rec.get("title") or "",
                bool(rec.get("critic")), rec.get("mode") or "auto", rec.get("answers"))
            return 200, payload, {}
        if action == "decompose":
            status = self._request_status(room, rid, rec)
            if status not in ("queued", None):
                raise ApiError(409, "Задача уже разложена или не ждёт декомпозиции", code="conflict",
                               detail={"reason": "already_decomposed", "status": status,
                                       "rid": str(rid)})
        if action == "answer_remind":          # §2: «Напомнить руководителю»
            return self._remind_lead(room, rec, rid, kw)
        if action == "answers_resend":         # W17-B §3: накопленные ответы — только по клику
            return self._answers_resend(room, rec, rid)
        if action == "svod_refresh":           # W20-S1 §1.1 (B-36): «Обновить сейчас»
            return self._svod_refresh(room, rec, rid, body)
        if action == "second_opinion":         # W29B-Q4: проверка свода на другой модели
            return self.h_second_opinion_create(room, rec, rid, body)
        if action in ("step_agree", "step_comment", "step_move", "step_drop"):
            # §12: действия пользователя по шагу — «Согласен», «Прокомментировать»,
            # «Переместить», «Не согласен — убрать» (общий механизм ответа, §5/§6).
            return self._step_action(room, rec, rid, kw, action[len("step_"):], body)
        if action == "decision":
            # W19-D2 §1 (B-20): действие над решением «предложено».
            # W20-D1 §1.2 (B-37): сюда же приходят «Снять — неактуально» и «Вернуть».
            return self._decision_action(room, rec, rid, kw, body)
        if action == "question_dismiss":
            # W20-D1 §1.2 (B-38): «Это не вопрос» — для вопросов из карточек и
            # из комментариев руководителя (кандидаты под «Что решить…»).
            return self._question_dismiss(room, rec, rid, kw)
        if action == "question_unrepeat":
            # W34-G3 (P1-5): «Это не повтор, показать» — вернуть скрытый повтор.
            return self._question_unrepeat(room, rec, rid, kw)
        question = None
        need_explanation = body.get("need_explanation")
        if need_explanation is not None and not isinstance(need_explanation, bool):
            raise err(400, "need_explanation: true или false", field="need_explanation")
        before: dict = {}
        steps_before: list = []
        user_text = kw.get("text") or ""
        if action == "answer":
            before = self._detail(room, rid, rec.get("extra_cards"), rec.get("critic"),
                                  rec.get("answers"))
            question = self._find_question(room, rid, before, str(kw.get("question_id")),
                                           rec.get("answers"))
            if question is None:
                raise err(404, "Вопрос не найден", question_id=kw.get("question_id"))
            if question.get("answered"):
                raise err(409, "Вопрос уже отвечен", question_id=kw.get("question_id"))
            if question.get("dismissed"):
                raise err(409, "Этот вопрос вы сняли как «не вопрос»", question_id=kw.get("question_id"))
            # §3 / W17-B §2: встречный вопрос — ТОЛЬКО явная кнопка. Эвристика по
            # тексту больше не решает: она ошибалась на старых записях (B5). Текст,
            # похожий на просьбу пояснить, лишь подсказка для журнала.
            need_explanation = bool(need_explanation)
            if not need_explanation and answers_mod.explanation_hint({"text": user_text}):
                self._answer_hint_journal(room.get("id"), kw.get("question_id"))
            # W21-Q1 (B-44): пустое поле + «Пояснить» → стандартная просьба.
            # Дальше всё как у пояснения с текстом: метка в ветке, карточка
            # руководителю, статус `waiting_explanation`, вопрос остаётся открытым.
            if need_explanation and not answers_mod.norm(user_text):
                user_text = answers_mod.DEFAULT_EXPLAIN_TEXT
                kw["text"] = user_text
            # §1: ответ уходит в ветку с меткой, по которой видно, НА КАКОЙ вопрос отвечено
            kw["text"] = (answers_mod.explanation_comment(kw.get("question_id"), question.get("text"), user_text)
                          if need_explanation else
                          answers_mod.answer_comment(kw.get("question_id"), question.get("text"), user_text))
            steps_before = [s for s in (before.get("next_steps") or [])
                            if isinstance(s, dict) and s.get("id")]
        # W21-Q1 (B-44): двойное нажатие «Пояснить» в окне 120 с — ОДНА просьба.
        # Ключ — запрос, вопрос и текст просьбы (набрал другой текст — новая просьба).
        explain_slot = ""
        if action == "answer" and need_explanation:
            explain_slot = "%s:%s:%s" % (
                rid, kw.get("question_id") or "",
                hashlib.sha1(answers_mod.norm(user_text).encode("utf-8")).hexdigest()[:16])
            replayed = idem_mod.GUARD.replay(explain_slot, scope="answer_explain")
            if replayed is not None:
                replayed["duplicate"] = True
                return 200, replayed, {"Cache-Control": "no-store"}
        with self.engine():
            res = self.call("engine_write", "act",
                            ((self.cfg, room.get("board") or self.board, rid, action), dict(kw)))
        res = res if isinstance(res, dict) else {}
        payload = {"ok": True, "action": action}
        payload.update(res)
        answers = rec.get("answers") if isinstance(rec.get("answers"), dict) else None
        if action == "answer":
            # ответ храним в реестре: metadata карточки движок переписывать не даёт
            at = int(time.time())
            qid = str(kw.get("question_id"))
            # §4: ответ «нет/не нужно» снимает связанные шаги («снят по вашему ответу»)
            # W34 (C-13): «не знаю» — НЕ ответ: вопрос откладывается, шаги не трогаем.
            unknown = bool(not need_explanation
                           and questions_mod.answer_is_unknown(user_text))
            cancelled = [] if (need_explanation or unknown) \
                else self._cancel_steps(room, rid, before, question, user_text)
            # W29-Q9 §3: короткое подтверждение план не меняет — только запись в реестре
            # и одна строка «Учёл» в ленте; сессия руководителя не поднимается.
            quick = bool(not need_explanation and not unknown and not cancelled
                         and answers_mod.is_simple_ack(user_text))
            record = {"text": user_text, "at": at,
                      "answered": bool(not need_explanation and not unknown),
                      "status": ("waiting_explanation" if need_explanation
                                 else ("postponed" if unknown
                                       else ("no_change" if quick else "sent"))),
                      "question_text": str(question.get("text") or ""),
                      "steps_at_answer": [str(s.get("id")) for s in steps_before],
                      "unblocked": list(res.get("unblocked") or [])}
            if unknown:
                # Вкладка «От вас нужно» читает статус из реестра: без этой пометки
                # «не знаю» показывалось как «отвечен» (F2, C-13).
                record["answer_unknown"] = True
                record["postponed_at"] = at
                record["postpone_until"] = None
            if cancelled:
                record["cancelled_steps"] = cancelled
            if quick:
                record["quick"] = True
            updated = dict(answers or {})
            updated[qid] = record
            answers = updated
            self._save_answers(room, rid, answers)
            # W38-P2 (K3, Д119): ответ владельца — доставка привязанным дублям и
            # переоценка остальных открытых вопросов (без моделей).
            if not need_explanation and not unknown:
                try:
                    try:
                        from . import question_gate as gate_mod
                    except ImportError:         # pragma: no cover - плоский импорт
                        import question_gate as gate_mod  # type: ignore
                    gate_mod.on_answer(self.cfg, room, rid, qid, user_text, at=at,
                                       question=question, answer_id=qid)
                except Exception as exc:        # noqa: BLE001 - ответ важнее переоценки
                    self.log.warning("привратник вопросов после ответа %s: %s" % (rid, exc))
            # Волна 34 (A2): ответ «Продолжить» на вопрос о потолке стоимости возвращает
            # остановленную ПО ЛИМИТУ карточку в работу (штатный `card_resume`, свой
            # реестр остановленных по лимиту; ручные остановки не трогаем).
            try:
                resumed_cost = self.mod("cost_guard").resume_if_asked(
                    self.cfg, room, rid, user_text)
            except Exception as exc:  # noqa: BLE001 - ответ важнее возобновления
                self.log.warning("возобновление по потолку %s: %s" % (rid, exc))
                resumed_cost = []
            if resumed_cost:
                payload["resumed_cost"] = list(resumed_cost)
            # §2: руководитель получает ответ рабочей карточкой с контрактом реакции;
            # короткое подтверждение — только «Учёл» в ленте (W29-Q9).
            note = {}
            try:
                if unknown:
                    note = {}          # «не знаю» — не ответ: карточку руководителю не будим
                elif quick:
                    note = self.call("thread", "post_ack",
                                     ((self.cfg, room, rid, dict(question), user_text), {})) or {}
                else:
                    note = self.call("thread", "post_answer_note",
                                     ((self.cfg, room, rid, dict(question), user_text),
                                      {"need_explanation": bool(need_explanation)}),
                                     ((self.cfg, room, rid, dict(question), user_text), {})) or {}
            except ApiError as exc:
                self.log.warning("карточка-ответ %s: %s" % (rid, exc.message))
            payload["question"] = answers_mod.apply_question(dict(question or {}), record)
            payload["answer"] = {"question_id": qid, "text": user_text, "at": at,
                                 "state": record["status"],
                                 "label": answers_mod.STATE_RU[record["status"]],
                                 "needs_explanation": bool(need_explanation)}
            payload["steps"] = {"cancelled": cancelled,
                                "cancelled_label": answers_mod.CANCELLED_RU}
            for key in ("task_id", "merged", "routed_to"):
                if note.get(key) is not None:
                    payload.setdefault("note", {})[key] = note[key]
            payload["unblocked"] = list(res.get("unblocked") or [])
            # W32-A2 (Д42): ответ человека по пункту — это ЯВНОЕ сообщение руководителю
            # (карточка-ответ выше) и статус «ждёт руководителя», а не молчаливый
            # комментарий. Если руководитель к этому моменту остановился (корень в
            # triage/blocked), ответ возвращает его в работу штатным механизмом.
            leader = {}
            try:
                svod = self.mod("svod_live")
                state = svod.leader_state(before)
                leader = {"status": state.get("status") or "",
                          "stopped": bool(state.get("stopped")),
                          "card_id": state.get("card_id") or "",
                          "waiting": True, "label": svod.AWAIT_LEADER_LABEL}
                if state.get("stopped") and str(rid) not in payload["unblocked"] \
                        and not need_explanation and not unknown:
                    resumed = svod.resume_leader(self.cfg, room, before)
                    leader.update(resumed=bool(resumed.get("ok")),
                                  resumed_text=resumed.get("text") or "")
            except Exception as exc:  # noqa: BLE001 — отметка о руководителе вторична
                self.log.warning("состояние руководителя после ответа %s: %s" % (rid, exc))
            if leader:
                payload["leader"] = leader
            # W17-B §4: существенное уточнение — пересчитать название (в фоне, с паузой).
            # W29-Q9: короткое подтверждение не меняет содержание запроса и не будит
            # модель даже ради названия — только запись и «Учёл».
            if not quick:
                try:
                    self.mod("titles").maybe_refresh(self.cfg, room, dict(rec, answers=answers),
                                                     before, answers)
                except Exception as exc:  # noqa: BLE001 - название вторично
                    self.log.warning("название после ответа %s: %s" % (rid, exc))
        payload["request"] = self._summary_or_local(
            room, rid, rec.get("text") or "", rec.get("title") or "",
            bool(rec.get("critic")), rec.get("mode") or "auto", answers)
        if action == "comment":
            task_id = res.get("task_id") or rid
            payload["comment"] = self._last_comment(room, task_id) or {
                "id": 0, "author": kw.get("author") or "mikhail", "text": kw.get("text") or "",
                "at": int(time.time())}
        elif action == "reassign":
            payload["task"] = self._task_node(room, rid, rec, res.get("task_id") or kw.get("task_id"))
        if retry_slot:
            # Запомнили ответ: повторное нажатие получит его же и ничего не запустит.
            idem_mod.GUARD.remember(retry_slot, payload, scope="retry")
        if explain_slot:
            # W21-Q1 (B-44): та же просьба о пояснении в окне 120 с — не вторая.
            idem_mod.GUARD.remember(explain_slot, payload, scope="answer_explain")
        return 200, payload, {}

    # --- диалог по запросу (Блок A + Д1) ---
    def h_request_messages(self, query, body, rid):
        """Сообщение Михаила → руководителю комнаты (комментарий + карточка «Уточнение»).

        Рассылки на дочерние карточки нет: руководитель сам решает, кому передать
        (Д1). Ответ 201: ``{message, thread, routed_to, merged}``; поле ``thread`` —
        та же лента, что в ``RequestDetail``.
        """
        room, rec = self._find_record(rid)
        if room.get("archived"):
            raise err(409, "Комната в архиве — сообщения по запросу недоступны", room=room.get("id"))
        # W29-P4: запрос в архиве — работа стоит. Сообщение разбудило бы руководителя
        # (карточка + модель), поэтому сначала «Вернуть из архива».
        try:
            state = self.call("engine_read", "request_states",
                              ((self.cfg, room.get("board") or self.board, [rid]), {})) or {}
        except Exception:  # noqa: BLE001 — вспомогательная проверка, не повод для 501
            state = {}
        if str((state.get(rid) or {}).get("status") or "") == "archived":
            raise err(409, "Задача в архиве — верните её из архива, чтобы продолжить",
                      code="request_archived", rid=rid)
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            raise err(400, "Пустое сообщение — напишите текст", field="text")
        if has_nul(text):
            raise err(400, "В тексте есть NUL-байт", field="text")
        if len(text) > MAX_TEXT:
            raise err(400, text_too_long("Сообщение", len(text), MAX_TEXT),
                      field="text", length=len(text), limit=MAX_TEXT)
        attach = body.get("attach") or []
        if not isinstance(attach, list):
            raise err(400, "attach: список путей к файлам", field="attach")
        if len(attach) > MAX_ATTACH:
            raise err(400, "attach: не больше %d путей" % MAX_ATTACH, field="attach",
                      count=len(attach))
        for path in attach:
            if not isinstance(path, str) or not path.strip():
                raise err(400, "attach: путь должен быть непустой строкой", field="attach")
            if has_nul(path):
                raise err(400, "В пути вложения есть NUL-байт", field="attach")
        # W28-A (дефект 4): тут тоже нет белого списка папок — иначе уточнение по
        # запросу не приняло бы файл из «Загрузок» (тот же дефект, что у запроса).
        allow_secret = body.get("confirm_secret") is True
        try:
            attach = attachments.check_all(attach, allow_secret, limit=MAX_ATTACH)
        except attachments.AttachmentError as exc:
            raise err(exc.status, exc.message, exc.code, **exc.detail) from None
        urgent = body.get("urgent")
        if urgent is not None and not isinstance(urgent, bool):
            raise err(400, "urgent: true или false", field="urgent")
        # W36-P2 (K4): необязательная метка «к этому пункту». Кривая — 400 с
        # понятным русским текстом ДО записи (ни комментария, ни карточки).
        try:
            anchor = thread_mod.normalize_anchor(body.get("anchor"))
        except thread_mod.EngineWriteError as exc:
            raise err(400, exc.message_ru, exc.code, **dict(exc.detail or {})) from None
        # W20-C1 §1.3 (B-39): повтор нажатия не создаёт второе сообщение.
        # Ключ — `client_id` нажатия, и дополнительно «тот же текст от того же
        # автора» в окне 120 с: диктовка уходила дважды из двух окон вкладки.
        client_id = ""
        raw_cid = body.get("client_id")
        if raw_cid is not None:
            if not isinstance(raw_cid, str) or has_nul(raw_cid) or not raw_cid.strip() \
                    or len(raw_cid) > 120:
                raise err(400, "client_id: строка до 120 знаков", field="client_id")
            client_id = raw_cid.strip()
        slots = []
        if client_id:
            slots.append("%s:cid:%s" % (rid, client_id))
        slots.append("%s:txt:%s" % (rid, message_fingerprint(text, attach, bool(urgent), anchor)))
        for slot in slots:
            replay = idem_mod.GUARD.replay(slot, scope="messages")
            if replay is not None:
                # Прежний ответ как есть (та же запись ленты) + понятный признак.
                replay["duplicate"] = True
                replay["client_id"] = client_id
                return 200, replay, {"Cache-Control": "no-store"}
        with self.engine():
            res = self.call("thread", "post_message",
                            ((self.cfg, room, rid, text), {"attach": attach, "urgent": bool(urgent),
                                                           "anchor": anchor}),
                            ((self.cfg, room.get("id"), rid, text), {"attach": attach,
                                                                    "anchor": anchor}))
        if not isinstance(res, dict) or not res.get("message"):
            raise ApiError(502, "Сообщение записано, но ответ пуст — обновите страницу",
                           detail={"rid": rid})
        payload = {"message": res["message"], "thread": res.get("thread") or [],
                   "routed_to": res.get("routed_to"), "merged": bool(res.get("merged")),
                   "anchor": res.get("anchor")}
        # W36-P2 (K1): та же лента, что в детали, — с реакциями у сообщений человека.
        try:
            self._reaction_view(room, rid, payload)
        except Exception as exc:  # noqa: BLE001 - ответ важнее поля
            self.log.warning("реакция в ответе на сообщение %s: %s" % (rid, exc))
        for key in ("task_id", "status", "revision", "retry"):
            if res.get(key) is not None:
                payload[key] = res[key]
        payload["duplicate"] = False
        if client_id:
            payload["client_id"] = client_id
        # W23-MG1 §2.8: любое сообщение по запросу возобновляет карточки, остановленные
        # человеком («Продолжай» в чат = кнопка «Продолжить»): текст уже в ветке, агент
        # увидит его, когда стартует заново с контекстом карточки.
        resumed = self._resume_stopped_cards(room, rid, text)
        if resumed:
            payload["resumed"] = resumed
        # Помним ответ по всем ключам нажатия: повтор в окне 120 с получит его же.
        for slot in slots:
            idem_mod.GUARD.remember(slot, payload, scope="messages")
        return 201, payload, {"Location": "/api/requests/" + str(rid),
                              "Cache-Control": "no-cache"}

    def _resume_stopped_cards(self, room: dict, rid: str, text: str = "") -> list:
        """Возобновить карточки запроса, остановленные человеком (W23-MG1 §2.8).

        Ошибка возобновления не должна ломать отправку сообщения: текст уже в ветке,
        карточку можно поднять кнопкой «Продолжить».
        """
        if not self._has_mod("model_guard"):
            return []
        try:
            module = self.mod("model_guard")
            return list(module.resume_stopped(self.cfg, room, self.board, rid,
                                              note="сообщение пользователя") or [])
        except Exception as exc:  # noqa: BLE001 - сообщение важнее возобновления
            self.log.warning("возобновление карточек %s: %s" % (rid, exc))
            return []

    # --- название запроса: переименование и приоритет источников (W17-B §4) ---

    def _title_view(self, summary, rec):
        """Наложить название из реестра на сводку (``derived`` < ``llm`` < ``leader`` < ``user``)."""
        try:
            return self.mod("titles").overlay(summary, rec)
        except Exception as exc:  # noqa: BLE001 - название вторично
            self.log.warning("название сводки: %s" % exc)
            return summary

    def _title_fields(self, text: str, title: str, user: bool = False) -> dict:
        """Поля названия для новой записи реестра (``derived`` сразу, без моста)."""
        try:
            return self.mod("titles").seed(text, title, user=bool(user))
        except Exception as exc:  # noqa: BLE001 - запись обязана создаться
            self.log.warning("название нового запроса: %s" % exc)
            return {"title_short": (title or text or "")[:60], "title_source": "derived",
                    "title_locked": False}

    def h_request_patch(self, query, body, rid):
        """`PATCH /api/requests/{id}` — название пользователя и закрепление (W20-U3).

        Тело: ``{title}`` и/или ``{pinned}``.

        * Непустое ``title`` → ``title_source="user"``, ``title_locked=true``
          (автоматика и модель его больше не трогают); пустое значение снимает
          блокировку и возвращает автоматическое название.
        * ``pinned: true|false`` — закрепление запроса в реестре комнаты:
          закреплённые показываются сверху в «Недавнем» и в списках.

        Полный текст запроса не меняется. Исторический контракт (только `title`)
        работает как раньше: без `title` и без `pinned` — 400.
        """
        room, rec = self._find_record(rid)
        has_title = "title" in body
        has_pinned = "pinned" in body
        has_trust = "decision_trust" in body
        if not has_title and not has_pinned and not has_trust:
            raise err(400, "Нужно поле title, pinned или decision_trust", field="title")
        if has_trust:
            # 1.17.0: переопределение шкалы доверия на задачу (null — как в комнате).
            raw_trust = body.get("decision_trust")
            if raw_trust is None:
                value = None
            elif isinstance(raw_trust, bool) or not isinstance(raw_trust, int) \
                    or not 0 <= raw_trust <= 4:
                raise err(400, "decision_trust: целое от 0 до 4 или null",
                          field="decision_trust", value=raw_trust)
            else:
                value = int(raw_trust)
            try:
                self.call("registry", "update",
                          ((self.cfg, room.get("id"), rid, {"decision_trust": value}), {}))
            except Exception as exc:        # noqa: BLE001 - реестр недоступен
                raise ApiError(503, "Не удалось сохранить шкалу доверия — попробуйте ещё раз",
                               detail={"rid": rid, "error": str(exc)[:200]}) from exc
            rec = self.call("registry", "get", ((self.cfg, room.get("id"), rid), {})) or rec
            if not has_title and not has_pinned:
                summary = self._summary_or_local(
                    room, rid, rec.get("text") or "", rec.get("title") or "",
                    bool(rec.get("critic")), rec.get("mode") or "auto", rec.get("answers"))
                self._title_view(summary, rec)
                return 200, {"ok": True, "action": "decision_trust",
                             "decision_trust": value, "request": summary}, \
                    {"Cache-Control": "no-store"}
        if has_pinned:
            value = body.get("pinned")
            if value is None or isinstance(value, (dict, list)):
                raise err(400, "pinned: ожидается true или false", field="pinned", value=value)
            pinned = (value.strip().lower() in ("1", "true", "yes", "on")
                      if isinstance(value, str) else bool(value))
            try:
                self.call("registry", "set_pinned", ((self.cfg, room.get("id"), rid, pinned), {}))
            except ApiError:
                raise
            except Exception as exc:  # noqa: BLE001 - реестр недоступен
                raise ApiError(503, "Не удалось сохранить закрепление — попробуйте ещё раз",
                               detail={"rid": rid, "error": str(exc)[:200]}) from exc
            rec = self.call("registry", "get", ((self.cfg, room.get("id"), rid), {})) or rec
            if not has_title:
                summary = self._summary_or_local(
                    room, rid, rec.get("text") or "", rec.get("title") or "",
                    bool(rec.get("critic")), rec.get("mode") or "auto", rec.get("answers"))
                self._title_view(summary, rec)
                return 200, {"ok": True, "action": "pin" if pinned else "unpin",
                             "pinned": bool(pinned), "pinned_at": int(rec.get("pinned_at") or 0),
                             "request": summary}, {"Cache-Control": "no-store"}
        if not has_title:
            raise err(400, "Нужно поле title (пустая строка снимает блокировку)", field="title")
        title = body.get("title")
        if title is None:
            title = ""
        if not isinstance(title, str):
            raise err(400, "title: ожидается строка", field="title")
        if has_nul(title):
            raise err(400, "В названии есть NUL-байт", field="title")
        flat = " ".join(title.split())
        if len(flat) > 120:
            raise err(400, "title длиннее 120 символов", field="title", length=len(flat))
        try:
            updated = self.mod("titles").rename(self.cfg, room.get("id"), rid, flat)
        except ApiError:
            raise
        except Exception as exc:  # noqa: BLE001 - реестр недоступен
            raise ApiError(503, "Не удалось сохранить название — попробуйте ещё раз",
                           detail={"rid": rid, "error": str(exc)[:200]}) from exc
        if not isinstance(updated, dict):
            raise err(404, "Задача не найдена", rid=rid)
        summary = self._summary_or_local(
            room, rid, rec.get("text") or "", rec.get("title") or "",
            bool(rec.get("critic")), rec.get("mode") or "auto", updated.get("answers"))
        self._title_view(summary, updated)
        payload = {"ok": True, "action": "rename", "request": summary,
                   "pinned": bool(updated.get("pinned")),
                   "title_short": summary.get("title_short"),
                   "title_source": summary.get("title_source"),
                   "title_locked": summary.get("title_locked")}
        return 200, payload, {"Cache-Control": "no-store"}

    # --- ответы на вопросы: реестр, напоминание, шаги (W14-D §2, §4) ----------

    def _save_answers(self, room: dict, rid: str, answers: dict) -> None:
        """Записать реестр ответов (ошибка реестра не отменяет уже записанный ответ)."""
        try:
            self.call("registry", "update", ((self.cfg, room.get("id"), rid,
                                              {"answers": answers}), {}))
        except Exception as exc:  # noqa: BLE001 - комментарий уже записан
            self.log.error("реестр: ответ на вопрос %s не сохранён" % rid, exc)

    def _backlog_id(self, rid: str, step_id: str) -> str:
        """`ns_1` → `<rid>:ns_1` (id шага в бэклоге комнаты)."""
        text = str(step_id or "")
        return text if ":" in text else "%s:%s" % (rid, text)

    # --- накопленные ответы (W17-B §3, аудит B6) ------------------------------

    def _svod_refresh(self, room: dict, rec: dict, rid: str, body: dict):
        """«Обновить сейчас» (W20-S1 §1.1, B-36): версия свода по кнопке.

        Идёт ТЕМ ЖЕ путём, что автообновление и кнопка «Доработать с учётом ответов»:
        карточка доработки руководителю с дайджестом «что появилось после версии».
        Пока обновление идёт — `409` (второй раз не запускаем).
        """
        note = body.get("note", body.get("text")) or ""
        if not isinstance(note, str):
            raise err(400, "note: строка", field="note")
        note = note.strip()
        if len(note) > MAX_NOTE:
            raise err(400, text_too_long("Заметка", len(note), MAX_NOTE),
                      field="note", length=len(note), limit=MAX_NOTE)
        if has_nul(note):
            raise err(400, "В тексте есть NUL-байт", field="note")
        detail = self._detail(room, rid, rec.get("extra_cards"), rec.get("critic"),
                              rec.get("answers"))
        with self.engine():                    # доменные ошибки → 400/409 (app_common.err)
            res = self.mod("svod_live").refresh_now(self.cfg, room, rec, detail, note=note)
        payload = {"ok": True, "action": "svod_refresh",
                   "card_id": (res or {}).get("card_id"),
                   "behind": (res or {}).get("behind") or {}}
        # W33-S3 (Д56-сервер, K3): старое действие «Доработать/обновить свод» остаётся,
        # но пишется ТО ЖЕ сообщение руководителю — карточка доработки выше. Второй
        # доставки нет: только запись в «Ваши замечания», чтобы человек видел свой текст
        # и статус «ждёт руководителя» рядом с полем обсуждения.
        feed = {}
        if note:
            try:
                saved = self.mod("svod_feedback").record(
                    self.cfg, rid, note, None, "feedback", version=0, source="rework")
                feed = self.mod("svod_feedback").view(saved["store"])
            except Exception as exc:  # noqa: BLE001 - доработка уже запущена, запись вторична
                self.log.warning("замечание свода %s (доработка): %s" % (rid, exc))
        payload["svod_feedback"] = feed
        payload["message"] = ("Замечание отправлено руководителю — он выпустит новую версию "
                              "свода." if note else "Обновление свода запущено.")
        payload["to"] = "руководитель"
        payload["status"] = "ждёт руководителя"
        return 200, payload, {}

    def _resume_leader_action(self, room: dict, rec: dict, rid: str, body: dict):
        """``resume_leader`` — «Продолжить» для остановившегося руководителя (Д32).

        Сервер САМ решает, остановлен ли руководитель (корень в `triage`/`blocked`,
        живого запуска и живой работы детей нет) — интерфейсу не надо угадывать.
        Запуск идёт штатным механизмом движка (`svod_live.resume_leader` →
        `engine_write.resume_card` → `kanban_atomic.resume`): своего SQL нет.
        Если руководитель не остановлен — честный `409 not_stopped`, а не «ок».
        """
        detail = self._detail(room, rid, rec.get("extra_cards"), rec.get("critic"),
                              rec.get("answers")) or {}
        with self.engine():
            res = self.mod("svod_live").resume_leader(self.cfg, room, detail)
        res = res if isinstance(res, dict) else {}
        if not res.get("ok"):
            raise err(409, res.get("text") or "Руководитель не остановлен",
                      code="not_stopped", rid=rid, leader=res.get("leader") or {})
        payload = {"ok": True, "action": "resume_leader", "card_id": res.get("card_id"),
                   "text": res.get("text"), "steps": list(res.get("steps") or []),
                   "leader": res.get("leader") or {}}
        payload["request"] = self._summary_or_local(
            room, rid, rec.get("text") or "", rec.get("title") or "",
            bool(rec.get("critic")), rec.get("mode") or "auto", rec.get("answers"))
        return 200, payload, {"Cache-Control": "no-store"}

    def _answers_resend(self, room: dict, rec: dict, rid: str):
        """«Отправить руководителю накопленные ответы» — одно действие по клику.

        Собирает ответы реестра, у которых ЕСТЬ текст, нет просьбы пояснить и нет
        реакции руководителя (`sent`), в порядке вопросов ответа, и передаёт их
        одной карточкой (``thread.post_answers_digest``). Автоматически такие
        ответы не отправляются никогда: это запускает настоящего агента.
        """
        stored = rec.get("answers") if isinstance(rec.get("answers"), dict) else {}
        if not stored:
            raise ApiError(409, "Нечего отправлять: ответов на вопросы нет.",
                           code="conflict", detail={"reason": "nothing_to_resend", "pending": 0})
        detail = self._detail(room, rid, rec.get("extra_cards"), rec.get("critic"), stored)
        questions = [q for q in (detail.get("open_questions") or []) if isinstance(q, dict)]
        try:
            thread_items = self.call("thread", "get_thread",
                                     ((self.cfg, rid), {"room": room})) or []
        except Exception:  # noqa: BLE001 - без ленты реакций просто нет
            thread_items = []
        reactions = answers_mod.reactions_from_thread(thread_items, questions, stored,
                                                      lead=room.get("orchestrator"))
        order = {str(q.get("id")): index for index, q in enumerate(questions)}
        pending: list = []
        for qid, record in stored.items():
            if not isinstance(record, dict):
                continue
            text = answers_mod.norm(record.get("text"))
            if not text:
                continue
            state = answers_mod.state_of(record, reactions.get(str(qid)))
            if state != "sent":
                continue        # уже отреагировали / просьба пояснить / пустой ответ
            question_text = str(record.get("question_text") or "")
            if not question_text:
                found = next((q for q in questions if str(q.get("id")) == str(qid)), None)
                question_text = str((found or {}).get("text") or "")
            pending.append({"question_id": str(qid), "question_text": question_text,
                            "answer": text, "at": int(record.get("at") or 0),
                            "order": order.get(str(qid), len(order) + len(pending))})
        pending.sort(key=lambda item: (item["order"], item["at"]))
        if not pending:
            raise ApiError(409, "Нечего отправлять: на все ответы руководитель уже отреагировал.",
                           code="conflict",
                           detail={"reason": "nothing_to_resend", "pending": 0,
                                   "answers": len(stored)})
        # W20-C1 §1.3 (B-39): то же нажатие «Отправить накопленные ответы» в окне
        # 120 с не создаёт вторую карточку — отдаём прежний ответ. Ключ — состав
        # отправляемого: вопросы и тексты ответов (изменился ответ — новый ключ).
        digest = hashlib.sha1("\u0001".join(
            "%s\u0000%s" % (item["question_id"], item["answer"]) for item in pending
        ).encode("utf-8")).hexdigest()[:20]
        slot = "%s:%s" % (rid, digest)
        replayed = idem_mod.GUARD.replay(slot, scope="answers_resend")
        if replayed is not None:
            replayed["duplicate"] = True
            return 200, replayed, {"Cache-Control": "no-store"}
        with self.engine():
            res = self.call("thread", "post_answers_digest",
                            ((self.cfg, room, rid, [dict(item) for item in pending]), {}))
        res = res if isinstance(res, dict) else {}
        now = int(time.time())
        updated = {key: dict(value) if isinstance(value, dict) else value
                   for key, value in stored.items()}
        for item in pending:
            record = updated.get(item["question_id"]) or {}
            record["resent_at"] = now
            record["resend_count"] = int(record.get("resend_count") or 0) + 1
            updated[item["question_id"]] = record
        self._save_answers(room, rid, updated)
        payload = {"ok": True, "action": "answers_resend", "sent": len(pending),
                   "question_ids": [item["question_id"] for item in pending],
                   "task_id": res.get("task_id"), "at": res.get("at") or now,
                   "note": {"task_id": res.get("task_id"), "merged": res.get("merged"),
                            "routed_to": res.get("routed_to")}}
        payload["request"] = self._summary_or_local(
            room, rid, rec.get("text") or "", rec.get("title") or "",
            bool(rec.get("critic")), rec.get("mode") or "auto", updated)
        payload["duplicate"] = False
        idem_mod.GUARD.remember(slot, payload, scope="answers_resend")
        return 200, payload, {}

    def _answer_hint_journal(self, room_id, question_id) -> None:
        """Запись в журнал: текст похож на просьбу пояснить, но это ответ (B5).

        Только подсказка — статус ответа не меняется. Журнал вторичен: ошибка
        записи не мешает ответу.
        """
        if not room_id:
            return
        try:
            try:
                from .routes_read import _journal_once
            except ImportError:  # pragma: no cover
                from routes_read import _journal_once  # type: ignore
            _journal_once(self.cfg, room_id, "answer_hint",
                          "Ответ на вопрос %s похож на просьбу пояснить, но записан как ОТВЕТ "
                          "(решает только кнопка «Мне нужно пояснение»)." % question_id)
        except Exception as exc:  # noqa: BLE001 - журнал вторичен
            self.log.warning("журнал подсказки ответа: %s" % exc)

    def _cancel_steps(self, room: dict, rid: str, detail: dict, question: dict, text: str) -> list:
        """§4: ответ «нет/не нужно» снимает связанные шаги («снят по вашему ответу»)."""
        try:
            ids = answers_mod.steps_to_cancel((detail or {}).get("next_steps") or [], question, text)
        except Exception as exc:  # noqa: BLE001 - связка не должна ломать ответ
            self.log.warning("связка шагов %s: %s" % (rid, exc))
            return []
        out: list = []
        for step_id in ids:
            item_id = self._backlog_id(rid, step_id)
            try:
                if not self._has_mod("ingest"):
                    break
                ingest = self.mod("ingest")
                item = ingest.ensure_backlog_item(self.cfg, room.get("id"), item_id, detail)
                if item is None:
                    continue
                ingest.set_backlog_status(self.cfg, room.get("id"), item_id, "dismissed")
                out.append(step_id)
            except Exception as exc:  # noqa: BLE001 - шаг вторичен, ответ важнее
                self.log.warning("шаг %s не снят: %s" % (item_id, exc))
        return out

    def _remind_lead(self, room: dict, rec: dict, rid: str, kw: dict):
        """«Напомнить руководителю»: сигнал в ветке + отметка в реестре.

        W17-B §8 (аудит B-12): реакция ищется ТОЙ ЖЕ функцией и по ТОМУ ЖЕ списку
        вопросов, что окно вопроса (`answers.reaction_lookup`). Если реакция есть —
        409 всегда вместе с ответом и найденной реакцией: пользователь обязан
        увидеть, что именно руководитель ответил, а не сухое «уже ответил».
        """
        qid = str(kw.get("question_id") or "")
        answers = rec.get("answers") if isinstance(rec.get("answers"), dict) else {}
        record = answers.get(qid)
        if not isinstance(record, dict) or not str(record.get("text") or "").strip():
            raise err(404, "Ответ на этот вопрос не найден", question_id=qid)
        detail = self._detail(room, rid, rec.get("extra_cards"), rec.get("critic"), answers)
        questions = [q for q in (detail.get("open_questions") or []) if isinstance(q, dict)]
        question = self._find_question(room, rid, detail, qid, answers)
        if question is None:
            raise err(404, "Вопрос не найден", question_id=qid)
        if question not in questions:
            questions = questions + [question]     # вопрос из комментария (B-38)
        # Один поиск реакции: та же функция, тот же набор вопросов, что в окне.
        try:
            thread_items = self.call("thread", "get_thread", ((self.cfg, rid), {"room": room})) or []
        except Exception:  # noqa: BLE001 - лента не прочиталась, реакции просто нет
            thread_items = detail.get("thread") or []
        record, reaction = answers_mod.reaction_lookup(question, questions, answers,
                                                       thread_items, lead=room.get("orchestrator"))
        if not isinstance(record, dict):
            record = answers.get(qid) if isinstance(answers.get(qid), dict) else {}
        applied = answers_mod.apply_question(dict(question), record, reaction)
        if isinstance(reaction, dict) and reaction.get("status") in ("received", "applied", "no_change"):
            # Ответ показываем ВМЕСТЕ с «уже ответил» — иначе окно пустое (B-12).
            raise ApiError(409, "Руководитель уже ответил на этот вопрос", code="conflict",
                           detail={"reason": "already_answered", "question_id": qid,
                                   "answer": {"question_id": qid,
                                              "text": record.get("text") or applied.get("answer"),
                                              "at": record.get("at") or applied.get("answered_at"),
                                              "state": applied.get("answer_state"),
                                              "label": applied.get("answer_label")},
                                   "reaction": dict(reaction),
                                   "reaction_label": reaction.get("label") or applied.get("answer_label"),
                                   "question": applied})
        ago = 0
        if record.get("at"):
            ago = max(0, int((int(time.time()) - int(record["at"])) // 60))
        with self.engine():
            res = self.call("thread", "remind_lead",
                            ((self.cfg, room, rid, dict(question)), {"ago_min": ago}),
                            ((self.cfg, room, rid, dict(question)), {}))
        res = res if isinstance(res, dict) else {}
        record = dict(record, reminded_at=int(time.time()),
                      reminders=int(record.get("reminders") or 0) + 1)
        answers[qid] = record
        self._save_answers(room, rid, answers)
        payload = {"ok": True, "action": "answer_remind", "question_id": qid,
                   "reminded_at": record["reminded_at"], "reminders": record["reminders"],
                   "text": res.get("text"), "routed_to": res.get("routed_to"),
                   "reaction": None,
                   "question": answers_mod.apply_question(dict(question), record, None)}
        payload["request"] = self._summary_or_local(
            room, rid, rec.get("text") or "", rec.get("title") or "",
            bool(rec.get("critic")), rec.get("mode") or "auto", answers)
        return 200, payload, {}

    def _step_drop(self, room: dict, rec: dict, rid: str, kw: dict):
        """Обратная совместимость: «Убрать» шаг — это действие `step_drop`."""
        return self._step_action(room, rec, rid, kw, "drop", {})

    def _step_action(self, room: dict, rec: dict, rid: str, kw: dict, kind: str, body: dict):
        """Действие пользователя по шагу: согласен / прокомментировать / переместить / убрать.

        Пункт 12: статус шага ведёт руководитель, а пользователь может ВЛИЯТЬ на
        план — каждое действие уходит руководителю КАК ОТВЕТ НА ЭТОТ ШАГ (тот же
        механизм, что у вопросов, §5/§6): метка ``[Михаил · … шаг ns_x «…»]`` в
        ветке, запись в реестре, видимая реакция «принято / учтено / срок изменён /
        шаг убран». «Убрать» дополнительно снимает шаг в бэклоге комнаты.
        """
        body = body if isinstance(body, dict) else {}
        step_id = str(kw.get("step_id") or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_:\-]{1,64}", step_id):
            raise err(400, "Некорректный id шага", field="step_id", value=step_id[:80])
        # `<rid>:ns_1` → `ns_1` (id шага в бэклоге комнаты)
        if ":" in step_id:
            step_id = step_id.split(":", 1)[1]
        detail = self._detail(room, rid, rec.get("extra_cards"), rec.get("critic"),
                              rec.get("answers"))
        step = next((s for s in detail.get("next_steps") or []
                     if str(s.get("id")) == step_id), None)
        if step is None:
            raise err(404, "Шаг не найден", step_id=step_id)
        _dropped_now = [str(item) for item in (rec.get("steps_dropped") or [])]
        prev_actions = rec.get("step_actions") if isinstance(rec.get("step_actions"), dict) else {}
        prev_action = prev_actions.get(step_id) if isinstance(prev_actions.get(step_id), dict) else {}
        consent_undo = bool(kind == "restore"
                            and str(prev_action.get("kind") or "") in ("agree", "comment", "move"))
        if kind == "drop" and step_id in _dropped_now:
            raise ApiError(409, "Шаг уже снят как неактуальный", code="already_decided",
                           detail={"reason": "already_decided", "step_id": step_id,
                                   "state": "dismissed"})
        if kind == "restore" and step_id not in _dropped_now \
                and str(step.get("state")) != "dismissed" and not consent_undo:
            raise ApiError(409, "Шаг не был снят — возвращать нечего", code="already_decided",
                           detail={"reason": "already_decided", "step_id": step_id,
                                   "state": str(step.get("state") or "open")})
        action: dict = {"kind": kind, "at": int(time.time())}
        if kind == "comment":
            text = str(kw.get("text") or "").strip()
            if not text:
                raise err(400, "Нужен текст комментария", field="text")
            action["text"] = text
        if kind == "move":
            changed = False
            if "due" in body:
                due = body.get("due")
                if due is not None and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(due)):
                    raise err(400, "due: YYYY-MM-DD", field="due", value=str(due)[:40])
                action["due"] = str(due) if due else None
                changed = True
            if "owner" in body:
                owner = body.get("owner")
                if owner is not None:
                    owner = str(owner).strip()
                    if owner and owner != "mikhail" and not profile_ok(owner):
                        raise err(400, "owner: имя профиля", field="owner", value=owner[:80])
                action["owner"] = owner or None
                changed = True
            if "direction" in body:
                direction = str(body.get("direction") or "").strip()
                if direction not in ("up", "down"):
                    raise err(400, "direction: «up» или «down»", field="direction", value=direction)
                action["direction"] = direction
                changed = True
            if not changed:
                raise err(400, "Перемещение без изменений: срок, исполнитель или порядок",
                          field="due|owner|direction")
        updates: dict = {}
        actions = dict(rec.get("step_actions") or {})
        if consent_undo:
            actions.pop(step_id, None)          # 1.15.2: «Вернуть» снимает согласие
        else:
            actions[step_id] = action
        updates["step_actions"] = actions
        log = list(rec.get("steps_log") or [])
        log.append(dict(action, step_id=step_id, step_text=str(step.get("text") or "")[:300]))
        updates["steps_log"] = log[-80:]
        # 1.15.2: согласие по шагу попадает в историю одобрений (в т.ч. для
        # других задач комнаты — привратник одобрений автоподтверждает повторы).
        if kind == "agree":
            consents = [c for c in (rec.get("consents") or []) if isinstance(c, dict)]
            consents.append({"kind": "step", "id": step_id, "text": str(step.get("text") or ""),
                             "at": int(action.get("at") or time.time()), "root_id": str(rid)})
            updates["consents"] = consents[-200:]
        elif consent_undo:
            consents = [c for c in (rec.get("consents") or []) if isinstance(c, dict)
                        and not (str(c.get("kind") or "") == "step" and str(c.get("id") or "") == step_id)]
            updates["consents"] = consents[-200:]
        if kind == "move" and action.get("direction"):
            order = [str(item) for item in (rec.get("steps_order") or []) if str(item) != step_id]
            ids = [str(s.get("id")) for s in detail.get("next_steps") or [] if s.get("id")]
            order = order + [item for item in ids if item not in order]
            index = order.index(step_id) if step_id in order else -1
            if action["direction"] == "up" and index > 0:
                order[index - 1], order[index] = order[index], order[index - 1]
            elif action["direction"] == "down" and 0 <= index < len(order) - 1:
                order[index + 1], order[index] = order[index], order[index + 1]
            updates["steps_order"] = order
        elif kind == "move":
            order = [str(item) for item in (rec.get("steps_order") or [])]
            updates["steps_order"] = order
        dropped = [str(item) for item in (rec.get("steps_dropped") or [])]
        if kind == "drop":
            if step_id not in dropped:
                dropped.append(step_id)
            updates["steps_dropped"] = dropped
        elif kind == "restore":
            # W27-E1 §1: «Вернуть» снятый шаг — обратное к «Убрать», без второго хранилища.
            updates["steps_dropped"] = [item for item in dropped if item != step_id]
        try:
            self.call("registry", "update", ((self.cfg, room.get("id"), rid, updates), {}))
        except Exception as exc:  # noqa: BLE001 - метка в ветке важнее реестра
            self.log.error("реестр: действие по шагу %s не сохранено" % rid, exc)
        item_id = self._backlog_id(rid, step_id)
        if self._has_mod("ingest") and (kind in ("drop", "restore") or "due" in action):
            try:
                ingest = self.mod("ingest")
                ingest.ensure_backlog_item(self.cfg, room.get("id"), item_id, detail)
                status = "dismissed" if kind == "drop" else (
                    "open" if kind == "restore" else
                    str(step.get("state") or "open")
                    if str(step.get("state")) in ("open", "asked", "done") else "open")
                extra = {"due": action.get("due")} if "due" in action else {}
                ingest.set_backlog_status(self.cfg, room.get("id"), item_id, status, **extra)
            except Exception as exc:  # noqa: BLE001 - шаг вторичен, действие важнее
                self.log.warning("шаг %s не обновлён в бэклоге: %s" % (item_id, exc))
        # руководитель должен узнать о действии (ответ на шаг — механизм §5/§6/§12)
        mark = answers_mod.step_comment(kind, step_id, step.get("text"), action.get("text") or "",
                                        action.get("due"), action.get("owner"),
                                        action.get("direction"))
        try:
            with self.engine():
                self.call("engine_write", "act",
                          ((self.cfg, room.get("board") or self.board, rid, "comment"),
                           {"text": mark, "author": AUTHOR_MAXIM}))
        except Exception as exc:  # noqa: BLE001 - метка в реестре уже есть
            self.log.warning("сообщение о шаге %s не записано: %s" % (step_id, exc))
        view = answers_mod.apply_step(dict(step), None if consent_undo else action, None)
        if kind == "drop":
            view.update({"state": "dismissed", "state_label": "убран", "can_remove": False,
                         "can_agree": False, "can_drop": False})
        elif kind == "restore":
            # W27-E1 §1: шаг снова в работе — состояние и подпись как у обычного шага.
            # 1.15.2: сюда же приходит «Вернуть» согласие (шаг снова ждёт владельца).
            view.update({"state": "open", "state_label": answers_mod.STEP_STATUS_RU["open"],
                         "closed": False, "closed_reason": None,
                         "can_remove": True, "can_agree": True, "can_drop": True})
            if consent_undo:
                view["consent_undone"] = True
        payload = {"ok": True, "action": "step_" + kind, "step_id": step_id,
                   "step": view, "message": mark, "log": log[-5:],
                   "reaction_label": view.get("reaction_label"),
                   "pending_label": answers_mod.PENDING_RU}
        if kind == "drop":
            payload["dropped"] = dropped
        if kind == "restore":
            payload["restored"] = step_id
        payload["request"] = self._summary_or_local(
            room, rid, rec.get("text") or "", rec.get("title") or "",
            bool(rec.get("critic")), rec.get("mode") or "auto", rec.get("answers"))
        return 200, payload, {}

    # --- решения «предложено»: принять / отклонить / обсудить (W19-D2, B-20) ---

    def _decision_action(self, room: dict, rec: dict, rid: str, kw: dict, body: dict):
        """Действие Михаила над решением руководителя (B-20).

        Механизм тот же, что у ответов на вопросы и действий по шагам (W14-D §1–§4):

        * в ветке — метка ``[Михаил · решение d_x «текст решения»] Принять: …``;
        * в реестре — запись ``answers[d_x]`` с ``kind="decision"``; её читают деталь
          запроса, вкладка «От вас нужно» и счётчики, поэтому принятое/отклонённое сразу
          уходит из «Нужен ваш ответ» (данные API, без перезагрузки);
        * руководителю — карточка «Уточнение» с контрактом реакции
          (``metadata.reaction.outcome``), чтобы исход был явным, а не по словам.
        """
        body = body if isinstance(body, dict) else {}
        decision_id = str(kw.get("decision_id") or "").strip()
        if ":" in decision_id:                      # `<rid>:d_1` → `d_1`
            decision_id = decision_id.split(":", 1)[1]
        if not re.fullmatch(r"[A-Za-z0-9_\-]{1,64}", decision_id):
            raise err(400, "Некорректный id решения", field="decision_id", value=decision_id[:80])
        outcome = str(body.get("decision") or body.get("outcome") or "").strip().lower()
        if outcome in ("dismiss", "restore"):
            # W20-D1 §1.2 (B-37): «Снять — неактуально» и «Вернуть» — не ответ
            # руководителю, а фильтр списка; отдельная ветка, без карточки-запуска.
            return self._decision_status_action(room, rec, rid, decision_id, outcome, body)
        if outcome not in ("accept", "reject", "discuss"):
            raise err(400, "decision: принять/отклонить/обсудить/снять/вернуть",
                      field="decision",
                      allowed=["accept", "reject", "discuss", "dismiss", "restore"],
                      value=outcome[:40])
        text = body.get("text")
        text = text.strip() if isinstance(text, str) else ""
        if len(text) > MAX_NOTE:
            raise err(400, text_too_long("Текст", len(text), MAX_NOTE), field="text",
                      length=len(text), limit=MAX_NOTE)
        if has_nul(text):
            raise err(400, "В тексте есть NUL-байт", field="text")
        if outcome == "discuss" and not text:
            raise err(400, "Напишите или надиктуйте, что обсудить", field="text")
        detail = self._detail(room, rid, rec.get("extra_cards"), rec.get("critic"),
                              rec.get("answers"))
        decision = next((d for d in detail.get("decisions") or []
                         if isinstance(d, dict) and str(d.get("id")) == decision_id), None)
        if decision is None:
            raise err(404, "Решение не найдено", decision_id=decision_id)
        # W32-A1 §3 (Д50): двойное нажатие по тому же решению — ОДНА запись. Повтор в
        # окне 120 с не пишет ни метку в ветку, ни карточку руководителю, ни реестр.
        answers_now = rec.get("answers") if isinstance(rec.get("answers"), dict) else {}
        previous = answers_now.get(decision_id) if isinstance(answers_now.get(decision_id), dict) else {}
        moment = int(time.time())
        if str(previous.get("action") or "") == outcome \
                and moment - int(previous.get("at") or 0) <= 120:
            view = answers_mod.apply_decision(dict(decision), previous, None)
            payload = {"ok": True, "action": "decision", "decision_id": decision_id,
                       "decision": view, "duplicate": True,
                       "message": previous.get("text") or answers_mod.DECISION_ACTION_RU[outcome],
                       "action_label": answers_mod.DECISION_ACTION_RU[outcome],
                       "answer_label": view.get("answer_label"),
                       "pending_label": answers_mod.PENDING_RU}
            payload["request"] = self._summary_or_local(
                room, rid, rec.get("text") or "", rec.get("title") or "",
                bool(rec.get("critic")), rec.get("mode") or "auto", answers_now)
            return 200, payload, {}
        at = moment

        record = {"kind": "decision", "decision_id": decision_id,
                  "decision_text": str(decision.get("text") or ""),
                  "action": outcome,
                  "outcome": {"accept": "accepted", "reject": "rejected",
                              "discuss": "discuss"}[outcome],
                  "text": text or answers_mod.DECISION_ACTION_RU[outcome],
                  "user_text": text or None,
                  "at": at, "answered": True, "status": "sent",
                  "decision_status_at_answer": str(decision.get("status") or "proposed")}
        mark = answers_mod.decision_comment(outcome, decision_id, decision.get("text") or "", text)
        answers = dict(rec.get("answers") or {})
        answers[decision_id] = record
        self._save_answers(room, rid, answers)
        # 1.15.2: принятое решение — в историю одобрений комнаты (для
        # автоподтверждения повторов в этой и других задачах).
        if outcome == "accept":
            consents = [c for c in (rec.get("consents") or []) if isinstance(c, dict)]
            consents.append({"kind": "decision", "id": decision_id,
                             "text": str(decision.get("text") or ""),
                             "at": at, "root_id": str(rid)})
            try:
                self.call("registry", "update",
                          ((self.cfg, room.get("id"), rid, {"consents": consents[-200:]}), {}))
            except Exception as exc:  # noqa: BLE001 - история одобрений вторична
                self.log.warning("история одобрений %s: %s" % (rid, exc))
        # W25 M1: в реестр комнаты — сразу (паспорт читает только его).
        if outcome in ("accept", "reject"):
            remember_decision(self.cfg, room, rid, decision_id,
                              {"accept": "accepted", "reject": "rejected"}[outcome],
                              text=decision.get("text"), why=text or None)
        # Ветка: решение уходит руководителю тем же путём, что и ответ на вопрос.
        try:
            with self.engine():
                self.call("engine_write", "act",
                          ((self.cfg, room.get("board") or self.board, rid, "comment"),
                           {"text": mark, "author": AUTHOR_MAXIM}))
        except Exception as exc:  # noqa: BLE001 - запись в реестре уже есть
            self.log.warning("сообщение о решении %s не записано: %s" % (decision_id, exc))
        note: dict = {}
        try:
            note = self.call("thread", "post_decision_note",
                             ((self.cfg, room, rid, dict(decision), outcome, text),
                              {"quiet_merge": True}),
                             ((self.cfg, room, rid, dict(decision), outcome, text),
                              {"quiet_merge": True})) or {}
        except Exception as exc:  # noqa: BLE001 - карточка не важнее ответа
            self.log.warning("карточка-решение %s: %s" % (rid, exc))
        view = answers_mod.apply_decision(dict(decision), record, None)
        payload = {"ok": True, "action": "decision", "decision_id": decision_id,
                   "decision": view, "message": mark,
                   "action_label": answers_mod.DECISION_ACTION_RU[outcome],
                   "answer_label": view.get("answer_label"),
                   "pending_label": answers_mod.PENDING_RU,
                   "chain_hint": answers_mod.CHAIN_HINT}
        for key in ("task_id", "merged", "routed_to"):
            if note.get(key) is not None:
                payload.setdefault("note", {})[key] = note[key]
        payload["request"] = self._summary_or_local(
            room, rid, rec.get("text") or "", rec.get("title") or "",
            bool(rec.get("critic")), rec.get("mode") or "auto", answers)
        return 200, payload, {}

    # --- снятие и возврат решения, «это не вопрос» (W20-D1, B-37, B-38) ---

    def _thread_items(self, room: dict, rid: str) -> list:
        """Лента запроса для разбора вопросов руководителя (сбой — пустая лента)."""
        try:
            items = self.call("thread", "get_thread", ((self.cfg, rid), {"room": room})) or []
        except Exception as exc:  # noqa: BLE001 - лента вторична
            self.log.warning("лента %s: %s" % (rid, exc))
            return []
        return [item for item in items if isinstance(item, dict)]

    def _find_question(self, room: dict, rid: str, detail: dict, qid: str, answers=None) -> dict | None:
        """Вопрос по id: сначала из карточек запроса, затем из ленты (B-38).

        Вопросы руководителя из комментариев живут не в metadata, а в ленте — без
        этого поиска на них нельзя было бы ответить из «Нужен ваш ответ».
        """
        qid = str(qid or "")
        for question in (detail or {}).get("open_questions") or []:
            if isinstance(question, dict) and str(question.get("id")) == qid:
                return question
        # W30-A §1: смысловой дубль скрыт из основного списка, но ответить на него
        # всё равно можно (например, интерфейс успел показать старую копию) —
        # ищем и в скрытых, иначе кнопка ответа давала бы 404.
        for question in (detail or {}).get("hidden_duplicate_questions") or []:
            if isinstance(question, dict) and str(question.get("id")) == qid:
                return question
        if not qid:
            return None
        from_comment = answers_mod.questions_from_thread(
            self._thread_items(room, rid), lead=room.get("orchestrator"),
            dismissed=answers if isinstance(answers, dict) else None)
        for question in from_comment:
            if str(question.get("id")) == qid:
                return question
        return None

    def _decision_status_action(self, room: dict, rec: dict, rid: str, decision_id: str,
                                action: str, body: dict):
        """«Снять — неактуально» / «Вернуть» (W20-D1 §1.2, B-37).

        Снятое решение уходит из «Нужен ваш ответ» и из счётчиков, но остаётся в списке
        «Решения» серым — с возможностью вернуть. Руководителю это не карточка-запуск
        (он не должен просыпаться из-за уборки списка): только запись в реестре и
        короткая метка в ветке, чтобы было видно, что решение снято и почему.
        """
        body = body if isinstance(body, dict) else {}
        text = body.get("text")
        text = text.strip() if isinstance(text, str) else ""
        if len(text) > MAX_NOTE:
            raise err(400, text_too_long("Текст", len(text), MAX_NOTE), field="text",
                      length=len(text), limit=MAX_NOTE)
        if has_nul(text):
            raise err(400, "В тексте есть NUL-байт", field="text")
        detail = self._detail(room, rid, rec.get("extra_cards"), rec.get("critic"),
                              rec.get("answers"))
        decision = next((d for d in detail.get("decisions") or []
                         if isinstance(d, dict) and str(d.get("id")) == decision_id), None)
        if decision is None:
            raise err(404, "Решение не найдено", decision_id=decision_id)
        answers = dict(rec.get("answers") or {})
        entry = answers.get(decision_id) if isinstance(answers.get(decision_id), dict) else {}
        history = [item for item in (entry.get("history") or []) if isinstance(item, dict)]
        if not history and entry.get("action"):
            history = [{"action": str(entry.get("action")), "at": int(entry.get("at") or 0) or None,
                        "text": entry.get("user_text")}]
        at = int(time.time())
        history.append({"action": action, "at": at, "text": text or None})
        record = dict(entry)
        record.update({"kind": "decision", "decision_id": decision_id,
                       "decision_text": str(decision.get("text") or ""),
                       "action": action, "history": history,
                       "outcome": "dismissed" if action == "dismiss" else "proposed",
                       "text": text or answers_mod.DECISION_ACTION_RU[action],
                       "user_text": text or None, "at": at, "answered": True,
                       "status": "dismissed" if action == "dismiss" else "sent",
                       "decision_status_at_answer": str(decision.get("status") or "proposed")})
        answers[decision_id] = record
        self._save_answers(room, rid, answers)
        # W25 M1: снятие/возврат — новая строка реестра комнаты со ссылкой на прежнюю.
        remember_decision(self.cfg, room, rid, decision_id,
                          "dismissed" if action == "dismiss" else "proposed",
                          text=decision.get("text"), why=text or None)
        mark = answers_mod.decision_comment(action, decision_id, decision.get("text") or "", text)
        try:
            with self.engine():
                self.call("engine_write", "act",
                          ((self.cfg, room.get("board") or self.board, rid, "comment"),
                           {"text": mark, "author": AUTHOR_MAXIM}))
        except Exception as exc:  # noqa: BLE001 - запись в реестре уже есть
            self.log.warning("метка %s по решению %s не записана: %s" % (action, decision_id, exc))
        view = answers_mod.apply_decision(dict(decision), record, None)
        payload = {"ok": True, "action": "decision", "decision_id": decision_id,
                   "decision": view, "message": mark,
                   "action_label": answers_mod.DECISION_ACTION_RU[action],
                   "status": view.get("status"), "status_label": view.get("status_label"),
                   "status_hint": view.get("status_hint"),
                   "open": bool(view.get("open")), "muted": bool(view.get("status_muted"))}
        payload["decisions_summary"] = answers_mod.decision_summary(
            [view] + [d for d in detail.get("decisions") or []
                      if isinstance(d, dict) and str(d.get("id")) != decision_id])
        payload["request"] = self._summary_or_local(
            room, rid, rec.get("text") or "", rec.get("title") or "",
            bool(rec.get("critic")), rec.get("mode") or "auto", answers)
        return 200, payload, {}

    def _question_w30_action(self, room: dict, rec: dict, rid: str, body: dict, action: str):
        """Действия вопроса по контракту W30-A §1 (кнопки вариантов, свой ответ, отложить).

        Тело: ``{action, question_id, option_id?|text?}``. ``answer_option`` берёт
        подпись и последствие варианта и отвечает ими (в ветку уходит понятная
        строка, а не «o2»); ``answer_custom`` — текст человека как есть;
        ``explain_more`` — просьба пояснить (кнопка «Ещё пояснить»); ``postpone`` —
        «Отложить»: отметка в реестре ответов, вопрос вернётся сам.
        """
        body = body if isinstance(body, dict) else {}
        qid = str(body.get("question_id") or "").strip()
        if not qid:
            raise err(400, "Нужен question_id", field="question_id")
        if action == "postpone":
            return self._question_postpone(room, rec, rid, qid, body)
        answers = rec.get("answers") if isinstance(rec.get("answers"), dict) else {}
        detail = self._detail(room, rid, rec.get("extra_cards"), rec.get("critic"), answers)
        question = self._find_question(room, rid, detail, qid, answers)
        if question is None:
            raise err(404, "Вопрос не найден", question_id=qid)
        forwarded = {"action": "answer", "question_id": qid}
        if action == "answer_option":
            text = questions_mod.option_answer(question, body.get("option_id"))
            if not text:
                raise err(400, "У вопроса нет такого варианта",
                          field="option_id", value=str(body.get("option_id") or "")[:60],
                          options=[str((o or {}).get("id")) for o in question.get("options") or []
                                   if isinstance(o, dict)])
            forwarded["text"] = text
        elif action == "answer_custom":
            forwarded["text"] = body.get("text")
        else:                                    # explain_more — «Ещё пояснить»
            forwarded["need_explanation"] = True
            if isinstance(body.get("text"), str) and body.get("text").strip():
                forwarded["text"] = body.get("text")
        status, payload, headers = self.h_request_actions({}, forwarded, rid)
        if isinstance(payload, dict):
            # Что именно нажали — чтобы интерфейс подсветил выбранный вариант.
            payload["action"] = action
            payload["question_id"] = qid
            if action == "answer_option":
                payload["option_id"] = str(body.get("option_id") or "")
        return status, payload, headers

    def _question_postpone(self, room: dict, rec: dict, rid: str, qid: str, body: dict):
        """«Отложить»: вопрос не ждёт сейчас, но и не закрыт — вернётся сам (W30-A §1).

        Срок: ``until`` (unixtime) или ``hours`` (1–168, по умолчанию 24). Вопрос
        остаётся в списке со своим состоянием: из счётчиков «нужен ответ» он уходит
        до срока, а «Не актуально»/«Вернуть» остаются рабочими кнопками.
        """
        if not re.fullmatch(r"[A-Za-z0-9_\-]{1,64}", qid):
            raise err(400, "Некорректный id вопроса", field="question_id", value=qid[:80])
        answers = dict(rec.get("answers") or {}) if isinstance(rec.get("answers"), dict) else {}
        detail = self._detail(room, rid, rec.get("extra_cards"), rec.get("critic"), answers)
        question = self._find_question(room, rid, detail, qid, answers)
        if question is None:
            raise err(404, "Вопрос не найден", question_id=qid)
        if question.get("answered"):
            raise err(409, "Вопрос уже отвечен", question_id=qid)
        at = int(time.time())
        until = body.get("until")
        if until is not None:
            if isinstance(until, bool) or not isinstance(until, int) or until <= at:
                raise err(400, "until — время в будущем (unixtime)", field="until", value=until)
        else:
            hours = body.get("hours", 24)
            if isinstance(hours, bool) or not isinstance(hours, int) or not 1 <= hours <= 168:
                raise err(400, "hours: целое от 1 до 168", field="hours", value=hours)
            until = at + hours * 3600
        record = {"kind": "question", "question_id": qid,
                  "question_text": str(question.get("text") or ""),
                  "status": "postponed", "answered": False, "text": "",
                  "at": at, "postponed_at": at, "postpone_until": until,
                  "source": question.get("source") or "card"}
        answers[qid] = record
        self._save_answers(room, rid, answers)
        view = answers_mod.apply_question(dict(question), record)
        when = time.strftime("%d.%m в %H:%M", time.localtime(until))
        payload = {"ok": True, "action": "postpone", "question_id": qid, "question": view,
                   "state": "postponed", "postpone_until": until,
                   "message": "Вопрос отложен до %s. «Вернуть» — если нужно ответить раньше." % when,
                   "request": self._summary_or_local(
                       room, rid, rec.get("text") or "", rec.get("title") or "",
                       bool(rec.get("critic")), rec.get("mode") or "auto", answers)}
        return 200, payload, {"Cache-Control": "no-store"}

    def _leader_undo_action(self, room: dict, rec: dict, rid: str, body: dict):
        """«Изменить»: отменить решение руководителя (авто), вернуть пункт владельцу."""
        body = body if isinstance(body, dict) else {}
        target = body.get("target") if isinstance(body.get("target"), dict) else {}
        kind = str(target.get("kind") or body.get("kind") or "").strip().lower()
        ident = str(target.get("id") or body.get("id") or "").strip()
        if kind not in stale_mod.KINDS:
            raise err(400, "kind: question|decision|approval|step", field="target.kind",
                      allowed=list(stale_mod.KINDS), value=kind[:40])
        if not ident:
            raise err(400, "Нужен id пункта", field="target.id")
        try:
            try:
                from . import importance as imp_mod
            except ImportError:             # pragma: no cover
                import importance as imp_mod  # type: ignore
            result = imp_mod.undo(self.cfg, room, rid, kind, ident)
        except Exception as exc:            # noqa: BLE001 - понятная ошибка вместо 500
            raise ApiError(503, "Не удалось вернуть пункт — попробуйте ещё раз",
                           detail={"rid": rid, "error": str(exc)[:200]}) from exc
        payload = {"ok": True, "action": "leader_undo", "target": {"kind": kind, "id": ident},
                   "restored": True, "review_state": "пересмотреть",
                   "message": result.get("message") or "Пункт возвращён вам — статус «пересмотреть»."}
        payload["request"] = self._summary_or_local(
            room, rid, rec.get("text") or "", rec.get("title") or "",
            bool(rec.get("critic")), rec.get("mode") or "auto", rec.get("answers"))
        return 200, payload, {"Cache-Control": "no-store"}

    def _consent_undo_action(self, room: dict, rec: dict, rid: str, body: dict):
        """«Вернуть» из свёрнутой строки «Принято, передано руководителю» (1.15.2).

        Отменяет согласие по шагу (снова ждёт), решение (снова «предложено»),
        разрешение (возврат в реестр) и автоподтверждение/автозакрытие привратника
        (отметка ``consent_undo`` не даёт закрыть пункт снова).
        """
        body = body if isinstance(body, dict) else {}
        target = body.get("target")
        if not isinstance(target, dict):
            raise err(400, "Нужно поле target: {kind, id}", field="target")
        kind = str(target.get("kind") or "").strip().lower()
        ident = str(target.get("id") or "").strip()
        if kind not in stale_mod.KINDS:
            raise err(400, "kind: question|decision|approval|step", field="target.kind",
                      allowed=list(stale_mod.KINDS), value=kind[:40])
        if not ident:
            raise err(400, "Нужен id пункта", field="target.id")
        # 1) отметка «Вернуть»: привратник больше не подтверждает этот пункт сам
        try:
            try:
                from . import approval_gate as agate
            except ImportError:  # pragma: no cover
                import approval_gate as agate  # type: ignore
            agate.mark_undo(self.cfg, room, rid, kind, ident)
        except Exception as exc:  # noqa: BLE001 - отметка вторична для действия
            self.log.warning("отметка возврата %s: %s" % (ident, exc))
        if kind == "decision":
            # Снять принятое решение (и автоподтверждённое, у которого нет записи
            # пользователя): штатное «Вернуть» решения → снова «предложено».
            status, payload, headers = self._decision_action(
                room, rec, rid, {"decision_id": ident},
                {"decision": "restore", "text": "Возвращено владельцем"})
            if isinstance(payload, dict):
                payload["action"] = "consent_undo"
                payload["target"] = {"kind": kind, "id": ident}
                payload["restored"] = True
            return status, payload, headers
        if kind == "step":
            prev_actions = rec.get("step_actions") if isinstance(rec.get("step_actions"), dict) else {}
            prev = prev_actions.get(ident) if isinstance(prev_actions.get(ident), dict) else {}
            if str(prev.get("kind") or "") in ("agree", "comment", "move"):
                status, payload, headers = self._step_action(
                    room, rec, rid, {"step_id": ident}, "restore", {})
                if isinstance(payload, dict):
                    payload["action"] = "consent_undo"
                    payload["target"] = {"kind": kind, "id": ident}
                    payload["restored"] = True
                return status, payload, headers
        if kind == "approval":
            # Настоящее разрешение (выданное) возвращаем в реестре; автоподтверждённое
            # привратником в реестре не менялось — достаточно отметки выше.
            try:
                mod = self._approvals_mod()
                items = mod.collect(self.cfg, room, rid, (rec or {}).get("extra_cards"))
                item = next((row for row in items if isinstance(row, dict)
                             and str(row.get("id") or "") == ident), None)
                if item and str(item.get("state") or "") in ("granted_once", "granted_always"):
                    payload = mod.undo_decision(self.cfg, room, rid, ident,
                                                extra=(rec or {}).get("extra_cards"))
                    payload["action"] = "consent_undo"
                    payload["target"] = {"kind": kind, "id": ident}
                    payload["restored"] = True
                    return 200, payload, {"Cache-Control": "no-store"}
            except Exception as exc:  # noqa: BLE001 - вернуть отметкой всё равно можно
                self.log.warning("возврат разрешения %s: %s" % (ident, exc))
        payload = {"ok": True, "action": "consent_undo", "target": {"kind": kind, "id": ident},
                   "restored": True, "message": "Пункт снова ждёт вашего решения."}
        payload["request"] = self._summary_or_local(
            room, rid, rec.get("text") or "", rec.get("title") or "",
            bool(rec.get("critic")), rec.get("mode") or "auto", rec.get("answers"))
        return 200, payload, {"Cache-Control": "no-store"}

    def _stale_action(self, room: dict, rec: dict, rid: str, body: dict, action: str):
        """«Не актуально» / «Вернуть» для вопроса, решения, разрешения и шага (W27-E1 §1).

        Тело: ``{action:"dismiss"|"restore", target:{kind, id}, reason?}``. Второго
        источника нет: вопрос — реестр ответов комнаты, решение — тот же реестр,
        разрешение — реестр разрешений, шаг — ``steps_dropped`` и бэклог. Ответ —
        обновлённый пункт; счётчик запроса интерфейс берёт из ``needs_you_count``
        при следующем чтении (или сразу из ``payload["needs_you_count"]``, если оно есть).

        ``409 already_decided`` — не ошибка интерфейса: пункт уже снят/решён, клиент
        тихо перерисовывает состояние.
        """
        body = body if isinstance(body, dict) else {}
        target = body.get("target")
        if not isinstance(target, dict):
            raise err(400, "Нужно поле target: {kind, id}", field="target")
        kind = str(target.get("kind") or "").strip().lower()
        ident = str(target.get("id") or "").strip()
        if kind not in stale_mod.KINDS:
            raise err(400, "kind: question|decision|approval|step", field="target.kind",
                      allowed=list(stale_mod.KINDS), value=kind[:40])
        if not ident:
            raise err(400, "Нужен id пункта", field="target.id")
        reason = body.get("reason")
        if reason is not None:
            if not isinstance(reason, str):
                raise err(400, "Поле reason должно быть строкой", field="reason")
            if len(reason) > MAX_NOTE:
                raise err(400, text_too_long("Причина", len(reason), MAX_NOTE),
                          field="reason", length=len(reason), limit=MAX_NOTE)
            if has_nul(reason):
                raise err(400, "В поле reason есть NUL-байт", field="reason")
        reason = " ".join((reason or "").split())
        if kind == "question":
            status, payload, headers = self._stale_question(room, rec, rid, ident, action, reason)
        elif kind == "decision":
            # W20-D1 §1.2: у решения это уже есть («Снять»/«Вернуть»), ведём туда же.
            status, payload, headers = self._decision_action(
                room, rec, rid, {"decision_id": ident},
                {"decision": action, "text": reason, "reason": reason})
        elif kind == "approval":
            if action == "dismiss":
                status, payload, headers = self._approval_action(
                    room, rec, rid, {"approval_id": ident, "decision": "dismiss", "note": reason})
            else:
                status, payload, headers = self._stale_approval_restore(room, rec, rid, ident)
        else:
            # Шаг: снятие — существующее «Убрать» (steps_dropped + бэклог), возврат — обратное.
            body_step = {"step_id": ident, "text": reason, "reason": reason}
            status, payload, headers = self._step_action(
                room, rec, rid, {"step_id": ident},
                "drop" if action == "dismiss" else "restore", body_step)
        if isinstance(payload, dict):
            payload["action"] = action
            payload["target"] = {"kind": kind, "id": ident}
            if status == 200:
                payload.setdefault("message", answers_mod.stale_comment(action, kind, ident,
                                                                       "", reason or None))
                _mark_item_state(payload, kind)
        return status, payload, headers

    def _stale_question(self, room: dict, rec: dict, rid: str, qid: str, action: str,
                        reason: str = ""):
        """Снять/вернуть вопрос: отметка в реестре ответов комнаты (W27-E1 §1)."""
        if not re.fullmatch(r"[A-Za-z0-9_\-]{1,64}", qid):
            raise err(400, "Некорректный id вопроса", field="target.id", value=qid[:80])
        answers = dict(rec.get("answers") or {}) if isinstance(rec.get("answers"), dict) else {}
        detail = self._detail(room, rid, rec.get("extra_cards"), rec.get("critic"), answers)
        question = self._find_question(room, rid, detail, qid, answers)
        if question is None:
            raise err(404, "Вопрос не найден", question_id=qid)
        state = stale_mod.question_state(question)
        record = answers.get(qid) if isinstance(answers.get(qid), dict) else {}
        at = int(time.time())
        if action == "dismiss":
            if state == "dismissed" or record.get("dismissed"):
                raise ApiError(409, "Вопрос уже снят как неактуальный", code="already_decided",
                               detail={"reason": "already_decided", "state": state,
                                       "question_id": qid})
            if state != "open":
                raise ApiError(409, "Вопрос уже закрыт — снимать нечего", code="already_decided",
                               detail={"reason": "already_decided", "state": state,
                                       "question_id": qid})
            new = {"kind": "question", "question_id": qid,
                   "question_text": str(question.get("text") or ""),
                   "dismissed": True, "status": "dismissed", "answered": False,
                   "text": "", "at": at, "reason": reason or None,
                   "source": question.get("source") or "card"}
        else:
            # W34 (C-13): «Решить сейчас» возвращает и отложенный вопрос
            # («не знаю» или «Отложить»), а не только снятый «не актуально».
            if not record.get("dismissed") and state not in ("dismissed", "postponed") \
                    and str(record.get("status") or "") != "postponed":
                raise ApiError(409, "Пункт не был снят — возвращать нечего", code="already_decided",
                               detail={"reason": "already_decided", "state": state,
                                       "question_id": qid})
            # Пустая запись со статусом «open» = вопрос снова ждёт ответа.
            new = {"kind": "question", "question_id": qid,
                   "question_text": str(question.get("text") or ""),
                   "dismissed": False, "status": "open", "answered": False,
                   "text": "", "at": at, "restored_at": at, "reason": reason or None,
                   "source": question.get("source") or "card"}
        answers[qid] = new
        self._save_answers(room, rid, answers)
        # W30-A §4: «Не актуально» запоминается как ЗАКРЫТАЯ ТЕМА комнаты — об этом
        # больше не спрашиваем (реестр `question_topics.json` + строка «не
        # спрашивать об этом» в контракте руководителя). «Вернуть» тему снимает.
        room_id = str(room.get("id") or "")
        try:
            if action == "dismiss":
                questions_mod.close_topic(self.cfg, room_id, dict(question, request_id=rid),
                                          reason=reason or "")
            else:
                questions_mod.reopen_topic(self.cfg, room_id, dict(question, request_id=rid))
        except Exception as exc:  # noqa: BLE001 - реестр тем вторичен для действия
            self.log.warning("тема вопроса %s не записана: %s" % (qid, exc))
        mark = answers_mod.stale_comment(action, "question", qid,
                                         question.get("text") or "", reason or None)
        try:
            with self.engine():
                self.call("engine_write", "act",
                          ((self.cfg, room.get("board") or self.board, rid, "comment"),
                           {"text": mark, "author": AUTHOR_MAXIM}))
        except Exception as exc:  # noqa: BLE001 - запись в реестре уже есть
            self.log.warning("метка %s по вопросу %s не записана: %s" % (action, qid, exc))
        view = answers_mod.apply_question(dict(question), new)
        payload = {"ok": True, "question_id": qid, "question": view,
                   "state": stale_mod.question_state(view),
                   "needs_you": not view.get("dismissed") and bool(view.get("needs_answer")),
                   "message": mark,
                   "request": self._summary_or_local(
                       room, rid, rec.get("text") or "", rec.get("title") or "",
                       bool(rec.get("critic")), rec.get("mode") or "auto", answers)}
        if action == "dismiss":
            warning = self._blocked_card_warning(detail, question)
            if warning:
                payload["warning"] = warning
                payload["blocked_warning"] = True
        return 200, payload, {"Cache-Control": "no-store"}

    def _stale_approval_restore(self, room: dict, rec: dict, rid: str, ident: str):
        """Вернуть снятое разрешение: строка реестра убирается (``approvals.restore``)."""
        mod = self._approvals_mod()
        try:
            payload = mod.restore(self.cfg, room, rid, ident,
                                  extra=(rec or {}).get("extra_cards"))
        except mod.ApprovalError as exc:
            raise ApiError(int(getattr(exc, "http", 400) or 400),
                           getattr(exc, "message", None) or str(exc) or
                           "Не удалось вернуть пункт",
                           code=str(getattr(exc, "code", "bad_request")),
                           detail=getattr(exc, "detail", None) or {}) from exc
        return 200, payload, {"Cache-Control": "no-store"}

    def _question_dismiss(self, room: dict, rec: dict, rid: str, kw: dict):
        """«Это не вопрос» (W20-D1 §1.2, B-38): вопрос уходит из «Нужен ваш ответ».

        Работает и для вопросов из metadata, и для вопросов руководителя из
        комментариев (``source="comment"|"candidate"``). Данные запроса не меняются:
        отметка живёт в реестре ответов комнаты, чтение накладывает её каждый раз.
        """
        qid = str(kw.get("question_id") or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_\-]{1,64}", qid):
            raise err(400, "Некорректный id вопроса", field="question_id", value=qid[:80])
        answers = dict(rec.get("answers") or {})
        detail = self._detail(room, rid, rec.get("extra_cards"), rec.get("critic"), answers)
        question = self._find_question(room, rid, detail, qid, answers)
        if question is None:
            raise err(404, "Вопрос не найден", question_id=qid)
        at = int(time.time())
        record = {"kind": "question", "question_id": qid,
                  "question_text": str(question.get("text") or ""),
                  "dismissed": True, "status": "dismissed", "answered": False,
                  "text": "", "at": at,
                  "source": question.get("source") or "card"}
        answers[qid] = record
        self._save_answers(room, rid, answers)
        view = answers_mod.apply_question(dict(question), record)
        payload = {"ok": True, "action": "question_dismiss", "question_id": qid,
                   "question": view, "answer_state": view.get("answer_state"),
                   "answer_label": view.get("answer_label"),
                   "dismissed": True, "needs_answer": bool(view.get("needs_answer")),
                   "request": self._summary_or_local(
                       room, rid, rec.get("text") or "", rec.get("title") or "",
                       bool(rec.get("critic")), rec.get("mode") or "auto", answers)}
        warning = self._blocked_card_warning(detail, question)
        if warning:
            payload["warning"] = warning
            payload["blocked_warning"] = True
        return 200, payload, {}

    def _blocked_card_warning(self, detail: dict, question: dict):
        """«Карточка всё ещё ждёт»: ручное «не вопрос» не снимает блокировку."""
        try:
            gate_mod = self.mod("question_gate")
            rel = gate_mod.related_blocked(question, detail)
        except Exception:           # noqa: BLE001 - предупреждение вторично
            rel = None
        if not isinstance(rel, dict) or not rel.get("id"):
            return ""
        title = str(rel.get("title") or rel.get("id") or "")
        return ("Карточка всё ещё ждёт: «%s» (%s). Вопрос убран, но блокировка карточки "
                "осталась — ответьте в карточке, чтобы её снять." % (title, rel.get("id")))

    def _question_unrepeat(self, room: dict, rec: dict, rid: str, kw: dict):
        """«Это не повтор, показать» (W34-G3, P1-5): вернуть скрытый повтор.

        Автоматика склеила вопрос с уже отвеченной темой и спрятала его в
        «Скрыто повторов». Человек может сказать «это не повтор»: отметка
        ``not_repeat`` в реестре ответов задачи сильнее правила темы, вопрос
        снова виден в «Нужен ваш ответ» и в списке «От вас нужно». Данные
        карточек не меняются — как у «Это не вопрос».
        """
        qid = str(kw.get("question_id") or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_\-]{1,64}", qid):
            raise err(400, "Некорректный id вопроса", field="question_id", value=qid[:80])
        answers = dict(rec.get("answers") or {}) if isinstance(rec.get("answers"), dict) else {}
        detail = self._detail(room, rid, rec.get("extra_cards"), rec.get("critic"), answers)
        question = self._find_question(room, rid, detail, qid, answers)
        if question is None:
            raise err(404, "Вопрос не найден", question_id=qid)
        if question.get("answered") and not question.get("repeat_of"):
            raise ApiError(409, "На этот вопрос уже есть ваш ответ — скрывать нечего",
                           code="already_decided",
                           detail={"reason": "answered", "question_id": qid})
        at = int(time.time())
        record = answers.get(qid) if isinstance(answers.get(qid), dict) else {}
        record = dict(record)
        record.update({"kind": "question", "question_id": qid,
                       "question_text": str(question.get("text") or ""),
                       "answered": False, "dismissed": False, "status": "open",
                       "text": "", "at": at, "restored_at": at,
                       "not_repeat": True, "repeat_of": None,
                       "source": question.get("source") or "card"})
        answers[qid] = record
        self._save_answers(room, rid, answers)
        payload = {"ok": True, "action": "question_unrepeat", "question_id": qid,
                   "state": "open", "not_repeat": True,
                   "message": "Вопрос вернулся в список: это не повтор.",
                   "request": self._summary_or_local(
                       room, rid, rec.get("text") or "", rec.get("title") or "",
                       bool(rec.get("critic")), rec.get("mode") or "auto", answers)}
        return 200, payload, {"Cache-Control": "no-store"}

    def _check_action_values(self, room: dict, rec: dict, rid: str, action: str, kw: dict) -> None:
        """task_id — из дерева запроса; profile — из комнаты; author — белый список.

        Всё проверяется ДО вызова CLI, поэтому инъекция опций (`--rm=…`, `--help`)
        и чужая карточка не доходят до `hermes kanban`.
        """
        if action == "archive" and kw.get("task_id"):
            raise err(400, "Действие archive архивирует корень и детей — task_id не принимается",
                      field="task_id", allowed=[])
        for field in ("task_id", "question_id", "profile", "author", "title"):
            value = kw.get(field)
            if isinstance(value, str) and has_nul(value):
                raise err(400, "В поле %s есть NUL-байт" % field, field=field)
        if "task_id" in kw:
            self._check_task_owned(room, rec, rid, kw["task_id"])
        if task_id_ok(str(kw.get("question_id") or "")):
            self._check_task_owned(room, rec, rid, kw["question_id"], field="question_id")
        if action in ("reassign", "rework") and "profile" in kw:
            self._check_room_profile(room, kw["profile"])
        if action in ("comment", "answer") and "author" in kw:
            self._check_author(room, kw["author"])

    def _check_task_owned(self, room: dict, rec: dict, rid: str, value, field: str = "task_id") -> str:
        """`^t_[0-9a-f]{8}$` + принадлежность дереву запроса (400/404)."""
        text = str(value or "").strip()
        if not task_id_ok(text):
            raise err(400, "Некорректный id карточки: ожидается t_ и 8 hex-символов",
                      field=field, value=text[:80])
        allowed = self._tree_ids(room, rec, rid)
        if allowed is not None and text not in allowed:
            raise err(404, "Карточка не принадлежит этому запросу",
                      reason="foreign_task", task_id=text, rid=str(rid))
        return text

    def _tree_ids(self, room: dict, rec: dict, rid: str):
        """id дерева запроса по чтению (extra_cards + tree); None — движок не прочитался."""
        allowed = {str(rid)}
        extra = rec.get("extra_cards") or []
        for item in extra:
            if isinstance(item, dict):
                for key in ("id", "task_id"):
                    if item.get(key):
                        allowed.add(str(item[key]))
            elif item:
                allowed.add(str(item))
        try:
            detail = self._detail(room, rid, extra, rec.get("critic"))
        except ApiError as exc:
            self.log.warning("дерево %s не прочиталось: %s" % (rid, exc.message))
            return None          # пусть решает engine_write (он читает дерево по SQL)
        except Exception as exc:  # noqa: BLE001
            self.log.warning("дерево %s не прочиталось: %s" % (rid, exc))
            return None
        # W38 K2/критик-фикс: подзадачи проекта (сироты вне task_links) — тоже
        # карточки этой задачи; без attach их id не попадали в белый список.
        try:
            view = getattr(self, "_project_view", None)
            if callable(view):
                view(room, rid, rec, detail)
        except Exception:  # noqa: BLE001 - проверка владения ниже всё равно строгая
            pass
        for node in detail.get("tree") or []:
            if isinstance(node, dict) and node.get("id"):
                allowed.add(str(node["id"]))
        # W38 K2/критик-фикс: подзадачи проекта (в т.ч. сироты вне task_links)
        # — полноценные карточки этой задачи; кнопка «Сделано» → unblock по ним.
        for sub in detail.get("subtasks") or []:
            if isinstance(sub, dict) and sub.get("id"):
                allowed.add(str(sub["id"]))
        parent = detail.get("parent")
        if isinstance(parent, dict) and parent.get("id"):
            allowed.add(str(parent["id"]))
        return allowed

    def _room_profiles(self, room: dict) -> set:
        """Состав комнаты: директор, критик и участники."""
        names = {room.get("orchestrator"), room.get("critic")}
        for member in room.get("members") or []:
            if isinstance(member, dict):
                names.add(member.get("profile"))
        return {str(name) for name in names if name}

    def _check_room_profile(self, room: dict, profile) -> str:
        text = str(profile or "").strip()
        if text.lower() in UNASSIGN_VALUES:
            return "none"
        names = self._room_profiles(room)
        if not profile_ok(text):
            raise err(400, "Некорректное имя профиля", field="profile", profile=text[:80],
                      available=sorted(names))
        if names and text not in names:
            raise err(400, "Профиль не из состава комнаты", field="profile",
                      profile=text, available=sorted(names))
        return text

    def _check_author(self, room: dict, author) -> str:
        text = str(author or "").strip()
        allowed = {AUTHOR_MAXIM} | self._room_profiles(room) | self._roster_profiles()
        if text not in allowed:
            raise err(400, "Автор не из комнаты", field="author", author=text[:80],
                      available=sorted(allowed))
        return text

    def _roster_profiles(self) -> set:
        """Имена профилей Hermes (engine_write.list_profiles отдаёт ключ ``name``)."""
        try:
            items = self.call("engine_write", "list_profiles", ((self.cfg,), {}))
        except ApiError:
            return set()
        except Exception:  # noqa: BLE001
            return set()
        if isinstance(items, dict):
            items = items.get("items") or []
        names = set()
        for item in items or []:
            if isinstance(item, dict):
                name = item.get("name") or item.get("profile")
                if name:
                    names.add(str(name))
        return names

    def _request_status(self, room: dict, rid: str, rec: dict):
        """Свежий статус запроса (queued/working/…) или None, если не прочитался."""
        try:
            summary = self._summary(room, rid, rec.get("extra_cards"), rec.get("critic"))
        except ApiError as exc:
            self.log.warning("статус %s не прочитался: %s" % (rid, exc.message))
            return None
        return (summary or {}).get("status")

    def _last_comment(self, room: dict, task_id: str):
        """Последний комментарий карточки в форме API §6.3 (id/author/text/at)."""
        try:
            return self.call("engine_write", "last_comment",
                             ((self.cfg, room.get("board") or self.board, task_id), {}))
        except Exception as exc:  # noqa: BLE001 - ответ без id комментария не критичен
            self.log.warning("last_comment %s: %s" % (task_id, exc))
            return None

    def _task_node(self, room: dict, rid: str, rec: dict, task_id):
        """Свежий TaskNode карточки после действия (форма API §3.4)."""
        if not task_id:
            return None
        detail = self._detail(room, rid, rec.get("extra_cards"), rec.get("critic"),
                              rec.get("answers"))
        return next((n for n in detail.get("tree") or [] if n.get("id") == task_id), None)

    def _backlog_item_from_request(self, room: dict, room_id: str, item_id: str):
        """Пункт `<root_id>:<local>` из метаданных запроса → бэклог (шаг ещё не принят).

        Шаги на странице запроса живут в `RequestDetail.next_steps`, а в бэклог
        комнаты попадают только после ingest. Без этого отметка падала 404
        «Элемент бэклога не найден» у всех непринятых запросов.
        """
        item_id = str(item_id or "")
        if ":" not in item_id:
            return None
        rid = item_id.split(":", 1)[0]
        rec = next((r for r in self._records(room_id, quiet=True)
                    if str(r.get("root_id") or "") == rid), None)
        if rec is None:
            return None
        try:
            detail = self._detail(room, rid, rec.get("extra_cards"), rec.get("critic"),
                                  rec.get("answers"))
        except ApiError as exc:
            self.log.warning("бэклог: detail %s не прочитался: %s" % (rid, exc.message))
            return None
        ensure = getattr(self.mod("ingest"), "ensure_backlog_item", None)
        if not callable(ensure):
            return None
        try:
            return ensure(self.cfg, room_id, item_id, detail)
        except Exception as exc:  # noqa: BLE001 - без upsert остаётся прежний 404
            self.log.warning("бэклог: upsert %s не удался: %s" % (item_id, exc))
            return None

    def h_backlog_set(self, query, body, room_id, item_id):
        room = self._room(room_id)
        status = body.get("status")
        if status not in BACKLOG_STATUSES:
            raise err(400, "status: open|asked|done|dismissed", field="status", value=status)
        extra: dict = {}
        if "due" in body:
            due = body.get("due")
            if due is not None and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(due)):
                raise err(400, "due: YYYY-MM-DD", field="due")
            extra["due"] = due
        try:
            with self.engine():
                self.call("ingest", "set_backlog_status", ((self.cfg, room_id, item_id, status), extra))
        except ApiError as exc:
            if exc.status != 404 or self._backlog_item_from_request(room, room_id, item_id) is None:
                raise
            # пункт перенесён из метаданных запроса — повторяем действие
            with self.engine():
                self.call("ingest", "set_backlog_status",
                          ((self.cfg, room_id, item_id, status), dict(extra)))
        view = self._backlog(room_id)
        item = next((i for i in view["items"] if (i or {}).get("id") == item_id), None)
        if item is None:
            raise err(404, "Элемент бэклога не найден", room=room_id, item_id=item_id)
        return 200, {"item": item, "counts": view["counts"]}, {}

    def h_backlog_ask(self, query, body, room_id, item_id):
        room = self._room(room_id)
        text = body.get("text")
        if text is not None and (not isinstance(text, str) or not text.strip()):
            raise err(400, "Пустой текст задачи", field="text")
        extra = {"text": text} if isinstance(text, str) and text.strip() else {}
        try:
            with self.engine():
                res = self.call("ingest", "ask_item", ((self.cfg, room_id, item_id), extra))
        except ApiError as exc:
            if exc.status != 404 or self._backlog_item_from_request(room, room_id, item_id) is None:
                raise
            with self.engine():
                res = self.call("ingest", "ask_item", ((self.cfg, room_id, item_id), dict(extra)))
        if isinstance(res, dict):
            ask_text, item = (res.get("text") or ""), res.get("item")
        else:
            ask_text, item = (res or ""), None
        ask_text = str(ask_text or "").strip()
        if not ask_text:
            raise err(404, "Элемент бэклога не найден", room=room_id, item_id=item_id)
        if item is None:
            try:
                view = self._backlog(room_id)
                item = next((i for i in view["items"] if (i or {}).get("id") == item_id), None)
            except ApiError:
                item = None
        critic = bool(room.get("critic_pass"))
        title = ((item or {}).get("text") or derive_title(ask_text))[:120]
        made = self._new_request(room, ask_text, title, critic, [])
        root_id = made["root_id"]
        with self.engine():
            item = self.call("ingest", "mark_asked", ((self.cfg, room_id, item_id, root_id), {}),
                             ((self.cfg, room_id, item_id), {"root_id": root_id}))
        payload = {"request_id": root_id, "root_id": root_id, "item": item,
                   "request": self._summary_or_local(room, root_id, ask_text, title, critic, "auto"),
                   "dispatcher": self._dispatcher_short(), "warning": made["warning"]}
        return 201, payload, {"Location": "/api/requests/" + str(root_id)}

    # --- отчёты, журнал, поиск ---
    def h_open(self, query, body):
        path = body.get("path")
        if not isinstance(path, str) or not path.strip():
            raise err(400, "Нужен path", field="path")
        path = path.strip()
        if has_nul(path):
            raise err(400, "В пути есть NUL-байт", field="path")
        # Папка проекта комнаты — не файл: открываем её целиком в проводнике.
        # W10: `kind: "dir"` — это осознанный запрос папки, `mkdir: true` — «Создать
        # папку и открыть». Разрешены только пути, которые пропускает
        # project_dir.check_dir (системные каталоги, Hermes и data/ отклоняются там же).
        want_dir = str(body.get("kind") or "").strip().lower() == "dir"
        make_dir = bool(body.get("mkdir"))
        try:
            report = self.call("project_dir", "open_dir_report",
                               ((self.cfg, path), {"create": make_dir}))
        except ApiError:
            raise
        except Exception as exc:  # noqa: BLE001 - модуль может быть не готов
            report = None
            self.log.warning("open_dir %s: %s" % (path, exc))
        if isinstance(report, dict) and (want_dir or report.get("ok")):
            if report.get("ok"):
                return 200, {"ok": True, "path": report.get("path") or path,
                             "revealed": True, "kind": "dir",
                             "foreground": bool(report.get("foreground")),
                             "reason": report.get("reason") or None}, {}
            reason = str(report.get("reason") or "Не удалось открыть папку")
            payload = {"ok": False, "revealed": False, "kind": "dir",
                       "path": report.get("path") or path, "reason": reason,
                       "can_create": bool(report.get("can_create"))}
            if report.get("can_create"):
                # папки нет на диске — интерфейс предложит «Создать папку и открыть»
                return 200, payload, {}
            raise ApiError(400, reason, detail=payload)
        self._file_guard(path)
        try:
            res = self.call("files", "reveal", ((self.cfg, path), {}))
        except ApiError:
            raise
        except Exception as exc:  # noqa: BLE001
            self.log.error("reveal %s" % path, exc)
            raise ApiError(500, "Не удалось открыть проводник", detail={"path": path}) from exc
        revealed = bool(res.get("revealed")) if isinstance(res, dict) else bool(res)
        return 200, {"ok": True, "path": path, "revealed": revealed}, {}

    def h_consolidate(self, query, body, room_id):
        room = self._room(room_id)
        note = body.get("note")
        if note is not None and (not isinstance(note, str) or len(note) > 2000):
            raise err(400, "note до 2000 символов", field="note")
        now = int(time.time())
        for rec in self._records(room_id, quiet=True):
            if "STATE.md" not in (rec.get("title") or ""):
                continue
            status = None
            try:
                status = (self._summary(room, rec.get("root_id"), rec.get("extra_cards"),
                                         rec.get("critic")) or {}).get("status")
            except ApiError:
                status = None
            if status not in ("done", "archived"):
                raise err(409, "Свод STATE.md уже идёт", existing_root_id=rec.get("root_id"))
            if now - int(rec.get("created_at") or 0) < 600:
                raise err(409, "Свод STATE.md создавался менее 10 минут назад",
                          existing_root_id=rec.get("root_id"))
        text = ("Собери актуальный STATE.md комнаты «%s»: решения, шаги, фазы, открытые вопросы. "
                "Запиши в Vault и обнови зеркало." % (room.get("title") or room_id))
        if note and note.strip():
            text += " " + note.strip()
        title = "Обнови STATE.md: %s" % (room.get("title") or room_id)
        return self._create(room, text, title, bool(room.get("critic_pass")), [], kind="consolidate")

    def h_adopt(self, query, body):
        """Привязать существующую карточку доски к комнате (без записи в доску).

        Проверка существования — через ``engine_read`` (карточка должна читаться на
        доске комнаты и не принадлежать другой комнате). Tenant не меняем, критик
        не включаем: adopted-запрос попадает в реестр с ``critic=false``.
        """
        room_id = str(body.get("room") or "").strip()
        task_id = str(body.get("task_id") or "").strip()
        if not room_id:
            raise err(400, "Нужен room", field="room")
        room = self._room(room_id)
        if not re.fullmatch(r"t_[A-Za-z0-9_]+", task_id):
            raise err(400, "Некорректный task_id", field="task_id")
        existing = None
        try:
            existing = self.call("registry", "get", ((self.cfg, room_id, task_id), {}),
                                 ((self.cfg, task_id), {}))
        except ApiError:
            existing = None
        if existing and isinstance(existing, dict):
            summary = self._summary_or_local(room, task_id, existing.get("text") or "",
                                             existing.get("title") or "", False, "auto")
            return 200, {"ok": True, "request": summary, "adopted": bool(existing.get("adopted")),
                         "already": True, "warning": None}, {}
        detail = None
        with self.engine():
            detail = self._detail(room, task_id, [], False)
        owner_room = (detail or {}).get("room")
        if owner_room and str(owner_room) != room_id:
            raise err(409, "Карточка принадлежит другой комнате", room=room_id,
                      owner_room=owner_room, task_id=task_id)
        title = str((detail or {}).get("title") or "")
        text = str((detail or {}).get("text") or "")
        record = {"root_id": task_id, "slug": make_slug(), "title": title, "text": text,
                  "created_at": int(time.time()), "critic": False, "mode": "auto",
                  "adopted": True, "extra_cards": [], "ingested": {}, "retargeted": True}
        self._register(room, record)
        summary = self._summary_or_local(room, task_id, text, title, False, "auto")
        warning = None
        if not (summary.get("progress") or {}).get("total"):
            warning = {"code": "legacy_metadata",
                       "message": "Карточка создана вне приложения — metadata могут быть пустыми."}
        return 200, {"ok": True, "request": summary, "adopted": True, "already": False,
                     "warning": warning}, {}


    def _new_request(self, room: dict, text: str, title: str, critic: bool, attach=None,
                     brief: bool = False, critic_mode: str | None = None,
                     max_rounds: int | None = None, user_title: bool = False) -> dict:
        """Создать корневую карточку через тот же путь, что POST /requests.

        contract.build_request_body → engine_write.create_request → registry.add_request.
        Возвращает ``{root_id, slug, title, text, critic, warning}`` или бросает ApiError.
        ``brief`` (WAVE 9, A5) — тело в режиме брифа проекта.
        ``critic_mode`` (W13-E §9) — режим проверки: «rounds» или «until_approved»;
        по умолчанию берётся из комнаты, чтобы запрос жил по её настройке.
        """
        slug = make_slug()
        attach = list(attach or [])
        body_text = self.call("contract", "build_request_body",
                              ((room, text, slug, self.cfg, attach), {}),
                              ((room, text, slug, self.cfg), {"attach": attach}))
        with self.engine():
            res = self.call("engine_write", "create_request",
                            ((self.cfg, room, slug, title, body_text),
                             {"brief": bool(brief), "leader_ready": True}),   # W32-A2 (Д34)
                            ((self.cfg, room, slug, title, body_text), {}))
        res = res if isinstance(res, dict) else {}
        root_id = res.get("root_id") or res.get("id")
        if not root_id:
            raise ApiError(502, "Движок не вернул id созданной карточки",
                           detail={"module": "engine_write"})
        mode = str(critic_mode or room.get("critic_mode") or "rounds")
        if mode not in CRITIC_MODES:
            mode = "rounds"
        try:
            cap = int(room.get("critic_round_cap") or DEFAULT_CRITIC_ROUND_CAP)
        except (TypeError, ValueError):
            cap = DEFAULT_CRITIC_ROUND_CAP
        record = {"root_id": root_id, "slug": slug, "title": title, "text": text,
                  "created_at": int(time.time()), "critic": bool(critic), "mode": "auto",
                  "critic_mode": mode, "critic_round_cap": cap,
                  "adopted": False, "extra_cards": [], "ingested": {}, "retargeted": False}
        # W17-B §4 (B9 усилено): название сразу — мгновенное `derived` (у пользователя,
        # задавшего имя при создании, — `user` + блокировка от перезаписи).
        record.update(self._title_fields(text, title, user=bool(user_title)))
        if isinstance(max_rounds, int) and not isinstance(max_rounds, bool) and 1 <= max_rounds <= 5:
            record["max_rounds"] = max_rounds
        if brief:
            record["brief"] = True
        self._register(room, record)
        warning = res.get("warning")
        dispatcher = self._dispatcher()
        if not dispatcher.get("ok") and not warning:
            warning = {"code": "dispatcher_down",
                       "message": "Задача создана, но диспетчер не запущен — работа не начнётся сама."}
        return {"root_id": root_id, "slug": slug, "title": title, "text": text,
                "critic": bool(critic), "warning": warning, "record": record}

    def _create(self, room: dict, text: str, title: str, critic: bool, attach, mode: str = "auto",
                kind: str | None = None, brief: bool = False, critic_mode: str | None = None,
                max_rounds: int | None = None, user_title: bool = False):
        made = self._new_request(room, text, title, critic, attach, brief=brief,
                                 critic_mode=critic_mode, max_rounds=max_rounds,
                                 user_title=user_title)
        if kind:
            self._register(room, dict(made["record"], kind=kind))  # пометка вида запроса
        root_id = made["root_id"]
        # W17-B §4: улучшение названия малой моделью Hermes — В ФОНЕ, создание не ждёт.
        try:
            self.mod("titles").start(self.cfg, room, root_id, text, user=bool(user_title))
        except Exception as exc:  # noqa: BLE001 - название вторично
            self.log.warning("название %s: %s" % (root_id, exc))
        summary = self._summary_or_local(room, root_id, text, title, critic, mode)
        self._title_view(summary, made["record"])
        payload = {"request": summary,
                   "root_id": root_id, "dispatcher": self._dispatcher_short(),
                   "warning": made["warning"]}
        return 201, payload, {"Location": "/api/requests/" + str(root_id)}

    def _clone(self, room: dict, rec: dict, title=None):
        """Клонировать запрос: тот же текст и режим, новая карточка."""
        text = rec.get("text") or ""
        if not text:
            raise err(409, "В реестре нет текста запроса — клонировать нечего", rid=rec.get("root_id"))
        new_title = (title or ("%s (копия)" % (rec.get("title") or derive_title(text))))[:120]
        status, payload, headers = self._create(room, text, new_title, bool(rec.get("critic")),
                                                [], mode=rec.get("mode") or "auto",
                                                critic_mode=rec.get("critic_mode"))
        payload["ok"] = True
        payload["action"] = "clone"
        return status, payload, headers

    def _critic_action(self, room: dict, rec: dict, rid: str, action: str, kw: dict):
        """critique/revise: логика целиком в critic_loop, app только вызывает."""
        if not self._has_mod("critic_loop"):
            raise ApiError(501, "Модуль critic_loop не готов — ручной критик недоступен",
                           detail={"module": "critic_loop"})
        func_name = {"critique": "manual_critique", "revise": "manual_revision"}.get(action, "")
        func = getattr(self.mod("critic_loop"), func_name, None) if func_name else None
        if not callable(func):
            raise ApiError(501, "critic_loop не умеет %s" % action,
                           detail={"module": "critic_loop", "function": func_name or action})
        detail = self._detail(room, rid, rec.get("extra_cards"), rec.get("critic"))
        with self.engine():
            res = try_call(func, ((self.cfg, room, rec, detail), {"text": kw.get("text")}),
                           ((self.cfg, room, rec, detail), {}))
        payload = {"ok": True, "action": action}
        if isinstance(res, dict):
            payload.update(res)
        if action == "revise":
            fresh = self._detail(room, rid, rec.get("extra_cards"), rec.get("critic"),
                                 rec.get("answers"))
            previous = int((fresh.get("synthesis") or {}).get("version") or 0)
            payload["previous_version"] = previous
            payload["version"] = previous + 1
            payload["revision_task_id"] = payload.get("task_id")
            payload["note"] = str(kw.get("text") or "")
        elif action == "critique":
            payload["critic_task_id"] = payload.get("task_id")
            payload["state"] = "reviewing"
            payload["round"] = int(payload.get("round") or 0)
        payload["request"] = self._summary_or_local(room, rid, rec.get("text") or "",
                                                    rec.get("title") or "",
                                                    bool(rec.get("critic")),
                                                    rec.get("mode") or "auto",
                                                    rec.get("answers"))
        return 200, payload, {}

    # --- архив запроса: «не актуально → в архив» и «вернуть из архива» (W29-P4) ---

    def _archive_request(self, room: dict, rec: dict, rid: str, action: str, body: dict):
        """Архив/возврат ОДНОГО запроса. Логика — `server/archive.py`, здесь HTTP.

        `archive` останавливает работу (Hermes архивирует корень и детей и сам
        завершает воркер) и запоминает прежние статусы; `unarchive` возвращает
        карточки (завершённые — в `done`, остальные — в `blocked`) и очищает
        служебные поля. Модели при возврате не запускаются.
        """
        if not rid:
            raise err(400, "Не передан запрос", field="rid")
        note = body.get("note") if isinstance(body, dict) else None
        reason = note.strip()[:MAX_NOTE] if isinstance(note, str) and note.strip() else ""
        if reason and has_nul(reason):
            raise err(400, "В причине есть NUL-байт", field="note")
        try:
            if action == "archive":
                res = archive_mod.archive_request(self.cfg, room, rec, rid, by="mikhail",
                                                  reason=reason)
            else:
                res = archive_mod.restore_request(self.cfg, room, rec, rid, by="mikhail")
        except engine_write_mod.EngineWriteError as exc:
            status = int(getattr(exc, "http_status", None) or 409)
            raise err(status, exc.message_ru, exc.code, **dict(exc.detail or {})) from exc
        payload = {"ok": True, "action": action}
        payload.update(res if isinstance(res, dict) else {})
        payload["archived"] = bool(action == "archive" and not (res or {}).get("already"))
        payload["archive_prev"] = dict((res or {}).get("prev") or {})
        return payload

    # --- «Принята»: заморозка и паспорт в память комнаты (W30-D1 §3) ---

    def _accept_action(self, room: dict, rec: dict, rid: str, body: dict, action: str):
        """«Принять» и «Вернуть в работу». Модели не вызываются ни разу.

        Принятие разрешено только в стадии ``done_system`` и без блокирующих
        пунктов: иначе человек «принимал» бы работу, которая ещё спрашивает.
        Паспорт собирается из уже прочитанной детали (свод, решения, артефакты) —
        без вызова модели. Карточки, на которых ещё стоит работа, останавливаются
        общим механизмом `archive.stop_work` (как при архивации).
        """
        if not rid:
            raise err(400, "Не передан запрос", field="rid")
        note = body.get("note") if isinstance(body, dict) else None
        if note is not None and not isinstance(note, str):
            raise err(400, "note: строка", field="note")
        note = (note or "").strip()[:MAX_NOTE]
        if note and has_nul(note):
            raise err(400, "В note есть NUL-байт", field="note")
        try:
            if action == "reopen_accepted":
                res = passports_mod.reopen(self.cfg, room, rid, by=AUTHOR_MAXIM)
                payload = {"ok": True, "action": action, "accepted": False}
                payload.update(res if isinstance(res, dict) else {})
                payload["board_stage"] = board_mod.stage_of(
                    self._request_status(room, rid, rec), accepted=False)
                payload["request"] = self._summary_or_local(
                    room, rid, rec.get("text") or "", rec.get("title") or "",
                    bool(rec.get("critic")), rec.get("mode") or "auto", rec.get("answers"))
                return 200, payload, {"Cache-Control": "no-store"}
            already = passports_mod.get(self.cfg, room, rid)
            board = room.get("board") or self.board
            status = ""
            try:
                states = self.call("engine_read", "today_states",
                                   ((self.cfg, board, [rid]), {})) or {}
                status = str((states.get(rid) or {}).get("status") or "")
            except Exception:  # noqa: BLE001 — статус узнаем ниже по сводке
                status = ""
            # Стадию даёт статус ЗАПРОСА (он считается из дерева), карточка корня —
            # запасной путь: у идущей работы корень бывает `todo`.
            request_status = self._request_status(room, rid, rec) or status
            archived = (status == "archived" or request_status == "archived")
            # Блокирующие пункты: тот же расчёт, что на странице запроса (без моделей)
            blocking = []
            try:
                from . import routes_today as today_routes
            except ImportError:  # pragma: no cover
                import routes_today as today_routes          # type: ignore
            try:
                items = today_routes.waiting_items(self, room, rec) or []
            except Exception:  # noqa: BLE001 — пункты вторичны, стадию берём с доски
                items = []
            blocking = [item for item in items if isinstance(item, dict) and item.get("blocking")]
            stage = board_mod.stage_of(request_status, accepted=bool(already),
                                       archived=archived, blocking=len(blocking))
            if stage == "archived":
                raise err(409, "Задача в архиве — принять её нельзя. Сначала верните её "
                               "из архива", code="request_archived", rid=rid)
            if already:
                payload = {"ok": True, "action": "accept", "accepted": True, "already": True,
                           "at": int(already.get("at") or 0),
                           "passport": already.get("passport") or {},
                           "board_stage": "done", "board_column": "done",
                           "allowed_moves": ["working"],
                           "message": "Задача уже принята"}
                payload["request"] = self._summary_or_local(
                    room, rid, rec.get("text") or "", rec.get("title") or "",
                    bool(rec.get("critic")), rec.get("mode") or "auto", rec.get("answers"))
                return 200, payload, {"Cache-Control": "no-store"}
            confirm = isinstance(body, dict) and body.get("confirm") is True
            if blocking and not confirm:
                raise err(409, "Работа ещё ждёт вашего ответа: %d вопрос(а) блокируют "
                               "задачу. Ответьте — и её можно будет принять"
                          % len(blocking), code="needs_answer", rid=rid,
                          blocking=len(blocking))
            if not (request_status == "done" or stage == "done"):
                raise err(409, "Принять можно только законченную задачу (сейчас: «%s»)"
                          % board_mod.STAGE_RU.get(stage, stage),
                          code="not_done", rid=rid, stage=stage)
            # 1) остановить то, на чём ещё могла стоять работа (как при архивации)
            stopped: list = []
            try:
                stop = archive_mod.stop_work(self.cfg, room, rid,
                                             reason=passports_mod.ACCEPT_STOP_REASON)
                stopped = list((stop or {}).get("stopped") or [])
            except Exception as exc:  # noqa: BLE001 — принятие важнее остановки
                self.log.warning("принятие %s: остановка карточек: %s" % (rid, exc))
            # 2) паспорт из уже прочитанной детали (без модели) и запись принятия
            detail: dict = {}
            try:
                detail = self._detail(room, rid, rec.get("extra_cards"), rec.get("critic"),
                                      rec.get("answers")) or {}
            except Exception as exc:  # noqa: BLE001 — паспорт соберётся из реестра
                self.log.warning("принятие %s: деталь недоступна: %s" % (rid, exc))
            passport = passports_mod.build_passport(self.cfg, room, rec, detail)
            res = passports_mod.accept(self.cfg, room, rec, rid, by=AUTHOR_MAXIM,
                                       note=note, passport=passport, stopped=stopped)
        except engine_write_mod.EngineWriteError as exc:
            status_code = int(getattr(exc, "http_status", None) or 409)
            raise err(status_code, exc.message_ru, exc.code, **dict(exc.detail or {})) from exc
        payload = {"ok": True, "action": "accept"}
        payload.update(res if isinstance(res, dict) else {})
        # W32-A2 §5: серия «Принять» подряд (окно 60 с) — ОДНА реакция руководителя и
        # одно обновление свода на серию. Здесь только отметка серии; свод её соблюдает
        # в `svod_live.tick` (`reason="accept_series"`).
        try:
            payload["series"] = self.mod("svod_live").accept_series(self.cfg, room, rid)
        except Exception as exc:  # noqa: BLE001 — отметка серии вторична для принятия
            self.log.warning("серия «Принять» %s: %s" % (rid, exc))
        payload["board_stage"] = "done"
        payload["board_column"] = "done"
        payload["allowed_moves"] = ["working"]
        payload["stopped"] = list(payload.get("stopped") or stopped)
        payload["request"] = self._summary_or_local(
            room, rid, rec.get("text") or "", rec.get("title") or "",
            bool(rec.get("critic")), rec.get("mode") or "auto", rec.get("answers"))
        return 200, payload, {"Cache-Control": "no-store"}

    # --- перемещение по доске (W31-A1, контракт статусов) -------------------

    def _move_action(self, room: dict, rec: dict, rid: str, body: dict):
        """``{action:"move", to:"working"|"review"|"done", comment?, confirm?}``.

        Одно действие на три кнопки и на перетаскивание карточки:

        * ``review → done`` — принять (тот же путь, что «Принять»: заморозка,
          паспорт, остановка карточек). Если у задачи открытые вопросы —
          сначала ``409 {needs_confirm:true, open_questions:N}``, повтор с
          ``confirm:true`` принимает и закрывает вопросы причиной «задача принята»;
        * ``done → working`` — «Вернуть в работу»: снять заморозку, отметить
          «возвращена в работу» (колонка «В работе», пока доска не догонит) и,
          если удаётся, написать комментарий в карточку;
        * ``review → working`` — «Вернуть на доработку» (комментарий желателен):
          снять заморозку и переоткрыть карточку штатным `rework`;
        * ``working → review`` — «Отправить на проверку»: штатный `request-review`.

        Что нельзя — честный отказ «так перенести нельзя» со списком разрешённых,
        без «тихого» успеха: колонки, которыми управляет система, человеком не
        двигаются (дефект 18).
        """
        body = body if isinstance(body, dict) else {}
        to = str(body.get("to") or "").strip().lower()
        comment = body.get("comment")
        if comment is not None and not isinstance(comment, str):
            raise err(400, "comment: строка", field="comment")
        comment = " ".join((comment or "").split())[:MAX_NOTE]
        if comment and has_nul(comment):
            raise err(400, "В comment есть NUL-байт", field="comment")
        confirm = body.get("confirm") is True
        board = room.get("board") or self.board
        status = ""
        board_status = ""
        try:
            states = self.call("engine_read", "today_states", ((self.cfg, board, [rid]), {})) or {}
            board_status = str((states.get(rid) or {}).get("status") or "")
            status = board_status
        except Exception:  # noqa: BLE001 — статус узнаем из сводки
            board_status = ""
            status = ""
        status = self._request_status(room, rid, rec) or status
        try:
            accepted = bool(passports_mod.is_accepted(self.cfg, room, rid))
        except Exception:  # noqa: BLE001 — отметка вторична
            accepted = False
        archived = status == "archived"
        column = board_mod.column_for(self.cfg, room, rid, status=status,
                                      accepted=accepted, archived=archived)
        allowed = board_mod.allowed_moves(column)
        if to not in allowed:
            raise err(409, "Так перенести нельзя: из «%s» %s"
                      % (board_mod.STAGE_RU.get(column, column),
                         ("можно в «%s»" % "», «".join(board_mod.STAGE_RU.get(x, x) for x in allowed))
                         if allowed else "переносить вручную нечего — работой управляет система"),
                      code="bad_move", rid=rid, from_column=column,
                      allowed_moves=allowed)
        # открытые пункты (вопросы/заблокированные карточки/лимиты): принятие при
        # них — только с подтверждением человека (K1/Д114).
        open_questions = 0
        if to == "done":
            try:
                from . import routes_today as today_routes
            except ImportError:  # pragma: no cover
                import routes_today as today_routes      # type: ignore
            try:
                items = today_routes.waiting_items(self, room, rec) or []
            except Exception:  # noqa: BLE001 — вопросы вторичны
                items = []
            open_questions = len([i for i in items if isinstance(i, dict)
                                  and bool(i.get("blocking") or str(i.get("kind") or "") == "question")])
            if open_questions and not confirm:
                raise err(409, "У задачи %d открытых вопрос(а). Принять и закрыть их?"
                          % open_questions, code="needs_confirm", rid=rid,
                          needs_confirm=True, open_questions=open_questions)
        if to == "done":
            status_code, payload, headers = self._accept_action(
                room, rec, rid, {"note": comment, "confirm": confirm}, "accept")
            if isinstance(payload, dict):
                payload["action"] = "move"
                payload["to"] = "done"
                payload["from_column"] = column
                payload["board_column"] = "done"
                payload["allowed_moves"] = board_mod.allowed_moves("done")
                payload["closed_questions"] = open_questions
            for clear in (board_mod.clear_working, board_mod.clear_review):
                try:
                    clear(self.cfg, room.get("id"), rid)
                except Exception:  # noqa: BLE001 — метка вторична
                    pass
            return status_code, payload, headers
        # --- возврат в работу: done→working и review→working
        warnings = []
        if accepted:
            passports_mod.reopen(self.cfg, room, rid, by=AUTHOR_MAXIM)
        if to == "review":
            board_status = str(board_status or status or "")
            if board_status in ("done", "archived"):
                # Корневая карточка уже done/в архиве — двигать на доске нечего:
                # ручное «На проверке» держит метка комнаты (K1/Д114), без ложного
                # предупреждения «доска не переставлена».
                board_action = ""
                try:
                    board_mod.clear_working(self.cfg, room.get("id"), rid)
                    board_mod.mark_review(self.cfg, room.get("id"), rid, note=comment)
                except Exception as exc:  # noqa: BLE001 — метка вторична
                    self.log.warning("перенос %s: метка «на проверке»: %s" % (rid, exc))
            else:
                board_action = "request_review"
                try:
                    board_mod.clear_working(self.cfg, room.get("id"), rid)
                    board_mod.mark_review(self.cfg, room.get("id"), rid, note=comment)
                except Exception as exc:  # noqa: BLE001 — метка вторична
                    self.log.warning("перенос %s: метка «на проверке»: %s" % (rid, exc))
        elif str(board_status or status or "") in ("review", "reviewing", "synthesizing"):
            board_action = "rework"
        else:
            board_action = ""       # карточка уже в очереди/работе/done — доску не трогаем
        if board_action:
            try:
                self.call("engine_write", "act",
                          ((self.cfg, board, rid, board_action),
                           {"task_id": rid, "text": comment or "Возвращена в работу из проверки"}))
            except Exception as exc:  # noqa: BLE001 — метка важнее доски
                self.log.warning("перенос %s: доска не переставлена: %s" % (rid, exc))
                warnings.append({"code": "board_not_moved",
                                 "message": "Карточку на доске переставить не удалось — "
                                            "состояние задачи записано в комнате, "
                                            "на доске оно обновится следующим проходом."})
        if to == "working":
            try:
                board_mod.clear_review(self.cfg, room.get("id"), rid)
                board_mod.mark_working(self.cfg, room.get("id"), rid, note=comment)
            except Exception as exc:  # noqa: BLE001
                self.log.warning("перенос %s: метка «в работе»: %s" % (rid, exc))
        new_column = board_mod.column_for(self.cfg, room, rid, status=status,
                                          accepted=False, archived=archived)
        if to == "working" and new_column != "working":
            new_column = "working"      # метка только что поставлена
        payload = {"ok": True, "action": "move", "to": to, "from_column": column,
                   "board_column": new_column,
                   "allowed_moves": board_mod.allowed_moves(new_column),
                   "accepted": bool(passports_mod.is_accepted(self.cfg, room, rid)),
                   "warnings": warnings}
        payload["request"] = self._summary_or_local(
            room, rid, rec.get("text") or "", rec.get("title") or "",
            bool(rec.get("critic")), rec.get("mode") or "auto", rec.get("answers"))
        return 200, payload, {"Cache-Control": "no-store"}

    # --- карточка: остановить / продолжить / сменить модель (W23-MG1 §2.8) ---

    def _retry_after_fix_action(self, room: dict, rec: dict, rid: str, body: dict):
        """``{action:"retry_after_fix", task_id}`` — повторить, только если причина устранена.

        Причина «исполнитель не запускается» проверяется чтением (``mode=ro``):
        если профиль всё ещё не готов (нет навыка) — 409 с честным текстом и
        никакой работы; если причина устранена (или её не было) — штатный
        перезапуск карточки через ``engine_write`` (`retry`: unblock/promote).
        """
        task_id = body.get("task_id")
        if not isinstance(task_id, str) or not TASK_ID_RE.fullmatch(task_id.strip()):
            raise err(400, "Нужен task_id карточки (t_ и 8 hex-символов)", field="task_id")
        task_id = task_id.strip()
        board = room.get("board") or self.board
        try:
            self.mod("engine_write").assert_owned(self.cfg, board, rid, task_id)
        except Exception as exc:            # noqa: BLE001 - чужое дерево/нет карточки → 404
            raise err(404, "Карточка не из этого запроса", task_id=task_id) from exc
        try:
            try:
                from . import executor_health as exec_mod
            except ImportError:             # pragma: no cover - плоский импорт
                import executor_health as exec_mod  # type: ignore
            diag = exec_mod.diagnose_card(self.cfg, board, task_id, room)
        except Exception:                   # noqa: BLE001 - проверка вторична
            exec_mod, diag = None, None
        if isinstance(diag, dict) and not (diag.get("readiness") or {}).get("ok"):
            message = exec_mod.guard_message(diag)
            raise err(409, message, code="executor_not_ready", task_id=task_id,
                      assignee=diag.get("assignee") or "",
                      reason_kind=diag.get("kind") or "",
                      reason=diag.get("reason") or "",
                      missing=(diag.get("readiness") or {}).get("missing") or [])
        with self.engine():
            res = self.call("engine_write", "act",
                            ((self.cfg, board, rid, "retry"), {"task_id": task_id})) or {}
        payload = dict(res) if isinstance(res, dict) else {}
        payload.update({"ok": True, "action": "retry_after_fix", "task_id": task_id,
                        "message": "Карточка перезапущена после исправления."})
        return 200, payload, {"Cache-Control": "no-store"}

    def _card_action(self, room: dict, rec: dict, rid: str, body: dict, action: str):
        """Действия над одной карточкой запроса: остановить, продолжить, сменить модель.

        Разрешены только карточкам этой комнаты и только в статусах `running|ready|
        blocked` (пока работа идёт или вот-вот пойдёт). Вся логика — в
        `server/model_guard.py`: здесь только проверка входа, перевод русских ошибок в
        HTTP-коды и ответ контракта (docs/API.md, «W23.8 Управление карточкой»).
        """
        module = self.mod("model_guard")
        task_id = body.get("task_id")
        if not isinstance(task_id, str) or not TASK_ID_RE.fullmatch(task_id.strip()):
            raise err(400, "Нужен task_id карточки (t_ и 8 hex-символов)", field="task_id")
        task_id = task_id.strip()
        note = body.get("note")
        if note is not None and not isinstance(note, str):
            raise err(400, "note: строка", field="note")
        note = (note or "").strip()[:MAX_NOTE]
        if has_nul(note):
            raise err(400, "В note есть NUL-байт", field="note")
        # своя карточка: только дерево ЭТОГО запроса (иначе это работа другого запроса)
        try:
            self.mod("engine_write").assert_owned(self.cfg, self.board, rid, task_id)
        except Exception as exc:  # noqa: BLE001 - чужое дерево/нет карточки → 404
            raise err(404, "Карточка не из этого запроса", task_id=task_id) from exc
        model = body.get("model")
        provider = body.get("provider")
        if action == "card_model":
            if model is not None and not isinstance(model, str):
                raise err(400, "model: имя модели строкой или «none»", field="model")
            if provider is not None and not isinstance(provider, str):
                raise err(400, "provider: строка", field="provider")
        try:
            if action == "card_stop":
                payload = module.card_stop(self.cfg, room, self.board, task_id, note=note)
            elif action == "card_resume":
                payload = module.card_resume(self.cfg, room, self.board, task_id, note=note)
            else:
                payload = module.card_set_model(self.cfg, room, self.board, task_id,
                                                model=model, provider=provider, note=note)
        except module.GuardError as exc:
            detail = dict(getattr(exc, "detail", {}) or {})
            detail.setdefault("task_id", task_id)
            status = {"not_found": 404, "conflict": 409, "unavailable": 503}.get(exc.code)
            if status is None:
                status = 422 if str(detail.get("field") or "") in ("model", "provider") else 400
            raise ApiError(status, exc.message,
                           code=str(exc.code) if exc.code != "bad_request" else None,
                           detail=detail) from exc
        except ApiError:
            raise
        except Exception as exc:  # noqa: BLE001 - CLI/доска: понятная ошибка, не 500
            raise ApiError(409, str(exc)[:300] or "Не удалось выполнить действие с карточкой",
                           detail={"task_id": task_id, "action": action}) from exc
        payload.setdefault("ok", True)
        payload["action"] = action
        payload["task_id"] = task_id
        return 200, payload, {"Cache-Control": "no-cache"}

    # --- команда, карта, бэклог ---
