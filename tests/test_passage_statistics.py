"""Passage ranking must only depend on eligible, current-parser revisions."""

import sqlite3
from contextlib import closing

import pytest

from kb import knowledge
from tests.test_knowledge import add


@pytest.fixture
def index():
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        knowledge.init_index(db)
        yield db


def test_existing_index_gets_covering_counts_without_reparsing(index):
    index.execute("DROP INDEX extracted_stats")
    allowed = {str(i): add(index, f"status line {i}", str(i)) for i in range(18)}
    before = knowledge._passages(index, allowed, "status", 3)
    assert before[1] == len(allowed)
    add(index, "status " * 200, "hidden")
    allowed["old"] = add(index, "status " * 100, "old")
    index.execute("UPDATE extracted SET parser='stale' WHERE asset_id='old'")

    # A worker restart can upgrade a populated database, and run again.
    knowledge.init_index(index)
    knowledge.init_index(index)
    columns = [row["name"] for row in index.execute("PRAGMA index_info(extracted_stats)")]
    assert columns == ["asset_id", "parser", "num_chunks", "token_count"]
    assert knowledge._passages(index, allowed, "status", 3) == before
    knowledge.discard(index, "0")
    assert knowledge._passages(index, allowed, "status", 3)[1] == before[1] - 1
