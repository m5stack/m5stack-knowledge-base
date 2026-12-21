"""The optional benchmark has no ambient network or model credentials."""

import base64
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from benchmarks import media_candidates as shortlist
from benchmarks import media_samples as assets
from benchmarks import multimodal as bench
from kb import models


def test_shortlist_series_requires_a_correct_filter_and_holds_out_the_answer():
    groups = {
        "A": [(0.8, 0.6), (1.0, 0.0)],
        "B": [(0.0, 1.0)],
        "C": [(1.0, 0.0)],
    }
    report = shortlist.compare(groups, {"A": "core", "B": "core", "C": "other"})
    assert report["all"]["n"] == 1
    assert report["all"]["first"] == 0
    assert report["known_series"]["first"] == 1
    assert report["series_with_at_least_ten_products"]["filtered"]["n"] == 0
    assert report["global_by_min_gap"]["0.1"] == {"correct": 0, "wrong": 1, "absent_accepted": 1}
    with pytest.raises(ValueError):
        shortlist.compare(groups, {"A": "core"})


def test_shortlist_does_not_decide_on_a_tie_or_a_single_candidate():
    assert not shortlist.accepts({"a": 0.9}, 0)
    assert not shortlist.accepts({"a": 0.9, "b": 0.9}, 0)
    assert not shortlist.accepts({"a": 0.9, "b": 0.88}, 0.05)
    assert not shortlist.accepts({"a": 0.79, "b": 0.2}, 0.05)
    assert shortlist.accepts({"a": 0.91, "b": 0.8}, 0.1)


def test_review_ranks_ties_conservatively_and_retains_a_sixth_distractor():
    names = "ABCDEFG"
    groups = {n: [(1.0, 0.0)] for n in names}
    groups["A"].append((1.0, 0.0))
    series = {n: "small" if n in "AB" else "other" for n in names}
    samples = []
    report = shortlist.compare(groups, series, samples=samples)
    assert report == shortlist.compare(groups, series)
    (trial,) = samples
    assert trial["id"] == 0 and trial["ranks"] == [7, 2]
    assert [v[0] for v in trial["banks"][0]] == [1, 2, 3, 4, 5, 6]
    assert [v[0] for v in trial["banks"][1]] == [1, 0]


def test_review_exports_local_assets_and_safe_labels_without_overwriting(tmp_path):
    name = "</script><img src=x>"
    bundle = SimpleNamespace(pages=[SimpleNamespace(product=name, series="Demo", sku="D0")])
    image = b"\x89PNG\r\n\x1a\nexample"
    args = [tmp_path / "offline", [name], bundle, {(name, 0): ("image/png", image)}, []]
    shortlist.export_review(*args)
    html = (tmp_path / "offline/index.html").read_text(encoding="utf-8")
    assert html.count("</script>") == 1 and name not in html and r"\u003c/script>" in html
    code = html.split("<script>", 1)[1].split("</script>", 1)[0]
    digest = base64.b64encode(hashlib.sha256(code.encode()).digest()).decode()
    assert f"script-src 'sha256-{digest}'" in html and "default-src 'none'" in html
    assert sorted(p.suffix for p in (tmp_path / "offline/assets").iterdir()) == [".png", ".svg"]
    with pytest.raises(FileExistsError):
        shortlist.export_review(*args)
    with pytest.raises(ValueError):
        shortlist.export_review(Path(__file__).parent / "review", *args[1:])


def test_locked_dataset_and_distinct_answer_sets():
    f = assets.FIXTURE
    assert len(set(f["focus"])) == len(f["focus"]) == 72
    assert len(f["appearance"]) == 16
    assert all(set(row["accept"]) <= set(f["focus"][:36]) and row["accept"] for row in f["appearance"])
    assert len({row["product"] for row in f["video"]}) == len(f["video"]) == 14
    assert {row["product"] for row in f["video"]} <= set(f["focus"])
    assert sum(s["pages"] for s in f["sheets"]) == len(f["drawing"]) == 8
    assert len({row["part"] for row in f["drawing"]}) == 8


def test_gallery_uses_distinct_products_and_ties_never_give_a_free_hit():
    a, b = (1, 0), (0, 1)
    gallery = {"A": [a, a], "B": [b], "C": [b, a]}
    results = bench.match(a, gallery)
    assert results == {"A": 1, "B": 0, "C": 1}
    assert bench.rank(results, {"A"}) == 2
    assert bench.rank(results, {"C", "A"}) == 1
    assert bench.rank(results, {"B"}) == 3
    assert bench.metrics([1, 2, 3, 4, 5, 6]) == {
        "first": 1,
        "top3": 3,
        "top5": 5,
        "n": 6,
        "mrr": 0.40833,
    }


def test_second_view_does_not_see_itself_and_duplicate_bytes_are_honest():
    a, b, c, d = (1, 0, 0), (0, 1, 0), (0, 0, 1), (-1, 0, 0)
    gallery = {"A": [a, a], "B": [b, a], "C": [c, c], "D": [d]}
    hashes = {
        ("A", 0): "a",
        ("B", 0): "b",
        ("A", 1): "x",
        ("B", 1): "x",
        ("C", 0): "c",
        ("C", 1): "z",
        ("D", 0): "d",
    }
    res = bench.cross_view(gallery, hashes)
    first = res["first_to_second"]
    assert first["gallery"] == 3 and first["all"]["first"] == 1
    other = res["second_to_first"]
    assert other["gallery"] == 4 and other["all"]["first"] == 2
    assert other["unique"]["n"] == 1 and other["unique"]["first"] == 1
    same = {k: images[0] for k, images in gallery.items()}
    table = bench.second_view(gallery, same, same, same)
    assert table["mean"] == table["first"] == table["joint"]
    assert table["first"]["threshold"]["0.9"] == {
        "known_correct": 2,
        "known_wrong": 1,
        "without_target_accepted": 1,
    }


def test_credential_and_network_are_opt_in(tmp_path, monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("No network and no key should be needed offline")

    monkeypatch.setattr(models.Settings, "authorization", fail)
    monkeypatch.setattr(httpx, "Client", fail)
    part = ("image/jpeg", b"picture")
    with pytest.raises(ValueError, match="Missing 1"):
        bench.encode(tmp_path, [part, part], set(), False)
    k = bench.key(part)
    vector = [0] * models.DIMENSIONS
    vector[2] = 2
    bench.save(tmp_path / "embs", k, vector)
    assert bench.encode(tmp_path, [part], set(), True)[k][2] == 1
    bench.save(tmp_path / "embs", k, vector[1:])
    with pytest.raises(models.Unavailable):
        bench.encode(tmp_path, [part], set(), False)


def test_native_joint_payload_is_text_then_picture_without_raw_paths():
    title, image = ("text", "M5Stack Example"), ("image/png", b"png")
    pair = ("joint", (title, image))
    assert len({bench.key(m) for m in (pair, title, image, ("joint", (image, title)))}) == 4
    calls = []

    def send(request):
        calls.append(request)
        assert str(request.url) == bench.NATIVE and request.method == "POST"
        assert request.headers["x-goog-api-key"] == "example"
        assert "authorization" not in request.headers
        packet = json.loads(request.content)
        assert packet["outputDimensionality"] == 768
        assert packet["content"]["parts"] == [
            {"text": "M5Stack Example"},
            {"inlineData": {"mimeType": "image/png", "data": "cG5n"}},
        ]
        return httpx.Response(200, json={"embedding": {"values": [3] + [0] * 767}})

    with httpx.Client(transport=httpx.MockTransport(send)) as client:
        assert bench.native(client, "Bearer example", pair)[0] == 1
    assert len(calls) == 1


def test_asset_lock_rejects_unknown_hosts_redirects_sizes_and_links(tmp_path):
    path = tmp_path / "image"
    url = "https://static-cdn.m5stack.com/product.png"
    for unsafe in [
        url.replace("https:", "http:"),
        url + "?secret",
        url + "#anchor",
        url.replace(".com/", ".com.example/"),
        url.replace("//", "//user@"),
    ]:
        with pytest.raises(ValueError, match="Unexpected source"):
            assets.fetch_public(path, unsafe, None, 20)
    with pytest.raises(ValueError, match="Missing public"):
        assets.fetch_public(path, url, None, 20)
    for status in (302, 200):

        def send(req, status=status):
            return httpx.Response(status, content=b"file", headers={"Location": "https://example.test"})

        with httpx.Client(transport=httpx.MockTransport(send)) as client, pytest.raises(ValueError):
            assets.fetch_public(path, url, client, 3)
        assert not path.exists()
    (tmp_path / "outside").write_bytes(b"bytes")
    path.symlink_to("outside")
    with pytest.raises(ValueError, match="bounded"):
        assets.fetch_public(path, url, None, 20)
    with pytest.raises(ValueError, match="Unrecognized"):
        assets.picture_type(b"<html>")
    with pytest.raises(ValueError, match="changed"):
        assets.checked(b"new", assets.sha(b"old"))


def test_reject_cache_inside_repo_or_writable_by_others(tmp_path):
    with pytest.raises(ValueError, match="outside"):
        assets.load(SimpleNamespace(work=assets.Path(__file__).parent))
    tmp_path.chmod(0o755)
    try:
        with pytest.raises(ValueError, match="private"):
            assets.directory(tmp_path)
    finally:
        tmp_path.chmod(0o700)
