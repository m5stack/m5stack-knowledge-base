"""Probe the live facts API against the frozen Core sample.

Environment: BASE_URL, KB_TOKEN_FILE, optional KB_CA_FILE. The request contains
only the source scope, model and attribute. Neither the token nor arbitrary
HTTP responses, exception text, addresses or filenames enter the JSON report.
"""

from __future__ import annotations

import hashlib
import json
import os
import ssl
import sys
import time
from pathlib import Path

import httpx


def payload(dataset: dict, case: dict) -> dict:
    return {
        "collections": [dataset["collection"]],
        "filters": {"product": case["product"]},
        "attribute": case["attribute"],
        "limit": 1,
    }


def assess(dataset: dict, case: dict, response: dict) -> list[str]:
    """Check the top-ranked cell, its qualifiers, and its exact document revision."""
    if not isinstance(response, dict) or response.get("outcome") != "found":
        return ["outcome"]
    rows = response.get("results")
    if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
        return ["missing"]
    row = rows[0]
    citation = row.get("citation")
    if not isinstance(citation, dict) or not isinstance(row.get("value"), str):
        return ["schema"]
    source = dataset["sources"][case["product"]]
    # In-cell conditions must survive projection, even when the extracted value
    # starts with a chip code or quantity and appears otherwise plausible.
    value = " ".join(row["value"].split())
    checks = {
        "product": row.get("product") == case["product"],
        "attribute": row.get("attribute") == case["label"],
        "value": case["value"] in value,
        "unit": "unit" in row and row["unit"] == case["unit"],
        "qualifiers": all(part in value for part in case["qualifiers"]),
        "cell": hashlib.sha256(value.encode()).hexdigest() == case["cell_sha256"],
        "location": citation.get("line_start") == citation.get("line_end") == case["line"]
        and citation.get("column") == case["column"],
        "revision": bool(citation.get("asset_id") and citation.get("doc_id"))
        and type(citation.get("revision")) is int
        and citation["revision"] > 0,
        "collection": citation.get("collection") == dataset["collection"],
        "source_rev": citation.get("source_rev") == dataset["source_rev"],
        "sha256": citation.get("sha256") == source["sha256"],
    }
    return [name for name, passed in checks.items() if not passed]


def evaluate(client: httpx.Client, dataset: dict) -> dict:
    rows = []
    for case in dataset["cases"]:
        started = time.perf_counter()
        status = None
        try:
            res = client.post("/api/v1/facts", json=payload(dataset, case))
            status = res.status_code
            errors = assess(dataset, case, res.json()) if status == 200 else ["http"]
        except httpx.HTTPError:
            errors = ["transport"]
        except (ValueError, TypeError):
            errors = ["response"]
        rows.append(
            {
                "id": case["id"],
                "http_status": status,
                "result": "FAIL" if errors else "PASS",
                "failed_checks": errors,
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
            }
        )
    return {
        "source_rev": dataset["source_rev"],
        "total": len(rows),
        "passed": sum(not r["failed_checks"] for r in rows),
        "cases": rows,
    }


def run(evaluator) -> int:
    try:
        url = httpx.URL(os.environ["BASE_URL"])
        if url.username or url.password or url.query or url.fragment or not url.host:
            raise ValueError
        if url.scheme != "https" and not (
            url.scheme == "http" and url.host in {"localhost", "127.0.0.1", "::1"}
        ):
            raise ValueError
        token = Path(os.environ["KB_TOKEN_FILE"]).read_text().strip()
        if not token or not token.isascii() or not token.isprintable():
            raise ValueError
        context = ssl.create_default_context(cafile=os.getenv("KB_CA_FILE") or None)
        dataset = json.loads(Path(__file__).with_name("core-facts.json").read_text(encoding="utf-8"))
        with httpx.Client(
            base_url=url,
            headers={"Authorization": f"Bearer {token}"},
            verify=context,
            trust_env=False,
            follow_redirects=False,
            timeout=15,
        ) as client:
            report = evaluator(client, dataset)
    except (KeyError, ValueError, httpx.InvalidURL, OSError):
        print(json.dumps({"error": "Check BASE_URL, KB_TOKEN_FILE, KB_CA_FILE and fixture"}))
        return 2
    print(json.dumps(report, indent=2))
    return int(report["passed"] != report["total"])


def main() -> int:
    return run(evaluate)


if __name__ == "__main__":
    sys.exit(main())
