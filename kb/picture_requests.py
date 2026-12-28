"""Resolve requests for original product pictures from the authorized image view.

The image role, source caption and source line are different kinds of evidence.
A filename never identifies a product. A unique GIF does not prove an action.
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import TYPE_CHECKING

from . import catalog, editions, identity, media
from .drawing_names import author_icon

if TYPE_CHECKING:
    from .files import FileQuery

_FLAGS = re.ASCII | re.IGNORECASE
# A bare drawing can be a PDF. Only the explicit image noun opts in here.
_DRAWING = re.compile(
    r"(?:(?P<dimension>(?:外形|产品)?尺寸图|(?:外形)?寸法図|\bdimensions?(?: drawing| diagram)?\b)|"
    r"(?P<schematic>原理图|电路图|回路図|\bschematics?\b))"
    r"\s*(?:的?\s*(?:图片|原图|预览图)|[のを]?\s*画像(?:ファイル|データ|として|で)?|"
    r"\b(?:preview\s+)?(?:images?|pictures?)\b)",
    _FLAGS,
)
_FOREIGN = re.compile(
    r"原理图|电路图|尺寸|回路図|寸法図|框图|时序图|图纸|包装|对比|比较|协议|寄存器|代码|教程|控件|"
    r"数据手册|规格书|图像处理|生成|绘制|作图|截图|拍摄|摄像头拍|烧录|知识库|服务中心|"
    r"\b(?:schematics?|dimensions?|packaging|comparison|pdf|zip|datasheets?|"
    r"uiflow[\d.]*|python|examples?|tutorials?|protocol|block diagram)\b|"
    r"\.(?:gif|jpe?g|webp|png|bmp|svg)\b",
    _FLAGS,
)
_INFORMATION = re.compile(
    r"为何|为什么|多少|多久|多大|几个|几张|需要接|对应哪|接哪|什么|是否|支持|规格|"
    r"分辨率|尺寸|电压|电流|格式|大小|参数|示例|哪[一几]?页|哪些|哪个(?!文件)|"
    r"图(?:里|中|上)(?!的?[第那])|按图|根据|参照|解释|如何使用|转换|能不能用|"
    r"兼容|处理|播放|显示(?!器|屏)|加载|上传|拍照|读取|传输|保存到|存在哪个|图片编辑|"
    r"何[本個枚がをで]|どのピン|使い方|教えて|手順|方法|解像度|画質|サイズ|容量|保存先|"
    r"どんな|形式[はがを]|表示|作成|編集|加工|圧縮率|変換|再生|読み込|撮影|[撮作]って|"
    r"アップロード|ダウンロードできない|"
    r"\b(?:what|why|which|does|support\w*|resolution|format|pixels?|how many|"
    r"how much|according to|based on|save[ds]?|stored|captured|render|"
    r"display\s+(?:an?|the|my|this|images?|gifs?|photos?|pictures?)|"
    r"play|convert|generate|upload|resize|edit|create|take)\b",
    _FLAGS,
)
_HOW = re.compile(r"如何|怎么|怎样|どう|\bhow\b", _FLAGS)
_DELIVER = re.compile(
    r"求|找|给|提供|发我|发张|来张|拿到|想看|想要|存一下|在哪|哪里|一张|下载|"
    r"ください|下さい|見たい|どこ|\b(?:show|send|share|give|get|find|where|want|need)\b",
    _FLAGS,
)
_PIN = re.compile(
    r"(?:端口|管脚|引脚|针脚|脚位)(?:说明|定义|映射|排列|配置|分布|示意)?|"
    r"\bpin[ -]?(?:out|map|mapping|layout)\b|ピン(?:配置|配列|アサイン)",
    _FLAGS,
)
_WIRING = re.compile(
    r"(?:接线|配线|连接|连线|接続|配線)(?:方式|示意|参考)?(?=图|図|配图|图片)|"
    r"\b(?:wiring|connection)(?: diagram)?\b",
    _FLAGS,
)
_MANUAL = re.compile(
    r"(?:产品|用户|使用|操作|安装|电子说明)?(?:说明书|手册)|取扱説明書|\b(?:user['’]?s? )?manual\b",
    _FLAGS,
)
_GALLERY = re.compile(
    r"产品图库|产品相册|相册|(?:アルバム|ギャラリー)(?:で|にある|内の)?|(?:製品|商品)の?(?:写真|画像)|"
    r"\b(?:product pictures?|album)\b|" + media._GALLERY.pattern,
    _FLAGS,
)
_JA_DELIVERY = re.compile(
    r"(?:[をがは]\s*)?(?:"
    r"(?:ダウンロード|入手)(?:したい(?:です)?|できますか|して(?:ください|下さい))|"
    r"(?:ほしい|欲しい|見たい)(?:です|のですが)?|(?:見せて|送って)(?:ください|下さい|いただけますか|もらえますか)|"
    r"お願い(?:します|できますか)|ください|下さい"
    r")\s*[。?!！]*$"
)
_GIF = re.compile(r"动图|动画|アニメーション|\b(?:gifs?|animations?)\b", _FLAGS)
_FIGURE = re.compile(
    r"图(?!书|层|案|像|标|形|纸)|照片|図|画像|写真|\b(?:pictures?|photos?|images?|diagrams?|figures?)\b",
    _FLAGS,
)
_ILLUSTRATION = re.compile(
    r"灯序|灯珠编号|三轴|方向|朝向|接线|装配|组装|安装|零(?:部)?件|开关机|下载模式|示意图|插图|图示|"
    r"\b(?:assembly|orientation|download mode)\b",
    _FLAGS,
)
_ORDINAL = re.compile(
    media._ORDINAL.pattern
    + r"|(?:第\s*)?([0-9]{1,3}|[一二三四五六七八九]?十[一二三四五六七八九]?|[一二三四五六七八九])"
    r"\s*(?:枚目|番目)(?:\s*だけ)?|\b(first|second|third|fourth|fifth|[0-9]{1,3}(?:st|nd|rd|th))\b|"
    r"首图|主图|第一幅|最后一张",
    _FLAGS,
)
_NUMBERED = re.compile(
    r"\b(photos?|pictures?|images?|figures?)\b(?:\s+(?:number\s+|no\.?\s*)?|\s*#\s*)"
    r"([0-9]{1,3})(?![\w+/-]|\.\w)",
    _FLAGS,
)
_IMAGE_FORMAT = re.compile(
    rf"\b(?:in|as)\s+(?:the\s+)?(?:original\s+)?({media._FORMAT.pattern})(?:\s+format)?(?:\s+only)?\b"
    r"(?=\s*(?:$|[.?!,;。]|\b(?:of|for)\b))|"
    rf"({media._FORMAT.pattern})\s+(?:format(?:\s+only)?|only)\b|"
    rf"({media._FORMAT.pattern})\s*格式(?=\s*[。.!！]*$)|"
    rf"(?:只接受|只要)\s*({media._FORMAT.pattern})(?:\s*格式)?|"
    rf"({media._FORMAT.pattern})\s*(?:の原本|形式)で",
    _FLAGS,
)
_WORDS = ("first", "second", "third", "fourth", "fifth")


def _text(q):
    return identity.normalized(catalog._query_text(q))


def _format_request(text):
    def keep_extension(m):
        # IN and AS can identify an interface or model suffix. Only treat
        # them as prepositions following an explicit picture noun.
        if (m[1] or m[2] or m[3]) and not any(
            p.search(text, 0, m.start()) for p in (_FIGURE, _GALLERY, _GIF)
        ):
            return m[0]
        return " " + m[m.lastindex] + " "

    return _IMAGE_FORMAT.sub(keep_extension, text)


def _role(text):
    if drawing := _DRAWING.search(text):
        return drawing.lastgroup
    if _MANUAL.search(text):
        return "manual"
    if _PIN.search(text):
        return "pinout"
    if _WIRING.search(text):
        return "diagram"
    if (
        _GALLERY.search(text)
        or re.search(r"照片|\b(?:pictures?|photos?)\b", text, _FLAGS)
        or "写真" in text
        and _JA_DELIVERY.search(text)
    ):
        return "gallery"
    if _GIF.search(text) or _ILLUSTRATION.search(text):
        return "illustration"


def requested(q: str) -> bool:
    """Require a picture object, not a question about a device or its pin values."""
    if not q or len(q) > 2048:
        return False
    text = _text(q)
    scan = _DRAWING.sub(" ", _format_request(text))
    if (
        _FOREIGN.search(scan)
        or _INFORMATION.search(scan)
        or media._PICTURE_DETAIL.search(text)
        or media._IMAGE_SPEC.search(text)
        or media.page_request(text)
        # A model can contain the word Display. The Japanese ending of
        # "want to download" is not a how-to instruction for a screen.
        or media.image_task(_JA_DELIVERY.sub(" ", text))
    ):
        return False
    if _HOW.search(text):
        # A drawing may be the explicit second clause or the object of
        # "showing how to ...". Never infer it from a how-to alone.
        tail = re.split(r"[,，。?？;；]", text.rstrip(" ?？。!！"))[-1]
        if not (
            _DELIVER.search(tail)
            and (_FIGURE.search(tail) or _GIF.search(tail))
            and not _HOW.search(tail)
            or re.search(r"\b(?:showing|of) how to\b", text, _FLAGS)
            and _DELIVER.search(text)
        ):
            return False
    role = _role(text)
    if not role:
        return False
    if role in {"dimension", "schematic"}:
        # Component-specific dimensions require the existing page/byte checks.
        return not (role == "dimension" and media.dimension_subject(q))
    if (
        _GALLERY.search(text)
        or _GIF.search(text)
        or media._FORMAT.search(text)
        or (role == "gallery" and _JA_DELIVERY.search(text))
    ):
        return True
    if role == "pinout":
        # Bare "pinout" can mean a pin assignment, and a bare drawing
        # may also be available as a PDF. Preserve their normal routes.
        if re.search(r"图片|原图|[一那这]张|図|画像|\b(?:pictures?|images?|photos?)\b", text, _FLAGS):
            return True
        return bool(_FIGURE.search(text) and _DELIVER.search(text))
    return bool(
        _FIGURE.search(text) and (role != "gallery" or _DELIVER.search(text) or _ORDINAL.search(text))
    )


def _position(m):
    if m[1] or m[2]:
        return media._number(m[1] or m[2])
    if m[3] in _WORDS:
        return _WORDS.index(m[3]) + 1
    if m[3]:
        n = int(m[3][:-2])
        suffix = "th" if 11 <= n % 100 <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
        return n if m[3].endswith(suffix) else 0
    return -1 if m[0] == "最后一张" else 1


def _names(assets, text):
    """Only admit separator changes at word boundaries in a visible full title."""
    labels = catalog._labels(assets, text, mentions_only=True)
    phrases = identity._phrases(text)
    inferred = defaultdict(set)
    for name in {p for group in assets.labels.values() for p in group}:
        shape = identity._shape(name)
        if not shape or len(shape[0]) < 4:
            continue
        for original, label in phrases.get(shape[0], ()):
            if original not in labels and identity._seams(label, identity._CUT) <= shape[1]:
                inferred[original].add(name)
    labels.update(inferred)
    return labels


_PARTS = re.compile(
    r"零(?:部)?件(?:总览|一览|全览|全家福)|(?:全部|所有)零(?:部)?件|\ball[ -]parts\b", _FLAGS
)
_ACCESSORIES = {"clip": "夹子", "kit": "套件", "stand": "支架", "base": "底座", "keyboard": "键盘"}

# Use the same part distinctions as the printed schematic links. An expansion
# role alone also covers embedded controllers, and an accessory can be any of
# several boards. Keep those narrower names tied to explicit labels.
_BOARD_PARTS = {
    "mainboard": re.compile(
        rf"主机板|{catalog._BOARD}|核心部分|主基板|メイン(?:基板|ボード)|\bmain-board\b", _FLAGS
    ),
    "base": re.compile(catalog._BASE, _FLAGS),
    "accessory": re.compile(r"配件|付属品|\baccessor(?:y|ies)\b", _FLAGS),
    "expansion": re.compile(
        r"[拓扩]展板|拡張(?:基板|ボード)|\b(?:ext(?:ension)?|expansion)[ _-]+board\b", _FLAGS
    ),
}
_ACCESSORY_PARTS = tuple(pattern for role, pattern in media._PARTS if role == "accessory")


def _board_parts(text):
    for role, pattern in _BOARD_PARTS.items():
        if pattern.search(text):
            yield role, pattern
    for pattern in _ACCESSORY_PARTS:
        if pattern.search(text):
            yield "accessory", pattern


def needs_drawings(q: str) -> bool:
    """A component on an explicit schematic image may need its visible PDF label."""
    if not requested(q):
        return False
    text = _text(q)
    return _role(text) == "schematic" and any(_board_parts(text))


def _parts_owner(assets, text):
    """A kit name can precede the family in a separate clause.

    Both parts of the exact title and the accessory noun are required.
    Do not interpret an independently named product as a suffix.
    """
    choices = []
    for name in assets.owners:
        family, _, part = name.partition(" ")
        noun = _ACCESSORIES.get(part.split(" ")[-1])
        if (
            not noun
            or noun not in text
            or family not in text
            or part not in text
            or " " not in part
            or part in assets.labels
            or family in assets.skus
        ):
            continue
        spans = catalog._word_spans(text, [family, part])
        if [label for _, _, label in spans] != [part, family]:
            continue
        rest = catalog._without(text, spans)
        rest, count = re.subn(r"[这那](?:个|套|款)" + noun, " ", rest)
        if count == 1:
            choices.append(name + " " + rest)
    return choices[0] if len(choices) == 1 else text


def _compound(assets, text):
    """Expand a translated accessory name only into a complete declared product."""
    text = re.sub(r"配件(?:包|套装|套件)", " accessory kit ", text)
    text = " ".join(text.split())
    if _PARTS.search(text):
        text = _parts_owner(assets, text)
    if _WIRING.search(text):
        # Require the *complete* board name, including the interface token.
        def board(m):
            name = m[1] + " " + m[2]
            if name in assets.owners and m[2] not in assets.labels:
                return name
            return m[0]

        text = re.sub(
            r"(?<![\w.+/-])([\w.-]+)\s*(?:加|搭配|配上)\s*([a-z]{2,6})\s*[拓扩]展板",
            board,
            text,
            flags=_FLAGS,
        )
    return text


# Match action and component terms against the reviewed description, not the
# title or subject (which often just repeat the product and filename).
_EQUIVALENTS = [
    (re.compile(pattern, _FLAGS), term)
    for pattern, term in (
        (r"开关机|开机[、和与/]关机", "开机 关机"),
        (r"\bpower[ -]?on\b", "开机"),
        (r"\b(?:power[ -]?off|shutdown)\b", "关机"),
        (r"(?:进入?|切换到)?下载模式|\bdownload[ -]mode\b", "下载模式"),
        (r"(?:灯珠|灯)(?:排列顺序|顺序|编号)", "灯序"),
        (r"组装|\bassembly\b", "装配"),
        (r"主机", "主控"),
        (r"按住", "长按"),
        (r"按下", "按"),
        (r"(?<=电平)(?=传感器)", " "),
        (r"(?:三轴|3轴|坐标轴)的?(?:方向|朝向)", "三轴方向"),
        (r"\bimu (?:axis |axes )?orientation\b", "imu 三轴方向"),
    )
]


def _canonical(text):
    for pattern, word in _EQUIVALENTS:
        text = pattern.sub(word, text)
    return text


_FRAMING = re.compile(
    r"产品(?:介绍|页(?:面)?|文档)|(?:文档|手册)(?:中|里|上)|原来的|原始|原件|"
    r"只要(?=原图|图片)|原图|(?<!装)配图|示意图|图片|照片|那张|这张|一张|有个|演示|操作|对照|参考|"
    r"发给我|给我|发我|帮我|能否|能不能|可以|麻烦|需要|查找|下载链接|链接|下载(?!模式|程序)|"
    r"看下|一下|找出来|看看|找下|在哪[里儿]?|哪里|请问|拿到|列出|全部|所有|"
    r"请|想|我|用|要|找|拿|发|给|求|存|看|有|吗|呢|吧|能|它|的|里|[中上](?=的|\s)|张|图|"
    r"を|の|ください|下さい|見たい|画像|図|写真|"
    r"(?:['’]s\b)|\b(?:(?:in|on) the|where do i|(?:could|can) (?:i|you)|the|please|of|for|from|show|showing|"
    r"send|give|share|copy|get|find|me|how to|put|into|to|images?|pictures?|photos?|"
    r"diagrams?|figures?|where|is|are|original|product|page|files?|all|list)\b",
    _FLAGS,
)
_CONTEXT = re.compile(
    r"(?:给)?\s*(?:画|做|设计)(?:转接板|外壳|机壳|支架)(?=\s*[,，。])|"
    r"(?:是)?怎么(?:排(?:列)?|连(?:接)?|装进|装入)|(?:跟|和|与)(?=设备)|"
    r"[,，]\s*(?:用于|用来|放进|插入)(?:产品|展示|介绍)?(?:页面?|文档|演示|宣传册|手册)[。?？]*$"
)
_NOUN = {
    "manual": _MANUAL,
    "pinout": _PIN,
    "diagram": _WIRING,
    "gallery": _GALLERY,
    "dimension": _DRAWING,
    "schematic": _DRAWING,
}
_TERM = re.compile(r"[a-z0-9]+(?:[-.+/][a-z0-9]+)*|[\u3400-\u9fff]+")


def _terms(text, role):
    text = _JA_DELIVERY.sub(" ", text)
    if _PARTS.search(text):
        text = _PARTS.sub(" 零件总览 ", re.sub(r"还没装|尚未装配", " ", text))
    if role in _NOUN:
        text = _NOUN[role].sub(" ", text)
    text = _GIF.sub(" ", media._FORMAT.sub(" ", _ORDINAL.sub(" ", text)))
    text = _canonical(text)
    text = _FRAMING.sub(" ", text)
    if re.search(r"""[^\s,，。！？?!:：;；、.()"“”]""", _TERM.sub(" ", text)):
        return None
    terms = _TERM.findall(text)
    # An unbound variant or SKU in the query cannot be justified by a
    # picture caption, even if that caption mentions a related model.
    if editions.codes(text) or any(
        re.fullmatch(r"v?\d+(?:\.\d+)*|adv|s", t) or catalog._EXTRA_VARIANT.fullmatch(" " + t)
        for t in terms
    ):
        return None
    return tuple(terms)


def _eligible(row, role, terms, text):
    if row.get("role") != role:
        return False
    info = row.get("media") or {}
    if role == "manual":
        return info.get("context") == "illustrated_manual" and not terms
    if info.get("context") or info.get("language_proof"):
        return False
    if role == "schematic":
        if author_icon(info.get("filename") or catalog._value(row, "filename")):
            return False
        # A block diagram can sit in the schematic section of a product page.
        label = " ".join((catalog._value(row, "filename"), info.get("label") or ""))
        if media._BLOCK_DIAGRAM.search(label.replace("_", " ")):
            return False
    if role in {"dimension", "schematic"}:
        return not terms and info.get("role", role) == role
    caption = _canonical((info.get("reviewed_caption") or "").casefold())
    # Some approved captions name individual sensors rather than their
    # category. Only reuse a category explicitly bound by the media policy.
    if caption:
        for kind, pattern, label in media._REVIEWED:
            if (
                kind == role
                and pattern.search(text)
                and media.matching_attachments([row], {media.IMAGES}, text)
            ):
                caption += " " + _canonical(label.casefold())
    if role == "diagram" and not re.search("接线|连接|配线|连线", caption):
        return False
    for term in terms:
        if term == "零件总览":
            if not (
                _PARTS.search(caption)
                or "装配" in caption
                and re.search(r"(?:^|[_ -])all[_ -]parts\.", catalog._value(row, "filename"), _FLAGS)
            ):
                return False
        elif term.isascii():
            if not re.search(r"(?<![\w+.\/-])" + re.escape(term) + r"(?![\w+.\/-])", caption, _FLAGS):
                return False
        elif term not in caption:
            return False
    return True


_EDITION_FIELDS = {"product", "sku", "version", "hardware_version", "commit", "locale", "repo"}
_ADDRESS_FIELDS = {"asset_id", "path", "path_in_repo"}


def _album(row):
    """An ordered source page within one product release.

    Different SKUs can be interleaved on a single printed page. An explicit
    SKU restricts that page before counting. Without a source binding, do
    not merge separate SKU sequences by product name alone.
    """
    versions = (catalog._value(row, k) for k in ("version", "hardware_version"))
    return (
        row.get("product"),
        *(catalog._version_number(v) or catalog._fold(v) for v in versions),
        row.get("commit"),
        row.get("locale"),
        row.get("repo"),
        row.get("lifecycle") == "superseded" or row.get("is_current") is False,
        row.get("evidence_collection"),
        row.get("evidence_path"),
        row.get("evidence_sha256"),
        row.get("evidence_source_rev") or row.get("source_rev"),
        None if row.get("evidence_path") and row.get("evidence_sha256") else row.get("sku"),
    )


def _at_position(rows, pos, filters):
    if not pos:
        return [], False
    address = {k: v for k, v in filters.items() if k in _ADDRESS_FIELDS}
    if address:
        # A pinned file identifies its album, not its position. Count all
        # pictures in that album and validate the file again afterwards.
        pins = {_album(r) for r in catalog.filter_assets(rows, address, include_history=True)}
        rows = [r for r in rows if _album(r) in pins]
    pages = defaultdict(list)
    for row in rows:
        pages[_album(row)].append(row)
    result = []
    uncertain = len(pages) > 1
    for page in pages.values():
        if not all(isinstance(r.get("evidence_line"), int) and r["evidence_line"] > 0 for r in page):
            continue
        if pos > len(page):
            continue
        line = page[pos - 1 if pos > 0 else -1]["evidence_line"]
        result.extend(r for r in page if r["evidence_line"] == line)
    return result, uncertain or len(result) > 1


def _visible_images(assets, history):
    # Filter before discovering aliases. A missing or foreign row must not
    # introduce a name for a different attachment from the same product.
    rows = [
        r
        for r in assets
        if r.get("collection") == media.IMAGES
        and r.get("source") == "product-media"
        and r.get("kind") == "image"
        and r.get("availability", "available") == "available"
    ]
    if not isinstance(assets, catalog.CatalogView) or len(rows) != len(assets):
        assets = catalog.CatalogView(rows)
    return assets if history else assets.default_releases


def _consistent_type(row):
    mime = catalog._fold(row.get("mime")).partition(";")[0].strip()
    if not mime:
        return True
    ext = catalog._fold(catalog._value(row, "ext"))
    if ext in {"jpg", "jpeg"}:
        return mime in {"image/jpeg", "image/jpg"}
    return mime == "image/" + ext


def _source_page(row):
    """A product, SKU and exact source snapshot, shared only by its own links."""
    info = row.get("media") or {}
    line = row.get("evidence_line")
    if (
        info.get("role") != "schematic"
        or author_icon(info.get("filename") or catalog._value(row, "filename"))
        or any(info.get(k) for k in ("grouped", "legacy", "context", "language_proof"))
        or row.get("evidence_collection") != media.PRODUCTS
        or type(line) is not int
        or line < 1
        or not re.fullmatch("[a-f0-9]{64}", row.get("evidence_sha256") or "")
    ):
        return None
    key = tuple(
        row.get(k)
        for k in (
            "product",
            "sku",
            "evidence_path",
            "evidence_sha256",
            "evidence_source_rev",
            "source_rev",
        )
    )
    retired = row.get("lifecycle") == "superseded" or row.get("is_current") is False
    return (*key, retired) if all(key) else None


def _drawing_links(drawings, query):
    links = defaultdict(list)
    if any(
        scope and media.DRAWINGS not in scope
        for scope in (query.collections, query.evidence_collections)
    ):
        return links
    for row in catalog.filter_assets(drawings, {}, query.include_history):
        if (
            row.get("collection") == media.DRAWINGS
            and row.get("source") == "product-media"
            and row.get("kind") == "schematic_pdf"
            and row.get("availability") == "available"
            and row.get("mime") == "application/pdf"
            and catalog._fold(catalog._value(row, "ext")) == "pdf"
            and (page := _source_page(row))
        ):
            stem, _, ext = catalog._fold(catalog._value(row, "filename")).rpartition(".")
            if stem and ext == "pdf":
                links[page, stem].append(row)
    return links


def _named_parts(row):
    info = row.get("media") or {}
    label = info.get("label") or ""
    if label == (info.get("filename") or catalog._value(row, "filename")):
        # "base" is also used inside filenames of ordinary module circuits.
        label = re.sub(r"\bbase\b", " ", label.replace("_", " "), flags=_FLAGS)
    label += " " + (info.get("reviewed_caption") or "")
    # The printed label may begin with the model's own name, e.g. "X Base".
    label = catalog._fold(label).replace("_", " ")
    owner = catalog._fold(row.get("product")).replace("_", " ")
    return set(_board_parts(label.replace(owner, " ")))


_PAGE_SUFFIX = re.compile(r"[_ -](?:page|sch)[_ -](0*[1-9][0-9]{0,3})$")


def cited_pdf(row, drawings, query):
    """Resolve a numbered sheet image only on its own versioned source page."""
    if not (page := _source_page(row)):
        return None
    stem, _, ext = catalog._fold(catalog._value(row, "filename")).rpartition(".")
    suffix = _PAGE_SUFFIX.search(stem)
    if not suffix or ext != catalog._fold(catalog._value(row, "ext")):
        return None
    links = _drawing_links(drawings, query)
    candidates = links.get((page, stem[: suffix.start()]), ())
    if len(candidates) != 1 or (page, stem) in links:
        return None
    [pdf] = candidates
    if int(suffix[1]) > (pdf["media"].get("pages") or 0):
        return None
    for key in ("hardware_version", "version", "commit"):
        if row.get(key) and pdf.get(key) and not catalog._equal(key, row[key], pdf[key]):
            return None
    if any(role != pdf.get("role") for role, _ in _named_parts(row) | _named_parts(pdf)):
        return None
    return pdf


def _matches_part(row, part, links):
    """Return None for an unproven association, including conflicting roles."""
    if not (page := _source_page(row)):
        return None
    stem, _, ext = catalog._fold(catalog._value(row, "filename")).rpartition(".")
    if not stem or ext != catalog._fold(catalog._value(row, "ext")):
        return None
    # Only strip a terminal page suffix, retaining every version and model
    # token. The full stem may also be a real PDF name; do not break that tie.
    stems = {stem, _PAGE_SUFFIX.sub("", stem)}
    proofs = [r for name in stems for r in links.get((page, name), ())]
    if len(proofs) > 1:
        return None
    labels = _named_parts(row)
    roles = set()
    if proofs:
        proof = proofs[0]
        for key in ("hardware_version", "version", "commit"):
            if row.get(key) and proof.get(key) and not catalog._equal(key, row[key], proof[key]):
                return None
        labels |= _named_parts(proof)
        roles.add(proof.get("role"))
    roles.update(role for role, _ in labels)
    if len(roles) != 1 or sum(p in _ACCESSORY_PARTS for _, p in labels) > 1:
        return None
    if part[0] not in roles:
        return False
    if part[0] == "expansion" or part[1] in _ACCESSORY_PARTS:
        return True if part in labels else None
    return True


def select(
    assets: catalog.CatalogView, query: FileQuery, *, drawings=(), schematic=False
) -> dict | None:
    """Select raw image rows. Leave projection, delivery and pagination to files."""
    if not schematic and not requested(query.q):
        return None
    filters = catalog._validate(query.filters)

    def missing():
        return {"outcome": "not_found", "resolved_filters": filters, "results": []}

    if query.collections and media.IMAGES not in query.collections:
        return missing()
    history = query.include_history or catalog._pinned(filters)
    assets = _visible_images(assets, history)
    original = _text(query.q)
    text = catalog.delivery_target(original).strip()
    # Only remove an article at a delivery prefix. Isolated A, I, IN, ON
    # and CAN may instead identify an edition, signal or interface.
    if text != original:
        text = re.sub(
            r"^(?:me\s+)?(?:a|an|any)\s+(?=(?:product|photos?|pictures?|images?|"
            r"schematics?|dimensions?|pinout|gif|copy)\b)",
            "",
            text,
            flags=_FLAGS,
        )
    text = _compound(assets, text)
    labels = _names(assets, text)
    spans = catalog._model_spans(text, labels.keys() | assets.skus.keys())
    codes = {label for _, _, label in spans if label in assets.skus}
    if codes - assets.codes.keys():
        # Member of a shared SKU page. Only the old page-level route can
        # independently verify its source page and attach review_required.
        return None
    names = [labels[label] for _, _, label in spans if label in labels]
    owners = set.intersection(*names) if names else set()
    if len(codes) > 1 or (names and not owners):
        return missing()
    if not owners and not codes and not filters.keys() & (_ADDRESS_FIELDS | {"product", "sku"}):
        return missing()
    # Never erase words in a complete owner to interpret a format phrase.
    text = _format_request(_CONTEXT.sub(" ", catalog._without(text, spans)))
    if codes:
        text = re.sub(r"\bsku\b", " ", text, flags=_FLAGS)
    if schematic:
        # The file planner has already checked the format. Apply the same
        # owner, sheet, ordinal and album rules as for explicit images.
        text, count = media._SCHEMATIC.subn(" ", text)
        if count != 1:
            return missing()
        role = "schematic"
    else:
        role = _role(text)
    if not role:
        return missing()
    if not schematic and role in {"dimension", "schematic"} and len(_DRAWING.findall(text)) != 1:
        return missing()
    parts = list(_board_parts(text)) if role == "schematic" else []
    if len(parts) > 1:
        return missing()
    if parts:
        text = parts[0][1].sub(" ", text)
    positions = [_position(m) for m in _ORDINAL.finditer(text)]
    # Remove the number only after identifying the complete model. Retain
    # the image noun for role checks and do not accept a revision as an index.
    positions.extend(int(m[2]) for m in _NUMBERED.finditer(text))
    text = _NUMBERED.sub(r"\1", text)
    formats = {m[0].casefold().replace("jpeg", "jpg") for m in media._FORMAT.finditer(text)}
    if _GIF.search(text):
        formats.add("gif")
    terms = _terms(text, role)
    if len(positions) > 1 or len(formats) > 1 or terms is None:
        return missing()
    if role == "illustration" and not terms and not _GIF.search(text):
        return None
    if len(owners) == 1:
        filters.setdefault("product", next(iter(owners)))
    if codes:
        code = codes.pop()
        if "sku" in filters and filters["sku"].casefold() != code:
            return missing()
        filters["sku"] = assets.skus[code]
    filters.setdefault("role", role)
    if formats:
        ext = formats.pop()
        if "ext" in filters and filters["ext"] != ext:
            return missing()
        filters["ext"] = ext
    # A filename, format or asset filter cannot turn the third photo into
    # the first. Check these constraints against the selected ordinal.
    scope = {k: v for k, v in filters.items() if k in _EDITION_FIELDS or k == "role"}
    if len(owners) > 1:
        # A file type, format or position cannot resolve a shared alias.
        identity_filters = {
            k: v for k, v in filters.items() if k in _EDITION_FIELDS or k in _ADDRESS_FIELDS
        }
        if identity_filters:
            owners &= {
                r.get("product") for r in catalog.filter_assets(assets, identity_filters, history)
            }
            if not owners:
                return missing()
    candidates = catalog.filter_assets(assets, scope, history)
    # Preserve the existing album list and its language-proof annotations.
    if (
        role == "gallery"
        and not positions
        and any(r.get("media", {}).get("language_proof") for r in candidates)
    ):
        return None
    rows = [
        row
        for row in candidates
        if (not owners or row.get("product") in owners)
        and (
            "sku" not in filters
            or filters["sku"].casefold() in {s.casefold() for s in catalog._skus(row)}
        )
        and _eligible(row, role, terms, text)
    ]
    if parts and rows:
        links = _drawing_links(drawings, query)
        matches = [_matches_part(row, parts[0], links) for row in rows]
        # A missing assignment could renumber all of the following sheets.
        if positions and None in matches:
            return missing()
        rows = [row for row, match in zip(rows, matches, strict=True) if match]
    rows.sort(key=lambda r: (r.get("product", ""), r.get("evidence_line") or 0, r.get("path", "")))
    uncertain_order = False
    if positions:
        rows, uncertain_order = _at_position(rows, positions[0], filters)
    rows = catalog.filter_assets(rows, filters, query.include_history)
    # Reject inconsistent metadata without renumbering any later picture.
    rows = [r for r in rows if _consistent_type(r)]
    if not rows:
        return missing()
    result = {"outcome": "found", "results": rows, "resolved_filters": filters}
    list_album = (
        not positions
        and role in {"gallery", "dimension", "schematic"}
        and query.selection is None
        and not re.search(r"一张|那张|这张|发张|[一1]枚|\b(?:one|single)\b", text, _FLAGS)
        and len({_album(r) for r in rows}) == 1
        and len({r.get("evidence_line") for r in rows}) == len(rows)
    )
    if (
        uncertain_order
        or query.selection != "list"
        and (len(owners) > 1 or len(rows) > 1 and not list_album)
    ):
        result.update(outcome="ambiguous", clarification="请确认具体型号、图片用途或原文中的顺序。")
    return result
