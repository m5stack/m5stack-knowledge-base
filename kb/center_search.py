"""Search already-authorized documentation pages, never turn a guide into a product fact."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from functools import lru_cache

from . import center_downloads, center_pages, knowledge
from .parsers_facts import fold

_COLLECTION = "docs-center"
# Hardware and UIFlow method questions must not be redirected just because they
# contain a product name, “API”, or a word such as “Flash”.
_INTENT = re.compile(
    r"教程|指南|快速(?:开始|入门|上手|入口)|使用手册|文档中心|服务文档|接口文档|开发环境|开发工具|接入流程|"
    r"安装步骤|示例(?:代码|程序)|恢复出厂|烧录|固件升级|编译上传|控制协议|进入下载模式|语音助手|云服务|"
    r"チュートリアル|ガイド|使い方|インストール|工場出荷|書き込み|获取\s*access code|"
    r"\b(?:tutorials?|guides?|walkthrough|quick[ -]?start|getting started|"
    r"factory (?:firmware|reset)|flash(?:ing)? firmware|example (?:code|project)s?|"
    r"aiflow|ezdata[0-9]*|m5burner|stackflow|homeassistant|esphome)\b",
    re.ASCII,
)
_PLATFORM = re.compile(r"\b(?:arduino|espidf|uiflow[12]?|m5unified|m5gfx)\b", re.ASCII)
_NATIVE = re.compile(r"\b(?:arduino|espidf)\b", re.ASCII)
_PYTHON = re.compile(r"\b(?:uiflow[12]?|micropython|python)\b", re.ASCII)
_MEMBER = re.compile(r"\b[a-z_]\w*(?:\.[a-z_]\w*)+\b", re.ASCII)
_CALL = re.compile(_MEMBER.pattern + r"(?=\s*\()", re.ASCII)
_FIELD = re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b", re.ASCII)
_SELECT = re.compile(r"选择|选中|选取|選択|を選|\b(?:choose|pick|select)\b", re.ASCII)
_CHOICE = re.compile(_SELECT.pattern + r"|选哪|该选|应选|选什么|\bwhich\b", re.ASCII)
_SERVICE = re.compile(
    r"固件恢复|恢复(?:初始|原厂)固件|出荷時|初期ファームウェア|ファームウェア.{0,10}復元|"
    r"串口驱动|云平台|语音(?:合成|识别)|デバイス(?:登録|管理)|クラウドサービス|"
    r"开发平台|管理平台|控制台|クラウド|認証|使用例|帐号注册|账户注册|账号注册|"
    r"\b(?:openai|azure|blynk|esptool|aws\s*iot|restful|webhook|access\s*token|"
    r"rest (?:api|endpoint)|api (?:key|endpoint|reference)|(?:web|ai|cloud) (?:ide|console|portal)|"
    r"chat\s*completions?|text\s*to\s*speech|speech\s*to\s*text|mqtt\s*broker)\b",
    re.ASCII,
)
_PROTOCOL = re.compile(
    r"(?:协议|プロトコル|寄存器|レジスタ|命令帧|控制指令|命令格式|通信命令|"
    r"通讯帧|データフレーム|数据帧|指令集|命令码|命令字|波特率|ボーレート)|"
    r"\b(?:0x[0-9a-f]+|protocols?|registers?|commands?|packet format|command set|baud rate|opcodes?)\b",
    re.ASCII,
)
_INTERFACE = re.compile(
    r"串口|通信|通讯|制御|レジスタ|寄存器|"
    r"\b(?:i2c|uart|spi|modbus|rs485|communication|esp[\s-]?now|[akmu]\d{3})\b",
    re.ASCII,
)
_OPERATION = re.compile(
    r"(?:操作|配置|开通|上传|故障|报错|安装|初始化|激活|授权|调试|恢复|编译|设置|发布|流程|排查|生成|"
    r"範例|コマンド|設定|初期化|書き込|手順|ダウンロード|起動|サンプル|導入|対処|エラー)|"
    r"\b(?:install\w*|configur\w*|setup|set up|flash the|publish\w*|upload\w*|"
    r"troubleshoot\w*|enable|deploy\w*|provision\w*|factory|pairing|steps)\b",
    re.ASCII,
)
_TECHNICAL = re.compile(
    r"(?:0[xX][0-9a-fA-F]{2,}\b|[A-Za-z0-9]+(?:_[A-Za-z0-9]+){2,}|"
    r"\b(?:GET|POST|PUT|DELETE)\s+/|/(?:api|v[0-9]+)/|"
    r"指令|コマンド|操作方法|操作步骤|[读写]取寄存器|サンプルコード|"
    r"\b(?:payload|endpoint|request body|call the api|example sketch|firmware image|"
    r"factory firmware|json response|user manual)\b)",
    re.ASCII | re.IGNORECASE,
)
_BOARD = re.compile(
    r"(?:[akmuf]\d{3}\w*|(?:atom|board|core|stick|stamp|tab|cardputer|stackchan|"
    r"dial|paper|uiflow|ezdata|unit|m5)\w*\d\w*)",
    re.ASCII,
)
_ACTION = re.compile(
    r"如何|怎么|安装|配置|入门|操作|部署|接入|例程|示例|设置|串口|项目|字体|分享|文件管理|开发|"
    r"入口|開発|設定|方法|共有|プロジェクト|始め|入門|書き込|"
    r"\b(?:how to|setup|set up|install\w*|configur\w*|examples?|deploy\w*|integrat\w*|"
    r"project\w*|fonts?|shar\w*|access code|bsp)\b",
    re.ASCII,
)
_LANGUAGES = {
    "en": re.compile(r"\b(?:english|en)\b|英语|英文|英語", re.ASCII),
    "ja": re.compile(r"\b(?:japanese|ja)\b|日文|日语|日本語", re.ASCII),
    "zh_CN": re.compile(r"\b(?:chinese|zh[_-]cn)\b|中文|中国語", re.ASCII),
}
_NOISE = re.compile(
    r"文档中心|如何|怎么|查找|请问|教程|说明书|文档|指南|参考手册|リファレンス|步骤|示例|例程|资料|上哪|在哪|"
    r"帮我|给我|一下|什么|哪个|有哪些|能否|有没有|使用方法|使用|方法|云服务|服务|案例|"
    r"チュートリアル|ガイド|使い方|サービス|サンプル|始めたい|"
    r"\b(?:a|about|an|and|as|are|do|does|docs?|documentation|examples?|find|for|from|"
    r"guides?|how|i|in|is|m5stack|of|on|please|references?|services?|show|the|to|tutorials?|use|using|"
    r"what|where|with|set up)\b",
    re.ASCII,
)
_ACCOUNT = re.compile(r"\baccounts?\b|账号|账户|帐号|アカウント", re.ASCII)
_REGISTER = re.compile(
    r"注册|註冊|登録|\b(?:register(?:ed|ing)?|registration|sign[ -]?up|creat(?:e|ing))\b", re.ASCII
)
_TOOLS = {"m5unified", "m5gfx", "m5burner"}
_SPACES = re.compile(r"[\s._-]+")
_ALIAS = re.compile(
    r"\b(?:home[ _-]assistant|esp[ _-]idf|ai[ _-]flow|stack[ _-]flow|m5[ _-]burner)\b", re.ASCII
)
_FLOW = re.compile(r"\b(ui[ _-]?flow|ez[ _-]?data)[ _-]?v?(\d+)(?:\.0)?\b", re.ASCII)
_SUFFIX = re.compile(r"\b([a-z0-9]+)[ _-](se|adv|pro|mini|lite|plus[0-9]*)\b", re.ASCII)
_SKU = re.compile(r"\b([a-z]{1,2}\d{3})-([a-z0-9]+)\b", re.ASCII)
_BRAND = re.compile(r"\bm5(?=core|atom|cardputer|stick|stamp|paper|tab|unit|dial|capsule)", re.ASCII)
_ANCHORS = {
    "aiflow",
    "arduino",
    "espidf",
    "esphome",
    "ezdata",
    "homeassistant",
    "m5burner",
    "m5gfx",
    "m5unified",
    "stackflow",
    "uiflow",
}
_OVERVIEW = {"overview", "usage", "intro", "program", "quick_start", "getting_started"}
# A number of translated guides retain the original English action in the
# filename and H1. Searchable alternatives, never manufactured display titles.
_ACTION_WORDS = {
    "api": "接口",
    "program": "入门 上手",
    "publish": "发布 公開",
    "export": "导出 エクスポート",
    "import": "导入 インポート",
    "serial_monitor": "串口监视器 串口助手 シリアルモニター",
    "restore_factory": "恢复出厂 工場出荷",
    "desktop": "桌面版 桌面端 デスクトップ",
    "getting_started": "快速入门 快速上手",
    "library": "开发库 库管理 ライブラリ",
}


def _normalize(text):
    """Match spelling variants without a prefix search on model or version numbers."""
    text = _ALIAS.sub(lambda m: _SPACES.sub("", m[0]), fold(text))
    text = _FLOW.sub(lambda m: _SPACES.sub("", m[1]) + m[2], text)
    text = _SKU.sub(r"\1\2", text)
    text = re.sub(r"\b([a-z]+\d+)-([a-z])\b", r"\1\2", text, flags=re.ASCII)
    text = _SUFFIX.sub(r"\1\2", text)
    return _BRAND.sub("", text)


def intent(q: str) -> bool:
    """Conservative positive signal for callers that also search product documents."""
    text = _normalize(q)
    if _CALL.search(text):
        # A bare method normally belongs to an API reference. An explicit
        # native toolchain identifies the corresponding programming guide.
        return bool(_NATIVE.search(text) and not _PYTHON.search(text))
    if _SERVICE.search(text) or (
        _TECHNICAL.search(q)
        and not re.search(
            r"引脚|规格|原理图|外形|封装|i2c\s*(?:address|地址|アドレス)|\bpinout\b", text, re.ASCII
        )
    ):
        return True
    if (
        _PROTOCOL.search(text)
        and _INTERFACE.search(text)
        and not re.search(r"支持|规格|兼容|対応|サポート|support|specification|compatible", text)
    ):
        return True
    if _INTENT.search(text) or (
        "m5stack" in text
        and (_ACCOUNT.search(text) or re.search(r"服务|サービス|\bservices?\b", text, re.ASCII))
    ):
        return True
    if center_downloads.requested(text) and re.search(
        r"驱动|软件|ドライバ|\b(?:drivers?|tools?|software|ch9102|cp210x|uiflow[12]?|arduino|ide|"
        r"windows|linux|macos|android|ios)\b",
        text,
        re.ASCII,
    ):
        return True
    if not _PLATFORM.search(text):
        return bool(
            _OPERATION.search(text)
            and not re.search(
                r"多少|是什么|规格|参数|引脚|原理图|封装|几路|対応|仕様|仕様書|サポート|"
                r"\b(?:support\w*|spec\w*|compatible|pins?|pinout|schematic\w*|dimensions?)\b",
                text,
                re.ASCII,
            )
        )
    # The Arduino example catalog is organized by board and feature. Explicit
    # questions about support and product specifications still go to hardware.
    return bool(
        _ACTION.search(text)
        or (
            re.search(r"\b(?:arduino|espidf)\b", text, re.ASCII)
            and re.search(r"\b[a-z]+\d[a-z0-9]*\b", text, re.ASCII)
            and not re.search(r"支持|规格|多少|兼容|support|specification|compatible", text)
        )
    )


def _tokens(text):
    return knowledge._tokens(_SPACES.sub(" ", _normalize(text)))


@dataclass(frozen=True)
class _Query:
    text: str
    locale: str
    words: frozenset[str]
    required: frozenset[str]
    role: str | None
    download: bool
    account: bool
    identifiers: frozenset[str]


@lru_cache(maxsize=2048)
def _identities(names):
    return tuple(frozenset(_tokens(name)) for name in names)


def _query(q, assets):
    text = fold(q)
    locale = next((lang for lang, pattern in _LANGUAGES.items() if pattern.search(text)), None)
    if not locale:
        locale = "ja" if re.search("[ぁ-ヿ]", text) else "zh_CN" if re.search("[㐀-鿿]", text) else "en"
    for pattern in _LANGUAGES.values():
        text = pattern.sub(" ", text)
    download = (
        center_downloads.requested(text)
        or bool(assets)
        and all(a.get("family") == "download" for a in assets)
    )
    account = "m5stack" in text and bool(_ACCOUNT.search(text))
    if download:
        text = center_downloads.strip(text)
    # Keep the CAN bus acronym while removing auxiliary verbs in questions.
    if "CAN" not in q:
        text = re.sub(r"\bcan\b", " ", text, flags=re.ASCII)
    text = re.sub(
        r"\b(?:could|would|should|does|my|me|need|want|there|it|this|which|its|their|from|get)\b|"
        r"我想|我的|上面|里面|有没有|请问|怎么才能|去哪里|教えて|たいです|したい|するには|する方法|"
        r"できますか|どうすれば|を使って|について|ください|どこから",
        " ",
        text,
        flags=re.ASCII,
    )
    tokens = dict.fromkeys(
        w
        for w in _tokens(_NOISE.sub(" ", text))
        if w not in {"的", "和", "用", "在", "中", "上", "给", "版", "の", "で", "を"}
    )
    identifiers = frozenset(
        part
        for name in re.findall(
            r"\b(?:0[xX][0-9A-Fa-f]+|[A-Z]{4,}|[A-Z]+(?:_[A-Z]+)+|[A-Z]*[a-z]{2,}[A-Z][a-z]\w*)\b",
            q,
            re.ASCII,
        )
        for part in _tokens(name)
        if part in tokens and len(part) > 1 and part not in {"rest", "http", "https", "json", "wifi"}
    )
    required = frozenset(
        w
        for w in tokens
        if w in _ANCHORS
        or (
            w.isascii()
            and not w.isdigit()
            and re.search("[0-9]", w)
            and not re.fullmatch(r"0x[0-9a-f]+", w)
        )
    )
    role = None
    if re.search(r"服务|サービス|\bservices?\b", text, re.ASCII):
        role = "service"
    elif re.search(r"例程|示例|案例|サンプル|\bexamples?\b", text, re.ASCII):
        role = "example"
    elif re.search(r"教程|チュートリアル|\btutorials?\b", text, re.ASCII):
        role = "tutorial"
    elif re.search(r"指南|ガイド|\bguides?\b", text, re.ASCII):
        role = "guide"
    elif re.search(r"参考手册|リファレンス|\breferences?\b", text, re.ASCII):
        role = "reference"
    # Non-numeric board names such as Cardputer-Adv come from this
    # authorization snapshot, not a global list of products.
    if not download and any(w.isascii() and w not in required for w in tokens):
        named = set()
        for a in assets:
            if a.get("collection") == _COLLECTION and a.get("related_products"):
                for phrase in _identities(tuple(a["related_products"])):
                    if phrase.issubset(tokens):
                        named.update(phrase)
        required = required.union(named)
    words = required.union(list(tokens)[:48])
    return _Query(q.strip(), locale, words, required, role, download, account, identifiers - required)


@lru_cache(maxsize=8192)
def _labels(path, title, aliases, products):
    # Only derived public labels are cached, never queries or permission decisions.
    route = path.partition("/")[2].removesuffix(".md")
    name = route.rsplit("/", 1)[-1]
    top = frozenset(_tokens(title))
    extra = _ACTION_WORDS.get(name) or _ACTION_WORDS.get(name.split("_")[-1], "")
    keys = frozenset(_tokens("/".join([route, *aliases, *products, extra]))) | top
    return top, keys, name in _OVERVIEW


def _keys(asset):
    return _labels(
        asset["path"],
        asset.get("title") or "",
        tuple(asset.get("aliases") or ()),
        tuple(asset.get("related_products") or ()),
    )


def _stable(asset):
    return asset["path"], asset["asset_id"]


def _page_rank(asset, query):
    top, keys, overview = _keys(asset)
    matched = query.words.intersection(keys)
    return (
        2 if asset.get("title") == query.text else int(fold(asset.get("title")) == fold(query.text)),
        len(matched) + int("api" in matched),
        asset.get("locale") == query.locale,
        bool(query.role and query.role == asset.get("role")),
        len(matched.intersection(top)),
        overview,
        -len(top),
    )


def _ranked(assets, query):
    pages = []
    for a in assets:
        if a.get("collection") != _COLLECTION:
            continue
        if a.get("family") == "start" and len(query.required) > 1:
            # Distinct platform links on a home page are not a joint guide.
            continue
        if not query.words:
            if query.role and query.role == a.get("role"):
                pages.append(a)
            continue
        _, keys, _ = _keys(a)
        if query.required <= keys and not query.words.isdisjoint(keys):
            pages.append(a)
    pages.sort(key=_stable)
    pages.sort(key=lambda a: _page_rank(a, query), reverse=True)
    return pages


def _split(assets):
    files, directories = [], []
    for a in assets:
        if a.get("collection") == _COLLECTION:
            (directories if a.get("family") == "download" else files).append(a)
    return files, sorted(directories, key=_stable)


def rank_files(assets: list[dict], q: str) -> list[dict]:
    """Rank original file records using metadata only. Never consult the content index."""
    if not q.strip():
        return sorted((a for a in assets if a.get("collection") == _COLLECTION), key=_stable)
    query = _query(q, assets)
    files, directories = _split(assets)
    if query.download and directories:
        matches = [a for a in directories if center_downloads.matches_file(a, query.words)]
        if matches or center_downloads.constrained(query.words):
            return matches
    ranked = _ranked(files, query)
    if query.account:
        return [
            a
            for a in ranked
            if _ACCOUNT.search(fold(a.get("title"))) and "m5stack" in fold(a.get("title"))
        ]
    # Rank on the visible metadata alone. A near board and the same library
    # in an unrelated guide cannot stand in for a missing model.
    words = query.words - query.required
    hits = [a for a in ranked if not words.isdisjoint(_keys(a)[1])]
    if hits or not words:
        return hits or ranked
    return ranked if query.required and query.required <= _ANCHORS else []


def _introduction(db, asset, required=()):
    entry = asset.get("family") == "start" and required
    rows = db.execute(
        """SELECT c.* FROM chunks c JOIN extracted e USING(asset_id)
           WHERE c.asset_id=? AND e.parser=? ORDER BY c.line_start,c.id LIMIT ?""",
        (asset["asset_id"], knowledge.PARSER_VERSION, -1 if entry else 6),
    )
    if entry:
        # A start page contains many unrelated links. Return its matching card.
        rows = [row for row in rows if required <= set(_tokens(row["heading"]))]
    else:
        rows = rows.fetchall()
    if not rows:
        return None
    # Prefer a short original paragraph over the repeated heading. Never
    # synthesize a summary or assemble non-contiguous lines.
    row = next((r for r in rows if not re.match(r"^(?:#{1,6}\s|\||---|!\[)", r["snippet"])), rows[0])
    return {
        "type": "passage",
        "heading": row["heading"],
        "snippet": row["snippet"],
        "citation": knowledge._citation(asset, row["line_start"], row["line_end"], row["page"]),
    }


def _body_pages(db, assets, words):
    # A task can be a chapter in a manual whose title says nothing about it.
    # Get only authorized IDs from the inverted index. Never use SQLite's
    # global document frequencies to rank a caller's visible subset.
    scope = {a["asset_id"]: a for a in assets if a.get("collection") == _COLLECTION}
    if not scope:
        return []
    expr = "{heading body} : (" + " AND ".join(f'"{t}"' for t in sorted(words)) + ")"
    rows = db.execute(
        """SELECT DISTINCT c.asset_id FROM center_fts
            JOIN chunks c ON c.id=center_fts.rowid JOIN extracted e USING(asset_id)
            WHERE center_fts MATCH ? AND e.parser=?
            AND c.asset_id IN (SELECT value FROM json_each(?))""",
        (expr, knowledge.PARSER_VERSION, knowledge._ids(scope)),
    )
    return [scope[sid] for (sid,) in rows]


def _candidates(db, assets, query, words):
    if words and not query.required and not query.account:
        return assets
    ranked = _ranked(assets, query)
    # Tool and library names can appear under "Requirements" on a tutorial
    # about a particular board. Only relax tool placement, never the board.
    tools = query.required & (_TOOLS | {"esp32", "esp8266"})
    if not ranked and tools and query.required - tools:
        boards = _ranked(assets, replace(query, required=query.required - tools))
        ranked = _body_pages(db, boards, tools)
        ranked.sort(key=_stable)
        ranked.sort(key=lambda a: _page_rank(a, query), reverse=True)
    if query.account:
        # Third-party account creation is not registration on M5Stack.
        anchors = set(_tokens(_ACCOUNT.search(fold(query.text))[0])) | {"m5stack"}
        pages = _body_pages(db, ranked if query.required else assets, anchors)
        return sorted(pages, key=_stable)
    return ranked


def _references(db, assets, query, words):
    """A neutral manual can explicitly discuss a model outside its title.

    Never attribute another board's page to it. Only the quoted section
    counts. A linked product, directory entry or other chapter is not enough.
    """
    if not words or query.account or query.download or not query.required:
        return []
    boards = {t for t in query.required if _BOARD.fullmatch(t) and t not in _ANCHORS}
    if len(boards) != 1:
        return []
    (model,) = boards
    if re.fullmatch(r"[akmuf]\d{3}\w*", model) or model.startswith(("uiflow", "ezdata")):
        return []
    candidates = []
    for a in assets:
        if a.get("family") in {"start", "protocol"}:
            continue
        keys = _keys(a)[1]
        if query.required - keys != boards:
            continue
        if any(_BOARD.fullmatch(t) and t not in _ANCHORS for t in keys):
            continue
        candidates.append(a)
    return _body_pages(db, candidates, boards)


def _code_symbols(text: str) -> set[str]:
    """Only treat a symbol as code in a native programming question."""
    normalized = _normalize(text)
    if not _NATIVE.search(normalized) or _PYTHON.search(normalized):
        return set()
    original = fold(text)
    # Preserve the original spelling before brand and separator folding.
    symbols = set(_CALL.findall(original))
    symbols.update(name for name in _FIELD.findall(original) if _normalize(name) not in _ANCHORS)
    return symbols


def _search_pages(db, assets, query):
    # Numeric names can be firmware commands, chip numbers or versioned
    # options. Require these on the same page, without treating every such
    # token as a board. A product or SKU still has to match page metadata.
    technical = {
        name
        for name in query.required - _TOOLS - _ANCHORS
        if any(c.isdigit() for c in name) and not _BOARD.fullmatch(name)
    }
    if technical:
        for asset in assets:
            for name in _identities(tuple(asset.get("related_products") or ())):
                technical.difference_update(name)
            if not technical:
                break
    if technical:
        query = replace(
            query,
            required=query.required - technical,
            identifiers=query.identifiers.union(technical),
        )
    # Remove terms fixed by page identity. "Arduino" on every line of an
    # Arduino example says little about the requested task.
    words = query.words - query.required
    ranked = _candidates(db, assets, query, words)
    reference = False
    if not ranked:
        ranked = _references(db, assets, query, words)
        reference = bool(ranked)
        if reference:
            words = words | {t for t in query.required if _BOARD.fullmatch(t)}
    if not words or not ranked:
        return ranked, {}
    ranked, page_scores, weights = center_pages.rank(db, ranked, query, words, _keys)
    if len(words) >= 5 and len(weights) <= 1 and not query.required - _ANCHORS:
        return [], {}
    # Fixed candidate budget independent of the caller's display limit.
    scope = {a["asset_id"]: a for a in ranked[:40]}
    if not scope:
        return [], {}
    rows, _ = knowledge._passages(db, scope, " ".join(sorted(words)), 300)
    best = {}
    symbols = _code_symbols(query.text)
    choosing = _CHOICE.search(fold(query.text))
    steps = {}
    registering = query.account and _REGISTER.search(fold(query.text))
    for row in rows:
        sid = row["citation"]["asset_id"]
        if query.account and not (
            _ACCOUNT.search(fold(row["snippet"]))
            and "m5stack" in fold(row["snippet"])
            and (not registering or _REGISTER.search(fold(row["snippet"])))
        ):
            continue
        head = words.intersection(_tokens(row["heading"]))
        body = words.intersection(_tokens(row["snippet"]))
        bare = bool(re.fullmatch(r"#{1,6}\s+[^\n]+", row["snippet"]))
        if bare:
            body = set()
        if symbols:
            # Component tokens are useful for recall, but "row" and "count"
            # in different phrases cannot establish a row_count declaration.
            snippet = fold(row["snippet"])
            if not symbols.issubset(_MEMBER.findall(snippet) + _FIELD.findall(snippet)):
                continue
        matches = head | body
        if reference:
            missing = query.required - _keys(scope[sid])[1]
            if not missing <= matches or not matches - query.required:
                continue
            if re.search(
                r"不适用|不支持|非対応|対象外|\b(?:not|except|excluded|without)\b",
                fold(row["snippet"]),
                re.ASCII,
            ):
                continue
            row["review_required"] = True
        if query.identifiers - matches - _keys(scope[sid])[1]:
            continue
        if not matches:
            continue
        if scope[sid].get("family") == "start" and not query.required <= set(_tokens(row["heading"])):
            continue
        # "Request URL:" is a label. Prefer the next passage in that section
        # when it actually provides the URL. Never splice the two citations.
        label = bool(re.fullmatch(r"[^:\n：]{1,40}[:：]", row["snippet"]))
        score = (
            sum(weights.get(t, 1.0) for t in sorted(matches))
            + 0.65 * sum(weights.get(t, 1.0) for t in sorted(head))
            - label,
            not bare,
            len(row["snippet"]) > 16,
            len(body),
            row["score"],
            -row["citation"]["line_start"],
        )
        if sid not in best or score > best[sid][0]:
            best[sid] = (score, row, matches)
        if choosing and not bare and _SELECT.search(fold(row["snippet"])):
            # A repeated article heading can outweigh the actual selection
            # instruction. Compare the remaining task words inside this page
            # without changing its score relative to other documents.
            details = body - _keys(scope[sid])[0]
            rank = (sum(weights.get(t, 1.0) for t in sorted(details)), score)
            if details and (sid not in steps or rank > steps[sid][0]):
                steps[sid] = (rank, row)

    # Require support for the actual task as well as its framework. Showing
    # hundreds of pages merely repeating a common word obscures useful hits.
    def support(a):
        index = best.get(a["asset_id"])
        if (reference or symbols) and not index:
            return 0
        common = words.intersection(_keys(a)[1]) if a.get("family") != "start" else set()
        if index:
            return len(common.union(index[2]))
        return 0 if query.account or a.get("family") == "start" else len(common)

    threshold = max((support(a) for a in ranked), default=0) // 2
    ranked = [a for a in ranked if support(a) > threshold]

    def order(a):
        exact, matches, preferred, role, title, intro, size = _page_rank(a, query)
        hit = best.get(a["asset_id"])
        extra = hit[0][0] if hit else 0
        quality = page_scores[a["asset_id"]] + 0.85 * extra + 0.25 * matches
        return exact, quality, preferred, title, role, intro, size

    ranked.sort(key=order, reverse=True)
    return ranked, {sid: steps[sid][1] if sid in steps else r for sid, (_, r, _) in best.items()}


def _result(rows, total):
    return {
        "outcome": "found" if rows else "not_found",
        "total": total if rows else 0,
        "results": rows,
    }


def _annotate(row, asset):
    row.update({k: asset[k] for k in ("locale", "role", "family", "title") if asset.get(k)})
    return row


def _weak(row, asset, query):
    # A board match plus one generic word does not support a detailed task.
    keys = _keys(asset)[1]
    if query.download or query.required.intersection(_TOOLS) - keys:
        return True
    if re.fullmatch(r"#{1,6}\s+[^\n]+", row["snippet"]):
        return True
    words = query.words - query.required
    missing = words - keys
    if len(missing) * 2 > len(words):
        missing = missing.difference(_tokens(row["heading"]), _tokens(row["snippet"]))
    return len(missing) * 2 > len(words)


def search(db, assets: list[dict], q: str, limit: int) -> dict:
    """Return revision-bound excerpts on authorized, filtered, ready pages."""
    if type(limit) is not int or not 1 <= limit <= 100 or not isinstance(q, str) or len(q) > 2048:
        raise ValueError("Invalid question or limit")
    best = {}
    query = None
    if not q.strip():
        pages = rank_files(assets, q)
    else:
        query = _query(q, assets)
        assets, directories = _split(assets)
        if query.download and directories:
            rows = [
                _annotate(r, a)
                for a in sorted(directories, key=_stable)
                for r in center_downloads.entries(db, a, query.words)
            ]
            if rows or center_downloads.constrained(query.words):
                return _result(rows[:limit], len(rows))
        pages, best = _search_pages(db, assets, query)
    results = []
    for a in pages:
        row = best.get(a["asset_id"])
        # The document title already appears on the result. Use the original
        # introduction for the excerpt instead of repeating an H1 as evidence.
        if not row or (
            re.fullmatch(r"#\s+[^\n]+", row["snippet"]) and fold(row["heading"]) == fold(a.get("title"))
        ):
            row = _introduction(db, a, query.required if query else ()) or row
        if row:
            if query and _weak(row, a, query):
                row["review_required"] = True
            results.append(_annotate(row, a))
        if len(results) >= limit:
            break
    return _result(results, len(pages))
