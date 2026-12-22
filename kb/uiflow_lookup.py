"""Resolve a spoken operation on a named UIFlow class without widening its scope."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from functools import lru_cache
from itertools import groupby

from . import uiflow_terms as terms
from .parsers import PARSER_VERSION
from .parsers_facts import fold
from .uiflow_methods import _EXCLUDE, _HEADING, _WIDGET, _WIDGETS, MethodFocus

_NAME = re.compile(r"[a-z0-9]+(?:[_.+-][a-z0-9]+)*\+*", re.ASCII)
_ACCESSORIES = {"unit", "module", "hat", "base", "cap", "chain", "stamp"}
_EXTENSION = re.compile(
    r"\b(?:unit|module|hat|base|cap|chain|stamp)\b|(?<=[a-z0-9])(?:unit|module|hat|base|cap|chain)\b"
    r"|\b(?:unit|module|hat|base|cap|chain|stamp)(?=[a-z0-9_])",
    re.ASCII,
)
_BLOCK = re.compile(
    r"文件|引导|入门|安装|教程|文档中心|操作系统|接线|适配|型号|量程|耗电|供电|功耗|规格|价格|"
    r"数据表|说明书|使用说明|上手|用途|有什么用|工程|例子|画册|尺寸图|实物图|配图|产品图|下载|示例|"
    r"服务(?:端|器)?(?:的)?(?:地址|端口|网址|链接)|"
    r"普通版|标准版|加强版|旧版|新版|增强版|专业版|改进版|"
    r"\b(?:examples?|files?|support|supported|installation|downloads?|tutorials?|schematics?)\b|"
    r"\.[a-z_]\w*\s*\(|\.(?:pdf|step|stp|dwg|png|gif|jpg|webp|zip|json|bin|h|cpp)\b",
    re.ASCII,
)
_UI = re.compile(r"\b(?:m5ui|lvgl)\b", re.ASCII)
_WIDGET_NAMES = (
    ("buttonmatrix", re.compile("按钮矩阵|按键矩阵")),
    ("tabview", re.compile("标签页|选项卡")),
    ("keyboard", re.compile("键盘")),
    ("led", re.compile("指示灯")),
    ("line", re.compile("折线|线条")),
    ("list", re.compile("列表")),
    ("menu", re.compile("菜单")),
    ("msgbox", re.compile("消息框|弹窗")),
    ("page", re.compile("页面")),
    ("scale", re.compile("刻度")),
    ("spinbox", re.compile("微调框")),
    ("spinner", re.compile("加载动画")),
    ("win", re.compile("窗口")),
)
_CONTROLS = {name for name, _ in (*_WIDGETS, *_WIDGET_NAMES)}


def intent(text):
    """Only mixed-language questions with a name and an operation are eligible."""
    if not 2 <= len(text) <= 180 or not re.search(r"[\u3400-\u9fff]", text):
        return False
    text = fold(text)
    safe = text.replace("服务器", "").replace("服务端", "").replace("固件版本", "")
    if (
        _BLOCK.search(text)
        or _EXCLUDE.search(safe)
        or (re.search("开机|关机", text) and not component(text))
    ):
        return False
    return bool(terms.asked(text) and re.search(r"[a-z][\w.+-]+", text, re.ASCII))


def component(text):
    return bool(_EXTENSION.search(fold(text)))


def _compact(value):
    return re.sub(r"[-_ ()]", "", value)


@lru_cache(maxsize=1024)
def _titles(family, subject):
    # Only a pure normalization of a title, never its visibility, contents or
    # associated asset. Every request still starts at the current permission set.
    value = re.split(r"\s+--+|\s+·", fold(subject))[0].removeprefix("class ")
    label = _compact(value)
    names = {label}
    if family in _ACCESSORIES:
        if label.endswith(family):
            names.add(family + label.removesuffix(family))
        if label.startswith(family):
            names.add(label.removeprefix(family) + family)
    if family == "hardware":
        names.add("m5." + label)
    return frozenset(names)


def _widget(text):
    if (
        not _UI.search(text)
        or re.search(r"\bm5(?!ui\b)\w+", text, re.ASCII)
        or _CONTROLS.intersection(_NAME.findall(text))
    ):
        return text
    # Treat one explicitly named control as the subject. Its properties
    # still have to be proved by that control's own reference.
    labels = [
        (m.start(), -len(m[0]), item, m.end())
        for item, pat in (*_WIDGETS, *_WIDGET_NAMES)
        if (m := pat.search(text))
    ]
    if not labels:
        return text
    start, _, name, end = min(labels)
    if re.search(r"和|与|、|以及", text) and len(labels) > 1:
        return text
    return text[:start] + " m5" + name + " " + text[end:]


def _spans(text):
    # Preserve complete contiguous names. Unknown versions and extra labels
    # remain in the question; no prefix or fuzzy substring is an identity.
    parts = list(_NAME.finditer(text))
    for i, a in enumerate(parts):
        for b in parts[i : i + 7]:
            value = text[a.start() : b.end()]
            if re.search(r"[^a-z0-9 .+_()的-]", value):
                break
            yield _compact(value.replace("的", "")), a.start(), b.end()


def _by_class(db, allowed, text, min_length):
    """For names different from the page's title, require the actual class in a heading."""
    names = {
        m[0]
        for m in _NAME.finditer(text)
        if len(_compact(m[0])) > min_length and re.fullmatch(r"[a-z][\w.]{2,64}", m[0], re.ASCII)
    }
    names -= {"uiflow", "api", "m5ui", "micropython", "m5stack", "lvgl", *_ACCESSORIES}
    if not 1 <= len(names) <= 4:
        return []
    tokens = {re.sub(r"[._]+", " ", word) for word in names}
    expr = "heading : (" + " OR ".join('"' + v + '"' for v in sorted(tokens)) + ")"
    rows = db.execute(
        """SELECT c.asset_id, c.heading FROM chunks_fts
           JOIN chunks c ON c.id=chunks_fts.rowid JOIN extracted e ON c.asset_id=e.asset_id
           WHERE chunks_fts MATCH ? AND c.asset_id IN (SELECT value FROM json_each(?))
             AND e.parser=? AND c.snippet GLOB '### *' LIMIT 513""",
        (expr, json.dumps(list(allowed)), PARSER_VERSION),
    ).fetchall()
    if len(rows) > 512:
        return []
    hits = set()
    for row in rows:
        m = _HEADING.match(row["heading"])
        if m and m[1] and (owner := fold(m[1])) in names:
            hits.add((row["asset_id"], owner))
    return sorted(hits)


def _targets(db, assets, text):
    names = {v: (start, end) for v, start, end in _spans(text)}
    widget = _WIDGET.search(text)
    allowed = {
        sid: a
        for sid, a in assets.items()
        if a.get("collection") == "uiflow2-docs"
        and a.get("role") == "api_reference"
        and (not widget or a.get("family") == "m5ui")
    }
    by_title = defaultdict(list)
    for sid, a in allowed.items():
        labels = _titles(a.get("family"), a.get("subject"))
        if a.get("family") == "m5ui" and _UI.search(text):
            labels |= {name.removeprefix("m5") for name in labels}
        for name in labels:
            if name in names and name not in {"m5ui", "lvgl", "widgets"}:
                by_title[name].append(sid)

    def without(name):
        start, end = names[name]
        return re.sub(r"\bclass\s+$", "", text[:start], flags=re.ASCII) + " " + text[end:]

    # A bus in the question can also be the title of an unrelated hardware
    # page. Give a longer, explicitly declared class the chance to disambiguate.
    best = max(map(len, by_title), default=0)
    result = []
    for sid, owner in _by_class(db, allowed, text, best):
        result.append((sid, owner, without(_compact(owner))))
    if result:
        return result
    winners = [n for n in by_title if len(n) == best]
    if len(winners) != 1:
        return []
    name = winners[0]
    return [(sid, "", without(name)) for sid in by_title[name]]


def _declared_driver(asset, rows):
    """One published product page can use a differently named driver.

    Never export that association as a new searchable product alias. Require
    the exact page title, one declared owner, and either a constructor or
    identical title words and numbers within this page.
    """
    family = asset.get("family")
    if family not in _ACCESSORIES:
        return ""
    title = re.split(r"\s+·", asset.get("subject") or "")[0]
    headings = [r["heading"] for r in rows if r["snippet"].startswith("# ")]
    if len(headings) != 1:
        return ""
    translated = asset.get("locale") == "zh_CN" and headings[0].endswith(" · 中文译文摘录")
    if fold(headings[0].removesuffix(" · 中文译文摘录") if translated else headings[0]) != fold(title):
        return ""
    owners = {
        m[1]
        for r in rows
        if r["snippet"].startswith("### ") and (m := _HEADING.match(r["heading"])) and m[1]
    }
    if len(owners) != 1:
        return ""
    owner = owners.pop()
    labels = {r["heading"] for r in rows if r["snippet"].startswith("## ")}
    if any(label.startswith("class ") and label != "class " + owner for label in labels):
        return ""
    # Only compare the source page and its own class spelling. Never use
    # this normalization to match a requested hardware version.
    title = re.sub(r"(?i)(v\d+)\.0\b", r"\1", title)
    actual, requested = terms.name_parts(owner), terms.name_parts(title)
    if {owner, "class " + owner}.intersection(labels) and sorted(actual) == sorted(requested):
        return owner
    if (not translated and "class " + owner not in labels) or family not in actual:
        return ""
    editions = {"pro", "plus", "mini", "adv", "lite", "max", "+"}
    if set(actual) & editions != set(requested) & editions:
        return ""
    common = (set(actual) & set(requested)) - editions - _ACCESSORIES
    if not any(part.isalpha() and len(part) >= 3 for part in common):
        return ""
    model = re.findall(r"\d+", re.sub(r"(?<=\d)\.(?=\d)", "", title))
    if model and model != re.findall(r"\d+", owner):
        return ""
    if bool(re.search(r"v\d", owner, re.IGNORECASE)) != bool(re.search(r"v\d", title, re.IGNORECASE)):
        return ""
    constructors = {
        m[1]
        for r in rows
        if r["snippet"].startswith("### ")
        and (m := re.match(r"^(?:说明 · )?class (\w+)\(", r["heading"], re.ASCII))
    }
    if constructors == {owner}:
        return owner
    return ""


def _scope(owner, asset, named, rest, classes, intro):
    """A product heading licenses that product only, not a similarly named class."""
    aliases = _titles(asset.get("family"), asset.get("subject"))
    family = asset.get("family")
    if family == "m5ui" and _compact(fold(owner)) not in aliases:
        return None
    if named:
        if family in _ACCESSORIES and _compact(named) not in aliases:
            # A shared driver named in the Pro manual is not evidence that the
            # ordinary board supports its features, or conversely.
            editions = rf"(?:pro|lite|plus|mini|adv|v\d+(?:\.\d+)*)(?=(?:{family})?$)"
            for name in aliases:
                if (
                    re.sub(editions, "", name) == _compact(named)
                    or re.sub(editions, "", _compact(named)) == name
                ):
                    return None
        return rest if fold(owner) == named else None
    spans = {name: (start, end) for name, start, end in _spans(rest)}
    if (label := _compact(fold(owner))) in spans:
        start, end = spans[label]
        return rest[:start] + " " + rest[end:]
    if family not in _ACCESSORIES:
        return rest
    if label in aliases or label.removesuffix(family) in aliases:
        return rest
    # A versioned heading may document an unversioned class; only this
    # exact version can use it. Never derive another product from its name.
    for name in aliases:
        if re.sub(r"v\d+(?:\.\d+)*", "", name) == label:
            return rest
    if label in classes and len(classes) == 1 and label.startswith(family):
        title_words = set(_NAME.findall(fold(asset["subject"])))
        for paragraph in intro.splitlines():
            introduction = _NAME.findall(paragraph)
            if introduction and introduction[0] == label and title_words <= set(introduction[1:]):
                return rest
    if label.endswith(family) and label in {name for name, _, _ in _spans(intro)}:
        return rest
    return None


def _declarations(db, sid, asset, named, rest):
    rows = db.execute(
        """SELECT c.heading, c.line_start, substr(c.snippet,1,384) AS snippet
           FROM chunks c JOIN extracted e USING(asset_id)
           WHERE c.asset_id=? AND e.parser=? ORDER BY c.line_start LIMIT 1025""",
        (sid, PARSER_VERSION),
    ).fetchall()
    if len(rows) > 1024:
        return
    intro = "\n".join(
        fold(r["snippet"])
        for r in rows[:10]
        if r["line_start"] <= 10 and not r["snippet"].startswith(("#", "- ", "|"))
    )[:500]
    classes = {
        _compact(fold(m[1])) for r in rows if (m := re.match(r"^class (\w+)\b", r["heading"], re.ASCII))
    }
    driver = "" if named else _declared_driver(asset, rows)
    needs = {}
    for heading, section in groupby(rows, key=lambda r: r["heading"]):
        title, *body = section
        if not title["snippet"].startswith("### ") or not (decl := _HEADING.match(heading)):
            continue
        owner, leaf = decl.groups()
        if leaf.startswith("_") or leaf.isupper() or leaf.istitle():
            continue
        if not owner:
            if named or asset.get("family") not in {"software", "system"} or "(" not in heading:
                continue
            owner = ""
        if owner not in needs:
            question = _scope(owner, asset, named, rest, classes, intro)
            if question is None and driver and owner == driver:
                question = rest
            needs[owner] = terms.need(question) if question is not None else None
        if not (need := needs[owner]):
            continue
        # A heading without an intervening blank line shares its chunk
        # with the explanation. Do not choose a later parameter or example.
        inline = title["snippet"].partition("\n")[2].strip()
        if inline:
            explanation, prose = title, inline
        else:
            explanation = next(
                (r for r in body if not r["snippet"].startswith(("#", "- ", ">", "```"))), None
            )
            prose = explanation["snippet"] if explanation else ""
        strength = None
        if not re.search(r"placeholder|not implemented|not supported|不支持|未实现", fold(prose)):
            strength = terms.score(need, leaf, prose, owner, intro)
        yield strength, (owner + "." if owner else "") + leaf, title, explanation


def bind(db, assets, text):
    """Search only the authorized current page(s), abstaining on ties."""
    missing = MethodFocus({}, "", {})
    plain = _widget(fold(text))
    targets = _targets(db, assets, plain)
    if not targets:
        if re.search(r"\b[a-z_]\w*\.[a-z_]\w*", plain, re.ASCII):
            return None
        return missing
    if len(targets) > 6:
        return missing
    hits = defaultdict(list)
    # A class can have separate pages for additional methods. Conversely,
    # conflicting descriptions of the same method in independent references
    # cannot be resolved just by accepting whichever prose scored higher.
    sources = defaultdict(set)
    for sid, named, rest in targets:
        a = assets[sid]
        source = a.get("source_rev"), a.get("path_in_repo") or (a.get("family"), a.get("subject"))
        for weight, method, title, desc in _declarations(db, sid, a, named, rest):
            sources[method].add((source, title["line_start"] if a.get("path_in_repo") else None))
            if weight is not None:
                hits[method].append((weight, sid, title, desc))
    if not hits:
        return missing
    best = {name: max(v[0] for v in evidence) for name, evidence in hits.items()}
    strongest = max(best.values())
    selected = [name for name, s in best.items() if s == strongest]
    if len(selected) != 1:
        return missing
    method = selected[0]
    evidence = hits[method]
    coverage = max(weight[-1] for weight, _, _, _ in evidence)
    if len({assets[sid].get("locale") for _, sid, _, _ in evidence}) != len(evidence):
        return missing
    if len(sources[method]) != 1:
        return missing
    pages, rows = {}, {}
    for weight, sid, title, desc in evidence:
        pages[sid] = a = assets[sid]
        for row in (title, desc):
            if row is not None:
                rows[sid, row["line_start"]] = (
                    row is not desc,
                    weight[-1] != coverage,
                    a.get("locale") != "zh_CN",
                    weight != best[method],
                )
    return MethodFocus(pages, method, rows)
