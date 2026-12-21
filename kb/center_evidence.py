"""Locate the useful part of a tutorial without manufacturing an answer.

Page ranking chooses the source. Within a source the task is usually more
informative than the product name repeated in the heading of every section.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass
from functools import lru_cache

from . import center_pages, knowledge, titles
from .parsers import MAX_SNIPPET
from .parsers_facts import fold

_BARE = re.compile(r"^(#{1,6})\s+[^\n]+$")
_INDEX = re.compile(
    r"目次|目录|总览|一覧表|一覧表示|\b(?:overview|table of contents|index|summary)\b", re.ASCII
)
_DETAIL = re.compile(
    r"参数|请求|字段|字节|分量|返回|取值|选项|データ|パラメータ|リクエスト|フィールド|オプション|"
    r"\b(?:parameters?|options?|fields?|values?|arguments?|flags?|bytes?)\b",
    re.ASCII,
)
_COMMAND = re.compile(
    r"命令|指令|终端|执行|编译|コマンド|実行|ビルド|"
    r"\b(?:commands?|shell|terminal|compile|build|execute|install|curl|cli)\b",
    re.ASCII,
)
_DEFAULT = re.compile(
    r"默认|出厂(?:配置|设置)|出荷時設定|初期(?:の|設定)|デフォルト|"
    r"\b(?:defaults?|factory (?:configuration|settings?))\b",
    re.ASCII,
)
_INSTALL = re.compile(r"安装|怎么装|インストール|導入|\binstall(?:s|ing|ation)?\b", re.ASCII)
_AFTER = re.compile(
    r"已经|安装.{0,24}(?:后|完成)|切换后|インストール(?:後|した|してから)|"
    r"\b(?:after|once|already|then)\b",
    re.ASCII,
)
_PACKAGE_COMMAND = re.compile(
    r"^\s*(?:[$>]\s*)?(?:sudo\s+)?(?:python\d?\s+-m\s+)?"
    r"(?:apt(?:-get)?|pip\d?|npm|brew)\s+install\s+([\w.-]+)",
    re.ASCII,
)
_FAULT = re.compile(
    r"失败|错误|报错|故障|不能|无法|エラー|失敗|できな|対処|"
    r"\b(?:errors?|fails?|failed|failure|unable|troubleshoot\w*|invalid)\b",
    re.ASCII,
)
_FIX = re.compile(
    r"解决|处理方法|排查|対処|解決|対策|\b(?:remedy|fix|resolution|solutions?|workaround)\b",
    re.ASCII,
)
_PROMPT = re.compile(
    r"命令|执行|示例|操作|次の|コマンド|実行|"
    r"\b(?:commands?|execute|example|run|following|install|build|flash)\b",
    re.ASCII,
)
_TABLE = re.compile(r"^\s*\|.*\|\s*$")
_DIVIDER = re.compile(r"\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*")
_FENCE = re.compile(r"\s*(?:\x60{3,}|~{3,})[\w.+-]*\s*", re.ASCII)
_SHELL_REQUEST = re.compile(
    r"怎么|怎样|如何|依赖|何を|どう|入力|依存|"
    r"\b(?:how|run|dependenc(?:y|ies))\b",
    re.ASCII,
)
_SHELL_FENCE = re.compile(r"\s*(\x60{3,}|~{3,})(?:bash|sh|shell|zsh)\s*", re.ASCII | re.IGNORECASE)
# A shell fence can contain logs, configuration, or command output. Require
# a setup tool or an explicit executable spelling on each additional line.
_SHELL_LINE = re.compile(
    r"(?:\$\s+)?(?:sudo\s+)?(?:"
    r"cd|mkdir|source|chmod|mkswap|swapon|make|cmake|systemctl|"
    r"apt(?:-get)?|pip\d?|python\d?|git|adb|"
    r"[a-z][a-z0-9]*[-_.][\w.-]+|\.{1,2}/[\w./-]+)"
    r"(?:[ \t]+[^|;&<>\x60\\]+)?",
    re.ASCII,
)
_SHELL_OPTION = re.compile(
    r"(?<!\w)(?:(?:api|network)[_-]?key|password|passwd|(?:access[_-]?)?token|"
    r"secret|authorization|bearer|cookie)\b|\$\(",
    re.ASCII | re.IGNORECASE,
)
_OS = re.compile(r"\b(?:windows|linux|macos)\b", re.ASCII)
_ADDRESS = re.compile(r"\b0x[0-9a-f]+\b", re.ASCII)
_SUPPORTED = re.compile(
    r"(?:supported (?:platforms?|devices?|boards?)|支持的?平台|适用设备|対応機種|対応プラットフォーム)"
    r"\s*:\s*(.+)",
    re.ASCII,
)
_TOOL = re.compile(
    r"\b(?:curl|wget|bash|adb|pip|apt|esptool|npm|git|powershell|docker|ssh|python\d?)\b", re.ASCII
)
_INVOKE = re.compile(r"^\s*(?:[$>]\s*)?(?:sudo\s+)?([a-z0-9]+)(?:\.[\w.-]+)?\s+\S", re.ASCII)
_STEP = re.compile(r"^[-*]?\s*([0-9]{1,2})\\?[.、)．]\s*")
_PORT = re.compile(r"\b(?:tty\w*[./]|com[0-9]+)\w+", re.ASCII)
_PORT_NUMBER = re.compile(r"(?:\bport\b|端口|ポート)[*`\s:：=]{0,10}\d{1,5}\b", re.ASCII)
_SETTING = re.compile(
    r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+){2,}\b|"
    r"\b\w+\s*=\s*\w+(?:(?:\.|->)\w+)+\s*[;(]",
    re.ASCII,
)
_SEQUENCE = re.compile(
    r"步骤|操作流程|手順|流れ|\b(?:steps|instructions|workflow|procedure|walkthrough)\b",
    re.ASCII,
)
_REQUEST = re.compile(
    r"请求|返回|端口|端点|リクエスト|ポート|\b(?:request|endpoint|method|port|headers?)\b",
    re.ASCII,
)
_ATTRIBUTE = re.compile(
    r"^(?:[-*]\s*)?(?:request |请求|リクエスト)?"
    r"(url|method|path|endpoint|headers?|protocol|port|方式|地址|路径|方法|协议|端口|メソッド|ポート)"
    r"\s*[:：]\s*\S",
    re.ASCII,
)
_CALL_ORDER = re.compile(
    r"调用(?:的?顺序|先后|次序)|先调用|呼び出(?:し|す)順|呼ぶ順|先に呼|"
    r"\b(?:which (?:method )?calls|call sequence|call order|"
    r"order of (?:the )?calls|in what order .{0,20}\bcall)\b",
    re.ASCII,
)
_COMPONENTS = {
    "mic": r"麦克风|录音|マイク|録音|\b(?:mic|microphone)\b",
    "speaker": r"扬声器|喇叭|スピーカ|\bspeaker\b",
    "display": r"显示屏|ディスプレイ|\bdisplay\b",
    "camera": r"摄像头|カメラ|\bcamera\b",
    "rtc": r"实时时钟|リアルタイムクロック|\b(?:rtc|real[ -]time clock)\b",
    "touch": r"触摸|タッチ|\btouch\b",
    "power": r"电源|電源|\bpower\b",
    "imu": r"惯性传感器|慣性センサー|\bimu\b",
    "sd": r"\bsd\s*(?:卡|カード|card\b)",
}
_BUTTON = re.compile(
    r"(?:按键|按钮|ボタン|\b(?:buttons?|btn))\s*([abc])\b(?:\s*(?:和|与|と|and|&|/)\s*([abc])\b)?",
    re.ASCII,
)
_NON_CODE = re.compile(r'//[^\n]*|/\*.*?(?:\*/|\Z)|"(?:\\.|[^"\\])*"', re.DOTALL)
_METHOD = re.compile(r"\b([a-z]\w*)\.[a-z_]\w*\s*\(", re.ASCII)


def call_pair(text):
    """Localized Arduino guides often keep all the actual calls in English."""
    text = fold(text)
    if not _CALL_ORDER.search(text):
        return frozenset()
    parts = {name for name, word in _COMPONENTS.items() if re.search(word, text, re.ASCII)}
    parts.update("btn" + button for pair in _BUTTON.findall(text) for button in pair if button)
    return frozenset(parts) if len(parts) == 2 else frozenset()


def has_calls(snippet, parts):
    """A pair of links in an index, string literal or comment gives no call order."""
    text = _NON_CODE.sub(" ", snippet).lower()
    return ";" in text and parts.issubset(_METHOD.findall(text))


def parents(db, rows, tokens, words):
    """Get the ancestor part of the exact breadcrumb later shown by titles.score.

    A section such as 'MQTT > Authentication > Parameters' can contain
    names shared with a separate HTTP API in the same document. A sibling
    or a chapter in another revision must not affect this passage.
    """
    ids = {r["citation"]["asset_id"] for r in rows}
    sections = {sid: ([], []) for sid in ids}
    if len(words) >= 2 and ids:
        source = db.execute(
            """SELECT asset_id,line,label,breadcrumb FROM titles
               WHERE asset_id IN (SELECT value FROM json_each(?)) AND kind='section'
               ORDER BY asset_id,line""",
            (knowledge._ids(ids),),
        )
        for sid, line, label, path in source:
            lines, paths = sections[sid]
            lines.append(line)
            # Keep sections with an empty path too. They close the previous
            # section and prevent its evidence spilling into another task.
            paths.append(path.removesuffix(label).removesuffix(" › "))
    seen = {"": frozenset()}

    def at(cite):
        lines, paths = sections[cite["asset_id"]]
        index = bisect_right(lines, cite["line_start"]) - 1
        path = paths[index] if index >= 0 else ""
        if path not in seen:
            seen[path] = words.intersection(tokens(path))
        return seen[path]

    return at


@dataclass(frozen=True)
class _Focus:
    defaults: bool
    install: bool
    command: bool
    parameters: bool
    port: bool
    tools: frozenset[str]


def installation(text, *, literal=False):
    return bool(_INSTALL.search(text) and (literal or not (_FAULT.search(text) or _AFTER.search(text))))


def focus(query):
    text = fold(query)
    return _Focus(
        bool(_DEFAULT.search(text) and not _AFTER.search(text)),
        installation(text),
        bool(_COMMAND.search(text)),
        bool(_DETAIL.search(text)),
        bool(re.search(r"串口|端口|ポート|\bport\b", text, re.ASCII)),
        frozenset(_TOOL.findall(text)),
    )


def label(content):
    """A command prompt is useful evidence, even when it ends in a colon."""
    return bool(re.fullmatch(r"[^:\n：]{1,40}[:：]", content) and not _PROMPT.search(fold(content)))


def emphasis(row, heading, body, asset, labels, weights, detail):
    """Break ties on the requested details and prefer text beneath a matching heading."""
    # A document's H1 or a repeated product name provides little evidence
    # about the setting, command or parameter asked for.
    match = heading | body
    details = (match - labels) or match

    def value(words):
        return sum(weights.get(t, 1.0) for t in sorted(words))

    score = value(match - labels) + 0.25 * value(match & labels)
    score += 0.9 * value(heading - labels)
    content = fold(row["snippet"])
    if _INDEX.search(fold(row["heading"])):
        score *= 0.4
    elif asset.get("family") == "protocol":
        # Prefer the register specification over its mention in a summary.
        if re.search(r"\b0x[0-9a-f]+\b", row["heading"], re.IGNORECASE | re.ASCII):
            score *= 1.8 if detail.parameters else 1.4
        if _TABLE.fullmatch(row["snippet"]):
            score *= 1.35 if detail.parameters else 1.1
    if detail.port and _PORT.search(content):
        score *= 1.3
    # Within this page, prefer a concrete value or assignment when
    # requested. A repeated heading without matching body text is not
    # evidence of the requested field, flag or service port.
    if body and (
        detail.parameters
        and _SETTING.search(row["snippet"])
        or detail.port
        and _PORT_NUMBER.search(content)
    ):
        score += value(body)
    if detail.command and (call := _INVOKE.match(content)) and call[1] in detail.tools:
        # The invocation itself is more useful than a description of the
        # named client in a quick-start paragraph.
        score += value(body) + 1.5 * value(detail.tools & body)
    # An explicit factory setting describes the initial state. A later
    # example of changing it can mention more of the same device names.
    if detail.defaults and _DEFAULT.search(content):
        score += value(body)
    # Favor installing the requested package over a subsequent setup
    # command. Merely invoking a package manager is not enough.
    if detail.install and (install := _PACKAGE_COMMAND.match(content)):
        score += 2.0 * value(body.intersection(knowledge._tokens(install[1])))
    if _BARE.fullmatch(row["snippet"]):
        score *= 0.8
    return score, value(details & body)


def phrase(text):
    """Keep the direction of terms such as 'input to output' in a title."""
    return " ".join(re.findall(r"[a-z0-9]+\+?|[㐀-鿿ぁ-ヿ]+", fold(text), re.ASCII))


@lru_cache(maxsize=8192)
def _name(title):
    # Only already-published titles are cached. Keep queries out of it.
    return phrase(title).removesuffix(" api")


def title_match(query, title):
    name = _name(title or "")
    return len(name.split()) >= 2 and f" {name} " in f" {query} "


def declaration(db, asset, model, tokens, task):
    """Quote a positive single-device heading. Never assign a later command to it."""
    entries = db.execute(
        """SELECT t.label,c.snippet,c.line_start,c.line_end FROM titles t
           JOIN chunks c ON c.asset_id=t.asset_id AND c.line_start=t.line
           JOIN extracted e ON e.asset_id=t.asset_id
           WHERE t.asset_id=? AND t.kind='section' AND e.parser=? ORDER BY t.line""",
        (asset["asset_id"], knowledge.PARSER_VERSION),
    )
    for label, snippet, first, last in entries:
        supported = _SUPPORTED.fullmatch(fold(label))
        if supported and tuple(tokens(supported[1])) == model and _BARE.fullmatch(snippet):
            if task:
                # Some source manuals put their action heading directly
                # after the supported-platform label, at a separate level.
                # Do not cross unrelated instructions or a second device.
                following = db.execute(
                    """SELECT snippet,line_start FROM chunks
                       WHERE asset_id=? AND line_start>? ORDER BY line_start,id LIMIT 1""",
                    (asset["asset_id"], last),
                ).fetchone()
                if not (
                    following
                    and following[1] <= last + 2
                    and _BARE.fullmatch(following[0])
                    and center_pages.heading_covers(task, set(tokens(following[0])))
                ):
                    continue
            return {
                "type": "passage",
                "heading": label,
                "snippet": snippet,
                "citation": knowledge._citation(asset, first, last),
                "review_required": True,
            }


def _solution(db, row, level):
    """An FAQ question may have separate 'problem' and 'solution' subsections."""
    cite = row["citation"]
    sections = db.execute(
        """SELECT source,line,label FROM titles
           WHERE asset_id=? AND kind='section' AND line>? ORDER BY line LIMIT 8""",
        (cite["asset_id"], cite["line_end"]),
    )
    for source, line, title in sections:
        if source <= f"h{level}":
            break
        if source != f"h{level + 1}" or not _FIX.search(fold(title)):
            continue
        body = db.execute(
            """SELECT snippet,line_start,line_end,heading FROM chunks
               WHERE asset_id=? AND line_start>? ORDER BY line_start,id LIMIT 1""",
            (cite["asset_id"], line),
        ).fetchone()
        if body and body["heading"] == title and not _BARE.fullmatch(body["snippet"]):
            return _excerpt(row, body["snippet"], body["line_start"], body["line_end"], title)
        break
    return row


def _excerpt(row, content, start, end, heading):
    # BM25 components describe the original single chunk. Displayed title
    # and body coverage are measured on the actual excerpt by titles.score.
    return {
        **{k: v for k, v in row.items() if k not in {"score", "scores"}},
        "heading": heading,
        "snippet": content,
        "citation": {**row["citation"], "line_start": start, "line_end": end},
    }


def _shell_block(item, source, gap):
    """Append only a directly adjacent, complete shell example."""
    if not gap or any(line.strip() for line in gap[:-1]):
        return False
    fence = _SHELL_FENCE.fullmatch(gap[-1])
    first, last = item["line_start"], item["line_end"]
    if not fence or last >= len(source) or source[last].strip() != fence[1]:
        return False
    return "\n".join(s.strip() for s in source[first - 1 : last]) == item["snippet"]


def complete(db, row, q):
    """Include a command after its prompt or data rows after their label.

    Only adjacent, already-visible parser output from the same revision and
    section is eligible. Check each intervening line against the source. A
    comment, image or skipped instruction cannot be bridged by the excerpt.
    """
    text = fold(q)
    content = row["snippet"]
    bare = _BARE.fullmatch(content)
    if bare and _FAULT.search(text) and _FAULT.search(fold(content)):
        return _solution(db, row, len(bare[1]))
    table = bool(_TABLE.fullmatch(content))
    parameters = _DETAIL.search(text)
    requested = _COMMAND.search(text)
    command = requested and _PROMPT.search(fold(content))
    sequence = _SEQUENCE.search(text) and _STEP.match(content)
    attribute = _REQUEST.search(text) and _ATTRIBUTE.match(fold(content))
    fields = {attribute[1]} if attribute else set()
    # A numbered instruction can introduce a command without saying
    # "execute", and a how-to question need not say "command".
    shell_only = not (
        sequence or fields or command or parameters and (table or content.endswith((":", "：")) or bare)
    )
    if shell_only:
        if bare or table or not (requested or _SHELL_REQUEST.search(text) or _INSTALL.search(text)):
            return row
        if not (
            _STEP.match(content)
            or _PROMPT.search(fold(content))
            or requested
            and content.endswith((":", "："))
        ):
            return row
        platforms = set(_OS.findall(text))
        if platforms and not platforms.issuperset(_OS.findall(fold(row["heading"] + " " + content))):
            return row
    if table and _ADDRESS.search(text) and _ADDRESS.search(fold(content)):
        # A register row does not share its meaning with the next address.
        return row
    cite = row["citation"]
    first = cite["line_start"]
    last = cite["line_end"]
    sid = cite["asset_id"]
    rows = db.execute(
        """SELECT snippet,heading,line_start,line_end FROM chunks
           WHERE asset_id=? AND line_start>? AND line_start<=?
           ORDER BY line_start,id LIMIT 8""",
        (sid, last, last + 10),
    )
    source = None
    for item in rows:
        following = item["snippet"]
        if item["heading"] != row["heading"] or _BARE.fullmatch(following):
            break
        line = item["line_start"]
        if line <= last or line - last > 3 or len(content) + line - last + len(following) > MAX_SNIPPET:
            break
        # Most numbered instructions are followed by prose. Reject it
        # before loading the source document to verify a possible fence.
        if shell_only and (
            line == last + 1
            or not all(_SHELL_LINE.fullmatch(s) for s in following.split("\n"))
            or _SHELL_OPTION.search(following)
            or not titles.public_text(following)
        ):
            break
        gap = []
        if line > last + 1:
            if source is None:
                record = db.execute(
                    "SELECT text FROM extracted WHERE asset_id=? AND parser=?",
                    (sid, knowledge.PARSER_VERSION),
                ).fetchone()
                if record is None:
                    return row
                source = record[0].split("\n", last + 10)
            gap = source[last : line - 1]
            if len(gap) != line - last - 1:
                break
        if shell_only:
            if not _shell_block(item, source, gap):
                break
        elif sequence and (step := _STEP.match(following)):
            if any(g.strip() for g in gap) or int(step[1]) != int(sequence[1]) + 1:
                break
            sequence = step
        elif fields and (field := _ATTRIBUTE.match(fold(following))):
            if any(g.strip() for g in gap) or field[1] in fields:
                break
            fields.add(field[1])
        elif parameters and _TABLE.fullmatch(following):
            if any(g.strip() and not _DIVIDER.fullmatch(g) for g in gap):
                break
            if table and gap and not any(_DIVIDER.fullmatch(g) for g in gap):
                break
            table = True
        elif command and not table and gap and _FENCE.fullmatch(gap[-1]):
            if any(g.strip() for g in gap[:-1]):
                break
            sequence = None
            fields.clear()
        else:
            break
        content += "\n" * (line - last) + following
        last = item["line_end"]
        if not (table or sequence or fields):
            break
    if last == cite["line_end"]:
        return row
    return _excerpt(row, content, first, last, row["heading"])
