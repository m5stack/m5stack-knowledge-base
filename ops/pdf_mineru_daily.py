"""Run a private, restartable MinerU queue. Dry-run unless explicitly applied."""

from __future__ import annotations

import argparse
import fcntl
import io
import json
import os
import re
import sqlite3
import stat
import tempfile
from collections import Counter
from contextlib import redirect_stdout
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from fastapi import HTTPException

from kb import originals, pdf_hints
from kb.db import Store
from ops import pdf_layout, pdf_mineru

ZONE = ZoneInfo("Asia/Shanghai")
BATCH_SIZE = 8
SHA = re.compile("[0-9a-f]{64}")
ERRORS = (
    OSError,
    ValueError,
    RuntimeError,
    LookupError,
    TypeError,
    AttributeError,
    OverflowError,
    sqlite3.Error,
    HTTPException,
    httpx.HTTPError,
)


def _today():
    return datetime.now(ZONE).date()


def _write(path, data):
    """An acknowledged reservation must survive process and machine restarts."""
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(json.dumps(data, sort_keys=True).encode())
            f.flush()
            os.fsync(f.fileno())
            os.replace(temp, path)
            originals.sync_dir(path.parent)
        finally:
            temp.unlink(missing_ok=True)


def _read(path):
    if path.is_symlink() or path.stat().st_size > 4 * 1024**2:
        raise ValueError("Invalid state")
    return json.loads(path.read_bytes(), object_pairs_hook=pdf_hints._object)


def _ledger(path, day, used):
    # Only advance to a later day. Never clear a corrupt ledger or move
    # backwards after a clock adjustment, which could grant another budget.
    ledger = {"date": day.isoformat(), "external": used, "attempts": {}}
    if path.exists() or path.is_symlink():
        old = _read(path)
        saved = date.fromisoformat(old["date"])
        if saved > day:
            raise ValueError("Clock moved backwards")
        if saved == day:
            attempts = old["attempts"]
            if (
                type(old["external"]) is not int
                or old["external"] < 0
                or not isinstance(attempts, dict)
                or any(not SHA.fullmatch(h) or type(n) is not int or n < 1 for h, n in attempts.items())
            ):
                raise ValueError("Invalid ledger")
            old["external"] = max(used, old["external"])
            return old
        # A frequently failing large PDF must not starve the rest of the queue.
        ledger["previous"] = list(old.get("attempts") or {})
        if "recovery" in old:
            ledger["recovery"] = old["recovery"]
    return ledger


def _token(path):
    if not path or not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("Expected a private token file")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as f:
        info = os.fstat(f.fileno())
        if info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_size > 8192:
            raise ValueError("Invalid token permissions")
        key = f.read().decode("ascii").strip()
    if not key or not key.isprintable() or any(c.isspace() for c in key):
        raise ValueError("Invalid token")
    return key


def _cached(cache, h, pages):
    # Empty hints are a valid successful parse, e.g. a one-page drawing.
    stats = Counter()
    pdf_layout.suggestions(cache, h, pages, stats)
    return bool(stats["mineru_files"])


class Queue:
    def __init__(self, args):
        self.args = args
        self.cache = args.cache
        self.day = _today()
        self.ledger_path = self.cache / "daily-ledger.json"
        self.ledger = _ledger(self.ledger_path, self.day, args.used_today)
        self.attempts = self.ledger["attempts"]
        self.previous = set(self.ledger.get("previous", []))
        self.recovery_error = None
        self.store = Store.from_env()
        with self.store.connect() as db:
            self.assets = pdf_mineru.inventory(self.store, db)
        self.withheld = 0
        if args.scope:
            scope = _read(args.scope)
            if (
                not isinstance(scope, dict)
                or not scope
                or any(not SHA.fullmatch(h) or type(n) is not int or n < 1 for h, n in scope.items())
            ):
                raise ValueError("Invalid inventory snapshot")
            self.assets = {h: a for h, a in self.assets.items() if scope.get(h) == a["media"]["pages"]}
            self.withheld = len(scope) - len(self.assets)
        self.pages = {h: a["media"]["pages"] for h, a in self.assets.items()}
        if any(
            not SHA.fullmatch(h) or self.assets[h]["sha256"] != h or type(n) is not int or n <= 0
            for h, n in self.pages.items()
        ):
            raise ValueError("Invalid inventory")
        self.cached = {h for h, n in self.pages.items() if _cached(self.cache, h, n)}
        self.initial = self.cached.copy()
        self.failed = set(self.attempts).intersection(self.pages) - self.cached
        self.pending_file = self.cache / "pending.json"
        self.oversize = {h for h, n in self.pages.items() if n > args.pages and h not in self.cached}

    @property
    def used(self):
        return self.ledger["external"] + sum(self.attempts.values())

    def report(self, state, **extra):
        data = {
            "date": self.day.isoformat(),
            "state": state,
            "limit_pages": self.args.pages,
            "withheld_files": self.withheld,
            "used_pages": self.used,
            "available_pages": max(0, self.args.pages - self.used),
            "pending": self.pending_file.exists(),
            "recovery_error": self.recovery_error,
            **extra,
        }
        for label, keys in (
            ("total", self.pages),
            ("remaining", self.pages.keys() - self.cached),
            ("cached", self.cached),
            ("success", self.cached - self.initial),
            ("failed", self.failed),
            ("oversize", self.oversize),
        ):
            data[label + "_files"] = len(keys)
            data[label + "_pages"] = sum(self.pages[h] for h in keys)
        if self.args.apply:
            _write(self.cache / "daily-status.json", data)
        print(json.dumps(data, sort_keys=True), flush=True)

    def select(self):
        budget = self.args.pages - self.used
        picked = []

        def order(h):
            return h in self.previous, not self.assets[h]["media"].get("ocr_pages"), -self.pages[h], h

        for h in sorted(self.pages.keys() - self.cached - self.failed, key=order):
            if self.pages[h] <= budget:
                picked.append(h)
                budget -= self.pages[h]
                if not budget or len(picked) == BATCH_SIZE:
                    break
        return picked

    def retire(self, reason):
        # Keep only the last unusable checkpoint, never edit usage reservations.
        self.recovery_error = reason
        if self.pending_file.exists() or self.pending_file.is_symlink():
            os.replace(self.pending_file, self.cache / "stale-pending.json")
            originals.sync_dir(self.cache)

    def checkpoint(self):
        job = _read(self.pending_file)
        if not re.fullmatch("[a-zA-Z0-9-]{10,80}", job["batch"]):
            raise ValueError("Invalid batch")
        pending = {}
        offsets = {}
        for name, h in job["keys"].items():
            if h not in self.assets or h in self.cached:
                continue
            start = pdf_mineru._start(name)
            parts = offsets.setdefault(h, set())
            if start % pdf_mineru.PART_PAGES or start >= self.pages[h] or start in parts:
                raise ValueError("Invalid pending range")
            parts.add(start)
            pending[name] = self.assets[h]
        # A crash between split uploads can leave an incomplete document.
        # collect() cannot assemble a useful cache from only some of its parts.
        for name, asset in list(pending.items()):
            h = asset["sha256"]
            if len(offsets[h]) < len(range(0, self.pages[h], pdf_mineru.PART_PAGES)):
                del pending[name]
                self.recovery_error = "IncompleteUpload"
        if not pending:
            if self.recovery_error:
                self.retire(self.recovery_error)
            else:
                self.pending_file.unlink()
            return None
        return job["batch"], pending

    def resume(self):
        if not self.pending_file.exists() and not self.pending_file.is_symlink():
            return None
        try:
            return self.checkpoint()
        except (ValueError, LookupError, TypeError, AttributeError, RecursionError) as e:
            self.retire(type(e).__name__)
            return None

    def recover(self, client, key, batch_id, pending):
        hashes = {a["sha256"] for a in pending.values()}
        marker = self.ledger.get("recovery", {})
        tries = marker["tries"] if marker.get("batch") == batch_id else 0
        # Record before polling in case the supervisor kills a stuck process.
        if tries >= 2:
            self.retire("RecoveryExhausted")
            return
        self.ledger["recovery"] = {"batch": batch_id, "tries": tries + 1}
        _write(self.ledger_path, self.ledger)
        self.failed -= hashes
        self.report("resuming", batch_files=len(hashes))
        try:
            with redirect_stdout(io.StringIO()):
                pdf_mineru.collect(client, key, batch_id, pending, self.cache)
        except ERRORS as e:
            if not tries and hashes.intersection(self.attempts):
                # Allow one more same-day GET after a transient outage.
                raise
            self.retire(type(e).__name__)
        finally:
            self.update(hashes)

    def update(self, hashes):
        for h in hashes:
            if _cached(self.cache, h, self.pages[h]):
                self.cached.add(h)
                self.failed.discard(h)
            elif h in self.attempts:
                self.failed.add(h)

    def guard(self, request):
        # A long batch can cross midnight. Finish GETs, but do not transmit
        # any new documents against yesterday's reservation.
        if request.method in {"POST", "PUT"} and _today() != self.day:
            raise RuntimeError("Day changed")

    def run(self):
        if not self.args.apply:
            self.report("dry_run", planned_batch_files=len(self.select()))
            return
        _write(self.ledger_path, self.ledger)
        prior = self.resume()
        if prior or self.select():
            key = _token(self.args.token_file)
            with httpx.Client(
                timeout=65,
                trust_env=False,
                follow_redirects=False,
                event_hooks={"request": [self.guard]},
            ) as client:
                if prior:
                    self.recover(client, key, *prior)
                while _today() == self.day and (picked := self.select()):
                    # Reserve the whole original including every upload piece.
                    # A timeout may follow a successful PUT. Never refund it.
                    self.attempts.update((h, self.pages[h]) for h in picked)
                    _write(self.ledger_path, self.ledger)
                    self.report("submitting", batch_files=len(picked))
                    try:
                        with redirect_stdout(io.StringIO()):
                            pdf_mineru.batch(
                                client, key, self.store, [self.assets[h] for h in picked], self.cache
                            )
                    finally:
                        self.update(picked)
        if len(self.cached) == len(self.pages):
            self.report("withheld" if self.withheld else "complete")
        elif _today() != self.day:
            self.report("day_changed")
        elif not self.pages.keys() - self.cached - self.oversize:
            self.report("oversize")
        elif self.failed:
            self.report("retry_tomorrow")
        else:
            self.report("quota")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    parser.add_argument("--pages", type=int, required=True, help="Daily page ceiling in Asia/Shanghai")
    parser.add_argument(
        "--used-today",
        type=int,
        default=0,
        help="Pages already used outside this queue today. Repeated values take the maximum.",
    )
    parser.add_argument(
        "--scope", type=Path, help="Limit to a frozen JSON map of approved SHA-256 to page count"
    )
    parser.add_argument("--token-file", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    if args.pages < 1 or args.used_today < 0:
        parser.error("Expected a positive limit and nonnegative external usage")
    mask = os.umask(0o077)
    try:
        if not args.apply:
            Queue(args).run()
            return
        args.cache.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (args.cache / "daily.lock").open("ab") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print(json.dumps({"state": "busy"}), flush=True)
                return
            q = Queue(args)
            try:
                q.run()
            except ERRORS as e:
                q.report("error", error=type(e).__name__)
                raise SystemExit(1) from None
    except ERRORS as e:
        # Library exceptions may carry signed URLs, file paths or provider text.
        print(json.dumps({"state": "error", "error": type(e).__name__}), flush=True)
        raise SystemExit(1) from None
    finally:
        os.umask(mask)


if __name__ == "__main__":
    main()
