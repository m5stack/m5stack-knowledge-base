"""Device-level power controls. Component actions and software workflows stay separate."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

from . import catalog
from .parsers import MAX_SNIPPET, _plain
from .parsers_facts import fold

_HINT = re.compile(
    r"[开关]机|复位|電源|リセット|\b(?:shut|shutdown|reset)\b|"
    r"\b(?:turns?|power|switch)\b.{0,128}\b(?:on|off|up|down)\b",
    re.IGNORECASE | re.ASCII,
)
_GRAMMAR = re.compile(
    r"\b(?:what do i do|what(?:['’]s| is) (?:the )?(?:(?:right|proper) )?way)\b|"
    r"\b(?:how|can|could|must|have to|need to|should|do|would|i|we|please|you|tell|show|me|to|my|the|a|this|it|device|board|normally)\b|"
    r"请问|请|帮我|告诉我|我想知道|我?(?:应该|该|想)|如何|怎么|怎样|才能|手动|设备是?|整机|把|分别|"
    r"方法|步骤|说明|操作|是什么|给|的|呢|和|以及|与|どうすれば|どうやって|いいですか|を教えて|ください|には|の|は",
    re.ASCII,
)
_ACTIONS = {
    "both": re.compile(
        r"开\s*[/、]?\s*关机|電源の?オン[/・]オフ|"
        r"\b(?:turn|power|switch)\s+on\s*(?:and(?: then)?|or|/)\s*off(?: again)?\b",
        re.ASCII,
    ),
    "on": re.compile(
        r"开机|電源\s*を?入れ(?:る|ますか?|方|たい(?:です)?)|電源オン|\b(?:(?:turns?|power|switch)[ -]on|power up)\b",
        re.ASCII,
    ),
    "off": re.compile(
        r"关机|電源\s*を?切(?:る|りますか?|り方|りたい(?:です)?)|電源オフ|\b(?:(?:turns?|power|switch)[ -]off|power down|shut ?down)\b",
        re.ASCII,
    ),
    "reset": re.compile(r"复位|リセット(?:する)?|\breset\b", re.ASCII),
}
_QUALIFIER = re.compile(
    r"(?:v(?:ersion)?\s*\d+(?:\.\d+)*|pro|lite|plus|mini|max|ultra|se|adv|s)\Z", re.ASCII
)
_DEVICE = re.compile(r"\b([\w.+-]+)(?:\s+(?:board|device)\b|\s*设备)", re.ASCII)


# Strip negative mentions before looking for positive evidence. Merely naming
# a port is not a power condition, but an extra battery requirement (even
# without the word 供电) contradicts a USB-only request.
_USB = r"usb\b(?:\s*(?:数据|连接|电源|供电|充电)?线)?"
_CONNECTION = r"(?:依?靠|使用|用|由|通过|连[着接上]?|插[着上入]?|接[上入]?)"
_ABSENT = {
    "usb": rf"(?:[不未]{_CONNECTION}|没有|无|断开|拔掉)\s*{_USB}(?:\s*外部)?(?:\s*供电)?|\bwithout usb\b",
    "battery": (
        rf"(?:[不未](?:安装|装|{_CONNECTION})|无|没有?|断开|取出|不需要|无需)\s*电池(?:供电)?"
        r"|\bwithout (?:a )?battery\b"
    ),
}
_POWERED = {
    "usb": re.compile(rf"{_USB}\s*供电|\b(?:powered by usb|usb power)\b", re.ASCII),
    "battery": re.compile(r"电池\s*供电|\b(?:on battery|powered by (?:a )?battery)\b", re.ASCII),
}
_SHARED_POWER = re.compile(
    rf"(?:电池\s*(?:和|与|及|或)\s*{_USB}|{_USB}\s*(?:和|与|及|或)\s*电池)\s*(?:同时)?供电",
    re.ASCII,
)
_CONNECTED = re.compile(rf"(?:连接?|接[上入]?|插[着上入]?)\s*{_USB}\s*时", re.ASCII)
_SOURCES = {
    "usb": re.compile(r"\busb\b", re.ASCII),
    "battery": re.compile(r"电池|\bbattery\b", re.ASCII),
}
_WHEN = r"(?:(?:如果|假如|若|当)\s*)?(?:在\s*)?"
_DURING = r"(?:\s*(?:时(?:候)?|后|的?(?:情况|条件|前提)下|下|的话))?"
# Parse polarity, exclusivity and the source independently before filler
# removal. A second qualifier must agree with the first one.
_SUPPLY = re.compile(
    rf"{_WHEN}(?:(?P<no_usb>{_ABSENT['usb']})|(?P<no_battery>{_ABSENT['battery']})|"
    rf"(?P<only>[只仅]有?|单[独单]?)?\s*(?:同时)?(?:{_CONNECTION})?\s*"
    rf"(?P<source>{_USB}|电池)\s*(?:(?:同时)?供电)?){_DURING}"
    r"|\b(?:(?:if|while|when) (?:it is )?)?(?:running )?"
    r"(?:connected to|powered by|plugged into|using|with|on|via) "
    r"(?P<exclusive>only )?(?P<en>usb|battery)(?: power)?(?P<alone> alone| only)?\b"
    r"|\b(?P<plugged>(?:if|when|while) usb is plugged in)\b",
    re.ASCII,
)


@dataclass(frozen=True)
class Supply:
    required: frozenset[str] = frozenset()
    forbidden: frozenset[str] = frozenset()

    def __bool__(self):
        return bool(self.required or self.forbidden)

    def supported(self, body):
        absent = set()
        for name, pattern in _ABSENT.items():
            body, count = re.subn(pattern, " ", body, flags=re.ASCII)
            if count:
                absent.add(name)
        mentioned = {name for name, pattern in _SOURCES.items() if pattern.search(body)}
        if self.forbidden & mentioned or self.required & absent:
            return False
        powered = {name for name, pattern in _POWERED.items() if pattern.search(body)}
        if len(mentioned) > 1:
            # A combined condition is not evidence for either supply alone.
            shared = _SHARED_POWER.search(body)
            if shared and "或" in shared[0]:
                if len(self.required) != 1:
                    return False
            elif self.required != mentioned:
                return False
            if shared:
                powered = mentioned
        # A standalone power instruction can establish single-source use.
        # A connection alone cannot prove operation without a second supply.
        if self.forbidden - absent and not (self.required and self.required <= powered):
            return False
        return self.required <= powered or (self.required == {"usb"} and bool(_CONNECTED.search(body)))


def _supplies(text):
    required, forbidden = set(), set()

    def consume(match):
        if match["no_usb"] or match["no_battery"]:
            forbidden.add("usb" if match["no_usb"] else "battery")
        else:
            label = match["source"] or match["en"] or "usb"
            name = "usb" if label.startswith("usb") else "battery"
            required.add(name)
            if match["only"] or match["exclusive"] or match["alone"]:
                forbidden.update(_SOURCES.keys() - {name})
        return " "

    rest = _SUPPLY.sub(consume, text)
    return rest, Supply(frozenset(required), frozenset(forbidden))


@dataclass(frozen=True)
class Controls:
    actions: frozenset[str] = frozenset()
    details: frozenset[str] = frozenset()
    seconds: tuple[str, str] | None = None
    supply: Supply = Supply()

    def __bool__(self):
        return bool(self.actions)


_SUPPLY_HINT = re.compile(
    r"供电|电池|电源(?!键|按键|按钮|开关)|适配器|\b(?:usb|battery|powered by)\b", re.ASCII
)
_START_REQUEST = re.compile(
    r"开机(?!\s*(?:电流|功耗|电压|时间|时长|画面|动画|界面|提示音|后|前))"
    r"|\b(?:turn|power|switch) (?:on|up)(?=$|[.?!,]| (?:with|using|via|when|while|if|on)\b)",
    re.ASCII,
)
_BUTTON = re.compile(r"\bbutton\s+([a-z]\d?)\b", re.ASCII)
_NUMBER = {
    word: str(i)
    for words in (
        ["one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"],
        "一二三四五六七八九十",
    )
    for i, word in enumerate(words, 1)
} | {"两": "2"}
_SECONDS = re.compile(
    r"(?<![\w.零一二两三四五六七八九十百])(?:for )?(超过|至少|over |more than |at least )?\s*("
    + "|".join(_NUMBER)
    + r"|\d{1,3}(?:\.\d+)?)\s*(?:秒钟?|s(?:econds?)?\b)",
    re.ASCII,
)
_PRESS_TIME = re.compile(
    r"(?:长按|按住|按压|短按|\b(?:press|hold)\b)(?:(?![。;,后]|等待|\b(?:wait|then|after)\b).){0,30}$",
    re.ASCII,
)
_NO_KEY = re.compile(r"without (?:pressing|using) (?:a |the )?(?:button|key)|不用按(?:按键|键|按钮)")
_CONTROL_NOUN = r"(?:my |the |a )?(?:power|reset) (?:key|button)"
_CONTROL_TARGET = re.compile(
    rf"\b(?:(?:power|turn|switch) (?:(?:on|off) {_CONTROL_NOUN}|{_CONTROL_NOUN} (?:on|off))|"
    r"reset (?:my |the |a )?power (?:key|button))(?: on| of)?\b",
    re.ASCII,
)
_DETAILS = {
    name: (re.compile(query, re.ASCII), re.compile(source, re.ASCII))
    for name, query, source in (
        ("charging", r"\b(?:while|when) (?:it is )?charging (?:over|via) usb\b", r"usb\s*充电"),
        ("off_state", r"关机状态(?:下|时)?", r"关机状态"),
        ("sleep", r"还是只?休眠", r"休眠"),
        (
            "position",
            r"在哪(?:里|儿|边|个位置)|\bwhere(?: is|['’]s)\b",
            r"[左右前后上下背底顶]([侧面边部方]|端)|侧边|中央|旁边|\b(?:left|right|bottom|top|rear|front)\b",
        ),
        ("slide", r"(?:电源开关)?(?:往|向)哪边拨", r"[向往][左右上下]拨"),
        (
            "duration",
            r"几秒钟?|多少秒钟?|多久|\b(?:for )?how (?:long|many seconds)\b",
            _SECONDS.pattern,
        ),
        ("hold", r"长按|按住|\bhold(?: down)?\b", r"长按|按住|\bhold\b"),
        ("press", r"按下|\b(?:by )?press(?:ing)?\b", r"按|单击|双击|\b(?:press|hold|click)\b"),
        ("count", r"单击还是双击|按一次还是两次|[点按]?几[下次]", r"单击|双击|按(?:一|两)次"),
        ("double", r"双击", r"双击|短按两次"),
        (
            "reset_key",
            r"复位(?:按?键|按钮)|\b(?:(?:with|using) (?:the )?)?reset (?:button|key)\b",
            r"复位(?:按?键|按钮)|\b(?:rst|reset) (?:button|key)\b",
        ),
        (
            "power_key",
            r"电源(?:按?键|按钮)|\b(?:(?:with|using) (?:the )?)?power (?:button|key)(?: on| of)?\b",
            r"电源(?:按?键|按钮)|\b(?:pwr|power (?:button|key))\b",
        ),
        (
            "key",
            (
                r"按哪(?:一个|个|一)?(?:按键|键|按钮)|哪个键|按什么|(?:只用|通过)?按键|按钮|键|"
                r"\b(?:(?:which|what|with a) )?(?:button|key)(?: do i press| should i press| on)?\b"
            ),
            r"键|按钮|\b(?:button|key)\b",
        ),
    )
}


def possible(question):
    """Cheap gate before reading even the authorized product dictionary."""
    return bool(_HINT.search(question))


def request(rest, unresolved=(), *, unbound=None):
    """Return complete controls, empty controls for unresolved targets, or None for other tasks."""
    if not possible(rest):
        return None
    original = fold(rest)
    details = set(_BUTTON.findall(original))
    text = _BUTTON.sub(" ", original)
    for name, (question, _) in _DETAILS.items():
        # In a power question the reset key is a proposed control, not
        # an independent request to reset the device.
        if name == "reset_key" and not re.search(
            r"[开关]机|\b(?:power|turns?|switch|shut|shutdown)\b", original, re.ASCII
        ):
            continue
        text, count = question.subn(" ", text)
        if count:
            details.add(name)
    text, supply = _supplies(text)
    text = " ".join(_GRAMMAR.sub(" ", text).split())
    wanted = set()
    for name, action in _ACTIONS.items():
        text, count = action.subn(" ", text)
        if count:
            wanted.update(("on", "off") if name == "both" else (name,))
    remaining = text.strip(" \t?!。！？，,、./")
    if details or supply:
        remaining = re.sub(r"可以|会真?|是|需要|要|能|时|[吗呀啊]|按|[\s,、?]", "", remaining)
        if len(wanted) > 1 and remaining in {"相同", "一样"}:
            remaining = ""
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
        return Controls()
    if wanted and not remaining:
        if unbound is not None or supply.required & supply.forbidden:
            return Controls()
        return Controls(frozenset(wanted), frozenset(details), supply=supply)
    # A partially parsed supply must not fall through to a keyword hit for
    # 开机. Keep other targets (e.g. 开机电流 or turning on a USB port) separate.
    if "on" in wanted and _START_REQUEST.search(original) and _SUPPLY_HINT.search(original):
        return Controls()
    return None


def _seconds(match):
    bound = (match[1] or "").strip()
    if bound:
        bound = ">=" if bound in {"至少", "at least"} else ">"
    return bound, _NUMBER.get(match[2], match[2])


def for_device(rest, unresolved=(), *, unbound=None):
    """Preserve literal durations and exclusions when binding a known device."""
    if not possible(rest):
        return None
    text = " ".join(fold(rest).split())
    # Switching a button off is a different task from switching a board
    # off with that button. Keep additional platform and file constraints.
    residue, target = _CONTROL_TARGET.subn(" ", text)
    if target and not _GRAMMAR.sub(" ", residue).strip(" ?!.。"):
        return Controls()
    timings = {_seconds(m) for m in _SECONDS.finditer(text)}
    stripped, no_key = _NO_KEY.subn(" ", _SECONDS.sub(" ", text))
    controls = request(stripped, unresolved, unbound=unbound)
    if not controls:
        return controls
    # A procedure without a key cannot be established by pressing one.
    if no_key or target:
        return Controls()
    if not timings:
        return controls
    if len(timings) != 1 or not controls.details & {"hold", "press"}:
        return Controls()
    return replace(controls, seconds=timings.pop())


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
        return for_device(question, unbound=assets)
    from .knowledge import _BRAND, _without_models

    labels = [a for a in assets if a.get("product") in names]
    return for_device(_BRAND.sub(" ", _without_models(question, labels)))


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


def _qualified(requested, claim, item):
    if requested.seconds or "duration" in requested.details:
        printed = {
            _seconds(m) for m in _SECONDS.finditer(claim) if _PRESS_TIME.search(claim[: m.start()])
        }
        if not printed or (requested.seconds and requested.seconds not in printed):
            return False
    body = claim
    if requested.supply or "sleep" in requested.details:
        # Retain parenthetical caveats and later notes about this action only.
        first, *notes = re.split(r"[。;]", item)
        labels = [s for s, action in _NAMES.items() if action in requested.actions]
        body = " ".join(
            [first]
            + [
                s
                for s in notes
                if any(t in s for t in labels)
                or (not possible(s) and re.search(r"需要|必须|仍需|\brequires?\b", s, re.ASCII))
            ]
        )
        if requested.supply and not requested.supply.supported(body):
            return False
    for name in requested.details:
        if name not in _DETAILS:
            if name not in _BUTTON.findall(claim):
                return False
            continue
        if not _DETAILS[name][1].search(body if name == "sleep" else claim):
            return False
    return True


def directions(text, requested=Controls()):
    """An executable control must establish the action, not just describe a state."""
    supported = set()
    for item in re.split(
        r"\n(?=\s*(?:[-*+]|(?:开机|关机|复位)\s*:))|,(?=(?:如|若)?需要?使设备[开关]机)", fold(text)
    ):
        # Keep any later power-supply caveats in the citation. Only the
        # introductory claim must be a positive instruction.
        note = re.sub(r"\([^()]*(?:供电|充电)[^()]*\)", "", item)
        claim = re.split(r"[。;]|(?<=[.!?])\s", note, maxsplit=1)[0]
        if (
            not _PRESS.search(claim)
            or claim.lstrip().startswith(("//", "#", "/*"))
            or _NEGATIVE.search(claim)
            or not _qualified(requested, claim, item)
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
    if not requested.actions <= directions(row["snippet"], requested):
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
    # One indexed paragraph can contain separate instructions for each supply.
    # Quote only an independently complete line, keeping its original location.
    if wanted.supply:
        for part in parts:
            citation = part["citation"]
            same_action = []
            for n in range(citation["line_start"], citation["line_end"] + 1):
                snippet = _excerpt(lines, n, n)
                if wanted.actions <= directions(snippet):
                    same_action.append((n, snippet))
            if len(same_action) < 2:
                continue
            for n, snippet in same_action:
                if wanted.actions <= directions(snippet, wanted):
                    choices.append(
                        part
                        | {
                            "snippet": snippet,
                            "citation": {**citation, "line_start": n, "line_end": n},
                        }
                    )
    for i, first in enumerate(parts):
        lo = first["citation"]["line_start"]
        label = first["snippet"].lstrip("-*+ ")
        if not (wanted.actions & directions(first["snippet"]) or _NAMES.get(label) in wanted.actions):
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
            if wanted.actions <= directions(labeled, wanted):
                choices.append(
                    first
                    | {
                        "snippet": snippet,
                        "citation": {**first["citation"], "line_end": hi},
                    }
                )
                break
    return [min(choices, key=lambda row: len(row["snippet"]))] if choices else []
