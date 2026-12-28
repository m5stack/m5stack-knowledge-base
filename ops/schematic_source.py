"""Offline assembly of schematic evidence. Never download arbitrary links from Markdown."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import urlsplit

from kb.access import relative
from kb.catalog import _skus
from kb.db import canonical, check, digest
from kb.drawing_names import author_icon
from kb.importer import read_local
from ops.expand_products import _public_path
from ops.product_media import drawing_links, mixed_heading
from ops.product_media_protocol import links
from ops.signed_links import checked_public_text

COLLECTION = "schematic-desc"
SOURCE = "M5Stack schematic-desc"
PREFIX = "static/zh_CN/"
LIMIT = 2 * 1024**2
HOSTS = {
    "m5stack-doc.oss-cn-shenzhen.aliyuncs.com",
    "static-cdn.m5stack.com",
    "m5stack.oss-cn-shenzhen.aliyuncs.com",
}
HEADINGS = re.compile(r"^##[ \t]+([^\n]+)\n(.*?)(?=^##[ \t]+|\Z)", re.MULTILINE | re.DOTALL)
ASSET = re.compile(r"^\| \d+ \| ([0-9, ]+) \| `([a-f0-9]{64})` \| `(https?://[^`]+)` \|$", re.MULTILINE)
REFERENCE = re.compile(r"图 ([0-9a-f]{12}) / 第 (\d+) 页 / (.+?)(?=; 图 [0-9a-f]{12} / 第 |$)")
NC = re.compile(r"(?<![A-Z0-9])(?:NC|DNP|DNI)(?![A-Z0-9])|未贴装|不贴片|不装配", re.IGNORECASE)
FINGERPRINT = re.compile(r"[0-9a-f]{64}")
FORMAT = "schematic-evidence-v1"


def _read(folder, path):
    return checked_public_text(read_local(folder, path, LIMIT).decode("utf-8-sig"))


def one(text, pattern):
    found = re.findall(pattern, text, re.MULTILINE)
    check(len(found) == 1, 400, "Missing or duplicate field in generated description")
    return found[0]


def drawings(text, role):
    """Compare like for like. An image's page number is never a PDF page number."""
    text = text.replace("\r\n", "\n")
    selected = set()
    for heading, body in HEADINGS.findall(text):
        if mixed_heading(heading):
            selected.update(drawing_links(heading, body, role))
        elif heading.startswith("原理图"):
            urls = re.findall(
                r"""https?://[^\n\r\t<>"']+?\.(?:webp|gif|png|jpe?g|pdf)(?:\?[^"')>\s]*)?""",
                body,
                re.IGNORECASE,
            )
            selected.update(
                url for url in urls if urlsplit(url).path.lower().endswith(".pdf") == (role == "pdf")
            )
    return {url for url in selected if not author_icon(url)}


def read_description(raw):
    """Recover only rows emitted by the renderer. Never infer confirmation from its parameter index."""
    assets = []
    for pages, sha, url in ASSET.findall(raw):
        parts = urlsplit(url)
        check(parts.scheme == "https" and parts.netloc in HOSTS, 400, "Unsupported schematic host")
        assets.append({"sha256": sha, "pages": [int(n) for n in pages.split(",")], "source_url": url})
    prefixes = {a["sha256"][:12]: a for a in assets}
    check(assets and len(prefixes) == len(assets), 400, "Missing or ambiguous asset evidence")

    def evidence(line):
        found = []
        for short, page, locator in REFERENCE.findall(line):
            check(
                short in prefixes and int(page) in prefixes[short]["pages"],
                400,
                "Unbound schematic evidence",
            )
            found.append(
                {"asset_sha256": prefixes[short]["sha256"], "page": int(page), "locator": locator}
            )
        check(found, 400, "Missing schematic evidence")
        return found

    components, facts, reviews = [], [], []
    section = None
    lines = raw.splitlines()
    pending = None
    for i, line in enumerate(lines, 1):
        if line.startswith("## "):
            section = line[3:]
        elif section == "主要器件" and line.startswith("| ") and " | 图 " in line:
            ref, part, role, proof = line[2:-2].split(" | ", 3)
            components.append(
                {
                    "reference": ref,
                    "part_number": part,
                    "role": role,
                    "line": i,
                    "nc_marker": bool(NC.search(part + " " + role)),
                    "evidence": evidence(proof),
                }
            )
        elif line.startswith("### "):
            check(pending is None, 400, "Confirmed fact without evidence")
            pending = {"subject": line[4:], "section": section, "line": i, "confidence": "confirmed"}
        elif line.startswith("- 证据："):
            check(pending is not None, 400, "Unowned fact evidence")
            body = "\n".join(lines[pending["line"] : i - 1]).strip()
            statement, _, attrs = body.partition("\n\n- 参数与网络：")
            facts.append(
                {
                    **pending,
                    "statement": statement,
                    "attributes_text": attrs,
                    "evidence": evidence(line),
                    "nc_marker": bool(NC.search(body)),
                }
            )
            pending = None
        elif section == "待确认事项" and line.startswith("- `"):
            if "（证据：图 " in line:
                statement, proof = line[:-1].split("（证据：", 1)
                key, statement = statement[3:].split("`：", 1)
                facts.append(
                    {
                        "id": key,
                        "confidence": "uncertain",
                        "line": i,
                        "statement": statement,
                        "evidence": evidence(proof),
                    }
                )
            else:
                reviews.append({"line": i, "text": line})
    check(pending is None and facts, 400, "Incomplete fact evidence")
    return {
        "product_id": one(raw, r"^\| 产品 ID \| `([^`]+)` \|$"),
        "sku": one(raw, r"^\| SKU \| ([^|]+) \|$"),
        "source_path": one(raw, r"^\| 源文档 \| `zh_CN/([^`]+)` \|$"),
        "source_sha256": one(raw, r"^源文档 SHA-256：`([a-f0-9]{64})`$"),
        "product_name": one(raw, r"^\| 产品 \| ([^|]+) \|$"),
        "schematic_assets": assets,
        "facts": facts,
        "components": components,
        "review": reviews,
    }


def _check_native(doc, native):
    # Retain typed values and IDs only when the paired publication agrees with the facts.
    def identity(f):
        evidence = canonical(f["evidence"])
        if f["confidence"] == "uncertain":
            return (f["confidence"], f["id"], f["statement"], evidence)
        if "attributes" in f:
            # JSON object order is immaterial. Preserve punctuation inside
            # individual values when comparing with the generator's syntax.
            values = [
                k + "=" + (canonical(v) if v is None or isinstance(v, bool) else str(v))
                for k, v in f["attributes"].items()
            ]
        else:
            text = f["attributes_text"]
            values = text[1:-1].split("`；`") if text else []
        return (f["confidence"], f["subject"], f["statement"], evidence, tuple(sorted(values)))

    def component(c):
        return (c["reference"], c["part_number"] or "未标注", c["role"], canonical(c["evidence"]))

    check(
        native["schema_version"] == 1
        and native["generator"] == "schematic_describer"
        and all(
            native["product"][k] == doc[k]
            for k in ("product_id", "product_name", "sku", "source_path", "source_sha256")
        )
        and native["schematic_assets"] == doc["schematic_assets"]
        and Counter(map(identity, native["facts"])) == Counter(map(identity, doc["facts"]))
        and Counter(map(component, native["components"])) == Counter(map(component, doc["components"]))
        and [
            f"- `{item['id']}`：{item['question']}；原因：{item['reason']}"
            for item in native["needs_review"]
        ]
        == [item["text"] for item in doc["review"]],
        400,
        "Facts disagree with published Markdown",
    )


def _native(doc, raw, name, folders):
    ident = doc["product_id"]
    check(re.fullmatch(r"[A-Za-z0-9._-]+", ident), 400, "Bad product id")
    for folder in reversed(folders):
        if not (folder / (ident + ".json")).is_file():
            continue
        generated = folder.parent.parent / "generated_docs"
        if not (generated / name).is_file() or _read(generated, name) != raw:
            continue
        native = json.loads(_read(folder, ident + ".json"))
        if native["product"]["source_sha256"] != doc["source_sha256"]:
            continue
        _check_native(doc, native)
        return native
    return None


def drawing_role(item):
    return "pdf" if urlsplit(item["source_url"]).path.lower().endswith(".pdf") else "image"


def scoped_skus(doc, sku):
    """A kit SKU or another revision on the same product page is not automatically covered."""
    codes = [s.strip() for s in re.sub(r"^SKU:\s*", "", sku, flags=re.IGNORECASE).split("/")]
    if doc["sku"] not in codes:
        return []
    filenames = [urlsplit(a["source_url"]).path.rsplit("/", 1)[-1] for a in doc["schematic_assets"]]
    variants = [
        s
        for s in codes
        if s.startswith(doc["sku"] + "-")
        and any(
            re.search(r"(?i)(?<![a-z0-9])" + re.escape(s[len(doc["sku"]) + 1 :]) + r"(?![a-z0-9])", n)
            for n in filenames
        )
    ]
    return variants or [doc["sku"]]


def _record(file, data):
    encoded = (canonical(data) + "\n").encode()
    with file.open("xb") as f:
        f.write(encoded)
    return hashlib.sha256(encoded).hexdigest()


def prepare(
    output: Path, docs: Path, descriptions: Path, products: Path, eol: Path, facts=(), supplement=None
):
    """Bind the exact upstream page, protocol and drawing inputs for each public candidate."""
    catalog = json.loads(read_local(products, "products.json", 16 * LIMIT))
    check(catalog["format"] == "products-v1", 400, "Use the product_sync candidate")
    eol_set = set(json.loads(read_local(eol.parent, eol.name, LIMIT))["EOL"])
    output.mkdir(parents=True, mode=0o700, exist_ok=False)
    (output / "proofs").mkdir(mode=0o700)
    table = {}
    candidates = defaultdict(list)
    pages = {}
    reviews = []
    for row in catalog["pages"]:
        path = row["path"]
        check(_public_path(path[6:]) == path and path not in table, 400, "Invalid or duplicate product")
        data = read_local(docs, path.removeprefix(PREFIX), LIMIT)
        check(
            hashlib.sha256(data).hexdigest() == row["sha256"], 409, "Product snapshot differs from docs"
        )
        text = checked_public_text(data.decode("utf-8-sig"))
        if not any(
            heading.startswith("原理图") or mixed_heading(heading)
            for heading, _ in HEADINGS.findall(text.replace("\r\n", "\n"))
        ):
            continue
        table[path] = row
        pages[path] = text
    records = []
    sources = {p.name: p for p in descriptions.glob("*.md")}
    if supplement:
        additions = {p.name: p for p in (supplement / "generated_docs").glob("*.md")}
        check(additions, 400, "No paired schematic supplement")
        sources.update(additions)
        facts = (*facts, supplement / "artifacts" / "facts")
    for name, source in sorted(sources.items()):
        name = relative(source.name)
        raw = _read(source.parent, name)
        if "## 原理图来源" not in raw:
            reviews.append({"file": name, "reason": "legacy_no_provenance"})
            continue
        doc = read_description(raw)
        native = _native(doc, raw, name, facts)
        assets = doc["schematic_assets"]
        role = drawing_role(assets[0])
        check(all(drawing_role(a) == role for a in assets), 400, "Mixed drawing source types")
        urls = {a["source_url"] for a in assets}
        choices = [k for k, r in table.items() if doc["sku"] in _skus(r)]
        exact = [
            k
            for k in choices
            if k.casefold() == (PREFIX + doc["source_path"]).casefold()
            or table[k]["product"] == doc["product_name"]
        ]
        paths = exact or choices
        eligible = [k for k in paths if drawings(pages[k], role) == urls]
        why = ""
        if re.search(r"coming[\s_-]*soon", raw, re.IGNORECASE):
            why = "preview_or_obsolete_status"
        elif not paths:
            why = "no_authorized_product"
        elif len(eligible) != 1:
            why = "changed_or_ambiguous_drawing"
        path = eligible[0] if len(eligible) == 1 else None
        proof = {
            "input": raw,
            "derived": doc,
            "native": native,
            "latest": None,
            "protocols": {},
            "eol": [],
        }
        if source.parent != descriptions:
            check(native, 400, "Supplement requires paired native facts")
            if (descriptions / name).exists():
                prior_raw = _read(descriptions, name)
                prior = read_description(prior_raw)
                if prior_raw != raw:
                    proof["superseded"] = {
                        "input": prior_raw,
                        "native": _native(prior, prior_raw, name, facts[:-1]),
                    }
        if path:
            row = table[path]
            codes = scoped_skus(doc, row["sku"])
            if not codes:
                why = "unknown_revision"
            proof["latest"] = row
            proof["eol"] = sorted(set(codes) & eol_set)
            for full_path in sorted({p for p, _, _ in links(pages[path])}):
                ref = relative(full_path.removeprefix(PREFIX))
                if not (docs / ref).is_file():
                    reviews.append({"file": name, "reason": "missing_protocol", "protocol": ref})
                else:
                    proof["protocols"][PREFIX + ref] = hashlib.sha256(
                        read_local(docs, ref, LIMIT)
                    ).hexdigest()
        key = digest(name)
        sha = _record(output / "proofs" / (key + ".json"), proof)
        rec = {"file": name, "sha256": sha, "hold": why}
        records.append(rec)
        if why:
            reviews.append({"file": name, "reason": why})
        else:
            candidates[path].append(rec)
    for path in table:
        matches = candidates[path]
        if not matches:
            reviews.append({"product": path, "reason": "no_approved_description"})
        elif len(matches) > 1:
            for rec in matches:
                if rec["file"] == table[path]["product"] + ".md":
                    continue
                rec["hold"] = "duplicate_owner"
                reviews.append({"file": rec["file"], "reason": rec["hold"]})
    check(records and any(not r["hold"] for r in records), 409, "No eligible schematic sources")
    manifest = {"format": FORMAT, "target": catalog["target"], "records": records, "review": reviews}
    root = _record(output / "schematics.json", manifest)
    return {
        "bundle_sha256": root,
        "selected": sum(not r["hold"] for r in records),
        "proofs": len(records),
        "review": dict(Counter(r["reason"] for r in reviews)),
    }


def load_bundle(folder):
    raw = read_local(folder, "schematics.json", 16 * LIMIT)
    bundle = json.loads(raw)
    check(
        bundle["format"] == FORMAT and re.fullmatch(r"[0-9a-f]{40,64}", bundle["target"]),
        400,
        "Invalid schematic package",
    )
    proofs = {}
    seen = set()
    for rec in bundle["records"]:
        name = relative(rec["file"])
        check(name not in seen and "/" not in name and name.endswith(".md"), 400, "Duplicate source")
        seen.add(name)
        data = read_local(folder, "proofs/" + digest(name) + ".json", LIMIT)
        check(hashlib.sha256(data).hexdigest() == rec["sha256"], 409, "Schematic proof changed")
        if rec["hold"]:
            continue
        proof = json.loads(data)
        doc = read_description(checked_public_text(proof["input"]))
        check(
            doc == proof["derived"]
            and proof["latest"]
            and not re.search(r"coming[\s_-]*soon", proof["input"], re.IGNORECASE),
            400,
            "Unverified description",
        )
        if proof["native"]:
            _check_native(doc, proof["native"])
        page = proof["latest"]
        path = relative(page["path"])
        check(
            _public_path(path[6:]) == path
            and path not in proofs
            and scoped_skus(doc, page["sku"])
            and FINGERPRINT.fullmatch(page["sha256"])
            and set(proof["eol"]) <= set(scoped_skus(doc, page["sku"])),
            400,
            "Ambiguous product",
        )
        check(
            all(
                relative(p).startswith(PREFIX + "protocol/") and FINGERPRINT.fullmatch(h)
                for p, h in proof["protocols"].items()
            ),
            400,
            "Invalid protocol dependency",
        )
        proofs[path] = (rec, proof)
    check(proofs, 400, "No schematic candidates")
    return bundle, proofs, hashlib.sha256(raw).hexdigest()


def render_page(proof):
    """The searchable copy contains no mixed-confidence index, stale review questions or URLs."""
    doc = proof["derived"]
    page = proof["latest"]
    skus = scoped_skus(doc, page["sku"])
    lines = proof["input"].splitlines()
    result = [
        f"# {page['product']} 原理图描述",
        "",
        "## 快速信息",
        "",
        "| 项目 | 内容 |",
        "| --- | --- |",
        f"| 产品 | {page['product']} |",
        f"| SKU | {' / '.join(skus)} |",
        f"| 产品 ID | `{doc['product_id']}` |",
    ]
    if proof["eol"]:
        result.append(f"| 产品状态 | 已停产（EOL） {' / '.join(proof['eol'])} |")
    result.append("")
    first = next(
        i
        for i, l in enumerate(lines)
        if l.startswith("## ") and l not in ("## 快速信息", "## 概述", "## 检索关键词")
    )
    last = next(i for i, l in enumerate(lines) if l in ("## 参数与信号索引", "## 待确认事项"))
    # Preserve the original component and fact evidence. A component explicitly
    # marked NC remains discoverable as a drawing annotation.
    result.extend(lines[first:last])
    indexed = [f for f in doc["facts"] if f.get("attributes_text")]
    if indexed:
        result.extend(["## 参数与信号索引", "", "| 分类 | 对象 | 参数 |", "| --- | --- | --- |"])
        result.extend(f"| {f['section']} | {f['subject']} | {f['attributes_text']} |" for f in indexed)
        result.append("")
    result.extend(["## 待确认事项", ""])
    for fact in doc["facts"]:
        if fact["confidence"] == "uncertain":
            result.append(lines[fact["line"] - 1])
    result.extend(["", "## 原理图来源", "", "| 资源 | 页码 | SHA-256 |", "| --- | --- | --- |"])
    for i, a in enumerate(doc["schematic_assets"], 1):
        result.append(f"| {i} | {', '.join(map(str, a['pages']))} | `{a['sha256']}` |")
    text = "\n".join(result) + "\n"
    check(
        not re.search(r"https?://|<!--|<script", text, re.IGNORECASE),
        400,
        "Unexpected embedded link or HTML",
    )
    return text.encode()
