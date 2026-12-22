"""Prepare, preview and publish a complete screened internal Markdown snapshot."""

from __future__ import annotations

import os
import sqlite3
import subprocess
from pathlib import Path

from fastapi import HTTPException

from kb.client.fetch_original import Parser
from kb.db import Store, canonical
from ops import center_sync
from ops.portal_source import COLLECTION, SOURCE, load_bundle, prepare, read_page

PORTAL = center_sync.Publication(COLLECTION, SOURCE, SOURCE, "doc/", "portal", load_bundle, read_page)


def refresh(store, folder, *, expected=None, allow_withdrawals=False):
    return center_sync.refresh(
        store,
        folder,
        channel=PORTAL,
        expected=expected,
        allow_withdrawals=allow_withdrawals,
    )


def main(argv=None):
    os.umask(0o077)
    parser = Parser(description=__doc__, allow_abbrev=False)
    actions = parser.add_subparsers(dest="command", required=True)
    build = actions.add_parser("prepare", allow_abbrev=False)
    build.add_argument("output", type=Path)
    build.add_argument("docs", type=Path)
    build.add_argument("target")
    build.add_argument("--previous")
    build.add_argument(
        "--reading-notes", type=Path, help="Private, reviewed instructions for screened copies"
    )
    actions.add_parser("preview", allow_abbrev=False).add_argument("bundle", type=Path)
    apply = actions.add_parser("apply", allow_abbrev=False)
    apply.add_argument("bundle", type=Path)
    apply.add_argument("--expect", required=True)
    apply.add_argument("--allow-withdrawals", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "prepare":
            result = prepare(
                args.output, args.docs, args.target, args.previous, reading_notes=args.reading_notes
            )
        else:
            result = refresh(
                Store.from_env(),
                args.bundle,
                expected=getattr(args, "expect", None),
                allow_withdrawals=getattr(args, "allow_withdrawals", False),
            )
        print(canonical(result))
        return 1 if result.get("blocked") else 0
    except HTTPException as exc:
        # Private data and paths can occur in validation exceptions.
        print(canonical({"error": "portal_check_failed", "status": exc.status_code}))
        return 2
    except (OSError, ValueError, KeyError, subprocess.SubprocessError, sqlite3.DatabaseError):
        print(canonical({"error": "invalid_portal_source_or_store"}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
