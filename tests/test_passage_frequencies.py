"""Weights depend on where the same tokens occur, not how often a field is reused."""

import sqlite3
from contextlib import closing

import pytest

from kb import knowledge
from tests.test_knowledge import doc


@pytest.mark.parametrize("copies", [1, 5])
@pytest.mark.parametrize("query", ["alpha", "alpha beta", "beta alpha beta"])
def test_visible_counts_across_repeated_fields(monkeypatch, copies, query):
    repeated = "beta alpha alpha"
    # The same string can be a title, a heading, a body, or two of these at once.
    # Each expectation lists (term, total weighted frequency, body frequency)
    # in first-occurrence order, independently of the order of query terms.
    cases = [
        (repeated, "beta alpha", repeated, [("beta", 5, 2), ("alpha", 8, 4)]),
        ("alpha", repeated, "beta alpha", [("alpha", 7, 2), ("beta", 4, 2)]),
        (repeated, "", "alphabet", [("beta", 1, 0), ("alpha", 2, 0)]),
        ("", "", "alphabet", []),
        ("", "", repeated, [("beta", 2, 2), ("alpha", 4, 4)]),
    ]
    terms = set(query.split())
    expected = {}
    assets = {}
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        knowledge.init_index(db)
        for i, (title, heading, body, counts) in enumerate(cases * copies + cases[:2]):
            sid = str(i)
            hidden, stale = i == copies * len(cases), i == copies * len(cases) + 1
            parser = "stale" if stale else knowledge.PARSER_VERSION
            asset = doc(sid, media=bool(i % 2))
            if not hidden:
                assets[sid] = asset
            size = len((title + " " + heading + " " + body).split())
            db.execute("INSERT INTO extracted VALUES (?,?,?,'[]',1,?)", (sid, parser, body, size))
            row = db.execute("INSERT INTO chunks VALUES (NULL,?,1,1,NULL,?,?)", (sid, heading, body))
            db.execute(
                f"INSERT INTO {knowledge._table(asset)}(rowid,title,heading,body) VALUES (?,?,?,?)",
                (row.lastrowid, title, heading, body),
            )
            if not hidden and not stale and counts:
                expected[sid] = (size, [entry for entry in counts if entry[0] in terms])

        bm25 = knowledge._bm25

        def check_statistics(n, average, df):
            assert n == copies * len(cases)
            assert average == (8 + 6 + 4 + 1 + 3) / len(cases)
            assert df == dict.fromkeys(terms, copies * 4)
            score = bm25(n, average, df)

            def check_candidate(entry):
                tf, body_tf, size, row = entry
                assert (size, [(t, f, body_tf[t]) for t, f in tf.items()]) == expected.pop(
                    row["asset_id"]
                )
                return score(entry)

            return check_candidate

        monkeypatch.setattr(knowledge, "_bm25", check_statistics)
        results, total = knowledge._passages(db, assets, query, 2)
        assert len(results) == 2
        assert total == copies * 4
        assert not expected
