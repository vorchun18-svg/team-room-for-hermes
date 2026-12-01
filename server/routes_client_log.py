"""Журнал открытий страницы (дефект 55): ``POST /api/client/log``.

Зачем: разбирая «окно само перезагрузилось» (дефект 51), надо видеть, когда
страница открывалась, по какому адресу и почему — руками этого не восстановить.
Пишем одну короткую строку в ``data/logs/app.log``: адрес, причина, источник.

Границы:
* только запись строки — никаких данных комнат, текстов и ключей;
* длина каждого поля ограничена, управляющие символы вырезаны (журнал не ломается);
* неизвестная причина не ошибка — пишем ``unknown``: интерфейс не имеет права
  падать из-за журнала.
"""
from __future__ import annotations

import re
import threading
import time

try:  # пакетный и «плоский» импорт
    from .app_common import err
except ImportError:  # pragma: no cover
    from app_common import err  # type: ignore

ROUTES = [
    ("POST", r"/api/client/log", "h_client_log"),
]

#: Причины открытия страницы, которые интерфейс может сообщить.
REASONS = ("first-open", "reload", "navigate", "back-forward", "host-recreate", "unknown")
#: События: открытие и уход со страницы (для «ничего не теряется»).
EVENTS = ("page_open", "page_hide", "page_unload")

#: Откуда страница узнала про открытие: только эти слова попадают в журнал.
SOURCES = ("plugin", "browser", "page", "host-recreate", "first-open", "desktop", "unknown")
#: Лимит строк журнала на источник в минуту (P1-9): защита от заливки app.log.
LOG_LIMIT_PER_MIN = 60
_hits: dict[str, list[float]] = {}
_hits_lock = threading.Lock()

HASH_MAX = 300
TEXT_MAX = 40
_HASH_RE = re.compile(r"^#?/?[^\s<>\"'\\]{0,%d}$" % HASH_MAX)
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")


def _clean_text(value, limit: int = TEXT_MAX) -> str:
    """Строка без управляющих символов, обрезанная по длине."""
    text = _CTRL_RE.sub(" ", str(value if value is not None else "")).strip()
    return text[:limit]


def _clean_hash(value) -> str:
    """Адрес для журнала: без query (`?…`) и хвоста после второго `#` (P1-9)."""
    text = _clean_text(value, HASH_MAX + 1)
    if not text:
        return ""
    cut = len(text)
    query_at = text.find("?")
    if query_at >= 0:
        cut = query_at
    fragment_at = text.find("#", 1)
    if 0 <= fragment_at < cut:
        cut = fragment_at
    text = text[:cut].rstrip()
    if not text:
        return "#неизвестно"
    if not _HASH_RE.match(text):
        return "#неизвестно"
    return text[:HASH_MAX]


def _peer(self) -> str:
    """Кто отправил строку: адрес соединения (ставит транспорт в ``app.peer``)."""
    peer = getattr(self, "peer", None)
    return str(getattr(peer, "ip", "") or "") or "local"


def _allowed(key: str, now: float | None = None, limit: int | None = None) -> bool:
    """Простой лимит строк в минуту на источник; лишние строки не пишутся."""
    now = time.time() if now is None else float(now)
    limit = LOG_LIMIT_PER_MIN if limit is None else int(limit)
    with _hits_lock:
        window = [at for at in _hits.get(key, []) if now - at < 60.0]
        if len(window) >= limit:
            _hits[key] = window
            return False
        window.append(now)
        _hits[key] = window
        if len(_hits) > 256:                 # не копим забытые источники
            for old in [k for k, v in _hits.items() if not v or now - max(v) > 120.0]:
                _hits.pop(old, None)
        return True


def _known(value, allowed, default: str) -> str:
    text = _clean_text(value, TEXT_MAX).lower()
    return text if text in allowed else default


class ClientLogRoutes:
    """Обработчик ``POST /api/client/log`` (``self`` — экземпляр ``server.app.App``)."""

    def h_client_log(self, query, body):
        """Записать «страница открыта: адрес, причина» одной строкой в app.log."""
        payload = body if isinstance(body, dict) else {}
        if not payload:
            raise err(400, "Тело должно быть JSON-объектом", field="body")
        event = _known(payload.get("event"), EVENTS, "page_open")
        reason = _known(payload.get("reason"), REASONS, "unknown")
        source = _known(payload.get("from"), SOURCES, "unknown")
        target = _clean_hash(payload.get("hash") or payload.get("address"))
        if not _allowed("%s|%s" % (_peer(self), source)):
            return 200, {"ok": True, "written": False, "limited": True}, {"Cache-Control": "no-store"}
        # Секреты в журнал не попадают: тело — только адрес и причина.
        message = "страница открыта: адрес=%s причина=%s источник=%s" % (
            target or "дом", reason, source)
        if event == "page_hide":
            message = "страница скрыта: адрес=%s причина=%s" % (target or "дом", reason)
        elif event == "page_unload":
            message = "страница закрывается: адрес=%s причина=%s" % (target or "дом", reason)
        try:
            self.log.info(message)
        except Exception:  # noqa: BLE001 - журнал не имеет права ломать страницу
            pass
        return 200, {"ok": True, "written": True}, {"Cache-Control": "no-store"}


def install_client_log_routes(app_cls, routes: list) -> None:
    """Подключить журнал открытий к ``App``: методы миксина + строку в ``ROUTES``."""
    for name, value in vars(ClientLogRoutes).items():
        if name.startswith("__") or not callable(value):
            continue
        if not hasattr(app_cls, name):
            setattr(app_cls, name, value)
    existing = {(method, pattern.pattern) for method, pattern, _handler in routes}
    for method, pattern, handler in ROUTES:
        if (method, pattern) in existing:
            continue
        routes.append((method, re.compile(pattern), handler))
