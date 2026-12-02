# -*- coding: utf-8 -*-
"""Суточный аудит расхода (волна 34, пакет A2, Д83 е).

Один проход — один отчёт. Что ищет (только чтение, ничего не останавливает):

* **вызовы без карточки** — сессии ``state.db`` за окно, которые ни одна карточка
  комнаты не «забрала» (не нашлось события доски с этой сессией). Это может быть
  разговор человека с руководителем, а может — запуск мимо карточки; честно
  показываем цифры и не называем это ошибкой без суммы;
* **повторы одной карточки** — у карточки больше одного запуска с расходом: сколько
  токенов и денег ушло на повторные запуски (сверх первого);
* **модель ≠ ожидаемой** — через нормализацию пакета A1: ``wrong`` (реально другая
  модель) и ``label_only`` (та же модель, разное написание — в находки НЕ входит);
* **карточка дороже порога** — порог из настройки комнаты (``card_usd``), а если
  лимит не задан — из ``AUDIT_CARD_USD``.

Куда пишет:

* ``<данные>/state/audits/spend-ГГГГ-ММ-ДД.json`` и ``.md`` — полный отчёт;
* ``<данные>/state/audits/latest.json`` — короткая сводка для «Проверок системы»;
* зеркало: ``<Vault>/Projects/Rooms/<комната>/Аудит расхода.md`` — если зеркало
  включено (в песочнице — только явный ``TEAMROOM_VAULT_DIR``).

Запускается из сторожа (``server/watcher.py``) раз в сутки; в тестах — прямым вызовом
``run(cfg, now=…)``. Никаких агентов и моделей не вызывает.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

try:                                        # пакетный и «плоский» импорт
    from . import statefiles as sf
except ImportError:                         # pragma: no cover
    import statefiles as sf                 # type: ignore

#: окно аудита — сутки
WINDOW_H = 24
#: порог «карточка дороже» по умолчанию, если лимит комнаты не задан (доллары)
AUDIT_CARD_USD = 1.0
#: маркер дня последнего запуска (файл рядом с отчётами)
LAST_NAME = ".last"
#: виды находок и их подписи
KINDS = ("no_card", "repeat", "wrong_model", "over_threshold")
KIND_LABELS = {
    "no_card": "Вызовы без карточки",
    "repeat": "Повторные запуски одной карточки",
    "wrong_model": "Модель не та, что ожидалась",
    "over_threshold": "Карточка дороже порога",
}
#: что делать человеку по каждому виду находки
KIND_HINTS = {
    "no_card": "Проверьте, чьи это запуски: разговор с руководителем — норма, запуск мимо карточки — нет.",
    "repeat": "Посмотрите карточку: повторный запуск после падения стоит денег; помогает точное ТЗ.",
    "wrong_model": "Откройте карточку: модель назначается комнатой; расхождение в написании — не потеря.",
    "over_threshold": "Решите, нужна ли такая цена: можно сузить задачу или сменить модель в комнате.",
}


def _num(value) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def money(value) -> str:
    n = _num(value)
    if n and n < 0.01:
        return "$%.3f" % n
    return "$%.2f" % n


def _one_line(text) -> str:
    return " ".join(str(text or "").split())


def _module(name: str):
    try:
        return __import__(name, globals(), locals(), ["*"], 1)
    except ImportError:
        return __import__(name, globals(), locals(), ["*"], 0)


# ------------------------------------------------------------------ пути

def audits_dir(cfg) -> Path:
    return Path(cfg.state_dir) / "audits"


def report_paths(cfg, now=None) -> tuple:
    """``(json, md)`` файлы отчёта за день (день — локальный, как у сторожа)."""
    stamp = time.localtime(int(now or time.time()))
    name = time.strftime("spend-%Y-%m-%d", stamp)
    return audits_dir(cfg) / (name + ".json"), audits_dir(cfg) / (name + ".md")


def latest_path(cfg) -> Path:
    return audits_dir(cfg) / "latest.json"


def mirror_path(cfg, room_id) -> Path | None:
    """Зеркало в Vault: ``Projects/Rooms/<комната>/Аудит расхода.md`` (или ``None``)."""
    if not bool(getattr(cfg, "vault_enabled", False)):
        return None
    try:
        config = _module("config")
        return Path(config.room_vault_dir(cfg, room_id)) / "Аудит расхода.md"
    except Exception:                        # noqa: BLE001 - зеркало вторично
        return None


# ------------------------------------------------------------------ находки

def _finding(kind: str, *, room: str = "", title: str, text: str, severity: str = "warn",
             card_id: str = "", root_id: str = "", cost_usd: float = 0.0,
             tokens: int = 0, calls: int = 0, facts=None) -> dict:
    return {"kind": kind, "kind_label": KIND_LABELS.get(kind, kind), "room": room,
            "title": _one_line(title)[:160], "text": _one_line(text)[:400],
            "severity": severity if severity in ("info", "warn", "fail") else "warn",
            "card_id": card_id, "root_id": root_id, "cost_usd": round(_num(cost_usd), 6),
            "tokens": _int(tokens), "calls": _int(calls),
            "facts": [str(f) for f in (facts or [])][:6]}


def no_card_findings(cfg, *, now=None, window_h: int = WINDOW_H) -> tuple:
    """Сессии за окно, не привязанные ни к одной карточке: ``(находки, цифры)``."""
    stamp = int(now or time.time())
    since = stamp - int(window_h) * 3600
    stats = {"calls": 0, "tokens": 0, "cost_usd": 0.0, "sessions": 0, "errors": 0}
    try:
        limits = _module("limits")
        index, _by_task, _warn = limits.card_index(cfg)
        paths = limits.state_db_paths(getattr(cfg, "hermes_home", None))
    except Exception:                        # noqa: BLE001 - без индекса аудит не делаем
        return [], stats
    known = {str(sid).lstrip("!") for sid in index}
    rows = []
    for _label, path in paths:
        con = None
        for _attempt in range(3):            # Windows: файл может быть занят на миг
            try:
                con = limits._ro(path)       # noqa: SLF001 - одна общая «только чтение»
                break
            except Exception:                # noqa: BLE001 - база занята
                time.sleep(0.05)
        if con is None:
            stats["errors"] += 1
            continue
        try:
            cols = {str(r[1]) for r in con.execute("PRAGMA table_info(sessions)").fetchall()}
            wanted = [c for c in ("id", "billing_provider", "model", "api_call_count",
                                  "input_tokens", "output_tokens", "cache_read_tokens",
                                  "cache_write_tokens", "estimated_cost_usd") if c in cols]
            if "id" not in wanted:
                continue
            found = con.execute(
                "SELECT %s FROM sessions WHERE started_at >= ? AND api_call_count > 0"
                % ", ".join(wanted), (since,)).fetchall()
        except Exception:                    # noqa: BLE001 - старая схема
            found = []
            stats["errors"] += 1
        finally:
            try:
                con.close()
            except Exception:                # noqa: BLE001
                pass
        for row in found:
            rows.append(dict(zip(wanted, tuple(row))))
    lost = []
    for data in rows:
        sid = str(data.get("id") or "")
        if not sid or sid in known:
            continue
        calls = _int(data.get("api_call_count"))
        tokens = sum(_int(data.get(k)) for k in ("input_tokens", "output_tokens",
                                                 "cache_read_tokens", "cache_write_tokens"))
        cost = _num(data.get("estimated_cost_usd"))
        stats["calls"] += calls
        stats["tokens"] += tokens
        stats["cost_usd"] += cost
        stats["sessions"] += 1
        lost.append({"session_id": sid, "calls": calls, "tokens": tokens, "cost_usd": cost,
                     "model": str(data.get("model") or ""),
                     "provider": str(data.get("billing_provider") or "")})
    stats["cost_usd"] = round(stats["cost_usd"], 6)
    findings = []
    if lost:
        lost.sort(key=lambda r: (-r["cost_usd"], -r["tokens"]))
        severity = "warn" if stats["cost_usd"] >= 0.5 else "info"
        findings.append(_finding(
            "no_card", title="Вызовы без карточки",
            text="За %d ч %d %s вне карточек: %d вызовов, %s, %d токенов"
                 % (window_h, stats["sessions"],
                    "сессия" if stats["sessions"] == 1 else "сессий",
                    stats["calls"], money(stats["cost_usd"]), stats["tokens"]),
            severity=severity, cost_usd=stats["cost_usd"], tokens=stats["tokens"],
            calls=stats["calls"],
            facts=["%s · %s · %s" % (r["session_id"][:18], r["model"] or "модель неизвестна",
                                     money(r["cost_usd"])) for r in lost[:5]]))
    return findings, stats


def repeat_findings(spend: dict, room_id: str = "") -> list:
    """Карточки с несколькими запусками: сколько ушло на повторы."""
    out = []
    for card in (spend or {}).get("cards") or []:
        detail = [r for r in (card.get("runs_detail") or []) if _int(r.get("calls")) > 0]
        if len(detail) < 2:
            continue
        detail.sort(key=lambda r: (_int(r.get("at")), str(r.get("session_id") or "")))
        first = _num(detail[0].get("cost_usd"))
        extra_cost = _num(card.get("cost_usd")) - first
        extra_tokens = _int(card.get("tokens")) - _int(detail[0].get("tokens"))
        if extra_cost <= 0 and extra_tokens <= 0:
            continue
        out.append(_finding(
            "repeat", room=str(card.get("room") or room_id),
            title="Повторные запуски: %s" % (card.get("title") or card.get("card_id")),
            text="Карточка %s запускалась %d раза: сверх первого запуска %s и %d токенов"
                 % (card.get("card_id"), len(detail), money(max(0.0, extra_cost)),
                    max(0, extra_tokens)),
            severity="warn" if extra_cost >= 0.2 else "info",
            card_id=str(card.get("card_id") or ""), root_id=str(card.get("root_id") or ""),
            cost_usd=max(0.0, extra_cost), tokens=max(0, extra_tokens),
            calls=_int(card.get("calls")),
            facts=["запусков: %d · всего %s" % (len(detail), money(card.get("cost_usd")))]))
    return out


def wrong_model_findings(cfg, room: dict) -> list:
    """Модель ≠ ожидаемой — с вердиктом A1: ``wrong`` в находки, ``label_only`` нет."""
    out = []
    try:
        guard = _module("model_guard")
        cost_guard = _module("cost_guard")
        data = guard.wrong_model_spend(cfg, room) or {}
    except Exception:                        # noqa: BLE001 - доска/профили недоступны
        return out
    for card in data.get("cards") or []:
        expected = card.get("expected") or {}
        actual = {"model": card.get("model"), "provider": card.get("provider")}
        verdict = "label_only" if cost_guard.same_name(expected, actual) else "wrong"
        if verdict != "wrong":
            continue                       # расхождение только в написании — не потеря
        out.append(_finding(
            "wrong_model", room=str((room or {}).get("id") or ""),
            title="Модель не та: %s" % (card.get("card_id") or ""),
            text="Карточка %s (%s) шла на %s вместо %s: %d вызовов, %s"
                 % (card.get("card_id"), card.get("profile") or "—",
                    "%s/%s" % (actual.get("provider") or "—", actual.get("model") or "—"),
                    "%s/%s" % (expected.get("provider") or "—", expected.get("model") or "—"),
                    _int(card.get("calls")), money(card.get("cost_usd"))),
            severity="warn", card_id=str(card.get("card_id") or ""),
            cost_usd=_num(card.get("cost_usd")),
            tokens=_int(card.get("input_tokens")) + _int(card.get("output_tokens")),
            calls=_int(card.get("calls")),
            facts=["вердикт: %s" % verdict]))
    return out


def over_threshold_findings(spend: dict, threshold: float, room_id: str = "") -> list:
    out = []
    for card in (spend or {}).get("cards") or []:
        cost = _num(card.get("cost_usd"))
        if threshold <= 0 or cost <= threshold:
            continue
        out.append(_finding(
            "over_threshold", room=str(card.get("room") or room_id),
            title="Дорогая карточка: %s" % (card.get("title") or card.get("card_id")),
            text="Карточка %s стоила %s при пороге %s (%d вызовов, %d токенов)"
                 % (card.get("card_id"), money(cost), money(threshold),
                    _int(card.get("calls")), _int(card.get("tokens"))),
            severity="warn", card_id=str(card.get("card_id") or ""),
            root_id=str(card.get("root_id") or ""), cost_usd=cost,
            tokens=_int(card.get("tokens")), calls=_int(card.get("calls")),
            facts=["порог %s · модель %s" % (money(threshold), card.get("model") or "—")]))
    return out


# ------------------------------------------------------------------ сборка

def _rooms(cfg) -> list:
    try:
        return [r for r in (_module("rooms").list_rooms(cfg) or [])
                if isinstance(r, dict) and r.get("id")]
    except Exception:                        # noqa: BLE001 - реестр может быть занят
        return []


def run(cfg, rooms=None, *, now=None, write: bool = True) -> dict:
    """Собрать отчёт аудита (и записать файлы, если ``write``). Ничего не меняет в данных."""
    stamp = int(now or time.time())
    rooms = _rooms(cfg) if rooms is None else rooms
    cost_guard = _module("cost_guard")
    report = {"ok": True, "at": stamp, "window_h": WINDOW_H, "source": "state.db",
              "rooms": [], "totals": {"findings": 0, "by_kind": {}, "cost_usd": 0.0,
                                      "cards": 0},
              "warnings": [], "files": {}, "mirrors": []}
    no_card, no_card_stats = no_card_findings(cfg, now=stamp)
    report["totals"]["findings"] += len(no_card)
    for finding in no_card:
        report["totals"]["by_kind"][finding["kind"]] = \
            report["totals"]["by_kind"].get(finding["kind"], 0) + 1
    report["no_card"] = no_card_stats
    if no_card_stats.get("errors"):
        report["warnings"].append("часть журналов запусков не прочиталась — цифры "
                                  "«без карточки» могут быть неполными")
    for room in rooms:
        if not isinstance(room, dict) or not room.get("id") or room.get("archived"):
            continue
        room_id = str(room.get("id") or "")
        try:
            settings = cost_guard.load_settings(cfg, room_id)
            spend = cost_guard.cards_spend(cfg, room, now=stamp)
            growth = cost_guard.growth_findings(spend)
        except Exception as exc:             # noqa: BLE001 - комната отчёт не валит
            report["warnings"].append("комната %s: %s" % (room_id, _one_line(exc)[:160]))
            continue
        threshold = _num(settings.get("card_usd")) or AUDIT_CARD_USD
        findings = []
        findings += repeat_findings(spend, room_id)
        findings += wrong_model_findings(cfg, room)
        findings += over_threshold_findings(spend, threshold, room_id)
        counts = {}
        for finding in findings:
            counts[finding["kind"]] = counts.get(finding["kind"], 0) + 1
            report["totals"]["by_kind"][finding["kind"]] = \
                report["totals"]["by_kind"].get(finding["kind"], 0) + 1
        report["totals"]["findings"] += len(findings)
        report["totals"]["cards"] = report["totals"].get("cards", 0) + _int(spend.get("checked"))
        report["totals"]["cost_usd"] = round(
            _num(report["totals"].get("cost_usd")) + _num(spend.get("total_usd")), 6)
        report["rooms"].append({
            "room": room_id, "title": str(room.get("title") or room_id),
            "checked": _int(spend.get("checked")), "total_usd": _num(spend.get("total_usd")),
            "cards": spend.get("cards") or [], "growth": growth,
            "threshold_usd": threshold, "findings": findings, "counts": counts,
            "mode": str(settings.get("mode") or "off"),
            "warnings": spend.get("warnings") or []})
    report["ok"] = True
    if write:
        report["files"] = write_report(cfg, report, now=stamp)
    return report


# ------------------------------------------------------------------ файлы

def _md_text(report: dict) -> str:
    stamp = time.localtime(_int(report.get("at")))
    lines = ["# Аудит расхода", "",
             "Проверка за %d ч, отчёт от %s." % (_int(report.get("window_h")),
                                                 time.strftime("%d.%m.%Y %H:%M", stamp)),
             "Проверка только читает данные и ничего не останавливает.", ""]
    totals = report.get("totals") or {}
    lines.append("**Всего находок: %d.**" % _int(totals.get("findings")))
    by_kind = totals.get("by_kind") or {}
    if by_kind:
        parts = ["%s — %d" % (KIND_LABELS.get(kind, kind), _int(count))
                 for kind, count in sorted(by_kind.items())]
        lines.append("По видам: " + "; ".join(parts) + ".")
    no_card = report.get("no_card") or {}
    if no_card:
        lines += ["", "## Вызовы без карточки",
                  "Сессий: %d · вызовов: %d · токенов: %d · %s"
                  % (_int(no_card.get("sessions")), _int(no_card.get("calls")),
                     _int(no_card.get("tokens")), money(no_card.get("cost_usd")))]
    for room in report.get("rooms") or []:
        lines += ["", "## Комната %s" % str(room.get("title") or room.get("room")),
                  "Проверено карточек: %d · расход: %s · лимит: %s · порог одной карточки: %s"
                  % (_int(room.get("checked")), money(room.get("total_usd")),
                     str(room.get("mode") or "off"), money(room.get("threshold_usd")))]
        findings = room.get("findings") or []
        if not findings:
            lines.append("Находок нет.")
        for finding in findings:
            lines.append("- **%s** — %s" % (finding.get("kind_label"), finding.get("text")))
            hint = KIND_HINTS.get(str(finding.get("kind") or ""))
            if hint:
                lines.append("  Что делать: " + hint)
    if report.get("warnings"):
        lines += ["", "## Замечания проверки"] + ["- " + w for w in report["warnings"]]
    lines += ["", "---", "Отчёт создан приложением автоматически; цифры — из журнала запусков."]
    return "\n".join(lines) + "\n"


def write_report(cfg, report: dict, *, now=None) -> dict:
    """Записать JSON+MD отчёт, ``latest.json`` и зеркало в Vault (если включено)."""
    out = {}
    json_path, md_path = report_paths(cfg, now=now)
    try:
        sf.write_json_atomic(json_path, report)
        out["json"] = str(json_path.name)
    except Exception as exc:                 # noqa: BLE001 - отчёт вторичен
        out["json_error"] = _one_line(exc)[:160]
    text = _md_text(report)
    try:
        md_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = md_path.with_suffix(".md.tmp")
        tmp.write_text(text, encoding="utf-8", newline="\n")
        os.replace(str(tmp), str(md_path))
        out["md"] = str(md_path.name)
    except Exception as exc:                 # noqa: BLE001
        out["md_error"] = _one_line(exc)[:160]
    summary = {"at": _int(report.get("at")), "window_h": _int(report.get("window_h")),
               "totals": dict(report.get("totals") or {}),
               "no_card": dict(report.get("no_card") or {}),
               "rooms": [{"room": r.get("room"), "title": r.get("title"),
                          "checked": _int(r.get("checked")), "total_usd": _num(r.get("total_usd")),
                          "counts": dict(r.get("counts") or {}),
                          "findings": len(r.get("findings") or [])}
                         for r in report.get("rooms") or []],
               "warnings": list(report.get("warnings") or [])[:5],
               "files": dict(out)}
    try:
        sf.write_json_atomic(latest_path(cfg), summary)
    except Exception:                        # noqa: BLE001 - сводка вторична
        pass
    mirrors = []
    for room in report.get("rooms") or []:
        path = mirror_path(cfg, str(room.get("room") or ""))
        if not path:
            continue
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".md.tmp")
            tmp.write_text(text, encoding="utf-8", newline="\n")
            os.replace(str(tmp), str(path))
            mirrors.append(str(room.get("room") or ""))
        except Exception:                    # noqa: BLE001 - зеркало вторично
            continue
    out["mirrors"] = mirrors
    return out


def latest(cfg) -> dict:
    """Последняя сводка аудита (для «Проверки системы»); нет отчёта — пустой словарь."""
    try:
        data, info = sf.read_json_doc(latest_path(cfg), None)
    except Exception:                        # noqa: BLE001
        return {}
    return data if isinstance(data, dict) and info.get("state") == "ok" else {}


def due(cfg, *, now=None) -> bool:
    """Пора ли запускать суточный аудит (по локальной дате последнего запуска)."""
    path = audits_dir(cfg) / LAST_NAME
    today = time.strftime("%Y-%m-%d", time.localtime(int(now or time.time())))
    try:
        last = path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return True
    return last != today


def maybe_run_daily(cfg, *, now=None) -> dict:
    """Запуск раз в сутки из сторожа. Ошибку не бросает: пишет её в ответ."""
    stamp = int(now or time.time())
    if not due(cfg, now=stamp):
        return {"skipped": "already_today", "at": stamp}
    try:
        report = run(cfg, now=stamp, write=True)
    except Exception as exc:                 # noqa: BLE001 - сторож не должен падать
        return {"ok": False, "error": _one_line(exc)[:300], "at": stamp}
    try:
        path = audits_dir(cfg) / LAST_NAME
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(time.strftime("%Y-%m-%d", time.localtime(stamp)),
                        encoding="utf-8", newline="\n")
    except Exception:                        # noqa: BLE001 - отметка вторична
        pass
    return {"ok": True, "at": stamp, "findings": _int((report.get("totals") or {}).get("findings")),
            "files": report.get("files") or {}}


__all__ = ["WINDOW_H", "AUDIT_CARD_USD", "KINDS", "KIND_LABELS", "KIND_HINTS",
           "audits_dir", "report_paths", "latest_path", "mirror_path",
           "no_card_findings", "repeat_findings", "wrong_model_findings",
           "over_threshold_findings", "run", "write_report", "latest", "due",
           "maybe_run_daily", "money"]
