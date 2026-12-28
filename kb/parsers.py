"""Offline extraction with positions in the immutable text, never in cleaned HTML."""

from __future__ import annotations

import html
import io
import json
import re
import unicodedata
from bisect import bisect_left
from dataclasses import dataclass, field
from pathlib import PurePosixPath

PARSER_VERSION = "local-6"
# A fact must fit in a search snippet. Longer cells remain searchable as passages.
MAX_SNIPPET = 400
MAX_TEXT = 16 * 1024 * 1024
MAX_PAGES = 1000
MAX_LINES = 250_000
MAX_CHUNKS = 100_000
_DIVIDER = re.compile(r"\s*:?-{2,}:?\s*")
_REFERENCE_DIVIDER = re.compile(r"\s*:?-+:?\s*")


@dataclass(frozen=True)
class Passage:
    line_start: int
    line_end: int
    page: int | None
    heading: str
    snippet: str


@dataclass(frozen=True)
class Fact:
    product: str
    attribute: str
    value: str
    line: int
    column: int
    header_line: int
    origin: str
    unit: str | None = None
    condition: str | None = None
    refdes: str | None = None


@dataclass
class Parsed:
    text: str
    passages: list[Passage] = field(default_factory=list)
    facts: list[Fact] = field(default_factory=list)
    page_starts: list[int] = field(default_factory=list)
    # Only syntax recognized outside fenced code can create a title anchor.
    headings: list[tuple[int, int, str]] = field(default_factory=list)
    # Bind non-specification measurements to their printed column headers.
    # Values and mode names are never promoted to titles by this mapping.
    table_headers: dict[int, int] = field(default_factory=dict)


def _plain(s: str) -> str:
    """Keep visible labels, omit link targets and images from search projections."""
    s = re.sub(r"<!--.*?(?:-->|$)", " ", s)
    s = re.sub(r"!\[[^]\n]*\]\([^)\n]*\)", "", s)
    s = re.sub(r"\[([^]\n]*)\]\([^)\n]*\)", r"\1", s)
    s = re.sub(r"<br\s*/?>", " / ", s, flags=re.IGNORECASE)
    s = re.sub(r"</?[a-zA-Z][^>\n]*>", " ", s)
    s = html.unescape(s.replace("**", "").replace("\x60", ""))
    return " ".join(s.split())


def _cells(line: str) -> list[str]:
    line = line.strip().removeprefix("|").removesuffix("|")
    return [_plain(x.replace(r"\|", "|")) for x in re.split(r"(?<!\\)\|", line)]


def reference_cells(line: str) -> list[str]:
    """Literal cells for review. Never split ambiguous or partial rows."""
    if (
        not isinstance(line, str)
        or not line.startswith("|")
        or not line.endswith("|")
        or "\\|" in line
        or len(line.splitlines()) != 1
    ):
        return []
    return [part.strip() for part in line[1:-1].split("|")]


def reference_shape(header: str, row: str, skus: str | None = None) -> bool:
    """Validate the shape of a printed excerpt without choosing a product."""
    names, values = map(reference_cells, (header, row))
    if not 2 <= len(names) == len(values) <= 12 or not all(names) or not values[0]:
        return False
    labels = names
    if skus is not None:
        labels = reference_cells(skus)
        if len(labels) != len(names) or not all(labels) or labels[0].casefold() != "sku":
            return False
    elif values[0].casefold() == "sku":
        # This is the printed SKU row itself. No other label row is needed.
        labels = values
        if not all(labels):
            return False
    unique = {unicodedata.normalize("NFKC", v).casefold() for v in labels[1:]}
    return len(unique) == len(labels) - 1


def _unit(value: str) -> str | None:
    # Do not call a clock rate the unit of an SoC, nor bits bytes.
    match = re.match(
        r"^(?:[<>]=?|[≤≥])?\s*[±+−-]?\s*\d+(?:\.\d+)?(?:\s*[x×~～–-]\s*\d+(?:\.\d+)?)*\s*"
        r"(Gbit|Mbit|[kKmM]bit|GHz|MHz|kHz|Hz|MiB|GiB|KiB|GB|MB|KB|kB|Gb|Mb|Kb|"
        r"mAh|Ah|Wh|mA|μA|µA|mW|mV|mm|cm|kg|mg|g|MP|[hkM]?Pa|dB(?:FS|V)?|°C|℃|"
        r"小时|分钟|天|英寸|寸|[hWVAm%\"])(?![a-zA-Z])",
        value,
    )
    return match[1] if match else None


_SPEC_HEADERS = {
    "规格",
    "规格参数",
    "规格项",
    "主控资源",
    "项目",
    "参数名",
    "属性",
    "名称",
    "参数",
    "spec",
    "specs",
    "specification",
    "specifications",
    "item",
    "parameter",
    "property",
    "resources",
    "hardware",
    "hardware resources",
    "仕様",
}
_VALUE_HEADERS = {
    "参数",
    "参数值",
    "值",
    "内容",
    "value",
    "parameter",
    "parameters",
    "specification",
    "仕様",
}
_SPEC = re.compile(
    r"(?:产品|技术|硬件)?(?:规格(?:参数)?|技术参数)|(?:technical )?spec(?:ification)?s?|仕様",
    re.IGNORECASE,
)
_COMPARE = re.compile(
    r"产品对比|规格对比|产品比较|型号对比|(?:product )?comparison|比較", re.IGNORECASE
)
_COMPARISON_FIRST = {
    "",
    "硬件外设",
    "硬件",
    "特性",
    "产品",
    "商品",
    "型号",
    "feature",
    "peripherals",
    "model",
    "product",
    "product compare",
} | _SPEC_HEADERS
_NULL = {"", "-", "—", "/", "n/a", "待确认", "未知"}


def _component(function: str) -> str | None:
    """Only unambiguous component functions, not connectors or incidental mentions."""
    description = re.split(r"[,，。;；]", function)[0]
    if re.search(
        r"拓展|扩展|接口|排针|卡座|转接|编码器|连接器|connector|expander|偏置|滤波|电阻|磁珠|电容|"
        r"开关|保护|放大|编解码|模数转换|稳压|电源轨|\b(?:adc|ldo|codec|amp)\b",
        description,
        re.IGNORECASE | re.ASCII,
    ):
        return None
    for label, pattern in (
        ("电源管理芯片", r"电源管理(?:芯片|IC|单元)|\bPM(?:IC|U)\b"),
        ("主控", r"主控(?:模组|制器|芯片|核心)?$"),
        ("麦克风", r"(?:麦克风|microphone)$"),
        ("IMU", r"(?:\bIMU|惯性测量单元|六轴姿态传感器|六轴惯性传感器)(?:$|[，, ]?地址)"),
        ("摄像头", r"(?:摄像头|图像传感器)$"),
    ):
        if re.search(pattern, description, re.IGNORECASE):
            return label
    return None


def _table(
    parsed: Parsed,
    asset: dict,
    heading: str,
    header: list[str],
    header_line: int,
    line: int,
    row: list[str],
) -> None:
    if len(row) != len(header) or len(row) < 2:
        return
    parsed.table_headers[line] = header_line
    owner = asset.get("product") or asset.get("subject") or ""
    fields = [s.casefold() for s in header]

    def add(
        product: str,
        attribute: str,
        value: str,
        column: int,
        origin: str,
        condition: str | None = None,
        refdes: str | None = None,
        unit: str | None = None,
    ) -> None:
        if (
            not attribute
            or value.lower() in _NULL
            or len(attribute) + len(value) + len(condition or "") + len(unit or "") + len(refdes or "")
            > MAX_SNIPPET - 12
        ):
            return
        parsed.facts.append(
            Fact(
                product,
                attribute,
                value,
                line,
                column,
                header_line,
                origin,
                unit or _unit(value),
                condition or None,
                refdes,
            )
        )

    # Generic two-column tables under other headings (pinout, revision history)
    # are not specifications. Also accept the explicit 规格|参数 form without a heading.
    explicit = fields[0] in {"规格", "specification"} and fields[1] in _VALUE_HEADERS
    is_spec = _SPEC.fullmatch(heading) or (
        explicit and not re.search("引脚|历史|版本|pinout|changelog", heading, re.IGNORECASE)
    )
    owner_column = bool(owner) and owner.casefold() in fields[1:]
    comparison = _COMPARE.fullmatch(heading) or (is_spec and owner_column)
    # 参数 | 说明 is also used for instructions. Accept a description
    # column as a value only for a pair under a specification heading.
    described = _SPEC.fullmatch(heading) and fields == ["参数", "说明"]
    if is_spec and fields[0] in _SPEC_HEADERS and (fields[1] in _VALUE_HEADERS or described):
        extras = {}
        for name, cell in zip(fields[2:], row[2:]):
            if name in {"单位", "unit", "units"} and "unit" not in extras:
                extras["unit"] = cell
            elif (
                name in {"条件", "工作条件", "测试条件", "condition", "conditions"}
                and "condition" not in extras
            ):
                extras["condition"] = cell
            else:
                return
        add(owner, row[0], row[1], 2, "spec", **extras)
    elif comparison and fields[0] in _COMPARISON_FIRST:
        if fields[0] in {"产品", "商品", "型号", "model", "product", ""} and not owner_column:
            # Rows are products only when the table declares this orientation
            # or a blank corner is followed by a recognizable property name.
            if not fields[0] and not set(fields[1:]) & {"soc", "mcu", "flash", "主控", "型号"}:
                return
            for col, label in enumerate(header[1:], 2):
                if row[0]:
                    add(row[0], label, row[col - 1], col, "comparison")
        else:
            for col, model in enumerate(header[1:], 2):
                if model and model.casefold() not in _VALUE_HEADERS:
                    add(model, row[0], row[col - 1], col, "comparison")
    elif (
        asset.get("collection") == "schematic-desc"
        and heading == "主要器件"
        and header[:3] == ["位号", "型号", "作用"]
    ):
        # A location marked as optional or not fitted is useful as drawing
        # evidence, but can never establish an installed component. Pinned
        # descriptions are served by the sheet-aware reader, not as specs.
        if (
            asset.get("schematic_sources")
            or re.search(
                r"\b(?:NC|DNP|DNI|optional)\b|选配|可选|预留|未装|未标|待确认|未焊",
                " ".join(row[:3]),
                re.ASCII | re.IGNORECASE,
            )
            or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.+-]*\d[A-Za-z0-9_.+-]*", row[1])
        ):
            return
        label = _component(row[2])
        if label:
            add(owner, label, row[1], 2, "component", refdes=row[0])


def source_lines(lines, *, markdown=True):
    """Preserve line numbers while sharing the parser's comment and code boundaries."""
    fence = None
    comment = False
    for raw in lines:
        stripped = raw.strip()
        if markdown and not fence:
            # Editorial comments can contain literal headings. Preserve line
            # numbers in the original, but keep them out of title generation.
            if comment:
                _, end, stripped = stripped.partition("-->")
                comment = not end
                stripped = stripped.strip()
            if "<!--" in stripped:
                stripped = re.sub(r"<!--.*?-->", " ", stripped).strip()
                if "<!--" in stripped:
                    comment = True
                    stripped = stripped.partition("<!--")[0].strip()
        if markdown and stripped:
            marker = re.match(r"^(\x60{3,}|~{3,})", stripped)
            if marker and (not fence or marker[1].startswith(fence)):
                fence = None if fence else marker[1]
                stripped = ""
        yield raw, stripped, bool(fence)


def _segments(parsed: Parsed, lines: list[str], asset: dict, *, page=None, start=1, markdown=False):
    """Group short adjacent lines. Never cross page, heading or table row boundaries."""
    # Translations include single-dash alignment cells. Support them from
    # this collection's first publication without changing established
    # indexes or the extraction of authoritative product facts.
    divider = _REFERENCE_DIVIDER if asset.get("collection") == "product-languages" else _DIVIDER
    heading = ""
    header = None
    header_line = 0
    buf: list[str] = []
    first = last = 0

    def flush():
        if buf:
            parsed.passages.append(Passage(first, last, page, heading, "\n".join(buf)))
            buf.clear()

    for i, (raw, stripped, fence) in enumerate(source_lines(lines, markdown=markdown)):
        if start + i > MAX_LINES or len(parsed.passages) + len(parsed.facts) > MAX_CHUNKS:
            raise ValueError("Document contains too many text records")
        n = start + i
        if not stripped:
            flush()
            header = None
            continue
        if markdown and not fence:
            h = None if raw.startswith(("    ", "\t")) else re.match(r"^(#{1,6})\s+(.+)$", stripped)
            if h:
                flush()
                header = None
                heading = _plain(h[2][:8192]).strip(" #")[:150]
                if heading:
                    parsed.headings.append((n, len(h[1]), heading))
            if "|" in stripped and len(raw) < 8192:
                if header is None and i + 1 < len(lines):
                    sep = lines[i + 1].strip().strip("|")
                    if (
                        "|" in sep
                        and len(sep) < 8192
                        and all(divider.fullmatch(cell) for cell in sep.split("|"))
                    ):
                        header = _cells(raw)
                        header_line = n
                if header:
                    if n == header_line + 1:
                        continue
                    if n > header_line + 1:
                        _table(parsed, asset, heading, header, header_line, n, _cells(raw))
            else:
                header = None
        s = _plain(stripped) if markdown and not fence and len(raw) < 8192 else stripped
        if not s:
            continue
        if header or len(s) + sum(map(len, buf)) + len(buf) > MAX_SNIPPET:
            flush()
        # Preserve the single original line number for long Markdown/PDF lines.
        offset = 0
        while len(s) - offset > MAX_SNIPPET:
            parsed.passages.append(Passage(n, n, page, heading, s[offset : offset + MAX_SNIPPET]))
            offset += MAX_SNIPPET - 32
        s = s[offset:]
        if not buf:
            first = n
        last = n
        buf.append(s)
        if header:
            flush()
    flush()


def _pdf(asset: dict, data: bytes) -> Parsed:
    try:
        from pypdf import PdfReader
        from pypdf.errors import PyPdfError
    except ImportError:
        raise ValueError("PDF parser is not installed") from None
    try:
        pdf = PdfReader(io.BytesIO(data))
        if pdf.is_encrypted or not 0 < len(pdf.pages) <= MAX_PAGES:
            raise ValueError
        pages = []
        count = 0
        for page in pdf.pages:
            text = (page.extract_text() or "").replace("\r\n", "\n").replace("\r", "\n")
            count += len(text)
            if count > MAX_TEXT:
                raise ValueError
            pages.append(text)
    except (
        PyPdfError,
        ValueError,
        OSError,
        IndexError,
        KeyError,
        TypeError,
        OverflowError,
        RecursionError,
    ):
        # Do not put raw file contents or library exceptions into task receipts.
        raise ValueError("Unreadable, encrypted or oversized PDF") from None
    return pdf_pages(asset, pages)


def pdf_pages(asset: dict, pages: list[str]) -> Parsed:
    """Preserve physical pages, including empty pages, in every extraction path."""
    if not any(text.strip() for text in pages):
        raise ValueError("No extractable PDF text; OCR required")
    parsed = Parsed("\n".join(pages))
    start = 1
    for i, page_text in enumerate(pages, 1):
        lines = page_text.split("\n")
        parsed.page_starts.append(start)
        _segments(parsed, lines, asset, page=i, start=start)
        start += len(lines)
    return parsed


def _directory_entries(parsed: Parsed):
    """Keep one JSON object per citation, including when labels or links repeat."""
    text = parsed.text
    objects = []

    def remember(pairs):
        obj = dict(pairs)
        if len(pairs) != len(obj) or len(objects) >= MAX_CHUNKS:
            raise ValueError("Duplicate key or excessive directory size")
        objects.append(obj)
        return obj

    try:
        data = json.loads(text, object_pairs_hook=remember)
        entries = {}
        if "resource" in data:
            for category, section in data["resource"].items():
                for item in section["list"]:
                    entries[id(item)] = (category, item["Name"])
        else:
            if data.get("Introduction"):
                intro = data["Introduction"]
                entries[id(intro)] = ("", intro["title"])
            for section in data["Contents"]:
                for item in section["detail"]:
                    entries[id(item)] = (section["category"], item["title"])
        if not entries or any(
            not isinstance(k, str) or not isinstance(v, str) or not v.strip()
            for k, v in entries.values()
        ):
            raise ValueError("Missing directory entries")
        # 原件中的转义序列可以是合法 ASCII，但解码后的目录标题必须能写入 SQLite。
        for category, name in entries.values():
            category.encode("utf-8")
            name.encode("utf-8")
    except (TypeError, KeyError, AttributeError, RecursionError, UnicodeEncodeError):
        raise ValueError("Malformed directory") from None

    # object_pairs_hook sees objects in closing-brace order. Skip JSON strings
    # (including escaped quotes) and preserve exact original line numbers.
    newlines = [match.start() for match in re.finditer("\n", text)]
    stack = []
    decoded = iter(objects)
    for token in re.finditer(r'"(?:[^"\\]|\\.)*"|[{}]', text):
        if token[0] == "{":
            stack.append(token.start())
            continue
        if token[0] != "}":
            continue
        pos, end = stack.pop(), token.end()
        item = next(decoded)
        if id(item) not in entries:
            continue
        category, name = entries[id(item)]
        first = bisect_left(newlines, pos) + 1
        heading = " › ".join(v for v in (category, name) if v)[:150]
        raw = text[pos:end]
        # Keep the line containing the name and the following URL together
        # whenever possible. Longer descriptions can still be read by line.
        lines = raw.split("\n")
        chunk = Parsed(raw)
        _segments(chunk, lines, {}, start=first)
        parsed.passages.extend(
            Passage(p.line_start, p.line_end, None, heading, p.snippet) for p in chunk.passages
        )
        if len(parsed.passages) > MAX_CHUNKS:
            raise ValueError("Excessive directory size")


def parse(asset: dict, data: bytes) -> Parsed:
    """Extract offline. The caller owns input limits, job isolation and publication."""
    ext = (asset.get("ext") or PurePosixPath(asset.get("path", "")).suffix).lower().lstrip(".")
    if ext == "pdf":
        return _pdf(asset, data)
    if len(data) > MAX_TEXT or b"\x00" in data:
        raise ValueError("Not a supported text document")
    try:
        raw = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("Not a UTF-8 document") from None
    text = raw.replace("\r\n", "\n").replace("\r", "\n")
    parsed = Parsed(text)
    if text.count("\n") >= MAX_LINES:
        raise ValueError("Document contains too many lines")
    if ext == "json" and asset.get("collection") == "docs-center":
        _directory_entries(parsed)
        return parsed
    _segments(parsed, text.split("\n"), asset, markdown=ext in {"md", "mdx", "markdown"})
    if asset.get("collection") == "product-languages":
        # Keep translated passages independent from canonical hardware facts.
        parsed.facts.clear()
    return parsed
