"""Bind a physical measurement to its subject, independently of the other fields.

Only select labels. Unboxed questions use the documented product fields. They
do not establish that a bare board or a particular accessory was weighed.
"""

import re
import unicodedata

_FLAGS = re.ASCII | re.IGNORECASE

_INCLUDED = re.compile(
    r"包装(?:内容|清单|包含)|装箱(?:说明|清单)|随(?:产品|机|盒|箱)(?:附|配|带|送)|标配(?:含|带|有)|随附|"
    r"\b(?:package contents|in the box|ships? with|included in the kit|packing list)\b",
    _FLAGS,
)
_BOX_HEADING = re.compile(
    r"包装内容|包装清单|装箱|随附|产品清单|标配|套件清单|配件清单|"
    r"\b(?:packag(?:e|ing) contents|includes?|in the box|packing list)\b",
    _FLAGS,
)
_ITEM = re.compile(
    r"(?:请问\s*)?的?\s*(?:随[盒箱机](?:附带|附送|附|带|配)?|随附|包装(?:盒)?[里中内]|"
    r"包装清单[中里]?|包装内容[里中]?|装箱清单[中里]?|盒子?[里中内])(?:的)?\s*"
    r"(?:(?:一共|总共)?(?:包含|附带|附送|配|有|含|带|送)?了?\s*(?:多少|几)[个根颗条片枚只张块]\s*"
    r"(?P<count>[\u3400-\u9fff]{2,18})|"
    r"(?P<cable>[a-z0-9][a-z0-9 .+-]{0,26}\s*(?:连接|数据)?线|[\u3400-\u9fff]{1,12}线)"
    r"\s*(?:有?多长|的?长度是?多少))\s*[?。!]*",
    _FLAGS,
)
_PACKING_HEADINGS = {"包装内容", "包装清单", "装箱清单"}
_BULLET = re.compile(r"[-*+]\s+[1-9]\d{0,3}\s*[x×*]\s*(.+)", _FLAGS)
_LENGTH = re.compile(
    r"\s*\(\s*(?:[1-9]\d*(?:\.\d+)?|0\.(?=\d*[1-9])\d+)\s*(?:mm|cm|m|毫米|厘米|米)\s*\)", _FLAGS
)


def item_request(text):
    if match := _ITEM.fullmatch(" ".join(text.split())):
        # Preserve separators inside identifiers (USB-C and USB C).
        name = re.sub(r"\s+(?=[\u3400-\u9fff])", "", match["count"] or match["cable"])
        return name.casefold(), bool(match["cable"])


def packing_line(text, request):
    """Require one complete item in a single, unconditional packing list."""
    name, length = request
    answer = None
    heading = None
    inside = False
    for number, raw in enumerate(text.split("\n"), 1):
        line = unicodedata.normalize("NFKC", raw).strip().casefold()
        if line.startswith("#"):
            # Nested conditions and parallel edition lists prevent a single
            # unconditional answer even if the first bullet was a match.
            if inside and line.startswith("###"):
                return
            inside = line.startswith("## ") and line[3:].strip() in _PACKING_HEADINGS
            if not inside and any(label in line for label in _PACKING_HEADINGS):
                return
            if inside:
                if heading:
                    return
                heading = line[3:].strip()
            continue
        if not inside or not line:
            continue
        # Exclude edition labels, footnotes and examples. Never sum across
        # bullets or borrow a length from a different cable.
        if not (bullet := _BULLET.fullmatch(line)):
            return
        item = re.sub(r"\s+(?=[\u3400-\u9fff])", "", bullet[1])
        label = name
        if length:
            item = re.sub(r"^[a-z]{1,5}\d+(?:\.\d+)?-\d+p\s+", "", item)
            # A bare family name followed by 线 also covers its 连接线.
            family = name.removesuffix("线")
            if family.isascii() and item.startswith(family + "连接线"):
                label = family + "连接线"
        if not item.startswith(label):
            continue
        suffix = item.removeprefix(label)
        if answer or (length and not _LENGTH.fullmatch(suffix)) or (not length and suffix):
            return
        answer = {
            "heading": heading,
            "line_start": number,
            "line_end": number,
            "page": None,
            "snippet": raw.strip(),
        }
    return answer


def asks_contents(text):
    return bool(_INCLUDED.search(text)) and not re.search(
        r"重量|重[几多少]|多重|尺寸|长宽|体积|含包装|不含包装|电压|续航|电流|容量|接口|脚位|安装步骤|功耗|量程|范围|温度|几度|精度|分辨率|\b(?:weight|dimensions|capacity|size|voltage|range|temperature|accuracy|flash|memory|mcu)\b",
        text,
        _FLAGS,
    )


def contents_support(text):
    items = [
        re.compile(p, _FLAGS)
        for p in (
            r"电池|\bbatter(?:y|ies)\b",
            r"数据线|连接线|USB\s*线|\bcables?\b",
            r"支架|\bstand\b",
            r"螺丝|螺钉|\bscrews?\b",
            r"电源适配器|充电器|\bchargers?\b",
        )
        if re.search(p, text, _FLAGS)
    ]

    def supports(row, _):
        return bool(
            _BOX_HEADING.search(row["heading"]) and all(p.search(row["snippet"]) for p in items)
        )

    return supports


ACCESSORY = r"贴纸|标签|螺丝|螺钉|螺帽|螺母|开孔|安装孔|贴膜|垫片|磁铁|镜头|卡槽|纸卷|热敏纸|相纸"
_BOX = r"(?:外?包装(?:盒|箱|袋)?|外盒|纸盒|彩盒|盒子?|外箱|纸箱|箱子?)"
_EN_BOX = r"(?:(?:the|its|a) )?(?:(?:outer|retail|shipping) )?(?:packag(?:e|ing)|packing|box|carton)\b"
# Match complete exclusions first. The embedded 包装 in 不含包装 is not
# another subject. With/without can also be coordinated before one shared noun.
_EXCLUDED = (
    r"(?:不(?:包括|包含|含|计入?|计算|考虑|算上?|带|连|加)|(?<!分)别算|无|没有|未含|去掉?|去除|减去|除去|拆掉?|拆去|拿掉|扣除|扣掉)"
    rf"(?:了|掉了?)?\s*{_BOX}|拆封|开箱后|拆包后|未包装|未打包|打包前|包装前"
    rf"|\b(?:without|excluding|minus|out of|outside|not including)\s+{_EN_BOX}"
    r"|\b(?:unboxed|unpacked|unpackaged|boxless)\b"
)
_PACKED = (
    rf"{_BOX}|盒装|装盒|装箱|打包|包裹|快递|邮寄|寄送|寄出|发货|出货|运输|寄件"
    rf"|\b(?:gross|packed|packaged|boxed|shipping|shipment|parcel|{_EN_BOX})\b"
)
_PRODUCT = r"产品|本体|机身|整机|设备|单品|主机|裸机|机器|本身|自身|自己|\b(?:product|unit|device|itself|net)\b"
# A named mass range is sufficient. For a verbal question bind independent
# roles in one clause: measuring action + mass, or weighing action + ability.
# Bare "weigh" can instead be intransitive (how much does it weigh?).
WEIGHING_CAPACITY = (
    r"(?<!标)称[重量]的?(?:范围|量程|能力|[上下]限)"
    r"|(?:重量|质量)(?:测量|称量|称重)?的?(?:量程|范围|[上下]限)"
    r"|\b(?:(?:weight|mass)(?:\s+measurement)?\s+range"
    r"|(?:weighing|(?:weight|mass)\s+measurement)\s+(?:capacity|range|limit)"
    r"|measurement\s+capacity)\b"
)
_WEIGHING = re.compile(WEIGHING_CAPACITY, _FLAGS)
_MASS_TARGET = re.compile(
    r"重量|质量|多[重沉]|重多少|最[重轻]|(?:多少|几)\s*(?:千?克|公斤|k?g\b)"
    r"|\b(?:weight|mass|load|heavy|heaviest|lightest|(?:kilo)?grams?|k?g)\b",
    _FLAGS,
)
_MEASURING = re.compile(
    r"(?<!实)测(?:量|得|到|出)|(?:能够?|可以?|被|所)测|量[出得]|量程"
    r"|\b(?:measures?|measured(?!\s+(?:weight|mass)\b)|measuring|measurable|weighed|weighable)\b",
    _FLAGS,
)
_WEIGH_VERB = re.compile(r"(?P<zh>(?<![标名简俗号])称(?!为))|\bweigh\b", _FLAGS)
_ABILITY = re.compile(
    r"能|可|最[大小多少重轻]|上限|下限|\b(?:can|could|may|able|maximum|minimum|heaviest|lightest)\b",
    _FLAGS,
)
# Consume only individual grammar words during subject validation. A model
# between the object and the verb must still be checked against the catalog.
WEIGHING_WORDS = re.compile(
    r"\b(?:max|min|largest|smallest|biggest|highest|lowest|heaviest|lightest|heavy|"
    r"load|objects?|items?|things?|accurately|i|we|you|may|be|using|measured|weighed|measurable|weighable)\b",
    _FLAGS,
)
_OTHER = (
    rf"{ACCESSORY}|配件|附件|底座|支架|表带|电池|屏幕|显示|像素|图像|安装|外壳|开槽"
    r"|随附|附赠|附带|配套|线缆|线材|(?:网|充电|数据|电源|连接|转接|供电|杜邦)线"
    r"|插头|插座|插口|连接器|引脚|焊盘|喇叭|麦克风|摄像头|传感器"
    rf"|空{_BOX}|{_BOX}(?:自身|本身|清单|内容)|\bempty {_EN_BOX}|\b{_EN_BOX} (?:alone|itself|only)"
    r"|负载|载重|载荷|负重|承重|抓取|抓起|夹持|夹起|能夹|举起|吊起|抬起|提起|拉力|推力|带载"
    r"|(?<!标)称[重量]|(?:能够?|可以?)称|量程|去皮|计费|体积重|容积|文件|容量|内存|功率|电流|电压|频率"
    r"|运费|快递费|芯片|封装|快递价格|\bshipping (?:rates?|fees?)\b"
    r"|\b(?:accessor(?:y|ies)|screws?|stickers?|cables?|battery|screen|display|image|pixels?"
    r"|connectors?|plugs?|straps?|chargers?|brackets?|stands?|speakers?|cameras?|sensors?"
    r"|payload|load|lift|carry|support|handle|capacity|tare|volumetric|dimensional|file|flash|memory|ram)\b"
)
_SCOPE = re.compile(
    rf"(?P<unboxed>{_EXCLUDED})|(?P<other>{_OTHER})|(?P<box>{_PACKED})|(?P<body>{_PRODUCT})",
    _FLAGS,
)
_WEIGHT = (
    r"重量|总重|重多少|多重(?!保护|认证|含义|功能)|多沉|重不重|(?:多少|几)\s*(?:千?克|公斤|k?g\b)"
    r"|\b(?:weighs?|weights?|mass|how heavy|how many (?:kilo)?grams?)\b"
)
_SIZE = r"尺寸(?!图)|长宽高|三围|\b(?:dimensions?|sizes?|l\s*[x×*]\s*w\s*[x×*]\s*h)\b"
_WEAK_SIZE = re.compile(r"大小|多大|\bhow (?:big|large)\b", _FLAGS)

# Individual word cues are also consumed by the independent count resolver.
# Only requested() decides which of the four fields to query.
CUES = {
    "gross_weight": r"毛重|包装重量|(?:gross|package|shipping) weight",
    "product_weight": rf"净重|自重|{_WEIGHT}",
    "package_size": r"包装尺寸|(?:package|shipping) (?:size|dimensions?)",
    "dimensions": _SIZE,
}
_MEASURE = re.compile(rf"(?P<weight>{_WEIGHT})|(?P<size>{_SIZE})", _FLAGS)
_SENTENCE = re.compile(r"[?？。;；!\n]")
_JOIN = re.compile(r"以及|还有|[、，,和与及/&+]|\b(?:and|or|vs\.?|versus|plus)\b", _FLAGS)
_AXES = re.compile(
    r"长[、,，和x×* ]*宽[、,，和x×* ]*高|\blength[, x×*]+width[, x×*]+(?:and )?height\b", _FLAGS
)
_SKIP = re.compile(
    r"不要|不需要|不问|不是|而非|(?<![分区识辨特差类个])别(?:给|返回|列)|不看|忽略|略去"
    r"|\b(?:not (?:the )?(?!including|only)|ignore|omit|leave out)\b",
    _FLAGS,
)
_CONTENTS = re.compile(r"几[只个件片颗套根]|数量|多少个|清单|内容|\b(?:count|contents?)\b", _FLAGS)
_PAIRED = re.compile(
    rf"(?:不[含带连][、/和与][含带连]|[含带连][、/和与]不[含带连])\s*(?P<cn>{_BOX})?"
    rf"|\b(?:with\s*(?:and|or|/)\s*without|without\s*(?:and|or|/)\s*with)\b\s*(?P<en>{_EN_BOX})?",
    _FLAGS,
)
_KEYS = {
    ("body", "weight"): "product_weight",
    ("box", "weight"): "gross_weight",
    ("body", "size"): "dimensions",
    ("box", "size"): "package_size",
}


def measure_qualifier(word):
    """重量和尺寸查询中的包装状态、本体、包装及配件名称。"""
    match = _SCOPE.fullmatch(word)
    return bool(match and match.lastgroup in {"unboxed", "box", "body"} or _PART_NAME.fullmatch(word))


_RANGE = re.compile(r"测量范围|量程|\bmeasurement range\b", _FLAGS)
_AMOUNT = re.compile(r"最[大小多少]|多少|多大|\b(?:maximum|minimum|how much)\b", _FLAGS)
_RANGE_GRAMMAR = re.compile(
    r"的|[上下]限|是|什么|能|可|以|达|到|\s+"
    r"|\b(?:what|is|the|upper|lower|limit|of|can|could|i|we|you|it|with|on|using)\b",
    _FLAGS,
)


def untyped_range(text):
    """Only an otherwise unqualified question can inherit a page's unique range."""
    words, named = _RANGE.subn(" ", text)
    words, action = _MEASURING.subn(" ", words)
    words, amount = _AMOUNT.subn(" ", words)
    return bool(named or (action and amount)) and not _RANGE_GRAMMAR.sub("", words)


def _weighing_clause(part):
    if _WEIGHING.search(part):
        return True
    # A carrying or support limit is a payload, even if a mass unit is given.
    if re.search(r"承重|载重|负重|载荷|负载|\b(?:payload|lift|carry|support)\b", part, _FLAGS):
        return False
    mass = _MASS_TARGET.search(part)
    if mass and _MEASURING.search(part):
        return True
    if verb := _WEIGH_VERB.search(part):
        return bool(_ABILITY.search(part) or (mass and verb["zh"]))
    return False


def weighing(text):
    """Use the same clause boundaries for choosing and excluding mass fields."""
    return any(
        _weighing_clause(part)
        for sentence in _SENTENCE.split(text)
        for part in _JOIN.split(sentence)
        if not _SKIP.search(part)
    )


def _phrases(sentence):
    """Distinguish a new subject from a shared qualifier, including postfix ones."""
    parts = _JOIN.split(sentence)
    coupled = len(parts) > 1 and _MEASURE.search(sentence)
    for index, part in enumerate(parts):
        if not part.strip() or _SKIP.search(part):
            continue
        # Scope a measurement independently of any coordinated net or gross mass.
        if _weighing_clause(part):
            yield "other", set(), False
            continue
        scopes = list(_SCOPE.finditer(part))
        measures = list(_MEASURE.finditer(part))
        # 多大 on its own may refer to voltage or capacity. In 重量多大
        # it is a question about the mass, not a second measurement.
        if not any(m[0] in ("重量", "总重") for m in measures) and (scopes or measures or coupled):
            measures.extend(_WEAK_SIZE.finditer(part))
        if not scopes:
            yield None, {m.lastgroup or "size" for m in measures}, False
            continue
        # A qualifier after an already complete pair can introduce a
        # second pair without punctuation (e.g. 机身重量包装尺寸).
        subject = None
        fields = set()
        last = -1
        final_metric = max((m.start() for m in measures), default=-1)
        for token in sorted(scopes + measures, key=lambda m: m.start()):
            role = token.lastgroup or "size"
            if role in ("weight", "size"):
                fields.add(role)
            else:
                if subject and fields and token.start() < final_metric:
                    yield subject, fields, False
                    fields = set()
                subject = "body" if role == "unboxed" else role
                last = token.start()
        if not fields and _CONTENTS.search(part):
            subject = "other"
        # A shipping preamble supplies context for an unspecified weight,
        # but it does not ask for a second mass beside a named net weight.
        if (
            not fields
            and subject == "box"
            and re.search(r"快递|寄件|发货|邮寄|for shipping", part)
            and index + 1 < len(parts)
            and _SCOPE.search(parts[index + 1])
        ):
            continue
        yield subject, fields, bool(fields and last > final_metric)


def _fields(sentence):
    """Emit the cross product only inside one coordinated group.

    "unit and box weights" shares a quantity. "box weight and size" shares
    a subject. "unit weight and box size" has two independent requests.
    """

    def group():
        for name in subjects or {"body"}:
            if name != "other":
                for field in fields:
                    yield _KEYS[name, field]

    subjects, fields = set(), set()
    for subject, measures, suffix in _phrases(sentence):
        # A suffix can also apply to a preceding unqualified measurement,
        # e.g. "dimensions and weight without packaging".
        boundary = subject == "other" or not (subject or measures)
        separate = subject and (measures or "other" in subjects) and (not suffix or subjects)
        if boundary or (fields and separate):
            yield from group()
            subjects, fields = set(), set()
        if subject:
            subjects.add(subject)
        fields.update(measures)
    yield from group()


def requested(text):
    # Expand lexical contractions before splitting lists. No answer values
    # are read, calculated, subtracted or inferred at this step.
    text = _AXES.sub("长宽高", text)
    text = re.sub(r"(?:毛净|净毛)重", "净重和毛重", text)
    text = text.replace("毛重", "包装重量").replace("净重", "本体重量").replace("自重", "自身重量")
    if not (_MEASURE.search(text) or _WEAK_SIZE.search(text)):
        return []
    # Keep “with and without” in one phrase when it qualifies a different
    # object, such as a battery. Only a package creates a two-subject request.
    text = _PAIRED.sub(lambda m: "包装和本体" if m.lastgroup else " ", text)
    keys = {key for s in _SENTENCE.split(text) for key in _fields(s)}
    return [k for k in CUES if k in keys]


# A box is a packaging qualifier. A removable part establishes a different
# measurement. Match its name and inclusion independently of the page title.
_PART_NAMES = {
    "plate": r"底板|\bbase plate\b",
    "base": r"底座|基座|\b(?:base|dock)\b",
    "stand": r"支架|\b(?:stand|bracket)\b",
    "battery": r"电池(?:组|包)?|\bbatter(?:y|ies)\b",
    "antenna": r"天线|\bantennas?\b",
    "cable": r"线缆|线材|(?:数据|电源|充电|连接)线|\bcables?\b",
    "strap": r"表带|腕带|\bstraps?\b",
    "case": r"外壳|保护套|\b(?:case|enclosure)\b",
    "parts": r"配件|附件|\baccessor(?:y|ies)\b",
    "other": rf"{ACCESSORY}|键盘|电源适配器|充电器|麦克风|扬声器|喇叭|摄像头|屏幕|手柄|风扇",
}
_PART = "|".join(f"(?P<{k}>{v})" for k, v in _PART_NAMES.items())
_PART_NAME = re.compile(_PART, _FLAGS)
_ASSEMBLY = re.compile(
    r"(?:(?P<minus>不(?:包括|包含|含|带|算上?|计入?|加|装)|未(?:包括|包含|装|含|加|带)|无|没有|去掉?|去除|"
    r"拆下|拆除|拆掉?|拆去|卸下|卸掉|移除|拿掉|取下|扣除|扣掉|减去|除去|\b(?:without|excluding|minus|not including)\b)"
    r"|(?P<plus>含有?|包含|包括|带上?|加上?|连同|连|(?<!包)装上?|算上|计入|搭配|\b(?:with|including|plus)\b))"
    rf"\s*(?:了|原装|标配|随附|the |a |its )?\s*(?:{_PART})",
    _FLAGS,
)
_AFTER = re.compile(
    rf"(?:{_PART})\s*(?:被|已)?\s*(?:(?P<minus>拆下|拆除|拆掉|卸下|去掉|移除|取下|拿掉|removed|excluded)"
    r"|(?P<plus>装上|加上|安装后|included|installed))",
    _FLAGS,
)
_BARE = re.compile(
    r"裸机|光机|(?:只(?:有|算|看|称|要)?|仅(?:有|算|称)?|单独|独立|单看|单个)\s*(?:主机|机身|本体)"
    r"|(?:主机|机身)(?:单独|单体|本身)"
    r"|\b(?:bare (?:unit|device|board)|(?:only|just) (?:the )?(?:main )?unit|(?:main )?unit (?:alone|only))\b",
    _FLAGS,
)
_MAIN_ONLY = re.compile(r"(?:^|[（(])\s*(?:主机|main unit)\s*(?:重量|净重|weight|[)）]|$)", _FLAGS)
_MASS = re.compile(r"(?<![a-z0-9.])\d+(?:\.\d+)?\s*(?:千克|公斤|克|(?:m|k)?g\b|grams?\b)", _FLAGS)
_MASS_WORD = re.compile(rf"净重|自重|{_WEIGHT}", _FLAGS)
_NEXT_PART = re.compile(
    rf"\s*(?:、|和|与|及|以及|/|&|\band\b)\s*(?:the )?(?:{_PART})"
    r"(?!容量|参数|规格|电压|续航|类型|尺寸|数量|\s+capacity\b)",
    _FLAGS,
)


def _expand_parts(text):
    """Keep a shared inclusion or exclusion on every named attachment."""
    result = []
    start = 0
    for first in _ASSEMBLY.finditer(text):
        if first.start() < start:
            continue
        result.append(text[start : first.end()])
        start = first.end()
        while more := _NEXT_PART.match(text, start):
            result.append((" 含 " if first["plus"] else " 不含 ") + more[more.lastgroup])
            start = more.end()
    return "".join(result) + text[start:]


def _configuration(text):
    result = set()
    text = _expand_parts(text)
    for pattern in (_ASSEMBLY, _AFTER):
        for m in pattern.finditer(text):
            part = m["other"] or next(name for name in _PART_NAMES if m[name])
            result.add((part, bool(m["plus"])))
    if _BARE.search(text):
        result.add(("body", False))
    return result


def assembly(text, *, mass_attribute=False):
    """Return only qualifiers on a mass request, never on a size alone."""
    if not mass_attribute and not _MASS_WORD.search(text):
        return set()
    # Attachment qualifiers cannot turn an object being weighed into a
    # second request for device weight via requested_keys or mass_prose.
    parts = [
        part
        for part in _JOIN.split(_expand_parts(text))
        if (_MASS_WORD.search(part) or not re.search(_SIZE, part, _FLAGS))
        and (mass_attribute or not _weighing_clause(part))
    ]
    return _configuration(" ".join(parts))


def paired_parts(text):
    """Do not collapse 'with and without' into one attachment state."""
    return any(not m.lastgroup for m in _PAIRED.finditer(text))


def without_parts(text):
    """A battery qualifying the mass does not ask for its capacity."""
    return _ASSEMBLY.sub(" ", _AFTER.sub(" ", _expand_parts(text)))


def supports_configuration(required, source):
    """Match attachment states against one already scoped specification."""
    actual = _configuration(source)
    if _MAIN_ONLY.search(source) and not any(included for _, included in actual):
        actual.add(("body", False))
    return required <= actual and not any((name, not included) in actual for name, included in required)


def mass_row(item, required):
    """Keep the full cell and bind any selected original subreading to it."""
    label = item["attribute"]
    if item["key"] != "product_weight":
        if not _MASS_WORD.search(label) or re.search(r"毛重|包装|负载|承重|\bgross\b", label, _FLAGS):
            return False
        if not (_configuration(label) or _MAIN_ONLY.search(label)):
            return False
    context = label + " " + (item.get("condition") or "")
    parts = re.split(r"\s+/\s+|[;；\n]", item["value"])
    matched = [
        p.strip()
        for p in parts
        if len(_MASS.findall(p + " " + (item.get("unit") or ""))) == 1
        and supports_configuration(required, context + " " + p)
    ]
    if len(matched) != 1:
        return False
    if len(parts) > 1:
        item["matched_condition"] = matched[0]
    return True


def mass_prose(snippet, required):
    """Require a stated mass and its qualifier in one affirmative sentence."""
    for sentence in re.split(r"[。！？；;\n]|(?<!\d)\. ", snippet):
        if "|" in sentence or sentence.startswith("#"):
            continue
        if re.search(_PACKED, re.sub(_EXCLUDED, "", sentence, flags=_FLAGS), _FLAGS):
            continue
        if re.search(
            r"毛重|未提供|未知|不详|并非|不是|可以|可选|可拆|支持拆",
            sentence,
            _FLAGS,
        ):
            continue
        if (
            len(_MASS.findall(sentence)) == 1
            and re.search(
                r"重量|重约|重为|净重|总重|裸机|主机|\b(?:weighs?|weight|mass)\b", sentence, _FLAGS
            )
            and supports_configuration(required, sentence)
        ):
            return True
    return False
