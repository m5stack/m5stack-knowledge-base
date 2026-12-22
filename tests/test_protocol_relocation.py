"""Moving a product link into an embedded protocol must preserve the original identity."""

import pytest
from fastapi import HTTPException

from kb import worker
from ops import media_sync
from ops.media_bundle import IMAGES, PDFS, PRODUCTS, PROTOCOLS
from tests import test_media_sync as media
from tests.test_media_withdrawal_scope import operator_withdraw


def release(
    store,
    tmp_path,
    monkeypatch,
    collection,
    *,
    version="1",
    protocol=None,
    other="",
    raw=None,
    name=None,
    host="## 通信协议",
    direct=False,
):
    is_image = collection == IMAGES
    name = name or ("board.png" if is_image else "commands.pdf")
    raw = raw or (media.png() if is_image else media.pdf("Instructions"))
    link = ("!" if is_image else "") + f"[Operation](/zh_CN/core/{name})\n"
    doc = f"# Board\nAn example controller.\n{host}\n"
    attached = protocol is not None
    if attached:
        monkeypatch.setattr(
            media, "PROTOCOL", (protocol + "Supported commands.\n" + link + link).encode()
        )
    doc += (link if not attached or direct else "") + (media.EMBED if attached else "")
    folder = media.bundle(tmp_path, monkeypatch, doc, other or "# Tool\nTest unit.\n", rev=version)
    media.sync_products(store, folder)
    media.pack(folder, {name: raw} if not attached or direct else {})
    if attached:
        media.pack(folder, {name: raw}, part="protocol-media")
    if version == "1":
        media.apply(store, folder)
        worker.run(store, once=True)
    return folder


@pytest.mark.parametrize("collection", [PDFS, IMAGES])
def test_embedded_link_keeps_path_and_identity_across_replay(
    store, admin, tmp_path, monkeypatch, collection
):
    release(store, tmp_path, monkeypatch, collection)
    (first,) = media.current(store, collection)
    assert first["media"]["context"] == "protocol_section"
    folder = release(store, tmp_path, monkeypatch, collection, version="2", protocol="# UART\n")
    preview = media_sync.refresh(store, folder)
    assert preview["blocked"] == []
    (ch,) = [r for r in preview["changes"] if r["collection"] == collection]
    assert ch["action"] == "metadata" and ch["previous_sha256"] == ch["sha256"] == first["sha256"]
    assert ch["protocol_parent"] == first["evidence_path"]
    assert media.apply(store, folder)["published"] == 2
    worker.run(store, once=True)
    (second,) = media.current(store, collection)
    (protocol,) = media.current(store, PROTOCOLS)
    assert second["revision"] == 2 and second["evidence_line"] == 3
    for key in ("doc_id", "doc_key", "path", "sha256", "sku"):
        assert first[key] == second[key]
    assert second["media"]["link_sha256"] == first["media"]["link_sha256"]
    assert (
        second["evidence_collection"] == PROTOCOLS and second["evidence_sha256"] == protocol["sha256"]
    )
    assert (
        protocol["evidence_collection"] == PRODUCTS
        and protocol["evidence_path"] == first["evidence_path"]
    )
    assert media.apply(store, folder)["published"] == 0


@pytest.mark.parametrize(
    "case", ["other-owner", "different-link", "changed-bytes", "unrelated-section"]
)
def test_relocation_rejects_ambiguous_or_changed_file(store, admin, tmp_path, monkeypatch, case):
    release(
        store,
        tmp_path,
        monkeypatch,
        PDFS,
        host="## 使用手册" if case == "unrelated-section" else "## 通信协议",
    )
    (before,) = media.current(store, PDFS)
    folder = release(
        store,
        tmp_path,
        monkeypatch,
        PDFS,
        version="2",
        protocol="# UART\n",
        other=media.EMBED if case == "other-owner" else "",
        raw=media.pdf("Changed") if case == "changed-bytes" else None,
        name="link2.pdf" if case == "different-link" else None,
    )
    r = media_sync.refresh(store, folder)
    assert not r["preview_sha256"] and r["blocked"]
    assert r["blocked"][0]["reason"] in ("review_removed_link", "review_removed_source")
    assert media.current(store, PDFS) == [before]


def test_withdrawn_link_cannot_reappear_in_embedded_document(store, admin, tmp_path, monkeypatch):
    release(store, tmp_path, monkeypatch, PDFS)
    (before,) = media.current(store, PDFS)
    operator_withdraw(store, before)
    folder = release(store, tmp_path, monkeypatch, PDFS, version="2", protocol="# UART\n")
    r = media_sync.refresh(store, folder)
    assert not r["preview_sha256"] and [b["reason"] for b in r["blocked"]] == ["withdrawn"]
    assert not media.current(store, PDFS)


def test_new_protocol_and_still_direct_reference_need_review(store, admin, tmp_path, monkeypatch):
    release(store, tmp_path, monkeypatch, PDFS)
    (before,) = media.current(store, PDFS)
    folder = release(store, tmp_path, monkeypatch, PDFS, version="2", protocol="# UART\n", direct=True)
    with pytest.raises(HTTPException, match="Review simultaneous protocol and direct links"):
        media_sync.refresh(store, folder)
    assert media.current(store, PDFS) == [before]
