"""An unscoped question can span thousands of titles. Keep the checks on that path."""

import math
import sqlite3
import struct
from contextlib import closing
from operator import mul

import pytest

from kb import models, titles, vectors


def basis(i):
    return (0.0,) * i + (1.0,) + (0.0,) * (models.DIMENSIONS - i - 1)


@pytest.fixture
def large(tmp_path):
    vectors._checked_bytes.cache_clear()
    nodes = [vectors.Anchor("a", "section", i, str(i), titles.hash_label(str(i))) for i in range(513)]
    dense = tuple(math.sin(i) for i in range(models.DIMENSIONS))
    norm = math.hypot(*dense)
    dense = tuple(x / norm for x in dense)
    vectors.put(tmp_path, ((n.key, dense[i:] + dense[:i]) for i, n in enumerate(nodes)))
    yield nodes, dense
    vectors._checked_bytes.cache_clear()


def test_large_search_matches_every_unpacked_score_and_reuses_only_checked_bytes(tmp_path, large):
    nodes, query = large
    keys = [a.key for a in nodes]
    original = vectors.stored(tmp_path, keys)
    # Repeated labels count once for both the cutoff and the scores.
    assert type(vectors.lookup(tmp_path, nodes[:-1] * 2)) is dict
    compact = vectors.lookup(tmp_path, iter(nodes))
    assert isinstance(compact, vectors._Packed)
    assert compact == original
    assert list(compact) == list(original)
    expected = {
        k: struct.pack("!d", max(-1.0, min(1.0, sum(map(mul, query, v))))) for k, v in original.items()
    }
    assert vectors._checked_bytes.cache_info().misses == len(keys)
    for preloaded in (compact, None):
        scores = vectors.similarity(tmp_path, iter(nodes), query, lookup=preloaded)
        assert {k: struct.pack("!d", v) for k, v in scores.items()} == expected
    info = vectors._checked_bytes.cache_info()
    assert info.hits == len(keys)
    assert info.maxsize * vectors.PACK.size <= 48 * 1024**2


def test_preloaded_large_lookup_does_not_decode_other_scopes(tmp_path, large, monkeypatch):
    nodes, _ = large
    compact = vectors.lookup(tmp_path, nodes)
    key = nodes[0].key
    narrow = vectors.lookup(tmp_path, nodes[:1])
    assert list(narrow) == [key]
    original = type(compact).__getitem__

    def get(mapping, k):
        assert k == key
        return original(mapping, k)

    monkeypatch.setattr(type(compact), "__getitem__", get)
    assert vectors.similarity(tmp_path, nodes[:1], basis(0), lookup=compact) == {key: narrow[key][0]}
    assert not vectors.similarity(tmp_path, [], basis(0), lookup=compact)


def test_new_large_lookup_rechecks_replaced_corrupt_and_deleted_rows(tmp_path, large):
    nodes, _ = large
    old = vectors.lookup(tmp_path, nodes)
    keys = [a.key for a in nodes]
    assert len(old) == len(keys)
    good = vectors.PACK.pack(*basis(0))
    with closing(sqlite3.connect(tmp_path / "title_vectors.sqlite")) as db, db:
        for k, bad in zip(keys, (0.0, 1.01, float("nan"), float("inf"))):
            data = vectors.PACK.pack(bad, *basis(0)[1:])
            db.execute(
                "UPDATE vectors SET data=?, checksum=? WHERE text_hash=?",
                (data, vectors.checksum(k, data), k),
            )
        db.execute("UPDATE vectors SET data=? WHERE text_hash=?", (good, keys[4]))
        db.execute("UPDATE vectors SET checksum=? WHERE text_hash=?", ("0" * 64, keys[5]))
        db.execute("UPDATE vectors SET data=? WHERE text_hash=?", (b"too short", keys[6]))
        db.execute("UPDATE vectors SET data=? WHERE text_hash=?", ("text", keys[7]))
        db.execute("UPDATE vectors SET checksum=? WHERE text_hash=?", (b"0" * 64, keys[8]))
        db.execute("UPDATE vectors SET signature='stale' WHERE text_hash=?", (keys[9],))
        db.execute("DELETE FROM vectors WHERE text_hash=?", (keys[10],))
    vectors.put(tmp_path, [(keys[11], basis(1))])
    fresh = vectors.lookup(tmp_path, nodes)
    assert set(fresh) == set(keys[11:])
    assert old[keys[11]] != fresh[keys[11]] == basis(1)
    assert vectors.lookup(tmp_path, nodes[4:5]) == {}
    with pytest.raises(KeyError):
        fresh[keys[0]]
    # Removing the derived store cannot leave a hit in memory.
    (tmp_path / "title_vectors.sqlite").unlink()
    assert not vectors.lookup(tmp_path, nodes)


def test_large_lookup_does_not_turn_database_errors_into_cached_hits(tmp_path, large):
    nodes, _ = large
    assert vectors.lookup(tmp_path, nodes)
    (tmp_path / "title_vectors.sqlite").write_bytes(b"missing database header")
    with pytest.raises(sqlite3.DatabaseError):
        vectors.lookup(tmp_path, nodes)
