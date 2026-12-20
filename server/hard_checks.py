# -*- coding: utf-8 -*-
"""Жёсткие проверки тандема до нейронки (волна 40, 1.18.0, часть A5).

Принцип владельца: сначала автомат жёстко проверяет и собирает факты (CI, тесты,
файлы, схемы, дубли), нейронка получает только остаток. Модуль детерминированный,
ни одного вызова модели; только чтение.
"""
from __future__ import annotations

import os
import re
from pathlib import Path


def _ints(value):
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def files_check(detail, room=None, rec=None) -> dict:
    """Есть ли на месте файлы/папки, названные в ТЗ и пунктах (только чтение)."""
    detail = detail if isinstance(detail, dict) else {}
    base = str((detail.get("project_dir") or (room or {}).get("project_dir")
                or detail.get("workspace") or "") or "")
    texts = []
    spec = detail.get("spec") if isinstance(detail.get("spec"), dict) else {}
    for item in spec.get("items") or []:
        if isinstance(item, dict):
            texts.append(str(item.get("text") or ""))
            texts.append(str(item.get("where") or ""))
    for row in detail.get("final_check", {}).get("items") or [] if isinstance(detail.get("final_check"), dict) else []:
        if isinstance(row, dict):
            texts.append(str(row.get("where") or ""))
    found, missing = [], []
    for text in texts:
        for token in re.findall(r"(?:[A-Za-z]:[\\/]|/|\b)[\w.\-/\\]+\.(?:py|js|mjs|md|json|txt|csv|sqlite|db)\b", text):
            path = Path(token)
            if not path.is_absolute() and base:
                path = Path(base) / token
            if path.exists():
                if token not in found:
                    found.append(token)
            elif token not in missing:
                missing.append(token)
    return {"ok": not missing, "found": found[:20], "missing": missing[:20],
            "base": base, "checked": len(found) + len(missing)}


def tests_check(detail) -> dict:
    """Были ли прогоны тестов/проверок в ленте (по факту, без догадок)."""
    detail = detail if isinstance(detail, dict) else {}
    text = " ".join(str(item.get("text") or "") for item in detail.get("thread") or []
                    if isinstance(item, dict)).lower()
    has_tests = bool(re.search(r"\b(?:pytest|unittest|node --test|тесты|прогон\w* тест)\b", text))
    passed = bool(re.search(r"(?:ok|passed|зел[её]н\w*|успешн\w*|\b\d+ (?:pass|passed))\b", text))
    failed = bool(re.search(r"(?:fail|ошибк\w*|красн\w*|упал\w*)", text))
    return {"ran": has_tests or passed or failed, "passed": passed and not failed,
            "failed": failed, "ok": bool(passed and not failed) if has_tests else None}


def schema_check(kind: str, payload) -> dict:
    """Схема результата до/после нейронки: обязательные поля по виду карточки."""
    try:
        from . import plain_language as _plain
    except ImportError:  # pragma: no cover
        import plain_language as _plain  # type: ignore

    data = payload if isinstance(payload, dict) else {}
    required = {
        "final_check": ("items",),
        "critic": ("verdict",),
        "svod": ("changes",),
    }.get(str(kind or ""), ())
    missing = [key for key in required if key not in data or data.get(key) in (None, "", [], {})]
    issues = []
    if kind == "critic":
        verdict = str(data.get("verdict") or "").lower()
        if verdict and verdict not in ("approve", "revise", "rethink", "ship-with-changes", "accept"):
            issues.append("вердикт вне схемы: %s" % verdict)
        if verdict == "revise" and not data.get("issues"):
            issues.append("пустой revise без замечаний")
    if kind == "final_check" and isinstance(data.get("items"), list):
        seen = set()
        for row in data["items"]:
            if not isinstance(row, dict):
                continue
            ident = str(row.get("id") or "")
            if ident in seen:
                issues.append("дубль пункта %s" % ident)
            seen.add(ident)
            if str(row.get("verdict") or "") not in ("ok", "no", "partial"):
                issues.append("вердикт пункта %s вне схемы" % (ident or "?"))
            if str(row.get("verdict") or "") in ("no", "partial") and not (row.get("note") or row.get("where")):
                issues.append("у пункта %s нет пояснения" % (ident or "?"))
    for key in required:
        pass
    ok = not missing and not issues
    return {"ok": ok, "kind": str(kind or ""), "missing": missing, "issues": issues,
            "readable": _plain.readability_issues(str(data.get("text") or ""))}


def collect(detail, room=None, rec=None) -> dict:
    """Все жёсткие проверки одним блоком: файлы, тесты, дубли/линковка, свод."""
    detail = detail if isinstance(detail, dict) else {}
    files = files_check(detail, room, rec)
    tests = tests_check(detail)
    spec = detail.get("spec") if isinstance(detail.get("spec"), dict) else {}
    items = spec.get("items") if isinstance(spec.get("items"), list) else []
    ids = [str(i.get("id") or "") for i in items if isinstance(i, dict)]
    spec_info = {"items": len(items), "unique": len(set(ids)) == len(ids),
                 "ok": bool(ids) and len(set(ids)) == len(ids)}
    blocking = [issue for issue in
                (files.get("missing") and ["нет файлов: " + ", ".join(files["missing"][:3])] or [],
                 (tests.get("failed") and ["тесты падают"] or []),
                 (not spec_info["ok"] and items and ["в ТЗ повторяются номера пунктов"] or []))
                if issue]
    return {"files": files, "tests": tests, "spec": spec_info,
            "needs_model": not bool(blocking), "blocking": blocking,
            "summary": "файлы: %s; тесты: %s; ТЗ: пунктов %d" % (
                "ок" if files["ok"] else "не все на месте",
                "ок" if tests.get("ok") else ("падают" if tests.get("failed") else "не прогонялись"),
                len(items))}


def format_block(checks: dict) -> str:
    """Короткий блок фактов для тела служебной карточки (что уже проверено)."""
    checks = checks if isinstance(checks, dict) else {}
    files = checks.get("files") or {}
    tests = checks.get("tests") or {}
    lines = ["Проверено автоматом ДО тебя (не перепроверяй заново, работай с остатком):",
             "• файлы: " + ("все на месте" if files.get("ok") else
                            "нет на месте: " + ", ".join((files.get("missing") or [])[:5])),
             "• тесты: " + ("проходили" if tests.get("ok") else
                            ("падали" if tests.get("failed") else "не прогонялись")),
             "• ТЗ: пунктов %d" % int((checks.get("spec") or {}).get("items") or 0)]
    if checks.get("blocking"):
        lines.append("• сначала исправь: " + "; ".join(checks["blocking"]))
    return "\n".join(lines)


__all__ = ["files_check", "tests_check", "schema_check", "collect", "format_block"]
