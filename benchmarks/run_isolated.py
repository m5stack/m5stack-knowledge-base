"""Run six frozen retrieval strategies in sequence with a single model runtime.

The product manifest, index, originals and audit are isolated. Only the existing
title vectors and provider budget are shared with the configured KB_HOME.
"""

from __future__ import annotations

import hashlib
import json
import os
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from tempfile import NamedTemporaryFile
from unittest.mock import patch

from fastapi.testclient import TestClient

from kb import knowledge, models, titles, vectors
from kb.app import create_app
from kb.client.fetch_original import verify_reader
from kb.db import Store, canonical, digest, generation
from kb.originals import ASSET, as_asset, verified_bytes

from . import check_pairs as pairs
from . import compare_retrieval as comparison
from .rank_controls import controls

ORDER = ("local", "legacy", "lexical_jev", "hybrid_jev", "vector", "hybrid")
LAN = {
    "KB_LAN_HOSTS": "kb-test.internal",
    "KB_LAN_NETWORKS": "127.0.0.1/32",
    "KB_LAN_COLLECTIONS": pairs.COLLECTION,
}
PAGES = 661


def _isolated(path, shared):
    home = path.expanduser().resolve(strict=True)
    if home.samefile(shared):
        raise ValueError("Expected a separate knowledge base")
    for name in ("manifest.sqlite", "index.sqlite"):
        db = home / name
        if db.is_symlink() or not db.is_file() or db.stat().st_nlink != 1:
            raise ValueError("Expected dedicated manifest and index")
    return Store(home)


def _validate(store, shared, settings):
    """Bind authorized index IDs to the exact corpus and the runtime's title cache."""
    if not (settings.embedding and settings.judge and pairs.COLLECTION in settings.collections):
        raise ValueError("Both models must already be enabled for the product collection")
    raw = pairs.QUESTIONS.read_bytes()
    if hashlib.sha256(raw).hexdigest() != pairs.FROZEN:
        raise ValueError("Pair fixture changed")
    expected = json.loads(raw)["snapshot_sha256"]
    with store.connect() as db, store.connect(index=True) as idx:
        db.execute("PRAGMA query_only=ON")
        start = generation(db)
        allowed = vectors.allowed_sources(db, settings) & {pairs.COLLECTION}
        for table in ("documents", "assets"):
            if db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] != PAGES:
                raise ValueError("Unexpected manifest size")
        records = set()
        pages = []
        for row in db.execute(ASSET):
            asset = store.serving_asset(as_asset(row))
            if not vectors.eligible(asset, allowed) or asset.get("source_rev") != comparison.FROZEN:
                raise ValueError("Unexpected product revision or indexing state")
            verified_bytes(store, db, asset)
            records.add(asset["asset_id"])
            pages.append(tuple(asset[k] for k in ("product", "sku", "path", "sha256")))
        if len(records) != PAGES or digest(canonical(sorted(pages))) != expected:
            raise ValueError("Unexpected product snapshot")
        idx.execute("BEGIN")
        parsed = dict(idx.execute("SELECT asset_id,parser FROM extracted"))
        if parsed != dict.fromkeys(records, knowledge.PARSER_VERSION) or not titles.valid(
            idx, records, exact=True
        ):
            raise ValueError("Incomplete isolated index")
        nodes = list(vectors.anchors(idx, records))
        keys = {n.key for n in nodes}
        # vectors.scan uses store.root, while the service reads runtime.root.
        embedded = len(vectors.lookup(shared, nodes))
        if not keys or embedded != len(keys) or start != generation(db):
            raise ValueError("Incomplete title cache or changed catalog")
    return start, {"unique": len(keys), "embedded": embedded, "pending": len(keys) - embedded}


def _save(directory, strategy, report):
    """Publish each completed aggregate atomically and retain the first measurement."""
    first = directory / f"{strategy}.first.json"
    latest = directory / f"{strategy}.latest.json"
    with NamedTemporaryFile(dir=directory, mode="w", delete=False) as output:
        json.dump(report, output, allow_nan=False)
        output.write("\n")
    try:
        try:
            os.link(output.name, first)
        except FileExistsError:
            pass
        os.replace(output.name, latest)
    finally:
        Path(output.name).unlink(missing_ok=True)


def execute(args):
    shared = Path(os.environ["KB_HOME"]).expanduser().resolve(strict=True)
    store = _isolated(args.isolated_home, shared)
    settings = models.Settings.from_env()
    snapshot, coverage = _validate(store, shared, settings)
    state = args.state_dir.expanduser().resolve()
    if state in (store.root, shared) or not args.run_id.strip():
        raise ValueError("Use a separate state directory and explicit run id")
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    runtime = models.Runtime(shared, settings)
    failed = False
    with (
        patch.dict(os.environ, LAN),
        TestClient(
            create_app(replace(store, models=runtime)),
            base_url="https://kb-test.internal",
            client=("127.0.0.1", 55001),
        ) as client,
    ):
        # The FastAPI lifespan owns the runtime and closes it after all six runs.
        verify_reader(client)
        for strategy in ORDER:
            control = strategy in ("vector", "hybrid")
            runtime.settings = replace(
                settings,
                strategy="hybrid_jev" if strategy == "hybrid_jev" else "legacy",
                embedding=strategy != "lexical_jev",
                judge=not control,
            )
            with controls(strategy) if control else nullcontext():
                result = comparison.run(
                    client,
                    args.bundle,
                    state / f"{strategy}.sqlite",
                    strategy,
                    jobs=2,
                    retry=args.retry,
                    run_id=args.run_id,
                )
            with store.connect() as db:
                if generation(db) != snapshot:
                    raise ValueError("Changed isolated catalog")
            result["title_coverage"] = coverage
            _save(state, strategy, result)
            print(json.dumps(result, allow_nan=False), flush=True)
            failed |= result["products"]["passed"] != 295 or result["suites"]["pairs"]["passed"] != 28
    return int(failed)


def main(argv=None):
    parser = comparison.meter.Options(description=__doc__, allow_abbrev=False)
    parser.add_argument("--live", required=True, action="store_true")
    parser.add_argument("--isolated-home", required=True, type=Path)
    parser.add_argument("--bundle", required=True, type=Path)
    parser.add_argument("--state-dir", required=True, type=Path)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--retry", action="store_true")
    args = parser.parse_args(argv)
    try:
        return execute(args)
    except Exception:  # noqa: BLE001 - never echo paths, questions or provider diagnostics
        print('{"error":"isolated_comparison_failed"}')
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
