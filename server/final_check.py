"""Автоматика итоговой сверки критика с ТЗ (волна 33, пакет S1; дефект 66).

Правила (K1, «навык автоматики»)
--------------------------------
* включена по умолчанию; комната может выключить ``final_check_auto: false``;
* старт — только на событиях ПОСЛЕ включения (grace): первый заход запоминает
  момент включения и никогда не реагирует на старую ленту;
* итоговая сверка создаётся только если в ТЗ есть пункты-критерии;
* не чаще одного раза за 30 минут на задачу;
* идемпотентный ключ = ``(rid, версия свода, версия ТЗ)`` — та же пара не
  запускает вторую карточку;
* свои карточки — не события: комментарий с меткой сверки не будит новую;
* создание карточки — через слой движка (``engine_write.create_child_card``);
  в тестах передаётся фейк;
* РЕЗУЛЬТАТ сверки ничего не создаёт: ни решений, ни вопросов, ни шагов —
  только блок ``final_check`` в ленте (его читает ``server/task_spec.py``).
"""
from __future__ import annotations

import hashlib
import json
import time

try:  # пакетный и «плоский» импорт
    from . import task_spec as spec_mod
except ImportError:  # pragma: no cover
    import task_spec as spec_mod            # type: ignore

#: Метка карточки и её комментария — по ней узнаём «свою» карточку.
MARK = "[Критик · итоговая сверка с ТЗ]"
TITLE = "Итоговая сверка с ТЗ"
CARD_KIND = "final_check"
#: Не чаще одного раза за 30 минут на задачу.
GAP_S = 1800
#: Пауза после сбоя движка, чтобы опрос страницы не долбил CLI.
ERROR_GAP_S = 600


def items_hash(spec) -> str:
    """Отпечаток пунктов ТЗ (id + текст), детерминированно."""
    items = (spec or {}).get("items") if isinstance(spec, dict) else []
    rows = []
    for item in items or []:
        if isinstance(item, dict):
            rows.append([str(item.get("id") or ""), str(item.get("text") or "")])
        else:
            rows.append(["", str(item or "")])
    raw = hashlib.sha1(json.dumps(rows, ensure_ascii=False, sort_keys=True).encode("utf-8"))
    return raw.hexdigest()[:12]


def _now() -> int:
    return int(time.time())


def _board(room) -> str:
    return str((room or {}).get("board") or "team")


def _thread(cfg, room, rid: str, thread=None) -> list:
    if isinstance(thread, list):
        return thread
    try:
        from . import thread as mod          # type: ignore
    except ImportError:                      # pragma: no cover
        import thread as mod                 # type: ignore
    try:
        return mod.get_thread(cfg, rid, room=room, board=_board(room)) or []
    except Exception:                        # noqa: BLE001 - лента вторична
        return []


def _svod_version(detail) -> int:
    """Версия показанного свода — тот же источник, что у живого свода."""
    if not isinstance(detail, dict):
        return 0
    try:
        from . import svod_live as live      # type: ignore
    except ImportError:                      # pragma: no cover
        try:
            import svod_live as live         # type: ignore
        except ImportError:
            live = None
    if live is not None:
        try:
            _at, version = live.version_of(detail)
            return int(version or 0)
        except Exception:                    # noqa: BLE001 - версия вторична
            pass
    svod = detail.get("svod") if isinstance(detail.get("svod"), dict) else {}
    try:
        return int(svod.get("version") or 0)
    except (TypeError, ValueError):
        return 0


def _last_event_at(cfg, room, rid: str, thread=None) -> int:
    """Время последнего события ленты, кроме собственных карточек сверки."""
    last = 0
    for item in _thread(cfg, room, rid, thread):
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "")
        if MARK in text or "final_check" in text:
            continue                          # своя карточка/её результат — не событие
        try:
            last = max(last, int(item.get("at") or 0))
        except (TypeError, ValueError):
            continue
    return last


def build_body(spec: dict) -> str:
    """Тело карточки критику: сверка ПО КАЖДОМУ пункту ТЗ, формат `final_check`."""
    lines = [MARK,
             "Сверь собранный свод и итоговые файлы с ТЗ по каждому пункту.",
             "ТЗ: «%s», версия %d." % (spec.get("title") or "задача",
                                       int(spec.get("version") or 1)),
             "Пункты-критерии готовности:"]
    for index, item in enumerate(spec.get("items") or [], start=1):
        lines.append("%d. [%s] %s" % (index, item.get("id"), item.get("text")))
    lines += ["",
              "Ответь ОДНИМ комментарием к корневой карточке: маркер и блок JSON",
              "{\"final_check\": {\"items\": [{\"id\": \"<id пункта>\",",
              "  \"verdict\": \"ok|no|partial\", \"where\": \"файл или раздел\",",
              "  \"note\": \"что не так, если не ok\"}]}}",
              "Вердикты: ok — сделано и лежит там, где сказано; partial — сделано",
              "частично; no — не сделано. Ничего не придумывай: чего нет, назови.",
              "Ты НЕ создаёшь решений, вопросов и шагов — только сверку.",
              "Расхождения и пропуски назови вслух: «ничего молча»."]
    return "\n".join(lines)


def _default_engine(cfg, room, rid: str, body: str, key: str) -> str:
    """Создать карточку критика через слой движка (в тестах подменяется)."""
    critic = str((room or {}).get("critic") or "").strip()
    if not critic:
        raise RuntimeError("у комнаты не выбран критик")
    try:
        from . import engine_write as engine  # type: ignore
    except ImportError:                      # pragma: no cover
        import engine_write as engine        # type: ignore
    return engine.create_child_card(cfg, room, _board(room), rid, critic, TITLE, body,
                                    CARD_KIND, idem_key=key, routine=True)


def tick(cfg, room, rid: str, detail=None, thread=None, engine=None,
         now: int | None = None, force: bool = False) -> dict:
    """Один шаг автоматики. Возвращает {scheduled, reason, key?, card_id?}.

    1.18.0 (часть A3): ключ ``(rid, spec_version, hash(items))``; запуск только
    по смене ТЗ или кнопке (``force=True``), не по комментарию и не из GET.
    """
    now = int(now or _now())
    rid = str(rid or "")
    if not rid:
        return {"scheduled": False, "reason": "no_task"}
    if isinstance(room, dict) and room.get("final_check_auto") is False and not force:
        return {"scheduled": False, "reason": "disabled"}
    # W38 K6: политика «замри» — не в «На проверке»/«Готово»/«Архиве».
    policy_mod = None
    try:
        from . import autorun_policy as _policy
        allowed, why = _policy.may_autorun(cfg, room, rid, "final_check",
                                           detail=detail if isinstance(detail, dict) else {"id": rid},
                                           now=now)
        policy_mod = _policy
    except Exception:  # noqa: BLE001 - политика не должна ронять сверку
        allowed, why = True, "ok"
    if not allowed and str(why).startswith("frozen_"):
        # K1 «замри»: в «На проверке»/«Готово»/«Архиве» сверка не создаётся.
        return {"scheduled": False, "reason": "policy_" + str(why), "policy": str(why)}
    store = spec_mod.load(cfg, rid)
    if not store or not store.get("items"):
        return {"scheduled": False, "reason": "no_items"}   # пунктов ТЗ нет — не сверяем
    auto = store.get("final_check_auto")
    if not isinstance(auto, dict):
        auto = {}
    try:
        spec_version = int(store.get("version") or 1)
    except (TypeError, ValueError):
        spec_version = 1
    key = "%s|%d|%s" % (rid, spec_version, items_hash(store))
    enabled_at = int(auto.get("enabled_at") or 0)
    if not enabled_at and not force:
        # Льготный старт: запоминаем момент включения и текущий ключ, чтобы старые
        # замечания/комментарии не поднимали сверку. Дальше — только смена ТЗ.
        auto["enabled_at"] = now
        auto["last_key"] = key
        store["final_check_auto"] = auto
        spec_mod.save(cfg, store)
        return {"scheduled": False, "reason": "grace"}      # включились только что
    last_key = str(auto.get("last_key") or "")
    if last_key == key and not force:
        return {"scheduled": False, "reason": "duplicate", "key": key}
    # Миграция старого ключа `rid|svod_ver|spec_ver`: не запускаем сверку заново
    # на всех старых задачах, а один раз записываем новый ключ.
    old_format = last_key and len(last_key.split("|")) == 3 and last_key.split("|")[1].isdigit() \
        and last_key.split("|")[2].isdigit() and last_key.split("|")[0] == rid
    if old_format and not force and not auto.get("last_at"):
        auto["last_key"] = key
        store["final_check_auto"] = auto
        spec_mod.save(cfg, store)
        return {"scheduled": False, "reason": "duplicate", "key": key, "migrated": True}
    last_at = int(auto.get("last_at") or 0)
    if last_at and now - last_at < GAP_S and not force:
        return {"scheduled": False, "reason": "rate_limited", "key": key}
    failed_at = int(auto.get("last_error_at") or 0)
    if failed_at and now - failed_at < ERROR_GAP_S and not force:
        return {"scheduled": False, "reason": "engine_failed_recently", "key": key}
    full = spec_mod.view(cfg, room, rid, thread)
    body = build_body(full)
    # 1.18.0 (A5): тандем — жёсткие проверки (файлы/тесты/ТЗ) до нейронки, в теле.
    try:
        try:
            from . import hard_checks as _checks
        except ImportError:  # pragma: no cover
            import hard_checks as _checks  # type: ignore
        checks_text = _checks.format_block(_checks.collect(detail if isinstance(detail, dict) else {}, room))
        if checks_text:
            body += "\n\n" + checks_text
    except Exception:  # noqa: BLE001 - блок фактов вторичен
        pass
    creator = engine or _default_engine
    try:
        card_id = str(creator(cfg, room, rid, body, key) or "")
    except Exception as exc:                 # noqa: BLE001 - страница важнее автоматики
        auto["last_error_at"] = now
        auto["last_error"] = str(exc)[:300]
        store["final_check_auto"] = auto
        spec_mod.save(cfg, store)
        return {"scheduled": False, "reason": "engine_error", "key": key,
                "error": str(exc)[:300]}
    auto.update({"last_key": key, "last_at": now, "spec_version": spec_version,
                 "items_hash": items_hash(store)})
    auto.pop("last_error", None)
    auto.pop("last_error_at", None)
    store["final_check_auto"] = auto
    store["final_check_queue"] = {"at": now, "key": key, "card_id": card_id}
    spec_mod.save(cfg, store)
    if policy_mod is not None:
        try:
            policy_mod.record(cfg, room, rid, "final_check",
                              detail=detail if isinstance(detail, dict) else {"id": rid}, now=now)
        except Exception:  # noqa: BLE001
            pass
    return {"scheduled": True, "reason": "queued", "key": key, "card_id": card_id}


def idem_key(rid: str, svod_version: int, spec_version: int) -> str:
    """Идемпотентный ключ сверки (для тестов и диагностики)."""
    return "%s|%s|%s" % (str(rid), int(svod_version or 0), int(spec_version or 0))


def key_hash(key: str) -> str:
    return hashlib.sha1(str(key).encode("utf-8")).hexdigest()[:12]


__all__ = ["MARK", "TITLE", "CARD_KIND", "GAP_S", "ERROR_GAP_S", "tick", "build_body",
           "idem_key", "key_hash"]
