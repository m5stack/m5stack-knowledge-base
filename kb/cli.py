"""Local operations and authenticated read-only clients for HTTP and MCP."""

import argparse
import gc
import os
import sys
from pathlib import Path

import uvicorn
from fastapi import HTTPException

from .access import bootstrap
from .db import Store


def _initialize(store, output):
    from .originals import sync_dir

    created = None

    def deliver(value):
        nonlocal created
        if output is None:
            print(value, flush=True)
            return
        with output.open("x") as out:
            created = os.fstat(out.fileno())
            line = value + "\n"
            if out.write(line) != len(line):
                raise OSError("Incomplete credential output")
            out.flush()
            os.fsync(out.fileno())
        sync_dir(output.parent)
        if not os.path.samestat(created, output.lstat()):
            raise OSError("Credential output changed")

    try:
        # 文件关闭和父目录同步也必须在初始化事务提交前完成。
        bootstrap(store, deliver=deliver)
    except BaseException:
        if created is not None:
            try:
                if os.path.samestat(created, output.lstat()):
                    output.unlink()
            except FileNotFoundError:
                pass
        raise


def main():
    os.umask(0o077)
    if len(sys.argv) > 1 and sys.argv[1] in ("query", "find", "get", "read", "center"):
        from .client import fetch_original, query, read

        if sys.argv[1] == "center":
            from .client.center import main as center_command

            raise SystemExit(center_command(sys.argv[2:]))
        if sys.argv[1] == "query":
            raise SystemExit(query.main(sys.argv[2:]))
        if sys.argv[1] == "read":
            raise SystemExit(read.main(sys.argv[2:]))
        raise SystemExit(fetch_original.main(sys.argv[1:]))
    parser = argparse.ArgumentParser(
        prog="kb",
        description=__doc__,
        epilog="Remote commands: kb center, kb query, kb find, kb get and kb read. Use --help after a command.",
    )
    commands = parser.add_subparsers(dest="action", required=True)
    init = commands.add_parser("init")
    init.add_argument("--output", type=Path, help="Write the one-time credential to a new 0600 file")
    commands.add_parser("migrate")
    commands.add_parser("verify")
    policy = commands.add_parser("review-policy", help="Inspect or bind review files offline")
    policy.add_argument("--expect", help="Current review head from the preview, initially unbound")
    policy.add_argument("--apply", help="Reviewed candidate digest from the same preview")
    vectors = commands.add_parser("titles", help="Build or inspect the optional title-only vectors")
    options = vectors.add_mutually_exclusive_group()
    options.add_argument("--status", action="store_true")
    options.add_argument("--watch", action="store_true", help="Keep up with new title revisions")
    commands.add_parser("build-index").add_argument("target", type=Path)
    commands.add_parser("backfill-pdf-pages", help="Verify and populate PDF page offsets in place")
    switch = commands.add_parser("switch-index")
    switch.add_argument("source", type=Path)
    switch.add_argument("--save-current", type=Path)
    switch.add_argument("--for-parser", help="Expected parser when rolling back a stopped deployment")
    commands.add_parser("incidents")
    repair = commands.add_parser("repair")
    repair.add_argument("sha256", help="Object digest reported by 'kb incidents'")
    repair.add_argument("source", type=Path, help="Trusted replacement with the exact original bytes")
    snapshot = commands.add_parser("backup")
    snapshot.add_argument("target", type=Path)
    snapshot.add_argument("--link-from", type=Path, help="Reuse verified objects from a closed backup")
    snapshot.add_argument("--manifest-sha256", help="Trusted manifest digest for --link-from")
    inspect = commands.add_parser("verify-backup")
    inspect.add_argument("snapshot", type=Path)
    inspect.add_argument("--manifest-sha256", help="Expected digest from a trusted backup receipt")
    recovery = commands.add_parser("restore")
    recovery.add_argument("snapshot", type=Path)
    recovery.add_argument("target", type=Path)
    recovery.add_argument("--manifest-sha256", help="Expected digest from a trusted backup receipt")
    worker = commands.add_parser("worker")
    worker.add_argument("--once", action="store_true")
    ingest = commands.add_parser("import")
    ingest.add_argument("plan", type=Path)
    serve = commands.add_parser("serve")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--cert")
    serve.add_argument("--key")
    args = parser.parse_args()
    store = None if args.action == "verify-backup" else Store.from_env()
    try:
        if args.action == "init":
            _initialize(store, args.output)
        elif args.action == "migrate":
            store.migrate()
        elif args.action == "review-policy":
            from .db import canonical
            from .review_policy import configure

            print(canonical(configure(store, args.expect, args.apply)))
        elif args.action == "titles":
            import sqlite3

            from .db import canonical
            from .models import Runtime, Settings, Unavailable
            from .review_policy import require
            from .vectors import maintain, refresh, status

            require(store)
            if args.watch:
                return maintain(store)
            rt = Runtime(store.root, Settings.from_env())
            try:
                print(canonical(status(store, rt) if args.status else refresh(store, rt)))
            except (Unavailable, sqlite3.Error, OSError) as exc:
                parser.error(str(exc) if isinstance(exc, Unavailable) else "Title cache unavailable")
            finally:
                rt.close()
        elif args.action == "backfill-pdf-pages":
            import sqlite3

            from .db import canonical
            from .indexes import backfill_pdf_pages

            try:
                print(canonical(backfill_pdf_pages(store)))
            except sqlite3.Error:
                parser.error("PDF index unavailable or damaged, check the current index")
        elif args.action in ("build-index", "switch-index"):
            from .db import canonical
            from .indexes import build_index, switch_index

            if args.action == "build-index":
                report = build_index(store, args.target)
            else:
                report = switch_index(
                    store, args.source, previous=args.save_current, parser=args.for_parser
                )
            print(canonical(report))
        elif args.action in ("backup", "restore", "verify", "incidents", "repair", "verify-backup"):
            from .db import canonical
            from .recovery import backup, incidents, repair_original, restore, verify, verify_backup

            if args.action == "backup":
                report = backup(
                    store, args.target, link_from=args.link_from, expected=args.manifest_sha256
                )
            elif args.action == "verify-backup":
                report = verify_backup(args.snapshot, expected=args.manifest_sha256)
            elif args.action == "restore":
                report = restore(store, args.snapshot, args.target, expected=args.manifest_sha256)
            elif args.action == "incidents":
                report = incidents(store)
            elif args.action == "repair":
                report = repair_original(store, args.sha256, args.source)
            else:
                report = verify(store)
            print(canonical(report))
        elif args.action == "worker":
            from .worker import run

            print(run(store, once=args.once))
        elif args.action == "import":
            from .db import canonical
            from .importer import import_plan

            for report in import_plan(store, args.plan):
                print(canonical(report), flush=True)
        elif args.action == "serve":
            if args.host not in ("localhost", "127.0.0.1", "::1") and not (args.cert and args.key):
                parser.error("Provide a TLS certificate and private key for non-loopback listeners")
            if not (store.root / "manifest.sqlite").exists():
                parser.error("Run kb init first")
            from .app import create_app

            # Tune only the standalone server. Embedded ASGI apps, workers
            # and clients must never change a host interpreter's GC policy.
            limit = os.getenv("KB_SERVER_GC_THRESHOLD")
            initial = gc.get_threshold()
            if limit is not None:
                if not (
                    limit.isascii()
                    and limit.isdecimal()
                    and len(limit) <= 5
                    and 700 <= int(limit) <= 50000
                ):
                    parser.error("KB_SERVER_GC_THRESHOLD must be an integer from 700 to 50000")
                gc.set_threshold(int(limit), *initial[1:])
            try:
                uvicorn.run(
                    create_app(store),
                    host=args.host,
                    port=args.port,
                    # Give the HTTP and MCP clients' five-second idle pools time
                    # to retire a connection before the server closes its side.
                    timeout_keep_alive=15,
                    access_log=False,
                    proxy_headers=False,
                    ssl_certfile=args.cert,
                    ssl_keyfile=args.key,
                )
            finally:
                if limit is not None:
                    gc.set_threshold(*initial)
    except HTTPException as exc:
        parser.error(exc.detail)


if __name__ == "__main__":
    main()
