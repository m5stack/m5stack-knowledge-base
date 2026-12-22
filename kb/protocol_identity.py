"""Bind protocol questions to complete identities in one authorized snapshot.

No file reads or global catalog. A shared file contributes only the owner/SKU
pairs it actually declares. A chip name can select a protocol in its own right
only when it is the complete subject of an authorized title.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from itertools import pairwise

from . import catalog, identity


@dataclass(frozen=True, slots=True)
class Target:
    assets: tuple[dict, ...]
    rest: str
    filters: dict
    clarify: bool = False
    title_product: str = ""
    comparison: bool = False


@dataclass(frozen=True, slots=True)
class _Owner:
    asset_id: str
    product: str
    skus: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _Mention:
    start: int
    end: int
    label: str
    owners: frozenset[_Owner]
    kind: str


_FLAGS = re.ASCII | re.IGNORECASE
_SERIES = r"(?:unit|module(?:\d+\.\d+)?|base|hat|stamp|chain|atom(?:ic)?|faces)"
_PREFIX = re.compile(rf"^{_SERIES} ", _FLAGS)
_WRONG_SERIES = re.compile(rf"(?<![\w.+/-]){_SERIES} $", _FLAGS)
_VARIANT = re.compile(
    r"\s*(?:[-+./]\s*[a-z0-9]|\b(?:pro|lite|plus|adv|mini|max|ultra|se)\d*\b|"
    r"v\d+(?:\.\d+)*[a-z]\w*\b|"
    r"(?:增强|专业|迷你|轻量)版)",
    _FLAGS,
)
_JOIN = re.compile(r"和|与|或|还是|及|、|对比|[,，&]|\b(?:and|or|vs)\b", _FLAGS)
_CHOICE = r"(?:或者?|还是|\bor\b)"
_SCANNER = re.compile(r"(?:扫码|读码|二维码|条形?码)(?:识读|扫描)?(?:模块|模组|单元|设备|器|枪|头)")
_SCAN_TITLE = re.compile(r"二维码|条形?码|扫码|(?<!\w)qr[ -]?code\d*\b", _FLAGS)
_FINGER_TITLE = re.compile(r"指纹|\bfinger(?:print)?\d*\b", _FLAGS)
_MODULE_FEATURE = re.compile(r"\b(?P<size>\d+\.\d+)\s*(?:的)?\s*继电器模块", _FLAGS)
_BUS = re.compile(
    r"(?<![\w.+-])(?P<bus>i[23i]c|uart|串口|at|esp[-_ ]?now|can(?:-?fd)?|spi|rs-?(?:232|422|485)|i2s|modbus)"
    r"(?P<port>\d+)?(?![\w+-]|\.\w)",
    _FLAGS,
)
_CHIP = re.compile(
    r"(?<![\w.+/-])(?=[a-z0-9-]{3,36}(?![\w+-]))[a-z][a-z0-9]*\d[a-z0-9]*(?:-[a-z0-9]+)*"
    r"(?![\w+/-]|\.\w)",
    _FLAGS,
)
_NUMBERED = re.compile(r"(?<![\w.+/-])(?=[\w.+/-]{0,63}\d)[a-z][\w.+/-]{1,63}(?![\w.+/-])", _FLAGS)
_ONBOARD = re.compile(r"(?:板载|板上|上|搭载|集成|芯片|器件|用的|使用的|onboard)(?:的)?\s*$", _FLAGS)
_SIGNAL = re.compile(r"(?:gpio|io|uart|pin|led|ch|port|adc|pwm|tim|rgb|p)\d+", _FLAGS)
_FIELD = re.compile(r"(?:寄存器|字段|引脚|\b(?:register|field|pin))\s*:?\s*$", _FLAGS)
_VERSION = r"v?\d+(?:\.\d+)*"
_QUALIFIED = re.compile(
    rf"(?P<kind>硬件|资料|文档|hardware|hw|document|release)\s*(?:版本|版次?|version|rev\.?)?"
    rf"\s*[:为是]?\s*(?P<num>{_VERSION})(?![\w+-]|\.\w)",
    _FLAGS,
)
_REVISION = re.compile(
    r"\s*\)?\s*(?:的\s*)?(?:(?P<tag>版本|version|rev\.?)\s*[:为是]?\s*)?\(?\s*"
    rf"(?P<num>{_VERSION})(?![\w+-]|\.\w)",
    _FLAGS,
)
_BEFORE = re.compile(r"(?<![\w.+/-])(v\d+(?:\.\d+)*)\s*(?:的\s*)?$", _FLAGS)
_ALTERNATIVE = re.compile(rf"\s*(?:{_CHOICE}|和|与|/|、)\s*({_VERSION})(?![\w+-]|\.\w)", _FLAGS)
_FIRMWARE = re.compile(r"\s*\)?\s*(?:版(?:本)?的?)?\s*(?:固件|firmware\b|fw\b)", _FLAGS)
_UNITS = re.compile(r"\s*(?:[μumk]?(?:v|a|hz|s|w)\b|℃|摄氏度|伏|安|毫秒)", _FLAGS)
_NO_MODEL = re.compile(
    r"(?:没|未|不)(?:有)?(?:写|标|记|留|确认|知道|确定|清楚|记得)(?:清楚|具体|是|哪|版本|型号)|系列"
)
_FORM_CHOICE = re.compile(rf"(?<![\w.+/-])({_SERIES})\s*{_CHOICE}\s*({_SERIES})(?![\w.+/-])", _FLAGS)
_UNKNOWN_VARIANT = re.compile(r"(?<=是不是)\s*(mini|lite|plus|pro|ultra)\b", _FLAGS)


def _text(value):
    return identity.normalized(" ".join((value or "").split()))


def _forms(name, phrases):
    """Only join or split at published seams. Never generate SKU spellings."""
    yield _text(name).casefold()
    shape = identity._shape(name)
    if shape and len(shape[0]) >= 4:
        for original, label in phrases.get(shape[0], ()):
            if identity._seams(label, identity._CUT) <= shape[1]:
                yield original


def _abbreviations(name):
    """Missing series, revision or variant can prompt a choice, never select it."""
    full = _text(name)
    stem = re.sub(r"\s+v\d+(?:\.\d+)*$", "", full, flags=_FLAGS)
    for variant in dict.fromkeys((full, stem, stem.partition("-")[0])):
        short = _PREFIX.sub("", variant)
        if len(short) < 3:
            continue
        if variant != full and short != variant:
            yield variant
        if short != full and len(short) >= 4 and re.search(r"\d|[a-z][A-Z]|[ -][A-Z]", short):
            yield short


def _families(name):
    """Omitted variants can only prompt the reader to choose a model."""
    model = _PREFIX.sub("", _text(name))
    for piece in re.split(r"\s+|[-/]", model):
        if len(piece) >= 4 and piece.casefold() not in {"unit", "module", "plus", "lite", "mini"}:
            yield piece
            if stem := re.match(r"[A-Z][a-z]{3,}(?=[A-Z0-9])", piece):
                yield stem[0]
            if base := re.fullmatch(r"([a-zA-Z]{4,})\d+", piece):
                yield base[1]


def _mentions(rows, text):
    phrases = identity._phrases(text)
    names, aliases, codes, brief = (defaultdict(set) for _ in range(4))
    family = _NO_MODEL.search(text)
    for row in rows:
        title = _subject(row)
        for source in row.get("protocol_sources") or (row,):
            if not (name := source.get("product")):
                continue
            owner = _Owner(row["asset_id"], name, tuple(catalog._skus(source)))
            for spelling in _forms(name, phrases):
                names[spelling].add(owner)
            if name.endswith(" Keyboard"):
                names[_text(name[:-8] + "键盘").casefold()].add(owner)
                names[_text(name[:-9] + "键盘").casefold()].add(owner)
            if (
                name.startswith("Module")
                and (abbrev := _PREFIX.sub("", name)) != name
                and re.fullmatch(r"[A-Z0-9]{3,12}", abbrev)
            ):
                for spacer in ("", " "):
                    brief[abbrev.casefold() + spacer + "模块"].add(owner)
            if name.startswith("Atomic ") and name.endswith(" Base"):
                brief[_text(name[:-5]).casefold()].add(owner)
            for code in owner.skus:
                codes[_text(code).casefold()].add(owner)
            # Allow a complete model with the series at the end in a
            # standalone title, never a chip name or a bare series word.
            if (
                not row.get("protocol_sources")
                and re.search(rf" {_SERIES}(?: v\d+(?:\.\d+)*)?$", title, _FLAGS)
                and title[0].isascii()
            ):
                names[title.casefold()].add(owner)
            for alias in source.get("aliases") or ():
                aliases[_text(alias).casefold()].add(owner)
            for short in _abbreviations(name):
                for spelling in _forms(short, phrases):
                    brief[spelling].add(owner)
            if family:
                for short in _families(name):
                    brief[short.casefold()].add(owner)
    # Canonical names take precedence over conflicting aliases. The same SKU
    # may still be bound to more than one document or more than one owner.
    for label in aliases.keys() & brief.keys():
        # A convenient short alias cannot certify an omitted revision.
        brief[label].update(aliases.pop(label))
    labels = {**brief, **aliases, **names, **codes}
    for start, end, label in catalog._word_spans(text, labels):
        if _FIELD.search(text[:start]):
            continue
        kind = "sku" if label in codes else "name" if label in names or label in aliases else "brief"
        yield _Mention(start, end, label, frozenset(labels[label]), kind)


def _buses(text, *, title=False):
    for match in _BUS.finditer(text):
        word = match["bus"]
        bus = re.sub(r"[-_ ]", "", word.upper())
        if not title:
            # Do not remove AT+ commands, English prepositions, or an interface
            # named inside a command payload (e.g. Set I2C Address).
            if (
                bus == "AT"
                and word != "AT"
                and not re.match(
                    r"\s*(?:命令|指令|协议|commands?|protocols?)", text[match.end() :], _FLAGS
                )
            ):
                continue
            if (
                bus == "CAN"
                and word != "CAN"
                and not re.match(r"\s*(?:总线|协议|bus|protocols?)", text[match.end() :], _FLAGS)
            ):
                continue
            # Reporting lack of a physical connection does not select a bus.
            if re.search(r"(?:没(?:有)?|未|不曾)(?:连(?:接)?|接入|打开)\s*$", text[: match.start()]):
                continue
            if re.search(r"(?:下游接|接上|外接)\s*$", text[: match.start()]) and re.match(
                r"\s*(?:从机|设备|就读|就写)", text[match.end() :]
            ):
                continue
            if re.search(
                r"(?:\b(?:set|get|read|write|change)\s+|(?:连接|下游|外接)设备的?\s*)$",
                text[: match.start()],
                _FLAGS,
            ) and re.match(r"\s*(?:地址|address\b)", text[match.end() :], _FLAGS):
                continue
        yield match, {"串口": "UART", "IIC": "I2C"}.get(bus, bus)


def _transport(row):
    title = _text(row.get("title"))
    filename = row.get("filename") or (row.get("path") or "").rsplit("/", 1)[-1]
    stem = _text(filename).rsplit(".", 1)[0]
    listed = {b for _, b in _buses(title, title=True)}
    named = {b for m, b in _buses(stem, title=True) if m[0] == stem}
    return listed & named if listed and named else listed or named


def _subject(row):
    title = catalog._BRAND.sub("", _text(row.get("title"))).strip()
    stop = next((m.start() for m, _ in _buses(title, title=True)), len(title))
    return re.split(r"协议|控制|通[信讯]协议|\bprotocol\b", title[:stop], maxsplit=1, flags=_FLAGS)[
        0
    ].strip()


def _chip_names(row):
    subject = _subject(row).casefold()
    if _CHIP.fullmatch(subject):
        return {subject}
    names = [_text(s.get("product")).casefold() for s in row.get("protocol_sources") or (row,)]
    rest = catalog._without(subject, catalog._word_spans(subject, names))
    return {word for word in _CHIP.findall(rest) if not re.fullmatch(_VERSION, word)}


def _standalone(rows, text):
    titles = defaultdict(set)
    for key, row in rows.items():
        subject = _subject(row).casefold()
        if _CHIP.fullmatch(subject) and not re.fullmatch(_VERSION, subject):
            titles[subject].add(_Owner(key, "", ()))
    spans = catalog._word_spans(text, titles)
    if len(spans) == 1:
        start, end, label = spans[0]
        # An unknown host cannot be erased by an otherwise exact chip title.
        lead = catalog._BRAND.sub("", text[:start])
        if re.search(rf"(?<![\w.+/-]){_SERIES}\s+[a-z0-9]", lead, _FLAGS) or (
            re.search(r"[a-z0-9]", lead) and (_ONBOARD.search(lead) or lead.rstrip().endswith("的"))
        ):
            return None
        return _Mention(start, end, label, frozenset(titles[label]), "chip")


def _parts(rows, owners, rest):
    chips = {o.asset_id: _chip_names(rows[o.asset_id]) for o in owners}
    for token in _NUMBERED.finditer(rest.casefold()):
        code = token[0].rstrip(".")
        lead, tail = rest[: token.start()], rest[token.end() :]
        if (
            _FIELD.search(lead)
            or (_BUS.fullmatch(code) and re.search(r"(?:接上|外接)\s*$", lead))
            or _SIGNAL.fullmatch(code)
            or re.fullmatch(_VERSION, code)
            or _FIRMWARE.match(tail)
            or code.startswith("at+")
            or ("_" in code and not re.match(r"[a-z]\d{3}_", code))
        ):
            continue
        if any(code in c for c in chips.values()):
            owners = {o for o in owners if code in chips[o.asset_id]}
        elif (
            _ONBOARD.search(lead)
            or _WRONG_SERIES.search(lead)
            or (
                re.fullmatch(r"[a-z]\d{3}[\w.+/-]*", code)
                and not (re.fullmatch(r"x\d+", code) and lead.strip())
            )
            or re.search(r"(?:\bsku|型号)\s*:?\s*$", lead, _FLAGS)
            or (
                not lead.strip(" 的(")
                and (
                    any(chips.values())
                    or re.match(r"\s*\)?\s*的?\s*(?:地址|协议|芯片|控制协议|protocol\b)", tail, _FLAGS)
                )
            )
        ):
            return set()
    return owners


def _hosts(rows, hits, text):
    common = set.intersection(*(set(hit.owners) for hit in hits))
    if common:
        # The other option might have been outside this authorized view.
        # Only refer to visible alternatives, even when just one remains.
        choice = any(
            re.search(rf"{_CHOICE}\s*$", text[: h.start], _FLAGS)
            or re.match(rf"\s*{_CHOICE}\s*[a-z0-9]", text[h.end :], _FLAGS)
            for h in hits
        )
        return common, hits, choice
    if any(_JOIN.search(text[left.end : right.start]) for left, right in pairwise(hits)):
        return set.union(*(set(hit.owners) for hit in hits)), hits, True
    # A device plus a separately catalogued peripheral is valid only when
    # that file names both sources and its complete subject is the peripheral.
    if len(hits) == 2 and hits[1].kind == "name" and _CHIP.fullmatch(hits[1].label):
        titled = {
            o.asset_id
            for o in hits[1].owners
            if _subject(rows[o.asset_id]).casefold() == _text(o.product).casefold()
        }
        return {o for o in hits[0].owners if o.asset_id in titled}, hits[:1], False
    return set(), hits, False


def _versions(rows, owners, text, hits):
    """Keep firmware and body conditions intact. Match typed revisions literally."""
    versions = defaultdict(set)
    choices = set()

    def require(field, number, tail):
        versions[field].add(number)
        if other := _ALTERNATIVE.match(tail):
            choices.add(field)
            versions[field].add(other[1])

    for match in _QUALIFIED.finditer(text):
        hardware = match["kind"].casefold() in {"硬件", "hardware", "hw"}
        require("hardware_version" if hardware else "version", match["num"], text[match.end() :])
    for hit in hits:
        lead = text[: hit.start]
        if (match := _BEFORE.search(lead)) and not re.search(
            r"(?:硬件|资料|文档|固件|firmware|hardware|document|hw|fw)\s*(?:版本|版|version)?\s*:?\s*$",
            lead[: match.start()],
            _FLAGS,
        ):
            versions["hardware_version"].add(match[1])
        tail = text[hit.end :]
        if match := _REVISION.match(tail):
            after = tail[match.end() :]
            if (match["tag"] or not match["num"].isdecimal()) and not (
                _FIRMWARE.match(after) or _UNITS.match(after)
            ):
                require("hardware_version", match["num"], after)
    filters = {}
    for field, numbers in versions.items():
        if len(numbers) > 1 and field not in choices:
            return set(), {}, False
        matched = set()
        for owner in owners:
            row = rows[owner.asset_id]
            value = row.get(field)
            if not value and field == "hardware_version":
                value = m[1] if (m := re.search(r"\s(v\d+(?:\.\d+)*)$", owner.product, _FLAGS)) else ""
            if not value and field == "version":
                value = next(
                    (
                        m["num"]
                        for m in _QUALIFIED.finditer(_text(row.get("title")))
                        if m["kind"] in {"文档", "资料"}
                    ),
                    "",
                )
            if value and any(catalog._equal(field, value, number) for number in numbers):
                matched.add(owner)
        owners = matched
        values = {rows[o.asset_id].get(field) for o in owners}
        if field not in choices and len(values) == 1 and (value := values.pop()):
            filters[field] = value
    return owners, filters, bool(choices)


def _without_metadata(text):
    # _versions has already checked these selectors against the visible
    # metadata. Firmware versions and numerical body conditions stay intact.
    spans = []
    for item in _QUALIFIED.finditer(text):
        end = item.end()
        if other := _ALTERNATIVE.match(text[end:]):
            end += other.end()
        spans.append((item.start(), end, item["num"]))
    return catalog._without(text, spans)


def _variants(rows, name):
    """A complete base name with an explicit uncertainty marker can span variants."""
    for key, row in rows.items():
        for source in row.get("protocol_sources") or (row,):
            product = source.get("product")
            model = _text(product).casefold()
            if model.startswith(name) and re.fullmatch(
                r"[ -](?:v\d+(?:\.\d+)*|pro|lite|plus|mini|max|ultra|adv|se)",
                model[len(name) :],
                _FLAGS,
            ):
                yield _Owner(key, product, tuple(catalog._skus(source)))


def _title_product(rows, hits, owners, text):
    """The entire published suffix, with only the form factor omitted.

    A contextual excerpt can display this exact candidate name. A shortened
    revision, derived alias or shared source still needs an explicit choice.
    """
    if (
        len(owners) != 1
        or len(hits) != 1
        or hits[0].kind != "brief"
        or len(hits[0].owners) != 1
        or _NO_MODEL.search(text)
        or _FORM_CHOICE.search(text)
    ):
        return ""
    owner = next(iter(owners))
    row = rows[owner.asset_id]
    if row.get("protocol_sources") or row.get("hardware_version"):
        return ""
    name = _text(owner.product)
    subject = re.sub(r"\([a-zA-Z]{4,24}\)$", "", _subject(row)).strip()
    if subject.casefold() != name.casefold() or any(_variants(rows, name.casefold())):
        return ""
    label = _PREFIX.sub("", name).casefold()
    return owner.product if label == hits[0].label and label != name.casefold() else ""


def _comparison(hits, owners, text):
    """Only compare explicitly requested subjects if both bindings survived."""
    return bool(
        len(hits) == 2
        and len(owners) == 2
        and hits[0].owners.isdisjoint(hits[1].owners)
        and all(len(hit.owners & owners) == 1 for hit in hits)
        and not re.search(r"还是|或者?|没确认|记不清|不知道|不确定", text)
        and re.search(r"对比|分别|两版各|也一样|会打架|会冲突|各自", text)
    )


def resolve(assets, q: str) -> Target | None:
    """Resolve only the authorized, filtered, current protocol documents supplied."""
    if not isinstance(q, str) or not 1 <= len(q) <= 2048:
        return None
    rows = {
        a["asset_id"]: a
        for a in assets
        if a.get("collection", "product-protocols") == "product-protocols"
    }
    text = _text(q)
    folded = text.casefold()
    if not rows or len(text) != len(folded):
        return None
    mentions = list(_mentions(rows.values(), folded))
    hits = [h for h in mentions if h.kind != "brief"]
    clarify = False
    if hits:
        if len(mentions) > len(hits) and any(
            re.search(
                r"和|与|或|还是|对比|一样|也|同时", text[a.end : b.start] + text[b.end : b.end + 16]
            )
            for a, b in pairwise(mentions)
        ):
            hits = mentions
        owners, hits, clarify = _hosts(rows, hits, text)
        if len(hits) == 1 and hits[0].kind == "name" and _NO_MODEL.search(text):
            owners |= set(_variants(rows, hits[0].label))
            clarify = True
        if not clarify and any(h.kind == "brief" and h.owners.isdisjoint(owners) for h in mentions):
            return None
    elif mentions:
        hits = mentions
        owners = set.union(*(set(hit.owners) for hit in hits))
        clarify = True
    elif chip := _standalone(rows, folded):
        owners, hits = set(chip.owners), [chip]
    elif _SCANNER.search(text):
        owners = {
            _Owner(k, "", ()) for k, row in rows.items() if _SCAN_TITLE.search(row.get("title", ""))
        }
        clarify = True
    elif re.search(r"指纹\s*(?:unit\b|模块|模组|识别器)", text, _FLAGS):
        owners = {
            _Owner(k, "", ()) for k, row in rows.items() if _FINGER_TITLE.search(row.get("title", ""))
        }
        clarify = True
        text = re.sub(r"指纹\s*unit\b", "指纹", text, flags=_FLAGS)
    elif equipment := _MODULE_FEATURE.search(text):
        owners = {
            _Owner(k, "", ())
            for k, row in rows.items()
            if re.search(
                rf"\bmodule{re.escape(equipment['size'])}\s+\d+relay\b", row.get("title", ""), _FLAGS
            )
        }
        clarify = True
    else:
        return None
    if not owners or any(
        _WRONG_SERIES.search(text[: h.start]) or _VARIANT.match(text[h.end :]) for h in hits
    ):
        return None
    owners, filters, versions = _versions(rows, owners, text, hits)
    clarify |= versions
    rest = catalog._without(text, [(h.start, h.end, h.label) for h in hits if h.kind != "chip"])
    rest = catalog._BRAND.sub(" ", _without_metadata(rest))
    if clarify and len(hits) > 1:
        # A processor printed as a parenthetical qualifier of one model
        # isn't a required keyword in the other model's document.
        for hit in hits:
            for o in hit.owners & owners:
                heading = _text(rows[o.asset_id].get("title"))
                for label in re.findall(r"\(([A-Za-z]{4,24})\)", heading):
                    if re.match(rf"\s*的?\s*{re.escape(label)}\b", text[hit.end :], _FLAGS):
                        rest = re.sub(rf"\b{re.escape(label)}\b", " ", rest, flags=_FLAGS)
    if choice := _FORM_CHOICE.search(rest):
        series = {choice[1].casefold(), choice[2].casefold()}
        owners = {o for o in owners if o.product.split(" ")[0].casefold() in series}
        clarify = True
        rest = rest[: choice.start()] + " " + rest[choice.end() :]
    if (
        clarify
        and (variant := _UNKNOWN_VARIANT.search(rest))
        and any(variant[1].casefold() in _text(o.product).casefold().split() for o in owners)
    ):
        rest = rest[: variant.start()] + " " + rest[variant.end() :]
    buses = list(_buses(rest))
    requested = {bus for _, bus in buses}
    if requested:
        options = {o.asset_id: _transport(rows[o.asset_id]) for o in owners}
        if not requested <= set().union(*options.values()):
            return None
        owners = {o for o in owners if options[o.asset_id] & requested}
        clarify |= len(requested) > 1
        rest = catalog._without(rest, [(m.start(), m.end(), b) for m, b in buses if not m["port"]])
    owners = _parts(rows, owners, rest)
    if not owners:
        return None
    codes = {h.label for h in hits if h.kind == "sku"}
    if len(codes) > 1 and not clarify:
        return None
    if not clarify:
        products = {o.product for o in owners if o.product}
        if len(products) == 1:
            filters["product"] = next(iter(products))
        if codes:
            filters["sku"] = next(c for o in owners for c in o.skus if _text(c).casefold() in codes)
    chosen = tuple(rows[k] for k in sorted({o.asset_id for o in owners}))
    rest = " ".join(re.sub(r"\(\s*\)", " ", rest).split())
    return Target(
        chosen,
        rest,
        filters,
        clarify or len(owners) > 1,
        _title_product(rows, hits, owners, text),
        _comparison(hits, owners, text),
    )
