"""Device-level power controls. Component actions and software workflows stay separate."""

from __future__ import annotations

import re

from . import catalog
from .parsers import MAX_SNIPPET, _plain
from .parsers_facts import fold

_HINT = re.compile(
    r"[开关]机|复位|電源|リセット|\b(?:shut|shutdown|reset)\b|"
    r"\b(?:turn|power|switch)\b.{0,128}\b(?:on|off|up|down)\b",
    re.IGNORECASE | re.ASCII,
)
_GRAMMAR = re.compile(
    r"\b(?:(?:which|what) button (?:do|should|can) i press|what do i do)\b|"
    r"\b(?:how|can|could|should|do|would|i|we|please|you|tell|me|to|my|the|a|this|it|device|board)\b|"
    r"请问|请|帮我|告诉我|我想知道|我?(?:应该|该|想)|如何|怎么|怎样|才能|手动|设备|把|分别|"
    r"按哪(?:一个|个|一)?(?:按键|键|按钮)|"
    r"方法|说明|操作|给|的|呢|和|以及|与|どうすれば|どうやって|いいですか|ください|には|の|は",
    re.ASCII,
)
_ACTIONS = {
    "both": re.compile(
        r"开\s*[/、]?\s*关机|電源の?オン[/・]オフ|"
        r"\b(?:turn|power|switch)\s+on\s*(?:and|or|/)\s*off\b",
        re.ASCII,
    ),
    "on": re.compile(
        r"开机|電源\s*を?入れ(?:る|ます|方)|電源オン|\b(?:(?:turn|power|switch)[ -]on|power up)\b",
        re.ASCII,
    ),
    "off": re.compile(
        r"关机|電源\s*を?切(?:る|ります|り方)|電源オフ|\b(?:(?:turn|power|switch)[ -]off|power down|shut ?down)\b",
        re.ASCII,
    ),
    "reset": re.compile(r"复位|リセット(?:する)?|\breset\b", re.ASCII),
}
_QUALIFIER = re.compile(
    r"(?:v(?:ersion)?\s*\d+(?:\.\d+)*|pro|lite|plus|mini|max|ultra|se|adv|s)\Z", re.ASCII
)
_DEVICE = re.compile(r"\b([\w.+-]+)(?:\s+(?:board|device)\b|\s*设备)", re.ASCII)


def possible(question):
    """Cheap gate before reading even the authorized product dictionary."""
    return bool(_HINT.search(question))


def request(rest, unresolved=(), *, unbound=None):
    """Return complete controls, an empty set for unresolved targets, or None for other tasks."""
    if not possible(rest):
        return None
    original = fold(rest)
    text = " ".join(_GRAMMAR.sub(" ", original).split())
    wanted = set()
    for name, action in _ACTIONS.items():
        text, count = action.subn(" ", text)
        if count:
            wanted.update(("on", "off") if name == "both" else (name,))
    remaining = text.strip(" \t?!。！？，,、./")
    if (
        wanted
        and remaining
        and (
            _QUALIFIER.fullmatch(remaining)
            or remaining in map(fold, unresolved)
            or remaining in _DEVICE.findall(original)
            or any(
                a.get("collection") == "products-docs"
                and fold(a.get("product")).startswith((remaining + " ", remaining + "-"))
                for a in unbound or ()
            )
        )
    ):
        # An unresolved identifier or leftover suffix must not turn into
        # permission to show a different device's instructions.
        return set()
    if wanted and not remaining:
        return wanted if unbound is None else set()
    return None


def named(assets, question, *, guides=False):
    """Use only complete labels visible within the caller's own collection."""
    if not possible(question):
        return None
    if guides:
        # Tutorials only carry related_products. Resolve each visible name
        # once, regardless of how many guides refer to the same device.
        owners = {n for a in assets for n in a.get("related_products") or ()}
        assets = [{"collection": "docs-center", "product": n} for n in owners]
    names = catalog.names_in_query(assets, question)
    if not names:
        return request(question, unbound=assets)
    from .knowledge import _BRAND, _without_models

    labels = [a for a in assets if a.get("product") in names]
    return request(_BRAND.sub(" ", _without_models(question, labels)))


_SECTION = re.compile(
    r"开关机(?:说明|操作)?|操作说明|按键操作|电源(?:与充电|管理|控制)?|设备复位|"
    r"power(?: controls?| button| on/off)?|operating instructions|button operations?",
    re.IGNORECASE | re.ASCII,
)
_PRESS = re.compile(
    r"按住|长按|短按|按下|按压|单击|双击|拨动|\b(?:press|hold|click|slide|push)\b", re.ASCII
)
_NEGATIVE = re.compile(
    r"无法|不能|不可|切勿|不要|请勿|不会|\b(?:not|never|cannot|can't|don't)\b", re.ASCII
)
_RESULT = re.compile(r"(?:[:/]|即可|作为|需要?使设备)(开机|关机|复位)(?=$|[/,。;(]|按键)")
_LABEL = re.compile(r"^(开机|关机|复位)(?:重启)?:")
_NAMES = {"开机": "on", "关机": "off", "复位": "reset"}
_FENCE = re.compile(r"^\s*(\x60{3,}|~{3,})")


def directions(text):
    """An executable control must establish the action, not just describe a state."""
    supported = set()
    for item in re.split(r"\n(?=\s*[-*+])", fold(text)):
        # Keep any later power-supply caveats in the citation. Only the
        # introductory claim must be a positive instruction.
        note = re.sub(r"\([^()]*(?:供电|充电)[^()]*\)", "", item)
        claim = re.split(r"[。;]|(?<=[.!?])\s", note, maxsplit=1)[0]
        if (
            not _PRESS.search(claim)
            or claim.lstrip().startswith(("//", "#", "/*"))
            or _NEGATIVE.search(claim)
        ):
            continue
        compact = re.sub(r"\s+", "", claim.lstrip("-*+ >"))
        if label := _LABEL.match(compact):
            supported.add(label[1])
        supported.update(_RESULT.findall(compact))
        for verb in re.findall(r"\bto (?:power|turn|switch) (on|off)(?: the device)?[.!]?$", claim):
            supported.add(verb)
    return {_NAMES.get(s, s) for s in supported}


def _prose(db, page, hits):
    """On this one current page exclude fenced examples, including bare text inside them."""
    from .knowledge import PARSER_VERSION

    end = max(row["citation"]["line_end"] for row in hits)
    source = db.execute(
        "SELECT text FROM extracted WHERE asset_id=? AND parser=?",
        (page["asset_id"], PARSER_VERSION),
    ).fetchone()
    if not source:
        return []
    lines = []
    fence = None
    for line in source[0].split("\n", end)[:end]:
        marker = _FENCE.match(line)
        if marker and (not fence or marker[1].startswith(fence)):
            fence = None if fence else marker[1]
        lines.append(None if marker or fence else line)
    return lines


def _excerpt(lines, lo, hi):
    source = lines[lo - 1 : hi]
    if len(source) != hi - lo + 1 or None in source or sum(map(len, source)) > MAX_SNIPPET * 3:
        return ""
    snippet = "\n".join(s for line in source if (s := _plain(line)))
    if len(snippet) > MAX_SNIPPET or re.search(r"^#", snippet, re.MULTILINE):
        return ""
    return snippet


def supports(db, page, row, requested):
    """A guide's own passage must prove the action in prose, outside examples."""
    if not requested or not _SECTION.fullmatch(row["heading"]):
        return False
    if not requested <= directions(row["snippet"]):
        return False
    citation = row["citation"]
    lines = _prose(db, page, [row])
    return row["snippet"] in _excerpt(lines, citation["line_start"], citation["line_end"])


def evidence(db, page, wanted):
    """Return the shortest complete control excerpt, preserving printed conditions."""
    from .knowledge import _passages

    if not page or not wanted or page.get("kind", "document") != "document":
        return []
    hits, _ = _passages(
        db,
        {page["asset_id"]: page},
        "开关机 开机 关机 复位 电源 power switch turn",
        32,
        support=lambda row, _: (
            _SECTION.fullmatch(row["heading"]) and not row["snippet"].startswith("#")
        ),
    )
    if not hits:
        return []
    lines = _prose(db, page, hits)
    # Some manuals print the label and its instruction in separate paragraphs.
    # A lone heading, a reset key used to shut down, or only half of an
    # on/off request must not count as evidence for the complete operation.
    parts = sorted(hits, key=lambda row: row["citation"]["line_start"])
    choices = []
    for i, first in enumerate(parts):
        lo = first["citation"]["line_start"]
        label = first["snippet"].lstrip("-*+ ")
        if not (wanted & directions(first["snippet"]) or _NAMES.get(label) in wanted):
            continue
        for last in parts[i:]:
            hi = last["citation"]["line_end"]
            if first["heading"] != last["heading"] or hi - lo > 10:
                break
            snippet = _excerpt(lines, lo, hi)
            if not snippet:
                break
            if not snippet.startswith(first["snippet"]) or not snippet.endswith(last["snippet"]):
                continue
            labeled = re.sub(
                r"^(?:[-*+]\s*)?(开机|关机|复位)\n", r"- \1：", snippet, flags=re.MULTILINE
            )
            if wanted <= directions(labeled):
                choices.append(
                    first
                    | {
                        "snippet": snippet,
                        "citation": {**first["citation"], "line_end": hi},
                    }
                )
                break
    return [min(choices, key=lambda row: len(row["snippet"]))] if choices else []
