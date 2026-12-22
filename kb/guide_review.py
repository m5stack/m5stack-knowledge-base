"""Hold individual public tutorials for source review, without editing the snapshot.

A bad copy can be correct at another route (for example, another product).
Check the route as well as the bytes. Product pages can carry link notices,
but tutorial holds never apply to them, employee documentation or UIFlow sources.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

REASONS = frozenset({"wrong_product", "wrong_title", "wrong_example", "claim_conflict"})
MANUAL = frozenset({"check_title", "check_claim", "check_uart_pins", "check_printer_commands"})
HIDE_ALIASES = frozenset({"check_revision", "check_title"})
NOTICES = MANUAL | {"wrong_link", "check_revision", "check_identifier"}


def allows_move(before, after):
    """Require an explicit destination decision for a reviewed, byte-identical move."""
    if after == "approved" or after in REASONS:
        return True
    if after not in NOTICES:
        return False
    if before == "approved":
        return True
    # A notice must not reopen withheld text, broaden automatic recommendations
    # or reintroduce a title-derived alias that the earlier review suppressed.
    return (
        before in NOTICES
        and (before not in MANUAL or after in MANUAL)
        and (before not in HIDE_ALIASES or after in HIDE_ALIASES)
    )


def eligible(asset, query):
    """A local conflict may be inspected deliberately, not proposed as an answer."""
    return not asset.get("guide_review") and (
        asset.get("guide_notice") not in MANUAL
        or not query.q.strip()
        or bool(query.filters.keys() & {"path", "path_in_repo", "asset_id"})
    )


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate tutorial review key")
    return result


@dataclass(frozen=True)
class GuideReview:
    # Paths use the same relative form as docs-center's public catalogue.
    decisions: Mapping[str, Mapping[str, str]] | None = None

    @classmethod
    def from_env(cls):
        configured = os.getenv("KB_GUIDE_REVIEW_FILE")
        if configured is None:
            return cls()
        path = Path(configured)
        if not path.is_absolute() or not path.is_file():
            raise ValueError("Expected an absolute tutorial review file")
        data = json.loads(path.read_bytes(), object_pairs_hook=_unique)
        if not isinstance(data, dict) or not data:
            raise ValueError("Invalid tutorial decisions")
        for key, choices in data.items():
            if (
                not key.startswith(("en/", "ja/", "zh_CN/", "static/zh_CN/"))
                or not key.endswith(".md")
                or not key.isprintable()
                or any(c in key for c in "\\%?#")
                or any(part in {"", ".", ".."} for part in key.split("/"))
                or not isinstance(choices, dict)
                or not choices
                or any(
                    not re.fullmatch("[0-9a-f]{64}", sha)
                    or not isinstance(reason, str)
                    or reason not in REASONS | NOTICES | {"approved"}
                    or (key.startswith("static/") and reason not in {"approved", "wrong_link"})
                    for sha, reason in choices.items()
                )
            ):
                raise ValueError("Invalid tutorial review decision")
        return cls(MappingProxyType({k: MappingProxyType(v) for k, v in data.items()}))

    def reason(self, path, sha):
        if self.decisions is None or not (versions := self.decisions.get(path)):
            return None
        # Neither a correction nor an old copy inherits a previous approval.
        status = versions.get(sha, "changed")
        return None if status == "approved" else status

    def project(self, asset):
        if self.decisions is None:
            return asset
        path = asset.get("path", "")
        # One Markdown file can appear as a public tutorial and as a verified
        # product protocol. Carry a command warning only for the same bytes.
        if (
            asset.get("collection") == "product-protocols"
            and asset.get("source") == "product-media"
            and path.startswith("static/zh_CN/protocol/")
            and self.reason(path.removeprefix("static/"), asset.get("sha256"))
            == "check_printer_commands"
        ):
            return dict(asset, guide_notice="check_printer_commands", review_required=True)
        if asset.get("collection") == "products-docs" and path.startswith("static/zh_CN/"):
            # A link to the wrong tutorial is not a defect in product facts.
            if self.reason(path, asset.get("sha256")) == "wrong_link":
                return dict(asset, guide_notice="wrong_link")
            return asset
        if (
            asset.get("collection") != "docs-center"
            or path.startswith("static/")
            or not (status := self.reason(path, asset.get("sha256")))
        ):
            return asset
        if status in NOTICES:
            # A stale outbound link need not invalidate the working example.
            row = dict(asset, guide_notice=status, review_required=True)
            if status in HIDE_ALIASES:
                # An ambiguous heading must not supply another revision's SKU.
                row.pop("aliases", None)
                row.pop("related_products", None)
            return row
        row = dict(
            asset,
            guide_review=status,
            review_required=True,
            availability="reference_only",
            parse_status="skipped",
        )
        for key in ("links", "source_url", "aliases", "related_products"):
            row.pop(key, None)
        return row
