"""Пакет задачи: «Утверждённый пакет», «Журнал обсуждения» и передача в комнату (Д40).

Зачем модуль: обсуждение задачи заканчивается не «сводом», а пакетом, который можно
передать дальше. Пакет — это ДВА файла с разным назначением:

* **«Утверждённый пакет»** — только то, что человек согласовал: согласованные пункты
  плана, ответы на вопросы, принятые решения, ветки с «да». Отвергнутое и спорное
  сюда НЕ попадает (это и есть правило продукта), они остаются в журнале;
* **«Журнал обсуждения»** — вся история: все пункты со статусами, все вопросы (в том
  числе без ответа), треды «согласен / не согласен / нужен материал / обсудить»,
  ветки с решениями и своими вариантами, решения, передачи.

Передача в другую комнату (`package_handover`): создаёт задачу-корень в целевой
комнате со ссылкой на пакет и **работу НЕ запускает** — карточка ложится в `triage`
без исполнителя, тело прямо говорит «это передача, а не запуск». Повторная передача
в ту же комнату второй карточки не создаёт (идемпотентность по паре «задача → комната»).

Свойства: без вызова моделей; файлы пишутся ТОЛЬКО в каталог данных приложения
(`<data_dir>/packages/<room>/<rid>/`), атомарно (tmp + replace); в Vault и в боевые
каталоги модуль не пишет. Источник правды для пунктов — план задачи (его отдаёт
`GET /api/requests/<rid>/plan`, ключ `plan` в детали задачи); нет плана — пакет
собирается из вопросов, решений и ветвей предложения и честно пишет об этом.

    python -m unittest tests.test_package -v
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from pathlib import Path

try:  # пакетный и «плоский» импорт (python server/app.py)
    from . import context_pack as ctx_mod
    from . import questions as questions_mod
    from . import registry as registry_mod
except ImportError:  # pragma: no cover
    import context_pack as ctx_mod            # type: ignore
    import questions as questions_mod         # type: ignore
    import registry as registry_mod           # type: ignore

PACKAGES_DIR = "packages"
STATE_FILE = "package.json"
APPROVED_FILE = "approved-package.md"
JOURNAL_FILE = "discussion-log.md"
MAX_TEXT = 4000
#: состояния пакета (общее перечисление; зеркало — `web/js/views/task-plan*`, C1)
PACKAGE_STATES = ("none", "draft", "approved", "handed_over")
#: статусы пунктов плана, которые в «Утверждённый пакет» НЕ попадают
NOT_APPROVED_ITEM = ("disputed", "rejected", "proposed")
#: статусы решения, которые считаются принятыми (остальные — предложение/отказ)
ACCEPTED_DECISION = ("accepted", "принято", "done", "closed")
#: решения по ветке, при которых создаётся подзадача
BRANCH_YES = ("yes", "accepted")


def _now() -> int:
    return int(time.time())


def _engine():
    """Модуль записи в движок (ленивый импорт: тесты подменяют subprocess)."""
    try:
        from . import engine_write as engine_write_mod
    except ImportError:  # pragma: no cover
        import engine_write as engine_write_mod  # type: ignore
    return engine_write_mod


def _text(value, limit: int = MAX_TEXT) -> str:
    """Однострочный текст: пробелы схлопнуты, длина ограничена."""
    flat = " ".join(str(value or "").split())
    return questions_mod.clip(flat, limit)


# ------------------------------------------------------------------ файлы ---
def package_dir(cfg, room_id, rid) -> Path:
    """Каталог пакета: `<data_dir>/packages/<room>/<rid>/`."""
    return Path(getattr(cfg, "data_dir")) / PACKAGES_DIR / str(room_id) / str(rid)


def state_path(cfg, room_id, rid) -> Path:
    return package_dir(cfg, room_id, rid) / STATE_FILE


def approved_path(cfg, room_id, rid) -> Path:
    return package_dir(cfg, room_id, rid) / APPROVED_FILE


def journal_path(cfg, room_id, rid) -> Path:
    return package_dir(cfg, room_id, rid) / JOURNAL_FILE


def read_state(cfg, room_id, rid) -> dict:
    """Сохранённое состояние пакета (пусто — пакет ещё не собирали)."""
    try:
        data = json.loads(state_path(cfg, room_id, rid).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(path: Path, text: str) -> str:
    """Атомарная запись файла пакета; возвращает путь строкой."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
    return str(path)


def _public_path(cfg, path) -> str:
    """Путь для API и карточки: относительно каталога данных, без раскладки машины.

    P2: абсолютный путь сервера наружу не отдаём — он выдаёт устройство машины.
    Файл всегда лежит внутри `<data_dir>/packages/...`, поэтому относительного
    пути достаточно; кто читает файл, знает свой каталог данных.
    """
    try:
        root = Path(str(getattr(cfg, "data_dir", "") or "")).resolve()
        return Path(str(path)).resolve().relative_to(root).as_posix()
    except (ValueError, OSError):
        return Path(str(path)).name


# -------------------------------------------------------------- чтение детали ---
def plan_of(detail) -> dict:
    """План задачи из детали (`plan`) или пустой словарь (B1 может быть не готов)."""
    plan = (detail or {}).get("plan")
    return plan if isinstance(plan, dict) else {}


def items_of(detail) -> list[dict]:
    """Пункты плана в одной форме: ``{id, text, kind, status, needs_material, thread}``."""
    out: list[dict] = []
    for index, raw in enumerate(plan_of(detail).get("items") or []):
        if not isinstance(raw, dict):
            continue
        out.append({"id": str(raw.get("id") or "p%d" % (index + 1)),
                    "text": _text(raw.get("text"), 600),
                    "kind": str(raw.get("kind") or "step"),
                    "status": str(raw.get("status") or "proposed"),
                    "needs_material": bool(raw.get("needs_material")),
                    "thread": [dict(item) for item in (raw.get("thread") or [])
                               if isinstance(item, dict)],
                    "updated_at": raw.get("updated_at")})
    return out


def _proposal_of(cfg, room, rid) -> dict:
    """Предложение задач комнаты (существующее `projects`); сбой = пусто."""
    try:
        try:
            from . import projects as projects_mod
        except ImportError:  # pragma: no cover
            import projects as projects_mod      # type: ignore
        got = projects_mod.get(cfg, room, rid) if room else None
    except Exception:  # noqa: BLE001 - предложение вторично для пакета
        return {}
    return got if isinstance(got, dict) else {}


def branches_of(detail, proposal=None) -> list[dict]:
    """Ветки в одной форме из плана (B1) и из предложения задач (существующее).

    ``decision``: ``yes`` / ``no`` / ``custom`` / ``pending``; ``task_id`` — уже
    созданная подзадача. Подзадача создаётся только по «да» и только существующим
    механизмом `projects` — пакет ничего не создаёт сам (Д43).
    """
    out: list[dict] = []
    seen: set = set()
    for index, raw in enumerate(plan_of(detail).get("branches") or []):
        if not isinstance(raw, dict):
            continue
        status = str(raw.get("status") or "proposed")
        decision = {"accepted": "yes", "declined": "no", "custom": "custom"}.get(status, "pending")
        branch_id = str(raw.get("id") or "b%d" % (index + 1))
        seen.add(branch_id)
        out.append({"id": branch_id, "title": _text(raw.get("title"), 200),
                    "decision": decision, "status": status,
                    "custom_text": _text(raw.get("custom_text"), 600),
                    "task_id": str(raw.get("task_id") or "") or None, "source": "plan"})
    proposal = proposal if isinstance(proposal, dict) else {}
    for index, raw in enumerate(proposal.get("branches") or []):
        if not isinstance(raw, dict):
            continue
        branch_id = str(raw.get("id") or "pb%d" % (index + 1))
        if branch_id in seen:
            continue
        decision = str(raw.get("decision") or "pending")
        out.append({"id": branch_id, "title": _text(raw.get("title"), 200),
                    "decision": decision if decision in ("yes", "no", "custom") else "pending",
                    "status": decision, "custom_text": _text(raw.get("custom_text"), 600),
                    "task_id": str(raw.get("task_id") or "") or None, "source": "proposal"})
    return out


def accepted_branches(detail, proposal=None) -> list[dict]:
    """Ветки с «да» (или своим вариантом) — только они попадают в пакет."""
    return [item for item in branches_of(detail, proposal) if item.get("decision") in ("yes", "custom")]


def agreed_items(detail) -> list[dict]:
    """Согласованные пункты плана — единственное, что идёт в «Утверждённый пакет»."""
    return [item for item in items_of(detail) if item.get("status") == "agreed"]


def excluded_items(detail) -> list[dict]:
    """Спорные и отвергнутые пункты: остаются в журнале, в пакет не входят."""
    return [item for item in items_of(detail) if item.get("status") in NOT_APPROVED_ITEM]


def answered_questions(detail) -> list[dict]:
    """Вопросы с ответом человека (ответ не переспрашивается — Д37)."""
    out: list[dict] = []
    for raw in (detail or {}).get("open_questions") or []:
        if not isinstance(raw, dict):
            continue
        answer = questions_mod.answer_text(raw)
        if not answer:
            continue
        out.append({"id": str(raw.get("id") or ""), "text": _text(raw.get("text"), 600),
                    "answer": _text(answer, 600), "answered_at": raw.get("answered_at")})
    return out


def open_questions(detail) -> list[dict]:
    """Вопросы без ответа — журнал, не пакет."""
    out = []
    for raw in (detail or {}).get("open_questions") or []:
        if isinstance(raw, dict) and not questions_mod.answer_text(raw) and not raw.get("dismissed"):
            out.append({"id": str(raw.get("id") or ""), "text": _text(raw.get("text"), 600),
                        "blocking": bool(raw.get("blocking"))})
    return out


def accepted_decisions(detail) -> list[dict]:
    """Принятые решения задачи (предложенные, эхо и отклонённые — в журнал).

    P2: `superseded`/эхо и копии по сходству в «Утверждённый пакет» не попадают —
    иначе одно решение едет в пакет дважды и решение-эхо выглядит отдельным.
    """
    out: list[dict] = []
    for raw in (detail or {}).get("decisions") or []:
        if not isinstance(raw, dict) or not _text(raw.get("text")):
            continue
        status = str(raw.get("status") or "").lower()
        if status in ("superseded", "echo", "rejected"):
            continue
        if raw.get("superseded") or raw.get("echo") or raw.get("duplicate_of"):
            continue
        if status in ACCEPTED_DECISION or (raw.get("open") is False and status not in ("rejected",)):
            out.append({"id": str(raw.get("id") or ""), "text": _text(raw.get("text"), 600)})
    return out


def all_decisions(detail) -> list[dict]:
    return [{"id": str(raw.get("id") or ""), "text": _text(raw.get("text"), 600),
             "status": str(raw.get("status") or "")}
            for raw in (detail or {}).get("decisions") or [] if isinstance(raw, dict)]


def steps_of(detail) -> list[dict]:
    return [{"text": _text(raw.get("text"), 400), "owner": str(raw.get("owner") or ""),
             "done": bool(raw.get("done"))}
            for raw in (detail or {}).get("next_steps") or [] if isinstance(raw, dict)]


# ------------------------------------------------------------------ проверки ---
def is_approved(detail, proposal=None) -> bool:
    """Утверждён ли пакет: только согласованный план (P2).

    Без плана пакет утверждённым не считается: один ответ или решение — это ещё
    не согласованный план, передавать в другую комнату нечего.
    """
    plan = plan_of(detail)
    state = str(plan.get("state") or "").lower()
    if state:
        return state in ("approved", "handed_over")
    return False


def scope(detail, proposal=None) -> dict:
    """Проверка рамок задачи (Д38): посторонние пункты, шаги и ветки — предложением."""
    frame = " ".join(str((detail or {}).get(key) or "") for key in ("title", "title_short", "text"))
    parts = []
    for kind, items in (("item", items_of(detail)), ("branch", branches_of(detail, proposal)),
                        ("step", steps_of(detail))):
        if not items:
            continue
        got = ctx_mod.scope_check(frame, items, kind=kind)
        got["out_of_scope"] = [dict(row, kind=kind) for row in got["out_of_scope"]]
        parts.append(got)
    return {"frame": _text(frame, 300),
            "checked": sum(part["checked"] for part in parts),
            "out_of_scope": [row for part in parts for row in part["out_of_scope"]],
            "skipped": sum(part["skipped"] for part in parts),
            "count": sum(len(part["out_of_scope"]) for part in parts),
            "kind": "scope"}


def counts(detail, proposal=None) -> dict:
    """Счётчики пакета — по ним интерфейс пишет «согласовано N из M»."""
    items = items_of(detail)
    branches = branches_of(detail, proposal)
    return {"items_total": len(items),
            "items_agreed": len([item for item in items if item.get("status") == "agreed"]),
            "items_disputed": len([item for item in items if item.get("status") == "disputed"]),
            "items_rejected": len([item for item in items if item.get("status") == "rejected"]),
            "items_proposed": len([item for item in items if item.get("status") == "proposed"]),
            "questions_total": len((detail or {}).get("open_questions") or []),
            "questions_answered": len(answered_questions(detail)),
            "questions_open": len(open_questions(detail)),
            "branches_total": len(branches),
            "branches_yes": len([item for item in branches if item.get("decision") in ("yes", "custom")]),
            "branches_no": len([item for item in branches if item.get("decision") == "no"]),
            "decisions_accepted": len(accepted_decisions(detail))}


# --------------------------------------------------------------- два файла ---
KIND_RU = {"step": "шаг", "question": "вопрос", "decision": "решение", "risk": "риск"}
STATUS_RU = {"agreed": "согласовано", "disputed": "спорно", "rejected": "отвергнуто",
             "proposed": "предложено"}


def _head(detail, room, rid, heading: str, note: str) -> list[str]:
    stamp = time.strftime("%d.%m.%Y %H:%M", time.localtime())
    return ["# %s" % heading, "",
            "Задача: %s · комната: %s · собрано: %s"
            % (_text(detail.get("title") or rid, 200), _text((room or {}).get("title") or "", 80), stamp),
            "", note, ""]


def approved_md(detail, room, rid, proposal=None) -> str:
    """Текст «Утверждённого пакета»: ТОЛЬКО согласованное (Д40)."""
    data = counts(detail, proposal)
    lines = _head(detail, room, rid, "Утверждённый пакет",
                  "Здесь только то, что вы согласовали. Отвергнутое и спорное сюда не "
                  "попадает — оно остаётся в «Журнале обсуждения».")
    agreed = agreed_items(detail)
    lines.append("## План: согласовано %d из %d" % (data["items_agreed"], data["items_total"]))
    lines.append("")
    if agreed:
        for index, item in enumerate(agreed, 1):
            lines.append("%d. [%s] %s" % (index, KIND_RU.get(item["kind"], item["kind"]), item["text"]))
    else:
        lines.append("Согласованных пунктов плана нет.")
    lines.append("")
    answers = answered_questions(detail)
    lines.append("## Ответы на вопросы (%d)" % len(answers))
    lines.append("")
    if answers:
        for index, item in enumerate(answers, 1):
            lines.append("%d. Вопрос: %s" % (index, item["text"]))
            lines.append("   Ответ: %s" % item["answer"])
    else:
        lines.append("Ответов пока нет.")
    lines.append("")
    decisions = accepted_decisions(detail)
    lines.append("## Принятые решения (%d)" % len(decisions))
    lines.append("")
    if decisions:
        lines.extend("- %s" % item["text"] for item in decisions)
    else:
        lines.append("Принятых решений нет.")
    lines.append("")
    branches = accepted_branches(detail, proposal)
    lines.append("## Ветки и подзадачи (%d)" % len(branches))
    lines.append("")
    if branches:
        for item in branches:
            where = ("задача %s" % item["task_id"]) if item.get("task_id") else "задача ещё не создана"
            tail = (" — свой вариант: %s" % item["custom_text"]) if item.get("custom_text") else ""
            lines.append("- «%s» — да (%s)%s" % (item["title"], where, tail))
    else:
        lines.append("Веток, согласованных к работе, нет.")
    lines.append("")
    if data["items_disputed"] or data["items_rejected"] or data["items_proposed"]:
        lines.append("## Что в пакет не вошло")
        lines.append("")
        lines.append("Спорных: %d · отвергнутых: %d · ждут обсуждения: %d. Подробности — "
                     "«Журнал обсуждения»." % (data["items_disputed"], data["items_rejected"],
                                               data["items_proposed"]))
        lines.append("")
    lines.append("Передача пакета в другую комнату работу там не запускает: задача встаёт в "
                 "очередь и ждёт решения человека.")
    return "\n".join(lines).rstrip() + "\n"


def journal_md(detail, room, rid, proposal=None) -> str:
    """Текст «Журнала обсуждения»: вся история со статусами (Д40)."""
    data = counts(detail, proposal)
    lines = _head(detail, room, rid, "Журнал обсуждения",
                  "Вся история: пункты со статусами, вопросы, ветки, решения, треды. "
                  "Это память задачи, а не результат.")
    lines.append("## Счётчики")
    lines.append("")
    lines.append("Пунктов: %d (согласовано %d, спорно %d, отвергнуто %d, предложено %d). "
                 "Вопросов: %d (с ответом %d). Веток: %d (да %d, нет %d). Решений принято: %d."
                 % (data["items_total"], data["items_agreed"], data["items_disputed"],
                    data["items_rejected"], data["items_proposed"], data["questions_total"],
                    data["questions_answered"], data["branches_total"], data["branches_yes"],
                    data["branches_no"], data["decisions_accepted"]))
    lines.append("")
    items = items_of(detail)
    lines.append("## Пункты плана (%d)" % len(items))
    lines.append("")
    if items:
        for index, item in enumerate(items, 1):
            lines.append("%d. [%s · %s] %s" % (index, KIND_RU.get(item["kind"], item["kind"]),
                                               STATUS_RU.get(item["status"], item["status"]),
                                               item["text"]))
            for entry in item["thread"]:
                who = _text(entry.get("by"), 40)
                what = _text(entry.get("text"), 300)
                lines.append("   - %s: %s%s" % (entry.get("kind") or "reply", who,
                                                (" — " + what) if what else ""))
    else:
        lines.append("Плана у задачи ещё нет.")
    lines.append("")
    questions = (detail or {}).get("open_questions") or []
    lines.append("## Вопросы (%d)" % len(questions))
    lines.append("")
    if questions:
        for index, raw in enumerate(questions, 1):
            if not isinstance(raw, dict):
                continue
            answer = questions_mod.answer_text(raw)
            state = "отвечен" if answer else ("снят" if raw.get("dismissed") else "ждёт ответа")
            tail = (" — ответ: " + _text(answer, 300)) if answer else ""
            if raw.get("auto_closed") == "topic_answered":
                state = "закрыт прежним ответом по той же теме"
            lines.append("%d. [%s] %s%s" % (index, state, _text(raw.get("text"), 400), tail))
    else:
        lines.append("Вопросов не было.")
    lines.append("")
    branches = branches_of(detail, proposal)
    lines.append("## Ветки (%d)" % len(branches))
    lines.append("")
    if branches:
        for item in branches:
            tail = (" — свой вариант: " + item["custom_text"]) if item["custom_text"] else ""
            task = (" — задача %s" % item["task_id"]) if item.get("task_id") else ""
            lines.append("- «%s» — %s%s%s" % (item["title"], item["decision"], task, tail))
    else:
        lines.append("Веток не предлагали.")
    lines.append("")
    decisions = all_decisions(detail)
    lines.append("## Решения (%d)" % len(decisions))
    lines.append("")
    if decisions:
        for item in decisions:
            lines.append("- [%s] %s" % (item["status"] or "предложено", item["text"]))
    else:
        lines.append("Решений не было.")
    lines.append("")
    steps = steps_of(detail)
    if steps:
        lines.append("## Шаги (%d)" % len(steps))
        lines.append("")
        for item in steps:
            lines.append("- [%s] %s" % ("готово" if item["done"] else "в работе", item["text"]))
        lines.append("")
    found = scope(detail, proposal)
    if found.get("out_of_scope"):
        lines.append("## Посторонние темы (проверка рамок)")
        lines.append("")
        for row in found["out_of_scope"]:
            lines.append("- %s: %s — %s" % (row["kind"], row["text"], row["reason"]))
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


# ------------------------------------------------------------------ сборка ---
def build(cfg, room, rid, detail, proposal=None) -> dict:
    """Собрать пакет: два файла + состояние. Повторный вызов перезаписывает файлы."""
    room = room if isinstance(room, dict) else {}
    detail = detail if isinstance(detail, dict) else {}
    proposal = proposal if isinstance(proposal, dict) else _proposal_of(cfg, room, rid)
    room_id = str(room.get("id") or "")
    approved = approved_md(detail, room, rid, proposal)
    journal = journal_md(detail, room, rid, proposal)
    paths = {"approved": _public_path(cfg, _write(approved_path(cfg, room_id, rid), approved)),
             "journal": _public_path(cfg, _write(journal_path(cfg, room_id, rid), journal))}
    approved_now = is_approved(detail, proposal)
    previous = read_state(cfg, room_id, rid)
    handovers = [item for item in previous.get("handovers") or [] if isinstance(item, dict)]
    state = "approved" if approved_now else "draft"
    if handovers and state == "approved":
        state = "handed_over"
    payload = {"state": state, "approved": approved_now, "built_at": _now(),
               "files": paths, "counts": counts(detail, proposal),
               "handovers": handovers,
               "hash": hashlib.sha1((approved + journal).encode("utf-8")).hexdigest()[:16],
               "warnings": _warnings(detail, proposal, approved_now)}
    _write(state_path(cfg, room_id, rid), json.dumps(payload, ensure_ascii=False, indent=1))
    return payload


def _warnings(detail, proposal, approved_now) -> list[str]:
    out: list[str] = []
    if not plan_of(detail).get("items"):
        out.append("Плана у задачи ещё нет — пакет собран из вопросов, решений и ветвей.")
    if not approved_now:
        out.append("План не согласован: в «Утверждённый пакет» пока нечего класть "
                   "(только согласованное).")
    return out


def view(cfg, room, rid, detail, proposal=None) -> dict:
    """``GET /api/requests/<rid>/package``: состояние, файлы, счётчики, рамки."""
    stored = read_state(cfg, str((room or {}).get("id") or ""), rid)
    proposal = proposal if isinstance(proposal, dict) else _proposal_of(cfg, room, rid)
    data = counts(detail, proposal)
    files = stored.get("files") if isinstance(stored.get("files"), dict) else {}
    payload = {"state": str(stored.get("state") or "none"),
               "approved": bool(stored.get("approved")),
               "built_at": stored.get("built_at"),
               "hash": stored.get("hash"),
               "files": {"approved": files.get("approved") or "",
                         "journal": files.get("journal") or ""},
               "counts": data, "handovers": stored.get("handovers") or [],
               "warnings": stored.get("warnings") or [],
               "sections": {"items": agreed_items(detail), "excluded": excluded_items(detail),
                            "answers": answered_questions(detail),
                            "branches": accepted_branches(detail, proposal),
                            "decisions": accepted_decisions(detail)},
               "scope": scope(detail, proposal)}
    payload["state_label"] = {"none": "пакет не собран", "draft": "черновик — план не согласован",
                              "approved": "утверждён", "handed_over": "передан"}.get(payload["state"], "")
    return payload


# ---------------------------------------------------------------- передача ---
def _handover_body(room, rid, detail, files, task_title) -> str:
    """Тело задачи в целевой комнате: ссылка на пакет + «работа не запущена»."""
    lines = ["Передача пакета задачи «%s» из комнаты «%s» (%s)."
             % (_text(task_title, 160), _text((room or {}).get("title") or "", 80), rid), "",
             "Это ПЕРЕДАЧА, а не запуск: работа здесь не начата. Решение о старте — "
             "за человеком комнаты.", "",
             "Утверждённый пакет: %s" % (files.get("approved") or "(не собран)"),
             "Журнал обсуждения: %s" % (files.get("journal") or "(не собран)"),
             "Пакет в интерфейсе: GET /api/requests/%s/package" % rid, "",
             "Берите из пакета только согласованное. Спорное и отвергнутое — в журнале."]
    summary = _text((detail or {}).get("summary") or "", 600)
    if summary:
        lines += ["", "Коротко из свода: " + summary]
    return "\n".join(lines) + "\n"


def _mark_handed_over(cfg, room, rid, room_to, doc, task_id) -> None:
    """Отметить план переданным (`task_plan.mark_handed_over`); сбой не ломает передачу.

    Плана нет или он не согласован — отметки не будет: «передан» ставится только
    тому плану, который человек утвердил (B1 его потом показывает в `plan.handed_over`).
    """
    try:
        try:
            from . import task_plan as plan_mod
        except ImportError:  # pragma: no cover
            import task_plan as plan_mod       # type: ignore
        plan_mod.mark_handed_over(cfg, room, rid, room_to=room_to, doc=doc, task_id=task_id)
    except Exception:  # noqa: BLE001 - карточка уже создана, отметка плана вторична
        return


#: Одна передача за раз: две параллельные иначе дают две записи handovers[] (P2).
_STATE_LOCK = threading.Lock()


def _handover_locked(cfg, room, rid, target_room, detail, proposal=None, create=None,
                     register=None) -> dict:
    """Передать пакет в другую комнату задачей-корнем (работу НЕ запускаем).

    Идемпотентность: одна передача на пару «задача → комната». Повтор возвращает
    уже созданную задачу, второй карточки не появляется.
    """
    target = target_room if isinstance(target_room, dict) else {}
    target_id = str(target.get("id") or "")
    room_id = str((room or {}).get("id") or "")
    if not target_id:
        raise ValueError("Не указана комната для передачи")
    if target_id == room_id:
        raise ValueError("Пакет уже в этой комнате — выберите другую")
    stored = read_state(cfg, room_id, rid)
    handovers = [item for item in stored.get("handovers") or [] if isinstance(item, dict)]
    same = next((item for item in handovers if str(item.get("room_id")) == target_id), None)
    if same and same.get("task_id"):
        return {"ok": True, "duplicate": True, "room_id": target_id,
                "task_id": same["task_id"], "at": same.get("at"),
                "message": "Пакет уже передан в эту комнату — второй задачи не создаём."}
    proposal = proposal if isinstance(proposal, dict) else _proposal_of(cfg, room, rid)
    if not is_approved(detail, proposal):
        raise PermissionError("Пакет не утверждён: сначала согласуйте план — передавать нечего")
    fresh = build(cfg, room, rid, detail, proposal)
    files = fresh.get("files") or {}
    slug = "r-pkg-%s-%s" % (str(rid)[-8:], target_id)
    title = "Пакет из «%s»: %s" % (_text((room or {}).get("title") or "", 60),
                                   _text((detail or {}).get("title") or rid, 120))
    body = _handover_body(room, rid, detail, files, (detail or {}).get("title") or rid)
    maker = create or (lambda cfg_, room_, slug_, title_, body_, idem_key:
                       _engine().create_handover_request(
                           cfg_, room_, slug_, title_, body_, idem_key=idem_key))
    try:
        res = maker(cfg, target, slug, title, body, "pkg:%s:%s" % (rid, target_id))
    except Exception as exc:  # noqa: BLE001 - причина нужна человеку, не стек
        raise RuntimeError("Не удалось создать задачу в комнате «%s»: %s"
                           % (_text(target.get("title") or target_id, 60),
                              getattr(exc, "message_ru", None) or str(exc)[:200])) from exc
    task_id = str((res or {}).get("root_id") or (res or {}).get("id") or "")
    if not task_id:
        raise RuntimeError("Движок не вернул id задачи в комнате «%s»"
                           % _text(target.get("title") or target_id, 60))
    record = {"root_id": task_id, "slug": slug, "title": title, "text": body,
              "created_at": _now(), "critic": False, "mode": "auto",
              "critic_mode": "rounds", "adopted": False, "extra_cards": [],
              "ingested": {}, "retargeted": False, "kind": "handover",
              "package_of": rid, "source_room": room_id, "no_start": True}
    adder = register or registry_mod.add_request
    warning = ""
    try:
        adder(cfg, target_id, record)
    except Exception as exc:  # noqa: BLE001 - карточка уже есть, реестр догонит
        warning = "Задача создана, но реестр комнаты не записался: %s" % str(exc)[:160]
    entry = {"room_id": target_id, "room_title": _text(target.get("title") or target_id, 80),
             "task_id": task_id, "at": _now(), "by": "app"}
    handovers.append(entry)
    _mark_handed_over(cfg, room, rid, target_id, files.get("approved") or "", task_id)
    fresh["handovers"] = handovers
    fresh["state"] = "handed_over"
    _write(state_path(cfg, room_id, rid), json.dumps(fresh, ensure_ascii=False, indent=1))
    return {"ok": True, "duplicate": False, "room_id": target_id, "task_id": task_id,
            "at": entry["at"], "files": files, "warning": warning,
            "message": "Пакет передан в комнату «%s»: задача %s. Работа там не запущена."
                       % (entry["room_title"], task_id)}


def handover(cfg, room, rid, target_room, detail, proposal=None, create=None,
             register=None) -> dict:
    """Передача пакета: чтение-проверка-запись ``handovers[]`` под одной блокировкой."""
    with _STATE_LOCK:
        return _handover_locked(cfg, room, rid, target_room, detail, proposal,
                                create=create, register=register)


__all__ = ["PACKAGES_DIR", "STATE_FILE", "APPROVED_FILE", "JOURNAL_FILE", "PACKAGE_STATES",
           "package_dir", "state_path", "approved_path", "journal_path", "read_state",
           "plan_of", "items_of", "branches_of", "accepted_branches", "agreed_items",
           "excluded_items", "answered_questions", "open_questions", "accepted_decisions",
           "all_decisions", "steps_of", "is_approved", "scope", "counts", "approved_md",
           "journal_md", "build", "view", "handover"]
