"""Bind a physical measurement to its subject, independently of the other fields.

Only select labels. Unboxed questions use the documented product fields. They
do not establish that a bare board or a particular accessory was weighed.
"""

import re

_FLAGS = re.ASCII | re.IGNORECASE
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
_OTHER = (
    rf"{ACCESSORY}|配件|附件|底座|支架|表带|电池|屏幕|显示|像素|图像|安装|外壳|开槽"
    r"|随附|附赠|附带|配套|线缆|线材|(?:网|充电|数据|电源|连接|转接|供电|杜邦)线"
    r"|插头|插座|插口|连接器|引脚|焊盘|喇叭|麦克风|摄像头|传感器"
    rf"|空{_BOX}|{_BOX}(?:自身|本身|清单|内容)|\bempty {_EN_BOX}|\b{_EN_BOX} (?:alone|itself|only)"
    r"|负载|载重|载荷|负重|承重|抓取|抓起|夹持|夹起|能夹|举起|吊起|抬起|提起|拉力|推力|带载"
    r"|称重|能称|可称|量程|去皮|计费|体积重|容积|文件|容量|内存|功率|电流|电压|频率"
    r"|运费|快递费|芯片|封装|快递价格|\bshipping (?:rates?|fees?)\b"
    r"|\b(?:accessor(?:y|ies)|screws?|stickers?|cables?|battery|screen|display|image|pixels?"
    r"|connectors?|plugs?|straps?|chargers?|brackets?|stands?|speakers?|cameras?|sensors?"
    r"|payload|load|lift|carry|support|capacity|tare|volumetric|dimensional|file|flash|memory|ram)\b"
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
_JOIN = re.compile(r"以及|还有|[、，,和与及/&+]|\b(?:and|or|vs\.?|versus|plus)\b", _FLAGS)
_AXES = re.compile(
    r"长[、,，和x×* ]*宽[、,，和x×* ]*高|\blength[, x×*]+width[, x×*]+(?:and )?height\b", _FLAGS
)
_SKIP = re.compile(
    r"不要|不需要|不问|不是|而非|别给|不看|\b(?:not (?:the )?(?!including)|ignore)\b", _FLAGS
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


def _phrases(sentence):
    """Distinguish a new subject from a shared qualifier, including postfix ones."""
    parts = _JOIN.split(sentence)
    coupled = len(parts) > 1 and _MEASURE.search(sentence)
    for index, part in enumerate(parts):
        if not part.strip() or _SKIP.search(part):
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
    keys = {key for s in re.split(r"[?？。;；!\n]", text) for key in _fields(s)}
    return [k for k in CUES if k in keys]
