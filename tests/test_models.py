"""No credentials or provider access. Exercise real service guards with a bounded transport."""

import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace

import httpx
import pytest

from kb import __version__, models, vectors
from kb.db import advance, transaction
from kb.models import Runtime, Settings, Unavailable
from kb.originals import publish, stage
from kb.worker import run
from tests.test_titles import DOC

PRODUCTS = "products-docs"
MODEL = "typesafe/jev-1.16-20261216"
USAGE = {"prompt_tokens": 11, "completion_tokens": 3}


def deadline():
    return time.monotonic() + 3


def settings(root, **options):
    f = root / "mock.secret"
    f.write_bytes(b"not-a-live-credential")
    f.chmod(0o600)
    return Settings(frozenset([PRODUCTS]), f, True, True, **options)


def simulate(req, *, host="aihubmix.com"):
    assert req.url.host == host and req.url.scheme == "https"
    assert req.headers["authorization"] == "Bearer not-a-live-credential"
    data = json.loads(req.content)
    if req.url.path == "/v1/embeddings":
        assert data["model"] == models.EMBEDDING and data["dimensions"] == 768
        rows = [
            {"index": i, "embedding": [i + 1, 1] + [0] * 766}
            for i in reversed(range(len(data["input"])))
        ]
        return httpx.Response(200, json={"model": models.EMBEDDING, "data": rows, "usage": USAGE})
    assert req.url.path == "/v1/systemone" and data["model"] == models.JUDGE
    answers = {k: {"noul": 0.1 if k == "c1" else 0.97, "type": "noul"} for k in data["questions"]}
    return httpx.Response(200, json={"model": MODEL, "answers": answers, "usage": USAGE})


@pytest.fixture
def adapter(tmp_path):
    calls = []

    def post(req):
        calls.append(json.loads(req.content))
        return simulate(req)

    runtime = Runtime(tmp_path, settings(tmp_path), transport=httpx.MockTransport(post))
    try:
        yield runtime, calls
    finally:
        runtime.close()


def seed(
    store, text=DOC, key="sample", collection=PRODUCTS, product="Board Seven", expected=None, **more
):
    with store.connect() as db, transaction(db):
        path = f"{key}.md"
        item = publish(
            db,
            collection,
            key,
            dict(path=path, product=product, kind="document", sku="D-007", **more),
            stage(store, path, text.encode()),
            expected=expected,
        )
    assert run(store, once=True) == {"ready": 1}
    return item


def test_queries_and_metering_need_no_plaintext_cache(adapter):
    rt, calls = adapter
    a, b = rt.encode(["Title one", "Title two"])
    assert a[0] < b[0] and a[1] > b[1] and a[1] == pytest.approx(2**-0.5)
    q = "unrecorded query"
    assert rt.encode([q], deadline=deadline()) == rt.encode([q], deadline=deadline())
    for _ in range(2):
        answer = rt.choose(q, ["one", "two"], deadline())
        assert answer.model == MODEL and answer.scores == (0.97, 0.1) and answer.enough == 0.97
    rt.choose(q, ["two", "one"], deadline())
    assert len(calls) == 4
    meter = rt.usage.today()
    assert (meter["requests"], meter["failed"], meter["input_tokens"], meter["output_tokens"]) == (
        4,
        0,
        44,
        12,
    )
    assert meter["operations"]["judge"]["completed"] == 2
    assert q.encode() not in rt.usage.path.read_bytes() and q not in str(rt.cache)


def test_only_public_titles_are_indexed_and_repaired(store, admin, adapter):
    rt, calls = adapter
    rt.root = store.root
    seed(store, DOC + "\n## Secret token: hidden\n")
    seed(store, "# Unapproved", key="other", collection="uiflow2-docs")
    tally = vectors.refresh(store, rt)
    assert tally["unique"] == tally["embedded"] == 6 and tally["batches"] == 1
    assert set(calls[0]["input"]) == {
        "Board Seven",
        "Device",
        "规格参数",
        "产品重量",
        "毛重",
        "Details",
    }
    assert vectors.refresh(store, rt)["batches"] == 0 and len(calls) == 1
    with closing(sqlite3.connect(store.root / "title_vectors.sqlite")) as db, db:
        db.execute("UPDATE vectors SET data=x'00' WHERE text_hash=(SELECT min(text_hash) FROM vectors)")
    assert vectors.status(store, rt)["state"] == "warming"
    assert vectors.refresh(store, rt)["batches"] == 1 and len(calls[-1]["input"]) == 1
    assert vectors.status(store, rt)["state"] == "ready"
    seed(store, DOC.replace("Device", "Changed"), expected=1)
    vectors.refresh(store, rt)
    assert calls[-1]["input"] == ["Changed"]


def test_new_revision_during_refresh_cannot_bind_vectors(store, admin, tmp_path):
    seed(store)

    def post(req):
        with store.connect() as db:
            advance(db)
        return simulate(req)

    rt = Runtime(store.root, settings(tmp_path), transport=httpx.MockTransport(post))
    with pytest.raises(Unavailable, match="catalog_changed"):
        vectors.refresh(store, rt)
    assert not (store.root / "title_vectors.sqlite").exists()
    rt.close()


@pytest.mark.parametrize(
    "name", ["uploads", "progress", "daily-reports", "unknown", "products-docs,upload"]
)
def test_deny_unapproved_allowlist(monkeypatch, name):
    monkeypatch.setenv("KB_MODEL_COLLECTIONS", name)
    with pytest.raises(ValueError):
        Settings.from_env()


def test_credential_guards(tmp_path, monkeypatch):
    monkeypatch.delenv("KB_MODEL_COLLECTIONS", raising=False)
    assert not Settings.from_env().enabled
    config = settings(tmp_path)
    link = tmp_path / "link"
    link.symlink_to(config.key_file)
    for path in [None, link, tmp_path, tmp_path / "absent"]:
        with pytest.raises(Unavailable, match="credential"):
            replace(config, key_file=path).authorization()
    config.key_file.chmod(0o644)
    with pytest.raises(Unavailable, match="credential"):
        config.authorization()


@pytest.mark.parametrize(
    "bad", ["", "x" * 385, "http://example.org", "secret: not-for-egress", "token=ABCD", "x\x01y"]
)
def test_bad_inputs_never_reach_transport(adapter, bad):
    rt, calls = adapter
    with pytest.raises(Unavailable):
        rt.encode([bad], deadline=deadline())
    with pytest.raises(Unavailable):
        rt.choose(bad, ["ok"], deadline())
    assert calls == []


@pytest.mark.parametrize(
    "value",
    [
        "SET Authorization Basic ZmFrZQ==",
        'export ACCESS_KEY_ID="local-example"',
        '{"client_secret": "an example"}',
        '"apiKey": "local sample"',
        "--api-key my-example",
        "密码　＝　示例值",
        "口令是本地示例",
        "请设置凭据为测试",
        "代理订阅地址 https%3A%2F%2Fexample.invalid",
        "https%253A%252F%252Fexample.invalid",
        r"https:\/\/example.invalid",
        "接口地址工具.local:3210",
        "连接 [fd11:ab::1]",
        "ssh operator@build-box",
        "请输入 [REDACTED]",
        "请用" + "ghp_" + "A" * 28,
        "模型令牌 " + "glpat-" + "B" * 21,
        "sk%2D" + "Z" * 20,
        "token%3Dex",
    ],
)
def test_do_not_send_configuration_or_encoded_secrets(adapter, value):
    rt, calls = adapter
    for attempt in [
        lambda: rt.encode(["Good title", value]),
        lambda: rt.encode([value], deadline=deadline()),
        lambda: rt.choose(value, ["Public"], deadline()),
        lambda: rt.choose("Public", ["Topic", value], deadline()),
        lambda: rt.choose("Public", ["Topic"], deadline(), prior=value),
    ]:
        with pytest.raises(Unavailable, match="input_policy"):
            attempt()
    assert not calls


@pytest.mark.parametrize(
    "bad", [[0] * 768, [1] * 12, [True] * 768, [float("nan")] * 768, [float("inf")] * 768]
)
def test_invalid_vectors(bad):
    with pytest.raises(Unavailable):
        models.unit_vector(bad)


@pytest.mark.parametrize("bad", [-0.01, 1.1, float("nan"), True, "0.99", None])
def test_invalid_scores(bad):
    with pytest.raises(Unavailable):
        models.decision(
            {
                "model": MODEL,
                "answers": {"c0": {"type": "noul", "noul": bad}, "enough": {"type": "noul", "noul": 1}},
            },
            ["c0"],
        )


@pytest.mark.parametrize(
    "version", ["jev-unspecified", "vendor/jev-1.1", "jev-1.1/junk", "other", "typesafe/jev-1.16-date"]
)
def test_reject_misrouted_models(version):
    assert not models.JEV_VERSION.fullmatch(version)


@pytest.mark.parametrize(
    "error", ["duplicate", "bad_meter", "unknown_model", "missing", "oversize", "redirect", "deadline"]
)
def test_broken_provider_circuit_and_status(error, tmp_path):
    def broken(req):
        if error == "deadline":
            raise httpx.ReadTimeout("sensitive information")
        if error == "redirect":
            return httpx.Response(302, headers={"Location": "https://example.org"})
        if error == "oversize":
            return httpx.Response(200, content=b"-" * 2_000_001)
        body = simulate(req).json()
        if error == "duplicate":
            body["data"][0]["index"] = 0
        elif error == "bad_meter":
            body["usage"]["prompt_tokens"] = True
        elif error == "unknown_model":
            body["model"] = "unknown"
        else:
            body.pop("data")
        return httpx.Response(200, json=body)

    rt = Runtime(tmp_path, settings(tmp_path), transport=httpx.MockTransport(broken))
    for _ in range(3):
        with pytest.raises(Unavailable, match="^(timeout|provider|invalid_response)$"):
            rt.encode(["one", "two"])
    with pytest.raises(Unavailable, match="cooldown"):
        rt.encode(["one"])
    assert rt.usage.today()["failed"] == 3
    rt.close()


def test_quota_shared_between_clients(tmp_path):
    first, second = [
        Runtime(tmp_path, settings(tmp_path, per_day=1), transport=httpx.MockTransport(simulate))
        for _ in range(2)
    ]
    first.encode(["one"])
    with pytest.raises(Unavailable, match="budget"):
        second.choose("q", ["a"], deadline())
    assert second.usage.today()["requests"] == 1
    first.close()
    second.close()


def test_identical_concurrent_calls_use_one_slot(tmp_path):
    start = threading.Barrier(5)

    def call():
        start.wait(timeout=5)
        return rt.encode(["question"], deadline=deadline())

    rt = Runtime(tmp_path, settings(tmp_path, concurrency=1), transport=httpx.MockTransport(simulate))
    with ThreadPoolExecutor(max_workers=5) as pool:
        out = list(pool.map(lambda _: call(), range(5)))
    assert len(set(out)) == 1 and rt.usage.today()["requests"] == 1
    rt.close()


def test_admin_scope_and_protocol_guards(client, admin, key):
    reader = key(scopes=["search"], search_collections=[PRODUCTS])
    endpoint = "/api/v1/admin/retrieval"
    assert client.get(endpoint, headers=reader).status_code == 403
    info = client.get(endpoint, headers=admin).json()
    assert info["state"] == "disabled" and not info["enabled"] and "key_file" not in str(info)
    body = {"id": 1, "jsonrpc": "2.0", "method": "initialize", "params": {}}
    for version, status in [("2099-01-01", 400), ("2025-11-25", 200)]:
        res = client.post("/mcp", headers={**reader, "MCP-Protocol-Version": version}, json=body)
        assert res.status_code == status
        if status == 200:
            assert res.json()["result"]["serverInfo"]["version"] == __version__


def test_proxy_opt_in_is_loopback_only(monkeypatch, tmp_path):
    monkeypatch.setenv("KB_MODEL_COLLECTIONS", PRODUCTS)
    monkeypatch.delenv("KB_MODEL_ENDPOINT", raising=False)
    monkeypatch.delenv("KB_MODEL_PROXY_PORT", raising=False)
    assert Settings.from_env().proxy_port == 0
    for value in ["-1", "65536", "http://example.invalid", "5@host"]:
        monkeypatch.setenv("KB_MODEL_PROXY_PORT", value)
        with pytest.raises(ValueError):
            Settings.from_env()
    monkeypatch.setenv("KB_MODEL_PROXY_PORT", "9876")
    calls = []
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: calls.append(kwargs))
    Runtime(tmp_path, Settings.from_env())
    assert calls == [
        {
            "base_url": models.PROVIDER,
            "trust_env": False,
            "follow_redirects": False,
            "transport": None,
            "proxy": "http://127.0.0.1:9876",
        }
    ]


@pytest.mark.parametrize(
    "endpoint",
    ["", "https://example.org", "inferera.example.org", "inferera/", "inferera@host", "INFERERA"],
)
def test_provider_destination_is_an_operator_choice_from_two_names(monkeypatch, endpoint):
    monkeypatch.setenv("KB_MODEL_COLLECTIONS", PRODUCTS)
    monkeypatch.setenv("KB_MODEL_ENDPOINT", endpoint)
    with pytest.raises(ValueError, match="Unsupported model endpoint"):
        Settings.from_env()
    with pytest.raises(ValueError, match="Unsupported model endpoint"):
        Settings(endpoint=endpoint)


def test_backup_domain_uses_both_apis_without_redirects_or_credentials_in_status(
    store, admin, monkeypatch, tmp_path
):
    key = settings(tmp_path).key_file
    monkeypatch.setenv("KB_MODEL_COLLECTIONS", PRODUCTS)
    monkeypatch.setenv("KB_MODEL_KEY_FILE", str(key))
    monkeypatch.setenv("KB_MODEL_ENDPOINT", "inferera")
    monkeypatch.setenv("KB_MODEL_PROXY_PORT", "0")
    monkeypatch.setenv("HTTPS_PROXY", "https://untrusted.invalid")
    calls = []

    def post(req):
        assert req.url.host == "api.inferera.com" and req.url.scheme == "https"
        assert req.headers["authorization"] == "Bearer not-a-live-credential"
        calls.append(req.url.path)
        if len(calls) == 1:
            return httpx.Response(307, headers={"Location": "https://example.invalid"})
        return simulate(req, host="api.inferera.com")

    rt = Runtime(store.root, Settings.from_env(), transport=httpx.MockTransport(post))
    try:
        start = vectors.status(store, rt)["gateway"]
        assert start == {"endpoint": "inferera", "proxy": False, "recent": {}}
        assert not rt.http.trust_env and not rt.http.follow_redirects
        with pytest.raises(Unavailable, match="provider"):
            rt.encode(["public title"])
        failed = vectors.status(store, rt)["gateway"]
        assert failed["recent"]["embeddings"]["status"] == "provider"
        assert len(rt.encode(["public title"], deadline=deadline())) == 768
        assert rt.choose("question", ["public evidence"], deadline()).enough == 0.97
        info = vectors.status(store, rt)["gateway"]
        assert calls == ["/v1/embeddings", "/v1/embeddings", "/v1/systemone"]
        assert set(info["recent"]) == {"systemone", "embeddings"}
        for item in info["recent"].values():
            assert set(item) == {"at", "status"} and item["status"] == "ok" and item["at"]
        assert failed["recent"]["embeddings"]["status"] == "provider"
        for word in ["credential", str(key), "question", "title", "example.invalid"]:
            assert word not in str(info)
    finally:
        rt.close()


def test_pending_requests_are_not_failed_calls(adapter):
    rt, _ = adapter
    current = rt.usage.reserve("query")
    assert rt.usage.today()["active"] == 1 and rt.usage.today()["failed"] == 0
    rt.usage.failed(current, "query")
    assert rt.usage.today()["active"] == 0 and rt.usage.today()["failed"] == 1


def test_identification_and_checking_values_are_separate_decisions(adapter):
    rt, calls = adapter
    rt.choose("Question", ["public source"], deadline(), identify=True)
    rt.choose("Question", ["public source"], deadline(), prior="prior public passage")
    assert len(calls) == 2
    assert json.loads(calls[1]["state"])["product_evidence"] == "prior public passage"
    assert "product_evidence" not in json.loads(calls[0]["state"])
    assert rt.usage.today()["operations"]["identify"]["completed"] == 1
    with pytest.raises(Unavailable, match="input_policy"):
        rt.choose("Question", ["excerpt"], deadline(), prior="token=hidden")
    assert len(calls) == 2


@pytest.mark.parametrize("seconds,ms", [(0.3, 500), (4.0, 1000), (9.5, 2000)])
def test_shared_usage_wait_is_bounded_and_quota_is_unchanged(tmp_path, seconds, ms):
    meter = models.Usage(tmp_path, settings(tmp_path, timeout=seconds, per_day=1))
    with closing(meter.connect()) as db:
        assert db.execute("PRAGMA busy_timeout").fetchone()[0] == ms
    minute = meter.reserve("query")
    meter.finish(minute, "query", 0.1, USAGE)
    with pytest.raises(Unavailable, match="^budget$"):
        meter.reserve("judge")
    assert meter.today()["requests"] == 1
