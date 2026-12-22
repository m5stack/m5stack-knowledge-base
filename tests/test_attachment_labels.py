"""Words printed on one product page establish a label, never compatibility."""

import pytest

from kb import attachment_labels as labels
from kb import catalog, media
from kb.app import create_app
from kb.files import FileQuery
from tests import test_media_sync as fixtures
from tests.test_lan import HOST, session
from tests.test_linked_attachments import choose, row
from tests.test_unified import ask

Q = "请给我 Unit RollerCAN 页面上标题含 CAN 的协议 PDF。"


def protocol(title="Unit RollerCAN-CAN Protocol PDF", **kw):
    base = row(
        product="Unit RollerCAN",
        collection=media.PDFS,
        kind="product_pdf",
        role="manual",
        media={"label": title, "context": "protocol_section"},
    )
    return base | kw


def match(*rows, q=Q, **opts):
    query = FileQuery(q=q, **opts)
    resolver = labels.request(q)
    assert resolver
    return resolver.select(catalog.CatalogView(list(rows)), query)


@pytest.mark.parametrize(
    "q",
    [
        Q,
        "Send the protocol PDF labeled CAN on the Unit RollerCAN product page.",
        "Unit RollerCAN の製品ページにある CAN 表記の通信仕様書をください。",
    ],
)
def test_printed_bus_and_owner_are_independent(q):
    right = protocol()
    wrong = protocol(
        "Unit RollerCAN-I2C 用户手册 PDF", asset_id="wrong", filename="CAN.pdf", subject="CAN"
    )
    result = match(wrong, right, q=q)
    assert result["match_scope"] == "attachment_label" and result["review_required"]
    assert result["results"] == [right]
    assert not match(wrong, q=q)["results"]


@pytest.mark.parametrize(
    "title", ["CANXL", "CAN+", "CAN/I2C", "SCAN", "RollerCAN", "CAN.1", "CAN2", "CANFD", "Candy"]
)
def test_no_partial_title_match(title):
    assert not match(protocol(title))["results"]


@pytest.mark.parametrize(
    "opts",
    [
        {"filters": {"sku": "X71"}},
        {"filters": {"product": "Unit RollerCAN Plus"}},
        {"filters": {"filename": "other.pdf"}},
        {"filters": {"asset_id": "wrong"}},
        {"filters": {"ext": "png"}},
        {"include_history": True},
        {"collections": [media.IMAGES]},
        {"evidence_collections": [media.PDFS]},
    ],
)
def test_additional_limits(opts):
    assert not match(protocol(), **opts)["results"]


@pytest.mark.parametrize(
    "edit",
    [
        {"media": {"label": "CAN Protocol"}},
        {"media": {"label": "CAN", "context": "protocol_section", "legacy": True}},
        {"role": "dimension"},
        {"source": "other"},
        {"availability": "reference_only"},
        {"sha256": None},
        {"evidence_collection": "other"},
    ],
)
def test_unrelated_and_unverified_attachments_never_supply_a_protocol(edit):
    assert not match(protocol(**edit))["results"]


def test_no_unmentioned_revisions_or_ambiguous_selection():
    a, b = protocol(), protocol("CAN 用户手册 PDF", asset_id="b", path="other.pdf", evidence_line=3)
    assert match(a, b)["outcome"] == "ambiguous"
    assert match(a, b, selection="list")["results"] == [b, a]
    assert match(a, b, filters={"asset_id": "b"})["results"] == [b]
    for suffix in (" Plus", " V1.0", "A", " with Atom", " / Unit Sky7"):
        assert not match(a, q=Q.replace("RollerCAN", "RollerCAN" + suffix))["results"]


def test_other_page_labels_and_formats():
    base = "请给我 Unit Sky7 产品页面上标题含 "
    assert match(row(label="UART Controller"), q=base + "UART 的数据手册 PDF")["results"]
    assert match(row(label="Controller USB"), q=base + "USB 的数据手册")["results"]
    assert not match(row(label="Controller USB3"), q=base + "USB 的数据手册")["results"]
    assert match(row(label="RS-485"), q=base + "RS485 的数据手册")["results"]
    assert match(row(label="I²C"), q=base + "I2C 的数据手册")["results"]
    img = row(label="Knob-I2C", collection=media.IMAGES, kind="image", role="illustration", ext="jpg")
    assert match(img, q=base + "I2C 的插图")["results"] == [img]
    assert not match(img | {"role": "gallery"}, q=base + "I2C 的插图")["results"]
    schematic = row(
        label="Unit RS485-ISO", collection=media.DRAWINGS, kind="schematic_pdf", role="module"
    )
    assert match(schematic, q=base + "RS-485 的原理图")["results"]
    assert not match(schematic | {"role": "block_diagram"}, q=base + "RS-485 的原理图")["results"]
    for request in (
        base + "UART 的数据手册，还要 SPI",
        "Unit Sky7 有 CAN 吗？",
        "Unit Sky7 的 CAN 参数",
    ):
        assert not labels.request(request)


def test_register_table_is_not_a_datasheet():
    actual = row(label="AXP192 datasheet")
    table = row(label="AXP192 寄存器", asset_id="b", path="reg.pdf")
    for q in (
        "I need the AXP192 datasheet linked under Unit Sky7.",
        "Unit Sky7 の製品ページにある AXP192 のデータシートをください。",
    ):
        assert choose([actual, table], q)["results"] == [actual]
        assert not choose([table], q)


def test_printed_link_on_shared_page_is_required(store, admin, tmp_path, monkeypatch):
    text = "# Point\n## 数据手册\n[UART Controller](Chip7.PDF)\n"
    directory = fixtures.bundle(tmp_path, monkeypatch, text, text.replace("Point", "Tool"))
    fixtures.sync_products(store, directory)
    target = fixtures.pdf("UART")
    fixtures.pack(directory, {"Chip7.PDF": target})
    fixtures.apply(store, directory)
    monkeypatch.setenv("KB_LAN_NETWORKS", "127.0.0.1/32")
    monkeypatch.setenv("KB_LAN_HOSTS", HOST)
    monkeypatch.setenv("KB_LAN_COLLECTIONS", f"{media.PRODUCTS},{media.MANUALS}")
    with session(create_app(store)) as http:
        q = "Send the datasheet labeled UART on the Point product page."
        result = ask(http, q=q)["files"]
        assert result["outcome"] == "found"
        [item] = result["results"]
        assert http.get(item["links"]["original"]).content == target
        assert item["source_citation"]["sha256"] == fixtures.sha(text.encode())
        [source] = item["source_citations"]
        assert source["product"] == "Point"
        [asset] = fixtures.current(store, media.MANUALS)
        assert not labels.bound_label(
            store, asset | {"media": {"label": "CAN"}}, item["source_citation"]
        )
        assert not labels.bound_label(store, asset, item["source_citation"] | {"line_start": 1})
        assert not labels.bound_label(store, asset, item["source_citation"] | {"sha256": "0" * 64})
        for text_query in [q.replace("UART", "CAN"), q.replace("Point", "Point2")]:
            assert not ask(http, q=text_query, mode="files")["files"]["results"]
        assert not ask(http, q=q, evidence_collections=[media.MANUALS])["files"]["results"]
        for owner in ("Point", "Tool"):
            lookup = {"filters": {"product": owner}, "collections": [media.MANUALS], "mode": "files"}
            [scoped] = ask(http, **lookup, evidence_collections=[media.MANUALS])["files"]["results"]
            assert scoped["asset_id"] == item["asset_id"]
            assert not set(scoped) & {
                "source_citation",
                "source_citations",
                "evidence_path",
                "evidence_line",
            }
            [plain] = ask(http, **lookup)["files"]["results"]
            assert plain["source_citations"][0]["product"] == owner
