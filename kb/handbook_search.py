"""Local-only search of procedures, scoped tests and approved chip references.

A result is a source passage, never a claim that an individual unit passed.
Test predicates, exclusions, coordinates and status apply to the same entry.
"""

from __future__ import annotations

import re
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass

from . import handbook_evidence, handbook_scopes, knowledge, media, pdf_query, semantic, titles
from . import handbook_terms as terms
from .catalog import filter_assets, select_files
from .center import HANDBOOK
from .db import canonical, check
from .files import by_collection
from .handbook_terms import contains, norm, tokens
from .originals import verify_index_source

_EXCLUDE = re.compile(
    r"(?:[，,。；;、\s]*)(?:排除|去掉|剔除|过滤掉|不包括|不包含|(?<!需)不需要|(?<!要)不要|不看|不查|(?<!是)不是|而非|except\b|excluding\b|but not\b)",
    re.IGNORECASE | re.ASCII,
)
_NOT = re.compile(r"非\s*([A-Za-z][A-Za-z0-9-]*)\s*的")
_NOT_PRIORITY = re.compile(
    r"(?:非|不是|排除|去掉|去除|剔除|过滤掉|不要|不看|不含|不包括|不包含|不需要)\s*重点(?:项|测试|标准|用例)?"
)
_STATUS = {"已确认": "confirmed", "待确认": "review", "待核对": "unreviewed"}
_CHIP_QUERY = re.compile(
    r"芯片|器件|型号|手册|规格书|数据表|总线|接口|选型|datasheet|\bchip\b|\binterface\b",
    re.ASCII | re.IGNORECASE,
)
_DOCUMENT = re.compile(
    r"附图|插图|配图|图解|工程配置|开发|提交|维护|交接|发版|合并|工单|移交|交付|样例|文档|报告|日报|周报|固件|编译",
    re.IGNORECASE,
)
_SOURCE = re.compile(r"原始|快照|参考来源|原文|参考资料|待确认项|历史|资料来源")
_REMOTE = re.compile(
    r"(?:有无|有没有|有|出示|能否提供|给我|找一下).{0,42}(?:实测|验收|检测|试验)报告|"
    r"本月|这个月|上月|通过率|良率|实测结果|证书编号|已签字的|signed (?:report|production)|本次结果|实际批次|认证编号",
    re.IGNORECASE,
)
_CODE = re.compile(r"(?<![a-zA-Z0-9])[A-Z]{2}(?![a-zA-Z0-9])")
_IDENTIFIER = re.compile(r"(?<![a-z0-9])[a-z]+[-_]?\d+[a-z0-9-]*(?:\.\d+)*")
_BUS_NAMES = frozenset({"i2c", "i2s", "i3c", "rs485", "rs232", "rs422", "1wire", "a2c", "c2c"})
_MULTIPLE = re.compile(r"和|与|以及|还有|分别|同时|[、,，]|\band\b", re.ASCII)
_QUESTION = re.compile(
    r"还是|哪一个|分不清|没分清|不知道(?:是哪|范围)|不确定.{0,4}(?:范围|型号)|二选一"
)
_UNCERTAIN = re.compile(
    r"(?:还|暂时)?没(?:有)?(?:确定|拿到|看[到清]|对上|写(?:明|是测)?|标明|选定)|"
    r"(?:没(?:有)?|未)(?:注明|标|说明|说|提到|指定|区分|写明|分到|把握)|看不清|谁给谁|只知道|不清楚|无法确定|不确定(?:是哪|型号|版本)|不知(?:道)?(?:是哪|型号|版本)"
)
_META = re.compile(
    r"^# |^(栏目|阶段)：|^(下载表格快照|来源 原始资料)$|^资料快照于 |^来源包 SHA-256：|"
    r"^仅限内网查阅。工具包整理稿，待复核。$"
)


@dataclass
class Passage:
    asset: dict
    first: int
    last: int
    text: str
    heading: str
    point: dict | None = None
    page: int | None = None


def _blocks(a, text):
    lines = text.split("\n")
    info = a["handbook"]
    if info["tests"]:
        for point in info["tests"]:
            first, last = point["line_start"], point["line_end"]
            if last > len(lines) or not lines[first - 1].startswith("## "):
                raise sqlite3.DatabaseError("Changed criterion")
            yield Passage(
                a, first, last, "\n".join(lines[first - 1 : last]), lines[first - 1][3:], point
            )
    elif a["role"] == "chip":
        yield Passage(a, 1, len(lines) - (not lines[-1]), text.rstrip(), a["title"])
    else:
        # Keep short sections together. The title and import metadata are
        # useful search hints but cannot substantiate a requirement alone.
        start = 0
        heading = a["title"]
        while start < len(lines):
            line = lines[start]
            if not line.strip() or _META.match(line):
                start += 1
                continue
            if line.startswith("##"):
                heading = line.lstrip("# ").rstrip()
            end = start + 1
            size = len(line)
            while end < len(lines) and end - start < 22:
                size += len(lines[end]) + 1
                if size > 1200 or lines[end].startswith("##") or _META.match(lines[end]):
                    break
                end += 1
            last = end
            while last > start and not lines[last - 1].strip():
                last -= 1
            if last > start + int(line.startswith("##")):
                yield Passage(a, start + 1, last, "\n".join(lines[start:last]), heading)
            start = end


def _criteria(body, raw):
    condition = body.criteria
    # A review notice on a drawing or file isn't a filter on a test case.
    scope = re.sub(
        r"(?:附件|手册|原件|文件|料号|资料|图纸)\s*(?:仍然|仍)?(?:标记为|显示为|状态为|为|是)?"
        r"\s*(?:待核对|待确认|已确认)",
        "",
        raw,
    )
    requested = {s for word, s in _STATUS.items() if word in scope}
    if condition and condition.status:
        requested.add(condition.status)
    flags = set()
    if condition and condition.important is not None:
        flags.add(condition.important)
    if _NOT_PRIORITY.search(body.q):
        flags.add(False)
    if re.search(r"重点(?:项|测试|标准|用例)|只看重点", raw):
        flags.add(True)
    return condition is not None or bool(flags or requested), requested, flags


def _names(assets, text, raw):
    names = defaultdict(set)
    for asset in assets:
        role = asset["role"]
        sid = asset["asset_id"]
        if role not in ("test", "chip"):
            continue
        if asset["aliases"]:
            start = asset["aliases"][0]
            if role == "chip":
                parts = re.split(r"[/、]", start)
            else:
                parts = re.split(r"[/、（(]|(?<=[A-Z])\s+", start)
            for part in parts:
                label = norm(part)
                if (
                    len(label) > 1
                    and label not in ("通信", "检测", "定位", "距离")
                    and contains(text, label)
                ):
                    names[label].add(sid)
    # A more specific name wins over a substring in the same mention.
    matched = {
        label: ids
        for label, ids in names.items()
        if not any(
            label != other and label in other and not contains(text.replace(other, " "), label)
            for other in names
        )
    }
    codes = defaultdict(set)
    symbols = set(_CODE.findall(raw))
    if not matched and symbols:
        for a in assets:
            code = a["handbook"].get("code")
            if code in symbols:
                codes[code].add(a["asset_id"])
    return matched or codes


def _score(p, query, words, banned, focused, direction):
    if not query.strip():
        return 1.0
    a = p.asset
    role = a["role"]
    label = norm(a["title"])
    heading = norm(p.heading)
    text = norm(p.text)
    combined = heading + " " + text
    body = tokens(combined)
    title = tokens(label)
    if p.point and contains(query, "iperf") and not contains(combined, "iperf"):
        return 0.0
    # A named feature can score on its own. Elsewhere skip evidence parsing
    # when neither the passage nor the title can contribute a single term.
    common = words & body
    named = words & title
    if not focused and not (common or named):
        return 0.0
    if not handbook_evidence.supported(query, combined, subject=label if p.point else ""):
        return 0.0
    subject = tokens(heading)
    for denied in banned:
        if not denied:
            continue
        # The subject governs the exclusion. A test of one input may ask
        # to disconnect another, or to compare the two readings.
        key = denied - words or denied
        # Adjacent Chinese n-grams can straddle words in a different order.
        # Keep explicit port or model names mandatory in a negative condition.
        short = {w for w in key if len(w) == 2 or w.isascii()}
        key = short or key
        exact = {w for w in key if w.isascii()}
        for scope in (subject, title, body):
            if (scope is title and "非" in label) or not exact <= scope:
                continue
            if (denied <= scope or len(key & scope) >= max(1, len(key) * 0.70)) and (
                scope is not body or not (words - denied - title) & subject
            ):
                return 0.0
    if role in {"procedure", "reference"} and heading == label:
        subject = frozenset()
        common = words & tokens(text)
    extra = common - title
    score = 5.5 * len(named) + 2.5 * len(words & subject - title)
    score += 8.0 * len(extra)
    if role in ("procedure", "reference"):
        score += 4.0 * len(named) + 6.0 * len(subject & extra)
        # Break ties in favour of a matching document and a specific section.
        # Neighbouring sections cannot satisfy the passage requirements above.
        if common and words - title:
            score += 0.1 * min(8, len(words & tokens(norm(a["_body"]))))
            if heading != label:
                score += 1.0
        # Reward a matching section heading even if part of it repeats the page title.
        if role == direction == "reference":
            # Prefer a named subject in the reference title to a passing
            # mention in a table of contents or reporting checklist.
            score += 4.0 * sum(len(term) >= 3 for term in named)
            # Compare alternatives within one passage, not just a title
            # shared by every section of the page.
            score += 18.0 * len(subject & named)
            if "还是" in query and "|" in text:
                left, right = (tokens(part) for part in query.split("还是", 1))
                if (left - right) & body and (right - left) & body:
                    score += 40.0
        else:
            score += 4.0 * len(subject & named)
        if not extra and named:
            score -= min(p.first / 30, 2)
        if words and words <= title:
            score += 8.0
        if label.replace(" ", "") in query.replace("的", "").replace(" ", ""):
            score += 15.0
    score += 3.0 * sum(word.isascii() for word in common | named)
    if focused:
        score += 24.0
    if role == direction:
        score += 12.0
    if role == "reference" and not _SOURCE.search(query) and direction != "reference":
        score -= 28.0 if direction == "procedure" else 18.0
    if role == "procedure" and common:
        if re.search(r"先|开工|准备|动手前", query) and re.search(r"开发输入|准备|开工前", heading):
            score += 16.0
        if re.search(r"命名|文件名|前缀|后缀|开头", query) and "命名" in heading:
            score += 16.0
        if re.search(r"同步|交付|交接|上传|备份|destinations?|upload|deliver", query) and re.search(
            r"交付|交接", heading
        ):
            score += 8.0
            if re.search(r"备份|仓库|repo|backup", query) and re.search(r"备份|仓库", text):
                score += 14.0
        if re.search(r"屏幕|界面|颜色", query) and re.search(r"界面|显示", heading):
            score += 8.0
    if contains(query, label):
        score += 22.0
    if subject and len(heading) >= 2 and contains(query, heading):
        score += 12.0
    if len(query) >= 3 and query in combined:
        score += 12.0
    if p.point and words:
        score += min(len(common) / len(words), 1.0)
    return score


def _clauses(q):
    raw, *negative = _EXCLUDE.split(_NOT_PRIORITY.sub(" ", q))
    # In "not X, check Y" the positive subject follows the exclusion.
    if not raw.strip() and negative:
        parts = re.split(r"而是|[，,；;。]", negative[0], maxsplit=1)
        if len(parts) == 2 and parts[1].strip():
            negative[0], raw = parts
    negative.extend(_NOT.findall(raw))
    raw = _NOT.sub("", raw)
    return raw, negative


def _matching_features(candidates, targets, matched, query):
    """Match an interface being exercised on a specific named component."""
    required = {s for s in _IDENTIFIER.findall(query) if not any(contains(k, s) for k in matched)}
    if not required:
        return targets
    others = set()
    for a in candidates:
        if a["role"] != "test":
            continue
        text = norm(a["_body"])
        if not all(contains(text, term) for term in required):
            continue
        if a["asset_id"] in targets:
            return targets
        if any(contains(text, label) for label in matched):
            others.add(a["asset_id"])
    return others or targets


def _ask_scope(raw, rows):
    """Keep visible options, but never silently choose an unstated variant."""
    uncertain = _UNCERTAIN.search(raw)
    if uncertain and re.search(r"哪一?版|版次|版本|修订", raw):
        return "请补充产品型号和硬件或固件版次，再核对对应版本的要求。"
    if "还是" in raw and re.search(r"版本号|版本格式", raw):
        return "请补充交付对象和固件类型，例如内部测试版或正式发布版。"
    distinct = {p.asset["asset_id"] for _, p in rows}
    if len(distinct) > 1 and uncertain and rows[0][1].point:
        if re.search("加工方式|金属件|工艺", raw):
            return "请确认加工方式，例如机加工或钣金成形，分别核对装配要求。"
        if re.search("测距|标尺|探头", raw):
            return "请确认测距方案和测量基准，例如两台设备之间，或传感器与目标之间。"
        if re.search("输出口|带载|电源路径|供电路径", raw):
            return "请确认输出口、供电路径和负载端，整机和扩展接口的要求可能不同。"
        if re.search("吞吐|iperf", raw, re.IGNORECASE):
            return "请确认要测的接口及传输方向，有线和无线的吞吐验收条件可能不同。"
        if re.search("接口|总线|通信|通讯|模块", raw):
            return "请说明接口、通信方式和模块的测试范围，例如单独连接或与主机堆叠。"
    if len(distinct) > 1:
        if uncertain and rows[0][1].asset["role"] == "chip":
            return "请补充芯片完整型号或丝印。接口相同的器件可能使用不同的手册。"
        if uncertain and re.search("屏种|屏幕|坏点|显示屏", raw):
            return "请补充显示屏类型或型号，再核对对应的显示测试要求。"
        if uncertain and re.search("无线|通信|通讯|拉距", raw):
            return "请补充通信方式和工作模式，再核对测试距离或通信条件。"
        if uncertain and re.search("哪[类个种]|型号|对象|产品|类型|范围", raw):
            return "请补充产品类别和被测功能，以便选取适用的测试条款。"
        if "唤醒" in raw and re.search(r"什么动作|哪个动作|怎么(?:叫醒|唤醒)|什么方式", raw):
            return "请指定唤醒来源，例如按键、触摸、定时器或传感器。"
    if uncertain and len(rows) > 1 and re.search("产品类型|产品分类|产品类别", raw):
        return "请指定产品类别，核对该类别对应的流程和判定要求。"
    return handbook_evidence.variants(norm(raw), [p for _, p in rows[:8]])


def _variants(blocks, query):
    """Keep the requested operation when a general heading is also a literal match."""
    if re.search(r"错误率|错误比例", query) and "指纹" in query:
        return [p for p in blocks if re.search("拒真率|认假率", p.heading)]
    if "唤醒" in query and "闹钟" in query:
        return [p for p in blocks if "唤醒" in norm(p.text) and "闹钟" in norm(p.text)]
    routes = ["电池独立供电", "usb 独立供电"]
    if sum(route in query for route in routes) == 1:
        other = next(route for route in routes if route not in query)
        return [p for p in blocks if other not in norm(p.heading)]
    return blocks


def _matches(candidates, body, available):
    """Resolve identities before status filtering, so a filter cannot pick another test."""
    raw, negative = _clauses(body.q)
    query = norm(raw)
    paired = None
    if _MULTIPLE.search(query):
        paired, query = handbook_scopes.paired_tasks(query)
    # A restored register is background for a post-write bus check.
    # Preserve an explicit register address, requested value or field.
    if re.search(r"(?:恢复|还原)寄存器(?:之)?后.{0,15}(?:排查|检查).{0,8}(?:异常|错误)", query):
        query = re.sub(r"(?:恢复|还原)寄存器(?:之)?后", "读写 恢复值 后", query)
    words = tokens(query)
    condition, status, flags = _criteria(body, raw)
    excluded = {s for word, s in _STATUS.items() if any(word in n for n in negative)}
    if excluded:
        condition = True
        if excluded & status:
            return [], "insufficient_evidence", "审核状态和排除条件冲突。"
    if len(status) > 1 or len(flags) > 1:
        return [], "insufficient_evidence", "问题中的筛选条件不一致，请核对审核状态或重点标记。"
    banned = [tokens(norm(q)) for q in negative if q]
    if _REMOTE.search(raw):
        return [], "insufficient_evidence", "规范和测试方法无法证明特定批次的检测结果。请核对对应报告。"
    if re.search(r"并不存在|虚构的|杜撰的", raw):
        return [], "insufficient_evidence", "请提供实际的条目、型号或测试范围。"
    only_role = body.filters.get("role")
    if only_role:
        # Keep the caller's role hard even when a later match infers a
        # different role from an alias shared by a chip and a test feature.
        candidates = [a for a in candidates if a["role"] == only_role]
    direction = only_role or terms.direction(raw)
    exact = {
        a["asset_id"]
        for a in candidates
        if not condition
        and query
        and a["role"] in ("procedure", "reference")
        and norm(a["title"]) == query
    }
    if exact:
        candidates = [a for a in candidates if a["asset_id"] in exact]
        direction = candidates[0]["role"]
    doc = direction in {"procedure", "reference"} or bool(_DOCUMENT.search(raw))
    if direction == "test":
        if terms.measurement(raw):
            condition = True
        elif "报告" in raw and not _DOCUMENT.search(raw.replace("报告", "")):
            doc = False
    if condition:
        direction = "test"
        doc = False
    topic = re.sub(r"(?:嵌软|嵌入式(?:软件|开发))手册", " ", raw)
    if not doc and _CHIP_QUERY.search(topic) and direction != "test":
        direction = "chip"
    matched = {} if exact else _names(available, query, raw)
    targets = set().union(*matched.values())
    chip_ids = {a["asset_id"] for a in available if a["role"] == "chip"}
    scope = None
    if not exact and not doc and direction == "test" and not (targets & chip_ids):
        scope = handbook_scopes.identify(query, matched, bool(_UNCERTAIN.search(raw)))
        if scope:
            # Only the named subject plus the operation in the individual
            # passage can qualify. Do not limit the search to its own category.
            condition = True
            targets = set()
    if not condition and direction == "chip" and terms.direction(raw) == "chip":
        # Component catalogues and test families can share a display or
        # interface name. A technology is not itself a chip identifier.
        targets &= chip_ids
        matched = {name: ids & chip_ids for name, ids in matched.items() if ids & chip_ids}
    elif targets & chip_ids and not condition and direction not in ("procedure", "reference"):
        targets &= chip_ids
        direction = "chip"
    elif doc and not condition:
        if _QUESTION.search(raw) and "还是" in raw:
            # An either/or about two procedures needs a choice, even when a
            # third overview mentions both procedures in a single paragraph.
            left, right = (tokens(norm(part)) for part in raw.split("还是", 1))
            titles = [tokens(norm(a["title"])) for a in candidates if a["role"] == "procedure"]
            if any(a & (left - right) and b & (right - left) for a in titles for b in titles if a != b):
                return [], "ambiguous", "问题涉及不同流程。请分别指定要核对的交付物和阶段。"
        targets = set()
    elif targets:
        direction = "test"
        # A component or signal in a test description can share the name of
        # another feature. Prefer a test that actually mentions the hardware.
        targets = _matching_features(candidates, targets, matched, query)
        remaining = query
        for label in matched:
            remaining = remaining.replace(label, " ")
        families = {
            a["family"]
            for a in available
            if a["role"] == "test" and contains(remaining, norm(a["family"]))
        }
        if families:
            if len(families) > 1 and _QUESTION.search(raw):
                return [], "ambiguous", "存在多个测试分类。请指明要核对的分类和功能。"
            family_ids = {a["asset_id"] for a in available if a["family"] in families}
            # A named family can disambiguate a printed feature from a
            # procedure performed on another feature in that family.
            if family_ids & targets:
                targets &= family_ids
            elif any(
                re.search(
                    r"(?:^|[\s、，,]|分类)" + re.escape(norm(f)) + r"(?:类|分类|范围|\s|$)", query
                )
                for f in families
            ):
                targets = family_ids
    # A file mentioned in the entry can use a family name distinct from the
    # chip. Only use those names for questions about the attachment itself.
    if (
        direction == "chip"
        and not targets
        and set(_IDENTIFIER.findall(query)) - _BUS_NAMES
        and not re.search(r"文件|入库|附件|文档|手册原件|下载|收录", raw)
    ):
        return [], "insufficient_evidence", "没有匹配完整型号的芯片条目。"
    if _QUESTION.search(raw) and len(targets) > 1:
        return [], "ambiguous", "请分别指定测试功能和适用范围。"
    unknown = (
        set()
        if exact
        else {s for s in _IDENTIFIER.findall(query) if not any(contains(label, s) for label in matched)}
    )
    ranked = []
    duplicate = any(len(values) > 1 for values in matched.values()) and bool(targets)
    for a in candidates:
        if targets and a["asset_id"] not in targets:
            continue
        role = a["role"]
        info = a["handbook"]
        if (
            condition
            and role != "test"
            or status
            and info["status"] not in status
            or info["status"] in excluded
        ):
            continue
        if not targets and direction == "chip" and role != "chip":
            continue
        if (
            direction in {"procedure", "reference"}
            and role not in {"procedure", "reference"}
            and not targets
        ):
            continue
        if direction == "test" and role != "test" and not _DOCUMENT.search(raw):
            continue
        if (
            words
            and not targets
            and unknown
            and not all(contains(norm(a["title"] + " " + a["_body"]), s) for s in unknown)
        ):
            continue
        rows = []
        blocks = list(_blocks(a, a["_body"]))
        if role == "test" and query:
            blocks = _variants(blocks, query)
            explicit = [
                p for p in blocks if len(norm(p.heading)) >= 3 and contains(query, norm(p.heading))
            ]
            if explicit and not paired and not scope:
                blocks = explicit
        for p in blocks:
            if scope and not scope.eligible(p):
                continue
            if flags and (not p.point or p.point["important"] not in flags):
                continue
            score = _score(p, query, words, banned, targets and a["asset_id"] in targets, direction)
            if score > 0:
                rows.append((score, p))
        if rows:
            rows.sort(key=lambda r: -r[0])
            if role in ("procedure", "reference"):
                rows = rows[:3]
            ranked.extend(rows)
    ranked.sort(key=lambda r: (-r[0], r[1].asset["title"], r[1].first, r[1].asset["asset_id"]))
    if not ranked:
        return [], "insufficient_evidence" if raw.strip() else "not_found", None
    if paired:
        pairs = paired.group(ranked)
        if not pairs:
            return [], "insufficient_evidence", paired.missing
        if getattr(body, "limit", 2) < 2:
            return [], "insufficient_evidence", "两项操作需要分别引用，请将 limit 设为至少 2。"
        ranked = [row for pair in pairs for row in pair]
    if duplicate and len({p.asset["asset_id"] for _, p in ranked}) > 1:
        by_asset = {p.asset["asset_id"]: s for s, p in reversed(ranked)}
        first, second = sorted(by_asset.values(), reverse=True)[:2]
        if first - second < 8 or _QUESTION.search(raw):
            return ranked, "ambiguous", "同一代号或名称对应多个条目。请核对适用范围，选择具体条目。"
        winner = ranked[0][1].asset["asset_id"]
        ranked = [row for row in ranked if row[1].asset["asset_id"] == winner]
    if not paired and len(targets) > 1 and _MULTIPLE.search(query):
        # Surface the best line of each named topic before additional lines.
        seen = set()
        head = []
        tail = []
        for pair in ranked:
            sid = pair[1].asset["asset_id"]
            (tail if sid in seen else head).append(pair)
            seen.add(sid)
        ranked = head + tail
    if not scope and not paired and query and not targets and len(words) > 1:
        strongest = ranked[0][0]
        ranked = [row for row in ranked if row[0] >= max(0.4 * strongest, 4)]
        if not ranked:
            return [], "insufficient_evidence", None
    if (
        unknown
        and targets
        and not all(
            any(contains(norm(p.asset["title"] + " " + p.text), term) for _, p in ranked)
            for term in unknown
        )
    ):
        if not _MULTIPLE.search(query):
            ranked = []
        return ranked, "insufficient_evidence", "未能核对问题中的全部型号、版本或条件。"
    if paired and len({p.asset["asset_id"] for _, p in ranked}) > 1:
        return ranked, "ambiguous", "多个接口都有两项测试，请补充接口或模块名称。"
    if scope and (choices := scope.variants(ranked, getattr(body, "limit", 5))):
        return choices
    ask = _ask_scope(raw, ranked)
    if ask:
        # Identical operation names in several visible scopes are alternatives.
        # Do not offer unrelated tests on the same device as other choices.
        if ranked[0][1].point and _UNCERTAIN.search(raw):
            heading = norm(ranked[0][1].heading)
            peers = [row for row in ranked if row[1].point and norm(row[1].heading) == heading]
            if len({p.asset["asset_id"] for _, p in peers}) > 1:
                ranked = peers
        return ranked, "ambiguous", ask
    return ranked, "found", None


def _manual_names(a):
    canonical = a.get("filename", "")
    # Some sources call the download by its model but also print the
    # vendor's filename. Only use a complete, separately labelled name.
    label = a["title"].rpartition(" · ")[-1]
    if re.fullmatch(r"[\w.-]{1,192}\.pdf", label, re.IGNORECASE | re.ASCII):
        return tuple(dict.fromkeys((canonical, label)))
    return (canonical,)


def file_matches(assets, query, *, literal):
    """Resolve names only within the caller's authorized handbook snapshot."""
    candidates = filter_assets(assets, query.filters, query.include_history)
    if literal:
        result = select_files(assets, query.model_dump(exclude_none=True))
        if result["outcome"] != "not_found" or not terms.filename(query.q):
            return result
        rows = [
            a
            for a in candidates
            if a["role"] == "manual"
            and query.q.strip().casefold() in {s.casefold() for s in _manual_names(a)}
        ]
        if len(rows) == 1:
            return {"results": rows, "resolved_filters": query.filters, "outcome": "found"}
        return result
    q = norm(terms._EXPLICIT.sub(" ", query.q))
    words = tokens(q)
    ranked = []
    for a in candidates:
        title = norm(a["title"])
        names = [title, *(norm(alias) for alias in a["aliases"])]
        if a["role"] == "chip" and a["aliases"]:
            names.extend(norm(part) for part in a["aliases"][0].split("/"))
        if not q:
            score = 1
        elif q in names:
            score = 100
        elif any(len(n) >= 2 and contains(q, n) for n in names):
            score = 80
        elif words and words <= tokens(" ".join(names)):
            score = 50
        else:
            continue
        ranked.append((score, a))
    ranked.sort(key=lambda pair: (-pair[0], pair[1]["path"], -pair[1]["revision"]))
    rows = [a for score, a in ranked if score == ranked[0][0]]
    result = {
        "results": rows,
        "resolved_filters": query.filters,
        "outcome": "found" if rows else "not_found",
    }
    if len(rows) > 1 and query.selection != "list":
        result.update(outcome="ambiguous", clarification="请选择具体的条目或附件名称。")
    return result


def _indexed(idx, candidates):
    ids = list(candidates)
    if not ids:
        return []
    rows = idx.execute(
        """SELECT asset_id,text FROM extracted
        WHERE parser=? AND asset_id IN (SELECT value FROM json_each(?))""",
        (knowledge.PARSER_VERSION, canonical(ids)),
    )
    assets = [dict(candidates[r[0]], _body=r[1]) for r in rows]
    if len(assets) != len(candidates):
        raise sqlite3.DatabaseError("Missing handbook text")
    return assets


def _result(score, p):
    a = p.asset
    row = {
        "type": "passage",
        "product": None,
        "sku": None,
        "version": None,
        "score": round(score, 6),
        "heading": p.heading,
        "snippet": p.text,
        "citation": knowledge._citation(a, p.first, p.last, p.page),
    }
    if p.point:
        row["_point"] = p.point
    return row


def _manuals(idx, scope, visible, body):
    """Bind a complete reviewed model before looking for a physical page."""
    docs = {k: a for k, a in scope.items() if a["role"] == "manual"}
    q = terms._EXPLICIT.sub(" ", body.q).strip()
    matched = {}
    for a in visible:
        if a["role"] != "manual" or a["availability"] != "available":
            continue
        sid = a["asset_id"]
        for name in (*_manual_names(a), *a["aliases"]):
            if not name or name == "[REDACTED]":
                continue
            pattern = r"(?<![a-z0-9_.+/-])" + re.escape(name) + r"(?![a-z0-9_+/-]|\.[a-z0-9])"
            if re.search(pattern, q, re.IGNORECASE | re.ASCII):
                if sid not in docs:
                    reason = (
                        "该手册限制复制，只提供原件。"
                        if a["media"]["method"] == "restricted"
                        else "该手册暂无可检索正文。"
                    )
                    return (
                        [],
                        0,
                        "insufficient_evidence",
                        reason + "请按型号查找芯片条目，核对手册原件。",
                    )
                matched[sid] = pattern
                break
    if not docs:
        return [], 0, "insufficient_evidence", "没有可检索的手册正文，请在芯片条目核对原件状态。"
    if not matched and pdf_query.PAGE.search(q) and _IDENTIFIER.search(norm(q)):
        return [], 0, "insufficient_evidence", "没有匹配该完整型号的可检索手册，请先核对芯片条目。"
    if matched:
        docs = {sid: docs[sid] for sid in matched}
        if len(matched) == 1:
            sid, pattern = next(iter(matched.items()))
            q = re.sub(pattern, " ", q, flags=re.IGNORECASE | re.ASCII).strip()
    if media.page_request(q) or pdf_query.PAGE.search(q):
        if len(docs) != 1 and pdf_query.PAGE.search(q):
            return [], 0, "ambiguous", "请指定一份手册的完整芯片型号或原件文件名。"
        if len(matched) == 1:
            q = next(iter(docs.values()))["filename"] + " " + q
        hit = media.page_hits(idx, list(docs.values()), {"q": q, "filters": body.filters}, body.limit)
        return hit["results"], hit["total"], hit["outcome"], hit.get("clarification")
    if not q or (
        len(matched) == 1
        and not re.sub(
            r"(?:芯片|手册|原文|规格书|查看|数据表|的|\b(?:pdf|manual|datasheet)\b)|[\s?？。]",
            "",
            q,
            flags=re.ASCII | re.IGNORECASE,
        )
    ):
        rows, total = knowledge._passages(idx, docs, "", body.limit, only_first=True)
    else:
        text, phrases = pdf_query.quoted(q)
        rows, total = knowledge._page_evidence(idx, docs, text, body.limit, bound=True, phrases=phrases)
    return rows, total, "found" if rows else "insufficient_evidence", None


def search(store, db, user, body, *, snapshot):
    from .retrieval import enrich, ready

    check(
        not (body.attribute or body.related or body.include_history),
        400,
        "Handbook criteria require a current passage search",
    )
    available = by_collection(store, db, [HANDBOOK], indexed=True)
    members = [a for a in available if ready(a)]
    visible = filter_assets(available, body.filters)
    scoped = {a["asset_id"]: a for a in visible if ready(a)}
    pages = body.criteria is None and (
        body.filters.get("role") == "manual"
        or bool(scoped)
        and all(a["role"] == "manual" for a in scoped.values())
        or media.page_request(body.q)
        or pdf_query.PAGE.search(body.q)
    )
    output = {
        "results": [],
        "total": 0,
        "outcome": "insufficient_evidence",
        "resolved_filters": body.filters,
        "retrieval": semantic.local(body.retrieval, "handbook"),
        "index_generation": snapshot.index,
        "index_status": dict(Counter(a["parse_status"] for a in visible)),
    }
    try:
        with store.connect(index=True) as idx:
            if pages:
                rows, total, outcome, note = _manuals(idx, scoped, visible, body)
            else:
                docs = {sid: a for sid, a in scoped.items() if a["role"] != "manual"}
                ranked, outcome, note = _matches(_indexed(idx, docs), body, members)
                rows = [_result(s, p) for s, p in ranked[: body.limit]]
                total = len(ranked)
            titles.score(idx, body.q, rows, knowledge._tokens)
    except sqlite3.DatabaseError:
        return dict(output, degraded="index_unavailable")
    checked = set()
    for row in rows:
        cite = row["citation"]
        asset = scoped[cite["asset_id"]]
        if asset["asset_id"] not in checked:
            verify_index_source(store, db, asset)
            checked.add(asset["asset_id"])
        enrich(db, user, cite, asset, store=store, point=row.pop("_point", None))
        if cite.get("review_required") or outcome != "found":
            row["review_required"] = True
    output.update(results=rows, total=total, outcome=outcome)
    if note:
        output["clarification"] = note
    return output
