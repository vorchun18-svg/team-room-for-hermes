"""HTTP «Обсуждение внутри свода» (волна 33, пакет S3; Д68, Д42, Д56-сервер).

Что отдаёт
----------
* поле ``svod_feedback`` в ``GET /api/requests/{rid}`` (ставит ``_svod_feedback_view``
  из ``routes_read``) — чтобы страница не делала второй заход:
  ``{open, waiting, label, items: [{id, at, text, anchor, svod_version, status, answered_in}], …}``;
* ``GET /api/requests/{rid}/svod-feedback`` — то же отдельно (удобно моку и проверке).

Действия живут в общем месте — ``POST /api/requests/{rid}/actions``
(``server/routes_write.py::h_request_actions``): ``svod_feedback {text, attachments?,
anchor?, intent?}``. Домен — ``server/svod_feedback.py`` (одно сообщение руководителю,
склейка серии за 60 с, «ждёт руководителя», пробуждение остановленного руководителя).

Старое действие «Доработать/обновить свод» (``svod_refresh``) остаётся рабочим: оно
пишет то же сообщение (свою карточку доработки) и отвечает теми же словами.
"""
from __future__ import annotations

import re as _re
import time

try:  # пакетный и «плоский» импорт
    from . import svod_feedback as feedback_mod
    from .app_common import MAX_ATTACH, MAX_NOTE, err
except ImportError:  # pragma: no cover
    import svod_feedback as feedback_mod      # type: ignore
    from app_common import MAX_ATTACH, MAX_NOTE, err  # type: ignore

_ROUTE_RID = r"t_[A-Za-z0-9_]+"

ROUTES = [
    ("GET", r"/api/requests/(?P<rid>" + _ROUTE_RID + r")/svod-feedback", "h_svod_feedback_get"),
]

#: Имя действия в ``/actions``.
ACTION = "svod_feedback"


def _fail(exc) -> Exception:
    """Отказ домена → ошибка API с русским текстом и машинным кодом."""
    detail = dict(getattr(exc, "detail", {}) or {})
    return err(int(getattr(exc, "http", 400) or 400), str(getattr(exc, "message", exc)),
               str(getattr(exc, "code", "") or "bad_request"), **detail)


def _is_frozen(cfg, room, rid: str) -> bool:
    """Задача принята и заморожена — обсуждать свод нельзя, пока не вернут в работу."""
    try:
        from . import passports as mod        # type: ignore
    except ImportError:                        # pragma: no cover
        try:
            import passports as mod           # type: ignore
        except ImportError:
            return False
    try:
        return bool(mod.is_accepted(cfg, room, rid))
    except Exception:                          # noqa: BLE001 - проверка вспомогательная
        return False


class SvodFeedbackRoutes:
    """Методы ``App`` для обсуждения внутри свода."""

    # --- чтение -----------------------------------------------------------
    def h_svod_feedback_get(self, query, body, rid):
        room, rec = self._find_record(rid)
        try:
            store = feedback_mod.load(self.cfg, rid)
        except feedback_mod.FeedbackError as exc:
            raise _fail(exc) from exc
        return 200, {"svod_feedback": feedback_mod.view(store), "root_id": rid,
                     "at": int(time.time())}, {"Cache-Control": "no-store"}

    def _svod_feedback_view(self, room: dict, rid: str, detail: dict) -> None:
        """Поле ``svod_feedback`` в деталях задачи. Сбой страницу не роняет."""
        if not isinstance(detail, dict):
            return
        try:
            feedback_mod.attach(self.cfg, room, rid, detail)
        except Exception as exc:             # noqa: BLE001 - обсуждение вторично для страницы
            self.log.warning("обсуждение свода %s: %s" % (rid, exc))
            detail.setdefault("svod_feedback", {"open": False, "waiting": 0, "label": "",
                                                "items": [], "total": 0})

    # --- действие ---------------------------------------------------------
    def _svod_feedback_action(self, room: dict, rec: dict, rid: str, body: dict):
        """``svod_feedback`` — замечание человека к своду одним сообщением руководителю."""
        body = body if isinstance(body, dict) else {}
        text = body.get("text")
        if text is not None and not isinstance(text, str):
            raise err(400, "Поле text должно быть строкой", field="text")
        text = text or ""
        if "\x00" in text:
            raise err(400, "В тексте недопустимый символ", field="text")
        if len(text) > MAX_NOTE:
            raise err(400, "Замечание слишком длинное: %d знаков, а можно не больше %d. "
                           "Сократите текст." % (len(text), MAX_NOTE),
                      field="text", length=len(text), limit=MAX_NOTE)
        attachments = body.get("attachments")
        if attachments is not None and not isinstance(attachments, list):
            raise err(400, "attachments: список путей к файлам", field="attachments")
        if isinstance(attachments, list) and len(attachments) > MAX_ATTACH:
            raise err(400, "attachments: не больше %d путей" % MAX_ATTACH,
                      field="attachments", count=len(attachments))
        anchor = body.get("anchor")
        if anchor is not None and not isinstance(anchor, dict):
            raise err(400, "anchor: {kind, id, title}", field="anchor")
        intent = body.get("intent")
        if intent is not None and not isinstance(intent, str):
            raise err(400, "intent: строка", field="intent")
        intent = (intent or "feedback").strip().lower() or "feedback"
        if intent not in feedback_mod.INTENTS:
            raise err(400, "Неизвестное назначение замечания", field="intent",
                      allowed=list(feedback_mod.INTENTS))
        confirm_secret = body.get("confirm_secret") is True
        if _is_frozen(self.cfg, room, rid):
            # Правило «без тупиков»: у отказа есть рабочая кнопка.
            raise err(409, feedback_mod.FROZEN_TEXT, code="request_accepted", rid=rid,
                      actions=[dict(feedback_mod.FROZEN_ACTION)])
        try:
            res = feedback_mod.send_to_lead(
                rid, text, anchor, intent,
                attachments=attachments, cfg=self.cfg, room=room, record_=rec,
                confirm_secret=confirm_secret)
        except feedback_mod.FeedbackError as exc:
            raise _fail(exc) from exc
        payload = dict(res or {})
        payload["request"] = self._summary_or_local(
            room, rid, rec.get("text") or "", rec.get("title") or "",
            bool(rec.get("critic")), rec.get("mode") or "auto", rec.get("answers"))
        return 200, payload, {"Cache-Control": "no-store"}


def install_svod_feedback_routes(app_cls, routes: list) -> None:
    """Подключить «Обсуждение внутри свода» к ``App``: методы + строки маршрутов."""
    for name, value in vars(SvodFeedbackRoutes).items():
        if name.startswith("__") or not callable(value):
            continue
        setattr(app_cls, name, value)
    existing = {(method, pattern) for method, pattern, _handler in routes}
    for method, pattern, handler in ROUTES:
        if (method, pattern) in existing:
            continue
        routes.append((method, _re.compile(pattern), handler))
