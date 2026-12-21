"""A procedural excerpt keeps its original evidence and only adds a complete shell example."""

import sqlite3
from contextlib import closing

import pytest

from kb import center_evidence, center_search, knowledge, parsers, titles


@pytest.fixture
def index():
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        knowledge.init_index(db)
        yield db


def add(db, body, *, revision=1):
    asset = {
        "asset_id": f"copy-{revision}",
        "doc_id": "guide",
        "collection": "docs-center",
        "revision": revision,
        "family": "guide",
        "title": "Orchard setup",
        "locale": "en",
        "path": "en/guide/orchard.md",
    }
    parsed = parsers.parse(asset, body.encode())
    knowledge.publish(db, asset, parsed)
    return asset


def resolve(db, prompt, rest, q, *, heading="Workspace", broken=None):
    raw = f"# {heading}\n\n{prompt}\n{rest}"
    asset = add(db, raw)
    row = {
        "type": "passage",
        "heading": heading,
        "snippet": prompt,
        "review_required": True,
        "score": 1.0,
        "scores": {"body": 1.0},
        "citation": knowledge._citation(asset, 3, 3),
    }
    if broken:
        db.execute(broken)
    return row, center_evidence.complete(db, row, q)


@pytest.mark.parametrize(
    "prompt,question,language,commands",
    [
        ("2. Prepare the workspace.", "How do I prepare the workspace?", "sh", "mkdir kit\ncd kit"),
        (
            "3. 在项目目录中添加组件。",
            "怎么在项目中添加组件？",
            "bash",
            "cd client\nbuild.py add extension",
        ),
        ("ファイルを確認します：", "何を実行すればいいですか？", "shell", "inspect-file sample"),
    ],
)
def test_quote_whole_shell_step(index, prompt, question, language, commands):
    block = f"\n~~~{language}\n{commands}\n~~~\n\n3. Next task."
    before, result = resolve(index, prompt, block, question)
    assert result["snippet"] == prompt + "\n\n\n" + commands
    assert result["citation"] == {**before["citation"], "line_end": 6 + commands.count("\n")}
    assert result["review_required"] and result["heading"] == before["heading"]
    assert "score" not in result and "scores" not in result
    titles.score(index, question, [result], knowledge._tokens)
    assert set(result["scores"]) == {"title", "content"}


@pytest.mark.parametrize(
    "rest",
    [
        "<!-- intervening comment -->\n~~~bash\nmake check\n~~~",
        "![figure](setup.png)\n~~~bash\nmake check\n~~~",
        "\n\n~~~bash\nmake check\n~~~",
        "\n## Other\n~~~bash\nmake check\n~~~",
        "\n~~~text\nmake check\n~~~",
        "\n~~~python\nmake check\n~~~",
        "\n~~~bash\nmake check",
        "\n~~~bash\nmake check\n\nmake again\n~~~",
        "\n~~~bash\nmake check\nsuccess\n~~~",
        "\n~~~bash\npermission denied\n~~~",
        "\n~~~bash\nmake check\n" + "x" * 410 + "\n~~~",
        "\n~~~bash\nmake " + "x" * 380 + "\n~~~",
        "\n~~~bash\npython sample --token VALUE\n~~~",
        "\n~~~bash\ngit clone https://example.invalid/source\n~~~",
        "\n~~~bash\nrm -rf ./example\n~~~",
    ],
)
def test_no_implicit_shell_through_gaps_or_unusable_blocks(index, rest):
    before, result = resolve(index, "2. Prepare workspace.", rest, "How do I prepare workspace?")
    assert result == before


@pytest.mark.parametrize(
    "broken",
    [
        "DELETE FROM extracted",
        "UPDATE extracted SET parser='older'",
        "UPDATE chunks SET snippet='make something' WHERE line_start=6",
        "UPDATE chunks SET heading='Other' WHERE line_start=6",
    ],
)
def test_no_append_from_unverified_chunk(index, broken):
    before, result = resolve(
        index,
        "2. Build a workspace.",
        "\n~~~sh\nmake check\n~~~",
        "How do I prepare the workspace?",
        broken=broken,
    )
    assert result == before


def test_search_only_extends_authorized_revision(index):
    doc = "# Orchard setup\n\n2. Prepare the workspace.\n\n~~~sh\nmake {arg}\n~~~"
    add(index, doc.format(arg="previous"))
    current = add(index, doc.format(arg="current"), revision=2)
    q = "How do I prepare the Orchard workspace?"
    assert not center_search.search(index, [], q, 1)["results"]
    result = center_search.search(index, [current], q, 1)
    assert result["total"] == 1
    (row,) = result["results"]
    assert row["snippet"] == "2. Prepare the workspace.\n\n\nmake current"
    assert row["citation"] == knowledge._citation(current, 3, 6)


@pytest.mark.parametrize(
    "tail",
    [
        "\n~~~bash\nnetworkkey example\n~~~",
        "\n~~~sh\nmake check | sh\n~~~",
        "\n~~~sh\nmake check && make clean\n~~~",
        "\n~~~sh\nmake check\n~~~~\n",
    ],
)
def test_keep_fences_and_content_separate(index, tail):
    before, result = resolve(index, "2. Prepare workspace.", tail, "How to prepare workspace?")
    assert result == before


def test_only_one_shell_block(index):
    tail = "\n~~~sh\nmake check\n~~~\n\n~~~bash\nmake again\n~~~"
    before, result = resolve(index, "2. Prepare workspace.", tail, "How to prepare workspace?")
    assert result["snippet"] == before["snippet"] + "\n\n\nmake check"


def test_how_to_does_not_open_parameter_table_path(index):
    before, result = resolve(
        index,
        "1. Configure the client.",
        "\n| Key | Value |\n| --- | --- |\n| A | 1 |",
        "How do I configure the client parameters?",
    )
    assert result == before


def test_exact_size_boundary(index):
    prompt = "2. Prepare workspace."
    command = "make ".ljust(parsers.MAX_SNIPPET - len(prompt) - 3, "x")
    before, result = resolve(
        index, prompt, f"\n~~~sh\n{command}\n~~~", "How do I prepare the workspace?"
    )
    assert len(result["snippet"]) == parsers.MAX_SNIPPET
    assert result["snippet"] == before["snippet"] + "\n\n\n" + command


@pytest.mark.parametrize(
    "question,heading",
    [("What is a workspace?", "Workspace"), ("How do I build on Linux?", "For Windows")],
)
def test_no_implicit_shell_for_unrelated_requests(index, question, heading):
    before, result = resolve(
        index,
        "2. Prepare the workspace.",
        "\n~~~sh\nmake check\n~~~",
        question,
        heading=heading,
    )
    assert result == before
