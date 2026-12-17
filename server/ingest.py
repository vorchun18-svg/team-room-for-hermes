"""Ingest: превращает завершённый запрос в «здание проекта» комнаты.

Строит roadmap.json / decisions.json / backlog.json / journal.jsonl / reports/index.json
и зеркало для людей в Vault (STATE.md, Журнал.md) — по-русски, детерминированно.

Идемпотентность: пара (root_id, run_id) помечается в реестре (registry.mark_ingested);
повторный вызов с тем же run ничего не добавляет и не воскрешает закрытые пункты.
"""
from __future__ import annotations

import datetime as _dt
import re

from . import decision_registry as dec_reg
from . import phase_book as phase_mod
from . import registry
from . import rooms as rooms_mod
from . import statefiles as sf
from .config import journal_md_path, state_md_path

# --- раскладка по файлам: перенесённые имена доступны отсюда, как и раньше ---
from .ingest_common import (IngestError, KINDS, MONTHS_NOM, MONTHS_RU, PHASE_STATUSES,
    STATUSES, STATUS_ORDER, STATUS_RU, _as_int, _backlog_path, _clean,
    _current_phase, _decisions_path, _journal_path, _now, _phase_template,
    _reports_path, _roadmap_path, _room_id, _sha, _state_dir)  # noqa: F401
from .ingest_extract import (_artifact_kind, _canonical, _extract, _meta_from_detail, _needs_normalize,
    _normalizer, _run_id, version_key)  # noqa: F401
from .ingest_merge import (_append_journal, _backlog_incoming, _backlog_rec, _decisions_list, _empty_added,
    _journal_events, _merge_backlog, _merge_decisions, _merge_reports, _merge_roadmap,
    _next_journal_no, _stable_ids, _sync_decision_items, _text_key)  # noqa: F401
from .normalize_meta import _decisions as _normalized_decisions
from .vault_mirror import (_cell, _fmt_date, _fmt_dt, _fmt_due, _journal_md, _latest_at, _link, _state_md)  # noqa: F401


# --- W32-A1: решения без эха (Д57) -------------------------------------------

_STATUS_RU_MAP = {
    "accepted": "accepted", "accept": "accepted", "approved": "accepted",
    "принято": "accepted", "утверждено": "accepted",
    "rejected": "rejected", "reject": "rejected", "отклонено": "rejected",
    "dismissed": "dismissed", "dismiss": "dismissed", "снято": "dismissed",
    "superseded": "superseded", "устарело": "superseded",
}


def _themed_decisions(decisions, detail=None) -> list[dict]:
    """Прогнать решения версии ответа через нормализатор ТЕМЫ (W32-A1, Д57).

    ``_extract`` отдаёт решения как есть: для современных dict-ответов
    ``server.normalize._decisions`` не вызывается вовсе, поэтому строка
    «… — принято» приходила статусом «предложено» и номером по тексту — и принятое
    возвращалось новым предложением после каждого обновления свода.

    Здесь одна дверь: тема вместо текста, `q_id` из скобок, статус из дописки.
    Записи «только номер + статус» (так пишет карточка обновления свода) тоже
    принимаются — но только как обновление известного решения.
    """
    raw: list[dict] = []
    for item in decisions or []:
        if not isinstance(item, dict):
            continue
        raw.append({"text": item.get("text"), "why": item.get("why"), "id": item.get("id"),
                    "status": item.get("status"), "q_id": item.get("q_id")})
    for item in (detail or {}).get("decisions") or []:
        if not isinstance(item, dict):
            continue
        hint = str(item.get("id") or "").strip()
        text = str(item.get("text") or item.get("decision") or item.get("title") or "").strip()
        if re.fullmatch(r"(?:[A-Za-z0-9_\-]+:)?d_[0-9A-Za-z_\-]{1,60}", hint) and not text:
            raw.append({"id": hint, "status": item.get("status")})
    out: list[dict] = []
    for row in _normalized_decisions(raw):
        row = dict(row)
        row.setdefault("owner", "mikhail")
        out.append(row)
    return out


def _apply_status_only(cfg, room_id: str, root_id: str, decisions, at: int) -> list[str]:
    """Записи «только номер + статус» → смена статуса ИЗВЕСТНОГО решения (Д57 п.3).

    Новых решений такие записи не создают: неизвестный номер просто пропускается.
    """
    hints = []
    for row in decisions or []:
        if not isinstance(row, dict) or not row.get("id_hint"):
            continue
        if str(row.get("text") or "").strip():
            continue
        status = _STATUS_RU_MAP.get(str(row.get("status") or "").lower())
        if not status:
            continue
        hints.append({"id": str(row["id_hint"]), "status": status})
    if not hints:
        return []
    changed = []
    try:
        known = dec_reg.current(cfg, room_id) or {}
    except Exception:  # noqa: BLE001 - реестр вторичен для чтения
        return []
    for hint in hints:
        item_id = hint["id"] if hint["id"].startswith(root_id + ":") else f"{root_id}:{hint['id']}"
        if item_id not in known:
            continue                       # неизвестный номер — не создаём
        try:
            if dec_reg.set_status(cfg, room_id, item_id, hint["status"], by="app",
                                  source_request=root_id):
                changed.append(item_id)
        except Exception:  # noqa: BLE001 - статус в decisions.json уже проставлен
            continue
    return changed


def _carry_decision_qids(cfg, room_id: str, root_id: str, decisions) -> int:
    """Вернуть `q_id` в ``decisions.json`` после проекции реестра (W32-A1, Д57).

    Реестр комнаты хранит только id/text/why/status, поэтому связь «решение ↔
    вопрос» теряется при пересборке файла. Без неё ответ на вопрос не закрывает
    эхо (Д33/Д44). Дописываем номер обратно — данных не переписываем.
    """
    wanted = {}
    for row in decisions or []:
        if not isinstance(row, dict):
            continue
        qid = str(row.get("q_id") or "").strip()
        if not qid or not str(row.get("text") or "").strip():
            continue
        wanted[f"{root_id}:{row.get('id')}"] = qid
    if not wanted:
        return 0
    path = _decisions_path(cfg, room_id)
    with sf.lock_for(path):
        data = sf.read_json(path, None)
        items = data.get("decisions") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return 0
        changed = 0
        for item in items:
            if not isinstance(item, dict) or item.get("q_id"):
                continue
            qid = wanted.get(str(item.get("id") or ""))
            if qid:
                item["q_id"] = qid
                changed += 1
        if changed:
            data["updated_at"] = _now()
            sf.write_json_atomic(path, data)
    return changed


# --- волна 9: карта проекта из ответа руководителя ---------------------------

def _plan_metadata(detail: dict) -> dict:
    """Сырая metadata версии ответа с блоком plan/plan_patch (последняя по времени)."""
    best = None
    for node in (detail or {}).get("tree") or []:
        if not isinstance(node, dict):
            continue
        meta = node.get("metadata")
        if not isinstance(meta, dict) or not ("plan" in meta or "plan_patch" in meta):
            continue
        key = (_as_int(node.get("finished_at")), str(node.get("id") or ""))
        if best is None or key >= best[0]:
            best = (key, meta)
    return best[1] if best else {}


def _is_brief_request(detail: dict, rec: dict | None) -> bool:
    """Запрос — бриф проекта (флаг в реестре, вид запроса или пометка в detail)."""
    rec = rec if isinstance(rec, dict) else {}
    if str(rec.get("kind") or "") in ("brief", "map_from_existing"):
        return True
    return bool(rec.get("brief") or (detail or {}).get("brief"))


def apply_plan_from_detail(cfg, room, detail: dict, rec: dict | None = None) -> dict:
    """WAVE9 §3: ответ брифа → черновик карты; ответ с plan_patch → правка карты.

    Модуль `server/plan.py` пишется параллельно (PLAN-BE): его отсутствие и любые
    ошибки только добавляют предупреждение — приём запроса не падает.
    """
    result: dict = {"applied": None, "warnings": []}
    meta = _plan_metadata(detail)
    if not meta:
        return result
    try:
        from . import contract as contract_mod
        from . import plan as plan_mod
    except Exception:  # noqa: BLE001 - модуля карты ещё нет (или он сломан) — пропускаем
        return result
    room_id = _room_id(room)
    root_id = str((detail or {}).get("id") or (detail or {}).get("root_id") or "")
    try:
        blocks = contract_mod.parse_plan_metadata(meta, room if isinstance(room, dict) else None)
        result["warnings"] = list(blocks.get("warnings") or [])
        if blocks.get("plan_patch"):
            result["applied"] = "plan_patch"
            result["result"] = plan_mod.apply_patch(cfg, room_id, blocks["plan_patch"],
                                                    source="manager")
        elif blocks.get("plan") and _is_brief_request(detail, rec):
            result["applied"] = "plan"
            result["result"] = plan_mod.ingest_plan(cfg, room_id, root_id, meta)
    except Exception as exc:  # noqa: BLE001 - карта вторична по отношению к приёму ответа
        result["warnings"].append("Карту проекта не удалось сохранить: %s" % exc)
        result["error"] = str(exc)[:300]
    return result


# --- W20 §1.7 (P1): предложение этапов из metadata ответа --------------------

def _phases_metadata(detail: dict) -> tuple[dict, dict]:
    """Metadata с `phases_proposal` (последняя по времени карточка) + сам узел."""
    best = None
    for node in (detail or {}).get("tree") or []:
        if not isinstance(node, dict):
            continue
        meta = node.get("metadata")
        if not isinstance(meta, dict) or "phases_proposal" not in meta:
            continue
        key = (_as_int(node.get("finished_at")), str(node.get("id") or ""))
        if best is None or key >= best[0]:
            best = (key, meta, node)
    return (best[1], best[2]) if best else ({}, {})


def apply_phases_from_detail(cfg, room, detail: dict) -> dict:
    """`metadata.phases_proposal` → поле комнаты `phases_proposal` (W20 §1.7).

    Руководитель предлагает этапы ЛЮБОЙ своей карточкой — не только брифом и не
    только по кнопке. Приложение складывает предложение в комнату и НЕ трогает
    её этапы: порядок, переименования, удаления и добавления пользователя
    остаются его. Повторное чтение той же карточки ничего не меняет (отпечаток
    предложения), поэтому решение «отклонено» не воскресает.

    Ошибки не роняют приём ответа: карта вторична, предупреждение — в результат.
    """
    result: dict = {"applied": None, "reason": None, "warnings": [], "proposal": None}
    meta, node = _phases_metadata(detail)
    if not meta:
        return result
    items, warnings = phase_mod.parse_meta_proposal(meta.get("phases_proposal"))
    result["warnings"] = list(warnings)
    room_id = _room_id(room)
    if not items or not room_id:
        return result
    by = str((node or {}).get("assignee") or (node or {}).get("profile")
             or (room or {}).get("orchestrator") or "").strip()
    at = (_as_int((node or {}).get("finished_at")) or _as_int((detail or {}).get("finished_at"))
          or _now())
    source = str((detail or {}).get("id") or (detail or {}).get("root_id") or "").strip()
    info: dict = {}

    def compute(snapshot: dict) -> dict:
        got = phase_mod.capture(snapshot, items, by=by, source=source, at=at)
        info.update(got)
        return {"phases_proposal": got["proposal"]} if got.get("applied") else {}

    try:
        rooms_mod.set_phases_state(cfg, room_id, compute=compute)
    except rooms_mod.RoomsError as exc:
        result["warnings"].append("Предложение этапов не сохранено: %s" % exc.message)
        return result
    result["reason"] = info.get("reason")
    result["proposal"] = info.get("proposal")
    if info.get("applied"):
        result["applied"] = "proposed"
        _append_journal(cfg, room_id, [{
            "at": at, "kind": "phases_proposed", "request_id": source, "task_id": source,
            "actor": "manager",
            "text": "Руководитель предложил этапы проекта: %s"
                    % ", ".join(item["title"] for item in items[:6]),
            "detail": {"items": [item["id"] for item in items], "by": by},
        }])
    return result


def log_phases_decision(cfg, room_id: str, room: dict, decided: dict, action: str) -> None:
    """Запись в журнал комнаты: человек принял или отклонил предложение этапов."""
    proposal = (decided or {}).get("proposal") or {}
    titles = [item.get("title") for item in (proposal.get("items") or [])][:6]
    text = {
        "accept": "Этапы проекта приняты",
        "accept_selected": "Этапы проекта приняты выбранные",
        "reject": "Предложение этапов отклонено",
    }.get(str(action), "Решение по этапам")
    if action == "accept_selected":
        accepted = set(proposal.get("accepted_ids") or [])
        titles = [item.get("title") for item in (proposal.get("items") or [])
                  if item.get("id") in accepted][:6]
    try:
        _append_journal(cfg, room_id, [{
            "at": _now(), "kind": "phases_decided", "actor": "mikhail",
            "text": "%s: %s" % (text, ", ".join(str(t) for t in titles if t)),
            "detail": {"action": str(action), "state": proposal.get("state"),
                       "added": list((decided or {}).get("added") or [])},
        }])
    except Exception:  # noqa: BLE001 - журнал вторичен для решения
        pass


# --- публичный ingest -------------------------------------------------------


def ingest_request(cfg, room, detail: dict) -> dict:
    """Разобрать завершённый запрос в здание проекта. Идемпотентно по (root_id, run_id)."""
    room_id = _room_id(room)
    if not room_id or not isinstance(detail, dict):
        raise IngestError("Нужны комната и detail запроса")
    root_id = str(detail.get("id") or detail.get("root_id") or "").strip()
    if not root_id:
        raise IngestError("В detail нет id запроса")
    # W20 §1.7 (P1): предложение этапов из metadata ЛЮБОЙ карточки руководителя
    # принимаем ДО проверки «ответ ещё не готов»: карточка «предложи этапы» может
    # не нести свода, а этапы в ней уже есть. Этапы комнаты при этом не трогаются.
    phases_res = apply_phases_from_detail(cfg, room, detail)
    title = _clean(detail.get("title")) or root_id
    syn = detail.get("synthesis") or {}
    syn = syn if isinstance(syn, dict) else {}
    if syn.get("state") == "pending" and not detail.get("next_steps") and not detail.get("stage"):
        return {"room": room_id, "root_id": root_id, "run_id": None, "changed": False,
                "added": _empty_added(), "added_counts": {}, "skipped": "not_finished",
                "phases": phases_res}
    at = (_as_int(detail.get("finished_at")) or _as_int(syn.get("at"))
          or _as_int(detail.get("created_at")) or _now())
    run_id = version_key(detail)

    rec = registry.get(cfg, room_id, root_id)
    if rec is None:  # карточка могла прийти извне (adopt) — заводим запись, чтобы работал учёт ingest
        # W38 фикс: подзадача проекта (K2) не корень комнаты — не заводим ей
        # запись корня в реестре (иначе она попадает в roots/orphans и ломает граф).
        if str(detail.get("kind") or "").lower() == "subtask" or detail.get("parent"):
            return {"room": room_id, "root_id": root_id, "run_id": None, "changed": False,
                    "added": _empty_added(), "added_counts": {}, "skipped": "subtask",
                    "phases": phases_res}
        registry.add_request(cfg, room_id, {
            "root_id": root_id, "slug": str(detail.get("slug") or ""), "title": title,
            "text": str(detail.get("text") or ""), "created_at": _as_int(detail.get("created_at")) or at,
            "critic": bool(detail.get("critic")), "mode": str(detail.get("mode") or "auto"),
            "kind": "root",
        })
        rec = {}
    is_first = not (rec or {}).get("ingested")
    if run_id in ((rec or {}).get("ingested") or {}):
        return {"room": room_id, "root_id": root_id, "run_id": run_id, "changed": False,
                "added": _empty_added(), "added_counts": {}, "skipped": "already_ingested"}

    extracted = _extract(detail)
    extracted["decisions"] = _themed_decisions(extracted["decisions"], detail)
    phase_ids, _roadmap = _merge_roadmap(cfg, room_id, root_id, at, extracted["phases"])
    new_decisions, changed_decisions = _merge_decisions(cfg, room_id, root_id, at, extracted["decisions"])
    # W25 M1: реестр решений комнаты — append-only, единственный источник правды.
    # Сюда приходит УЖЕ разрешённый статус (принято/отклонено/снято/устарело),
    # поэтому отменённое решение не «воскресает» в паспорте комнаты.
    try:
        # W32-A1 (Д57 п.3): «только номер + статус» (карточка обновления свода) меняет
        # статус ИЗВЕСТНОГО решения и никогда не заводит новое. В журнал — только
        # строки с текстом, иначе появляется решение с пустым id.
        text_decisions = [row for row in extracted["decisions"]
                          if not row.get("id_hint") or str(row.get("text") or "").strip()]
        _apply_status_only(cfg, room_id, root_id, extracted["decisions"], at=at)
        dec_reg.sync_request(cfg, room_id, root_id, text_decisions, at=at)
        dec_reg.project_decisions(cfg, room_id)
        dec_reg.write_snapshot(cfg, room_id)
        _carry_decision_qids(cfg, room_id, root_id, extracted["decisions"])
    except Exception as exc:  # noqa: BLE001 - реестр памяти не должен ронять приём
        warnings_memory = [{"code": "registry_error",
                            "message": "Реестр решений не обновлён: %s" % exc,
                            "detail": {"room": room_id, "request": root_id}}]
    else:
        warnings_memory = []
    incoming = _backlog_incoming(extracted, root_id)
    new_items, changed_items = _merge_backlog(cfg, room_id, root_id, title, at, incoming)
    _sync_decision_items(cfg, room_id)
    new_reports = _merge_reports(cfg, room_id, root_id, at, extracted["report"])

    by_kind = {}
    for item in new_items:
        by_kind.setdefault(item["kind"], []).append(item)
    counts = {
        "next_steps": len(by_kind.get("next_step", [])),
        "open_questions": len(by_kind.get("open_question", [])),
        "future_questions": len(by_kind.get("future_question", [])),
        "decisions": len(new_decisions),
        "phases": len(phase_ids),
        "artifacts": len(extracted["artifacts"]),
    }
    events = _journal_events(detail, extracted, root_id, title, at, counts, is_first,
                             (room or {}).get("critic") if isinstance(room, dict) else None)
    for report in new_reports:
        events.append({"at": at, "kind": "report_added", "request_id": root_id, "task_id": root_id,
                       "actor": "system", "text": f"Добавлен отчёт «{report['title']}»",
                       "detail": {"key": report["key"], "path": report["path"]}})
    journal = _append_journal(cfg, room_id, events)
    # отметка — ПОСЛЕ записи: если процесс умрёт посреди ingest, повтор версии доделает
    # работу (слияния идемпотентны), а не пропустит её навсегда
    if not registry.mark_ingested(cfg, room_id, root_id, run_id):
        self_skipped = "raced"
    else:
        self_skipped = None
    # короткий ответ — в реестр: по нему ищет search и показывает лента (без чтения доски)
    registry.update(cfg, room_id, root_id, {
        "summary": _clean(syn.get("text_md"))[:600],
        "answer_at": _as_int(syn.get("at")) or at,
        "version": _as_int(syn.get("version")) or 1,
    })
    rec = registry.get(cfg, room_id, root_id) or {}

    # волна 9 (§3): ответ брифа → черновик карты; ответ с plan_patch → правка карты
    plan_res = apply_plan_from_detail(cfg, room, detail, rec)

    added = _empty_added()
    added["next_steps"] = by_kind.get("next_step", [])
    added["open_questions"] = by_kind.get("open_question", [])
    added["future_questions"] = by_kind.get("future_question", [])
    added["decisions"] = new_decisions
    added["phases"] = phase_ids
    added["artifacts"] = extracted["artifacts"]
    changed = bool(phase_ids or new_decisions or changed_decisions or new_items or changed_items
                   or new_reports or journal)
    return {"room": room_id, "root_id": root_id, "run_id": run_id, "changed": changed,
            "added": added, "added_counts": counts, "skipped": self_skipped,
            "ingested": dict(rec.get("ingested") or {}),
            "warnings": (list(detail.get("warnings") or []) + list(plan_res.get("warnings") or [])
                         + list(phases_res.get("warnings") or []) + warnings_memory),
            "plan": plan_res, "phases": phases_res}


# --- чтение состояния -------------------------------------------------------

def _phases_public(cfg, room_id: str) -> tuple[list[dict], int, dict | None]:
    """Этапы комнаты + статусы из её roadmap.json (W17-R §1, B-8).

    Списка этапов в коде нет: берём этапы самой комнаты (поле `phases` либо
    миграцию чтением из её карты). У комнаты без этапов полоса пустая — это
    нормальное состояние, а не ошибка.
    """
    data = sf.read_json(_roadmap_path(cfg, room_id), None)
    stored = {}
    # Этапы — свойство КОМНАТЫ (W17-R §1): берём её поле `phases` (правки видны на
    # карте сразу, без ожидания следующего приёма ответа), а для старых комнат без
    # поля — миграцию чтением из их собственного файла карты.
    room_obj = rooms_mod.get_room(cfg, str(room_id)) or {"id": room_id}
    declared = phase_mod.phases_of(cfg, room_obj)
    if isinstance(data, dict):
        stored = {p.get("id"): p for p in (data.get("phases") or []) if isinstance(p, dict)}
    phases = []
    for item in declared:
        phase_id, title = item["id"], item["title"]
        got = stored.get(phase_id) or {}
        base = _phase_template(phase_id, title)
        base.update({k: v for k, v in got.items() if v is not None})
        base["id"], base["title"] = phase_id, title
        phases.append(base)
    updated = _as_int(data.get("updated_at")) if isinstance(data, dict) else 0
    return phases, updated, _current_phase(phases)


def _backlog_items(cfg, room_id: str) -> list[dict]:
    data = sf.read_json(_backlog_path(cfg, room_id), None)
    items = data.get("items") if isinstance(data, dict) else []
    return [i for i in (items or []) if isinstance(i, dict)]


def _backlog_counts(items: list[dict]) -> dict:
    counts = {status: 0 for status in STATUSES}
    for item in items:
        status = str(item.get("status") or "open")
        counts[status] = counts.get(status, 0) + 1
    counts["total"] = len(items)
    return counts


def roadmap_view(cfg, room_id: str) -> dict:
    """Roadmap в форме API §3.5: этапы комнаты + решения + предложение этапов."""
    phases, updated, current = _phases_public(cfg, room_id)
    room = rooms_mod.get_room(cfg, str(room_id)) or {}
    proposal = phase_mod.proposal_of(room)
    return {"room": str(room_id), "updated_at": updated, "current": current,
            "phases": phases, "decisions": _decisions_list(cfg, room_id),
            # W20 §1.7: карта проекта показывает предложение руководителя и его
            # короткую подпись — отдельного запроса интерфейсу не нужно.
            "phases_proposal": proposal,
            "proposal_text": phase_mod.state_text(proposal)}


def _proposal_item(cfg, room_id: str) -> dict | None:
    """Строка «Руководитель предлагает этапы» для вкладки «От вас нужно» (W20 §1.7).

    Это НЕ запись бэклога: файл комнаты не меняется, строка живёт в ответе, пока
    предложение ждёт решения человека. Поэтому счётчики самого бэклога (записи)
    остаются прежними — новый вид элемента в файле не появляется.
    """
    room = rooms_mod.get_room(cfg, str(room_id)) or {}
    proposal = phase_mod.proposal_of(room)
    if not proposal or proposal.get("state") != "proposed":
        return None
    titles = [item.get("title") or "" for item in proposal.get("items") or []]
    return {
        "id": "phases_proposal",
        "kind": "phases_proposal",
        "status": "open",
        "text": "Руководитель предлагает этапы проекта: %s" % ", ".join(titles[:4])
                + ("…" if len(titles) > 4 else ""),
        "why": "Примите все, выберите нужные или отклоните — этапы останутся вашими: "
               "порядок, названия и удаления вы правите сами.",
        "source_title": str(room.get("title") or room_id),
        "source_request": None,
        "owner": room.get("orchestrator"),
        "due": None,
        "created_at": int(proposal.get("at") or 0),
        "updated_at": int(proposal.get("at") or 0),
        "count": len(titles),
        "titles": titles,
        "by": str(proposal.get("by") or ""),
        "proposal_text": phase_mod.state_text(proposal),
    }


def backlog_view(cfg, room_id: str) -> dict:
    """Бэклог в форме API §3.5 + группы «ждёт тебя / шаги / будущие вопросы»."""
    items = _backlog_items(cfg, room_id)
    items.sort(key=lambda i: (STATUS_ORDER.get(str(i.get("status")), 9), str(i.get("due") or "9999-12-31"),
                              _as_int(i.get("created_at")), str(i.get("id"))))
    sections = {
        "inbox": [i for i in items if i.get("status") in ("open", "asked")
                  and i.get("kind") in ("open_question", "decision")],
        "next_steps": [i for i in items if i.get("kind") == "next_step" and i.get("status") in ("open", "asked")],
        "future_questions": [i for i in items if i.get("kind") == "future_question"],
        "decisions": [i for i in items if i.get("kind") == "decision"],
    }
    # W20 §1.7: предложение этапов ждёт решения человека — строка «От вас нужно» (в «Нужен
    # ваш ответ», сверху: это редкое и важное действие). Живёт в ответе, а не в файле
    # бэклога: закрыть её статусом нельзя, только «принять/отклонить» на карте.
    proposal_item = _proposal_item(cfg, room_id)
    if proposal_item:
        items = [proposal_item] + items
        sections["inbox"] = [proposal_item] + sections["inbox"]
        sections["proposal"] = [proposal_item]
    # W29-P6: карта проекта не собрана, а завершённые запросы есть — один раз
    # показываем пункт «Предлагаю собрать карту проекта» с кнопками. Живёт в ответе
    # (файл бэклога не меняется), «Не сейчас» откладывает его на две недели.
    roadmap_offer = None
    if not proposal_item:
        try:
            from . import results as results_mod
        except ImportError:              # pragma: no cover - плоский импорт
            results_mod = None           # type: ignore
        if results_mod is not None:
            try:
                roadmap_offer = results_mod.roadmap_offer(
                    cfg, rooms_mod.get_room(cfg, str(room_id)) or {})
            except Exception:            # noqa: BLE001 — подсказка вторична
                roadmap_offer = None
    if roadmap_offer:
        items = [roadmap_offer] + items
        sections["inbox"] = [roadmap_offer] + sections["inbox"]
        sections["roadmap_offer"] = [roadmap_offer]
    updated = 0
    for item in items:
        updated = max(updated, _as_int(item.get("updated_at")))
    return {"room": str(room_id), "updated_at": updated, "counts": _backlog_counts(items),
            "items": items,
            # Строка предложения — отдельно от записей бэклога (id `phases_proposal`):
            # её нельзя закрыть статусом, только «принять/отклонить» на карте.
            "proposal_item": proposal_item,
            "roadmap_offer": roadmap_offer,
            "sections": sections}


def _reports_list(cfg, room_id: str) -> list[dict]:
    data = sf.read_json(_reports_path(cfg, room_id), None)
    items = data.get("items") if isinstance(data, dict) else []
    out = [i for i in (items or []) if isinstance(i, dict)]
    out.sort(key=lambda i: _as_int(i.get("created_at")), reverse=True)
    return out


def journal_view(cfg, room_id: str, limit: int = 50, q: str | None = None) -> dict:
    """Журнал комнаты свежими сверху, с поиском по тексту/виду события."""
    events = sf.read_jsonl(_journal_path(cfg, room_id))
    needle = str(q or "").strip().lower()
    if needle:
        events = [e for e in events if needle in str(e.get("text") or "").lower()
                  or needle in str(e.get("kind") or "").lower()]
    limit = max(1, min(int(limit or 50), 200))
    total = len(events)
    items = list(reversed(events))[:limit]
    return {"room": str(room_id), "items": items,
            "next_cursor": str(items[-1].get("at")) if len(items) < total and items else None,
            "has_more": total > len(items)}


def load_state(cfg, room_id: str) -> dict:
    """Всё «здание проекта» комнаты: дорожная карта, решения, бэклог, журнал, отчёты."""
    return {
        "room": str(room_id),
        "roadmap": roadmap_view(cfg, room_id),
        "decisions": _decisions_list(cfg, room_id),
        "backlog": backlog_view(cfg, room_id),
        "journal": sf.read_jsonl(_journal_path(cfg, room_id))[-500:],
        "reports": _reports_list(cfg, room_id),
    }


# --- действия с бэклогом ----------------------------------------------------

def _find_item(items: list[dict], item_id: str) -> dict | None:
    return next((i for i in items if str(i.get("id")) == str(item_id)), None)


def _local_part(item_id: str) -> str:
    """`<root>:ns_1` → `ns_1`; короткий id возвращается как есть."""
    return str(item_id or "").split(":", 1)[-1]


def ensure_backlog_item(cfg, room_id: str, item_id: str, detail: dict | None = None) -> dict | None:
    """Пункт бэклога по id из метаданных запроса: создать, если watcher ещё не принял.

    Шаги на странице запроса берут id из `RequestDetail.next_steps` (`<root_id>:ns_1`),
    а в бэклоге комнаты они появляются только после ingest. Пока приёма не было,
    отметка «шаг выполнен» падала с 404 — здесь пункт переносится из нормализованных
    метаданных запроса и дальше действие идёт обычным путём.

    `None` — пункта нет ни в бэклоге, ни в запросе (тогда вызывающий отдаёт 404).
    """
    item_id = str(item_id or "").strip()
    if not item_id:
        return None
    found = _find_item(_backlog_items(cfg, room_id), item_id)
    if found is not None:
        return found
    if not isinstance(detail, dict) or ":" not in item_id:
        return None
    root_id = item_id.split(":", 1)[0]
    detail_id = str(detail.get("id") or detail.get("root_id") or "").strip()
    if not root_id or detail_id != root_id:
        return None  # чужой id: элемент не принадлежит этому запросу
    extracted = _extract(detail)
    local = _local_part(item_id)
    target = None
    for raw in _backlog_incoming(extracted, root_id):
        raw_id = str(raw.get("id") or "")
        if raw_id == item_id or _local_part(raw_id) == local:
            target = raw
            break
    if target is None:
        return None
    at = _now()
    title = _clean(detail.get("title")) or root_id
    path = _backlog_path(cfg, room_id)
    with sf.lock_for(path):
        data = sf.read_json(path, None)
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            data = {"room": room_id, "items": [], "updated_at": 0}
        existing = _find_item(data["items"], item_id)
        if existing is not None:
            return existing
        rec = _backlog_rec(item_id, target["kind"], target["text"], target.get("owner"),
                           target.get("due"), target.get("status") or "open", root_id, title, at)
        data["items"].append(rec)
        data["updated_at"] = at
        sf.write_json_atomic(path, data)
    if rec["kind"] == "next_step":
        _append_journal(cfg, room_id, [{
            "at": at, "kind": "step_added", "request_id": root_id, "task_id": root_id,
            "actor": "system", "text": f"Шаг добавлен в бэклог: «{_clean(rec['text'])[:120]}»",
            "detail": {"item_id": item_id, "status": rec["status"], "late": True},
        }])
    return rec


def set_backlog_status(cfg, room_id: str, item_id: str, status: str, due=None, detail=None) -> dict:
    """Сменить статус элемента (и, если передана, дату). Пишет событие в журнал."""
    if status not in STATUSES:
        raise IngestError("status: open|asked|done|dismissed", "bad_request", {"allowed": list(STATUSES)})
    if due is not None:
        try:
            _dt.date.fromisoformat(str(due))
        except ValueError as exc:
            raise IngestError("due: YYYY-MM-DD", "bad_request", {"due": due}) from exc
    path = _backlog_path(cfg, room_id)
    if detail is not None and _find_item(_backlog_items(cfg, room_id), item_id) is None:
        ensure_backlog_item(cfg, room_id, item_id, detail)
    with sf.lock_for(path):
        data = sf.read_json(path, None)
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise IngestError("Элемент бэклога не найден", "not_found", {"item_id": item_id})
        target = _find_item(items, item_id)
        if target is None:
            raise IngestError("Элемент бэклога не найден", "not_found", {"item_id": item_id})
        target["status"] = status
        if due is not None:
            target["due"] = str(due) if due else None
        target["updated_at"] = _now()
        data["updated_at"] = target["updated_at"]
        sf.write_json_atomic(path, data)
    kind = "question_answered" if target.get("kind") in ("open_question", "future_question") else "step_done"
    _append_journal(cfg, room_id, [{
        "at": target["updated_at"], "kind": kind, "request_id": target.get("source_request"),
        "task_id": target.get("source_request"), "actor": "mikhail",
        "text": f"«{_clean(target.get('text'))[:120]}» → {STATUS_RU.get(status, status)}",
        "detail": {"item_id": item_id, "status": status},
    }])
    return target


def mark_asked(cfg, room_id: str, item_id: str, root_id: str | None = None) -> dict:
    """Пометить элемент «задан»: статус asked и ссылка на созданный запрос."""
    path = _backlog_path(cfg, room_id)
    with sf.lock_for(path):
        data = sf.read_json(path, None)
        items = data.get("items") if isinstance(data, dict) else None
        target = _find_item(items or [], item_id)
        if target is None:
            raise IngestError("Элемент бэклога не найден", "not_found", {"item_id": item_id})
        if target.get("status") in ("open", "asked"):
            target["status"] = "asked"
        if root_id:
            target["asked_request"] = str(root_id)
        target["updated_at"] = _now()
        data["updated_at"] = target["updated_at"]
        sf.write_json_atomic(path, data)
    return target


def ask_item(cfg, room_id: str, item_id: str, text: str | None = None, detail: dict | None = None) -> str:
    """Текст нового запроса из элемента бэклога (карточку создаёт вызывающий)."""
    item = _find_item(_backlog_items(cfg, room_id), item_id)
    if item is None and detail is not None:
        item = ensure_backlog_item(cfg, room_id, item_id, detail)
    if item is None:
        raise IngestError("Элемент бэклога не найден", "not_found", {"item_id": item_id})
    body = _clean(text) or _clean(item.get("text"))
    kind = item.get("kind")
    lead = {
        "next_step": "Следующий шаг по проекту",
        "future_question": "Вопрос на будущее по проекту",
        "open_question": "Вопрос, который ждёт решения",
        "decision": "Решение, которое нужно принять",
    }.get(kind, "Пункт бэклога")
    source = _clean(item.get("source_title")) or str(item.get("source_request") or "")
    lines = [f"{lead}: {body}", "", f"Источник: «{source}» ({item.get('source_request')})."]
    if item.get("owner"):
        lines.append(f"Владелец: {item['owner']}.")
    if item.get("due"):
        lines.append(f"Срок: {item['due']}.")
    lines.append("Нужен разбор и следующий шаг, как в прошлый раз.")
    return "\n".join(lines).strip()


# --- зеркало для людей в Vault ---------------------------------------------


def write_vault_mirror(cfg, room_id: str, dry_run: bool = False) -> bool:
    """Записать <vault_dir>/<room.id>/STATE.md и Журнал.md. True — содержимое изменилось.

    Пути — из `config.state_md_path/journal_md_path` (их же отдаёт contract агентам).
    Детерминированно (никаких «сейчас»), сравнение по байтам: без изменений файл
    не перезаписывается. `dry_run=True` — только посчитать, изменилось бы ли.
    Если зеркало выключено (Vault не найден), тихо ничего не делает.
    """
    if not getattr(cfg, "vault_enabled", True):
        return False
    room = rooms_mod.get_room(cfg, room_id) or {}
    title = str(room.get("title") or room_id)
    state = load_state(cfg, room_id)
    files = {
        state_md_path(cfg, room_id): _state_md(cfg, room_id, title, state),
        journal_md_path(cfg, room_id): _journal_md(cfg, room_id, title, state),
    }
    changed = False
    for path, text in files.items():
        if dry_run:
            try:
                current = path.read_bytes()
            except OSError:
                current = None
            changed = changed or current != text.encode("utf-8")
        else:
            changed = sf.write_text_if_changed(path, text) or changed
    if not dry_run:
        # W25 M1 п.6: читаемый вид реестра решений в Vault (`Решения/реестр.md`).
        try:
            dec_reg.write_mirror(cfg, room_id)
        except Exception:  # noqa: BLE001 - зеркало реестра вторично
            pass
    return changed
