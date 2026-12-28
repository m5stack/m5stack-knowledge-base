"""Join small, verifiable windows from the caller's current original sources.

No note generation or result cache. A join must satisfy all its obligations
from the current request's authorized, indexed files. A missing side is not
an answer. The ordinary catalog, facts and file routes stay independent.
"""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from dataclasses import dataclass

from . import catalog, guide_review, knowledge, semantic
from .evidence_sources import CODE, REPOS, WEB, trusted_web
from .files import by_collection
from .originals import verified_bytes, verify_index_source
from .retrieval import enrich, ready

PRODUCTS = "products-docs"
GUIDES = "docs-center"
UIFLOW = "uiflow2-docs"
FLAGS = re.ASCII | re.IGNORECASE
# Guard the automatic join. In particular never relax exact part, document,
# explicit scope, history, exclusions or a request to compare editions.
_EXPLICIT = re.compile(
    r"不包括|排除|除了|不要|而非|仅限|忽略|除外|不含|(?<!是)不是|固件版本|不同版本|对比|比较|原件|下载|附件|原理图|数据手册|第\s*\d+\s*页|"
    r"只查|只看|不查|不看|而是|跳过|去掉|剔除|旧版|历史版本|"
    r"\b(?:except|exclude|excluding|without|ignore|omit|not|only|versus|compare|instead of the|"
    r"pdf|schematic|datasheet|manual|download|file name|filename|page\s*\d+|revision|v?\d+\.\d+\.\d+|"
    r"skip|leave out|drop|do not|don['’]t|vs|excluding)\b"
    r"|https?://|\.pdf\b",
    FLAGS,
)
_COMPONENT = re.compile(r"(?<![\w-])[ACMKSU]\d{3}(?:-[A-Za-z0-9]+)*(?![\w-])", FLAGS)
_PATH = re.compile(r"[\s_\-./]+")
_BOARDS = re.compile(r"\b(?:core|atom|stick)\s+(?=[a-z]\d)", FLAGS)
_FAMILY = re.compile(r"\b(?:M5)?(?:Core|Stick|Atom|Tab|Stamp|Cardputer|StackChan)[a-z\d_-]*\b", FLAGS)
_EDITION = re.compile(r"\bv\d+(?:\.\d+)+\b", FLAGS)


def flat(s):
    return _PATH.sub("", s.casefold())


def check_conditions(body, result):
    """Keep related paragraphs, but flag absent literal constraints.

    A score is not proof of a named client, interface, method or second SKU.
    Do not change field lookups, explicit scopes or retrieval diagnostics.
    """
    if (
        result.get("outcome") != "found"
        or "evidence_scope" in result
        or body.filters
        or body.collections
        or body.related
        or body.attribute
        or body.criteria
        or body.include_history
        or body.retrieval == "semantic"
        or not result.get("results")
        or any(r.get("type") != "passage" for r in result["results"])
    ):
        return
    q = unicodedata.normalize("NFKC", body.q)
    if len(q) > 450 or _EXPLICIT.search(q):
        return
    needed = set()
    if re.search(r"\bMCP\b", q, FLAGS):
        needed.update(re.findall(r"\b(?:stdio|SSE|Claude|Cursor|Codex)\b", q, FLAGS))
    if re.search(r"排针|header", q, FLAGS):
        ports = set(re.findall(r"\bport[\s._-]?[abc]\b", q.lower(), FLAGS))
        if len(ports) > 1:
            needed.update(ports)
    if re.search(r"回中|回位|self[- ]cent|return to cent|兼容|连接|适配|compatible", q, FLAGS):
        codes = set(_COMPONENT.findall(q.upper()))
        if len(codes) > 1:
            needed.update(codes)
    if re.search(r"\b(?:getAccel|getGyro)\b|外接.*灯带|external.*strip", q, FLAGS):
        needed.update(_COMPONENT.findall(q.upper()))
    if re.search(r"外接|外部|external", q, FLAGS) and re.search(r"\bChain\s+\w+", q, FLAGS):
        needed.update(re.findall(r"\bChain\s+[A-Za-z0-9_-]+", q, FLAGS))
    if _FAMILY.search(q):
        needed.update(re.findall(r"\b(?:Speaker|Recorder|Imu)\.\w+\b", q, FLAGS))
    if not needed:
        return
    rows = result["results"]
    parts = [
        str(s)
        for row in rows
        for s in (
            row.get("heading") or "",
            row.get("product") or "",
            row.get("snippet") or "",
            row.get("sku") or "",
            row.get("citation", {}).get("sku") or "",
        )
    ]

    def present(term):
        if _COMPONENT.fullmatch(term):
            return term.upper() in {v.upper() for p in parts for v in _COMPONENT.findall(p)}
        return any(flat(term) in flat(p) for p in parts)

    if not all(present(t) for t in needed):
        result.update(outcome="insufficient_evidence", review_required=True)
        for row in rows:
            row["review_required"] = True


@dataclass(frozen=True)
class Span:
    doc: Document
    start: int
    end: int
    page: int | None = None


@dataclass
class Document:
    asset: dict
    lines: list[str]

    def locate(self, pattern, *, start=1, stop=None):
        return next(self.positions(pattern, start=start, stop=stop), None)

    def positions(self, pattern, *, start=1, stop=None):
        regex = re.compile(pattern, FLAGS)
        for i in range(max(1, start), min(stop or len(self.lines), len(self.lines)) + 1):
            if regex.search(self.lines[i - 1]):
                yield i

    def span(self, first, last, *, page=None):
        if not first or not last or first > last:
            return None
        first = max(first, 1)
        last = min(len(self.lines), last)
        while first <= last and not self.lines[first - 1].strip():
            first += 1
        while first <= last and not self.lines[last - 1].strip():
            last -= 1
        if first <= last and sum(len(s) + 1 for s in self.lines[first - 1 : last]) <= 3800:
            return Span(self, first, last, page)
        return None

    def near(self, pattern, before=0, after=0, *, start=1, stop=None):
        pos = self.locate(pattern, start=start, stop=stop)
        if pos:
            return self.span(max(1, pos - before), min(stop or len(self.lines), pos + after))
        return None

    def between(self, pattern, end, *, before=0, after=0, within=28, start=1):
        first = self.locate(pattern, start=start)
        if first:
            last = self.locate(end, start=first, stop=first + within)
            if last:
                return self.span(max(1, first - before), last + after)
        return None

    def section(self, title, *, max_lines=27):
        start = self.locate(r"^#{1,5}\s+.*(?:" + title + ")")
        if start:
            stop = self.locate(r"^#{1,5}\s+", start=start + 1) or len(self.lines) + 1
            if stop - start <= max_lines:
                return self.span(start, stop - 1)
        return None

    def text(self, span):
        return "\n".join(self.lines[span.start - 1 : span.end])

    def heading(self, pos):
        if self.asset["collection"].startswith("code:") or self.asset["path"].endswith(".py"):
            return self.asset["path"].rsplit("/", 1)[-1]
        for line in reversed(self.lines[max(0, pos - 80) : pos]):
            if re.match(r"^#{1,6}\s", line):
                return line.lstrip("# ").strip()[:140]
        return (self.asset.get("title") or self.asset.get("product") or self.asset["collection"])[:140]


class Sources:
    def __init__(self, store, db, idx, user, body):
        self.store, self.db, self.idx, self.user, self.body = store, db, idx, user, body
        self.allowed = set(user.restrict("search", body.collections, body.filters))
        self._items = {}
        self._text = {}
        self.q = unicodedata.normalize("NFKC", body.q.strip())
        self._targets = None

    def has(self, pattern):
        return re.search(pattern, self.q, FLAGS)

    def items(self, collection):
        if collection not in self.allowed:
            return ()
        if collection not in self._items:
            live = by_collection(self.store, self.db, [collection], indexed=True)
            self._items[collection] = {
                a["path"]: a
                for a in catalog.filter_assets(live, {})
                if ready(a) and guide_review.eligible(a, self.body)
            }
        return self._items[collection].values()

    def open(self, asset):
        if not asset or asset["collection"] not in self.allowed:
            return None
        key = asset["asset_id"]
        if key not in self._text:
            row = self.idx.execute(
                "SELECT text FROM extracted WHERE asset_id=? AND parser=? AND length(text)<=524288",
                (key, knowledge.PARSER_VERSION),
            ).fetchone()
            if not row:
                return None
            self._text[key] = Document(asset, row[0].split("\n"))
        return self._text[key]

    def path(self, collection, path):
        self.items(collection)
        return self.open(self._items.get(collection, {}).get(path))

    def api(self, topic):
        return self.path(UIFLOW, "static/zh_CN/uiflow2-docs/" + topic + ".md")

    def tutorial(self, path):
        return self.path(GUIDES, "zh_CN/" + path + ".md")

    def code(self, repo, path):
        if repo not in REPOS:
            return None
        rows = [
            a
            for a in self.items("code:" + repo)
            if a.get("path_in_repo") == path
            and a.get("role") == "implementation"
            and a.get("is_current") is True
            and a.get("commit") == a.get("source_rev")
            and a.get("repo") == repo
            and a.get("source") == repo
        ]
        return self.open(rows[0]) if len(rows) == 1 else None

    def web(self, subject):
        rows = [a for a in self.items(WEB) if a.get("subject") == subject and trusted_web(a)]
        return self.open(rows[0]) if len(rows) == 1 else None

    def schematics(self, board):
        # Require the reviewed attachment of this exact product revision.
        # A carried-over PDF with an old product name is not sufficient.
        page = board.asset
        for sheet in self.items("schematics"):
            media = sheet.get("media") or {}
            if (
                sheet.get("product") == page["product"]
                and sheet.get("evidence_collection") == PRODUCTS
                and sheet.get("evidence_path") == page["path"]
                and sheet.get("evidence_sha256") == page["sha256"]
                and not media.get("legacy")
                and media.get("method") in {"text", "mixed"}
                and (doc := self.open(sheet))
            ):
                yield doc

    def pdf_range(self, doc, span):
        if not span:
            return None
        rows = self.idx.execute(
            """SELECT page,first_line FROM pdf_page_index
               WHERE asset_id=? AND first_line<=? ORDER BY page DESC LIMIT 1""",
            (doc.asset["asset_id"], span.end),
        ).fetchone()
        if not rows or rows[1] > span.start or rows[0] in doc.asset["media"].get("ocr_pages", []):
            return None
        return doc.span(span.start, span.end, page=rows[0])

    def products(self):
        if self._targets is not None:
            return self._targets
        self._targets = []
        if PRODUCTS not in self.allowed:
            return []
        q = _BOARDS.sub(lambda m: m[0].strip(), self.q)
        q = re.sub(r"\bM5(?=StickC|StickS3|Cardputer|CoreS3)", "", q, flags=FLAGS)
        q = re.sub(r"\b(Cardputer)\s+(?=UNO\s*Q\b)", r"\1 for ", q, flags=FLAGS)
        q = re.sub(r"\b(Unit|Hat)\s+ENV\s+(IV|III|II)\b", r"\1 ENV-\2", q, flags=FLAGS)
        view = by_collection(self.store, self.db, [PRODUCTS], indexed=True)
        names = catalog.names_in_query(view, q)
        # Try a reversed module name only if the normal order did not
        # resolve. An English verb in front of a module is not its name.
        if not any(n.startswith("Module13.2 ") for n in names):
            reverse = re.sub(r"([a-z][\w-]*)\s+(Module13\.2)\b", r"\2 \1", q, flags=FLAGS)
            if reverse != q:
                resolved = catalog.names_in_query(view, reverse)
                if set(names) < set(resolved):
                    names = resolved
        # ENV generations exist as both HAT and Unit. Only a named Grove
        # connector selects an external Unit when the form is omitted.
        if self.has(r"\b(?:Port[. _-]?A|Grove|I2C)\b") and not self.has(r"\b(?:hat|unit)\b"):
            revised = re.sub(r"\bENV[ _-]?(IV|III|II)\b", r"Unit ENV-\1", q, flags=FLAGS)
            if revised != q:
                names = catalog.names_in_query(view, revised)
        targets = {p["product"]: p for p in self.items(PRODUCTS) if p.get("product")}
        if not names or _EDITION.search(q):
            names = self._specific_names(q, targets, names)
        codes = {s.upper() for s in _COMPONENT.findall(q)}
        # SKU must agree with every named target. Do not guess by substring.
        by_sku = {}
        for code in codes:
            matches = [p for p in targets.values() if code in (p.get("sku") or "").upper().split("/")]
            if len(matches) != 1:
                return []
            by_sku[code] = matches[0]["product"]
        if names and set(by_sku.values()) - set(names):
            return []
        if not names:
            names = list(dict.fromkeys(by_sku.values()))
        if not names or len(names) > 4 or any(n not in targets for n in names):
            return []
        for model in _FAMILY.findall(q):
            # Do not silently drop an unknown host or a different generation.
            if model.lower() in {"cores", "sticks", "tabs"}:
                continue
            token = flat(model).removeprefix("m5").removesuffix("userdemo")
            if token and not any(token in flat(n) for n in names):
                return []
        # A parenthesized model may refine its series name, e.g. Panel (Panel3).
        if "(" in q and len(names) > 1:
            names = [
                n
                for n in names
                if not any(
                    o != n and flat(o).startswith(flat(n)) and flat(o) in flat(q.split("(", 1)[1])
                    for o in names
                )
            ]
        for edition in _EDITION.findall(q):
            major = edition.lower().removesuffix(".0")
            if not any(
                flat(edition) in flat(n) or (targets[n].get("sku") or "").lower().endswith("-" + major)
                for n in names
            ):
                return []
        self._targets = [targets[n] for n in names]
        return self._targets

    @staticmethod
    def _specific_names(q, targets, names):
        """Expand a shortened family only if a single published part fits.

        A width, a generation and a form factor are different qualifiers.
        Reject a short form when it also names a Unit or a different board.
        """
        proposals = set()
        for title, item in targets.items():
            variant = re.fullmatch(r"Module\d+\.\d+ (.+)", title)
            if variant:
                tail = variant[1]
                if len(flat(tail)) < 5 or re.search(r"\b(?:unit|hat|base|core|cable)\b", q, FLAGS):
                    continue
                words = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", tail)
                parts = re.findall(r"[a-z]+|\d+|[^a-z\d\s]", words, FLAGS)
                pattern = r"\s*".join(map(re.escape, parts))
                hit = re.search(r"(?<![\w.-])" + pattern + r"(?![\w.-])", q, FLAGS)
                if not hit or re.match(r"\s*v\d", q[hit.end() :], FLAGS):
                    continue
                if not re.search(r"\bModule\b", q, FLAGS) and any(
                    name != title and flat(name.partition(" ")[2]) == flat(tail) for name in targets
                ):
                    continue
                if re.search(r"\bModule\d", q, FLAGS) and flat(title) not in flat(q):
                    continue
                proposals.add(title)
            elif title.startswith("Faces ") and (
                number := re.search(r"-V(\d+)$", item.get("sku") or "")
            ):
                base = title.removeprefix("Faces ").removesuffix(number[1])
                if title.endswith(number[1]) and re.search(
                    r"\b" + re.escape(base) + r"\s+v" + number[1] + r"\.0\b", q, FLAGS
                ):
                    proposals.add(title)
        if len(proposals) == 1:
            title = proposals.pop()
            return [n for n in names if not flat(title).startswith(flat(n))] + [title]
        return names

    def single(self):
        targets = self.products()
        return self.open(targets[0]) if len(targets) == 1 else None

    def result(self, scope, *spans, complete=False):
        """Return exact consecutive text with independent revision pins.

        The caller can only mark a complete join if all required ranges made
        it onto this page. Incomplete evidence never establishes compatibility.
        """
        selected = []
        seen = set()
        required = len(spans)
        for span in spans:
            if not span:
                continue
            key = (span.doc.asset["asset_id"], span.start, span.end)
            if key not in seen:
                selected.append(span)
                seen.add(key)
        if not selected:
            return None
        rows = []
        size = 0
        # Also verify the dispatch and binding files used to choose a range,
        # even when they are outside the caller's result limit.
        revisions = {}
        for doc in self._text.values():
            a = doc.asset
            if a["collection"] in CODE:
                rev = a.get("source_rev")
                if not rev or revisions.setdefault(a["collection"], rev) != rev:
                    return None
            if a.get("media"):
                verify_index_source(self.store, self.db, a)
            else:
                data = verified_bytes(self.store, self.db, a)
                original = data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
                if original != "\n".join(doc.lines):
                    return None
        checked = set()
        for s in selected[: self.body.limit]:
            a = s.doc.asset
            if self._text.get(a["asset_id"]) is not s.doc:
                return None
            checked.add(a["asset_id"])
            txt = s.doc.text(s)
            if size + len(txt) > 4800:
                break
            size += len(txt)
            item = knowledge._passage(
                a,
                {
                    "heading": s.doc.heading(s.start),
                    "snippet": txt,
                    "page": s.page,
                    "line_start": s.start,
                    "line_end": s.end,
                },
                1.0,
                {},
            )
            cite = item["citation"]
            enrich(self.db, self.user, cite, a)
            if cite.get("method_notices") or cite.get("review_required") or a.get("review_required"):
                complete = False
            rows.append(item)
        if not rows:
            return None
        ok = complete and len(rows) == required
        for row in rows:
            if not ok:
                row["review_required"] = True
        return {
            "outcome": "found" if ok else "insufficient_evidence",
            "results": rows,
            "total": len(selected),
            "evidence_scope": scope,
            "resolved_filters": {},
            "index_status": {"ready": len(checked)},
            "retrieval": semantic.local(self.body.retrieval, "source_evidence"),
            **({} if ok else {"review_required": True}),
        }


def drawing_lead(store, db, user, body, snapshot):
    """Keep an exact 3D file miss. Offer only the named product's 2D drawing."""
    if (
        body.mode != "auto"
        or PRODUCTS not in user.allowed("search")
        or body.collections
        or body.filters
        or body.files
        or body.include_history
        or body.related
        or body.cursor
        or body.attribute
        or body.criteria
        or body.selection
        or body.evidence_collections
        or body.retrieval == "semantic"
        or len(body.q) > 280
        or not re.search(
            r"三维模型|\b3D\s*(?:model\b|模型)|\bSTL\b|\bSTEP\b(?!\s*[- ]?by[- ]?step\b)", body.q, FLAGS
        )
        or _EXPLICIT.search(re.sub(r"下载|\bdownload\b", "", body.q, flags=FLAGS))
    ):
        return None
    try:
        with store.connect(index=True) as idx:
            src = Sources(store, db, idx, user, body)
            doc = src.single()
            if doc and (figure := doc.near(r"^## 尺寸图\s*$", after=2)):
                lead = src.result("dimensions_only", figure, doc.near(r"^\| *(产品尺寸|模块尺寸)\s*\|"))
                if lead:
                    lead.update(index_generation=snapshot.index, related=True)
                    return lead
    except sqlite3.DatabaseError:
        return None
    return None


def lookup(store, db, user, body, snapshot):
    from . import board_evidence, programming_evidence, schematic_evidence, spec_evidence

    if (
        (body.collections and (body.collections != [PRODUCTS] or not spec_evidence.interested(body.q)))
        or body.filters
        or body.related
        or body.attribute
        or body.include_history
        or body.criteria
        or body.retrieval == "semantic"
        or len(body.q) > 450
        or _EXPLICIT.search(body.q)
        or not (
            programming_evidence.interested(body.q)
            or board_evidence.interested(body.q)
            or spec_evidence.interested(body.q)
        )
    ):
        return None
    if (
        not body.collections
        and schematic_evidence.COLLECTION in user.allowed("search")
        and schematic_evidence.part_request(body.q)
        and schematic_evidence.selected(store, db, body)
    ):
        # A device implementation can mention a scan matrix or bus, but
        # cannot establish the part number printed at a board location.
        return None
    try:
        with store.connect(index=True) as idx:
            src = Sources(store, db, idx, user, body)
            result = spec_evidence.lookup(src)
            if not result and not body.collections:
                result = programming_evidence.lookup(src) or board_evidence.lookup(src)
            if result:
                result["index_generation"] = snapshot.index
                return result
    except sqlite3.DatabaseError:
        # A failed optional join must not make an unverified claim.
        return None
    return None
