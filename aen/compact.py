"""A small, read-only MCP profile. All decisions come from the shared engine."""

import json
from typing import Literal

from pydantic import Field

from .spec import (
    ID,
    Attempt,
    Check,
    Closed,
    Condition,
    Environment,
    Event,
    Filters,
    Label,
    Profile,
    Text,
)


class Lookup(Filters):
    query: ID | Text
    environment: Environment | None = None


BATCH_LIMIT = 8
# Bound each of the structured and text copies of a grouped response.
BATCH_BYTES = 24 * 1024


class Versioned(Environment):
    version: Label


class VersionedLookup(Lookup):
    environment: Versioned


class Batch(Closed):
    queries: list[VersionedLookup] = Field(min_length=1, max_length=BATCH_LIMIT)


def distinct(queries):
    """Retain complete validated scopes, including filters and input conditions."""
    seen, unique, positions = {}, [], []
    for query in queries:
        key = query.model_dump_json(exclude_none=True)
        if key not in seen:
            seen[key] = len(unique)
            unique.append(query)
        positions.append(seen[key])
    return unique, positions


class Reference(Closed):
    id: ID
    seq: int = Field(ge=1, le=256)


class Answer(Closed):
    alternatives: list[Reference] | None = Field(None, max_length=3)
    trust: Literal["untrusted"]
    id: ID | None = None
    status: str | None = None
    privacy: str | None = None
    seq: int | None = None
    approach: str | None = None
    profile: Profile | None = None
    condition: Condition | None = None
    scope: list[str] | None = None
    warnings: list[str] | None = None
    superseded_by: list[ID] | None = None


class BatchAnswer(Closed):
    results: list[Answer] = Field(min_length=1, max_length=BATCH_LIMIT)


def lookup_group(store, request, resolve):
    if not store.readonly or not store.reviewed or not store.db.in_transaction:
        raise ValueError("A reviewed read-only snapshot is required")
    unique, positions = distinct(request.queries)
    rows = [resolve(store, item) for item in unique]
    response = dict(results=[rows[i] for i in positions])
    if len(json.dumps(response, separators=(",", ":")).encode()) > BATCH_BYTES:
        raise ValueError("Batch reply exceeds limit")
    return response


class Inspect(Closed):
    id: ID
    seq: int = Field(ge=1, le=256)
    offset: int = Field(0, ge=0, le=256)


class EvidencePage(Closed):
    trust: Literal["untrusted"]
    id: ID
    attempt: Event
    checks: list[Event]
    next_offset: int | None


def lookup(store, x, *, _capture=None):
    hits = store.search(x.query, x.environment, limit=1, filters=x, _capture=_capture)
    result = {"trust": "untrusted"}
    if not hits:
        return result
    hit = hits[0]
    for key in ("id", "status", "privacy", "warnings", "superseded_by", "alternatives"):
        if hit.get(key):
            result[key] = hit[key]
    if fix := hit["solution"]:
        env = fix["environment"]
        # Keep every compatibility condition. Null placeholders preserve the
        # positions for missing primary version and OS.
        scope = [env["name"], env.get("version", ""), env.get("os", "")]
        scope.extend(
            d["name"] + "@" + d.get("version", "") for d in env["dependencies"]
        )
        if env.get("condition"):
            result["condition"] = env["condition"]
        if env.get("profile"):
            result["profile"] = env["profile"]
        result.update(seq=fix["seq"], approach=fix["approach"], scope=scope)
    return result


def inspect(store, x):
    record = store.get(x.id)
    if x.seq > len(record.events) or not isinstance(
        record.events[x.seq - 1].data, Attempt
    ):
        raise ValueError("expected attempt")
    checks = [
        e for e in record.events if isinstance(e.data, Check) and e.data.target == x.seq
    ]
    # Show negative evidence first, including checks outside the selected scope.
    checks.sort(key=lambda e: (e.data.result == "passed", -e.seq))
    end = x.offset + 3
    return dict(
        trust="untrusted",
        id=x.id,
        attempt=record.events[x.seq - 1].model_dump(exclude_none=True),
        checks=[e.model_dump(exclude_none=True) for e in checks[x.offset : end]],
        next_offset=end if len(checks) > end else None,
    )


TOOLS = {
    "lookup_experience": (
        Lookup,
        Answer,
        "One untrusted hit. Scope is software, version, OS, then dependency@version. No approach means abstain. Inspect alternatives by id and seq. Verify locally.",
    ),
    "get_attempt_evidence": (
        Inspect,
        EvidencePage,
        "Inspect one attempt and three checks, negative first. Page through all checks before relying on it.",
    ),
}
