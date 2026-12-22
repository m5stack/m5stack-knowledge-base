"""No external Git, web requests, model or device required for this synthetic publication."""

import hashlib
import json

import pytest
from fastapi import HTTPException

from kb import worker
from kb.client.fetch_original import Failure, metadata
from kb.client.query import content, evidence, parse, topic_examples
from kb.db import advance, canonical, transaction
from kb.recovery import backup, restore
from ops import uiflow_navigation as nav
from ops import uiflow_source as source
from ops import uiflow_sync as sync

RST = "docs/source/unit/probe.rst"
SCRIPT = "examples/unit/probe/read_example.py"
PROJECT = SCRIPT[:-3] + ".m5f2"
BODY = f"""Probe
=====

Open |read_example.m5f2|.

.. literalinclude:: ../../../{SCRIPT}

.. autoclass:: unit.probe.Probe

    .. py:method:: readInt()

        Take a measurement.
"""
MD = "# Probe\n\n## `Probe`\n\n### `readInt()`\n\nTake a measurement.\n"
A, B, C = ("a" * 40, "b" * 40, "c" * 40)
ASK = {"q": "UIFlow2 Probe.readInt", "retrieval": "local", "limit": 1}


@pytest.fixture
def release(tmp_path, monkeypatch):
    inputs = {
        RST: BODY.encode(),
        source.SKILL + "/unit/probe.md": MD.encode(),
        SCRIPT: b"print(1)\n",
        PROJECT: b'{"type":"demo","version":"2","components":[],"blockly":"<block/>"}',
    }
    for name, (path, _) in source.NOTICES.items():
        inputs[path] = ("Example license " + name).encode()
        monkeypatch.setitem(source.NOTICES, name, (path, hashlib.sha256(inputs[path]).hexdigest()))

    def make(name, target=A, parent=None, *, enable=True, changes=None):
        files = {**inputs, **(changes or {})}
        monkeypatch.setattr(source, "_inputs", lambda *args: {k: v for k, v in files.items() if v})
        folder = tmp_path / name
        source.prepare(
            folder, tmp_path / "repo", target, [parent] if parent else [], topic_examples=enable
        )
        return folder

    return make


def apply(store, folder, **kwargs):
    report = sync.refresh(store, folder)
    assert not report["blocked"]
    return sync.refresh(store, folder, expected=report["preview_sha256"], **kwargs)


def allow(store, client, key):
    with store.connect() as db, transaction(db):
        db.execute("UPDATE collections SET show_path=1 WHERE id=?", (source.COLLECTION,))
        advance(db)
    client.headers.update(
        key(
            scopes=["search", "files.read"],
            search_collections=[source.COLLECTION],
            files_collections=[source.COLLECTION],
        )
    )


def answer(client, **kwargs):
    args = {**ASK, **kwargs}
    reply = client.post("/api/v1/search", json=args).raise_for_status().json()
    assert reply == metadata(client, True, "search", args)
    assert reply["outcome"] == "found"
    return reply["results"][0]


def test_same_commit_navigation_is_optional_atomic_and_replayable(
    release, store, client, key, tmp_path
):
    allow(store, client, key)
    old = release("plain", enable=False)
    new = release("with-links")
    assert "topic_examples" not in json.loads((old / "uiflow.json").read_bytes())
    assert source.load_bundle(old).pages == source.load_bundle(new).pages
    apply(store, old)
    worker.run(store, once=True)
    before = answer(client)
    assert "topic_examples" not in before
    backup(store, tmp_path / "prior")
    preview = sync.refresh(store, new)
    assert preview["topic_examples_changed"] and not preview["changes"]
    report = apply(store, new)
    assert report["snapshot_changed"] and not report["published"]
    assert not apply(store, new)["snapshot_changed"]
    with pytest.raises(HTTPException, match="stale"):
        sync.refresh(store, new, expected=preview["preview_sha256"])
    with pytest.raises(HTTPException, match="snapshots changed"):
        restore(store, tmp_path / "prior", tmp_path / "restored")
    row = answer(client)
    assert evidence(row) == evidence(before)
    card = row.pop("topic_examples")
    assert row == before and card["scope"] == "topic_only"
    assert card["source"] == {
        "repo": source.REPO,
        "commit": A,
        "path_in_repo": RST,
        "sha256": hashlib.sha256(BODY.encode()).hexdigest(),
    }
    assert [(r["path"], r["rst_line"]) for r in card["items"]] == [(SCRIPT, 6), (PROJECT, 4)]
    for record in card["items"]:
        got = client.get(record["links"]["original"]).raise_for_status().content
        assert hashlib.sha256(got).hexdigest() == record["sha256"]
        detail = metadata(client, True, "get_original_file", {"asset_id": record["asset_id"]})
        assert all(detail[k] == v for k, v in record.items() if k != "rst_line")
    assert apply(store, old)["topic_examples_changed"]
    assert "topic_examples" not in answer(client)


def test_current_authority_paths_and_originals_only(release, store, client, key):
    folder = release("current")
    apply(store, folder)
    worker.run(store, once=True)
    allow(store, client, key)
    assert "topic_examples" not in answer(client, include_history=True)
    current = answer(client)["topic_examples"]
    with store.connect() as db, transaction(db):
        db.execute(
            "UPDATE documents SET deleted_at='held' WHERE doc_id=?", (current["items"][1]["doc_id"],)
        )
        advance(db)
    assert [v["path"] for v in answer(client)["topic_examples"]["items"]] == [SCRIPT]
    with store.connect() as db, transaction(db):
        db.execute("UPDATE collections SET show_path=0 WHERE id=?", (source.COLLECTION,))
        advance(db)
    hidden = answer(client)["topic_examples"]
    assert len(hidden["items"]) == 1
    file = hidden["items"][0]
    assert file["filename"] == "read_example.py"
    assert file["availability"] == "available" and file["role"] == "example"
    assert file["size_bytes"] == len(b"print(1)\n")
    assert set(hidden["source"]) == {"commit", "sha256"}
    assert "path" not in file and RST not in str(hidden) and SCRIPT not in str(hidden)
    assert client.get(file["links"]["original"]).content == b"print(1)\n"
    allow(store, client, key)
    client.headers.update(
        key(
            scopes=["search", "files.read"],
            search_collections=[source.COLLECTION],
            files_collections=["products-docs"],
        )
    )
    assert "topic_examples" not in answer(client)
    client.headers.update(key(scopes=["search"], search_collections=[source.COLLECTION]))
    assert "topic_examples" not in answer(client)
    allow(store, client, key)
    sha = current["items"][0]["sha256"]
    (store.root / "sources" / sha[:2] / sha).unlink()
    assert "topic_examples" not in answer(client)


def test_query_client_passes_only_authorized_file_pins_separate_from_evidence(
    release, store, client, key
):
    apply(store, release("cli"))
    worker.run(store, once=True)
    allow(store, client, key)
    row = answer(client)
    nav = row["topic_examples"]
    for flags in ([], ["--mcp"]):
        found = content(client, parse([*flags, "--retrieval", "local", "--limit", "1", ASK["q"]]))
        (result,) = found["results"]
        card = result.pop("topic_examples")
        assert result == evidence(row)
        assert card["scope"] == "topic_only"
        assert card["source"] == {"commit": A, "sha256": nav["source"]["sha256"]}
        assert card["items"] == [
            {k: v for k, v in item.items() if k not in {"path", "links"}} for item in nav["items"]
        ]
    for k, v in (
        ("collection", "products-docs"),
        ("role", "api_reference"),
        ("availability", "unavailable"),
        ("filename", "../other.py"),
        ("source_rev", "unknown"),
        ("sha256", "xx"),
        ("asset_id", "../"),
        ("doc_id", ""),
        ("rst_line", True),
        ("revision", 0),
        ("size_bytes", None),
        ("distribution_notice", "source_only"),
    ):
        with pytest.raises(Failure):
            topic_examples({**nav, "items": [{**nav["items"][0], k: v}]})
    for patch in ({"items": []}, {"items": nav["items"] * 2}, {"scope": "method"}, {"source": {}}):
        with pytest.raises(Failure):
            topic_examples({**nav, **patch})


def test_new_version_and_legacy_publication_drop_stale_routes(release, store, client, key):
    allow(store, client, key)
    apply(store, release("first"))
    worker.run(store, once=True)
    first = answer(client)
    newer = release("second", B, A, changes={SCRIPT: b"print(2)\n", PROJECT: None})
    with pytest.raises(HTTPException, match="withdrawals"):
        apply(store, newer)
    assert answer(client) == first
    apply(store, newer, allow_withdrawals=True)
    second = answer(client)
    assert second["citation"] == first["citation"]
    card = second["topic_examples"]
    assert card["source"]["commit"] == B
    assert len(card["items"]) == 1
    item = card["items"][0]
    assert item["revision"] == 2 and item["source_rev"] == B
    assert item["asset_id"] != first["topic_examples"]["items"][0]["asset_id"]
    legacy = release("third", C, B, enable=False, changes={SCRIPT: b"print(2)\n", PROJECT: None})
    assert apply(store, legacy)["topic_examples_changed"]
    assert "topic_examples" not in answer(client)


def test_no_guessing_and_no_unadmitted_files(release, store, client, key):
    allow(store, client, key)
    changes = {
        RST: BODY.replace("read_example.m5f2", "read_similar.m5f2").encode(),
        "examples/unit/probe/read_similar.m5f2": b'{"type":"demo","version":"2","components":[],"blockly":"<block id=\\"s\\"/>"}',
    }
    folder = release("mismatch", changes=changes)
    apply(store, folder)
    worker.run(store, once=True)
    assert [e["path"] for e in answer(client)["topic_examples"]["items"]] == [SCRIPT]
    manifest = folder / "uiflow.json"
    data = json.loads(manifest.read_bytes())
    data["topic_examples"][RST]["examples"][0]["path"] = "examples/unit/elsewhere/unpublished.py"
    manifest.write_text(canonical(data) + "\n")
    with pytest.raises(ValueError, match="Unknown or ambiguous"):
        sync.refresh(store, folder)


def test_navigation_failure_rolls_back_publication(release, store, client, monkeypatch):
    def fail(*args):
        raise RuntimeError("staging failed")

    folder = release("rollback")
    monkeypatch.setattr(nav, "bindings", fail)
    with pytest.raises(RuntimeError, match="staging failed"):
        apply(store, folder)
    with store.connect() as db:
        assert not db.execute("SELECT 1 FROM snapshots").fetchone()
        assert not db.execute("SELECT 1 FROM documents").fetchone()


def test_duplicate_labels_and_quoted_directives_do_not_create_guesses(release):
    other = "examples/unit/another/read_example.m5f2"
    folder = release(
        "duplicate",
        changes={other: b'{"type":"other","version":"2","components":[],"blockly":"<block/>"}'},
    )
    topic = source.load_bundle(folder).topic_examples[RST]
    assert len(topic.examples) == 1 and topic.examples[0].block_line is None
    quoted = BODY.replace(".. literalinclude::", ".. code-block:: text\n\n    .. literalinclude::")
    folder = release("code", changes={RST: quoted.encode()})
    assert not source.load_bundle(folder).topic_examples


def test_same_commit_can_repair_stale_navigation_after_an_older_publisher(release, store, client, key):
    allow(store, client, key)
    folder = release("release")
    apply(store, folder)
    worker.run(store, once=True)
    row = answer(client)
    # Simulate a publisher predating optional navigation, also advancing the snapshot ID.
    with store.connect() as db, transaction(db):
        db.execute("UPDATE snapshots SET id='other' WHERE collection=?", (source.COLLECTION,))
        advance(db)
    assert "topic_examples" not in answer(client)
    result = apply(store, folder)
    assert result["topic_examples_changed"] and result["published"] == 0
    assert answer(client) == row


def test_bounded_results_and_repeated_paths(release, store, client, key):
    allow(store, client, key)
    files = {}
    lines = [BODY]
    for i in range(6):
        name = f"examples/unit/probe/more_{i}.py"
        files[name] = f"print('more {i}')\n".encode()
        lines.extend([f".. literalinclude:: ../../../{name}"] * 2)
    files[RST] = "\n\n".join(lines).encode()
    bundle = release("multi", changes=files)
    apply(store, bundle)
    worker.run(store, once=True)
    items = answer(client)["topic_examples"]["items"]
    assert len(items) == len({item["asset_id"] for item in items}) == 4
    assert [item["filename"] for item in items] == [
        "read_example.py",
        "read_example.m5f2",
        "more_0.py",
        "more_1.py",
    ]


HELPER = "examples/unit/probe/transport.py"
INLINE = "examples/unit/probe/standalone.py"


@pytest.fixture
def reviewed(monkeypatch):
    files = {
        RST: f"""Probe
=====

Copy ``{SCRIPT}`` and
``transport.py`` to the device.

Micropython Example::

    value = 2
    print(value)

See |read_example.m5f2|.

.. class:: Probe()

.. method:: readInt()

    Take a measurement.
""".encode(),
        SCRIPT: b"from transport import value\nprint(value)\n",
        HELPER: b"value = 1\n",
        INLINE: b"value=2\nprint(value)\n",
    }

    def sha(path):
        return hashlib.sha256(files[path]).hexdigest()

    monkeypatch.setitem(
        nav._REVIEWED,
        (RST, sha(RST)),
        (
            (nav._Pin(SCRIPT, 4, sha(SCRIPT)), nav._Pin(HELPER, 5, sha(HELPER))),
            *nav._inline(INLINE, 9, 10, sha(INLINE)),
        ),
    )
    return files


def test_reviewed_pairs_upgrade_and_follow_unchanged_inputs_only(
    reviewed, release, store, client, key, monkeypatch
):
    allow(store, client, key)
    with monkeypatch.context() as prior:
        prior.setattr(nav, "_REVIEWED", {})
        old = release("prior", changes=reviewed)
    assert not source.load_bundle(old).topic_examples
    apply(store, old)
    worker.run(store, once=True)
    before = answer(client)
    latest = release("updated", changes=reviewed)
    updated = apply(store, latest)
    assert updated["topic_examples_changed"] and not updated["changes"]
    row = answer(client)
    card = row.pop("topic_examples")
    assert row == before and card["scope"] == "topic_only"
    assert [(v["path"], v["rst_line"]) for v in card["items"]] == [
        (SCRIPT, 4),
        (HELPER, 5),
        (INLINE, 9),
    ]
    for item in card["items"]:
        assert (
            client.get(item["links"]["original"]).raise_for_status().content == reviewed[item["path"]]
        )
    unrelated = {**reviewed, "examples/module/probe/standalone.py": b"print(4)\n"}
    apply(store, release("unrelated", B, A, changes=unrelated))
    next_card = answer(client)["topic_examples"]
    assert next_card["source"]["commit"] == B and next_card["items"] == card["items"]
    changed = {**unrelated, HELPER: b"value = 3\n"}
    apply(store, release("changed", C, B, changes=changed))
    assert [item["path"] for item in answer(client)["topic_examples"]["items"]] == [INLINE]


def test_reviewed_groups_never_guess_or_bypass_screening(reviewed, release, monkeypatch):
    def paths(name, edits):
        folder = release(name, changes={**reviewed, **edits})
        topic = source.load_bundle(folder).topic_examples.get(RST)
        return [v.path for v in topic.examples] if topic else []

    assert paths("drift", {RST: reviewed[RST] + b"\n"}) == []
    changed = {**reviewed, RST: None, "docs/source/module/probe.rst": reviewed[RST]}
    assert not source.load_bundle(release("moved_rst", changes=changed)).topic_examples
    with monkeypatch.context() as patch:
        patch.setitem(source._MISLABELED, HELPER, hashlib.sha256(reviewed[HELPER]).hexdigest())
        assert paths("review_hold", {}) == [INLINE]
    assert paths("missing", {SCRIPT: None}) == [INLINE]
    assert paths("withheld", {HELPER: b"def broken(\n"}) == [INLINE]
    assert paths("ambiguous", {"examples/unit/other/transport.py": b"pass\n"}) == [INLINE]
    assert paths("same_name_alias", {"examples/unit/z/transport.py": reviewed[HELPER]}) == [INLINE]
    assert paths("changed", {INLINE: reviewed[INLINE] + b"\n"}) == [SCRIPT, HELPER]
    assert paths("duplicate", {"examples/unit/z/alias.py": reviewed[INLINE]}) == [SCRIPT, HELPER]
    assert paths("moved", {INLINE: None, "examples/unit/z/standalone.py": reviewed[INLINE]}) == [
        SCRIPT,
        HELPER,
    ]
    explicit = reviewed[RST] + f"\n.. literalinclude:: ../../../{SCRIPT}\n".encode()
    folder = release("directive", changes={**reviewed, RST: explicit})
    (item,) = source.load_bundle(folder).topic_examples[RST].examples
    assert item.path == SCRIPT and item.block_line == 12


def test_reviewed_references_and_bundle_replay_are_checked(reviewed, release, monkeypatch):
    folder = release("reviewed", changes=reviewed)
    bundle = source.load_bundle(folder)
    topic = bundle.topic_examples[RST]
    group, (program,) = nav._REVIEWED[(RST, topic.sha256)]
    for bad, groups in (
        ("wrong_line", ((group[0]._replace(line=3), group[1]),)),
        ("wrong_name", ((group[0], group[1]._replace(line=4)),)),
        ("partial", ((program._replace(inline_end=9),),)),
        ("past_end", ((program._replace(inline_end=300),),)),
    ):
        with monkeypatch.context() as patch:
            patch.setitem(nav._REVIEWED, (RST, topic.sha256), groups)
            assert not source.load_bundle(release(bad, changes=reviewed)).topic_examples

    one, two, three = (e.model_dump() for e in topic.examples)
    for altered in (
        [one, three],
        [two, three],
        [dict(three, line=10)],
        [dict(one, block_line=12), two],
    ):
        data = bundle.model_dump()
        data["topic_examples"][RST]["examples"] = altered
        with pytest.raises(ValueError, match="Unverified UIFlow2 example group"):
            source.Bundle.model_validate(data)
    changed = release("different_file", changes={**reviewed, SCRIPT: b"print(5)\n"})
    data = source.load_bundle(changed).model_dump()
    data["topic_examples"] = bundle.model_dump()["topic_examples"]
    with pytest.raises(ValueError, match="Unverified UIFlow2 example group"):
        source.Bundle.model_validate(data)
