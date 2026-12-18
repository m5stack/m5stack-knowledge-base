"""Rank instructions and descriptions on one already authorized product page.

Only intact indexed passages are returned. A section heading can break a tie
between two explanations, but cannot supply the evidence by itself.
"""

from __future__ import annotations

import re
from collections import Counter

from . import lexical, technical
from .catalog import _skus
from .parsers import PARSER_VERSION
from .parsers_facts import QUESTIONS, fold

# A question cue and an independent indication of the corresponding kind of
# explanation in the source. These cues are never inserted in a quotation.
_ROLES = [
    (re.compile(question), re.compile(source))
    for question, source in (
        (
            r"怎么|怎样|如何|用法|操作|步骤|状态|何时|切换",
            r"通过|用于|可以|使用|控制|按下|按住|点击|长按|切换|调节|先.{1,24}再|(?:时|后).{1,24}(?:时|后)",
        ),
        (
            r"建议|推荐|最好|注意|应当|应该|适宜|怎么选|选择",
            r"建议|推荐|尽量|优先|选择|应当|应该|注意|避免|需要|请勿|必须|适合",
        ),
        (
            r"方向|朝|指向|顺序|正反|从哪|往哪|哪[一二三四五六七八九十两]?[侧端边面路]|[连接]到哪",
            r"方向|朝|指向|从.{1,32}(?:到|向)|用作|作为|连接|接入|输入|输出",
        ),
        (
            r"兼容|适配|适合|适用|搭配|配合|异常|故障",
            r"兼容|适配|适合|适用|搭配|配合|支持|要求|需要|否则|可能|导致|无法",
        ),
    )
]
_NON_PROSE = re.compile(
    r"\b(?:uiflow\d*|api|sdk|gpio\d*)\b|[a-z_]\w*(?:\.[a-z_]|\s*\()"
    r"|引脚|例程|代码|编程|调用|教程|驱动程序|寄存器|料号|芯片型号"
    r"|刷新率|采样率|容量|尺寸|功率|电压|电流|续航|阻抗|阻值|精度|规格参数",
    re.ASCII,
)
_FILLER = re.compile(
    r"如何|怎么|怎样|推荐|建议|应该|最好|请问|说明书|文档|产品(?:介绍|描述|特性)|"
    r"有什么|是什么|什么|哪个|哪种|能否|是否|这个|那个|需要|时候|的"
)
_SKIP = re.compile(r"规格参数|包装清单|主要器件|版本记录|修订历史")
_PURPOSE = re.compile(
    r"(?:适用于?|适合|用于|用在|面向|针对)(?:用在|在)?([\u3400-\u9fff]{2,20}?)"
    r"(?=使用|场景|环境|时|的|吗|呢|[，,。？?！!；;]|$)"
    r"|(?:^|[，,；;])\s*(?:请问)?(?:在|当)?([\u3400-\u9fff]{2,20}?)"
    r"(?=时(?:[，,]|推荐|建议|最好|应[该当]|怎么|如何)|使用时|工作时|期间|环境下|条件下|过程中)"
)


def _purposes(query):
    """Keep concrete uses and contexts, not questions asking which use is suitable."""
    for match in _PURPOSE.finditer(query):
        if match[2] and not re.search("推荐|建议|最好|适合|适用|选择|选用|怎么选", query):
            # A setup clause before a how-to question can describe the
            # action being performed rather than constrain an intended use.
            continue
        phrase = (match[1] or match[2]).rstrip("的")
        if (
            phrase
            and phrase not in lexical._BASIC
            and not re.search("什么|哪|怎么|如何|是否|能否", phrase)
        ):
            yield phrase


def _sentences(snippet):
    for line in snippet.splitlines():
        line = line.strip()
        # A callout may use a vertical bar between its title and its body.
        # Let the explanation participate, without admitting ordinary tables.
        if re.match(r"^\\?#[>!?+]", line):
            line = line.partition("|")[2] or line
        elif line.startswith("#") or "|" in line:
            continue
        previous = ""
        for sentence in re.split(r"[。？！?!；;]", lexical._normalize(line)):
            if sentence := sentence.strip():
                yield previous, sentence
                previous = sentence


def _rank(rows, query, keys, roles, required, purposes):
    """Score the best supporting sentence, not the sum of repeated mentions."""
    parts = lexical._parts(query)
    literals = [
        re.compile(r"(?<![a-z0-9_.+-])" + re.escape(fold(w)) + r"(?![a-z0-9_+-]|\.[a-z0-9_])")
        for w in required
    ]
    focus = lexical._MODE.sub(" ", _FILLER.sub(" ", query))
    # A contextual component can explain a fact hit without explaining the
    # operation. Require a more specific phrase in the body as well.
    for key in keys:
        focus = QUESTIONS[key].sub(" ", focus)
    words = lexical._words(focus) - parts
    if not words:
        return []
    frequency = Counter()
    candidates = []
    for i, row in enumerate(rows):
        heading = fold(row["heading"])
        if lexical._SKIP.search(heading) or _SKIP.search(heading):
            continue
        title = lexical._words(heading)
        seen = set()
        for previous, sentence in _sentences(row["snippet"]):
            hits = words & lexical._words(sentence)
            if not hits or len(sentence) < 4:
                continue
            if not all(pattern.search(sentence) for pattern in literals):
                continue
            if not all(phrase in sentence for phrase in purposes):
                continue
            if any(not QUESTIONS[k].search(sentence) for k in keys):
                continue
            # A follow-up sentence can describe a connector just introduced.
            # It must repeat a requested identifier and refer back explicitly.
            context = sentence
            if (
                previous
                and sentence.startswith(("它", "该", "此", "其中"))
                and parts & lexical._parts(previous) & lexical._parts(sentence)
            ):
                context = previous + " " + sentence
            if not lexical._technical(query, context, []):
                continue
            cue = any(pattern.search(sentence) for pattern in roles)
            if not cue and sentence.startswith(("- ", "* ")):
                continue
            seen.update(hits)
            if cue or len(hits) > 1 or max(map(len, hits)) >= 3 or hits == words:
                candidates.append((i, hits, hits & title, cue))
        frequency.update(seen)

    scores = {}
    for i, hits, heading_hits, cue in candidates:
        # Prefer rare phrases within this page. A repeated heading or a
        # list of nouns cannot beat an equally specific instruction.
        score = sum((len(w) - 1) * (2 if w in heading_hits else 1) / frequency[w] for w in sorted(hits))
        scores[i] = max(scores.get(i, 0), score * (1.5 if cue else 1))
    order = sorted(scores, key=lambda i: (-scores[i], i))
    return [{**rows[i], "score": round(scores[i], 6)} for i in order]


def refine(db, scope, rest, keys, mode, response, *, limit=20, required=()):
    """Return the original object unless a scoped prose search has support.

    Call before fact coverage and pagination. A new response contains prose,
    never a certification of a component property or operating condition.
    """
    resolved = response.get("resolved_filters", {})
    if (
        mode != "search"
        or len(scope) != 1
        or not rest.strip()
        or len(rest) > 256
        or not (resolved.get("product") or resolved.get("sku"))
        or any(k in resolved for k in ("products", "series", "attribute"))
        or response.get("degraded")
        or response["outcome"] not in ("found", "insufficient_evidence", "not_found")
        or any(
            r.get("matched_keys") or r.get("matched_condition") or r.get("review_required")
            for r in response["results"]
        )
    ):
        return response
    sid, asset = next(iter(scope.items()))
    if (
        asset.get("collection") != "products-docs"
        or not asset.get("product")
        or asset.get("asset_id") != sid
        or resolved.get("product", asset["product"]) != asset["product"]
        or (resolved.get("sku") and fold(resolved["sku"]) not in map(fold, _skus(asset)))
    ):
        return response
    query = lexical._normalize(rest)
    roles = [source for question, source in _ROLES if question.search(query)]
    if (
        not roles
        or _NON_PROSE.search(query)
        or lexical._VALUE.search(query)
        or lexical._requirements(query)[1]
        or technical.tare(query)
        or len(keys) > 1
        or set(keys) - lexical._TOPICS
        or set(technical.properties(query, list(keys))) - lexical._TOPICS
    ):
        return response
    size = db.execute(
        "SELECT num_chunks FROM extracted WHERE asset_id=? AND parser=?", (sid, PARSER_VERSION)
    ).fetchone()
    if not size or not 0 < size[0] <= lexical._MAX_CHUNKS:
        return response
    from .knowledge import _passages, _terms

    # The incoming page can contain only a topic fact or one short title.
    # Resolve hard literals in the existing scoped retriever before ranking.
    required = tuple(required)
    rows, _ = _passages(db, scope, _terms(rest), size[0], required=required)
    purposes = tuple(_purposes(query))
    ordered = _rank(rows, query, keys, roles, required, purposes)
    if not ordered:
        if purposes and rows and response["outcome"] == "found":
            # Reusing the original topic hits would make an unrelated use
            # look like a supported recommendation.
            return {**response, "outcome": "not_found", "results": [], "total": 0}
        return response
    return {**response, "outcome": "found", "results": ordered[:limit], "total": len(ordered)}
