"""Optional local navigation on the best current UIFlow2 API result."""

import json

from .originals import blob_path, lookup, valid_blob

PREFIX = "uiflow:examples:"
_COLLECTION = "uiflow2-docs"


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
