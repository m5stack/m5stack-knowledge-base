"""Build stable attachment records from explicit product-page links only."""

from __future__ import annotations

import html
import json
import re
from collections import defaultdict

from kb import pdf_text
from kb.catalog import _skus, _spelling
from kb.db import canonical, check, digest
from kb.importer import read_local
from kb.originals import ASSET, as_asset, blob_path, current, metadata, valid_blob
from ops.media_bundle import (
    EXT,
    IMAGES,
    LANGUAGE,
    MANIFEST_LIMIT,
    PDFS,
    PRODUCTS,
    PROTOCOLS,
    SOURCE,
    Object,
)
from ops.product_sync import SOURCES, _heads

ROLES = {
    "gallery": "产品图",
    "illustration": "配图",
    "tutorial": "教程",
    "pinout": "引脚图",
    "dimension": "尺寸图",
    "schematic": "原理图",
    "manual": "使用手册",
    "other": "参考资料",
    "diagram": "接线图",
    "datasheet": "数据手册",
}
MEDIA = ("schematics", "datasheets", PDFS, IMAGES)
COLLECTIONS = (*MEDIA, PROTOCOLS, pdf_text.COLLECTION)

# This exact product-page revision assigns the drawings to the first SKU.
# PRJ V1B is the project identifier, independent of the board revision.
DRAWING_EDITIONS = {
    (
        "static/zh_CN/CardputerZero.md",
        "e4753f37bfd9d58c4887e3fcdcab80e4a4036bec25a37c3993f238d16c918919",
    ): ("C154-V1", "v1.0"),
}


def _clean(name):
    # The original link name remains in media.filename. The archive name uses
    # the verified format, keeps case and is safe as a single path component.
    text = re.sub(r'[\\/:?*|\x00-\x1f\x7f<>"]', "-", html.unescape(name)).strip(" .")
    return text.encode()[:200].decode(errors="ignore").strip() or "file"


def _filename(row):
    name = _clean(row["filename"])
    ext = EXT[row["mime"]]
    if name.lower().endswith("." + ext) or (ext == "jpg" and name.lower().endswith(".jpeg")):
        return name
    stem = name.rpartition(".")[0] or name
    return stem + "." + ext


def _context(row):
    """Only the section re-parsed from the pinned Markdown establishes this context."""
    section = row.get("section", "").split(" / ")
    if (
        row.get("kind") == "image"
        and row.get("role") == "illustration"
        and section[0] in {"产品对比", "产品比较", "新旧版本对比"}
    ):
        return "comparison"
    if row.get("role") != "manual":
        return
    if any(s in {"通信协议", "通讯协议"} for s in section):
        return "protocol_section"
    if (
        row.get("kind") == "image"
        and section[0] == "操作说明"
        and section[-1] in {"使用说明书", "使用手册", "电子说明手册"}
    ):
        return "illustrated_manual"


def _sku(row):
    # A comparison can picture an entirely different board. Its filename
    # is never a narrower edition binding, even if it starts with a page SKU.
    if _context(row) == "comparison":
        return row["sku"]
    choices = [x for x in _skus(row) if "/" not in x]
    if len(choices) < 2:
        return row["sku"]
    # A source page can list several variants. A generic phrase or a code
    # embedded in an unrelated filename is not a binding to one of them.
    name = row["filename"].casefold()
    filename_sku = None
    for code in sorted(choices, key=len, reverse=True):
        if re.match(re.escape(code.casefold()) + r"(?:[_. ]|-(?!v\d))", name):
            filename_sku = code
            break
    if row.get("role") == "dimension":
        label = html.unescape(row.get("label", "")).strip().casefold()
        # Some variant drawings use opaque filenames. Only accept one
        # complete printed page SKU at the start of the dimension link.
        printed = [
            code
            for code in choices
            if re.search(r"(?<![a-z0-9+_.-])" + re.escape(code.casefold()) + r"(?![a-z0-9+_.-])", label)
        ]
        if len(printed) > 1 or (printed and filename_sku and filename_sku not in printed):
            return row["sku"]
        if printed and re.match(re.escape(printed[0].casefold()) + r"(?:[:：]|\s|$)", label):
            return printed[0]
    return filename_sku or row["sku"]


def _drawing(row):
    label = row["label"].lower()
    if re.search(r"框图|\bblock[ _-]+diagram\b", label):
        return "block_diagram"
    if re.search(r"底座|(?a:\bbase\b)", label) or re.search(
        r"(?i)dinbase|echo[_ ]?base|m5go[_ -]?bottom", row["filename"]
    ):
        return "base"
    if re.search("转接|适配", label):
        return "adapter"
    if row["series"] in {"Core", "Stick", "Atom", "Cardputer", "E-Paper"}:
        # A product page can link both its own board and a separate embedded
        # controller or extension. Only the printed label establishes the part.
        if re.search(r"底板|小板|灯板|(?a:\b(?:mid[ _-]?layer|imu)\b)", label):
            return "accessory"
        if re.search(r"[扩拓]展板|核心模组|\bext(?:ension)?[ _-]+board\b", label) or (
            re.match(r"(?:m5)?(?:stamp|cap|module)[ -]", label)
            and not label.startswith(row["product"].lower())
        ):
            return "expansion"
        return "mainboard"
    return "module"


def _component(row):
    text = html.unescape(row["label"]).strip()
    short = re.sub(
        r"\s*(?:芯片)?(?:数据手册|技术参考手册|手册|规格书|说明书|data\s*sheet|pdf)\s*$",
        "",
        text,
        flags=re.IGNORECASE,
    ).strip(" -_")
    # Prefer a printed component identifier. A filename alone is still a
    # searchable title and cannot act as a verified alias for a board.
    if re.fullmatch(r"[a-zA-Z][a-zA-Z0-9+-]*\d[a-zA-Z0-9+.-]*", short):
        return short
    return short[:150] or _filename(row).rsplit(".", 1)[0]


def _type(row):
    role = row["role"]
    if row["kind"] == "image":
        return IMAGES, "image", role, None
    if row["part"] == "protocol-media":
        return PDFS, "document", "protocol", None
    if role == "schematic":
        drawing = _drawing(row)
        subject = row["product"]
        if drawing in {"block_diagram", "expansion", "accessory"}:
            subject = (
                re.sub(r"(?i)\s*(?:原理图|schematic).*", "", row["label"]).strip() or row["product"]
            )
        return "schematics", "schematic_pdf", drawing, subject
    if role == "datasheet":
        return "datasheets", "datasheet", "component", _component(row)
    return PDFS, "document", role, None


def _proof(row):
    return {
        "product": row["product"],
        "sku": row["sku"],
        "evidence_path": row["path"],
        "evidence_line": row["line"],
        "evidence_sha256": row["page_sha256"],
        "evidence_source_rev": row["page_revision"],
    }


def _properties(row):
    return {
        "context": _context(row),
        "role": row["role"],
        "filename": row["filename"],
        "link_sha256": digest(row["url"]),
        "label": row["label"] or None,
        "validation": row.get("validation"),
        "legacy": row["part"] == "legacy-media",
        "grouped": "/" in _sku(row),
        **row["extraction"],
    }


def _metadata(row, group, old=None):
    collection, kind, role, subject = _type(row)
    src = _proof(row)
    src["sku"] = _sku(row)
    name = _filename(row)
    owner = _clean(src["sku"] or src["product"])
    media = _properties(row)
    if old:
        # Keep manually curated drawing roles, hardware version, component
        # identity, stable download path and narrower pre-existing SKU bindings.
        name_path = old["path"]
        role = old["role"]
        subject = old.get("subject")
        if old.get("sku") in _skus(row) and old.get("product") == row["product"]:
            src["sku"] = old["sku"]
            media["grouped"] = "/" in src["sku"]
    else:
        name_path = f"{owner}/{row['role']}/{name}"
    group_proofs = []
    if old and old.get("role") == "base" and row["product"] == old["product"]:
        src.update(
            related_products=sorted({x["product"] for x in group} - {row["product"]}),
            evidence_collection=PRODUCTS,
            series=row["series"],
        )
        if len(group) > 1:
            src["drawing_sources"] = [_proof(x) for x in group]
    elif len(group) > 1:
        src = {
            "related_products": [r["product"] for r in group],
            "product_sources": [_proof(r) for r in group],
        }
        group_proofs = src["product_sources"]
        if not old:
            name_path = f"shared/{_clean(subject)}/{name}"
    else:
        src["evidence_collection"] = PROTOCOLS if row["part"] == "protocol-media" else PRODUCTS
        src["series"] = row["series"]
    name_label = subject if group_proofs else row["product"]
    label = row["label"] or name
    context = {
        "comparison": "产品对比图",
        "protocol_section": "通信协议附件",
        "illustrated_manual": "图片版使用手册",
    }.get(media["context"], ROLES[row["role"]])
    title = f"{name_label} · {context} · {label}"
    values = {
        **src,
        "title": title[:256],
        "kind": kind,
        "role": role,
        "path": name_path,
        "subject": subject,
        "source": SOURCE,
        "source_rev": row["source_rev"],
        "media": media,
    }
    if row["part"] == LANGUAGE:
        # Never attach an absent link to the matching Chinese page. The
        # product catalog establishes identity, the localized original is
        # the sole evidence for the link itself.
        values["evidence_collection"] = pdf_text.COLLECTION
        media["language_proof"] = row["language_proof"]
        if row["language_proof"]["purpose"] == "packaging_reference":
            media["label"] = "包装外观参考，不代表当前标配或随附清单"
            values["title"] = f"{name_label} · {media['label']}"
        else:
            values["title"] = f"{name_label} · 时序图 · {label}"
        values["title"] = values["title"][:256]
    if old:
        values.update({k: old[k] for k in ("version", "hardware_version", "aliases") if k in old})
    if (
        not old
        and kind == "schematic_pdf"
        and (match := re.search(r"(?i)(?:[_ -])(v[0-9]+(?:\.[0-9]+){1,2})(?:[ _-]|\.pdf$)", name))
    ):
        values["version"] = match[1].lower()
    return collection, values


def _provenance(store, db, folder, target):
    heads = _heads(db)
    check(
        set(heads) == set(SOURCES) and all(h["source_rev"] == target for h in heads.values()),
        409,
        "Synchronize the product snapshot first",
    )
    data = json.loads(read_local(folder / "products", "products.json", MANIFEST_LIMIT))
    published = {
        r["path"]: r
        for r in (
            as_asset(x)
            for x in db.execute(
                ASSET + " AND d.collection=? AND a.revision=d.current_revision", (PRODUCTS,)
            )
        )
    }
    check(len(data["pages"]) == len(published), 409, "Unexpected product count")
    for page in data["pages"]:
        asset = published.get(page["path"])
        check(
            asset
            and asset["availability"] == "available"
            and valid_blob(blob_path(store, asset["sha256"]), asset["sha256"], asset["size_bytes"])
            and asset["parse_status"] == "ready"
            and all(page[k] == asset.get(k) for k in ("sha256", "product", "sku", "series")),
            409,
            "Current product page differs from the reviewed bundle",
        )
    return published


def _protocols(folder, published, objects):
    if not (folder / "protocols").exists():
        return
    data = json.loads(read_local(folder / "protocols", "products.json", MANIFEST_LIMIT))
    refs = defaultdict(list)
    for ref in data["references"]:
        page = published[ref["path"]]
        refs[ref["protocol_path"]].append(_proof({**ref, "page_revision": page["source_rev"]}))
    for page in data["pages"]:
        path = page["path"]
        h = page["sha256"]
        size = (folder / "protocols" / "pages" / path).stat().st_size
        objects[h] = Object(folder / "protocols", "pages/" + path, h, size)
        records = list({r["evidence_path"]: r for r in refs[path]}.values())
        entry = {
            "path": path,
            "locale": "zh_CN",
            "title": page["product"],
            "role": "protocol",
            "source": SOURCE,
            "source_rev": data["target"],
            "kind": "document",
        }
        if len(records) == 1:
            entry.update(records[0], evidence_collection=PRODUCTS)
        else:
            entry.update(
                related_products=list(dict.fromkeys(r["product"] for r in records)),
                protocol_sources=records,
            )
        yield PROTOCOLS, "protocol-" + digest(path), entry, h


def _reviewed(db, rows, rejected):
    """Retain pilot document IDs only when the link and edition have been proved."""
    candidates = defaultdict(list)
    for row in [*rows, *rejected]:
        if row["kind"] == "pdf":
            candidates[(row["path"], row["filename"].casefold())].append(row)
    for raw in db.execute(
        ASSET
        + """ AND d.collection IN ('datasheets','schematics')
                                      AND a.revision=1 AND d.doc_key LIKE 'src-%'"""
    ):
        item = as_asset(raw)
        if item.get("role") == "base" and item["sha256"] and not item.get("sku"):
            locations = [
                r
                for r in rows
                if r["role"] == "schematic"
                and r["sha256"] == item["sha256"]
                and r["filename"].casefold() == item["filename"].casefold()
            ]
            direct = [r for r in locations if r["product"] == item["product"]]
            check(
                len(direct) == 1 and set(item["related_products"]) <= {r["product"] for r in locations},
                409,
                "Base drawing needs a direct product-page citation",
            )
            yield item, direct + [r for r in locations if r not in direct]
            continue
        group = []
        for ref in item.get("product_sources") or [item]:
            options = candidates[(ref["evidence_path"], item["filename"].casefold())]
            matches = [
                r
                for r in options
                if _type(r)[0] == item["collection"]
                and r["product"] == ref["product"]
                and ref["sku"] in _skus(r)
            ]
            check(
                matches and len({x["sha256"] for x in matches}) == 1,
                409,
                "Review changed pilot PDF reference",
            )
            group.append(matches[0])
        check(
            len({r["sha256"] for r in group}) == 1
            and (not item["sha256"] or item["sha256"] == group[0]["sha256"]),
            409,
            "Existing PDF identity disagrees with the source",
        )
        yield item, group


def _shared_key(row):
    return "shared-" + digest(canonical([row["url"], _component(row).casefold()]))


def _known_link(row, prior):
    collection = _type(row)[0]
    return (collection, _key(row)) in prior or (
        collection == "datasheets" and (collection, _shared_key(row)) in prior
    )


def _manual_identity(db, links, prior):
    """A new co-citation does not remove a uniquely identified direct manual."""
    shared = _shared_key(links[0])
    if ("datasheets", shared) in prior:
        return shared
    known = [row for row in links if ("datasheets", _key(row)) in prior]
    if len(known) != 1:
        return shared
    row = known[0]
    key = _key(row)
    old = as_asset(current(db, "datasheets", key))
    if (
        not old
        or old.get("media", {}).get("legacy")
        or old.get("media", {}).get("link_sha256") != digest(row["url"])
        or (old.get("subject") or "").casefold() != _component(row).casefold()
    ):
        return shared
    if old.get("product_sources"):
        # A prior promotion kept this key. Normal replacement and source
        # removal checks still apply in media_sync.
        return key
    if (
        old["sha256"] == row["sha256"]
        and old.get("evidence_path") == row["path"]
        and old.get("product") == row["product"]
        and old.get("sku") == row["sku"]
    ):
        return key
    return shared


def _groups(db, rows, rejected, prior):
    used = set()
    for old, group in _reviewed(db, rows, rejected):
        used.update((x["path"], x["role"], x["sha256"]) for x in group)
        yield old["doc_key"], group, old
    # Equal bytes can be linked under several names. The first release keeps
    # the first occurrence. Later editions prefer the already published URL
    # while it is still present, independent of Markdown ordering.
    chosen = {}
    for row in rows:
        tag = (row["path"], row["role"], row["sha256"])
        if tag in used:
            continue
        if tag not in chosen or (_known_link(row, prior) and not _known_link(chosen[tag], prior)):
            chosen[tag] = row
    manuals = defaultdict(list)
    for row in chosen.values():
        if _type(row)[0] == "datasheets" and "/" not in row["sku"] and row["part"] != "legacy-media":
            manuals[(row["url"], _component(row).casefold())].append(row)
        else:
            yield _key(row), [row], None
    for links in manuals.values():
        codes = {_spelling(r["sku"]) for r in links}
        products = {_spelling(r["product"]) for r in links}
        if len(codes) == len(products) == len(links) > 1 and codes.isdisjoint(products):
            yield _manual_identity(db, links, prior), links, None
        else:
            for row in links:
                yield _key(row), [row], None


def _key(row):
    return "link-" + digest(canonical([row["path"], row["role"], row["url"]]))


def _published_edition(db, row, key, previous):
    """A full refresh may reuse an exact, already reviewed board assignment."""
    if row["role"] != "schematic" or row["part"] != "media":
        return
    collection = _type(row)[0]
    old = previous.get((collection, key))
    if not old or not old.get("hardware_version") or old.get("media", {}).get("legacy"):
        return
    edition = DRAWING_EDITIONS.get((old.get("evidence_path"), old.get("evidence_sha256")))
    if not edition:
        return
    check(
        key == _key(row)
        and old["source"] == SOURCE
        and old.get("product") == row["product"]
        and old.get("evidence_collection") == PRODUCTS
        and old["evidence_path"] == row["path"]
        and old["evidence_sha256"] == row["page_sha256"]
        and old["media"]["link_sha256"] == digest(row["url"])
        and old["sku"] in _skus(row)
        and (old["sku"], old["hardware_version"]) == edition
        and old.get("version") == edition[1]
        and current(db, collection, key)["sha256"] == row["sha256"],
        409,
        "Review changed drawing edition",
    )
    return old


def _embedded_key(row, collection, key, meta, records, previous, retired):
    """Find the old product link even on later runs after a move into MarkdownPreview."""
    if row["part"] != "protocol-media" or (collection, key) in previous:
        return key
    protocol, _ = records[PROTOCOLS, "protocol-" + digest(row["path"])]
    host = protocol.get("evidence_path")
    if not host or protocol.get("evidence_collection") != PRODUCTS:
        return key
    direct = _key({"path": host, "role": "manual", "url": row["url"]})
    if (collection, direct) in retired:
        return direct  # Keep the tombstone visible to the normal withdrawal check.
    before = previous.get((collection, direct))
    if not before or before["source"] != SOURCE:
        return key
    prior = before.get("media") or {}
    if (
        prior.get("link_sha256") != meta["media"]["link_sha256"]
        or prior.get("legacy")
        or prior.get("grouped")
        or before.get("sku") != protocol.get("sku")
        or before.get("sku") != meta.get("sku")
        or not meta.get("sku")
        or before["path"].rsplit("/", 1)[-1] != meta["path"].rsplit("/", 1)[-1]
    ):
        return key
    # Keep the stable download name, never the old role, label, or citation.
    if before.get("evidence_collection") == PRODUCTS:
        if (
            before.get("product") != protocol.get("product")
            or before.get("evidence_path") != host
            or prior.get("context") != "protocol_section"
        ):
            return key
    elif (
        before.get("evidence_collection") != PROTOCOLS
        or before.get("evidence_path") != row["path"]
        or prior.get("role") != row["role"]
    ):
        return key
    meta["path"] = before["path"]
    return direct


def plan(store, db, folder, rev, rows, objects, rejected=(), *, previous=None, retired=()):
    pages = _provenance(store, db, folder, rev)
    result = {}
    paths = set()
    prior = {
        (c, key): info["path"]
        for (c, key), info in (previous or {}).items()
        if c in MEDIA and info["source"] == SOURCE
    }
    reserved = {(c, path): key for (c, key), path in prior.items()}

    def add(collection, key, meta, h):
        name = meta["path"]
        # Correct the scope of a comparison in place. A historic directory
        # prefix isn't evidence and need not break the original download path.
        old_path = prior.get((collection, key))
        if (
            old_path
            and meta.get("media", {}).get("context") == "comparison"
            and old_path.rsplit("/", 1)[-1] == name.rsplit("/", 1)[-1]
        ):
            name = meta["path"] = old_path
        # Preserve the prior primary and disambiguated names when the same
        # links trade places, but still derive the suffix from the verified type.
        prefix, _, filename = name.rpartition("/")
        alternate = f"{prefix}/{digest(key)[:12]}/{filename}"
        if (
            (collection, name) in paths
            or reserved.get((collection, name), key) != key
            or prior.get((collection, key)) == alternate
        ):
            meta["path"] = alternate
        check(
            (collection, key) not in result and (collection, meta["path"]) not in paths,
            409,
            "Duplicate archive key or path",
        )
        result[(collection, key)] = metadata(collection, key, meta), h
        paths.add((collection, meta["path"]))

    for data in _protocols(folder, pages, objects):
        add(*data)
    for row in [*rows, *rejected]:
        if row["part"] == LANGUAGE:
            path = row["path"]
            owner = pages.get("static/zh_CN/" + path.split("/", 2)[2])
            check(
                owner
                and row["source_rev"] == rev
                and all(row[k] == owner.get(k) for k in ("product", "sku")),
                409,
                "Current product differs from the localized source",
            )
            key = "language-" + digest(path)
            if (pdf_text.COLLECTION, key) not in result:
                add(
                    pdf_text.COLLECTION,
                    key,
                    {
                        "path": path,
                        "path_in_repo": path,
                        "locale": path.split("/")[1],
                        "product": row["product"],
                        "sku": row["sku"],
                        "role": "language-proof",
                        "source": SOURCE,
                        "repo": "nuxt-m5-docs",
                        "source_rev": rev,
                        "commit": rev,
                    },
                    row["page_sha256"],
                )
        row["page_revision"] = (
            row["source_rev"]
            if row["part"] in {"protocol-media", "legacy-media", LANGUAGE}
            else pages[row["path"]]["source_rev"]
        )
        if h := row.get("extraction", {}).get("text_sha256"):
            key = "pdf-" + row["sha256"]
            if (pdf_text.COLLECTION, key) not in result:
                add(
                    pdf_text.COLLECTION,
                    key,
                    {
                        "path": row["sha256"] + ".json.gz",
                        "role": "pdf-text",
                        "source": pdf_text.COLLECTION,
                    },
                    h,
                )
    direct_links = {_key(r) for r in rows if r["part"] != "protocol-media" and r["role"] == "manual"}
    for key, group, old in _groups(db, rows, rejected, prior):
        row = group[0]
        if row.get("reason"):
            check(
                old and len(group) == 1 and old["availability"] == "reference_only",
                409,
                "Review rejected links with prior originals or multiple sources",
            )
            proof = _proof(row)
            proof.update(
                sku=old.get("sku"),
                path=old["path"],
                subject=old.get("subject"),
                kind=old["kind"],
                role=old["role"],
                source=SOURCE,
                source_rev=rev,
                evidence_collection=PRODUCTS,
                source_review=row["reason"],
            )
            add(old["collection"], key, proof, None)
            continue
        if not old and previous:
            old = _published_edition(db, row, key, previous)
        collection, meta = _metadata(row, group, old)
        bound = _embedded_key(row, collection, key, meta, result, previous or {}, retired)
        if key != bound:
            check(
                bound not in direct_links and (collection, bound) not in result,
                409,
                "Review simultaneous protocol and direct links",
            )
            key = bound
        add(collection, key, meta, row["sha256"])
    return result
