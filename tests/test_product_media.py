"""Public attachment provenance, policy and changes to the frozen source."""

import json

import pytest
from fastapi import HTTPException

from ops import product_media as media
from ops import product_media_protocol as protocol
from ops.product_sync import Page

REV = "1" * 40
ROOT = "https://static-cdn.m5stack.com/resource/docs/"


def product(name, text, sku):
    return Page(
        path=f"static/zh_CN/core/{name}.md",
        product=name,
        series="Core",
        sku=sku,
        sha256=media.sha(text.encode()),
    )


def bundle(tmp_path, *items):
    folder = tmp_path / "product-source"
    pages = []
    for name, text, sku in items:
        p = product(name, text, sku)
        pages.append(p.model_dump())
        dest = folder / "pages" / p.path
        dest.parent.mkdir(exist_ok=True, parents=True)
        dest.write_bytes(text.encode())
    spec = {
        "format": "products-v1",
        "target": REV,
        "parents": [],
        "catalog_sha256": "0" * 64,
        "pages": pages,
        "skipped": {},
    }
    (folder / "products.json").write_bytes(media.encoded(spec))
    return folder


def test_offsets_components_references_and_duplicate_bindings(tmp_path):
    text = "\r\n".join(
        (
            "# Panel",
            "<PictureViewer>",
            '<img alt="正面" src="./a%20b.JPG"/><img src="./a%20b.JPG">',
            "</PictureViewer>",
            "## 原理图",
            "<SchViewer>",
            "[下载](<../schematic/A(1).PDF>)",
            "</SchViewer>",
            "## 机械尺寸",
            f'![外形]({ROOT}a(2).png "detail")',
            "## 引脚图",
            "![PIN][info]",
            "![PIN][info]",
            "[info]: /zh_CN/images/pin.png",
            "## 数据手册",
            f"参考 <{ROOT}bar%2EPdF>",
            "## 教程",
            '<img srcset="thumb.jpg 1x, big.jpg 2x" title="example">',
        )
    )
    source = bundle(tmp_path, ("Panel", text, "K1 / K2"))
    d = media.inventory(source)
    assert d == media.inventory(source)
    rows = d["entries"]
    assert [r["line"] for r in rows] == [3, 3, 7, 10, 12, 13, 16, 18, 18]
    assert [r["role"] for r in rows] == [
        "gallery",
        "gallery",
        "schematic",
        "dimension",
        "pinout",
        "pinout",
        "datasheet",
        "tutorial",
        "tutorial",
    ]
    assert rows[0]["column"] == text.splitlines()[2].index("./a") + 1
    assert rows[0]["label"] == "正面"
    assert rows[0]["filename"] == "a b.JPG"
    assert rows[0]["url"] == rows[1]["url"] == "/zh_CN/core/a%20b.JPG"
    assert rows[2]["url"] == "/zh_CN/schematic/A%281%29.PDF"
    assert rows[3]["url"] == ROOT + "a(2).png"
    assert rows[5]["url"] == rows[4]["url"] == "/zh_CN/images/pin.png"
    assert rows[6]["kind"] == "pdf"
    assert all(
        x["sku"] == "K1 / K2"
        and x["source_rev"] == REV
        and x["page_sha256"] == media.sha(text.encode())
        for x in rows
    )
    assert media.describe(d)["unique_urls"] == 7
    (source / "pages" / rows[0]["path"]).write_text(text + "new")
    with pytest.raises(HTTPException, match="digest mismatch"):
        media.inventory(source)


def test_skip_hidden_markup_and_strip_sensitive_references():
    text = "\n".join(
        (
            f"<!-- ![ignore]({ROOT}a.png) -->",
            f"<style>{ROOT}hidden.png</style>",
            f'<script src="{ROOT}hidden.png">0</script>',
            "~~~",
            f"[test]({ROOT}ignored.pdf)",
            "~~~",
            f"`![x]({ROOT}hidden.png)`",
            f"![label]({ROOT}file.jpg?signature=discard)",
            f"![token=discard]({ROOT}image.png)",
        )
    )
    rows = list(media.extract(product("Test", text, "K1"), REV, text))
    assert len(rows) == 2
    assert (
        rows[0]["status"] == "blocked"
        and rows[0]["url"] == rows[0]["filename"] == rows[0]["label"] == ""
    )
    assert rows[1]["label"] == "image.png" and b"discard" not in media.encoded(rows)


@pytest.mark.parametrize(
    "href",
    (
        ROOT + "x.png?download=true",
        ROOT + "x.png#local",
        ROOT + "%252F.png",
        ROOT + "%2e%2e/other.png",
        ROOT + "%2Fother.png",
        ROOT + "%0aother.png",
        ROOT + "a//b.png",
        ROOT + "x.svg",
        "//static-cdn.m5stack.com/resource/docs/a.pdf",
        "http://static-cdn.m5stack.com/resource/docs/a.pdf",
        "https://user@static-cdn.m5stack.com/resource/docs/a.pdf",
        "https://static-cdn.m5stack.com:8443/resource/docs/a.pdf",
        "https://static-cdn.m5stack.com/assets/other.png",
        "https://static-cdn.m5stack.com.invalid/resource/docs/a.pdf",
        "https://unreviewed.invalid/x.jpg",
        "https://[::1]/a.jpg",
        "https://github.com/unreviewed/M5-Schematic/blob/main/mine.pdf",
        "https://raw.githubusercontent.com/m5stack/M5Unit-PbHub/main/not-reviewed.pdf",
        "https://www.ti.com/lit/ds/symlink/unreviewed.pdf",
        "../../unrelated/key.png",
        ".hidden/a.jpg",
        "/zh_CN/.git/key.pdf",
    ),
)
def test_fail_closed_on_credentials_other_origins_and_unsafe_paths(href):
    candidate = media.address(href, "static/zh_CN/core/Test.md")
    assert candidate is not None and candidate["status"] == "blocked"
    assert not candidate["url"] and not candidate["filename"]


def test_vendor_and_github_allowlist():
    for href in (
        *media.EXTERNAL,
        media.RAW_GITHUB,
        "https://github.com/m5stack/M5-Schematic/blob/main/PUBLIC.pdf",
    ):
        assert media.address(href, "static/zh_CN/core/Test.md")["url"] == href
    assert media.address(ROOT + "package.zip", "static/zh_CN/core/Test.md") is None


def test_protocol_supplement_links_only_reached_pages(tmp_path, monkeypatch):
    src = '<MarkdownPreview src="/zh_CN/protocol/T1/UART" />'
    bad = '<MarkdownPreview src="/zh_CN/protocol/../private" />'
    products = bundle(
        tmp_path,
        ("A", "# A\n" + bad + "\n" + src + "\n<!--" + src + "-->", "K1"),
        ("B", "# B\n" + src.replace('UART"', 'UART.md"'), "K2"),
    )
    protocol_path = "static/zh_CN/protocol/T1/UART.md"
    data = b"# UART instructions\n[PDF](file.pdf)"
    calls = []

    def read(repo, rev, path, limit):
        calls.append((rev, path))
        return data

    monkeypatch.setattr(protocol, "read_git", read)
    out = tmp_path / "protocol"
    result = protocol.prepare(products, tmp_path, out)
    assert calls == [(REV, protocol_path)]
    assert result["references"] == 2 and result["pages"] == 1
    spec = json.loads((out / "products.json").read_bytes())
    assert [row["line"] for row in spec["references"]] == [3, 2]
    assert all(row["protocol_sha256"] == media.sha(data) for row in spec["references"])
    assert (out / "pages" / protocol_path).read_bytes() == data
    d = media.inventory(out, products)
    assert d["products_sha256"] == result["protocol_sha256"]
    row = d["entries"][0]
    assert row["product"] == "UART instructions" and row["sku"] == "K1 / K2"
    assert row["url"] == "/zh_CN/protocol/T1/file.pdf"
    spec["references"][0]["sku"] = "extra"
    (out / "products.json").write_bytes(media.encoded(spec))
    with pytest.raises(ValueError, match="disagrees"):
        media.inventory(out, products)
