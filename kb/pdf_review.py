"""Operator decisions by exact PDF bytes. Only project the serving view.

Never alter the immutable manifest, originals, extraction proofs or restore
path. Install a private JSON decision file and restart to change the view.
A new PDF at an existing URL cannot inherit its predecessor's approval.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType


def _unique(entries):
    result = dict(entries)
    if len(result) != len(entries):
        raise ValueError("Duplicate PDF review decision")
    return result


@dataclass(frozen=True)
class Review:
    decisions: Mapping[str, str] | None = None

    @classmethod
    def from_env(cls):
        configured = os.getenv("KB_PDF_REVIEW_FILE")
        if configured is None:
            # Standalone installations without a product bundle retain their original behavior.
            return cls()
        return cls.load(Path(configured))

    @classmethod
    def load(cls, path: Path):
        if not path.is_absolute() or not path.is_file():
            raise ValueError("Expected an absolute PDF review file")
        data = json.loads(path.read_bytes(), object_pairs_hook=_unique)
        if (
            not isinstance(data, dict)
            or not data
            or any(
                not re.fullmatch("[0-9a-f]{64}", key)
                or value not in ("approved", "intranet_only", "source_only")
                for key, value in data.items()
            )
        ):
            raise ValueError("Invalid PDF review decisions")
        return cls(MappingProxyType(data))

    def project(self, asset):
        handbook = asset.get("source") == "embedded-handbook" and asset.get("ext") == "pdf"
        if not (sha := asset.get("sha256")):
            return asset
        decisions = self.decisions or {}
        reviewed_pdf = (
            self.decisions is not None
            and asset.get("source") == "product-media"
            and asset.get("ext") == "pdf"
        )
        mode = decisions.get(sha, "source_only" if handbook or reviewed_pdf else "approved")
        # Descriptions inherit the strictest current decision across all
        # sheets. Reconfiguration cannot erase the restriction at issuance.
        if sources := asset.get("schematic_sources"):
            modes = {mode, asset.get("schematic_notice")}
            for sheet in sources:
                reviewed = self.decisions is not None and sheet["role"] == "pdf"
                modes.add(decisions.get(sheet["sha256"], "source_only" if reviewed else "approved"))
            if "source_only" in modes:
                mode = "source_only"
            elif "intranet_only" in modes:
                mode = "intranet_only"
        if mode == "approved":
            return asset
        # Apply to duplicates and historical revisions too. Binding metadata
        # (including the reviewed digest) remains independently verifiable.
        item = {**asset, "distribution_notice": mode}
        if mode == "source_only":
            item.update(availability="reference_only", parse_status="skipped")
            item.pop("links", None)
        return item
