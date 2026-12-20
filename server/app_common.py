"""Общие константы и мелкие помощники HTTP-слоя «Комнаты команды».

Живут отдельно от ``app.py``, чтобы ими пользовались и миксины хендлеров
(``routes_read``/``routes_write``), и сам ``App`` — без циклических импортов.
"""
from __future__ import annotations

import base64
import re
import secrets
from datetime import datetime

try:  # пакетный и «плоский» импорт
    from .http_util import err
except ImportError:  # pragma: no cover
    from http_util import err  # type: ignore

APP_NAME = "team-room"
#: Предел текста запроса. Мягкая страховка: текст уходит в карточку через
#: `--body-file`, а не через командную строку Windows, поэтому 1 млн знаков
#: (≈2 МБ кириллицы) — это «диктовка целиком», а не реальный предел движка.
MAX_TEXT = 1_000_000
MAX_ATTACH = 30
#: Предел текста заметки: комментарий, ответ на вопрос, доработка.
MAX_NOTE = 200_000
ROOM_STATUSES = ("queued", "working", "reviewing", "synthesizing", "done", "needs_you", "failed")
BACKLOG_STATUSES = ("open", "asked", "done", "dismissed")
BACKLOG_KINDS = ("next_step", "future_question", "open_question", "decision")
PATCH_FIELDS = {"title", "icon", "orchestrator", "critic", "context_files", "project_dir",
                "mode_default", "critic_pass", "max_rounds",
                "launch_mode", "max_parallel_streams", "project_mode", "agent_notes",
                "agent_models",
                # W20-S1 §1.1: живой свод — переключатель, «тишина» и потолок частоты.
                "auto_svod", "auto_svod_quiet_s", "auto_svod_min_gap_s",
                # W20-W1 §1.6 «Ход работы»: подробность ленты и частота промежуточного итога.
                "worklog_mode", "digest_every_min",
                # W23 §2.3 «Контроль моделей»: строго (исправляем сами) | только предупреждать.
                "model_guard",
                # W29-Q9: модель для рутинного сведения (автосвод и «Уточнение»).
                "routine_model",
                # W17-R §1 (B-8): этапы проекта — свойство комнаты, правятся в её настройках.
                "phases",
                # W24 §3.2: дежурства комнаты — только привязка id заданий Hermes.
                "duties",
                # 1.17.0: шкала доверия руководителю (0…4).
                "decision_trust"}
ACTION_ALLOWED = ("dispatch", "comment", "answer", "unblock", "reassign", "rework", "retry",
                  "archive", "clone", "decompose", "critique", "revise",
                  # W14-D §2/§4: «Напомнить руководителю» и «Убрать» шаг
                  # W14-H §12: действия по шагу — согласен / прокомментировать / переместить
                  # W17-B §3: «Отправить руководителю накопленные ответы» (только по клику)
                  # W19-D2 §1 (B-20): действие над решением «предложено»
                  # W20-S1 §1.1: «Обновить сейчас» — версия свода по кнопке
                  # W20-D1 §1.2 (B-38): «Это не вопрос» — снятие вопроса/кандидата
                  # W22-AP1 §2.2: «разрешить один раз / всегда / запретить» блокировку
                  "answer_remind", "step_drop", "step_agree", "step_comment", "step_move",
                  "answers_resend", "decision", "svod_refresh", "question_dismiss",
                  "approval",
                  # W23-MG1 §2.8: действия над ОДНОЙ карточкой — остановить, продолжить,
                  # сменить модель (как кнопки остановки в самом Hermes).
                  # W27-E1 §1: «Не актуально» / «Вернуть» для вопроса, решения,
                  # разрешения и шага — цель в target{kind,id}.
                  # W28-B (дефект 6): недоговорные действия по разрешению приходят СВОИМИ
                  # именами (их шлёт карточка «нельзя штатно»), а не полем decision.
                  "card_stop", "card_resume", "card_model", "dismiss", "restore",
                  "hint_agent", "trust_profile",
                  # W29-P4: «Не актуально → в архив» и «Вернуть из архива» на странице
                  # запроса. `restore` уже занят пунктами (target{kind,id}), поэтому
                  # возврат всего запроса — своим именем, без второго значения.
                  # W29B-Q4: «Второе мнение» — карточка-проверка на ДРУГОЙ модели
                  # (server/second_opinion.py, тело {provider?, model}).
                  # W30-D1: «Принять» (полная заморозка + паспорт в память комнаты)
                  # и «Вернуть в работу» у принятой задачи — server/passports.py.
                  # W30-A §1: действия вопроса человеку — выбор варианта, свой ответ,
                  # «Ещё пояснить», «Отложить». Ведём в существующий механизм ответа
                  # (answer/need_explanation): второго источника ответов нет.
                  "unarchive", "second_opinion", "accept", "reopen_accepted",
                  "answer_option", "answer_custom", "explain_more", "postpone",
                  # W30-B §2: «Разбить на задачи» — карточка руководителю с просьбой
                  # предложить ветки подзадач (ничего не создаётся без его ответа).
                  "split_to_tasks",
                  # W31-A1: перемещение карточки по доске — «принять» в «Готово»,
                  # «вернуть на доработку» в «В работе», «отправить на проверку».
                  # Тело: {action:"move", to:"working"|"review"|"done", comment?, confirm?}
                  # W32-B1: «План задачи» — ответ по пункту, согласование, открыть
                  # заново, решение по ветке (server/task_plan.py). Тело — в docs/API.md,
                  # раздел «План задачи».
                  "move", "plan_item", "plan_approve", "plan_reopen", "branch_decide",
                  # W32-A2 (Д32): «Продолжить» для остановившегося руководителя —
                  # корень в triage/blocked после собственной блокировки; запуск —
                  # штатным механизмом движка (`engine_write.resume_card`).
                  "resume_leader",
                  # W32-B2 (Д40): «Утверждённый пакет» задачи и передача в другую
                  # комнату — `package_build` (два файла: пакет и журнал) и
                  # `package_handover {room_id}` (задача там создаётся, работа НЕ
                  # запускается — server/package_export.py).
                  # W33-R (K5): интерактивный отчёт задачи — построить из данных
                  # задачи (`report_build`) и превратить Markdown-файл в отчёт
                  # (`report_import {path}`); модели не вызываются.
                  # W35-B (Д85): отчёт по РЕЗУЛЬТАТУ — `report_build` строит по
                  # строке ТЗ/ключевому файлу/своду, `report_set_source {kind,path}`
                  # — «это не тот результат», `report_ask_answer {text}` — человек
                  # сам сказал, что считать результатом (server/result_source.py).
                  "package_build", "package_handover", "report_build", "report_import",
                  "report_set_source", "report_ask_answer",
                  # W33-S1 (Д66/Д67): ТЗ задачи — замечание к версии, согласование
                  # (то же, что plan_approve), открыть заново (server/task_spec.py).
                  # W33-C2 (Д68): обсуждение ВНУТРИ свода — «Отправить» = доработка
                  # (server/svod_feedback.py) и просьба собрать картину
                  # (server/routes_picture.py). Тело — в docs/status/w33-c2-api.md.
                  # W34-C1 (Д79): подпись владельца — меняется имя, внутренний id
                  # `mikhail` остаётся (server/delivery.py, routes_delivery.py).
                  # 1.16.0: «Вернуть» из закрытых надзором (служебные блокировки/вопросы).
                  "supervision_restore",
                  # 1.16.0: карточка руководителю «Разобрать остановку» (надзор).
                  "spec_comment", "spec_approve", "spec_reopen",
                  "svod_feedback", "picture_request", "set_owner_name",
                  # W34-G3 (P1-5): «Это не повтор, показать» — повтор, скрытый
                  # правилом темы, возвращается в список (отметка в реестре ответов).
                  # 1.15.2: «Вернуть» согласие/автоподтверждение из свёрнутой строки
                  # «Принято, передано руководителю» (target{kind,id}).
                  "question_unrepeat", "consent_undo",
                  # 1.15.3: «Повторить после исправления» — перезапуск карточки,
                  # остановившейся серией падений, только когда причина устранена.
                  # 1.17.0: «Изменить» у решения руководителя (авто) — вернуть владельцу
                  # со статусом «пересмотреть» (target{kind,id}).
                  # 1.18.0: «Итоговая сверка сейчас» (кнопка), «Пауза»/«Пуск» задачи
                  # (часть B) и ручное «Проверить потери» (надзор поднимает флаг сам).
                  "retry_after_fix", "leader_undo", "final_check_run",
                  "pause_root", "start_root")
ACTION_REQUIRED = {"answer": ("question_id",), "reassign": ("task_id", "profile"),
                   "retry_after_fix": ("task_id",),
                   "answer_remind": ("question_id",), "step_drop": ("step_id",),
                   "step_agree": ("step_id",), "step_comment": ("step_id",),
                   "step_move": ("step_id",), "decision": ("decision_id",),
                   "question_dismiss": ("question_id",),
                   # W34-G3 (P1-5): вернуть скрытый повтор в список.
                   "question_unrepeat": ("question_id",),
                   "answer_option": ("question_id", "option_id"),
                   "answer_custom": ("question_id",),
                   "explain_more": ("question_id",),
                   "postpone": ("question_id",),
                   # W32-B2: передача пакета — без комнаты её некуда класть.
                   "package_handover": ("room_id",),
                   "card_stop": ("task_id",), "card_resume": ("task_id",),
                   "hint_agent": ("approval_id",), "trust_profile": ("approval_id",),
                   "card_model": ("task_id", "model")}
ACTION_TEXT = {"comment", "answer", "rework", "revise", "step_comment"}
# D1: строгие формы значений, которые уходят в argv CLI (см. docs/critic/wave4-backend.md §2.1)
TASK_ID_RE = re.compile(r"^t_[0-9a-f]{8}$")
PROFILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.@+-]{0,63}$")
REPORT_KEY_RE = re.compile(r"^[A-Za-z0-9._-]{1,80}$")
AUTHOR_MAXIM = "mikhail"
UNASSIGN_VALUES = ("none", "unassign")
# D2: проход диспетчера
DISPATCH_MAX_DEFAULT = 3
DISPATCH_MAX_LIMIT = 5
DISPATCH_COOLDOWN_S = 30
_MD_PREFIX = re.compile(r"^\s{0,3}(?:#{1,6}\s*|[-*+]\s+|>\s*|\d+[.)]\s*)")


def has_nul(value) -> bool:
    """Есть ли NUL-байт в строке/ключе (вложенность — до 40 уровней)."""
    return _has_nul(value)


def _has_nul(value, depth: int = 0) -> bool:
    if depth > 40:
        return False
    if isinstance(value, str):
        return "\x00" in value
    if isinstance(value, dict):
        return any(_has_nul(key, depth + 1) or _has_nul(item, depth + 1)
                   for key, item in value.items())
    if isinstance(value, (list, tuple, set)):
        return any(_has_nul(item, depth + 1) for item in value)
    return False


def task_id_ok(value) -> bool:
    """`^t_[0-9a-f]{8}$` — единственная допустимая форма id карточки."""
    return isinstance(value, str) and bool(TASK_ID_RE.fullmatch(value))


def profile_ok(value) -> bool:
    """Имя профиля без ведущего дефиса и служебных символов."""
    return isinstance(value, str) and bool(PROFILE_RE.fullmatch(value))


# --- мелкие помощники ------------------------------------------------------
def make_slug(moment: datetime | None = None) -> str:
    """Слаг запроса: ``r-YYYYMMDD-HHMM-xxxx`` (xxxx — 4 hex)."""
    stamp = (moment or datetime.now()).strftime("%Y%m%d-%H%M")
    return "r-%s-%s" % (stamp, secrets.token_hex(2))


def ru_num(value: int) -> str:
    """Число с пробелами между разрядами: 1000000 → «1 000 000» (для текстов ошибок)."""
    value = int(value)
    sign = "-" if value < 0 else ""
    digits = str(abs(value))
    parts = []
    while digits:
        parts.append(digits[-3:])
        digits = digits[:-3]
    return sign + " ".join(reversed(parts))


def text_too_long(kind: str, length: int, limit: int) -> str:
    """Понятное русское сообщение о превышении предела текста (без техн. слов)."""
    return ("%s слишком длинный: %s знаков, а можно не больше %s. "
            "Сократите текст." % (kind, ru_num(length), ru_num(limit)))


def derive_title(text: str, limit: int = 80) -> str:
    """Заголовок из первой непустой строки текста, без markdown."""
    for line in (text or "").splitlines():
        clean = _MD_PREFIX.sub("", line).strip().strip("*_`").strip()
        clean = re.sub(r"\s+", " ", clean)
        if clean:
            return clean[:limit]
    return "Задача"


def preview(text: str, limit: int = 200) -> str:
    clean = re.sub(r"[#*_`>\[\]()!]", " ", text or "")
    return re.sub(r"\s+", " ", clean).strip()[:limit]


def encode_cursor(offset: int) -> str:
    return base64.urlsafe_b64encode(str(int(offset)).encode("ascii")).decode("ascii").rstrip("=")


def decode_cursor(raw: str) -> int:
    try:
        padded = raw + "=" * (-len(raw) % 4)
        return max(0, int(base64.urlsafe_b64decode(padded.encode("ascii")).decode("ascii")))
    except Exception:  # noqa: BLE001 - любой мусор = неверный курсор
        raise err(400, "Некорректный cursor", field="cursor") from None


def try_call(func, *attempts):
    """Вызвать func по первой подходящей форме вызова (TypeError → следующая)."""
    last: Exception | None = None
    for args, kwargs in attempts:
        try:
            return func(*args, **kwargs)
        except TypeError as exc:      # несовпадение сигнатуры — пробуем следующую форму
            last = exc
    raise last or TypeError("нет подходящей формы вызова")


def _backlog_counts(items) -> dict:
    counts = {"open": 0, "asked": 0, "done": 0, "dismissed": 0, "total": 0}
    for item in items or []:
        status = (item or {}).get("status")
        if status in counts:
            counts[status] += 1
        counts["total"] += 1
    return counts


def card_metadata(app, room: dict, rid: str, rec: dict | None = None):
    """Metadata карточки руководителя (W33 P0-1; дешёвое чтение — W34-F).

    Руководитель пишет ТЗ, картину и план в `kanban_complete(metadata=…)`;
    `engine_read.card_metadata` читает только ряды карточек и их metadata — без
    полной детали (комментарии, события, попытки). Полная деталь остаётся
    запасным путём: если дешёвое чтение недоступно, поведение прежнее.
    """
    rec = rec if isinstance(rec, dict) else {}
    board = room.get("board") if isinstance(room, dict) else None
    board = board or getattr(app, "board", None)
    try:
        meta = app.call("engine_read", "card_metadata",
                        ((app.cfg, board, rid, list(rec.get("extra_cards") or [])), {}))
        if isinstance(meta, dict):
            return meta
    except Exception:                             # noqa: BLE001 - запасной путь ниже
        pass
    try:
        detail = app._detail(room, rid, rec.get("extra_cards"), rec.get("critic"),
                             rec.get("answers"))
    except Exception:                             # noqa: BLE001 - metadata вторична
        return None
    meta = detail.get("metadata") if isinstance(detail, dict) else None
    return meta if isinstance(meta, dict) else None


__all__ = ["APP_NAME", "MAX_TEXT", "MAX_ATTACH", "MAX_NOTE", "ROOM_STATUSES", "BACKLOG_STATUSES",
           "BACKLOG_KINDS", "PATCH_FIELDS", "ACTION_ALLOWED", "ACTION_REQUIRED", "ACTION_TEXT",
           "TASK_ID_RE", "PROFILE_RE", "REPORT_KEY_RE", "AUTHOR_MAXIM", "UNASSIGN_VALUES",
           "DISPATCH_MAX_DEFAULT", "DISPATCH_MAX_LIMIT", "DISPATCH_COOLDOWN_S",
           "has_nul", "task_id_ok", "profile_ok",
           "make_slug", "derive_title", "preview", "encode_cursor", "decode_cursor",
           "try_call", "_backlog_counts", "card_metadata", "ru_num", "text_too_long", "err"]
