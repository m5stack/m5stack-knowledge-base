"""Publish reviewed English and Japanese product references from a fixed Git tree."""

from __future__ import annotations

import json
import re
from functools import partial

from kb.center import LANGUAGES
from kb.db import canonical, check, digest
from ops import center_sync, product_sync
from ops import product_language_source as source


def _dependency(store, db, bundle):
    """Both Chinese checkpoints must agree; unchanged pages keep prior revisions."""
    heads = product_sync._heads(db)
    check(
        set(heads) == set(product_sync.SOURCES)
        and all(head["source_rev"] == bundle.target for head in heads.values()),
        409,
        "Publish both product catalogs at this commit before the language pages",
    )
    current = {
        r["path"]: r
        for r in db.execute(
            """SELECT d.path,d.doc_id,a.asset_id,a.revision,a.metadata,a.sha256,
                      a.size_bytes,a.availability
               FROM documents d JOIN assets a USING(doc_id)
               WHERE d.collection=? AND d.deleted_at IS NULL AND a.revision=d.current_revision""",
            (product_sync.COLLECTION,),
        )
    }
    owners = {}
    for page in bundle.pages:
        path = "static/zh_CN/" + page.path.partition("/")[2]
        record = current.get(path)
        check(
            record is not None
            and record["availability"] == "available"
            and record["sha256"] == page.zh_sha256,
            409,
            "Product reference does not match a current published page",
        )
        metadata = json.loads(record["metadata"])
        check(
            metadata["source"] in heads
            and metadata["locale"] == "zh_CN"
            and metadata["path"] == path
            and all(metadata[k] == getattr(page, k) for k in ("product", "sku", "series")),
            409,
            "Product identity differs from published catalog",
        )
        if path not in owners:
            check(product_sync._original_ok(store, record), 409, "Repair the published product first")
            owners[path] = [record[k] for k in ("doc_id", "asset_id", "revision", "sha256")]
    return digest(canonical([heads, owners]))


def refresh(store, folder, *, bundle_sha256, expected=None, allow_withdrawals=False):
    check(
        isinstance(bundle_sha256, str) and re.fullmatch("[a-f0-9]{64}", bundle_sha256),
        400,
        "An approved language manifest digest is required",
    )
    channel = center_sync.Publication(
        LANGUAGES,
        LANGUAGES,
        "nuxt-m5-docs",
        "static/",
        "languages",
        partial(source.load_bundle, expected_sha256=bundle_sha256),
        source.read_page,
        dependency=_dependency,
    )
    return center_sync.refresh(
        store, folder, expected=expected, allow_withdrawals=allow_withdrawals, channel=channel
    )


if __name__ == "__main__":
    center_sync.command(__doc__, source.prepare, refresh, pinned=True)
