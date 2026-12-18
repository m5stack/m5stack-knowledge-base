"""Compare each authorized pilot download against its original approved input bytes."""

import argparse
import hashlib
import json
import os
import ssl
import time
from pathlib import Path
from urllib.parse import unquote

import httpx


def evaluate(client, plan, *, mcp=False):
    if not __debug__:
        raise RuntimeError("Original verification requires Python assertions")
    rows = []
    for source in json.loads(plan.read_text())["sources"]:
        for entry in source["entries"]:
            path = entry["path"]
            filters = {"path": path}
            if source["collection"].startswith("code:"):
                filters["commit"] = source["source_rev"]
            query = {"collections": [source["collection"]], "filters": filters}
            start = time.monotonic()
            if mcp:

                def call(tool, args):
                    response = client.post(
                        "/mcp",
                        json={
                            "jsonrpc": "2.0",
                            "id": 1,
                            "method": "tools/call",
                            "params": {"name": tool, "arguments": args},
                        },
                    )
                    assert response.status_code == 200
                    res = response.json()["result"]
                    assert not res["isError"]
                    return res["structuredContent"]

                result = call("find_files", query)
            else:
                response = client.post("/api/v1/files/search", json=query)
                assert response.status_code == 200
                result = response.json()
            assert result.get("outcome") == "found" and len(result["results"]) == 1
            asset = result["results"][0]
            if mcp:
                chosen = call("get_original_file", {"asset_id": asset["asset_id"]})
                assert (
                    chosen["asset_id"] == asset["asset_id"] and chosen["revision"] == asset["revision"]
                )
                asset = chosen
            binding = [
                source["collection"],
                source["source_rev"],
                path,
                asset["doc_id"],
                asset["revision"],
                asset["asset_id"],
            ]
            assert asset["collection"] == source["collection"]
            assert asset["source_rev"] == source["source_rev"]
            assert asset["filename"] == Path(path).name
            expected_path = path
            if source["collection"].startswith("code:"):
                assert asset["repo"] == source["collection"][5:]
                assert asset["commit"] == source["source_rev"]
                expected_path = source["source_rev"] + "/" + path
            if "path" in asset:
                assert asset["path"] == expected_path
            if "path_in_repo" in asset:
                assert asset["path_in_repo"] == path
            row = {
                "collection": source["collection"],
                "input": len(rows) + 1,
                "revision": asset["revision"],
                "availability": asset["availability"],
                # The first three fields survive a fresh import into an
                # independently initialized library. Never publish raw paths.
                "source_binding_sha256": hashlib.sha256(
                    json.dumps(binding[:3], separators=(",", ":")).encode()
                ).hexdigest(),
                "binding_sha256": hashlib.sha256(
                    json.dumps(binding, separators=(",", ":")).encode()
                ).hexdigest(),
            }
            if entry.get("reference_only") or source.get("connector") == "references":
                assert asset["availability"] == "reference_only" and "links" not in asset
            else:
                assert asset["availability"] == "available"
                original = (plan.parent / source["root"] / path).read_bytes()
                link = asset["links"]["original"]
                assert link == "/api/v1/files/" + asset["asset_id"] + "/original"
                download = time.monotonic()
                with client.stream("GET", link) as r:
                    assert r.status_code == 200 and "no-store" in r.headers["cache-control"]
                    assert (
                        unquote(r.headers["content-disposition"].split("''", 1)[1]) == asset["filename"]
                    )
                    iterator = r.iter_bytes()
                    first = next(iterator, b"")
                    row["first_byte_ms"] = round(1000 * (time.monotonic() - download), 2)
                    data = first + b"".join(iterator)
                    assert hashlib.sha256(data).hexdigest() == entry["sha256"] == asset["sha256"]
                    assert r.headers["x-content-sha256"] == asset["sha256"]
                    assert r.headers["etag"] == '"' + asset["sha256"] + '"'
                    assert data == original and len(data) == asset["size_bytes"]
                    row.update(size_bytes=len(data), sha256=asset["sha256"])
            row.update(elapsed_ms=round(1000 * (time.monotonic() - start), 2))
            rows.append(row)
    downloads = [r for r in rows if r["availability"] == "available"]
    return {
        "protocol": "mcp" if mcp else "http",
        "downloads": len(downloads),
        "verified_bytes": sum(r["size_bytes"] for r in downloads),
        "references": len(rows) - len(downloads),
        "rows": rows,
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("plan", type=Path)
    p.add_argument("--mcp", action="store_true")
    args = p.parse_args()
    url = httpx.URL(os.environ["BASE_URL"])
    if url.scheme != "https" and url.host not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("Use HTTPS")
    token = Path(os.environ["KB_TOKEN_FILE"]).read_text().strip()
    with httpx.Client(
        base_url=url,
        trust_env=False,
        verify=ssl.create_default_context(cafile=os.getenv("KB_CA_FILE")),
        headers={"Authorization": "Bearer " + token},
    ) as client:
        print(json.dumps(evaluate(client, args.plan, mcp=args.mcp), indent=2))
