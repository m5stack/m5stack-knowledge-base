"""An inline example is not an HTML block. Real code and comments stay hidden."""

from types import SimpleNamespace

import pytest

from ops.product_media import _masked, extract, sha

BASE = "https://m5stack.oss-cn-shenzhen.aliyuncs.com/resource/docs/qa/"
PUBLIC = BASE + "guide.pdf"
HIDDEN = BASE + "example.png"


def attachments(text):
    page = SimpleNamespace(
        path="static/zh_CN/unit/example.md",
        product="Example",
        series="unit",
        sku="Q1",
        sha256=sha(text.encode()),
    )
    masked = _masked(text)
    assert len(masked) == len(text)
    for i, c in enumerate(text):
        if c in "\r\n":
            assert masked[i] == c
    return list(extract(page, "a" * 40, text))


@pytest.mark.parametrize("tag", ["code rate", "PRE", "script type='text/plain'", "Style"])
@pytest.mark.parametrize("ticks", ["`", "``"])
def test_literal_html_does_not_swallow_later_sources(tag, ticks):
    example = f"{ticks}value = <{tag}> {HIDDEN}{ticks}"
    first = f"| `?` | {example} | [手册]({PUBLIC}) |"
    final = f"- [手册]({PUBLIC})"
    text = f"{first}\r\n\r\n## 版本\r\n{final}\r\n"
    rows = attachments(text)
    assert [(row["line"], row["column"], row["url"]) for row in rows] == [
        (1, first.index(PUBLIC) + 1, PUBLIC),
        (4, final.index(PUBLIC) + 1, PUBLIC),
    ]
    assert all(row["page_sha256"] == sha(text.encode()) for row in rows)
    assert all(row["status"] == "pending" and row["role"] == "manual" for row in rows)


@pytest.mark.parametrize("tag", ["code", "pre", "script", "style"])
def test_real_blocks_keep_precedence_over_inner_backticks(tag):
    text = (
        f"`one` <{tag} class='x'> `two`\n{HIDDEN}\n</{tag}>\n"
        f"<!-- `<code rate>` {HIDDEN} -->\n"
        f"```md\n`<code rate>`\n{HIDDEN}\n```\n"
        f"[visible]({PUBLIC})"
    )
    assert [r["url"] for r in attachments(text)] == [PUBLIC]


@pytest.mark.parametrize(
    "opening",
    [
        "`one` <code> `two`",
        "<style>",
        "<pre> `<code rate>`",
        "<script>",
        "`<code>",
        "``<code>`",
        r"\`<code>`",
        "<!-- `<code rate>`",
        "`<!--`",
    ],
)
def test_unclosed_blocks_and_ambiguous_literals_fail_closed(opening):
    assert attachments(f"{opening}\n{HIDDEN}") == []


def test_literal_does_not_end_fence_or_authorize_a_new_domain():
    fenced = f"~~~markdown\n~~~ `<code rate>`\n{HIDDEN}\n~~~\n"
    text = fenced + "`<code rate>` [example](https://example.org/manual.pdf)"
    (row,) = attachments(text)
    assert row["status"] == "blocked"
    assert row["reason"] == "unapproved_source"
    assert not row["url"]
