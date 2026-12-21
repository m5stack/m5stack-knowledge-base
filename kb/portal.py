"""On-device lookup of approved staff guides. No private vocabulary or query cache."""

from __future__ import annotations

import re
from dataclasses import dataclass

from . import center_search, knowledge
from .parsers_facts import fold

COLLECTION = "internal-docs"

# Generic actions and interface names. Tool and service names always come
# from the caller's visible file metadata, never a process-wide dictionary.
_GROUPS = (
    "安装 部署 install installation setup",
    "配置 设置 接入 config configure configuration",
    "教程 入门 上手 日常 指南 用法 手册 tutorial guide",
    "登录 登陆 login",
    "帐号 账号 账户 account",
    "密钥 令牌 秘钥 key token",
    "更新 维护 update",
    "演示 展示 示例 案例 demo example",
    "文档 文档库 docs documentation documents",
    "记忆 memory",
    "工具 tools tool",
    "技能 skills skill",
    "命令行 终端 cli",
    "桌面 桌面版 桌面端 desktop gui",
    "网页 网页版 网页端 浏览器 web",
    "手机 移动端 mobile",
    "智能体 助手 agents agent",
    "连接 对接 绑定 connect",
    "模型 大模型 llm",
    "ai 人工智能",
    "api 接口",
    "客户端 client",
    "macos mac 苹果电脑",
    "windows win",
    "android 安卓",
)
_EXPAND = {words[0]: words for words in map(str.split, _GROUPS)}
_SAME = {name: key for key, names in _EXPAND.items() for name in names}
_ALIAS = re.compile(
    "|".join(rf"\b{w}\b" if w.isascii() else w for w in sorted(_SAME, key=lambda x: (-len(x), x))),
    re.ASCII,
)
_LOCAL = re.compile(r"内网|内部|公司|局域网|同事|员工|\b(?:intranet|internal)\b", re.ASCII)
_HARDWARE = re.compile(
    r"原理图|引脚|针脚|芯片|电压|尺寸|固件|烧录|开发板|数据手册|"
    r"\b(?:gpio|schematic|pinout|firmware|datasheet|psram)\b",
    re.ASCII,
)
_NOISE = re.compile(
    r"请问|如何|怎么|什么|有哪些|哪里|在哪|一下|查找|帮我|使用|我们|需要|"
    r"\b(?:how|to|do|does|i|can|the|a|an|for|on|in|is|with|of|and|use|using|where|please|set up|get)\b",
    re.ASCII,
)
_GENERIC = re.compile(
    r"ai|api|ide|mcp|sdk|https?|url|app|pc|os|ios|android|mac|macos|linux|windows|python|npm|pip|git|"
    r"json|code|server|local|proxy|model|base|provider|service"
)
_CLIENTS = {"桌面", "网页", "手机", "命令行"}
_SYSTEMS = {"macos", "windows", "linux", "android", "ios"}
_INTERFACES = {"api", "mcp", "sdk", "http", "https"}
_HEADING = re.compile(r"#{1,6}\s+[^\n]+")


def local_request(q: str) -> bool:
    return bool(_LOCAL.search(fold(q)))


def _terms(text):
    words = set()

    def collect(m):
        words.add(_SAME[m[0]])
        return " "

    text = _ALIAS.sub(collect, re.sub(r"[_+.-]+", " ", fold(text)))
    return words.union(w for w in knowledge._tokens(text) if len(w) > 1)


def _names(words):
    return {w for w in words if w.isascii() and not w.isdigit() and not _GENERIC.fullmatch(w)}


def _phrase(text):
    # Outline numbers and punctuation are rarely part of a spoken section name.
    text = re.sub(r"^(?:[\d一二三四五六七八九十]+[.、：:\s-]+)+", "", fold(text))
    return re.sub(r"[^\w]+", "", text)


def _visible(assets):
    return sorted(
        (a for a in assets if a.get("collection") == COLLECTION),
        key=lambda a: (a["path"], a["asset_id"]),
    )


@dataclass
class _Page:
    asset: dict
    title: set
    labels: set
    names: set


def _page(a):
    title = _terms(a.get("title"))
    aliases = [a.get("family") or "", a["path"].rsplit(".", 1)[0], *(a.get("aliases") or [])]
    return _Page(a, title, title | _terms(" ".join(aliases)), _names(title))


class _Query:
    def __init__(self, assets, q):
        self.pages = [_page(a) for a in _visible(assets)]
        self.raw = fold(q)
        self.phrase = _phrase(q)
        text = _NOISE.sub(" ", _LOCAL.sub(" ", self.raw))
        self.words = _terms(text)
        self.names = _names(self.words)
        self.required = self.names | (self.words & _INTERFACES)
        self.variants = [
            (self.words & group, group - self.words)
            for group in (_CLIENTS, _SYSTEMS)
            if self.words & group
        ]
        self.local = bool(_LOCAL.search(self.raw))
        self.index = " ".join(
            dict.fromkeys(
                [
                    *knowledge._tokens(text),
                    *(s for w in sorted(self.words) for s in _EXPAND.get(w, [w])),
                ]
            )
        )

    def exact(self, page):
        return fold(page.asset.get("title")) == self.raw

    def score(self, page, heading=frozenset(), body=frozenset(), section="", *, passage=False):
        # Every explicitly named application must occur in the same file or
        # cited section. A shared action like "install" cannot replace a name.
        evidence = page.labels | heading | body
        matched = self.words & evidence
        if not matched or self.required - evidence:
            return None
        # A desktop and a CLI guide may share an app and all action words.
        # Permit both when comparing clients, not an unrelated interface.
        for requested, other in self.variants:
            if requested.isdisjoint(evidence):
                return None
            if passage and other & page.labels and requested.isdisjoint(heading | body):
                return None
        if matched <= self.names and len(self.words - self.names) >= 2 and len(self.names) == 1:
            return None
        # A dedicated manual is stronger than an incidental mention in a
        # different service's setup instructions. A literal section is stronger
        # still, including when its outline number was omitted.
        named = self.names & page.labels
        clients = matched & page.labels & _CLIENTS
        section_match = len(section) if len(section) >= 3 and section in self.phrase else 0
        return (
            self.exact(page),
            len(matched) + bool(named) + bool(clients) + bool(section_match),
            bool(section and section == self.phrase),
            section_match,
            len(named),
            len(clients),
            -len(page.names - self.names) if named else 0,
            self.local
            and bool(matched & {"密钥", "帐号", "api", "平台"})
            and page.asset.get("role") == "service",
            "教程" in self.words and page.asset.get("role") == "guide",
            len(matched & page.title) * 2 + len(matched & heading) * 2 + len(matched & page.labels),
            len(matched & body),
        )


def preferred(assets: list[dict], q: str) -> bool:
    """Route mixed searches using metadata only. Explicit collection filters take precedence."""
    if not q.strip():
        return False
    query = _Query(assets, q)
    if not query.pages or _HARDWARE.search(query.raw):
        return False
    if any(query.exact(p) for p in query.pages):
        return True
    labels = set().union(*(p.labels for p in query.pages))
    unknown = query.names - labels
    if any(re.search("[0-9]", w) for w in unknown):
        return False
    if query.local:
        return True
    if unknown:
        return False
    if query.names:
        # Public company names and service protocols also occur in staff
        # manuals. They need a second, staff-specific cue to claim the query.
        names = {w for w in query.names if not knowledge._BRAND.fullmatch(w)}
        if any(not center_search.intent(name) for name in names):
            return True
        cues = {"智能体", "技能", "密钥", "配置", "记忆", "代理", "客户端"} | _CLIENTS
        return bool(names and query.words & labels & cues)
    # A generic API, guide or installation query alone is ambiguous.
    hits = query.words & labels
    if "记忆" in hits and re.search("长期|持久|历史|清除|保存|重置", query.raw):
        return True
    subject = hits & {"智能体", "命令行", "桌面", "网页", "模型", "记忆", "ai", "平台", "客户端"}
    return bool(subject and len(hits) > 1 or {"文档", "更新"} <= hits)


def _strongest(hits):
    if not hits:
        return []
    hits.sort(key=lambda hit: hit[0], reverse=True)
    exact, coverage, *_ = hits[0][0]
    # With many guides for the same client, one repeated name alone is
    # insufficient when a guide actually covers the requested action.
    return [item for rank, item in hits if rank[0] == exact and 2 * rank[1] > coverage]


def rank_files(assets: list[dict], q: str) -> list[dict]:
    """Use only authorized metadata. Do not consult the full-text index."""
    if not q.strip():
        return _visible(assets)
    query = _Query(assets, q)
    if query.local and not query.words:
        return [p.asset for p in query.pages]
    hits = [(rank, p.asset) for p in query.pages if (rank := query.score(p))]
    return _strongest(hits)


def _rank(db, query):
    if exact := [(p.asset, None) for p in query.pages if query.exact(p)]:
        return exact
    scope = {p.asset["asset_id"]: p for p in query.pages}
    best = {}
    for sid, page in scope.items():
        if score := query.score(page, passage=True):
            best[sid] = (score, None)
    # Retrieve only authorized passages. Suppress repeated Markdown headings
    # when a real paragraph in their section gives the same evidence.
    rows, _ = knowledge._passages(db, {k: p.asset for k, p in scope.items()}, query.index, 512)
    for row in rows:
        sid = row["citation"]["asset_id"]
        page = scope[sid]
        section = "" if row["heading"] == page.asset.get("title") else row["heading"]
        heading = _terms(section)
        bare = bool(_HEADING.fullmatch(row["snippet"]))
        body = set() if bare else _terms(row["snippet"])
        if not query.words.intersection(heading | body):
            continue
        score = query.score(page, heading, body, _phrase(section), passage=True)
        if not score or (bare and row["snippet"].startswith("# ") and sid in best):
            continue
        rank = (*score, not bare, row["score"], -row["citation"]["line_start"])
        if sid not in best or rank > best[sid][0]:
            best[sid] = (rank, row)
    return _strongest(
        [(best[sid][0], (page.asset, best[sid][1])) for sid, page in scope.items() if sid in best]
    )


def search(db, assets: list[dict], q: str, limit: int) -> dict:
    """One original, revision-bound excerpt per page, with no path or URL enrichment."""
    if type(limit) is not int or not 1 <= limit <= 100 or not isinstance(q, str) or len(q) > 2048:
        raise ValueError("Invalid question or limit")
    query = _Query(assets, q)
    if not q.strip() or query.local and not query.words:
        ranked = [(page.asset, None) for page in query.pages]
    else:
        ranked = _rank(db, query) if query.pages and query.words else []
    results = []
    for asset, row in ranked:
        row = row or center_search._introduction(db, asset)
        if row:
            # Ambiguous one-word tasks are useful navigation, weak evidence.
            broad = len(ranked) > 1 and len(query.words) == 1 and not query.names
            terms = query.words - query.names
            supported = _page(asset).labels | _terms(row["heading"]) | _terms(row["snippet"])
            if broad or _HEADING.fullmatch(row["snippet"]) or terms and terms.isdisjoint(supported):
                row["review_required"] = True
            results.append(center_search._annotate(row, asset))
        if len(results) >= limit:
            break
    return center_search._result(results, len(ranked))
