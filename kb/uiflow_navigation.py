"""Optional local navigation on the best current UIFlow2 API result."""

import json
import re

from .originals import blob_path, lookup, valid_blob

PREFIX = "uiflow:examples:"
_COLLECTION = "uiflow2-docs"


def mark_common_inputs(db, pages):
    """An unchanged projection may retain its older commit after a full sync.

    Use only the source receipt, never examples, to identify a shared RST.
    Require the latest complete snapshot, two exact current asset IDs, one
    locale each, and the same file and input digest. No citation is rewritten.
    """
    eligible = {}
    for a in pages:
        a.pop("_shared_rst", None)
        if (
            a.get("role") == "api_reference"
            and a.get("locale") in {"zh_CN", "en"}
            and a.get("revision") == a.get("current_revision")
            and a.get("availability") == "available"
            and (a.get("path_in_repo") or "").endswith(".rst")
        ):
            eligible[a["asset_id"]] = a
    if not eligible:
        return
    groups = {}
    for key, value, snapshot, commit in db.execute(
        """SELECT k,v,h.id,h.source_rev FROM settings JOIN snapshots h
           ON h.rowid=(SELECT max(rowid) FROM snapshots WHERE collection=?)
           WHERE h.complete=1 AND k GLOB ?""",
        (_COLLECTION, PREFIX + "*"),
    ):
        page = eligible.get(key[len(PREFIX) :])
        if not page:
            continue
        try:
            record = json.loads(value)
            if (
                record["snapshot"] != snapshot
                or record["commit"] != commit
                or record["rst"] != page["path_in_repo"]
                or not re.fullmatch(r"[a-f0-9]{64}", record["sha256"])
            ):
                continue
            origin = (commit, record["rst"], record["sha256"])
        except (KeyError, TypeError, ValueError):
            continue
        groups.setdefault(origin, []).append(page)
    for origin, pair in groups.items():
        if (
            len(pair) == 2
            and {x["locale"] for x in pair} == {"zh_CN", "en"}
            and len({x.get("source_rev") for x in pair}) == 2
            and all(x.get("source_rev") for x in pair)
        ):
            for a in pair:
                a["_shared_rst"] = origin


def attach(store, db, user, result):
    """Never include navigation in ranking, model inputs or the method citation."""
    from .files import link

    if result.get("outcome") != "found" or not result["results"]:
        return
    first = result["results"][0]
    cite = first.get("citation", {})
    if cite.get("collection") != _COLLECTION or _COLLECTION not in user.allowed("files.read"):
        return
    show_path = bool(cite.get("path"))  # Same visibility as the API citation.
    row = db.execute(
        """SELECT v,h.id,h.source_rev FROM settings JOIN snapshots h
           ON h.rowid=(SELECT max(rowid) FROM snapshots WHERE collection=?)
           WHERE k=?""",
        (_COLLECTION, PREFIX + cite["asset_id"]),
    ).fetchone()
    if not row:
        return
    try:
        packet = json.loads(row[0])
        if packet["snapshot"] != row[1] or packet["commit"] != row[2]:
            return
        items = []
        for asset_id, path, checksum, line in packet["entries"]:
            asset = lookup(db, asset_id)
            if not asset or asset["collection"] != _COLLECTION:
                continue
            asset = store.serving_asset(asset)
            if (
                asset["revision"] != asset["current_revision"]
                or asset["availability"] != "available"
                or asset.get("role") != "example"
                or asset.get("source_review")
                or asset.get("distribution_notice") == "source_only"
                or asset["path"] != path
                or asset["sha256"] != checksum
                or not valid_blob(blob_path(store, checksum), checksum, asset["size_bytes"])
            ):
                continue
            keys = (
                "collection",
                "doc_id",
                "asset_id",
                "revision",
                "source_rev",
                "filename",
                "sha256",
                "size_bytes",
                "role",
                "availability",
            )
            file = {key: asset[key] for key in keys}
            if show_path:
                file["path"] = path
            items.append(dict(file, rst_line=line, links=link(asset_id)))
            if len(items) == 4:
                break
        if items:
            source = {"commit": packet["commit"], "sha256": packet["sha256"]}
            if show_path:
                source.update(repo="uiflow_micropython", path_in_repo=packet["rst"])
            first["topic_examples"] = {"scope": "topic_only", "source": source, "items": items}
    except (KeyError, ValueError, TypeError):
        # An invalid optional map must not become evidence or hide a valid API result.
        return
