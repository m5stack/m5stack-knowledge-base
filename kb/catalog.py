"""Deterministic discovery over the caller's *already authorized* manifest.

The caller is responsible for authorization, snapshot selection, pagination and
projecting links. This module never follows a path or interprets file contents.
"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date
from functools import cached_property
from itertools import chain

from . import identity
from .query_syntax import EQUALITY

_FIELDS = {
    "asset_id",
    "product",
    "sku",
    "series",
    "hardware_version",
    "version",
    "kind",
    "role",
    "subject",
    "locale",
    "ext",
    "repo",
    "commit",
    "path",
    "path_in_repo",
    "filename",
    "author",
    "doc_date",
    "family",
    "source",
}


def _visible(assets: list[dict]) -> list[dict]:
    # Historical releases still refer to their own current document revision.
    # Withdrawn rows must not supply aliases, SKU mappings or author hints.
    if isinstance(assets, CatalogView):
        return assets
    return [
        a
        for a in assets
        if ("lifecycle" not in a or a["lifecycle"] != "deleted")
        and ("deleted" not in a or not a["deleted"])
        and ("deleted_at" not in a or not a["deleted_at"])
        and ("current_revision" not in a or a["current_revision"] == a.get("revision"))
    ]


def _fold(text: str | None) -> str:
    return unicodedata.normalize("NFC", text).casefold() if text else ""


def _value(asset: dict, key: str) -> str:
    if key == "filename":
        return asset.get(key) or (asset.get("path") or "").rsplit("/", 1)[-1]
    if key == "ext":
        return asset.get(key) or _value(asset, "filename").rpartition(".")[2]
    if key == "family":
        return asset.get(key) or asset.get("doc_family") or ""
    if key == "author":
        return asset.get("author_id") or asset.get(key) or ""
    if key == "doc_date":
        return asset.get(key) or asset.get("report_date") or ""
    return asset.get(key) or ""


def _shared(asset):
    """An explicitly shared document only binds the declared product and SKU pairs."""
    return asset.get("product_sources") or asset.get("protocol_sources")


def _skus(asset: dict) -> list[str]:
    if asset.get("schematic_skus"):
        # A product page can cover editions absent from its cited drawing.
        return asset["schematic_skus"]
    if sources := _shared(asset):
        # Only for recognizing whole labels. Filtering uses each original pair.
        return [source["sku"] for source in sources]
    # A catalog entry may list multiple accepted SKUs, e.g. C145/K145.
    sku = asset.get("sku")
    if not sku:
        return []
    if asset.get("media", {}).get("grouped"):
        # An attachment on a page covering several SKUs establishes a page
        # association only. Never expand it into per-board compatibility.
        return [sku]
    if ":" not in sku and "/" not in sku:
        return [sku]
    bare = re.sub(r"^sku\s*:\s*", "", sku, flags=re.IGNORECASE)
    if bare == sku and "/" not in sku:
        return [sku]
    return list(dict.fromkeys([sku, bare, *(s.strip() for s in bare.split("/") if s.strip())]))


def _requested_codes(asset):
    """Recognize a member as a constraint, never as a binding on shared media."""
    if asset.get("media", {}).get("grouped") and not _shared(asset):
        return _skus({"sku": asset.get("sku")})
    return _skus(asset)


def attachment_scope(assets, scope):
    """Partition today's authorized view without losing its owner and SKU indexes."""
    if isinstance(assets, CatalogView):
        return assets._attachment_views[scope]
    if scope == "handbook":
        return [
            a
            for a in assets
            if a.get("collection") != "product-images"
            or a.get("media", {}).get("context") == "illustrated_manual"
        ]
    return [
        a
        for a in assets
        if (a.get("media", {}).get("context") == "comparison") == (scope == "comparison")
    ]


def _spelling(name: str) -> str:
    # Product titles may use an ASCII Roman numeral where the directory
    # uses a single glyph. This compatibility spelling is an alias only.
    # Paths, SKUs, revisions and the labels returned to callers stay intact.
    return " ".join(unicodedata.normalize("NFKC", name).casefold().replace("‐", "-").split())


def text_owner(asset):
    if asset["collection"] == "datasheets" and asset.get("subject"):
        return asset["subject"]
    return asset.get("product") or asset.get("subject")


def text_record(asset):
    """A board SKU is not an alias of every component on the board."""
    owner = text_owner(asset)
    if owner == asset.get("product"):
        return asset
    if asset["collection"] == "datasheets":
        return {**asset, "product": owner, "sku": None, "aliases": [], "product_sources": None}
    return {**asset, "product": owner}


def text_records(rows):
    """Reuse the exact authorized view, never a superset of a filtered selection."""
    if isinstance(rows, CatalogView):
        return rows._subjects if rows._subjects is not None else rows
    return [text_record(r) for r in rows]


class CatalogView(tuple):
    """Read-only postings for one authorized, generation-pinned set of rows.

    Build from visible rows only. The full matcher is still authoritative:
    postings can restrict the input but cannot establish a relationship.
    No query, answer, score, user identity, or file byte is stored here.
    """

    def __new__(cls, rows):
        return tuple.__new__(cls, _visible(rows))

    def __init__(self, rows):
        self._init_indexes()
        self._index_rows()

    def _init_indexes(self, parts=()):
        self._parts = parts
        self.collections = frozenset(r.get("collection") for r in self)
        self.products = tuple(r for r in self if r.get("collection") == "products-docs")
        self.owners = defaultdict(set)
        self.codes = defaultdict(set)
        self.aliases = defaultdict(set)
        self.skus = {}
        self.repos = {}
        self.subjects = []
        self.subject_rows = defaultdict(set)
        self.paths = {}
        self.files = {}

    def _index_rows(self):
        for i, row in enumerate(self):
            for key, target in (
                ("filename", self.files),
                ("path", self.paths),
                ("path_in_repo", self.paths),
            ):
                if name := _value(row, key):
                    target.setdefault(_fold(name), name)
            if repo := row.get("repo"):
                self.repos[_fold(repo)] = repo
            if subject := row.get("subject"):
                self.subject_rows[subject].add(i)
                self.subjects.append((_fold(subject), subject, row.get("kind") == "firmware"))
            owners = {p for p in (row.get("product"), *(row.get("related_products") or ())) if p}
            owners.update(s["product"] for s in _shared(row) or ())
            for owner in owners:
                name = _fold(owner)
                self.owners[name].add(i)
                self.aliases[_spelling(owner)].add(name)
            for alias in row.get("aliases") or ():
                if row.get("product"):
                    self.aliases[_fold(alias)].add(_fold(row["product"]))
            for code in _requested_codes(row):
                self.skus[_fold(code)] = code
            for code in _skus(row):
                self.codes[_fold(code)].add(i)

    @classmethod
    def combine(cls, sections):
        """Join just the authorized sections, preserving their original row order."""
        parts = tuple(p for p in sections if p)
        if not parts:
            return cls([])
        if len(parts) == 1:
            return parts[0]
        rows = chain.from_iterable(parts)
        if any(len(p.collections) != 1 for p in parts) or len({p.collections for p in parts}) != len(
            parts
        ):
            return cls(list(rows))
        view = tuple.__new__(cls, rows)
        view._init_indexes(parts)
        offset = 0
        for part in parts:
            for name in ("owners", "codes", "subject_rows"):
                output = getattr(view, name)
                for key, positions in getattr(part, name).items():
                    output[key].update(offset + i for i in positions)
            for key, names in part.aliases.items():
                view.aliases[key].update(names)
            for src, dest in ((part.paths, view.paths), (part.files, view.files)):
                for key, value in src.items():
                    dest.setdefault(key, value)
            view.subjects.extend(part.subjects)
            view.skus.update(part.skus)
            view.repos.update(part.repos)
            offset += len(part)
        return view

    @cached_property
    def _label_maps(self):
        if not self._parts:
            return _base_labels(self)
        # Keep alias and canonical orders separate until the whole authorized
        # scope is assembled. A model in one section can shadow another's SKU.
        maps = (defaultdict(set), defaultdict(set))
        for part in self._parts:
            for merged, source in zip(maps, part._label_maps, strict=True):
                for key, names in source.items():
                    merged[key].update(names)
        return maps

    @cached_property
    def labels(self):
        names, canonical = self._label_maps
        return {**names, **canonical}

    @cached_property
    def common_label_row(self):
        """One representative for label removal only, never for evidence or eligibility."""
        if not self or not (name := self[0].get("product")):
            return None
        first = self[0]
        labels = first.get("aliases") or ()
        codes = _skus(first)
        for row in self:
            if (
                row.get("product") != name
                or text_owner(row) != name
                or (row.get("aliases") or ()) != labels
                or _skus(row) != codes
            ):
                return None
        return first

    @cached_property
    def _families(self):
        return {bool(_value(row, "family")) for row in self}

    @cached_property
    def protocol_records(self):
        """Pinned protocol sources and their files. Do not cache a caller's joins."""
        return tuple(
            row
            for row in self
            if row.get("source") == "product-media"
            and (
                row["collection"] == "product-protocols"
                or row.get("evidence_collection") == "product-protocols"
                or row.get("media", {}).get("context") == "protocol_section"
                or row["collection"] == "product-pdfs"
                and row.get("role") == "other"
            )
        )

    @cached_property
    def _attachment_views(self):
        # Fixed keys, never a query or identity. Share each collection's
        # extracted rows across the image-only and mixed file scopes.
        if self._parts:
            return {
                key: CatalogView.combine([part._attachment_views[key] for part in self._parts])
                for key in ("ordinary", "comparison", "handbook")
            }
        rows = list(self)
        return {
            key: CatalogView(attachment_scope(rows, key))
            for key in ("ordinary", "comparison", "handbook")
        }

    @cached_property
    def _subjects(self):
        # File owners and searchable subjects can differ. Share unchanged
        # sections and avoid retaining evicted catalogs through a self-cycle.
        if self._parts:
            parts = [text_records(p) for p in self._parts]
            if all(a is b for a, b in zip(parts, self._parts, strict=True)):
                return None
            return CatalogView.combine(parts)
        rows = [text_record(r) for r in self]
        if all(a is b for a, b in zip(rows, self, strict=True)):
            return None
        return CatalogView(rows)

    @property
    def default_releases(self):
        # Do not keep an evicted metadata graph alive through a self-reference.
        return self if self._releases is None else self._releases

    @cached_property
    def _releases(self):
        # _versions groups by collection and emits ungrouped rows first.
        # Keep its linear path for a mix of grouped and ungrouped rows
        # within any single collection.
        if self._parts and all(len(part._families) == 1 for part in self._parts):
            parts = sorted(self._parts, key=lambda p: True in p._families)
            current = [part.default_releases for part in parts]
            if all(a is b for a, b in zip(current, self._parts, strict=True)):
                return None
            return CatalogView.combine(current)
        rows = _versions(self, False)
        if len(self) == len(rows) and all(a is b for a, b in zip(self, rows, strict=True)):
            return None
        return CatalogView(rows)

    def candidates(self, product, sku):
        # Retain all competing aliases, all owners of the SKU and the other
        # codes for each owner. Dropping those would make an ambiguous
        # SKU-less reference look like a one-to-one match.
        names = {product, *self.aliases.get(product, ())} if product else set()
        positions = set(self.codes.get(sku, ())) if sku else set()
        for i in positions:
            for source in _shared(self[i]) or (self[i],):
                if source.get("product"):
                    names.add(_fold(source["product"]))
        for name in names:
            positions.update(self.owners.get(name, ()))
        return [self[i] for i in sorted(positions)]

    def named(self, names):
        positions = set()
        for name in names:
            positions.update(self.owners.get(_fold(name), ()))
            positions.update(self.subject_rows.get(name, ()))
        return [self[i] for i in sorted(positions)]


_SERIES_WORD = r"(?:unit|hat|module|base)"
_SERIES_PREFIX = re.compile(r"^" + _SERIES_WORD + " ", re.IGNORECASE | re.ASCII)
_ROMAN = {n: i for i, n in enumerate(("II", "III", "IV", "V", "VI", "VII", "VIII", "IX"), start=2)}
_GENERATION = re.compile(
    r"([a-z]{3,})(?:[ -]?([1-9])|[ -](" + "|".join(_ROMAN) + r"))"
    r"((?:[ +]|-(?![0-9])|\.(?=[a-z])).*)?",
    re.IGNORECASE | re.ASCII,
)
_MINI = re.compile(r"(?<!\S)mini(?!\S)", re.IGNORECASE | re.ASCII)
_ORDINAL = r"(?:第 *)?[一二三四五六七八九十两零〇0-9]{1,4} *代(?!码|号|理|表)"
_SPOKEN_MARKER = re.compile(r"迷你|" + _ORDINAL)
_BEFORE_MODEL = re.compile(r"迷你(?:版)? *$")
_AFTER_MODEL = re.compile(r" *(?:迷你|" + _ORDINAL + ")")
_WRONG_SERIES = re.compile(r"(?<![a-z0-9_.+/-])" + _SERIES_WORD + r" $")
_EXTRA_VARIANT = re.compile(
    r" (?:pro|lite|plus|mini|max|ultra|se|\d+(?:\.\d+)?(?:ma|a))(?![a-z0-9_.+/-])"
)


def has_spoken_label(q: str) -> bool:
    """Cheap gate for optional localized model names, excluding e.g. 'Board2代码'."""
    return "迷你" in q or ("代" in q and _SPOKEN_MARKER.search(q) is not None)


def spoken_labels(product: str) -> list[str]:
    """Derive query spellings from one visible canonical title, never a SKU or path."""
    title = " ".join(unicodedata.normalize("NFKC", product).replace("‐", "-").split())
    model = _SERIES_PREFIX.sub("", title)
    variants = []
    # A short ordinal must be attached to a word, not a rating (10A), chip
    # number (ABC123) or revision (v1.2). Preserve every following qualifier.
    # A mixed-case name ending in one capital and a digit can also denote
    # a platform code (S3, C6). Leave these intact.
    if (match := _GENERATION.fullmatch(model)) and not re.match(r"[a-zA-Z]+[a-z][A-Z][1-9]", model):
        stem, digit, roman, tail = match.groups("")
        number = int(digit) if digit else _ROMAN[roman.upper()]
        for numeral in ("一二三四五六七八九"[number - 1], str(number)):
            for prefix in ("", "第"):
                for space in ("", " "):
                    variants.append(f"{stem}{space}{prefix}{numeral}代{tail}")
    # Translate only the standalone Mini marker. Other words must survive
    # verbatim even for a model with several suffixes or punctuation.
    if mini := _MINI.search(model):
        before, after = model[: mini.start()].strip(), model[mini.end() :].strip()
        if before or after:
            for marker in ("迷你版", "迷你"):
                for space in ("", " "):
                    variants.append(space.join(filter(None, (before, marker, after))))
                    if not before or not after:
                        variants.append(space.join(filter(None, (after, marker, before))))
    if model != title:
        variants.extend([title[: -len(model)] + variant for variant in variants])
    return list(dict.fromkeys(variants))


def _base_labels(assets, *, mention_in=None):
    names: dict[str, set[str]] = defaultdict(set)
    canonical: dict[str, set[str]] = defaultdict(set)

    def bind(index, key, model):
        if mention_in is None or key in mention_in:
            index[key].add(model)

    for asset in assets:
        product = asset.get("product")
        if product:
            folded = _fold(product)
            bind(canonical, folded, product)
            if " " in folded:
                # Documentation titles also appear as full page stems. Never
                # rewrite a SKU or split an arbitrary unrecognized identifier.
                bind(names, folded.replace(" ", "_"), product)
            if not product.isascii():
                bind(names, _spelling(product), product)
                bind(names, " ".join(folded.split()), product)
            for alias in asset.get("aliases") or ():
                if alias:
                    bind(names, _fold(alias), product)
            for sku in _skus(asset):
                if sku:
                    bind(names, _fold(sku), product)
        for related in asset.get("related_products") or ():
            bind(canonical, _fold(related), related)
            if not related.isascii():
                bind(names, _spelling(related), related)
        for source in _shared(asset) or ():
            model = source["product"]
            bind(canonical, _fold(model), model)
            bind(names, _fold(source["sku"]), model)
    return names, canonical


def _labels(assets: list[dict], text: str = "", *, mentions_only=False) -> dict[str, set[str]]:
    """Build a query-local dictionary. Never borrow identity hints across scopes."""
    # Only literal substrings can appear in _word_spans. Other consumers
    # also inspect unmentioned labels to disambiguate SKU or file aliases.
    spoken = has_spoken_label(text)
    all_labels = not mentions_only or spoken or identity.edition_spelling_request(text)
    if isinstance(assets, CatalogView) and not spoken:
        names = {
            label: values for label, values in assets.labels.items() if all_labels or label in text
        }
    else:
        names, canonical = _base_labels(assets, mention_in=None if all_labels else text)
        if spoken:
            for products in canonical.values():
                for product in products:
                    for label in spoken_labels(product):
                        names[_fold(label)].add(product)
        # An alias must never shadow an exact model in the same visible catalog.
        names.update(canonical)
    if text:
        names.update(identity.edition_spellings(names, text))
        inferred = identity.spellings(assets, text, _skus)
        if inferred:
            # A component or field after a declared identifier is not a new
            # product merely because dropping a space makes it look like one.
            # Keep a longer contiguous name and explicit coordinated mentions.
            spans = _word_spans(text, names.keys() | inferred.keys())
            declared = {name for _, _, label in spans for name in names.get(label, ())}
            for i, (start, end, label) in enumerate(spans):
                if label in names:
                    continue
                left = text[spans[i - 1][1] : start].strip() if i else ""
                right = text[end : spans[i + 1][0]].strip() if i + 1 < len(spans) else ""
                if not declared or inferred[label] <= declared or left in _JOINERS or right in _JOINERS:
                    names[label] = inferred[label]
    return names


def _word_spans(text: str, labels) -> list[tuple[int, int, str]]:
    """Longest non-overlapping names, with punctuation inside identifiers preserved."""
    spans = []
    # Typographic dashes, Roman numerals and fullwidth letters are part of
    # an identifier too. An unknown extension must not expose the base name.
    boundaries = identity.normalized(text)
    for label in labels:
        if not label:
            continue
        start = text.find(label)
        while start >= 0:
            end = start + len(label)
            at_end = (
                end == len(text)
                or boundaries[end] not in _ID_CHARS
                or (
                    boundaries[end] == "."
                    and (end + 1 == len(text) or boundaries[end + 1] not in _ID_CHARS)
                )
            )
            if (not start or boundaries[start - 1] not in _ID_CHARS) and at_end:
                spans.append((start, end, label))
            start = text.find(label, end)
    result = []
    for start, end, label in sorted(spans, key=lambda item: (item[0], -item[1])):
        if not result or start >= result[-1][1]:
            result.append((start, end, label))
    return result


_ID_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_.+-/ⅰⅱⅲⅳⅴⅵⅶⅷⅸⅹⅺⅻ")
_LIST_JOINERS = {"和", "与", "及", "以及", "或", "、", "&", "and", "or"}
_JOINERS = _LIST_JOINERS | {"，", ","}
_MODEL_JOINERS = _LIST_JOINERS | {"as well as", ", and", "，and"}
_BRAND = re.compile(r"(?<![a-z0-9_.+/-])m5stack(?![a-z0-9_.+/-])", re.IGNORECASE | re.ASCII)


def _query_text(q: str) -> str:
    if not isinstance(q, str) or len(q) > 2048:
        raise ValueError("q must be a string of at most 2048 characters")
    return " ".join(_fold(q).split())


def _model_spans(text: str, labels) -> list[tuple[int, int, str]]:
    spans = _word_spans(text, labels)
    if not has_spoken_label(text):
        return spans
    # Unknown variants must not fall back to a visible base name or a
    # shorter alias from a different series. Keep other mentions independent.
    return [
        (start, end, label)
        for start, end, label in spans
        if not _BEFORE_MODEL.search(text[:start])
        and not _AFTER_MODEL.match(text[end:])
        and not (
            has_spoken_label(label)
            and (_WRONG_SERIES.search(text[:start]) or _EXTRA_VARIANT.match(text[end:]))
        )
    ]


def _mentions(assets, q):
    text = _query_text(q)
    labels = _labels(_visible(assets), text, mentions_only=True)
    spans = _model_spans(text, labels)
    names = list(dict.fromkeys(name for _, _, hit in spans for name in sorted(labels[hit])))
    return names, text, spans


def names_in_query(assets: list[dict], q: str) -> list[str]:
    """Return canonical products in mention order; conflicting aliases stay plural."""
    return _mentions(assets, q)[0]


def leading_model(assets, q):
    """Separate one unambiguous leading name without erasing any later aliases."""
    text = _query_text(q)
    labels = _labels(assets, text, mentions_only=True)
    spans = _model_spans(text, labels)
    if len(spans) < 2:
        return None
    start, end, label = spans[0]
    if len(labels[label]) != 1 or text[:start].strip() not in {"", "请问", "请查", "帮我查一下"}:
        return None
    raw = " ".join(unicodedata.normalize("NFC", q).split())
    if len(raw) != len(text):
        return None
    return next(iter(labels[label])), raw[end:]


# Bind operators only at the edge of a complete model group. Token roles
# separate polarity from listing verbs and optional politeness/quantifiers.
# In particular, "分别" and "区别" do not contain a negative command.
_MODEL_OPERATOR = re.compile(
    r"(?P<positive>而是|但要|\b(?:not only|but(?: also)?)\b)"
    r"|(?P<only>只要|仅要|只看|只查|仅限|\bonly\b)"
    r"|(?P<except>除了)"
    r"|(?P<exclude>排除掉?|除去|去掉|去除|剔除掉?|忽略|略去|跳过|略过|避开|移除|删掉|删除|除外|而非"
    r"|\b(?:skip|ignore|omit|leave (?:out|off)|drop|remove|exclude|except(?: for)?|without"
    r"|excluding|omitting|skipping|skipped|ignored|omitted|left (?:out|off)|dropped|removed|excluded)\b)"
    r"|(?P<negative>不要|不需要|不必|不用|不是|不|请勿|(?<![分区识辨特差类个])别|\b(?:do not|don['’]t|not)\b)",
    re.ASCII,
)
_MODEL_WORD = re.compile(
    _MODEL_OPERATOR.pattern + r"|(?P<list>看|查询?|返回|提供|显示|列|包括|包含|含|给我?"
    r"|\b(?:return|show|list|include|give|returned|shown|included|listed)\b)"
    r"|(?P<modifier>请|也|都|均|全部|一起|再|一下|出来?|进去|在(?:查询|搜索)?结果[里中]"
    r"|\b(?:please|also|both|all|together|the|me|should|must|shall|be)\b)",
    re.ASCII,
)
_ALSO = re.compile(r"\s*(?:以外|之外)?\s*[,，]?\s*(?:还(?:要|有|需|想|请|查|看)|也要)")
_CLAUSE_END = re.compile(r"[，,；;。.!?！？]")


def _model_operator(gap, *, postfix=False):
    """A prefix ends at the next name. A postfix must fill the remaining clause."""
    if postfix and (boundary := _CLAUSE_END.search(gap)):
        gap = gap[: boundary.start()]
    tokens = []
    end = 0
    for word in _MODEL_WORD.finditer(gap):
        if gap[end : word.start()].strip():
            tokens.clear()
        tokens.append(word)
        end = word.end()
    if not tokens or gap[end:].strip():
        return
    start = tokens[0].start()
    if postfix:
        if gap[:start].strip() not in {"", "的"}:
            return
        start = 0
    # A listing verb has no polarity of its own. "Do not include" and
    # "do not skip" differ in the polarity of the action being negated.
    roles = [m.lastgroup for m in tokens if m.lastgroup not in {"modifier", "list"}]
    if not roles:
        return
    role = roles[-1]
    if role in {"exclude", "except"} and "negative" in roles:
        role = "positive"
    if role in {"exclude", "negative"}:
        role = "deny"
    if postfix and role != "deny":
        return
    return start, end, role


def _positive_targets(assets, q):
    """先按最长完整型号划分作用域，避免被排除的型号参与覆盖度、限额或排序。"""
    text = _query_text(q)
    if not _MODEL_OPERATOR.search(text):
        return assets, q
    labels = _labels(text_records(_visible(assets)), text, mentions_only=True)
    # 先合并由明确并列词连接的目标，前置和后置限定都作用于整组。逗号还可分隔请求。
    spans = _model_spans(text, labels)
    groups = []
    for start, end, label in spans:
        owners = labels[label]
        if groups and text[groups[-1][1] : start].strip().removesuffix(" the") in _MODEL_JOINERS:
            start, _, earlier = groups.pop()
            owners = earlier | owners
        groups.append((start, end, owners))
    denied, selected, included = set(), set(), set()
    previous = 0
    markers = []
    action = None
    for i, (start, end, owners) in enumerate(groups):
        gap = text[previous:start]
        if prefix := _model_operator(gap):
            lo, hi, action = prefix
            if action == "except":
                action = None if _ALSO.match(text, end) else "deny"
            markers.append((previous + lo, previous + hi, ""))
        # 前置的“排除 A，B 的重量”在逗号处换目标，后置的“B 重量，排除 A，C”继续列举。
        elif gap.strip() not in _JOINERS or (
            action == "deny" and not included and gap.strip() in {"，", ","}
        ):
            action = None
        previous = end
        after = text[end : groups[i + 1][0]] if i + 1 < len(groups) else text[end:]
        # Without a clause boundary the next model owns the intervening
        # operator ("Lime excluding Plum"), not the model on its left.
        postfix = None
        if i + 1 == len(groups) or _CLAUSE_END.search(after):
            postfix = _model_operator(after, postfix=True)
        if postfix:
            action = "deny"
            previous = end + postfix[1]
            markers.append((end, previous, ""))
        if action == "deny":
            denied.update(owners)
        else:
            included.update(owners)
            if action == "only":
                selected.update(owners)
        if postfix:
            action = None
    if not denied and not selected:
        return assets, q
    positive = selected or included
    if not positive or positive & denied:
        return [], None
    # “A 和 B，只看 B”需要在先前的并列组内逐个移除未选中的型号。
    removed = []
    for start, end, owners in groups:
        if owners.isdisjoint(positive):
            removed.append((start, end, ""))
        elif owners - positive:
            removed.extend(
                (s, e, "")
                for s, e, label in spans
                if start <= s < end and labels[label].isdisjoint(positive)
            )
    # 仅移除作用于型号的限定词；例如“不要毛重”仍须保留给规格解析。
    raw = " ".join(unicodedata.normalize("NFC", q).split())
    if len(raw) != len(text):
        return [], None
    remaining = _without(raw, sorted(removed + markers))
    return [a for a in assets if text_owner(a) in positive], remaining.strip(" ，,；;")


def bind_text_scope(assets, q, filters):
    """显式版本与调用方约束求交，只在已授权的候选中继续筛选。"""
    bound = bind_editions(assets, q)
    if bound is None:
        return [], q
    assets, q = _positive_targets(assets, bound)
    if q is None:
        return [], None
    raw = " ".join(unicodedata.normalize("NFC", q).split())
    if not (_TYPED_VERSION.search(raw) or _VERSION_CONDITION.search(raw)):
        return assets, q
    targets, text, spans = _mentions(text_records(assets), raw)
    if len(text) != len(raw):
        return [], q
    versions = {}
    removed = []
    for match in _TYPED_VERSION.finditer(text):
        # 完整型号可能包含 HW7 一类的字样，不能拆成额外约束。
        if any(start <= match.start() and match.end() <= end for start, end, _ in spans):
            continue
        key, value = _version_pair(match)
        if any(key in group and not _equal(key, group[key], value) for group in (filters, versions)):
            return [], q
        # 拒绝范围、算式或候选列表，不能把第一个数当作完整等值条件。
        if _VERSION_CONTINUATION.match(text, match.end()):
            return [], q
        versions[key] = value
        removed.append((*match.span(), ""))
    # 逐个核销资料和硬件版次标签。某个条件已绑定不代表其他条件也能解析。
    # 用原始位置核对标签，避免后置的「2.0 资料」抢走前一条未识别的硬件限制。
    if any(
        not any(start <= cue.start() and cue.end() <= end for start, end, _ in spans + removed)
        for cue in _VERSION_CONDITION.finditer(text)
    ):
        return [], q
    if not versions:
        return assets, q
    # 先前能识别的产品不可因筛选版本而消失并把问题转交另一个产品。
    assets = filter_assets(assets, versions, True)
    if targets and not set(targets) <= {text_owner(a) for a in assets}:
        assets = []
    filters.update(versions)
    return assets, _without(raw, removed)


def bind_editions(assets, q):
    """在缩小候选范围和 NFKC 折叠罗马数字前，按可见目录核实完整型号。"""
    raw = " ".join(unicodedata.normalize("NFC", q).split())
    text = raw.casefold()
    if not identity.edition_spelling_request(text):
        return q
    labels = _labels(text_records(_visible(assets)), text, mentions_only=True)
    spans = _model_spans(text, labels)
    if len(text) != len(raw) or identity.edition_marker(_without(text, spans)):
        return None
    for start, end, label in reversed(spans):
        if identity.separated_edition(text[end:]):
            return None
        if identity.edition_spelling_request(label) and len(labels[label]) == 1:
            raw = raw[:start] + next(iter(labels[label])) + raw[end:]
    return raw


def shared_target(assets, q):
    """Preserve specific SKUs and revision constraints across two clauses."""
    names, text, spans = _mentions(assets, q)
    labels = dict.fromkeys(label for _, _, label in spans)
    target = [(" 和 " if len(names) > 1 else " ").join(labels)]
    rest = identity.normalized(_without(text, spans))

    def keep(match):
        target.append(match[0])
        return " "

    rest = _TYPED_VERSION.sub(keep, rest)
    rest = re.sub(r"(?<![a-z0-9_.+-])\d+(?:\.\d+)*\s*版(?!本|次)", keep, rest)
    return names, " ".join(target), _BRAND.sub(" ", rest) if names else rest


def _version_number(value: str) -> tuple[int, ...] | None:
    if re.fullmatch(r"[vV]?[0-9]+(?:\.[0-9]+)*", value) and len(value) <= 128:
        return tuple(int(part) for part in value.lstrip("vV").split("."))
    return None


def _equal(key: str, actual: str, expected: str) -> bool:
    if key in ("version", "hardware_version") and (number := _version_number(expected)):
        return _version_number(actual) == number
    if key in ("asset_id", "author", "doc_date"):
        return actual == expected
    return _fold(actual) == _fold(expected)


def _date(value: str) -> str:
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError("expected YYYY-MM-DD")
    return value


def _validate(filters: dict) -> dict:
    if not isinstance(filters, dict) or filters.keys() - _FIELDS:
        raise ValueError("unsupported file filter")
    checked = dict(filters)
    for key, value in checked.items():
        if key == "doc_date" and isinstance(value, dict):
            if set(value) != {"from", "to"} or _date(value["from"]) > _date(value["to"]):
                raise ValueError("expected an ordered date range")
            continue
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{key} requires a non-empty string")
        if key == "doc_date":
            _date(value)
        if key == "ext":
            value = value.removeprefix(".")
            if not value or "." in value or "/" in value:
                raise ValueError("expected a single extension")
            checked[key] = _fold(value)
    return checked


def _latest(records: list[dict]) -> list[dict]:
    """Do not guess when a series lacks a reliable ordering or has ties."""
    marked = [r for r in records if r.get("is_current") is True]
    if marked:
        return marked
    if len(records) < 2:
        return records
    numbers = [_version_number(_value(r, "version")) for r in records]
    if None in numbers:
        return records
    last = max(numbers)
    return [r for r, v in zip(records, numbers) if v == last]


def _versions(
    records: list[dict], include_history: bool, *, separate_products: bool = False
) -> list[dict]:
    if include_history:
        return records
    chosen = []
    groups = defaultdict(list)
    for row in records:
        if row.get("lifecycle") == "superseded" or row.get("is_current") is False:
            continue
        family = _value(row, "family")
        if not family:  # Without a declared family every logical document stands alone.
            chosen.append(row)
            continue
        group = (
            row.get("collection"),
            row.get("kind"),
            family,
            row.get("subject") or row.get("product"),
            # A newer release cannot resolve a collision between models
            # sharing the same subject and family.
            row.get("product") if separate_products else None,
            # A release for another SKU cannot supersede this shared manual.
            frozenset((_fold(s["product"]), _fold(s["sku"])) for s in _shared(row))
            if _shared(row)
            else None,
            row.get("role"),
            row.get("locale"),
            _version_number(_value(row, "hardware_version")) or row.get("hardware_version"),
            row.get("repo"),
        )
        groups[group].append(row)
    for rows in groups.values():
        chosen.extend(_latest(rows))
    return chosen


def _filter(
    assets: list[dict], filters: dict, *, related: bool = False, intent: _Intent | None = None
) -> list[dict]:
    """Apply all constraints before comparing releases within a family."""
    criteria = dict(filters)
    product = _fold(criteria.pop("product", None))
    sku = _fold(criteria.pop("sku", None))
    names = set()
    by_sku = set()
    other_skus = set()
    if product or sku:
        if isinstance(assets, CatalogView) and "author" not in criteria:
            assets = assets.candidates(product, sku)
        direct = False
        for row in assets:
            canonical = _fold(row.get("product"))
            direct |= canonical == product
            if product and _shared(row):
                direct |= any(_fold(s["product"]) == product for s in _shared(row))
            if canonical and product and not canonical.isascii() and _spelling(canonical) == product:
                names.add(canonical)
            if product and (
                related or row.get("kind") == "datasheet" or row.get("collection") == "docs-center"
            ):
                for model in row.get("related_products") or []:
                    if _spelling(model) == product:
                        names.add(_fold(model))
            if canonical and product and any(_fold(a) == product for a in row.get("aliases") or []):
                names.add(canonical)
            if sku:
                for source in _shared(row) or (row,):
                    owner = _fold(source.get("product"))
                    if not owner:
                        continue
                    for code in _skus(source):
                        if _fold(code) == sku:
                            by_sku.add(owner)
                        elif ":" not in code and "/" not in code:
                            other_skus.add(owner)
        if product:
            names = {product} if direct else names | {product}
    legacy_names = names.intersection(by_sku) if by_sku else names
    when = criteria.pop("doc_date", None)
    path = _fold(criteria.pop("path", None))
    author = criteria.get("author")
    if author:
        ids = {_value(row, "author") for row in assets if row.get("author") == author}
        if not any(_value(row, "author") == author for row in assets):
            if len(ids) > 1:
                raise ValueError("ambiguous author, specify author_id")
            if ids:
                criteria["author"] = next(iter(ids))
    records = []
    for row in assets:
        if path and path not in {_fold(row.get("path")), _fold(row.get("path_in_repo"))}:
            continue
        if sku and row.get("media", {}).get("context") == "comparison":
            # The page identifies the comparison owner, not the pictured model.
            continue
        if (product or sku) and (sources := _shared(row)):
            # Keep identity, explicit filters and query aliases on the same relationship.
            # A SKU known from a different document never grants a new binding here.
            matches = {
                (s["product"], s["sku"])
                for s in sources
                if (not product or _fold(s["product"]) in names)
                and (not sku or _fold(s["sku"]) == sku)
                and (not intent or not intent.products or s["product"] in intent.products)
                and (
                    not intent
                    or not sku
                    or all(s["product"] in group for group in intent.product_groups)
                )
            }
            if not matches:
                continue
            if intent:
                intent.bindings[row["asset_id"]] = matches
        elif product or sku:
            subjects = {_fold(row.get("product"))}
            if related or row.get("kind") == "datasheet" or row.get("collection") == "docs-center":
                subjects.update(_fold(p) for p in row.get("related_products") or [])
            if product and not legacy_names.intersection(subjects):
                continue
            if (
                product
                and sku
                and row.get("sku")
                and row.get("product")
                and _fold(row["product"]) not in legacy_names
            ):
                continue
            # A SKU-less asset can inherit a one-to-one binding only. A
            # shared product page cannot certify a drawing for every variant.
            if (
                sku
                and not any(_fold(s) == sku for s in _skus(row))
                and (
                    row.get("sku")
                    or len(by_sku) != 1
                    or not by_sku.intersection(subjects)
                    or not by_sku.isdisjoint(other_skus)
                )
            ):
                continue
        if when:
            actual = _value(row, "doc_date")
            if isinstance(when, dict):
                if not when["from"] <= actual <= when["to"]:
                    continue
            elif when != actual:
                continue
        if all(_equal(k, _value(row, k), v) for k, v in criteria.items()):
            records.append(row)
    return records


def _pinned(filters: dict) -> bool:
    return bool(
        {"version", "asset_id", "commit"}.intersection(filters)
        or re.match(r"(?:[a-fA-F0-9]{40}|[a-fA-F0-9]{64})/", filters.get("path", ""))
    )


def filter_assets(assets: list[dict], filters: dict, include_history: bool = False) -> list[dict]:
    """Exact filters shared by file discovery and knowledge lookup."""
    if include_history is not True and include_history is not False:
        raise ValueError("include_history must be boolean")
    checked = _validate(filters)
    records = _visible(assets)
    if checked:
        records = _filter(records, checked)
    elif isinstance(records, CatalogView) and not include_history:
        return records.default_releases
    return _versions(records, include_history or _pinned(checked))


# Parsing is deliberately local. A model guess is never used as a product,
# relationship, hardware revision, filename or repository identifier.
@dataclass
class _Intent:
    filters: dict = field(default_factory=dict)
    products: set[str] = field(default_factory=set)
    product_groups: list[set[str]] = field(default_factory=list)
    joint_targets: list[set[str]] = field(default_factory=list)
    joint_roles: bool = False
    bindings: dict[str, set[tuple[str, str]]] = field(default_factory=dict)
    sku_conflict: bool = False
    versions: list[str] = field(default_factory=list)
    terms: list[str] = field(default_factory=list)
    purpose: str = ""
    source: bool = False
    archived_pdf: bool = False
    model_3d: bool = False
    expansion_template: bool = False
    many: bool = False
    inconsistent: bool = False

    def add(self, key: str, value: str) -> None:
        if not _equal(key, self.filters.setdefault(key, value), value):
            self.inconsistent = True


def _without(text: str, spans: list[tuple[int, int, str]]) -> str:
    pieces = []
    cursor = 0
    for start, end, _ in spans:
        pieces.append(text[cursor:start])
        cursor = end
    return " ".join([*pieces, text[cursor:]])


_MODEL_3D = re.compile(
    r"(?:三维|(?a:\b3[ -]?d\b))\s*(?:结构|机械)?\s*(?:模型|文件|(?a:\b(?:models?|files?)\b))"
)
_SHAPE_EXT = {"stl", "step", "stp", "iges", "igs", "obj", "x_t", "sldprt", "sldasm", "fcstd"}
_FOOTPRINT = r"封装库?|(?a:\bfootprints?(?:\s+library)?\b)"
_TEMPLATE = re.compile(r"模板|(?a:\btemplates?\b)")
_EXPANSION = re.compile(r"扩展\s*(?:模块|板|卡)|(?a:\bexpansion(?:[ -]+(?:board|module|card))?\b)")
_BOARD = r"主板|主机|(?a:\b(?:main ?board|motherboard)\b)"
_BASE = r"底座|(?a:\bbase\b)"
_SCHEMATIC = r"原理图|电路图|(?a:\bschematics?\b)"
_DRAWING_SUFFIX = rf"(?:\s*的?\s*(?:{_SCHEMATIC}))?"
_AND = r"\s*(?:和|与|及|、|&|(?a:\band\b))\s*(?:the\s+)?"
_JOINT_ROLES = re.compile(
    rf"(?:(?:{_BOARD}){_DRAWING_SUFFIX}|{_SCHEMATIC}){_AND}(?:{_BASE})|"
    rf"(?:{_BASE}){_DRAWING_SUFFIX}{_AND}(?:{_BOARD})"
)

# Put specific intents before more general forms ("firmware source" vs firmware).
_KIND_WORDS = (
    ("document", r"(?:原理图|电路图)(?:说明|描述)|(?a:\bschematic (?:description|notes)\b)"),
    (
        "design_source",
        (
            rf"硬件(?:设计|工程|源文件)|电路设计|(?:原理图|电路图)(?:源文件|工程)|结构|机械|{_FOOTPRINT}|设计源文件|"
            r"(?a:\b(?:pcb|hardware (?:design|source|project)|mechanical|cad)\b)"
        ),
    ),
    (
        "source_code",
        r"源码|源代码|代码|示例工程|(?a:\b(?:source code|code|firmware source|examples?)\b)",
    ),
    ("schematic_pdf", _SCHEMATIC),
    ("datasheet", r"手册|规格书|(?a:\b(?:data[ -]?sheets?|manuals?)\b)"),
    ("firmware", r"固件|(?a:\bfirmware\b)"),
    ("document", r"说明书|说明文档|产品页|文档|(?a:\b(?:documents?|guides?)\b)"),
)

_PURPOSE_WORDS = (
    ("description", _KIND_WORDS[0][1]),
    ("base", _BASE),
    ("footprint", _FOOTPRINT),
    ("template", _TEMPLATE.pattern),
    ("adapter", r"转接板|适配板|(?a:\badapter\b)"),
    ("mechanical", r"结构|机械|(?a:\b(?:mechanical|cad)\b)"),
    ("pcb", r"(?a:\bpcb\b)"),
    ("schematic_source", r"(?:原理图|电路图)(?:源文件|工程)"),
    ("electronics", r"硬件(?:设计|工程|源文件)|电路设计|(?a:\bhardware (?:design|source|project)\b)"),
    ("mainboard", _BOARD),
    ("module", r"模块|(?a:\bmodule\b)"),
    ("example", r"示例|(?a:\bexamples?\b)"),
)

_LIST_WORDS = r"全部|所有|都给|列出|列表|列一下|\ball\b|\blist\b"
_LOCATION = re.compile(
    r"^where\s+(?:is|are|can\s+I\s+(?:find|get|download))\s+|"
    r"(?:在哪[里儿]?(?:下载)?|在哪个(?:目录|文件夹)|哪里下载|的?下载(?:地址|链接))\s*[?？]?$",
    re.IGNORECASE | re.ASCII,
)


_DRAWING_NOTE = re.compile(
    r"((?:原理图|电路图)\s*(?:pdf)?)\s*[，,；;]\s*(?:并|请)?(?:注明|标明|附上)"
    r"(?:图纸|原理图)(?:版本|版次)[。！!？?]*$",
    re.IGNORECASE,
)


def file_location_target(q: str) -> str:
    """Drop only a request for the file's location, never its model or revision."""
    # The response already includes the edition. An explicit version value
    # or condition must remain part of the selection.
    return _LOCATION.sub("", _DRAWING_NOTE.sub(r"\1", q)).strip() or q


_DESIGN_FILE = re.compile(
    r"\b(?:stl|stp|iges|igs|cad|(?:step|mechanical|3[ -]?d)\s+(?:files?|models?|format)|"
    r"pcb\s+templates?)\b|\bpcb\s*模板|结构文件|机械模型|封装库|"
    r"\b(?:step|stl|stp|3[ -]?d)\s*(?:文件|模型)|(?:原理图|电路图)(?:\s*pdf)?",
    re.IGNORECASE | re.ASCII,
)
_DESIGN_TARGET = re.compile(r"(?:" + _DESIGN_FILE.pattern + r")\Z", _DESIGN_FILE.flags)
_DELIVERY = re.compile(
    r"^\s*(?:please\s+)?(?:"
    r"(?:(?:(?:could|can|would|may)\s+(?:i|you)|is\s+it\s+possible\s+to|where\s+can\s+i)"
    r"\s+(?:please\s+)?)?(?:help\s+me\s+)?"
    r"(?:provide|share|send|show|give|get|fetch|obtain|find|download|have|see|retrieve|locate|access)|"
    r"i(?:['’]d|\s+would)\s+like(?:\s+to)?|i(?:['’]m|\s+am)\s+looking\s+for|"
    r"i\s+(?:need|want)|do\s+you\s+have|(?:is|are)(?:\s+there|(?=\s+.+\bavailable\b)))"
    r"(?=\s|$)",
    re.IGNORECASE | re.ASCII,
)
_ZH_DELIVERY = re.compile(
    r"^\s*(?:请问|麻烦|请)?\s*(?:我(?:想(?:要|找|看看?|下载)|需要|要)|"
    r"(?:能否|能不能|可否|可以)?(?:提供|发给我|给我|发我|帮我(?:找|下载)))"
)


def design_delivery(q: str) -> bool:
    """A delivery verb and file type together distinguish a model from a guide."""
    if _ZH_DELIVERY.match(q):
        # A request for the dimensions of a template, for example, ends
        # with the field. Only a concrete file target may displace it.
        target = file_location_target(q).rstrip(" ?？。！!")
        if not _DESIGN_TARGET.search(target):
            return False
    elif not ((_DELIVERY.match(q) or _LOCATION.match(q)) and _DESIGN_FILE.search(q)):
        return False
    return not re.search(
        r"如何|怎么|为什么|步骤|教程|转换|生成|打开|支持|兼容|"
        r"\b(?:how|tutorials?|guides?|instructions?|examples?|convert|generate|"
        r"export|read|open|support\w*|compatible|install\w*)\b",
        q,
        re.IGNORECASE | re.ASCII,
    )


def delivery_target(text: str) -> str:
    """Strip a delivery request before 'Can you ...' can match a CAN bus."""
    if prefix := _DELIVERY.match(text):
        return re.sub(
            r"^\s*(?:any|(?:a|the)\s+copy\s+of)\b",
            " ",
            text[prefix.end() :],
            flags=re.IGNORECASE | re.ASCII,
        )
    return _ZH_DELIVERY.sub(" ", text, count=1)


def shape_request(q: str) -> bool:
    """A concrete 3D asset, distinct from an AI model or a service name."""
    text = _fold(q)
    return bool(
        _MODEL_3D.search(text)
        or re.search(
            r"结构文件|机械模型|\b(?:stl|stp|iges|igs|(?:step|mechanical)\s+(?:files?|models?))\b|"
            r"\bstep\s*(?:模型|文件)",
            text,
            re.ASCII,
        )
    )


def available_shape(assets, q, filters, include_history):
    """Keep the ordinary owner, format and version checks on visible files."""
    names = names_in_query(assets, delivery_target(q) if design_delivery(q) else q)
    if len(names) != 1:
        return False
    result = select_files(assets, {"q": q, "filters": filters, "include_history": include_history})
    return any(
        row.get("availability") == "available"
        and row.get("product") == names[0]
        and row.get("kind") == "design_source"
        and _fold(_value(row, "ext")) in _SHAPE_EXT
        for row in result["results"]
    )


def _design_terms(text: str) -> str:
    # Product and literal file recognition has already run, so an apostrophe
    # left behind by a possessive is distinct from a standalone model suffix.
    return re.sub(
        r"(?<![\w.+-])['’]s\b|\b(?:a|the)\s+copy\s+of\b|\b(?:in|as)\s+format\b|"
        r"\bavailable(?:\s+for\s+download)?\s*(?=(?:for\s+)?[?.!]*$)",
        " ",
        re.sub(r"(结构|机械)(?:件|模型)", r"\1", text),
        flags=re.ASCII,
    )


_PART_WORDS = {
    "底壳": "bottom shell",
    "面壳": "face shell",
    "前壳": "front shell",
    "外壳": "shell",
    "中框": "middle frame",
    "侧键": "side button",
    "侧按键": "side button",
    "按键": "button",
    "按钮": "button",
    "舵机": "servo",
    "夹爪": "claw",
    "左臂": "left arm",
    "右臂": "right arm",
    "支架": "bracket",
}
_PART_NAME = re.compile("|".join(_PART_WORDS))


def _part_name(row, term):
    """Translate complete part qualifiers only within an identified product."""
    words = _PART_NAME.findall(term)
    if not words or "".join(words) != term:
        return False
    # Neither a folder nor a caption identifies a piece of an assembly.
    stem = _value(row, "filename").rsplit(".", 1)[0]
    label = " " + " ".join(re.findall("[a-z0-9]+", _fold(stem))) + " "
    return all(" " + _PART_WORDS[word] + " " in label for word in words)


_FILLERS = re.compile(
    r"帮我|给我|找一找|发一下|查一下|找一下|搜一下|看一下|一下|请|把|给|需要|"
    r"有没有|帮忙|我要|想要|下载|领取|取回|拿到|查找|查询|搜索|发我|发来|"
    r"看下|看看|获取|找|查|搜|拿|发|的|和|或|与|及|都|一份|一个|一张|那份|这个|这款|"
    r"当前|最新|版本|版次|资料|所有|全部|列出|列表|列一下|硬件|源文件|源工程|工程|项目|"
    r"芯片|数据|设计|软件|仓库|提交|后缀|扩展名|产品|型号|原件|文件|图|"
    r"(?a:\b(?:a|an|and|all|are|board|can|current|data|download|example[s]?|extension|"
    r"files?|find|for|from|get|give|i|in|latest|list|me|of|or|originals?|please|"
    r"project|repo(?:sitory)?|search|send|show|sources?|the|to|version|want|with|you|"
    r"software|firmware|hardware|design|commit|sku|chip|model|product)\b)"
)
_FILE_WORD = re.compile(
    r"(?<![a-z0-9_./+-])(?:[a-z0-9_@+.-]+/)*(?:[a-z0-9_@+-][a-z0-9_@+.-]*\.[a-z][a-z0-9_]{0,15}"
    r"|license|makefile|readme)"
    r"(?![a-z0-9_./+-])"
)
_COMMIT = re.compile(r"(?<![a-z0-9])(?:[a-f0-9]{40}|[a-f0-9]{64})(?![a-z0-9])")
_COMMIT_CUE = re.compile(r"(?:\bcommit|\bsha|提交)\s*[:：=]?\s*([a-f0-9]{4,64})(?![a-z0-9])", re.ASCII)
_VERSION = r"v?\d+(?:\.\d+)*"
_VERSION_KIND = r"硬件|资料|文档|图纸|\b(?:hardware|hw|document|release)"
_VERSION_TITLE = r"修订版?|版[次本]|version|ver\.?|rev(?:ision|\.)?"
_VERSION_ASSIGN = (
    r"\s*(?:号|number|no\.?)?\s*"
    rf"(?:{EQUALITY})?\s*[:：=＝?？]?\s*"
)
# “版本不确定”是在描述不完整型号。无类别的通用版本词只有在引出数值或
# 赋值时才构成条件。明确的资料和硬件版次即使没写完也不能丢弃。
_VERSION_CONDITION = re.compile(
    rf"(?:{_VERSION_KIND})\s*(?:{_VERSION_TITLE}|版)(?![a-z_])"
    rf"|(?<![\w\u3400-\u9fff])(?:{_VERSION_TITLE})(?![a-z_])"
    rf"(?=\s*(?:号|number|no\.?)?\s*(?:{EQUALITY}|要求|[:：=＝]|[^,，;；。!?！？\d]*\d))",
    re.IGNORECASE | re.ASCII,
)
_VERSION_CONTINUATION = re.compile(
    r"\s*(?:[+*/~～×÷^%–—-]|以[上下]|或更|or\s+(?:higher|lower|later|earlier|newer|older)\b"
    r"|(?:或|到|至|和|and\b|or\b|to\b|[,、])\s*v?\d)",
    re.ASCII,
)
_TYPED_VERSION = re.compile(
    rf"(?:(?P<kind>{_VERSION_KIND})\s*(?:{_VERSION_TITLE}|版)?"
    rf"|(?<![\w\u3400-\u9fff])(?P<title>{_VERSION_TITLE}))"
    rf"{_VERSION_ASSIGN}(?P<number>{_VERSION})(?![\w+-]|\.\w)"
    rf"|(?<![a-z0-9_])(?P<before>{_VERSION})\s*(?P<after>{_VERSION_KIND})",
    re.IGNORECASE | re.ASCII,
)


def _version_pair(match):
    # 显式类别优先。例如 document rev. 是资料版次，单独的 rev. 指硬件修订。
    label = (match["kind"] or match["after"] or match["title"]).casefold()
    hardware = label in {"硬件", "hardware", "hw"} or label.startswith(("rev", "修订"))
    return ("hardware_version" if hardware else "version"), match["number"] or match["before"]


def _sheet_labels(assets, text, subjects, labels):
    """A separately named part can qualify a spelling on its own datasheet."""
    parts = {name for word, name in subjects.items() if re.fullmatch(r"[a-z]+[0-9][a-z0-9-]*", word)}
    if not parts:
        return
    rows = (
        (assets[i] for part in parts for i in assets.subject_rows.get(part, ()))
        if isinstance(assets, CatalogView)
        else (row for row in assets if row.get("subject") in parts)
    )
    extra = defaultdict(set)
    for row in rows:
        if row.get("kind") != "datasheet" or row.get("source") != "product-media":
            continue
        for product in (row.get("product"), *(row.get("related_products") or ())):
            if not product:
                continue
            model = _spelling(product)
            spaced = model.replace("-", " ")
            if spaced in text:
                extra[spaced].add(product)
            # A generation printed as a Roman numeral is often used as a
            # short form before “on this board”. Keep the numeral, the cited
            # chip and the full original owner. Never shorten a SKU.
            short = re.fullmatch(r"unit ([a-z]+-[ivx]+)", model)
            if not short or short[1] in labels:
                continue
            for hit in re.finditer(
                re.escape(short[1]) + r"\s*上(?:的)?(?=\s*" + re.escape(_fold(row["subject"])) + r")",
                text,
            ):
                if not _WRONG_SERIES.search(text[: hit.start()]):
                    extra[hit[0]].add(product)
    for alias, products in extra.items():
        labels.setdefault(alias, products)


def _identify(assets: list[dict], text: str, intent: _Intent) -> str:
    """Resolve identifiers from the visible catalog before parsing ordinary words."""
    labels = _labels(assets, text)
    sku_products = set()
    if isinstance(assets, CatalogView):
        skus = assets.skus.copy()
        repos = assets.repos
        topics = assets.subjects
    else:
        skus, repos, topics = {}, {}, []
        for row in assets:
            for sku in _requested_codes(row):
                skus[_fold(sku)] = sku
            if row.get("repo"):
                repos[_fold(row["repo"])] = row["repo"]
            if subject := row.get("subject"):
                topics.append((_fold(subject), subject, row.get("kind") == "firmware"))
    # "Module" may be a topic in an unrelated collection. Keep full model,
    # SKU and repository recognition on the original phrase.
    topic_text = _EXPANSION.sub(" ", text) if _TEMPLATE.search(text) else text
    # A descriptive firmware title must not obscure the model and runtime.
    subjects = {
        s: name
        for s, name, firmware in topics
        if s and s in topic_text and (not firmware or not _word_spans(s, labels))
    }
    if subjects and re.search(_SCHEMATIC, text):
        # An API chapter named IMU or CAN does not identify the subject of
        # a separate circuit drawing. Only resolve whole drawing subjects.
        if isinstance(assets, CatalogView):
            drawn = {
                name
                for name in subjects.values()
                if any(assets[i].get("kind") == "schematic_pdf" for i in assets.subject_rows[name])
            }
        else:
            drawn = {r.get("subject") for r in assets if r.get("kind") == "schematic_pdf"}
        subjects = {term: name for term, name in subjects.items() if name in drawn}
    _sheet_labels(assets, text, subjects, labels)
    for label in labels:
        if (
            not label.isascii()
            and (code := identity.normalized(label)) in skus
            and labels[label] == labels.get(code)
        ):
            skus.setdefault(label, skus[code])
    spans = _model_spans(text, labels.keys() | subjects.keys() | repos.keys() | skus.keys())
    previous = None
    for start, end, label in spans:
        if label in labels:
            # A single alias can name several products. Coordinated targets
            # ("Board A and Board B") also form one set of alternatives.
            if previous and (joiner := text[previous[0] : start].strip()) in _JOINERS:
                if joiner in {"和", "与", "及", "and", "&", "、"}:
                    intent.joint_targets.extend((labels[previous[1]], labels[label]))
                intent.product_groups[-1].update(labels[label])
            else:
                intent.product_groups.append(set(labels[label]))
            previous = (end, label)
            if label in skus:
                sku_products.update(labels[label])
            else:
                intent.products.update(labels[label])
        elif label in repos:
            intent.add("repo", repos[label])
        elif label in subjects:
            intent.add("subject", subjects[label])
        if label in skus:
            intent.add("sku", skus[label])
    if sku_products:
        if intent.products:
            if not intent.products.intersection(sku_products):
                # The second name may be a firmware family rather than
                # another device. Require explicit evidence on that asset.
                intent.sku_conflict = True
                intent.products = sku_products
            else:
                intent.products.intersection_update(sku_products)
        else:
            intent.products = sku_products
    if len(intent.products) == 1:
        intent.add("product", next(iter(intent.products)))
    remaining = _without(text, spans)
    if has_spoken_label(remaining) or identity.edition_marker(remaining):
        intent.inconsistent = True
    return remaining


_PDF_DELIVERY = re.compile(
    r"(?:(?:请\s*)?(?:帮我\s*)?(?:下载|给我|取回|发我)\s*|(?:please\s+)?download\s+)"
    r"([^/\\\r\n]+\.pdf)(?:\s*的?\s*(?:原件|原文件|原始文件))?[!！。]?"
)


def pdf_delivery(q):
    """A possible basename only. Callers must check the authorized filename index."""
    if ".pdf" in q.casefold() and (match := _PDF_DELIVERY.fullmatch(_fold(q.strip()))):
        return match[1]


def named_pdf(assets, q):
    """Protect a complete visible basename before parsing models and versions."""
    text = _fold(q)
    # A repeated extension belongs to one basename, unlike two named documents.
    suffix = re.search(r"(?:\.pdf)+", text)
    if not suffix or ".pdf" in text[suffix.end() :]:
        return None
    end = suffix.end()
    if end < len(text) and text[end] in _ID_CHARS:
        return None
    names = (
        assets.files
        if isinstance(assets, CatalogView)
        else {_fold(_value(row, "filename")) for row in assets}
    )
    # Longest name first. Probe the caller's scoped dictionary, never a
    # global list of suffixes. A path must pass the ordinary path matcher.
    for start in range(end - 4):
        if start and text[start - 1] in _ID_CHARS:
            continue
        name = text[start:end]
        if name in names:
            return start, end, name
    return None


def _interpret(assets: list[dict], q: str) -> _Intent:
    text = _query_text(q)
    intent = _Intent()
    if not text:
        return intent

    def file_hint(name: str) -> None:
        intent.add("path" if "/" in name else "filename", name)
        if "/" in name and _COMMIT.fullmatch(_fold(name.split("/", 1)[0])):
            intent.add("commit", name.split("/", 1)[0])

    # Keep internal spaces exactly as published, even in a delivery request.
    if (pdf := pdf_delivery(q)) and (
        pdf in assets.files
        if isinstance(assets, CatalogView)
        else any(pdf == _fold(_value(row, "filename")) for row in assets)
    ):
        file_hint(pdf)
        return intent
    # Recognize literal paths, including names with spaces, before splitting words.
    if isinstance(assets, CatalogView):
        name = (assets.paths if "/" in text else assets.files).get(text)
        if name:
            file_hint(name)
            return intent
    for row in () if isinstance(assets, CatalogView) else assets:
        key = "path" if "/" in text else "filename"
        if text == _fold(_value(row, key)):
            file_hint(_value(row, key))
            return intent
        if text == _fold(row.get("path_in_repo")) and "/" in text:
            file_hint(row["path_in_repo"])
            return intent

    def file_word(match: re.Match) -> str:
        file_hint(match[0])
        return " "

    def commit_word(match: re.Match) -> str:
        intent.add("commit", match[1] if match.lastindex else match[0])
        return " "

    def version_word(match: re.Match) -> str:
        intent.add(*_version_pair(match))
        return " "

    if pdf := named_pdf(assets, text):
        start, end, name = pdf
        file_hint(name)
        # Keep every qualifier outside the basename except delivery wording.
        before = re.sub(r"(?:资料|文档|附件)[里中]的?\s*$", " ", text[:start])
        after = re.sub(r"^\s*的?原始文件", " ", text[end:])
        text = before + " " + after
    # A dotted product name can look like an extension. Resolve the full
    # label first. Literal paths and exact basenames have already won above.
    if design_delivery(text):
        text = delivery_target(text)
    if re.search(_FOOTPRINT, text):
        # Board construction can specify a package even when it precedes
        # the product. Retain the process so SMD cannot choose a DIP part.
        text = re.sub(
            r"^(?:我)?(?:准备|想|要)?(?:做|画|设计)\s*(贴片|直插)板\s*[,，]\s*(?:想要|要|求)?",
            r"\1 ",
            text,
        )
        text = re.sub(r"那个\s*(?=kicad|封装)", " ", text)
        text = re.sub(r"[,，]\s*(?:能|可以|能否)下载(?:吗)?[?？。]*$", " ", text)
    text = _identify(assets, file_location_target(text), intent)
    if intent.products:
        text = _BRAND.sub(" ", text)
        # The complete visible model was consumed above. A possessive is
        # grammar, while an independent model suffix S remains mandatory.
        text = re.sub(r"(?<![\w.+-])['’]s\b", " ", text, flags=re.ASCII)
    text = _FILE_WORD.sub(file_word, text)
    if intent.filters.get("filename", "").endswith(".pdf") and re.search("旧版|历史版", text):
        # A dated page citation is required, even when a different product
        # still links to identical bytes with the same basename.
        intent.archived_pdf = True
        text = re.sub("旧版|历史版", " ", text)
    text = _COMMIT.sub(commit_word, _COMMIT_CUE.sub(commit_word, text))
    text = _TYPED_VERSION.sub(version_word, text)
    text = re.sub(
        r"(?<![a-z0-9_])v\d+(?:\.\d+)*(?![a-z0-9_.])",
        lambda m: intent.versions.append(m[0]) or " ",
        text,
    )
    intent.many = bool(re.search(_LIST_WORDS, text, re.ASCII))
    if _MODEL_3D.search(text):
        intent.model_3d = True
        intent.add("kind", "design_source")
        text = _MODEL_3D.sub(" ", text)
    for kind, pattern in _KIND_WORDS:
        if re.search(pattern, text):
            intent.add("kind", kind)
            break
    for purpose, pattern in _PURPOSE_WORDS:
        if re.search(pattern, text):
            intent.purpose = purpose
            break
    if intent.purpose == "base" and intent.filters.get("kind") == "schematic_pdf":
        intent.joint_roles = bool(_JOINT_ROLES.search(text))
    if intent.purpose in {"footprint", "template", "adapter"} and re.search(_BOARD, text):
        # A template for an expansion board is not the host's own PCB.
        intent.inconsistent = True
    if intent.purpose == "template" and _EXPANSION.search(text):
        intent.expansion_template = True
        text = _EXPANSION.sub(" ", text)
    if intent.purpose == "footprint" and re.search(r"(?a:\bkicad\b)", text):
        intent.add("ext", "kicad_mod")
        text = re.sub(r"(?a:\bkicad\b)", " ", text)
    if "kind" not in intent.filters and re.search(r"源文件|源工程|(?a:\bsources?\b)", text):
        intent.source = True
    ext_word = r"(?<![a-z0-9_])\.([a-z][a-z0-9_]*)|(?a:\b(pdf|stl|step|stp|obj|iges|igs|dxf|pcbdoc|kicad_mod)\b)"
    for ext in re.findall(ext_word, text):
        intent.add("ext", ext[0] or ext[1])
    text = re.sub(ext_word, " ", text)
    if intent.filters.get("ext") in _SHAPE_EXT:
        text = text.replace("模型", " ")
    if intent.model_3d or intent.purpose == "mechanical" or intent.filters.get("ext") in _SHAPE_EXT:
        text = _design_terms(text)
    for _, pattern in (*_KIND_WORDS, *_PURPOSE_WORDS):
        text = re.sub(pattern, " ", text)
    # Unknown fullwidth identifiers are constraints too. Normalize only after
    # testing literal filenames and paths and resolving whole visible labels.
    rest = _FILLERS.sub(" ", identity.normalized(text)).strip(".?!")
    intent.terms = re.findall(r"[a-z0-9_+.-]+|[\u3400-\u9fff]+", rest)
    return intent


def resolve_query(assets: list[dict], q: str) -> dict:
    """Single-valued hints for an authorized evidence lookup, not a selection."""
    intent = _interpret(_visible(assets), q)
    return {} if intent.inconsistent or intent.sku_conflict else intent.filters


def single_page_code(q: str, sku: str) -> bool:
    """After removing the requested media role, accept only a sole, whole SKU."""
    info = _interpret([{"sku": sku}], q)
    return (
        not (
            info.inconsistent
            or info.terms
            or info.versions
            or info.source
            or info.purpose
            or info.archived_pdf
        )
        and info.filters.keys() <= {"sku", "ext"}
        and info.filters.get("sku") == sku
        and len(_word_spans(_query_text(q), [_fold(sku)])) == 1
    )


_AUXILIARY = {"accessory", "base", "adapter", "template", "footprint", "expansion", "block_diagram"}
_CAD_EXT = {"dxf", "dwg"} | _SHAPE_EXT
_PCB_EXT = {"pcb", "brd", "kicad_pcb", "kicad_pro", "pcbdoc", "prjpcb"}
_SCH_EXT = {"kicad_sch", "sch", "schdoc"}


def _purpose_match(row: dict, purpose: str, product: str, related: bool) -> bool:
    role = _fold(row.get("role"))
    ext = _fold(_value(row, "ext"))
    if purpose == "description":
        return row.get("collection") == "schematic-desc" or role in {"schematic_desc", "schematic-desc"}
    if purpose == "mechanical":
        return role in {"mechanical", "structure", "cad"} or ext in _CAD_EXT
    if purpose in {"template", "footprint"}:
        return role == purpose
    if purpose == "adapter":
        return role in {"template", "adapter"}
    if purpose == "base":
        return role in {"base", "dock"}
    if purpose == "example":
        return role == "example" or "examples" in _fold(row.get("path")).split("/")
    if (
        role in _AUXILIARY
        and product
        and not related
        and (role in {"adapter", "template", "footprint"} or _fold(row.get("subject")) != product)
    ):
        return False
    if purpose == "mainboard":
        return role in {"mainboard", "main", "board", "pcb", "host", "motherboard"} or not role
    if purpose == "pcb":
        return role not in _AUXILIARY and (role == "pcb" or ext in _PCB_EXT)
    if purpose == "schematic_source":
        return role not in _AUXILIARY and ext in _SCH_EXT
    if purpose == "electronics":
        return (
            role not in _AUXILIARY
            and ext not in _CAD_EXT
            and (
                ext in _PCB_EXT
                or ext in _SCH_EXT
                or role in {"pcb", "mainboard", "schematic", "circuit"}
            )
        )
    if purpose == "module":
        return not role or role == "module"
    return True


def _matches(row: dict, intent: _Intent, filters: dict, related: bool) -> bool:
    if intent.archived_pdf and not row.get("media", {}).get("legacy"):
        return False
    if intent.model_3d and _fold(_value(row, "ext")) not in _SHAPE_EXT:
        return False
    if intent.expansion_template and not any(
        _EXPANSION.search(_fold(row.get(key))) for key in ("subject", "title")
    ):
        return False
    if intent.source and row.get("kind") not in {"design_source", "source_code"}:
        return False
    # A repository includes supporting files. License documents and guides
    # are discoverable by filename or listing but do not constitute source.
    if (
        (intent.source or intent.filters.get("kind") == "source_code")
        and row.get("role") in {"license", "guide", "readme"}
        and not {"filename", "path", "path_in_repo", "role", "asset_id"}.intersection(filters)
    ):
        return False
    if row.get("kind") == "firmware" and len(intent.product_groups) > 1:
        # An OS or runtime can also be registered as a documentation product.
        # Its presence in another collection must never turn "device runtime"
        # into "device OR runtime". Require each independent name on this
        # image, without inferring compatibility from a path or filename.
        products = {row.get("product")}
        if not intent.sku_conflict:
            products.update(row.get("related_products") or [])
        subject = _fold(row.get("subject"))
        if all(group.isdisjoint(products) for group in intent.product_groups):
            return False
        for group in intent.product_groups:
            if group.isdisjoint(products) and not _word_spans(subject, map(_fold, group)):
                return False
    elif intent.sku_conflict:
        return False
    elif len(intent.products) > 1 or (
        row.get("kind") == "design_source" and len(intent.product_groups) > 1
    ):
        products = {row.get("product")}
        if related or row.get("kind") == "datasheet":
            products.update(row.get("related_products") or [])
        if row.get("kind") == "schematic_pdf" and len(intent.product_groups) > 1:
            # Independent names (host + named accessory) require one drawing
            # whose own published caption ties both together. Coordinated
            # alternatives have already been coalesced into a single group.
            products.update(p["product"] for p in row.get("drawing_sources") or ())
            caption = _spelling(row.get("media", {}).get("label") or "")
            if any(
                group.isdisjoint(products) and not _word_spans(caption, map(_spelling, group))
                for group in intent.product_groups
            ):
                return False
        # Independently named devices require evidence of the relationship.
        # Explicit alternatives are already grouped by _identify.
        if row.get("kind") == "design_source" and any(
            group.isdisjoint(products) for group in intent.product_groups
        ):
            return False
        if intent.products and not intent.products.intersection(products):
            return False
    # An explicit design format can identify a template or footprint. Do
    # not broaden product identity, or override "PCB" or "mainboard".
    named_design = (
        row.get("role") in {"template", "footprint"}
        and not intent.purpose
        and not intent.source
        and (
            _fold(filters.get("ext")) in {"pcbdoc", "kicad_mod"}
            or bool({"filename", "path", "asset_id"}.intersection(filters))
        )
    )
    # For a separately drawn circuit the part name must be printed in the
    # same drawing label and absent from the owner's own name. A word in
    # a filename is insufficient. Keep the product filter exact.
    named_circuit = (
        row.get("kind") == "schematic_pdf"
        and row.get("role") == "accessory"
        and not intent.purpose
        and filters.get("product")
        and len(intent.terms) == 1
        and intent.terms[0] in {"imu", "led"}
        and not _word_spans(_fold(filters["product"]), intent.terms)
        and bool(_word_spans(_fold(row.get("media", {}).get("label")), intent.terms))
    )
    if not _purpose_match(
        row, intent.purpose, _fold(filters.get("product")), related or named_design or named_circuit
    ):
        return False
    for version in intent.versions:
        if not any(_equal(k, _value(row, k), version) for k in ("version", "hardware_version")):
            return False
    if intent.terms:
        grouped = row.get("media", {}).get("grouped")
        attachment = filters.get("role") in {"dimension", "pinout", "gallery", "manual"} or (
            filters.get("kind") == "schematic_pdf" and row.get("source") == "product-media"
        )
        # A missing primary device may still be a word in its accessory's
        # name. Do not establish ownership from that word or a file path.
        if (
            attachment
            and row.get("media")
            and not intent.products
            and not filters.keys() & {"product", "sku", "subject", "path", "filename", "asset_id"}
        ):
            return False
        # A restricted view may contain only a newer accessory or board.
        # An older name or SKU must not match part of its mechanical path.
        structural = row.get("kind") == "design_source" and row.get("role") == "mechanical"
        targeted = intent.purpose == "template" or attachment or structural
        if targeted:
            # A caption can repeat a shorter model name or contain words
            # like "product". Neither establishes a missing edition.
            owner = _fold(row.get("product"))
            loose = " ".join(intent.terms)
            if not intent.products and loose != owner and loose in owner:
                return False
            if any(t == "s" or _EXTRA_VARIANT.fullmatch(" " + t) for t in intent.terms):
                return False
        if grouped:
            # A code absent from the visible SKU dictionary remains a loose
            # term. Do not recover it from the generated joint-page path,
            # or from a caption that mentions several different variants.
            codes = {_fold(code) for code in _skus({"sku": row.get("sku")}) if "/" not in code}
            if not codes.isdisjoint(intent.terms):
                return False
        haystack = " ".join(_fold(row.get(k)) for k in ("path", "filename", "subject", "title", "role"))
        for term in intent.terms:
            if (
                structural
                and (intent.products or filters.get("product") or filters.get("sku"))
                and not term.isascii()
                and _part_name(row, term)
            ):
                continue
            if term not in haystack:
                return False
            # With a recognized intent, an unknown model is not a filename prefix.
            if (
                ("kind" in filters or "role" in filters or grouped or targeted)
                and term.isascii()
                and not _word_spans(haystack, [term])
            ):
                return False
    return True


def _clarify(rows: list[dict]) -> str:
    if {r.get("kind") for r in rows} == {"source_code", "design_source"}:
        return "需要设计文件，还是程序源码？"
    if len({r.get("product") for r in rows}) == 1 and all(
        r.get("kind") == "design_source" for r in rows
    ):
        names = {
            "mechanical": "结构设计",
            "pcb": "主板 PCB",
            "template": "扩展模板",
            "footprint": "封装",
        }
        roles = {r.get("role") for r in rows}
        if len(roles) > 1 and roles <= names.keys():
            choices = [label for role, label in names.items() if role in roles]
            return "需要" + "、".join(choices[:-1]) + "，还是" + choices[-1] + "？"
    for key, question in (
        ("kind", "需要哪一类文件？"),
        ("product", "请先选择产品型号。"),
        ("subject", "需要哪个对象的资料？"),
        ("hardware_version", "请指定适用的硬件版次。"),
        ("role", "请选择文件用途。"),
        ("version", "请指定资料版次。"),
        ("locale", "请指定语言。"),
        ("repo", "请指定代码仓库。"),
        ("path", "请按路径选择文件。"),
    ):
        if len({row.get(key) for row in rows}) > 1:
            return question
    return "请按文件标识选择一份原件。"


def _merge_hints(assets: list[dict], filters: dict, intent: _Intent) -> None:
    """Preserve explicit constraints when adding visible catalog hints."""
    for key, value in intent.filters.items():
        if key == "product" and key in filters:
            canonical = _labels(assets).get(_fold(filters[key]), set())
            if value in canonical:
                filters[key] = value
        if key == "path" and key in filters and _fold(filters[key]) != _fold(value):
            # A caller may give a full snapshot path and its inner Git path.
            paths = sorted((value, filters[key]), key=len)
            commit, _, inner = paths[1].partition("/")
            if _COMMIT.fullmatch(_fold(commit)) and _fold(inner) == _fold(paths[0]):
                filters[key] = paths[1]
                if _equal("path_in_repo", filters.setdefault("path_in_repo", paths[0]), paths[0]):
                    continue
        if not _equal(key, filters.setdefault(key, value), value):
            intent.inconsistent = True


def _drawing_pair(assets, request, accepts):
    """Two separately named originals must not share a single SKU filter."""
    text = _query_text(request.get("q", ""))
    if len(re.findall(_SCHEMATIC, text)) != 2 or _FILE_WORD.search(text):
        return
    parts = re.split(_AND, text)
    if len(parts) != 2 or not all(re.search(_SCHEMATIC, part) for part in parts):
        return
    owners = [names_in_query(assets, part) for part in parts]
    if any(len(group) != 1 for group in owners):
        return
    results = [select_files(assets, dict(request, q=part), accepts=accepts) for part in parts]
    if any(r["resolved_filters"].get("kind") != "schematic_pdf" for r in results):
        return
    rows = {a["asset_id"]: a for r in results for a in r["results"]}
    if not rows:
        return
    filters = {**request.get("filters", {}), "kind": "schematic_pdf"}
    response = {"outcome": "found", "resolved_filters": filters, "results": list(rows.values())}
    if request.get("selection") == "one" or any(r["outcome"] != "found" for r in results):
        response.update(outcome="ambiguous", clarification="请分别确认两份图纸的型号、版次和用途。")
    return response


def select_files(assets: list[dict], request: dict, *, accepts=None) -> dict:
    """Resolve all visible candidates; callers paginate *after* deciding ambiguity."""
    q = request.get("q") or ""
    filters = _validate(request.get("filters", {}))
    if not _query_text(q) and not filters:
        raise ValueError("provide a query or at least one filter")
    history = request.get("include_history", False)
    if history is not True and history is not False:
        raise ValueError("include_history must be boolean")
    assets = _visible(assets)
    collections = request.get("collections")
    if collections is not None:
        if not isinstance(collections, list) or not all(isinstance(c, str) for c in collections):
            raise ValueError("expected a collection list")
        if not isinstance(assets, CatalogView) or not assets.collections.issubset(collections):
            assets = [row for row in assets if row.get("collection") in collections]
    elif not isinstance(assets, CatalogView) or "daily-reports" in assets.collections:
        assets = [row for row in assets if row.get("collection") != "daily-reports"]
    if (
        collections
        and "daily-reports" in collections
        and (not filters.get("author") or not isinstance(filters.get("doc_date"), str))
    ):
        raise ValueError("daily reports require author and a single doc_date")
    if q and (pair := _drawing_pair(assets, request, accepts)):
        return pair
    intent = _interpret(assets, q)
    selection = request.get("selection", "list" if intent.many else "one")
    if selection not in ("one", "list"):
        raise ValueError("selection must be one or list")
    _merge_hints(assets, filters, intent)
    # "This product" is not a scope. A request without a product must not
    # turn into a list of every readable file after stripping filler words.
    if (
        intent.many
        and not intent.products
        and not intent.terms
        and not filters.keys() & {"product", "sku", "doc_id", "asset_id", "path"}
        and re.search(r"(?:这个|这款|该|此)\s*(?:产品|型号)", q)
    ):
        return {
            "outcome": "ambiguous",
            "resolved_filters": filters,
            "results": [],
            "clarification": "请提供具体产品型号或 SKU，再列出对应资料。",
        }
    related = (
        intent.purpose in {"base", "adapter", "template", "footprint"}
        or _fold(filters.get("role")) in _AUXILIARY
        or (selection == "list" and "kind" not in filters)
    )
    rows = []
    if not intent.inconsistent and (
        filters
        or intent.products
        or intent.terms
        or intent.versions
        or intent.source
        or intent.many
        or intent.purpose
    ):
        candidates = _filter(assets, filters, related=related, intent=intent)
        # Include separately named boards in a complete set without turning
        # the primary product constraint into a search for compatible hosts.
        complete_set = (
            selection == "list"
            and filters.get("kind") == "schematic_pdf"
            and not (intent.purpose or intent.terms)
        )
        rows = [
            a
            for a in candidates
            if not (complete_set and a.get("role") == "block_diagram")
            and _matches(a, intent, filters, related or complete_set)
        ]
        if intent.joint_roles:
            # A dock may be related to its host. Another compatible host's
            # primary drawing cannot satisfy the mainboard half of the query.
            board = replace(intent, purpose="mainboard")
            direct = _filter(assets, filters, intent=board)
            rows.extend(a for a in direct if _matches(a, board, filters, False))
        # For an open-ended source request, clarify code vs design first.
        # Within one product's designs, also offer direct templates and
        # footprints for disambiguation. Never substitute them for a missing
        # primary design, or relax an explicit PCB, format or version constraint.
        if (
            not related
            and not (intent.purpose or intent.model_3d or intent.terms)
            and (intent.source or intent.filters.get("kind") == "design_source")
            and filters.get("product")
            and {r.get("kind") for r in rows} == {"design_source"}
        ):
            rows.extend(
                a
                for a in candidates
                if a.get("role") in {"template", "footprint"}
                and a.get("kind") == "design_source"
                and _matches(a, intent, filters, True)
            )
        if not (history or _pinned(filters)):
            # Bare vN can be ambiguous. Preserve matching document releases
            # without reviving every obsolete file for matching hardware.
            explicit_releases = [
                r
                for r in rows
                if any(
                    _equal("version", _value(r, "version"), v)
                    and not _equal("hardware_version", filters.get("hardware_version", ""), v)
                    for v in intent.versions
                )
            ]
            rows = (
                _versions(rows, False, separate_products=len(intent.products) > 1) + explicit_releases
            )
        rows = list({r["asset_id"]: r for r in rows}.values())
        # A withdrawn page link remains retrievable by its SKU. Only
        # prefer an explicitly identified current hardware revision over
        # archived links for the same board, never guess between live SKUs.
        if (
            filters.get("kind") == "schematic_pdf"
            and selection == "one"
            and not (history or intent.versions or filters.keys() - {"product", "kind", "ext"})
            and len(rows) > 1
            and len({(r.get("product"), r.get("role")) for r in rows}) == 1
        ):
            current = [r for r in rows if not r.get("media", {}).get("legacy")]
            if len(current) == 1 and current[0].get("hardware_version"):
                rows = current
        # 先选当前资料再排除，避免排除新版时复活历史版；随后才判定歧义。
        if accepts:
            rows = [row for row in rows if accepts(row)]
        # Preserve the selected relationship for citation projection. Never
        # invent a product for a neutral query or decide from a single page.
        if intent.bindings and any(r["asset_id"] in intent.bindings for r in rows):
            matches = set()
            for row in rows:
                if row["asset_id"] in intent.bindings:
                    matches.update(intent.bindings[row["asset_id"]])
                else:
                    matches.add((row.get("product"), row.get("sku")))
            for i, key in enumerate(("product", "sku")):
                values = {pair[i] for pair in matches}
                if key in filters and len(values) == 1 and None not in values:
                    filters[key] = next(iter(values))
        rows.sort(
            key=lambda row: (
                _fold(row.get("product")) != _fold(filters.get("product")),
                _fold(row.get("path")),
                row.get("asset_id", ""),
            )
        )
    outcome = (
        "not_found" if not rows else "found" if selection == "list" or len(rows) == 1 else "ambiguous"
    )
    response = {"outcome": outcome, "resolved_filters": filters, "results": rows}
    if outcome == "ambiguous":
        response["clarification"] = _clarify(rows)
    if intent.joint_roles and rows and "asset_id" not in filters:
        sides = {_purpose_match(row, "base", "", True) for row in rows}
        if len(sides) < 2:
            response.update(
                outcome="ambiguous", clarification="只能确认部分目标，请分别确认主机和底座的原理图。"
            )
    if selection == "one" and len(rows) == 1 and "asset_id" not in filters and intent.joint_targets:
        # One common manual may cover all named products. A drawing for
        # just one of the requested products cannot stand for both.
        row = rows[0]
        covered = {row.get("product"), *(r["product"] for r in _shared(row) or [])}
        if related or row.get("kind") == "datasheet":
            covered.update(row.get("related_products") or [])
        if any(not covered.intersection(t) for t in intent.joint_targets):
            response.update(
                outcome="ambiguous", clarification="只能确认部分目标，请分别指定所需的型号和文件用途。"
            )
    return response
