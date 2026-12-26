"""Original PDF delivery must tolerate guide and handbook words inside actual filenames."""

import pytest

from kb import center, media
from kb.db import transaction
from kb.originals import publish, stage
from tests.test_product_pdf import META, ORIGINAL

REPORT = "9812ABC015-E1-4G (LTE Band 12) Test Report.pdf"
CERTIFICATE = "UNIT900E-PCIE_Example Carrier_Certificate_2021.pdf.pdf"
NAMES = (
    REPORT,
    "9812ABC015-E4-CE EMC Test Report.pdf",
    "A15安装使用指南.pdf",
    CERTIFICATE,
    "A15 使用手册 (Rev 3.2).PDF",
    "A15  使用手册 (Rev 3.2).PDF",
)


def add_pdf(store, db, name, doc, data=ORIGINAL, **meta):
    path = doc + "/" + name
    publish(
        db, media.MANUALS, doc, {**META, "path": path, **meta}, stage(store, path, data), expected=0
    )


@pytest.fixture
def library(store, key):
    collections = [center.HANDBOOK, center.INTERNAL, media.PRODUCTS, media.MANUALS]
    with store.connect() as db, transaction(db):
        db.executemany(
            "INSERT OR IGNORE INTO collections VALUES(?, 'sync', 1)", [(c,) for c in collections]
        )
        for i, name in enumerate(NAMES):
            add_pdf(store, db, name, "guide" + str(i))
    return key(
        scopes=["files.read", "search"],
        files_collections=collections,
        search_collections=collections,
    )


def ask(client, headers, q, **options):
    response = client.post("/api/v1/search", headers=headers, json={"q": q, **options})
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("name", NAMES)
def test_download_by_full_pdf_name(client, library, name):
    reply = ask(client, library, f"下载 {name} 原件")
    assert reply["retrieval"]["reason"] == "files", reply
    files = reply["files"]
    assert files["outcome"] == "found", files
    [row] = files["results"]
    assert row["filename"] == name
    assert client.get(row["links"]["original"], headers=library).content == ORIGINAL


def test_same_name_keeps_conflicts_grants_and_pagination(store, client, library, key):
    with store.connect() as db, transaction(db):
        add_pdf(store, db, REPORT, "second", ORIGINAL + b"%another\n", sku="K701")
    q = f"下载 {REPORT} 原件"
    files = ask(client, library, q, limit=1)["files"]
    assert files["outcome"] == "ambiguous" and files["total"] == 2
    more = ask(client, library, q, limit=1, cursor=files["next_cursor"])["files"]
    rows = files["results"] + more["results"]
    assert {r["sku"] for r in rows} == {"K700", "K701"}
    assert all(not r.get("links") for r in rows)
    assert ask(client, library, q, filters={"sku": "K701"})["files"]["outcome"] == "found"
    for conflict in ({"filename": CERTIFICATE}, {"sku": "K702"}, {"hardware_version": "2"}):
        assert not ask(client, library, q, filters=conflict)["files"]["results"]
    restricted = key(
        scopes=["files.read", "search"],
        files_collections=[media.PRODUCTS],
        search_collections=[media.MANUALS],
    )
    assert not ask(client, restricted, q, mode="files")["files"]["results"]
    assert not ask(client, restricted, q).get("files", {}).get("results")
    assert (
        client.post(
            "/api/v1/search",
            headers=restricted,
            json={"q": q, "mode": "files", "collections": [media.MANUALS]},
        ).status_code
        == 403
    )


def test_unknown_pdf_or_extra_conditions_cannot_relax_the_request(client, library):
    for q in (
        f"下载 错误/{CERTIFICATE} 原件",
        f"下载 {CERTIFICATE}.bak 原件",
        f"下载 {CERTIFICATE} 原件，版本 9.99",
        f"下载 {CERTIFICATE} 原件，SKU K888",
        f"下载 {CERTIFICATE} 和 unknown.pdf 原件",
        f"下载 {CERTIFICATE[:-4]} 原件",
    ):
        assert not ask(client, library, q, mode="files")["files"]["results"], q


def test_older_release_requires_history_or_an_explicit_version(store, client, library):
    name = "ABC (Rev B) Test Report.pdf"
    with store.connect() as db, transaction(db):
        add_pdf(store, db, name, "old", family="reports", version="1.2")
        add_pdf(store, db, name, "new", family="reports", version="2.0")
    q = f"下载 {name} 原件"
    [current] = ask(client, library, q)["files"]["results"]
    assert current["version"] == "2.0"
    assert not ask(client, library, q, filters={"version": "3.0"})["files"]["results"]
    [old] = ask(client, library, q, filters={"version": "1.2"})["files"]["results"]
    assert old["version"] == "1.2"
    history = ask(client, library, q, include_history=True)["files"]
    assert history["outcome"] == "ambiguous" and history["total"] == 2


def test_page_number_in_report_is_not_a_handbook_question(store, client, library, key, monkeypatch):
    from tests import test_product_pdf as fixture

    name = "Factory LTE (rev B) Test Report.pdf"
    monkeypatch.setitem(fixture.META, "path", "reports/" + name)
    monkeypatch.setitem(fixture.BASE, "filename", name)
    with store.connect() as db, transaction(db):
        fixture.pair(store, db, *fixture.pdf_text.encode(fixture.DIGEST, fixture.PAGES, [3]))
    fixture.run(store, once=True)
    q = "Please show page 3 of " + name
    answer = ask(client, library, q)
    assert answer["retrieval"]["reason"] == "pdf_pages"
    [item] = answer["results"]
    assert item["citation"]["page"] == 3 and item["citation"]["filename"] == name
    for options in ({"collections": [center.HANDBOOK]}, {"filters": {"source": center.HANDBOOK}}):
        assert ask(client, library, q, **options)["retrieval"]["reason"] == "handbook"
    assert ask(client, library, "嵌软 " + q)["retrieval"]["reason"] == "handbook"
    other = key(
        scopes=["search", "files.read"],
        files_collections=[media.MANUALS],
        search_collections=[media.PRODUCTS, center.HANDBOOK],
    )
    assert ask(client, other, q)["retrieval"]["reason"] == "handbook"


@pytest.mark.parametrize(
    "q",
    [
        "PoECAM-W PinMap.pdf 中，哪一页提到了“W5500 interface”？",
        "Unit PoE CAM-W 的引脚图哪一页标出了 W5500 interface 和 Blue LED？",
        "Which page in the SIM800 AT command manual gives the AT+CSMP test command?",
    ],
)
def test_pdf_page_question_beats_incidental_chip_or_test_hint(
    store, client, library, key, monkeypatch, q
):
    from tests import test_product_pdf as fixture
    from tests.handbook_fixture import hand

    if "SIM800" in q:
        name = "SIM800_Series_AT_Command_Manual_V1.09.pdf"
        page = "AT+CSMP = ?\nRange of values"
        monkeypatch.setitem(fixture.META, "product", "Module COMX GSM")
        monkeypatch.setitem(fixture.META, "subject", None)
        monkeypatch.setitem(fixture.META, "role", "manual")
    else:
        name = "PoECAM-W PinMap.pdf"
        page = "W5500 interface\nBlue LED"
        monkeypatch.setitem(fixture.META, "product", "Unit PoE CAM-W")
        monkeypatch.setitem(fixture.META, "subject", "Unit PoE CAM-W")
        monkeypatch.setitem(fixture.META, "role", "pinout")
    monkeypatch.setitem(fixture.META, "path", "parts/" + name)
    monkeypatch.setitem(fixture.BASE, "filename", name)
    with store.connect() as db:
        hand(store, db, "chip", 5, "W5500", b"# W5500\nSynthetic SPI\n", aliases=["W5500"])
        with transaction(db):
            fixture.pair(store, db, *fixture.pdf_text.encode(fixture.DIGEST, ["Cover", page], []))
    fixture.run(store, once=True)
    plain = ask(client, library, q, collections=[media.MANUALS])
    assert plain["retrieval"]["reason"] == "pdf_pages"
    [hit] = plain["results"]
    assert hit["citation"]["page"] == 2
    mixed = ask(client, library, q)
    assert mixed["retrieval"]["reason"] == "pdf_pages"
    assert mixed["results"] == plain["results"]
    for options in (
        {"collections": [center.HANDBOOK]},
        {"criteria": {}},
        {"filters": {"source": center.HANDBOOK}},
    ):
        assert ask(client, library, q, **options)["retrieval"]["reason"] == "handbook"
    assert ask(client, library, "嵌软 " + q)["retrieval"]["reason"] == "handbook"
    assert ask(client, library, "W5500 interface")["retrieval"]["reason"] == "handbook"
    other = key(
        scopes=["search", "files.read"],
        files_collections=[media.MANUALS],
        search_collections=[media.PRODUCTS, center.HANDBOOK],
    )
    assert ask(client, other, q)["retrieval"]["reason"] == "handbook"
