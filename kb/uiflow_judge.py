"""One optional UIFlow2 method lead, backed by a verified, visible declaration."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

from . import knowledge, titles, uiflow_lookup, uiflow_review, uiflow_terms
from .models import MAX_CANDIDATES
from .originals import verified_bytes

# Exact source labels emitted for non-screened reference pages. A newly
# introduced transformation needs review before its text can leave the site.
_SOURCES = frozenset(
    "UIFlow2 programming guide / " + suffix
    for suffix in (
        "Git",
        "class-qualified Markdown",
        "RST to Markdown",
        "additional RST declarations",
    )
)
_MARKER = re.compile(r"(?<![\w.+-])uiflow\s*2(?:\.0)?(?![\w.+-])", re.ASCII | re.IGNORECASE)
_EXCLUDE = re.compile(
    r"[_/\\@<>{}\[\]()=+#\x60]|[\w]\.\w|\b(?:pro|plus|mini|lite|adv|version|release|"
    r"board|gpio|pin|instead|except|without|not|after|before|only|both|and then|simultaneously)\b"
    r"|版本|系列|引脚|同时|然后|之后|之前|不要|不能|不支持|除了|不是|仅限|指定|只要|以前|上次|上周",
    re.ASCII | re.IGNORECASE,
)
_COMMON = frozenset(
    {"how", "can", "i", "in", "which", "what", "the", "from", "to", "do", "method", "function", "a"}
)

# Automatic egress is narrower than an explicit semantic request. Require a
# single read question and account for every word, including any text that
# local matching might discard as an unknown name or a condition.
_READ = re.compile(
    r"(?:请问\s*)?(?:用\s*|在\s*|使用\s*)?(?:类\s*)?"
    r"(?:怎么|怎样|如何|(?:哪个|什么|哪种)(?:方法|函数|接口|api)(?:可以|能)?)\s*"
    r"(?:拿到?|获得|得到|取得|获取|读[取出]?|查[询看出]?|检查|扫描|搜寻|列出|返回|检测)"
    r"|(?:(?:in|using)\s+)?(?:how (?:do i|can i|to)|(?:which|what) (?:method|api|function)) "
    r"(?:gets?|reads?|returns?|retrieves?|finds?|lists?|scans?|checks?)\b",
    re.ASCII,
)
_OBJECT = re.compile(
    r"的|上|所有|全部|应答|响应|设备|总线|地址|列表|寄存器|按键|按钮|开关|状态|电池|电量|充电|"
    r"供电|电压|电流|功率|温度|湿度|气压|压力|光照|照度|环境|周围|距离|传感器|测量|读数|"
    r"陀螺仪|加速度|角速度|磁场|角度|方向|速度|转速|旋钮|编码器|计数|电机|"
    r"屏幕|显示屏|亮度|背光|颜色|音量|缓冲区|长度|数据|数值|值|"
    r"\b(?:the|a|of|on|from|all|responding|devices?|bus|address(?:es)?|list|registers?|buttons?|"
    r"switch|status|state|battery|charge|level|power|voltage|current|temperature|humidity|pressure|"
    r"light|lux|ambient|distance|sensor|measurements?|readings?|gyroscope|acceleration|angle|speed|"
    r"encoder|count|motor|screen|display|brightness|backlight|colou?r|volume|buffer|length|data|value)\b",
    re.ASCII,
)


def _automatic_fields(question, owner, rest):
    if question.count(owner) != 1 or uiflow_lookup.qualifiers(rest):
        return frozenset()
    text = " ".join(rest.casefold().split()).removesuffix("?").removesuffix("？")
    action = _READ.match(text)
    if not action:
        return frozenset()
    obj = text[action.end() :].strip()
    if _OBJECT.sub("", obj).strip():
        return frozenset()
    generic = {"all", "on", "the", "a", "of", "from", "list", "value", "responding", "response"}
    return uiflow_terms.words(obj.replace("addresses", "address")) - generic


@dataclass(frozen=True)
class Choice:
    heading: str
    snippet: str
    first: int
    last: int
    text: str

    @property
    def method(self):
        return self.heading.split("(", 1)[0].split(".", 1)[1]

    @property
    def command(self):
        return uiflow_terms._command(self.method, self.snippet.partition("\n")[2].strip())

    def supports_read(self, fields):
        # Require an object in this declaration's own words, never its owner.
        prose = self.snippet.partition("\n")[2].casefold().replace("addresses", "address")
        terms = uiflow_terms.words_in_name(self.method) | uiflow_terms.words(prose)
        return self.command in {"get", "scan"} and bool(fields & terms)


def public_question(q):
    """Remove only a stand-alone platform token, never a name like UIFlow2-coder."""
    text, count = _MARKER.subn(" ", q)
    return text.strip() if count == 1 and len(q) <= 180 and not _EXCLUDE.search(text) else ""


def _target(idx, scoped, rest):
    if not re.search(
        r"[?？]|如何|怎么|哪个|哪种|\b(?:which|how|what)\b", rest, re.ASCII | re.IGNORECASE
    ):
        return None
    names = {
        name
        for name in re.findall(r"\b[A-Z][a-zA-Z0-9]{2,63}\b", rest, re.ASCII)
        if name.casefold() not in _COMMON and name not in {"API", "UID"}
    }
    if len(names) != 1:
        return None
    owner = names.pop()
    rest = re.sub(rf"\b{owner}\b", " ", rest, flags=re.ASCII)
    # Never satisfy a numeric condition, literal symbol, edition or revision
    # by retrieving a related capability with no proof of the constraint.
    if re.search(r"\d|[^\w\s,，:：?？。.!！'’-]", rest) or len(rest.strip()) < 4:
        return None
    pages = {
        sid: a
        for sid, a in scoped.items()
        if a["collection"] == "uiflow2-docs"
        and a.get("role") == "api_reference"
        and a.get("locale") == "en"
    }
    if not pages:
        return None
    hits = uiflow_lookup._by_class(idx, pages, owner.lower(), 0, set(), spelling=owner)
    if len(hits) != 1:
        return None
    asset = pages[hits[0][0]]
    if (
        asset.get("repo") != "uiflow_micropython"
        or asset.get("source") not in _SOURCES
        or asset.get("redacted")
        or asset.get("size_bytes", 0) > 524288
    ):
        return None
    return asset, owner, rest


def _choices(idx, asset, owner, rest, original):
    # Require both a parsed declaration and the same line in the original.
    # Never use a call in a code fence, a body mention, or a sibling class.
    headers = {
        r["line_start"]: r["heading"]
        for r in idx.execute(
            """SELECT line_start,heading FROM chunks
               WHERE asset_id=? AND snippet GLOB '### *' ORDER BY line_start""",
            (asset["asset_id"],),
        )
    }
    lines = original.replace("\r\n", "\n").split("\n")
    signature = re.compile(rf"^### \x60?({owner}\.(\w+))\(")
    seen = Counter()
    candidates = []
    query = uiflow_terms.words(rest) - _COMMON
    for first, heading in headers.items():
        if not 0 < first <= len(lines):
            continue
        line = lines[first - 1]
        m = signature.match(line)
        if not m or heading != line[4:].strip("\x60").strip():
            continue
        seen[m[1]] += 1
        prose = []
        last = first
        for n, part in enumerate(lines[first : first + 8], first + 1):
            part = part.strip()
            if part.startswith(("#", "-", "\x60\x60\x60", "~~~", "<", "!", ">", "*")) or (
                prose and not part
            ):
                break
            if part:
                prose.append(part)
                last = n
            if n - first > 7:
                prose = []
                break
        if not prose:
            continue
        text = line[4:].strip("\x60") + " " + " ".join(prose)
        if len(text) > 320 or not titles.public_text(text):
            continue
        span = {"line_start": first, "line_end": last}
        uiflow_review.annotate(span, asset)
        if span.get("method_notices"):
            continue
        score = 2 * len(uiflow_terms.words_in_name(m[2]) & query) + len(
            uiflow_terms.words(text) & query
        )
        item = Choice(heading, "\n".join(lines[first - 1 : last]), first, last, text)
        candidates.append((-score, m[1], item))
    return [item for _, key, item in sorted(candidates, key=lambda r: r[:2]) if seen[key] == 1][
        :MAX_CANDIDATES
    ]


def suggest(store, db, idx, scoped, question, result, rt, deadline, check_source):
    target = _target(idx, scoped, question)
    if not target:
        return
    asset, owner, rest = target
    automatic = result["retrieval"]["requested"] == "auto"
    fields = _automatic_fields(question, owner, rest) if automatic else None
    if automatic and not fields:
        return
    try:
        original = verified_bytes(store, db, asset).decode("utf-8-sig")
    except UnicodeDecodeError:
        return
    choices = _choices(idx, asset, owner, rest, original)
    if not choices or (automatic and not any(c.supports_read(fields) for c in choices)):
        return
    check_source()
    answer = rt.choose(question, [c.text for c in choices], deadline, before_send=check_source)
    check_source()
    meta = result["retrieval"]
    meta.update(
        route="hybrid",
        judge=True,
        judge_version=answer.model,
        support=answer.enough,
        reason="insufficient_support",
    )
    best, next_best = (sorted(answer.scores, reverse=True) + [0])[:2]
    if answer.enough < 0.90 or best < 0.90 or best - next_best < 0.25:
        return
    selected = choices[answer.scores.index(best)]
    # A high score cannot turn a setter into a read or discard a qualifier.
    if not uiflow_lookup.qualifiers_supported(question, selected.text):
        return
    need = uiflow_terms.need(rest.strip().casefold())
    command = selected.command
    if automatic and not selected.supports_read(fields):
        return
    if need and need.verb and command and need.verb != command:
        return
    if re.search(r"\bUID\b", rest, re.ASCII) and "uid" not in selected.text.lower():
        return
    row = knowledge._passage(
        asset,
        {
            "heading": selected.heading,
            "snippet": selected.snippet,
            "line_start": selected.first,
            "line_end": selected.last,
            "page": None,
        },
        best,
        {"jev": best},
    )
    row["review_required"] = True
    result.update(outcome="found", results=[row], total=1)
    meta["reason"] = "method_candidate"
