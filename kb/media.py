"""Resolve attachments, API projects and page lookups within the caller's catalog."""

from __future__ import annotations

import re

from . import attachment_words, catalog, dimensions, pdf_query

IMAGES = "product-images"
PDFS = "product-pdfs"
PROTOCOLS = "product-protocols"
DRAWINGS = "schematics"
MANUALS = "datasheets"
UIFLOW = "uiflow2-docs"
PRODUCTS = "products-docs"
PDF_COLLECTIONS = frozenset({PDFS, DRAWINGS, MANUALS})
_IMAGE_FORMATS = {"jpg", "jpeg", "gif", "webp", "png", "bmp"}
_FLAGS = re.IGNORECASE | re.ASCII
_GALLERY = re.compile(
    r"产品(?:主图|首图|配图|附图|图片?|照(?:片)?)|实物(?:图片?|照(?:片)?)|外观(?:图片?|照(?:片)?)|"
    r"主图|首图|展示图|相册[中里]?|\b(?:product (?:images?|photos?)|gallery)\b",
    _FLAGS,
)
# Dotted symbols such as Image.save are API names, not requests for a photo.
# A literal Image.png is resolved by the ordinary exact filename path.
_PHOTO = re.compile(_GALLERY.pattern + r"|\bphotos?\b(?!\.\w)", _FLAGS)
_PICTURES = re.compile(r"(?<![\w.])(?:(product)\s+)?pictures?\b(?!\.\w)", _FLAGS)
_PICTURE_DETAIL = re.compile(
    r"\bpictures?\s+(?:(?:is|are|was|were)\s+)?"
    r"(?:taken|saved|stored|captured|uploaded|generated|displayed|created|"
    r"resolution|pixels?|quality|formats?)\b|\bhow (?:many|much)\b",
    _FLAGS,
)
_PICTURE = re.compile(r"图片|配图|附图|照片|原图|图像|\bimages?\b(?!\.\w)", _FLAGS)
_IMAGE_SPEC = re.compile(
    r"(?:图片|图像)(?:处理|传感器|控制|大小|尺寸|像素|格式|质量|传输|输出)|"
    r"(?:输出|获取|采集)(?:图片|图像)|\bimage (?:sensor|quality|format|resolution)\b",
    _FLAGS,
)
_IMAGE_OBJECT = re.compile(
    r"图片|照片|图像|拍照|拍摄|画像|写真|撮影|\b(?:images?|pictures?|photos?|snapshots?)\b",
    _FLAGS,
)
_IMAGE_ACTION = re.compile(
    r"拍照|拍摄|抓拍|采集|预览|绘制|显示(?!屏|器|模组|模块)|读取|写入|保存|上传|加载|传输|处理|替换|"
    r"定时|延时|锁屏|(?:推送|发送|传|送)(?:到|至)|(?:屏幕|显示器).{0,6}画|"
    r"拍[完下一]|(?:释放|清理).{0,6}(?:内存|缓冲)|(?:图像|图片)控件|"
    r"撮影|表示|プレビュー|取り込|取得|変更|読み込|"
    r"\b(?:captur(?:e[ds]?|ing)|tak(?:e[sn]?|ing)|sav(?:e[ds]?|ing)|"
    r"writ(?:es?|ten|ing)|reads?|draw(?:ing)?|display|render|upload|load|stream|transfer|"
    r"preview|image quality|lock screen|flash(?:ing)?|burn(?:ing)?)\b",
    _FLAGS,
)
_HOW = re.compile(
    r"如何|怎么|怎样|哪[个些种里张块]|为什么|为何|何时|什么|多久|该用|操作|教程|方法|步骤|"
    r"ど[これのう]|には|したい|何[をがで]|手順|関数|"
    r"\b(?:how|which|what|when|where|why|tutorial|steps?|arduino|esphome)\b",
    _FLAGS,
)
_BLOCK_DIAGRAM = re.compile(
    r"(?:总体|整体|系统|硬件|电路|架构)?(?:设计)?框图|\b(?:overall[ _-]+)?(?:design[ _-]+)?block[ _-]+diagram\b",
    _FLAGS,
)
_HANDBOOK = re.compile(
    r"(?:用户|使用|操作|安装)手册|(?:产品)?(?:使用|操作)说明书|电子说明手册|\buser(?:'s)?\s+manual\b",
    _FLAGS,
)
_COMPARISON = re.compile(
    r"(?:产品|新旧版本)?(?:对比|比较)(?:图片|配图|图)|\bcomparison images?\b", _FLAGS
)
_FORMAT = re.compile(r"(?<![\w.])(?:png|webp|jpe?g|gif|bmp)(?!\w)", _FLAGS)
_PACKAGING = re.compile(
    r"(?:英文(?:页面?|相册|文档)(?:中|里|上)?的?\s*)?"
    r"(?:(?:产品)?(?:外)?包装(?:盒|箱)?(?:"
    r"(?:外观)?(?:参考)?(?:图片?|照片)|(?:外观|(?:长)?什么样)(?=[？?。!！\s]*$))"
    r"|\bpackaging (?:photos?|images?)\b)",
    _FLAGS,
)
_TIMING = re.compile(
    r"(?:日文(?:页面?|文档)(?:中|里|上)?的?\s*)?"
    r"(?:(?<![a-z0-9])(?P<bus>i[2²i]c|i2s|spi|uart|can|rs-?485)\s*)?"
    r"(?:(?:通信|通讯)?时序图|タイミング図|\btiming[ -]+diagrams?\b)",
    _FLAGS,
)
_ORDINAL = re.compile(
    r"第\s*([一二三四五六七八九]?十[一二三四五六七八九]?|[零一二三四五六七八九]|[0-9]{1,3})\s*张"
)
_NUMBERS = "零一二三四五六七八九十"


def _number(text):
    if text.isdigit():
        return int(text)
    if "十" not in text:
        return _NUMBERS.index(text)
    left, right = text.split("十")
    return _NUMBERS.index(left or "一") * 10 + _NUMBERS.index(right or "零")


# These narrower intents require a reviewed caption, including when another
# diagram in the same document has the exact same source role.
_CAPTIONS = (
    (
        "illustration",
        r"(?:IMU\s*(?:三轴|坐标轴)?|三轴)(?:的)?(?:方向|朝向|坐标系)(?:示意)?图片?|\bimu (?:axis |axes )?orientation (?:diagram|image)\b",
        "IMU 三轴方向",
    ),
    (
        "illustration",
        r"(?:进入)?下载模式(?:的)?(?:示意)?(?:动图|动画|图片?|(?=\s*gif\b))|\bdownload mode (?:animation|(?=gif\b))",
        "进入下载模式",
    ),
    (
        "illustration",
        r"(?:机械)?(?:装配|组装)(?:步骤|过程|示意)?(?:附图|图片?)|\bassembly (?:steps?|diagrams?|images?)\b",
        "机械装配步骤",
    ),
    (
        "diagram",
        r"高电平(?:信号)?(?:输入)?(?:传感器)?接线(?:示意)?图片?",
        "高电平信号输入传感器接线方式",
    ),
    (
        "diagram",
        r"低电平(?:信号)?(?:输入)?(?:传感器)?接线(?:示意)?图片?",
        "低电平信号输入传感器接线方式",
    ),
    ("diagram", r"编码电机接线(?:示意)?图片?", "编码电机接线示例"),
    ("dimension", r"模组尺寸(?:示意)?图片?", "模组尺寸"),
)
_REVIEWED = [(role, re.compile(pattern, _FLAGS), label) for role, pattern, label in _CAPTIONS]
_DRAWING = re.compile(r"(?<!尺寸)图纸(?:在哪(?:里|儿)?|怎么下(?:载)?|地址|链接)?")
_ROLES = (
    ("block_diagram", _BLOCK_DIAGRAM),
    (
        "pinout",
        re.compile(
            r"(?:端口|引脚|管脚|脚位)(?:定义|映射|分布|示意)?(?:图片?|图示)|"
            r"\bpinout (?:images?|pictures?|diagram)\b",
            _FLAGS,
        ),
    ),
    (
        "dimension",
        re.compile(
            r"(?:外形|产品|机械|结构|模型)?尺寸(?:示意图片?|图纸|图片?|(?=\s*的?\s*(?:pdf|png)\b))|"
            r"\bdimension(?:al|s)? (?:drawings?|pictures?|diagram)\b",
            _FLAGS,
        ),
    ),
    ("diagram", re.compile(r"(?:接线|连接)(?:示意)?图片?|\bwiring diagram\b", _FLAGS)),
    (
        "schematic",
        re.compile(
            r"(?:原理图|电路图)(?:的?图片?|预览图|附图|截图|片)|\bschematic (?:images?|pictures?)\b",
            _FLAGS,
        ),
    ),
    ("gallery", _PHOTO),
)
_PROCEDURE = re.compile(
    r"为什么|多[大少]|怎么(?:画|用|显示|连接|保存|生成)|如何(?:画|用|显示|连接|保存|生成)|教程|示例|分析|识别|图像处理|分辨率|是否|支持"
)
_PDF = re.compile(r"(?a:\bpdf\b)|\.pdf\b", _FLAGS)
_SCHEMATIC = re.compile(r"原理图|电路图|回路図|\bschematics?\b", _FLAGS)
_JA_DRAWING = re.compile(
    r"(?P<name>[^,，、。?!！？\n]{1,160}?)\s*の\s*(?P<role>回路図|(?:外形)?寸法図)"
    r"(?:\s*(?:の\s*)?(?P<pdf>pdf))?[。.]?",
    _FLAGS,
)
_PARTS = (
    ("expansion", re.compile(r"[拓扩]展板|\bext(?:ension)?[ _-]+board\b", _FLAGS)),
    ("accessory", re.compile(r"底板|\bbottom[ _-]+board\b", _FLAGS)),
    ("accessory", re.compile(r"小板")),
    ("accessory", re.compile(r"灯板")),
    ("accessory", re.compile(r"中间层|\bmid[ _-]?layer\b", _FLAGS)),
)
_MANUAL = re.compile(r"手册|规格书|\b(?:data[ -]?sheets?|manuals?)\b", _FLAGS)
_PROTOCOL = re.compile(r"协议|寄存器|指令格式|\b(?:registers?|protocol|command format)\b", _FLAGS)
_UI = re.compile(r"\buiflow\s*2(?:\.0)?\b", _FLAGS)
_EXAMPLE = re.compile(
    r"示例(?:程序|代码|工程)?|例程|示范代码|工程文件|样例|\b(?:example|sample)s?\b", _FLAGS
)
_BLOCK = re.compile(r"积木|图形化|(?:\b|\.)(?:m5f2|blockly|blocks?)\b", _FLAGS)
_CODE = re.compile(r"(?:Micro)?Python|\.py\b|代码|源码", _FLAGS)
_PAGE = pdf_query.PAGE
_LOCATION = pdf_query.LOCATION
_ASK = re.compile(r"下载|给我|取回|发我|文件|工程|查找|列出|\b(?:download|files?|projects?)\b", _FLAGS)


def page_number(q):
    match = _PAGE.search(q)
    if match and (
        _PDF.search(q)
        or ((diagram := _TIMING.search(q)) and diagram.end() <= match.start())
        or _SCHEMATIC.search(q)
        or _MANUAL.search(q)
        or re.search(r"协议|\bprotocols?\b", q, _FLAGS)
    ):
        return pdf_query.ordinal(match)
    return None


def page_request(q):
    return bool(_LOCATION.search(q)) or page_number(q) is not None


def has_image(q):
    return (
        _PICTURE.search(q)
        or _PICTURES.search(q)
        or any(p.search(q) for _, p in _ROLES)
        or any(p.search(q) for _, p, _ in _REVIEWED)
    )


def _board_part(q):
    """Only a single explicit drawing part can narrow a schematic request."""
    if not _SCHEMATIC.search(q) or re.search(
        r"主板|主机|底座|转接板|源文件|工程|说明|描述|\b(?:main ?board|base|pcb)\b", q, _FLAGS
    ):
        return None
    matches = [(role, pattern) for role, pattern in _PARTS if pattern.search(q)]
    return matches[0] if len(matches) == 1 else None


def image_task(q):
    """Recognize an instruction that manipulates an image on a device."""
    return bool(
        _IMAGE_OBJECT.search(q)
        and _IMAGE_ACTION.search(q)
        and _HOW.search(q)
        and not _GALLERY.search(q)
        and catalog.file_location_target(q) == q.strip()
    )


def _delivery(q):
    """Remove a purpose clause, never unknown identifiers or version hints."""
    q = catalog.delivery_target(q)
    q = re.sub(
        r"[，,。]\s*(?:用于|用来|放进|插入|作为|用在|我想拿来|以便)[^，,。？?]*[。？?]*$", " ", q
    )
    q = re.sub(
        r"(?:给|发给)(?:结构|硬件|机械|电子|研发|产品|软件)?(?:工程师|同事|团队)(?:下载|查看|使用|参考)?",
        " ",
        q,
    )
    return re.sub(
        r"能不能|可不可以|允许|可以|直接|原始|原版|导出|提供|取出|能否|顺便|还有|发给我|想看|吗|请问|麻烦|(?:^|[。？，?])要",
        " ",
        q,
    )


def _image_subject(q, role):
    raw = _delivery(q)
    text = _FORMAT.sub(" ", raw)
    target = dimensions.file_part(text) if role == "dimension" else None
    return text, target, _FORMAT.search(raw)


def dimension_subject(q):
    # Use the same words for parsing, filtering and access checks.
    return _image_subject(q, "dimension")[1]


def _image_request(q, role=None, pattern=None):
    pdf = bool(_PDF.search(q))
    where = {PDFS} if pdf else {IMAGES}
    terms = {"role": role} if role else {}
    if role == "block_diagram":
        where = {DRAWINGS} if pdf else {IMAGES}
        if not pdf:
            terms = {}
    if (
        not pdf
        and role in {"dimension", "pinout"}
        and not _PICTURE.search(q)
        and not _PICTURES.search(q)
        and not _FORMAT.search(q)
    ):
        where.add(PDFS)
    text, target, m = _image_subject(q, role)
    if m:
        terms["ext"] = m[0].casefold().replace("jpeg", "jpg")
    if target:
        text = text[: target.start()] + " " + text[target.end() :]
    if pattern:
        text = pattern.sub(" ", text)
    if role == "schematic":
        text = re.sub("主板|主机", " ", text)
    text = _ORDINAL.sub(" ", _PICTURE.sub(" ", _PHOTO.sub(" ", text)))
    return where, terms, text, not pdf and not (target and target.lastgroup == "base")


def media_terms(q):
    """Return exact attachment constraints or None for a prose question."""
    from . import protocol_files

    example = (
        _UI.search(q) and _EXAMPLE.search(q) and (_ASK.search(q) or _BLOCK.search(q) or _CODE.search(q))
    )
    if (
        page_request(q)
        or image_task(q)
        or _PROCEDURE.search(q)
        and not (
            example
            and not re.search(
                "怎么|如何|说明|操作|打开|运行|使用|烧录|教程|支持|上传|为什么|哪些|核对|条件|迁移|移到|挪到|分辨率",
                q,
            )
        )
    ):
        return None
    if "図" in q and (draw := _JA_DRAWING.fullmatch(q.strip())) and draw["name"].strip():
        owner = draw["name"].strip()
        if draw["role"] != "回路図":
            where = {PDFS} if draw["pdf"] else {PDFS, IMAGES}
            return where, {"role": "dimension"}, owner, False
        if draw["pdf"]:
            return {DRAWINGS}, {"ext": "pdf"}, owner + " 原理图", False
        # A bare circuit drawing can be an image or a PDF. Offer both
        # for clarification when more than one original is available.
        return {DRAWINGS, IMAGES}, {}, owner, False
    if not protocol_files.nested_request(q) and (sheet := attachment_words.component_sheet(q)):
        return {MANUALS}, {"kind": "datasheet"}, sheet, False
    if where := protocol_files.request(q):
        return where, {}, q, False
    if (_PACKAGING.search(q) or _TIMING.search(q)) and not (
        _HOW.search(_PACKAGING.sub(" ", catalog.file_location_target(q)))
        or _PROTOCOL.search(q)
        or _MANUAL.search(q)
        or _SCHEMATIC.search(q)
    ):
        if _PACKAGING.search(q):
            return _image_request(q, "gallery", _PACKAGING)
        return {PDFS}, {"role": "other"}, _TIMING.sub(" ", _delivery(q), count=1), False
    if _HANDBOOK.search(q) and not re.search(
        r"如何|怎么|什么|哪(?:个|些)|有无|多久|能否|是多少|怎么用|方法|步骤",
        catalog.delivery_target(q),
    ):
        text = _HANDBOOK.sub(" ", _delivery(q))
        picture = _PICTURE.search(text) or _FORMAT.search(text)
        if picture:
            if _PDF.search(q):
                return set(), {"role": "manual"}, text, False
            return _image_request(q, "manual", _HANDBOOK)
        where = {PDFS} if _PDF.search(q) else {PDFS, IMAGES}
        return where, {"role": "manual"}, text, False
    if _COMPARISON.search(q) and not _PDF.search(q):
        return _image_request(q, "illustration", _COMPARISON)
    for role, pattern, _ in _REVIEWED:
        if pattern.search(q):
            return _image_request(q, role, pattern)
    for role, pattern in _ROLES:
        if pattern.search(q):
            return _image_request(q, role, pattern)
    # A request to obtain pictures identifies an original gallery asset.
    # Capability questions such as "Can it take pictures?" keep their
    # normal evidence route.
    if (
        (picture := _PICTURES.search(q))
        and not _PICTURE_DETAIL.search(q)
        and (
            picture[1]
            or catalog.file_location_target(q) != q.strip()
            or catalog.delivery_target(q) != q
        )
    ):
        return _image_request(q, "gallery", _PICTURES)
    if _PICTURE.search(q):
        if _IMAGE_SPEC.search(q) or re.search(
            r"是什么|是多少|为多少|哪种|(?a:\b(?:what|which)\b)", q, _FLAGS
        ):
            return None
        return _image_request(q)
    if part := _board_part(q):
        role, pattern = part
        return {DRAWINGS}, {"role": role}, pattern.sub(" ", _delivery(q)), False
    if _DRAWING.search(q) and not re.search(
        r"原理图|版本|版次|硬件|结构|机械|模型|设计|电路|PCB|\b(?:step|stl|cad|dwg)\b", q, _FLAGS
    ):
        # Bare “图纸” covers incompatible targets. Keep the drawings and
        # dimension sheets visible for clarification before a download.
        return {DRAWINGS, PDFS}, {}, _DRAWING.sub(" ", _delivery(q)), False
    if example:
        ext = "m5f2" if _BLOCK.search(q) else "py" if _CODE.search(q) else None
        text = _BLOCK.sub(" ", _CODE.sub(" ", _EXAMPLE.sub(" ", _UI.sub(" ", q))))
        text = re.sub(r"工程|文件|程序", " ", text)
        return (
            {UIFLOW},
            {"kind": "source_code", "role": "example", **({"ext": ext} if ext else {})},
            text,
            True,
        )
    if (
        _PROTOCOL.search(q)
        and _ASK.search(q)
        and not _PDF.search(q)
        and not re.search(
            r"是多少|是什么|哪(?:个|种)|几位|波特率|地址|0x[0-9a-f]+|\b(?:what|which|address|baud)\b",
            q,
            _FLAGS,
        )
    ):
        from .protocols import file_terms

        return {PROTOCOLS}, {}, file_terms(q), True
    return None


def files(allowed, raw, literal):
    q = raw.get("q", "")
    criteria = raw.get("filters", {})
    if not literal and (target := media_terms(q)):
        where, terms, text, many = target
        raw["q"] = (
            attachment_words.delivery(text).strip()
            if where & {DRAWINGS, MANUALS, PDFS, IMAGES}
            else text.strip()
        )
        if not raw["q"] and where == {DRAWINGS, PDFS} and not (criteria or terms):
            raw["q"] = "全部"
        elif not raw["q"] and not (criteria or terms):
            terms["kind"] = "image" if IMAGES in where else "document"
        if any(k in criteria and criteria[k] != v for k, v in terms.items()):
            return [], raw
        raw["filters"] = criteria | terms
        if many:
            raw.setdefault("selection", "list")
        return [k for k in allowed if k in where], raw
    if not literal and (_MANUAL.search(q) or _SCHEMATIC.search(q) or _PDF.search(q)):
        # Avoid splitting a longer file noun when a source label ends in 规格.
        text = attachment_words.delivery(q).replace("规格书", " 规格书")
        if text.strip() and len(text.strip()) <= 2048:
            raw["q"] = text.strip()
    if not literal and _SCHEMATIC.search(q) and re.search("主机|主板|mainboard", q, _FLAGS):
        # A rejected accessory in a separate clause is not a positive target.
        text = re.sub(r"[，,。]\s*(?:别给|不要|不需要|不用附上|不含)[^，,。？?]*[。？?]*$", "", q)
        if text != q:
            raw["q"] = _delivery(text)
    if raw.get("collections") or criteria.keys() & {
        "asset_id",
        "path",
        "filename",
        "path_in_repo",
        "role",
        "family",
        "source",
    }:
        return allowed, raw
    kind = criteria.get("kind")
    ext = criteria.get("ext", "").lower() if isinstance(criteria.get("ext", ""), str) else ""
    # Unrelated images do not supply aliases to file-type requests.
    if (
        not literal
        and q
        and not (kind == "image" or ext in _IMAGE_FORMATS or _PICTURE.search(q))
        and (
            _MANUAL.search(q)
            or _SCHEMATIC.search(q)
            or _PDF.search(q)
            or kind
            or re.search(
                r"固件|结构|机械|源码|硬件|设计|封装|\.stl|\b(?:firmware|stl|cad|pcb|step)\b", q, _FLAGS
            )
        )
    ):
        allowed = [c for c in allowed if c != IMAGES]
    return allowed, raw


def _localized(assets, purpose, bus=None):
    # Only an explicit label binds the timing diagram to the requested bus.
    candidates = [
        a for a in assets if a.get("media", {}).get("language_proof", {}).get("purpose") == purpose
    ]
    if not bus:
        return candidates
    tag = "i[2²i]c" if re.fullmatch("i[2²i]c", bus, _FLAGS) else re.escape(bus)
    name = re.compile(r"(?<![a-z0-9])" + tag + r"(?![a-z0-9])", _FLAGS)
    return [a for a in candidates if name.search(a["media"].get("label") or "")]


def matching_attachments(assets, where, q):
    if where == {DRAWINGS, IMAGES} and _JA_DRAWING.fullmatch(q.strip()):
        return [
            r
            for r in assets
            if (r.get("kind") == "schematic_pdf" and r.get("role") != "block_diagram")
            or (r.get("kind") == "image" and r.get("role") == "schematic")
        ]
    if _PACKAGING.search(q) and where == {IMAGES}:
        return _localized(assets, "packaging_reference")
    if (timing := _TIMING.search(q)) and where == {PDFS}:
        return _localized(assets, "timing_diagram", timing["bus"])
    if (part := dimension_subject(q)) and any(
        role == "dimension" and pattern.search(q) for role, pattern in _ROLES
    ):
        return [
            a
            for a in assets
            if (review := dimensions.binding(a)) and dimensions.part_match(part.lastgroup, review.part)
        ]
    if labels := {label for _, pattern, label in _REVIEWED if pattern.search(q)}:
        if len(labels) != 1:
            return []
        if "IMU 三轴方向" in labels:
            labels.add("BMM150 和 MPU6886 三轴方向")
        return [
            a
            for a in assets
            if a["collection"] == IMAGES
            and a.get("source") == "product-media"
            and a.get("media", {}).get("reviewed_caption") in labels
        ]
    if IMAGES in where:
        comparing = bool(_COMPARISON.search(q))
        handbook = bool(_HANDBOOK.search(q))
        if comparing and handbook:
            return []
        assets = catalog.attachment_scope(
            assets, "comparison" if comparing else "handbook" if handbook else "ordinary"
        )
    if where == {DRAWINGS} and (part := _board_part(q)):
        # Embedded controllers share a role with expansion boards. Only the
        # printed link label proves which particular part was requested.
        role, pattern = part
        return [
            a
            for a in assets
            if a.get("role") == role and pattern.search(a.get("media", {}).get("label", ""))
        ]
    if where == {UIFLOW}:
        # Do not substitute an API manual for a missing example.
        return [a for a in assets if a.get("role") == "example"]
    if where == {DRAWINGS, PDFS}:
        return [a for a in assets if a["collection"] == DRAWINGS or a.get("role") == "dimension"]
    if _BLOCK_DIAGRAM.search(q):
        return [
            a
            for a in assets
            if _BLOCK_DIAGRAM.search(
                (a.get("filename", "") + " " + a.get("title", "")).replace("_", " ")
            )
        ]
    return assets


def prefer_dimension_pdf(result, query):
    """Prefer the single-sheet drawing over its adjacent first-page image.

    Only for one current edition bound to the same page of the same owner.
    These are different files. An explicit list must still return both.
    """
    if (
        query.include_history
        or query.selection == "list"
        or re.search(r"全部|所有|列出|清单|\b(?:all|list|both)\b", query.q, _FLAGS)
        or len(result["results"]) != 2
    ):
        return
    rows = {r["collection"]: r for r in result["results"]}
    if rows.keys() != {PDFS, IMAGES}:
        return
    doc, picture = rows[PDFS], rows[IMAGES]
    if not all(
        row.get("role") == "dimension"
        and row.get("source") == "product-media"
        and row.get("availability") == "available"
        and not row.get("distribution_notice")
        and not row.get("media", {}).get("legacy")
        for row in (doc, picture)
    ):
        return
    required = ("product", "sku", "evidence_sha256", "evidence_path", "evidence_source_rev")
    if not all(doc.get(k) and doc[k] == picture.get(k) for k in required):
        return
    if any(doc.get(k) != picture.get(k) for k in ("version", "hardware_version", "locale")):
        return
    stem = doc.get("filename", "").removesuffix(".pdf")
    if (
        stem
        and doc.get("media", {}).get("pages") == 1
        and picture.get("filename") == stem + "_page_01.png"
        and doc.get("evidence_line")
        and picture.get("evidence_line")
        and 0 < picture["evidence_line"] - doc["evidence_line"] <= 3
    ):
        result.update(outcome="found", results=[doc])
        result.pop("clarification", None)


def order_attachments(result, q):
    rows = result["results"]
    if not rows:
        return
    if any(r["collection"] == IMAGES for r in rows):
        # Keep the indexed catalog for ordinary gallery lookups. A package
        # can join the album but never stand in for a photo of the device.
        if re.search(r"主图|首图|实物|外观", q) and not _PACKAGING.search(q):
            rows[:] = [r for r in rows if not r.get("media", {}).get("language_proof")]
            if not rows:
                result.update(outcome="not_found")
                result.pop("clarification", None)
                return
        rows.sort(
            key=lambda r: (
                r.get("product") or "",
                r.get("role") != "gallery",
                bool(r.get("media", {}).get("language_proof")),
                r.get("evidence_line", 10**9),
                r.get("path", ""),
            )
        )
        m = _ORDINAL.search(q)
        if (m or "首图" in q) and len({r.get("product") for r in rows}) == 1:
            number = m[1] if m else "1"
            n = _number(number)
            rows[:] = rows[n - 1 : n] if n > 0 else []
            result.update(outcome="found" if rows else "not_found")
            result.pop("clarification", None)


def review_handbook(result):
    """A protocol section can contain a product manual or just AT commands."""
    if not result["results"] or result.get("match_scope"):
        return
    if any(
        r.get("media", {}).get("context") == "protocol_section"
        and not _HANDBOOK.search(r["media"].get("label") or "")
        for r in result["results"]
    ):
        result.update(
            outcome="ambiguous",
            review_required=True,
            match_scope="protocol_section",
            clarification="候选中有通信协议附件，无法确认是整机使用手册。请核对附件名称与适用模块。",
        )


def same_original(result, assets, q):
    """Identical manual downloads can have distinct product-page proofs.

    Keep every eligible proof and path in the result. Distinct editions,
    cross-product requests and unknown files still require clarification.
    """
    rows = result["results"]
    filters = result["resolved_filters"]
    filename = filters.get("filename")
    if not filename or not filename.casefold().endswith(".pdf") or len(rows) < 2:
        return
    outside = q.casefold().replace(filename.casefold(), " ")
    if len(catalog.names_in_query(assets, outside)) > 1:
        return
    for row in rows:
        if (
            not row.get("media")
            or row.get("source") != "product-media"
            or row.get("role") not in {"manual", "component", "protocol"}
            or row.get("availability") != "available"
            or not row.get("sha256")
            or (row.get("collection"), row.get("kind"))
            not in {(MANUALS, "datasheet"), (PDFS, "document")}
        ):
            return
    # The same PDF can be a product manual, an embedded protocol appendix
    # and a component reference. Keep their distinct proofs and scopes.
    editions = {
        (r["sha256"], r.get("hardware_version"), r.get("version"), r.get("locale")) for r in rows
    }
    if len(editions) == 1:
        # For a bare filename put the manual's own attachment before parts
        # lists that cross-reference it. Explicit product bindings win.
        if not filters.keys() & {"product", "sku", "subject"}:
            rows.sort(key=lambda r: r["collection"] != PDFS)
        result.update(outcome="found", distinct_originals=1)
        result.pop("clarification", None)


def document_request(q):
    return bool(
        _PDF.search(q)
        or _MANUAL.search(q)
        or _SCHEMATIC.search(q)
        or page_request(q)
        or _PROTOCOL.search(q)
    )


def text_scope(allowed, body, mode):
    """Keep ambient technical documents out of routine product field lookup."""
    q = body.q
    if body.collections or body.filters.keys() & {
        "asset_id",
        "path",
        "filename",
        "source",
        "subject",
        "family",
        "kind",
        "role",
        "ext",
        "path_in_repo",
    }:
        return allowed
    omit = {IMAGES}
    if mode == "facts" or not document_request(q):
        omit.add(PDFS)
    if not _PROTOCOL.search(q):
        omit.add(PROTOCOLS)
    return [a for a in allowed if a not in omit]


def protocol_parents(assets, proofs, *, images=False):
    """Match a protocol attachment to a current, caller-visible parent.

    The attachment can carry a full protocol title in its product field.
    Project its parent's explicit owner pairs only for the search matcher.
    A matching filename, SKU or title alone is never a relationship.
    """
    parents = {}
    for p in proofs:
        if p["collection"] != PROTOCOLS or p.get("source") != "product-media":
            continue
        key = (p.get("path"), p.get("sha256"), p.get("source_rev"))
        if all(key):
            parents[key] = p if key not in parents else None
    parents_by_file = {}
    for row in assets:
        if (
            not (
                row["collection"] == PDFS
                and row.get("role") == "protocol"
                or images
                and row["collection"] == IMAGES
            )
            or row.get("source") != "product-media"
            or row.get("evidence_collection") != PROTOCOLS
            or row.get("product_sources")
        ):
            continue
        key = (row.get("evidence_path"), row.get("evidence_sha256"), row.get("evidence_source_rev"))
        parent = parents.get(key)
        if not parent:
            continue
        owner = {k: parent.get(k) for k in ("product", "sku", "protocol_sources", "related_products")}
        if sources := owner["protocol_sources"]:
            # Compare the grouped label, then retain the original owner pairs.
            # Never turn individual slash-separated codes into new aliases.
            listed = {part.strip() for part in (row.get("sku") or "").split("/")}
            published = [sku for _, sku in parent.get("_published_owners", ())] or [
                s["sku"] for s in sources
            ]
            codes = {part.strip() for label in published for part in label.split("/")}
            if not codes or "" in codes or codes != listed:
                continue
        elif not owner["product"]:
            continue
        elif owner["sku"] != row.get("sku"):
            # Only the attachment resolver can narrow a joint SKU. The
            # Markdown parent itself still describes the whole product page.
            if (
                not images
                or row.get("media", {}).get("grouped") is not False
                or not row.get("sku")
                or "/" in row["sku"]
                or row["sku"] not in catalog._skus(parent)
            ):
                continue
            parent = dict(parent, sku=row["sku"])
        parents_by_file[row["asset_id"]] = parent
    return parents_by_file


def protocol_owners(assets, proofs):
    """Project only when matching a protocol PDF, not on the returned original."""
    parents = protocol_parents(assets, proofs)
    projected = {}
    for row in assets:
        if parent := parents.get(row.get("asset_id")):
            owner = {
                k: parent.get(k) for k in ("product", "sku", "protocol_sources", "related_products")
            }
            projected[row["asset_id"]] = {**row, **owner, "aliases": []}
    return projected


def pdf_candidates(assets, q):
    """Bind a drawing or named manual before considering words printed inside it."""
    from . import pdf_protocol_pages

    rows = [a for a in assets if a.get("path", "").lower().endswith(".pdf")]
    if protocol := pdf_protocol_pages.bind(rows, q):
        return protocol
    text = q
    selected = {}
    folded = q.casefold()
    exact = {
        a["filename"].casefold()
        for a in rows
        if a.get("filename") and a["filename"].casefold() in folded
    }
    # Some Markdown clients copy "&amp;" from an escaped link label. A
    # literal file takes precedence. Never decode paths or arbitrary entities.
    if not exact and "&amp;" in q:
        text = q = q.replace("&amp;", "&")
        folded = q.casefold()
        exact = {
            a["filename"].casefold()
            for a in rows
            if a.get("filename") and a["filename"].casefold() in folded
        }
    if exact:
        longest = max(exact, key=len)
        if not re.search(
            r"(?<![a-z0-9._+/\\-])" + re.escape(longest) + r"(?![a-z0-9_+/-]|\.[a-z0-9_+-])", q, _FLAGS
        ):
            return [], q, {}
        selected["filename"] = longest
        text = re.sub(re.escape(longest), " ", text, flags=_FLAGS)
    # Named originals, including unreadable ones, must not degrade to any
    # PDF whose page number happens to exist. Never partially match a path.
    if re.search(r"\.pdf\b", text, _FLAGS):
        return [], q, selected
    locate = _LOCATION.search(text) and not _PAGE.search(text)
    bus = re.search(r"协议|\bprotocols?\b", text, _FLAGS)
    figure = next(
        ((role, rx) for role, rx in _ROLES if role in ("pinout", "dimension") and rx.search(text)), None
    )
    if _HANDBOOK.search(text) and not (locate and "芯片" in text):
        selected["role"] = "manual"
    elif locate and not exact and "芯片" in text and re.search("方框图|框图", text):
        # A component block diagram inside a datasheet is not a board attachment.
        selected["kind"] = "datasheet"
        text = text.replace("芯片", " ")
    elif _BLOCK_DIAGRAM.search(text) and not (locate and (exact or _MANUAL.search(text))):
        selected["role"] = "block_diagram"
        text = _BLOCK_DIAGRAM.sub(" ", text)
    elif _SCHEMATIC.search(text):
        selected["kind"] = "schematic_pdf"
        # A block diagram is an independent original, even when the source
        # stores it under the same collection and file type as the schematic.
        rows = [r for r in rows if r.get("role") != "block_diagram"]
        if part := _board_part(text):
            rows = matching_attachments(rows, {DRAWINGS}, text)
            selected["role"] = part[0]
            text = part[1].sub(" ", text)
    elif figure and not exact and not _MANUAL.search(text):
        selected["role"] = figure[0]
        text = figure[1].sub(" ", text)
    elif (
        not (exact or bus or _MANUAL.search(text))
        and (diagram := _TIMING.search(text))
        and (
            ((number := _PAGE.search(text)) and diagram.end() <= number.start())
            or (locate and not pdf_query.mentions(text[: diagram.start()]))
        )
    ):
        rows = _localized(rows, "timing_diagram", diagram["bus"])
        selected["role"] = "other"
        text = _TIMING.sub(" ", text, count=1)
    elif _MANUAL.search(text) and not (
        locate and not re.search(r"数据手册|规格书|\bdata[ -]?sheets?\b", text, _FLAGS)
    ):
        selected["kind"] = "datasheet"
    elif (_MANUAL.search(text) or bus) and not exact:
        # "Manual" includes product documentation and component manuals.
        # It does not encompass unrelated board drawings.
        rows = [a for a in rows if a["collection"] in (MANUALS, PDFS)]
    rows = catalog.filter_assets(rows, selected, True)
    if not rows:
        return [], text, selected
    if bus and not exact:
        # Protocol titles and their PDFs can also be linked as ordinary
        # manuals. Other documents with a word like "frame" are not owners.
        linked = [
            r
            for r in rows
            if r.get("role") == "protocol"
            or re.search(
                r"协议|protocol",
                r.get("filename", "") + " " + (r.get("media", {}).get("label") or ""),
                _FLAGS,
            )
        ]
        if catalog.names_in_query(linked, text):
            rows = linked
    products, target, rest = catalog.shared_target(rows, text)
    if products:
        hints = catalog.resolve_query(rows, text)
        if len(products) == 1:
            selected["product"] = products[0]
        elif not hints.get("sku") or target.casefold() != hints["sku"].casefold():
            return [], text, selected
        for field in ("sku", "version", "hardware_version"):
            if field in hints:
                selected[field] = hints[field]
        rows = catalog.filter_assets(rows, selected, True)
        text = rest
    if locate and not exact and rows and not _SCHEMATIC.search(q):
        rows, text = pdf_query.heading_terms(rows, text)
    if rows and not _SCHEMATIC.search(q) and "role" not in selected and not bus:
        parts = [
            {
                **r,
                "product": r["subject"],
                "sku": None,
                "product_sources": None,
                "related_products": [],
                "aliases": [],
            }
            for r in rows
            if r["collection"] == MANUALS and r.get("subject")
        ]
        names, _, strip = catalog.shared_target(parts, text)
        if len(names) == 1:
            rows = [r for r in rows if r.get("subject") == names[0]]
            selected["subject"] = names[0]
            text = strip
    role = None
    if _SCHEMATIC.search(q):
        if products:
            rows, text = pdf_query.editions(rows, text)
        if re.search("主机|主板|mainboard", q, _FLAGS):
            role = "mainboard"
        elif re.search("底座|base", q, _FLAGS) and not products:
            role = "base"
    if role:
        rows = [r for r in rows if r.get("role") == role]
        selected["role"] = role
        text = re.sub("主机板?|主板|底座|mainboard|base", " ", text, flags=_FLAGS)
    # Several products may point at the same bytes. Return one evidence copy.
    seen = set()
    unique = []
    for row in sorted(rows, key=lambda r: (r["path"], r["asset_id"])):
        identity = row.get("sha256") or row["asset_id"]
        if identity not in seen:
            seen.add(identity)
            unique.append(row)
    return unique, text, selected


def page_hits(db, assets, request, limit, *, parents=(), store=None):
    from . import knowledge, pdf_components, pdf_protocol_pages, pdf_variants, pdf_visual

    identification = []
    q, phrases = pdf_query.quoted(request["q"])
    rows, text, selected = pdf_candidates(assets, q)
    # Document names can themselves contain words like "Page 2". Resolve
    # numbers only in the request remaining after binding that original.
    numbered = list(_PAGE.finditer(text)) if page_number(q) is not None else []
    n = pdf_query.ordinal(numbered[0]) if numbered else None
    if numbered:
        text = _PAGE.sub(" ", text)
    text, phrases = pdf_query.packets(text, phrases)
    hits = []
    count = 0
    if n is not None:
        # Require a declared document identity. Page numbers are local to a
        # revision; an unknown SKU is never an alias for a visible sibling.
        qualifier = pdf_query.page_qualifier(text, phrases)
        bound = request.get("filters", {}).keys() & {
            "product",
            "sku",
            "subject",
            "asset_id",
            "filename",
            "path",
        } or selected.keys() & {"sku", "product", "subject", "filename"}
        if not bound or len(numbered) != 1 or qualifier is None:
            rows = []
        if len(rows) > 1 and n > 0:
            return {
                "outcome": "ambiguous",
                "results": [],
                "total": 0,
                "clarification": "有多份 PDF，请指定原件文件名、型号或硬件版本后再查页码。",
                "resolved_filters": {**request.get("filters", {}), **selected},
            }
    if n is not None and n > 0 and (phrases or qualifier):
        # A numbered question with content must match that same physical
        # page. Do not return its first chunk or search neighbouring pages.
        if rows:
            hits, count = knowledge._page_evidence(
                db,
                {a["asset_id"]: a for a in rows},
                qualifier,
                limit,
                bound=True,
                phrases=phrases,
                page=n,
            )
    elif n is not None and n > 0:
        for a in rows:
            row = db.execute(
                """SELECT c.* FROM chunks c JOIN extracted e USING(asset_id)
                    WHERE c.asset_id=? AND c.page=? AND e.parser=? ORDER BY c.id LIMIT 1""",
                (a["asset_id"], n, knowledge.PARSER_VERSION),
            ).fetchone()
            if not row:
                continue
            count += 1
            if len(hits) < limit:
                hits.append(
                    {
                        "type": "passage",
                        "product": a.get("product"),
                        "sku": a.get("sku"),
                        "score": 1.0,
                        "snippet": row["snippet"],
                        "heading": row["heading"],
                        "citation": knowledge._citation(a, row["line_start"], row["line_end"], n),
                    }
                )
    elif n is None and rows and selected.get("role") == "protocol":
        hits, count = pdf_protocol_pages.locate(db, rows, text, phrases, limit)
    elif (
        n is None
        and rows
        and not phrases
        and selected.get("kind") == "schematic_pdf"
        and (matrix := pdf_components.matrix_pages(db, rows, text, limit, query=q)) is not None
    ):
        hits, count = matrix
    elif n is None and rows:
        # A terse "file.pdf PART17 which page?" can name the exact subject
        # that the catalog already matched. A title alone proves no page.
        if (
            selected.get("filename")
            and not phrases
            and re.fullmatch(r"[a-z0-9_.+-]{3,64}", selected.get("subject", ""), _FLAGS)
            and not pdf_query.focus(text).strip(" ,!?。.？")
        ):
            phrases = (selected["subject"],)
        hits, count = knowledge._page_evidence(
            db, {a["asset_id"]: a for a in rows}, text, limit, bound=True, phrases=phrases
        )
        if (
            not hits
            and len(rows) == 1
            and len(phrases) == 1
            and "filename" in selected
            and selected.keys() <= {"filename", "product"}
        ):
            if store is not None and "product" not in selected:
                hits, count = pdf_visual.locate(store, db, rows[0], request["q"], limit)
            if not hits:
                hits, count = pdf_variants.locate(
                    db, rows[0], request["q"], limit, product=selected.get("product")
                )
        if (
            not hits
            and not phrases
            and selected.get("kind") == "schematic_pdf"
            and selected.get("product")
            and all(r.get("product") == selected["product"] for r in rows)
        ):
            hits, count, identification = pdf_components.locate(db, rows, parents, text, limit)
    return {
        **({"identification": identification} if identification else {}),
        "outcome": "found" if hits else "insufficient_evidence",
        "results": hits,
        "total": count,
        "resolved_filters": {**request.get("filters", {}), **selected},
    }
