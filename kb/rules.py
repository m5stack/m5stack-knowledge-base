"""Publish and query bounded, declarative rules. Rule text is never executed."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import date
from fnmatch import fnmatchcase
from itertools import combinations
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Header, HTTPException, Query, Request
from pydantic import (
    AfterValidator,
    BeforeValidator,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from .access import Identity, Model, Short, relative
from .db import Store, audit, canonical, check, digest, setting, transaction
from .files import link, revision_header
from .originals import ASSET, as_asset, publish, stage, verified_bytes


def _day(value):
    if type(value) is date:
        return value
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError("Expected an absolute date in YYYY-MM-DD")
    return value


def _pattern(value: str) -> str:
    value = relative(value)
    if any("**" in segment and segment != "**" for segment in value.split("/")):
        raise ValueError("** must occupy a whole path segment")
    return value


def _concrete(value: str) -> str:
    if "*" in value or "?" in value:
        raise ValueError("Provide a concrete value")
    return relative(value)


Day = Annotated[date, BeforeValidator(_day)]
Name = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}$")]
Pattern = Annotated[str, Field(max_length=1000), AfterValidator(_pattern)]
Concrete = Annotated[str, Field(max_length=1000), AfterValidator(_concrete)]
Patterns = Annotated[list[Pattern], Field(min_length=1, max_length=64)]


class RulesQuery(Model):
    repo: Concrete
    paths: list[Concrete] = Field(min_length=1, max_length=256)
    action: Name
    branch: Concrete
    as_of: Day

    @field_validator("paths")
    @classmethod
    def distinct(cls, paths):
        return list(dict.fromkeys(paths))


class Scope(Model):
    repos: Patterns
    paths: Patterns
    actions: Patterns
    branches: Patterns


class Rule(Model):
    rule_id: Name
    title: Short | None = None
    statement: Short | None = None
    severity: Literal["must", "must_not", "should"]
    priority: int = Field(default=0, strict=True, ge=-2147483648, le=2147483647)
    scope: Scope
    effective_from: Day
    effective_to: Day | None = None
    owner: Short
    review_at: Day
    status: Literal["active", "retired"] = "active"
    constraint_id: Name | None = None
    conflicts_with: list[Name] = Field(default_factory=list, max_length=128)

    @model_validator(mode="after")
    def consistent(self):
        if not (self.statement or self.title) or not self.owner.strip():
            raise ValueError("A rule needs a statement or title, and an owner")
        if any(text is not None and not text.strip() for text in (self.statement, self.title)):
            raise ValueError("A rule cannot contain a blank statement or title")
        if self.effective_to is not None and self.effective_to <= self.effective_from:
            raise ValueError("Empty effective interval")
        if self.rule_id in self.conflicts_with:
            raise ValueError("Self-conflict is invalid")
        return self


class Publication(Rule):
    expected_revision: int | None = Field(default=None, ge=0, strict=True)


def _matches(pattern: str, value: str) -> bool:
    """Anchored segments. * stays within one segment, ** consumes zero or more."""
    if "*" not in pattern and "?" not in pattern:
        return pattern == value
    parts = value.split("/")
    possible = {0}
    for glob in pattern.split("/"):
        if not possible:
            return False
        if glob == "**":
            possible = set(range(min(possible), len(parts) + 1))
        else:
            # Only * and ? are special. Brackets occur in literal project paths.
            escaped = glob.replace("[", "[[]")
            possible = {i + 1 for i in possible if i < len(parts) and fnmatchcase(parts[i], escaped)}
    return len(parts) in possible


def _best(patterns: list[str], value: str):
    def score(pattern):
        wildcards = pattern.count("*") + pattern.count("?")
        return (int(not wildcards), len(pattern) - wildcards, -wildcards)

    return max((score(p) for p in patterns if _matches(p, value)), default=None)


def _evaluate(rule: Rule, query: RulesQuery):
    if rule.status != "active" or not (rule.effective_from <= query.as_of):
        return None
    if rule.effective_to and query.as_of >= rule.effective_to:
        return None
    ranks = [
        _best(rule.scope.repos, query.repo),
        _best(rule.scope.branches, query.branch),
        _best(rule.scope.actions, query.action),
    ]
    if None in ranks:
        return None
    hits = {p: score for p in query.paths if (score := _best(rule.scope.paths, p)) is not None}
    if not hits:
        return None
    ranks.append(max(hits.values()))
    specificity = tuple(-sum(items) for items in zip(*ranks))
    return (-rule.priority, *specificity, rule.rule_id), list(hits)


def _conflict(a: Rule, b: Rule) -> bool:
    if a.rule_id in b.conflicts_with or b.rule_id in a.conflicts_with:
        return True
    if {a.severity, b.severity} != {"must", "must_not"}:
        return False
    if a.constraint_id or b.constraint_id:
        return a.constraint_id == b.constraint_id
    return (a.statement or a.title).strip() == (b.statement or b.title).strip()


def _published(db, store: Store, day: date):
    # A scheduled revision must not erase today's rule. Once a newer revision
    # takes effect, its expiry/retirement must not revive an older requirement.
    rows = db.execute(
        ASSET
        + """
        AND d.collection='rules' AND a.revision=(
            SELECT max(r.revision) FROM assets r
             WHERE r.doc_id=d.doc_id AND r.revision<=d.current_revision
               AND json_extract(r.metadata,'$.doc_date')<=?
        )""",
        (day.isoformat(),),
    ).fetchall()
    for row in rows:
        item = as_asset(row)
        try:
            rule = Rule.model_validate_json(verified_bytes(store, db, item))
        except (HTTPException, ValidationError) as exc:
            raise HTTPException(503, "Rule original is unavailable or invalid") from exc
        check(
            item["source"] == "rules-admin"
            and item["doc_key"] == rule.rule_id
            and item["doc_date"] == rule.effective_from.isoformat(),
            503,
            "Inconsistent rule manifest",
        )
        yield rule, item


def applicable_rules(db, user: Identity, query: RulesQuery, *, store: Store | None = None) -> dict:
    """Shared HTTP/MCP operation with the same visibility and usage evidence."""
    user.restrict("search", ["rules"])
    user.recheck(db)
    if store is None:
        manifest = db.execute("SELECT file FROM pragma_database_list WHERE name='main'").fetchone()[0]
        check(manifest, 503, "Rule storage unavailable")
        store = Store(Path(manifest).parent)
    generation = setting(db, "catalog_generation")
    show_path = db.execute("SELECT show_path FROM collections WHERE id='rules'").fetchone()[0]
    resolved = query.model_dump(mode="json")
    query_hash = digest(canonical(resolved))
    matches = []
    for rule, item in _published(db, store, query.as_of):
        if match := _evaluate(rule, query):
            rank, paths = match
            matches.append((rank, rule, item, paths))
    matches.sort(key=lambda match: match[0])

    conflicts = {rule.rule_id: [] for _, rule, _, _ in matches}
    for (_, left, _, p), (_, right, _, q) in combinations(matches, 2):
        if not set(p).isdisjoint(q) and _conflict(left, right):
            conflicts[left.rule_id].append(right.rule_id)
            conflicts[right.rule_id].append(left.rule_id)

    results = []
    # Seal each use against the same authorization and manifest generation.
    with nullcontext() if db.in_transaction else transaction(db):
        user.recheck(db)
        check(generation == setting(db, "catalog_generation"), 409, "Catalog changed, repeat the query")
        for _, rule, item, paths in matches:
            citation = {k: item[k] for k in ("collection", "doc_id", "revision", "asset_id", "sha256")}
            citation.update(line_start=1, line_end=1)
            if show_path:
                citation["path"] = item["path"]
            if "rules" in user.allowed("files.read"):
                citation["links"] = link(item["asset_id"])
            # The bounded obligation is the only text field. Scope definitions,
            # administrative metadata and original bytes are not projected.
            results.append(
                {
                    "rule_id": rule.rule_id,
                    "revision": item["revision"],
                    "severity": rule.severity,
                    "statement": rule.statement or rule.title,
                    "priority": rule.priority,
                    "owner": rule.owner,
                    "citation": citation,
                    "matched_paths": paths,
                    "review_at": rule.review_at.isoformat(),
                    "stale": query.as_of >= rule.review_at,
                    "conflicts_with": conflicts[rule.rule_id],
                }
            )
            audit(
                db,
                user.id,
                "rules.use:" + rule.rule_id,
                200,
                collection="rules",
                doc_id=item["doc_id"],
                asset_id=item["asset_id"],
                revision=item["revision"],
                query_hash=query_hash,
            )
    outcome = "conflict" if any(conflicts.values()) else "found" if results else "not_found"
    return {"outcome": outcome, "results": results, "total": len(results), "resolved_filters": resolved}


def register_rules(app, store: Store):
    router = APIRouter(prefix="/api/v1")

    @router.post("/admin/rules")
    def publish_rule(req: Request, body: Publication, if_match: str | None = Header(None)):
        user = req.state.identity
        user.require("admin.write")
        expected = revision_header(if_match, body.expected_revision)
        payload = body.model_dump(mode="json", exclude={"expected_revision"}, exclude_none=True)
        path = f"{body.rule_id}.json"
        metadata = {
            "path": path,
            "role": "rule",
            "source": "rules-admin",
            "subject": body.rule_id,
            "doc_date": body.effective_from.isoformat(),
        }
        blob = stage(store, path, (canonical(payload) + "\n").encode("utf-8"))
        with store.connect() as db, transaction(db):
            result = publish(
                db, "rules", body.rule_id, metadata, blob, identity=user, expected=expected, rule=True
            )
        req.state.audit.update(collection="rules", **result)
        return {"rule_id": body.rule_id, **result}

    @router.get("/rules")
    def get_rules(req: Request, query: Annotated[RulesQuery, Query()]):
        check(
            all(len(req.query_params.getlist(k)) == 1 for k in ("repo", "branch", "action", "as_of")),
            400,
            "Provide one value for each context field",
        )
        req.state.audit.update(
            collection="rules", query_hash=digest(canonical(query.model_dump(mode="json")))
        )
        with store.connect() as db:
            return applicable_rules(db, req.state.identity, query, store=store)

    app.include_router(router)
