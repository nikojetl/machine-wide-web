"""Bounded, title-only topic discovery. Never resolve a method or advance trust."""

from collections import Counter
from typing import Literal

from pydantic import Field

from . import topics
from .compact import VersionedLookup
from .retrieval import (
    conversion_pair,
    exact_conversion,
    expression,
    reversed_conversion,
)
from .spec import Closed, Label, Link, Text

MODES = ("text", "related", "hybrid", "linked")
VECTOR_MODES = ("hybrid", "linked")
MAX_POOL = 48
MAX_TOPICS = 3


class Query(VersionedLookup):
    tags: list[Label] = Field(min_length=1, max_length=4)


class Topic(Closed):
    title: Text
    via: Literal["text", "semantic", "both", "related"]


class Menu(Closed):
    trust: Literal["untrusted"]
    status: Literal["discovery only"]
    topics: list[Topic] = Field(max_length=MAX_TOPICS)


def pool(store, x):
    """Recheck full scopes and current evidence before ranking or following any edge."""
    if store.db.execute("SELECT 1 FROM scope_dirty LIMIT 1").fetchone():
        return {}
    env = x.environment
    predicate, params = topics.where(x)
    rows = store.db.execute(
        "SELECT id FROM records WHERE id IN (SELECT id FROM scopes WHERE name=? AND version=?)"
        + predicate
        + " LIMIT ?",
        (env.name.lower(), env.version.lower(), *params, MAX_POOL + 1),
    ).fetchall()
    if len(rows) > MAX_POOL:
        return {}
    direction = conversion_pair(x.query)
    candidates = {}
    seen = Counter()
    for (key,) in rows:
        capture = {}
        brief = store.brief(key, env, _capture=capture)
        record = capture[key]
        title = record.problem.title
        seen[title.casefold()] += 1
        if not brief["solution"] or brief["warnings"] or brief["superseded_by"]:
            continue
        if direction and (
            reversed_conversion(direction, title)
            or exact_conversion(direction[::-1], record.problem)
        ):
            continue
        candidates[key] = record
    return {
        k: r for k, r in candidates.items() if seen[r.problem.title.casefold()] == 1
    }


def ranked(store, query, records):
    def name(key):
        return records[key].problem.title.casefold()

    match = expression(query)
    if not match or not records:
        return []
    marks = ",".join("?" for _ in records)
    lexical = store.db.execute(
        f"SELECT id,bm25(idx,0,5,1) FROM idx WHERE idx MATCH ? AND id IN ({marks})",
        (match, *records),
    ).fetchall()
    text = [
        key for key, _ in sorted(lexical, key=lambda pair: (pair[1], name(pair[0])))
    ]
    semantic = []
    if store.encoder is not None:
        vector = store.encoder.embed(query)
        scores = {k: store.encoder.score(vector, r.problem) for k, r in records.items()}
        semantic = sorted(
            (k for k, v in scores.items() if v >= 0.40),
            key=lambda k: (-scores[k], name(k)),
        )
    # Reciprocal ranks govern display eligibility only. Never expose a confidence score.
    ranks = Counter()
    for channel in (text, semantic):
        for rank, key in enumerate(channel, 1):
            ranks[key] += 1 / (8 + rank)
    return [
        (
            k,
            "both"
            if k in text and k in semantic
            else "text"
            if k in text
            else "semantic",
        )
        for k in sorted(ranks, key=lambda k: (-ranks[k], name(k)))
    ]


def discover(store, x, mode):
    if (
        mode not in MODES
        or not store.readonly
        or not store.reviewed
        or not store.db.in_transaction
        or (store.encoder is not None) != (mode in VECTOR_MODES)
    ):
        raise ValueError("Use an isolated reviewed discovery reader")
    response = dict(trust="untrusted", status="discovery only", topics=[])
    if x.query.casefold().startswith("exp_"):
        return response
    records = pool(store, x)
    selected = ranked(store, x.query, records)[:MAX_TOPICS]
    if selected and mode in ("related", "linked"):
        anchor = records[selected[0][0]]
        included = {k for k, _ in selected}
        # Only an unambiguous, direct, same-class link can add one title.
        # Never walk a second edge or multiply weight for repeated links.
        extras = {
            e.data.other
            for e in anchor.events
            if isinstance(e.data, Link)
            and e.data.relation == "related"
            and e.data.other in records
            and e.data.other not in included
            and records[e.data.other].problem.privacy == anchor.problem.privacy
        }
        if len(extras) == 1:
            selected = selected[: MAX_TOPICS - 1] + [(extras.pop(), "related")]
    response["topics"] = [
        dict(title=records[k].problem.title, via=via)
        for k, via in sorted(
            selected, key=lambda item: records[item[0]].problem.title.casefold()
        )
    ]
    return response
