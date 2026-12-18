"""Add the license and documentation anchors to a previously imported CoreS3 STL.

    python -m ops.pin_core_structure NEW_OUT DOCS APPROVED_STL

Only prepares a single-document M5_Hardware plan. The previous pilot must already
include the separately published M5_Hardware license from the same commit.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from kb.db import canonical, digest
from kb.importer import read_local

from .prepare_pilot import LIMIT, MECH, MECH_PATH, MECH_SHA, core_structure


def prepare(out, docs, stl):
    raw = read_local(stl.parent, stl.name, LIMIT)
    if hashlib.sha256(raw).hexdigest() != MECH_SHA:
        raise ValueError("Unexpected original")
    entry = {"path": MECH_PATH, "metadata": core_structure(docs), "sha256": MECH_SHA}
    plan = {
        "sources": [
            {
                "collection": "design-sources",
                "source": "M5_Hardware",
                "source_rev": MECH,
                "root": "source",
                "entries": [entry],
            }
        ]
    }
    body = canonical(plan) + "\n"
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    file = out / "source" / MECH_PATH
    file.parent.mkdir(mode=0o700, parents=True)
    file.write_bytes(raw)
    (out / "plan.json").write_text(body, encoding="utf-8")
    return {"plan_sha256": digest(body), "sha256": MECH_SHA, "size_bytes": len(raw)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("out", "docs", "stl"):
        parser.add_argument(name, type=Path)
    print(json.dumps(prepare(**vars(parser.parse_args()))))
