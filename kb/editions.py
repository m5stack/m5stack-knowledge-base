"""Read edition-specific evidence from one authorized, current product page.

The heading declares membership only. Require the same complete code again
in a packing list, a specification, a change notice or a labelled matrix.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from . import identity, knowledge, packaging
from .parsers import PARSER_VERSION

CODE = r"[a-z]{1,3}-?\d{2,4}(?:-[a-z0-9]+)*"
_FLAGS = re.ASCII | re.IGNORECASE
_EXACT = re.compile(r"(?<![\w.+-])" + CODE + r"(?![\w+-]|\.\w)", _FLAGS)
_LINK = re.compile(r"!?\[([^\]\n]{1,150})\]\([^)\n]+\)")
_CHANGE = re.compile(
    r"变更|变化|改动|发布|发售|上市|移除|取消|去掉|升级|改了|改为|修订|日期|何时|什么时候|哪天|哪一年|\b(?:changes?|removed|released?)\b",
    _FLAGS,
)
_COMPARE = re.compile(
    r"区别|差别|不同|对比|差异|相同|一样|哪(款|种|个|一)|比較|違い|\b(?:compare|differ\w*|vs)\b",
    _FLAGS,
)
_PACK = re.compile(
    r"包装(?:内容|清单|里|内|中)|套装|清单|配件|附带|标配|包含|配套|自带|出厂|带不带|随附|内含|"
    r"另购|随盒|随箱|随套|附送|配送|自备|额外购买|配有|配备|随货|带哪些|有哪些东西|套件|预装|几(个|颗|条|根|只|件|把|套|片|支)|数量|多少(个|颗|条|根|只|件)|"
    r"同梱|付属|\b(?:include\w*|contents|pack|comes? with|how many|pcs)\b",
    _FLAGS,
)
_SPEC = re.compile(
    r"多长|长度|厘米|多少米|几米|长短|尺寸|多重|重多少|重量|净重|毛重|自重|几克|多少克|规格|长宽高|三围|长さ|\b(?:length|long|weight|dimensions?|size)\b",
    _FLAGS,
)
# Match a qualifier against the source. Distinct labels such as net and
# gross weight or RAM and storage must not supply one another's answers.
_TOPICS = [
    (
        r"长度|多长|几米|厘米|多少米|(?:多少|几)\s*(?:cm|mm|m)\b|长短|线长|多少公分|几公分|每根长|单根长|每条长|长さ|\b(?:length|long)\b",
        r"长度|\d\s*(?:cm|mm|m)\b",
    ),
    (r"灯珠|几颗灯|灯数|\bleds?\b", r"灯珠|灯带|\bLED\b"),
    (r"电池|锂电|NP-?F550|\bbatter\w*", r"电池|NP-?F550|\bbatter\w*"),
    (r"适配器|电源插头|美版|欧版|日版|\badapt[eo]r\b", r"适配器|\badapt[eo]r\b"),
    (
        r"磁力计|地磁|磁传感|磁気|磁気センサ|\bmagnetometer\b",
        r"磁力计|地磁|磁传感|BMM\d+|\bmagnetometer\b",
    ),
    (r"遥控|リモコン|\bremote\b", r"遥控|\bremote\b"),
    (r"主机|主控板|计算单板|计算板", r"主机|整机|主控板|计算单板|计算板"),
    (r"颜色|什么色|配色|\bcolou?rs?\b", r"色|\bcolou?rs?\b"),
    (r"相机|镜头|摄像|カメラ|\bcamera\b", r"摄像|镜头|\bcamera\b"),
    (r"背板|底座", r"背板|底座|\bbase\b"),
    (r"传感器", r"传感器|sensor|BMI\d+|BMM\d+|磁力计"),
    (r"蓝牙|无线|Wi-?Fi|Bluetooth", r"蓝牙|Wi-?Fi|Bluetooth|\bBT\b"),
    (r"众筹|标准版|首发", r"众筹|标准版|首发"),
    (r"TF 卡|存储卡|SD 卡|micro-?sd", r"micro-?sd|存储卡|TF 卡"),
    (r"加速度|陀螺仪|惯性|姿态|\bIMU\b", r"加速度|陀螺仪|BMI\d+|\bIMU\b"),
    (r"内存|运存|\bRAM\b", r"内存|LPDDR|RAM"),
    (r"存储(?!卡)|闪存|\beMMC\b", r"板载存储|eMMC|Flash"),
    (r"排母|母座|母头|\bfemale\b", r"排母|母座|母头|\bfemale\b"),
    (r"排针|公座|公头|\bmale\b", r"排针|公座|公头|\bmale\b"),
    (r"连接器|几面|几向|角度|几度|\bsides?\b", r"连接器|°|\bsides?\b"),
    (r"螺丝|螺钉", r"螺丝|螺钉"),
    (r"款式|哪一款|哪款|什么样式|哪种款", r"连接器|套装|\bsides?\b|repair kit|适配器|版本"),
    (r"天线|天線|\bantenna\b", r"天线|IPEX|\bantenna\b"),
    (r"延长线", r"延长线"),
    (r"预装|装好|安装好|已装", r"已安装|安装好|预装"),
    (r"装配|组成|组装", r"组装|装配|组成"),
    (r"配色|壳色", r"颜色|色"),
    (r"数据线|充电线", r"数据线|充电线"),
    (r"胶棒|棒状", r"胶棒"),
    (r"螺母", r"螺母"),
    (r"垫片", r"垫片"),
    (r"维修|修理", r"维修|修理|repair|更换"),
    (r"外形大小", r"产品尺寸|外形尺寸"),
    (r"扳手", r"扳手"),
    (r"屏线|排线", r"排线|屏线|FPC"),
    (r"屏幕|屏总成|面壳", r"屏幕|面壳"),
]
_TOPICS = [(re.compile(a, _FLAGS), re.compile(b, _FLAGS)) for a, b in _TOPICS]
_CAPACITY = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s*([kmgt]i?b)(?!\w)", _FLAGS)
_DEVICE = re.compile(
    r"\b(?:[A-Z]{2,}\d+[\w-]*|ipex(?:-?4)?|fpc|micro[- ]?sd|psram|flash|uno q|atom-lite|rtc|joyc|usb|lpddr\w*)\b",
    _FLAGS,
)
_ATTRIBUTE = re.compile(
    r"是否|型号|有无|有没有|带.*吗|什么版|(?:有|带).{1,32}[吗么？?]|版本说明|标配|壳色|对应|配什么|几颗|多少颗|几粒|件数|根数|条数|个数|含不含|能否|兼容|能用|支持|版本差"
)
_SKIP = re.compile(
    r"(?i:教程|操作步骤|怎么下载|接线|怎么用|如何使用|怎么开机|如何开机|固件|程序|驱动|代码|示例|文件|参数表|手册|原理图|尺寸图|图纸|图片|数据表|协议|文档中心|可否|升级到|"
    r"\b(?:pdf|stl|step|uiflow\w*|micropython|mcp|examples?|manual|download)\b|https?://|[/\\][^\s]*\.\w+)",
    re.ASCII,
)


def codes(text):
    return tuple(dict.fromkeys(m[0].upper() for m in _EXACT.finditer(text)))


def question(text):
    """Only try a variant lookup for short product questions containing whole codes."""
    if len(text) > 320 or _SKIP.search(text):
        return ()
    labels = codes(text)
    if not 1 <= len(labels) <= 6:
        return ()
    rest = _EXACT.sub(" ", text)
    if (
        _PACK.search(rest)
        or _CHANGE.search(rest)
        or _SPEC.search(rest)
        or _COMPARE.search(rest)
        or _ATTRIBUTE.search(rest)
        or any(q.search(rest) for q, _ in _TOPICS)
        or _DEVICE.search(rest)
        or _CAPACITY.search(rest)
        or len(labels) > 1
    ):
        return labels
    return ()


@dataclass(frozen=True)
class Evidence:
    heading: str
    lines: tuple[int, ...]
    owners: frozenset[str]
    text: str
    form: str
    differs: bool = False
    qualified: bool = False


def _cells(line):
    if not (line.startswith("|") and line.endswith("|")) or "\\|" in line:
        return []
    return [c.strip() for c in line[1:-1].split("|")]


def _matrix(lines, start, heading, targets):
    """Recognize both table orientations. Never align a header from another table."""
    head = _cells(lines[start])
    if len(head) < 2 or head[0].upper() != "SKU":
        return
    columns = {}
    for pos, cell in enumerate(head[1:], 1):
        for label in cell.upper().split("/"):
            code = label.strip()
            if code in targets:
                if code in columns:
                    return
                columns[code] = pos
    for n in range(start + 1, min(len(lines), start + 64)):
        row = _cells(lines[n])
        if len(row) != len(head) or row[0].upper() == "SKU":
            break
        if re.fullmatch("[-: ]+", row[0]):
            continue
        if not columns:
            code = row[0].upper()
            if code in targets and all(row):
                yield Evidence(
                    heading, (start, n), frozenset([code]), " ".join(head[1:] + row[1:]), "table"
                )
            continue
        cells = [row[pos] for pos in columns.values()]
        if row[0] and all(cells):
            yield Evidence(
                heading,
                (start, n),
                frozenset(columns),
                " ".join([row[0], *cells]),
                "table",
                len(set(cells)) > 1,
                any(cell in {"/", "-", "--", "—", "N/A"} for cell in cells)
                or any(
                    "/" in head[pos] and re.search(r"、|,|或|/|<br", row[pos])
                    for pos in columns.values()
                ),
            )


def _markdown(raw):
    """Keep one-based Markdown line numbers. Skip code fences and link destinations."""
    lines = [""]
    fence = ""
    for line in raw:
        t = identity.normalized(line.strip())
        if fence:
            if t.startswith(fence) and not t.strip(fence[0]):
                fence = ""
            t = ""
        elif opener := re.match(r"^(?:\x60{3,}|~{3,})", t):
            fence = opener[0]
            t = ""
        lines.append(_LINK.sub(r"\1", t))
    return lines


def _notice(text, owners):
    """A note may describe two mutually exclusive versions on the same line."""
    parts = re.split("[。;]", text)
    matched = []
    for i, part in enumerate(parts):
        if not owners.intersection(codes(part)):
            continue
        matched.append(part)
        # A separately supplied component can be specified in the immediately
        # following sentence. Never inherit another SKU's specifications.
        if (
            set(codes(part)) == owners
            and re.search(r"不包含|不含|另购", part)
            and i + 1 < len(parts)
            and re.match(r"\s*(?:需|须|请)自备", parts[i + 1])
            and not codes(parts[i + 1])
        ):
            matched.append(parts[i + 1])
    return " ".join(matched)


def sources(lines, targets):
    heading = ""
    note = None
    for n, line in enumerate(lines[1:], 1):
        if line.startswith("## "):
            heading = line[3:].strip()
            note = None
        if re.match(r"^\|\s*sku\s*\|", line, _FLAGS):
            yield from _matrix(lines, n, heading, targets)
        notice = line.lstrip("\\").startswith("#>")
        if heading == "包装内容" and notice:
            note = n
        if not (own := targets.intersection(codes(line))):
            continue
        if notice and "SKU" in line.upper():
            for code in sorted(own):
                owner = frozenset([code])
                yield Evidence(heading or "产品提示", (n,), owner, _notice(line, owner), "note")
        elif (
            heading in {"版本变更", "版本记录", "修订记录"}
            and line.startswith("|")
            and "SKU" in line.upper()
        ):
            yield Evidence(heading, (n,), own, line, "change")
        elif heading in {"规格参数", "规格", "产品参数"} and _cells(line):
            yield Evidence(heading, (n,), own, line, "field")
        elif heading == "包装内容":
            if line.startswith("### "):
                block = [n]
                for pos in range(n + 1, min(n + 32, len(lines))):
                    if not lines[pos]:
                        continue
                    if not lines[pos].startswith(("- ", "* ")):
                        break
                    block.append(pos)
                if len(block) > 1:
                    if note and n - note < 32 and not codes(lines[note]):
                        block.insert(0, note)
                    yield Evidence(
                        heading, tuple(block), own, " ".join(lines[i] for i in block), "pack"
                    )
            elif line.startswith(("- ", "* ")) and re.match(
                r"^[-*]\s+(?:SKU\s*:\s*)?" + CODE + r"(?:\s|:|\()", line, _FLAGS
            ):
                yield Evidence(heading, (n,), own, line, "pack")


_LENGTH = re.compile(r"(?<![\w.])\d+(?:\.\d+)?\s*(?:mm|cm|m)\b", _FLAGS)
_PCS = re.compile(r"(?<![\w.])\d+\s*pcs?\b", _FLAGS)
_METRIC = re.compile(r"尺寸|重量|毛重|净重")
_WEIGHT = re.compile(r"多重|重多少|重量|净重|毛重|自重|几克|多少克|\bweight\b", _FLAGS)
_PACK_MASS = re.compile(r"\d+(?:\.\d+)?\s*(?:mg|g|kg|克|千克)", _FLAGS)


_METRES = re.compile(
    r"(?<![\w.\-零一二两三四五六七八九十百点])(?P<amount>\d+(?:\.\d+)?|[一二两三四五六七八九十半])\s*"
    r"(?P<unit>毫米|厘米|公分|米(?![零一二三四五六七八九点\d])|(?:mm|cm|m)\b)",
    _FLAGS,
)


def _millimetres(match):
    literal = match["amount"]
    base = "一二三四五六七八九十"
    amount = (
        base.index(literal) + 1 if literal in base else {"半": "0.5", "两": "2"}.get(literal, literal)
    )
    unit = match["unit"].lower()
    scale = 1 if unit in {"mm", "毫米"} else 10 if unit in {"cm", "厘米", "公分"} else 1000
    return Decimal(amount) * scale


def length_variant(text):
    """Match one printed length and one mass kind, with no implicit SKU mapping."""
    if not _WEIGHT.search(text) or codes(text) or _piece_request(text):
        return
    values = list(_METRES.finditer(text))
    if len(values) != 1 or re.search(
        r"约|范围|大于|小于|不超|至少|最长|最短|最多|最重|每米|单价|承重|负载|几条|多少条|几根|几件|"
        r"和|以及|分别|包装盒|包装袋|包装纸|空盒|盒重|皮重|不确定|换算|电流|电压|灯珠|能否|是否|尺寸|总计|总共|盒子|每条|多条|包材|尺码|功率|价格|带负载|多根|几包|[一二三四五六七八九十0-9]+[根条件套包]|\d+\s*pcs|[~～±]|"
        r"\b(?:and|or|per|each|maximum|minimum|capacity|approx|about)\b",
        text,
        _FLAGS,
    ):
        return
    gross = bool(
        re.search(
            r"毛重|(?:带上?|含|连同?|算上|加上)(?:外)?包装|\b(?:gross|packaged|shipping)\b",
            text,
            _FLAGS,
        )
    )
    net = bool(re.search(r"净重|裸重|本体|产品重量|\bnet\b", text, _FLAGS))
    if gross == net or re.search(r"(?:不|无|去|除|减|拆|拿掉).{0,4}包装", text):
        return
    return _millimetres(values[0]), "毛重" if gross else "产品重量"


def length_mass_line(lines, variant):
    """Return a 1-based row only when all length / weight pairs are unambiguous."""
    length, metric = variant
    candidates = []
    heading = ""
    for i, line in enumerate(lines, 1):
        if line.startswith("## "):
            heading = line[3:].strip()
        if heading not in {"规格参数", "产品参数", "规格"} or not line.startswith("|"):
            continue
        cells = _cells(line)
        if len(cells) != 2 or re.sub(r"\s+", "", cells[0]) != "长度/" + metric:
            continue
        seen = set()
        for part in re.split(r"\s*(?:<br\s*/?>|，|,)\s*", cells[1], flags=re.IGNORECASE):
            key, _, value = part.partition("/")
            point = _METRES.fullmatch(key.strip())
            if not point or not _PACK_MASS.fullmatch(value.strip()):
                return
            mm = _millimetres(point)
            if mm in seen:
                return
            seen.add(mm)
        if length in seen and len(seen) > 1:
            candidates.append(i)
    if len(candidates) == 1:
        return candidates[0]


def _measure(text):
    lengths = _LENGTH.findall(text)
    counts = _PCS.findall(text)
    if len(lengths) == 1 and len(counts) <= 1:
        return lengths[0].replace(" ", "").lower(), (
            counts[0].replace(" ", "").lower() if counts else ""
        )


def _correspondence(lines, codes_on_page, targets):
    """Connect a specification to one printed kit name or length/pack count.

    Each code has to be declared independently. Missing variants, duplicate
    names or ambiguous lengths cannot be assigned by product-list order.
    """
    packs = {}
    all_codes = {c.upper() for c in codes_on_page}
    for proof in sources(lines, all_codes):
        if proof.form != "pack" or len(proof.owners) != 1:
            continue
        code = next(iter(proof.owners))
        if code in packs:
            return
        if line := next((n for n in proof.lines if lines[n].startswith("### ")), None):
            match = re.fullmatch(
                r"###\s+(.+?)\s*\((?:SKU\s*:\s*)?" + re.escape(code) + r"\)",
                lines[line],
                _FLAGS,
            )
            if not match:
                return
            packs[code] = (line, match[1].casefold(), None)
        elif key := _measure(proof.text):
            packs[code] = (proof.lines[0], None, key)
    if packs.keys() != all_codes:
        return
    heading = ""
    for n, line in enumerate(lines):
        if line.startswith("## "):
            heading = line[3:].strip()
        if heading not in {"规格参数", "产品参数", "规格"}:
            continue
        cells = _cells(line)
        if len(cells) != 2:
            continue
        label, values = cells
        if not _METRIC.search(label):
            # A bare mass is usable only when labelled by both length and
            # count. It does not establish shipping weight or weight per unit.
            if not (_measure(label) and _PCS.search(label) and _PACK_MASS.fullmatch(values)):
                continue
            label += " 重量"
        parts = re.split(r"\s*(?:<br\s*/?>|，|,)\s*", values, flags=re.IGNORECASE)
        resolved = {}
        for part in parts:
            name, _, _ = part.partition(":")
            name = name.removesuffix("(含电池)").strip().casefold()
            key = _measure(part.partition("/")[0] if label.startswith("长度") else label)
            matches = [
                k
                for k, (_, title, m) in packs.items()
                if title
                and ":" in part
                and name == title
                or m
                and key
                and key[0] == m[0]
                and (not key[1] or key[1] == m[1])
            ]
            if len(matches) == 1:
                resolved.setdefault(matches[0], []).append(part)
        for code in targets:
            if len(resolved.get(code, [])) == 1:
                origin = packs[code][0]
                yield Evidence(
                    heading, (origin, n), frozenset([code]), label + " " + resolved[code][0], "linked"
                )


_FIELDS = {
    "gross_weight": re.compile(r"毛重|包装重量|\bgross\b", _FLAGS),
    "product_weight": re.compile(r"产品重量|净重|(?<=\))\s*重量|net weight", _FLAGS),
    "dimensions": re.compile(r"产品尺寸|外形尺寸|机身尺寸", _FLAGS),
    "package_size": re.compile(r"包装尺寸|包装大小", _FLAGS),
}
_SIZE = re.compile(r"尺寸|长宽高|外形大小|包装大小|三围|\b(?:size|dimensions?)\b", _FLAGS)
_PIECE = re.compile(
    r"(?:每|单独一?|一|单)(?:个|条|颗|根|片|件|支|只|粒)|单重|单品|均摊|单体|"
    r"单独|部件|组成件|不带电池|裸机|本体以外|空(?:盒|箱)|包装(?:盒|箱|袋|纸)?(?:本身|自身|自重)|\b(?:per|each|single)\b",
    _FLAGS,
)
_NEGATIVE = re.compile(
    r"(?:不(?:是|要|用|问|看|需要|想|考虑|包括)|别(?:给我?|看|算)|而非|排除|忽略|去掉|非)"
    r"\s*(?:要|想|知道|了解|问|查|看|给我|它的|该款的){0,3}\s*"
    r"(?:(?:产品|外?包装|整机|机身|机器|本体|裸机)(?:本身|自身)?的?(?:尺寸|重量|长宽高|三围|净重|毛重|自重)"
    r"|净重|毛重|单(?:根|件|条|个|只|片|支)的?(?:重量|重)?|外?包装)"
)
_COUNT = re.compile(
    r"(?<![\w.])(\d+|[〇零一二两三四五六七八九十百千]+)\s*(?:根|条|支|只|件|片)", _FLAGS
)
_NUMBERS = {s: str(n) for n, s in enumerate("〇一二三四五六七八九十")} | {"两": "2"}


def _piece_request(text):
    # A per-piece length and a pack's total mass may be requested together.
    # Ignore the length modifier only if the mass has its own explicit scope.
    if re.search("总共|一共|总重|合计|整包|整套|合起来", text):
        text = re.sub(r"(?:每|单|一)(?:根|条|支|件|片)(?:线|的)?(?:有多长|多长|长度)", " ", text)
    return _PIECE.search(text) or re.search("兼容|每套里的|其中的|配件本身", text)


def _capacity_checks(text):
    """Keep each capacity literal bound to its printed component, even on shared pages."""
    for amount, unit in _CAPACITY.findall(text):
        value = r"(?<![\w.])" + re.escape(amount) + r"\s*" + unit + r"(?!\w)"
        if re.search(r"内存|运存|\b(?:RAM|LPDDR\w*)\b", text, _FLAGS):
            value += r"\s*(?:LPDDR\w*|RAM|内存|运存)"
        elif re.search(r"存储|闪存|\b(?:eMMC|flash)\b", text, _FLAGS):
            value += r"\s*(?:eMMC|flash|存储|闪存)"
        yield re.compile(value, _FLAGS)


def _requirements(text, metrics):
    tests = [pattern for query, pattern in _TOPICS if query.search(text)]
    tests.extend(_FIELDS[key] for key in metrics if key in _FIELDS)
    if metrics:
        for count in _COUNT.findall(text):
            amount = _NUMBERS.get(count, count)
            tests.append(
                re.compile(r"(?<![\w.])" + amount + r"\s*(?:pcs?\b|根|条|片|只|支|件|[x×])", _FLAGS)
            )
    if re.search(
        r"几(?:个|件|条|根|只|套|支|片|对|枚)|多少(?:个|条|根|只|件|支|片)|数量|件数|根数|条数|个数|几包|how many|\bpcs?\b",
        text,
        _FLAGS,
    ):
        tests.append(re.compile(r"\d\s*(?:[x×]|pcs?|颗|件|个|条|根|只)", _FLAGS))
    return tests


def _measures(text):
    fields = packaging.requested(text)
    if _WEIGHT.search(text) and not {"product_weight", "gross_weight"}.intersection(fields):
        fields.append(
            "gross_weight" if re.search("毛重|包装|gross", text, _FLAGS) else "product_weight"
        )
    if _SIZE.search(text) and not {"dimensions", "package_size"}.intersection(fields):
        fields.append("package_size" if "包装" in text else "dimensions")
    return fields


def _packet(group, lines, page, owners):
    at = sorted({i for item in group for i in item.lines})
    if not at or len(at) > 60 or at[-1] - at[0] > 64 or sum(len(lines[i - 1]) for i in at) > 16384:
        return
    # Keep all original table cells in their original order. Trim only
    # padding and mark any omitted nonblank lines inside the citation range.
    shown = []
    for pos, i in enumerate(at):
        if pos and any(s.strip() for s in lines[at[pos - 1] : i - 1]):
            shown.append("…")
        line = lines[i - 1].strip()
        shown.append(re.sub(" +", " ", line) if line.startswith("|") else line)
    row = knowledge._passage(
        page,
        {
            "line_start": at[0],
            "line_end": at[-1],
            "heading": group[0].heading,
            "page": None,
            "snippet": "\n".join(shown),
        },
        0,
        {},
    )
    row.update(match_scope="sku", sku="/".join(owners), matched_skus=list(owners), source_lines=at)
    if len(owners) == 1:
        row["selected_sku"] = owners[0]
    if any(e.qualified for e in group):
        row.update(match_scope="product_page", review_required=True)
        row.pop("selected_sku", None)
        row["sku"] = page.get("sku")
    return row


def evidence(db, page, codes_on_page, q, targets, body):
    """Return original passages only. The first code in a shared header is not a default."""
    response = {
        "results": [],
        "total": 0,
        "outcome": "insufficient_evidence",
        "resolved_filters": body.filters,
        "clarification": "同一产品页列出多个型号，未能在所查型号下核实全部条件。可以分开查询具体字段或核对原文。",
    }
    # 整个问题的型号都须同时满足页头与显式筛选，不能只回答交集中的一部分。
    eligible = {code.upper() for code in codes_on_page}
    if sku := body.filters.get("sku"):
        eligible.intersection_update(codes(identity.normalized(sku)))
    if not targets or not targets <= eligible:
        return response
    labels = tuple(x for x in codes_on_page if x.upper() in targets)
    record = db.execute(
        "SELECT text FROM extracted WHERE asset_id=? AND parser=?", (page["asset_id"], PARSER_VERSION)
    ).fetchone()
    if not record or len(record[0]) > 524288:
        return response
    raw = record[0].split("\n")
    text = _EXACT.sub(lambda m: " " if m[0].upper() in targets else m[0], q)
    text = re.sub(re.escape(page["product"]), " ", text, flags=_FLAGS)
    text = re.sub(r"(?:不含|不算|不包括)包装(?:的)?(?:重量)?", "净重", text)
    text = _NEGATIVE.sub(" ", text)
    metrics = _measures(text)
    if metrics and _piece_request(text):
        response["clarification"] = (
            "未确认所查单件或部件的独立测量值。请勿按件数平分整包重量或用整机数据代替。"
        )
        return response
    assembly = packaging.assembly(text, mass_attribute=True) if metrics else set()
    if (
        metrics
        and not assembly
        and re.search(r"电池|单板|配件|附件|遥控器|电源适配器|\bbattery\b", text, _FLAGS)
    ):
        return response
    if re.search(
        r"(?<!\w)v\d|\b(?:rev(?:ision)?)\b|[<>]|仅限|除外|(?:不|别)要|兼容|能不能用|[a-z]+-?\d+[\w-]*[+_.-]",
        text,
        _FLAGS,
    ):
        return response
    capacities = list(_capacity_checks(text))
    if capacities and re.search(
        r"保修|价格|售后|续航|存储卡|闪存卡|(?:SD|TF)\s*卡|\b(?:SSD|HDD|warranty|price|micro[- ]?sd|sd|tf|battery)\b",
        text,
        _FLAGS,
    ):
        return response
    checks = _requirements(text, metrics) + capacities
    devices = {d.casefold() for d in _DEVICE.findall(text)}
    devices.update(c.casefold() for c in codes(text))
    compare = len(targets) > 1 or bool(_COMPARE.search(text))
    change = bool(_CHANGE.search(text))
    pack = bool(_PACK.search(text))
    # Require an actual passage-level match for remaining model numbers.
    # An unrelated code must not be dropped to force a successful result.
    groups = {}
    lines = _markdown(raw)
    selection = list(sources(lines, targets))
    if metrics:
        selection.extend(_correspondence(lines, codes_on_page, targets))
    for item in selection:
        line = item.text.casefold()
        if metrics:
            proved = {key for key, pattern in _FIELDS.items() if pattern.search(line)}
            if proved and (
                proved.isdisjoint(metrics)
                or (assembly and not packaging.supports_configuration(assembly, line))
            ):
                continue
        if (
            item.form == "table"
            and "天线座" in line
            and "天线" in text
            and not re.search("座|接口|连接器|ipex|fpc", text, _FLAGS)
        ):
            continue
        if capacities:
            if not all(test.search(line) for test in capacities):
                continue
            if re.search(r"自备|另购|不包含", line) and re.search(
                r"标配|随附|自带|出厂|预装|comes? with", text, _FLAGS
            ):
                continue
        hits = sum(bool(t.search(line)) for t in checks)
        if devices and not all(
            re.search(r"(?<![\w.+-])" + re.escape(d) + r"(?![\w+-])", line, _FLAGS) for d in devices
        ):
            continue
        if checks and not hits:
            continue
        if not checks and not devices and not (compare or change or pack or "规格" in text):
            continue
        if not (hits or devices or compare):
            if change and item.form != "change":
                continue
            if pack and item.form not in {"note", "pack"}:
                continue
        key = (item.form, item.heading, item.lines[0] if item.form == "table" else 0)
        groups.setdefault(key, []).append(item)
    ranked = []
    for (form, _, _), group in groups.items():
        if form == "table" and compare and not checks and not devices and any(e.differs for e in group):
            group = [e for e in group if e.differs]
        if set().union(*(e.owners for e in group)) != targets:
            continue
        if not all(
            any(target in e.owners and test.search(e.text) for e in group)
            for target in targets
            for test in checks
        ):
            continue
        if row := _packet(group, raw, page, labels):
            exact = (
                change and form == "change" or pack and form == "pack" or compare and form == "table"
            )
            priority = {"note": 5, "table": 4, "pack": 3, "field": 2, "linked": 2, "change": 1}
            if (
                not checks
                and not devices
                and len(targets) == 1
                and not (
                    change
                    or _COMPARE.search(text)
                    or re.search(
                        r"清单|包装内容|标配什么|几件|哪些|什么配件|配件是|包含什么|规格|contents",
                        text,
                        _FLAGS,
                    )
                )
            ):
                row["review_required"] = True
            ranked.append(((not row.get("review_required"), exact, priority[form]), row))
    if ranked:
        rows = [r for _, r in sorted(ranked, key=lambda item: item[0], reverse=True)]
        response.update(total=len(rows), results=rows[: body.limit])
        if not rows[0].get("review_required"):
            response["outcome"] = "found"
            response.pop("clarification")
    return response
