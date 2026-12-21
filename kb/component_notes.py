"""Local, citation-only lookup of reviewed component tables and provenance notes."""

from __future__ import annotations

import re
import sqlite3

from . import knowledge
from .parsers_facts import fold

COLLECTION = "component-notes"
_SYMBOL = re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b", re.ASCII)
_HEX = re.compile(r"\b0x[0-9a-f]{1,8}\b", re.ASCII)
_SOURCE = re.compile(
    r"工作簿|原件|原表|整理|来源|字节序|(?:固件|硬件|表格)版本|\b(?:word|docx|xlsx|provenance)\b",
    re.ASCII,
)
_PROVENANCE = re.compile(r"整理|出处|来源|原表|\b(?:word|docx|xlsx|provenance)\b", re.ASCII)
_MANUAL = re.compile(
    r"原理图|教程|数据手册|示例|代码|下载|服务|文档中心|\b(?:pdf|example|tutorial|datasheet)\b",
    re.ASCII,
)
_SHEET = re.compile(r"工作簿|(?:中|英)文表|原表|\bxlsx\b", re.ASCII)
_REGISTER = re.compile(r"寄存器|手势位|触控表|\bregisters?\b", re.ASCII)
_MODES = {
    "work": re.compile(r"普通模式|工作模式|\b(?:work|normal)\s+mode\b", re.ASCII),
    "factory": re.compile(r"工厂模式|\bfactory\s+mode\b", re.ASCII),
}
_ADDRESS = re.compile(r"^(0x[0-9a-f]{1,8})(?:\s*[~–-]\s*(0x[0-9a-f]{1,8}))?(?:\s*·\s*(.*))?$")


def _modes(text):
    return {name for name, pattern in _MODES.items() if pattern.search(text)}


def _named(row, q):
    subject = fold(row.get("subject"))
    return subject and re.search(r"(?<![\w.-])" + re.escape(subject) + r"(?![\w-]|\.\w)", q, re.ASCII)


def relevant(q):
    """Avoid examining a separate collection for ordinary product questions."""
    q = fold(q)
    return bool(
        _SOURCE.search(q)
        or _REGISTER.search(q)
        or _PROVENANCE.search(q)
        or _SYMBOL.search(q)
        or _HEX.search(q)
        or _modes(q)
    )


def _anonymous(q):
    """Ask for the part number before treating a mode or revision as evidence."""
    if _SHEET.search(q) and re.search(r"版本|修订|\bversion\b", q, re.ASCII):
        return True
    return bool(_HEX.search(q) and (_modes(q) or re.search(r"手势表|寄存器表", q)))


def requested(store, text, rows):
    q = fold(text)
    if not rows or _MANUAL.search(q):
        return None
    if any(
        _named(row, q)
        and (row.get("role") == "register_table" or _SOURCE.search(q) or _PROVENANCE.search(q))
        for row in rows
    ):
        return "exact"

    # Restrict implicit lookup to identifiers in the authorized text, never
    # a filename, a hidden source path or an unrestricted product catalog.
    symbols = set(_SYMBOL.findall(q))
    if len(symbols) > 8 or re.search(r"[/\\.]", q):
        return None
    rest = _SYMBOL.sub(" ", _HEX.sub(" ", q))
    codes = [w for w in knowledge.unbound_codes(rest, named=True) if not re.fullmatch(r"bit\d+|i2c", w)]
    reference = not symbols and len(codes) == 1 and _PROVENANCE.search(q)
    if codes and not reference:
        return None
    role = "reference" if reference else "register_table"
    assets = {r["asset_id"]: r for r in rows if r.get("role") == role}
    if not assets:
        return None
    terms = []
    if not reference and not symbols:
        if _anonymous(q):
            return "clarify"
        if not _modes(q):
            return None
        # Require a specific, printed technical term alongside the mode.
        # Ordinary words like "enter factory mode" are not identifiers.
        terms = re.findall(r"\b(?:[A-Z]{4,}|[A-Z][a-z]{2,} [A-Z][a-z]{2,})\b", text, re.ASCII)
        terms = [t for t in terms if not _modes(fold(t))]
        if not terms or len(terms) > 4:
            return None
    try:
        with store.connect(index=True) as idx:
            if terms:

                def mode_term(row, _):
                    sample = fold(row["snippet"])
                    return _modes(q) & _modes(sample) and any(fold(t) in sample for t in terms)

                _, total = knowledge._passages(idx, assets, " ".join(terms), 1, support=mode_term)
                return "clarify" if total else None
            if reference:
                _, total = knowledge._passages(idx, assets, codes[0], 1, required=codes)
                return "reference" if total else None

            # Only a printed register name is a selector. A prose mention of
            # a symbol in another field must not divert an API query.
            missing = symbols.copy()

            def check(row, _):
                if field := _field(row["snippet"]):
                    missing.discard(field[-1])
                return False

            knowledge._passages(idx, assets, " ".join(sorted(symbols)), 1, support=check)
            return "exact" if not missing else None
    except sqlite3.DatabaseError:
        return None


def _field(snippet):
    # The address must be in the register column. Default values, bit masks
    # and addresses mentioned only in switching instructions are not keys.
    cells = snippet.split("|", 3)
    if len(cells) != 4 or cells[0].strip():
        return None
    match = _ADDRESS.fullmatch(fold(cells[2]))
    if not match:
        return None
    lo, hi, name = match.groups()
    return _modes(fold(cells[1])), int(lo, 16), int(hi or lo, 16), name


def search(idx, assets, body, *, route):
    answer = {"outcome": "not_found", "results": [], "total": 0, "resolved_filters": body.filters}
    q = fold(body.q)
    named = {k: a for k, a in assets.items() if _named(a, q)}
    if len({fold(a.get("subject")) for a in named.values()}) > 1:
        return answer
    if route == "reference":
        assets = {k: a for k, a in assets.items() if a.get("role") == "reference"}
    if named:
        assets = named
        q = fold(knowledge._without_models(q, assets.values()))
    symbols, modes = set(_SYMBOL.findall(q)), _modes(q)
    addresses = {int(x, 16) for x in _HEX.findall(q)}
    if len(symbols) > 8 or len(addresses) > 8:
        return answer
    # A value in a comparison of named registers need not be an address.
    by_address = bool(addresses and not re.search(r"(?:值(?:为)?|\bvalue(?: of)?|=)\s*0x", q, re.ASCII))
    rest = _SYMBOL.sub(" ", _HEX.sub(" ", q))
    other = [x for x in knowledge.unbound_codes(rest, named=True) if not re.fullmatch(r"bit\d+|i2c", x)]
    if route != "reference" and (
        route == "clarify" or symbols or by_address or modes or _REGISTER.search(q)
    ):
        assets = {k: a for k, a in assets.items() if a.get("role") == "register_table"}
    if not assets or (other and (symbols or by_address)):
        return answer

    seen = set()
    matched = set()
    fields = set()
    covered = set()

    def supports(row, _):
        if symbols or by_address:
            field = _field(row["snippet"])
            if not field:
                return False
            scope, lo, hi, label = field
            if (symbols and label not in symbols) or (modes and not scope & modes):
                return False
            if by_address and not any(lo <= address <= hi for address in addresses):
                return False
            if label in symbols:
                matched.add(label)
            covered.update(n for n in addresses if lo <= n <= hi)
            fields.add((lo, hi, label))
            seen.update((row["asset_id"], mode) for mode in (scope or {""}))
            return True
        return not modes or bool(modes & _modes(fold(row["heading"] + " " + row["snippet"])))

    # Include the mode headings so a range entry can also be found when
    # the requested address lies strictly between the two printed endpoints.
    terms = q + (" mode" if by_address else "")
    found, count = knowledge._passages(
        idx, assets, terms, body.limit, required=other, support=supports, only_first=not terms.strip()
    )
    if not found or symbols - matched or (by_address and addresses - covered):
        return answer
    for row in found:
        row["review_required"] = True
    answer.update(outcome="found", results=found, total=count)
    if route == "clarify":
        answer.update(
            outcome="ambiguous",
            clarification="请补充芯片型号或指定对照表。以下仅是可能相关的原文，不能据此确定适用器件。",
        )
    elif by_address and len(addresses) == 1 and len(fields) > 1 and len(seen) == 1:
        answer.update(
            outcome="ambiguous",
            clarification="原表中多条定义覆盖这个地址。请核对符号、保留范围与修订记录。",
        )
    elif len({k for k, _ in seen}) > 1 or (len(seen) > 1 and not modes):
        answer.update(
            outcome="ambiguous",
            clarification="不同芯片或工作模式下可能有同名寄存器或相同地址。请补充芯片和模式，再核对原表。",
        )
    return answer
