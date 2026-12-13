"""Local admission policy. Inspect a typed observation under one SQLite snapshot."""

from typing import Literal

from pydantic import Field, model_validator

from . import reviews
from .retrieval import conversion_pair, signature, words
from .spec import (
    ID,
    REQUIRE_SETTINGS,
    Assessment,
    Attempt,
    Check,
    Closed,
    Evidence,
    Problem,
    Text,
    observation_key,
    screen_sequence,
)

MAX_PEERS = 64
MAX_CALLS = 32


class Reference(Closed):
    id: ID
    tip: int = Field(ge=0, le=256)
    target: int | None = Field(None, ge=1, le=256)


class Candidate(Closed):
    signal: Literal["routine", "typo", "transient", "lesson", "retest", "correction"]
    problem: Problem
    approach: Text
    assessment: Assessment
    evidence: Evidence | None = None
    reference: Reference | None = None

    @model_validator(mode="after")
    def screen_summary(self):
        screen_sequence(self.problem.description, self.approach)
        if self.evidence:
            screen_sequence(
                self.approach,
                self.evidence.method,
                self.evidence.observed,
                self.evidence.source,
            )
        return self


class Decision(Closed):
    action: Literal[
        "discard",
        "hold_for_evidence",
        "create_experience",
        "add_attempt",
        "add_validation",
        "report_regression",
        "suggest_correction",
    ]
    reason: Literal[
        "routine",
        "missing-evidence",
        "incomplete-scope",
        "incomplete-test",
        "possible-match",
        "refresh",
        "target-required",
        "different-task",
        "duplicate",
        "no-regression",
        "new-history",
        "new-method",
        "retested",
        "negative-check",
        "replacement",
        "scope-limit",
    ]
    written: bool = False
    id: ID | None = None
    seq: int | None = Field(None, ge=1, le=256)


def hold(reason):
    return Decision(action="hold_for_evidence", reason=reason), None, None


def discard(reason):
    return Decision(action="discard", reason=reason), None, None


def literal_reverse(a, b):
    """Only exempt tagged, explicit and exactly reversed endpoints."""
    if not all("conversion" in {t.casefold() for t in p.keywords} for p in (a, b)):
        return False
    left, right = (p.title.casefold().split(" to ") for p in (a, b))
    return bool(
        len(left) == 2
        and left == right[::-1]
        and left[0] != left[1]
        and conversion_pair(a.title)
        and conversion_pair(b.title)
    )


def overlap(a, b):
    left, right = set(words(a)), set(words(b))
    return bool(left and 3 * len(left & right) >= 2 * max(len(left), len(right)))


def comparable(x, row):
    """Supply corroboration only within the same class, task and rubric."""
    p, q = x.problem, row.problem
    labels = {tag.casefold() for tag in p.keywords}
    if (
        p.privacy != q.privacy
        or p.domain != q.domain
        or len(labels) < 2
        or labels != {tag.casefold() for tag in q.keywords}
    ):
        return []
    return [
        e.data
        for e in row.events
        if isinstance(e.data, Attempt) and x.assessment.same_task(e.data.assessment)
    ]


def context_match(x, row):
    p, q = x.problem, row.problem
    return (
        p.description.casefold() == q.description.casefold()
        and len(words(p.description)) >= 4
        and any(a.approach == x.approach for a in comparable(x, row))
    )


def nearby(store, x):
    # Hold for review only. Never infer a record ID or attach by similarity.
    p = x.problem
    rows = store.db.execute(
        """SELECT id, json_extract(body,'$.problem.title'),json_extract(body,'$.problem.error'),
                  json_extract(body,'$.problem.description')
           FROM records WHERE lower(json_extract(body,'$.problem.environment.name'))=?
           LIMIT ?""",
        (p.environment.name.lower(), MAX_PEERS + 1),
    ).fetchall()
    if len(rows) > MAX_PEERS:
        return "scope-limit"
    for key, title, error, description in rows:
        if title.casefold() == p.title.casefold() or (
            error and p.error and signature(error) == signature(p.error)
        ):
            return "possible-match"
        same = overlap(p.title, title)
        if not same and description.casefold() != p.description.casefold():
            continue
        row = store.get(key)
        if not literal_reverse(p, row.problem) and (same or context_match(x, row)):
            return "possible-match"
    return None


def initial(x):
    """Checks requiring no database access. Run again on the server."""
    if x.signal in ("routine", "typo", "transient"):
        return discard("routine")[0]
    if not x.evidence:
        return hold("missing-evidence")[0]
    if x.assessment.outcome == "incomplete":
        return hold("incomplete-test")[0]
    env = x.problem.environment
    if not reviews.exact(env, env):
        return hold("incomplete-scope")[0]
    return None


def prepare(raw, *, allowed=frozenset()):
    """Host-side only. Exact grants are (privacy, software, stage). Never echo rejects."""
    try:
        x = Candidate.model_validate(raw, context=REQUIRE_SETTINGS)
    except ValueError:
        return "reject", "rejected", None
    p = x.problem
    if (p.privacy, p.environment.name, x.assessment.stage) not in allowed:
        return "discard", "disabled", None
    if local := initial(x):
        return local.action, local.reason, None
    return None, None, x.model_dump(exclude_unset=True)


def plan(store, x):
    if not store.reviewed or not store.db.in_transaction:
        raise ValueError("Reviewed snapshot required")
    if early := initial(x):
        return early, None, None
    p, ref, rubric = x.problem, x.reference, x.assessment
    env = p.environment
    if store.db.execute("SELECT 1 FROM scope_dirty LIMIT 1").fetchone():
        return hold("refresh")
    passed = rubric.outcome == "passed"
    common = dict(
        agent=p.agent, environment=env, evidence=x.evidence, assessment=rubric
    )

    def attempt(correction=None):
        return Attempt(
            **common,
            approach=x.approach,
            result="succeeded" if passed else "failed",
            correction_for=correction,
        )

    if ref is None:
        if x.signal != "lesson":
            return hold("target-required")
        reason = nearby(store, x)
        if reason:
            return hold(reason)
        return (
            Decision(action="create_experience", reason="new-history"),
            None,
            attempt(),
        )

    if not store.db.execute("SELECT 1 FROM records WHERE id=?", (ref.id,)).fetchone():
        return hold("refresh")
    row = store.get(ref.id)
    existing = row.problem
    if (
        ref.tip != len(row.events)
        or ref.tip >= 256
        or store.replacements(row.id)
        or existing.privacy != p.privacy
        or existing.domain != p.domain
        or store.fingerprint(existing) != store.fingerprint(p)
        or existing.description != p.description
        or set(existing.keywords) != set(p.keywords)
    ):
        return hold("refresh")
    # Never let a new method relax the original task's requirements.
    attempts = [e.data for e in row.events if isinstance(e.data, Attempt)]
    if any(not rubric.same_task(a.assessment) for a in attempts):
        return hold("different-task")
    if x.signal == "lesson":
        if ref.target is not None:
            return hold("target-required")
        for old in attempts:
            if old.approach.casefold() == x.approach.casefold():
                if (
                    reviews.exact(old.environment, env)
                    and old.assessment.criteria == rubric.criteria
                    and old.approach == x.approach
                ):
                    return discard("duplicate")
                return hold("target-required")
        return Decision(action="add_attempt", reason="new-method"), row, attempt()

    if not ref.target or ref.target > ref.tip:
        return hold("target-required")
    original = row.events[ref.target - 1].data
    if not isinstance(original, Attempt) or original.result != "succeeded":
        return hold("target-required")
    if (
        original.environment.condition is not None
        and original.environment.condition != env.condition
    ) or original.environment.profile != env.profile:
        return hold("different-task")
    checks = [
        e
        for e in row.events
        if isinstance(e.data, Check)
        and e.data.target == ref.target
        and reviews.exact(e.data.environment, env)
    ]
    if x.signal == "retest":
        if original.approach != x.approach:
            return hold("target-required")
        if (
            checks
            and rubric.same_task(checks[-1].data.assessment)
            and checks[-1].data.assessment.criteria == rubric.criteria
        ):
            return discard("duplicate")
        check = Check(
            **common, target=ref.target, result="passed" if passed else "failed"
        )
        # A conflicting result may separate two copies. Match the record
        # validator so preview cannot promise a write the log would reject.
        key = observation_key(check)
        if any(observation_key(e.data) == key for e in checks):
            return discard("duplicate")
        action = (
            Decision(action="add_validation", reason="retested")
            if passed
            else Decision(action="report_regression", reason="negative-check")
        )
        return action, row, check

    if not passed or any(
        a.approach.casefold() == x.approach.casefold() for a in attempts
    ):
        return hold("target-required")
    if (
        not checks
        or checks[-1].data.result not in ("failed", "outdated")
        or checks[-1].seq in reviews.active(row, reviews.history(store.db, row.id))
        or any(
            a.correction_for == ref.target
            and a.result == "succeeded"
            and reviews.exact(a.environment, env)
            for a in attempts
        )
    ):
        return hold("no-regression")
    return (
        Decision(action="suggest_correction", reason="replacement"),
        row,
        attempt(ref.target),
    )


def preview(store, x):
    if not store.readonly:
        raise ValueError("Read-only intake required")
    with store.snapshot():
        result, _, _ = plan(store, x)
    return result.model_dump(exclude_none=True)


def learn(store, x):
    """One bounded local write. The host selects the library and profile at launch."""
    if store.readonly or not store.reviewed or store.db.in_transaction:
        raise ValueError("An isolated writer is required")
    store.guard()
    candidate = Candidate.model_validate(
        x.model_dump(exclude_unset=True), context=REQUIRE_SETTINGS
    )
    with store.db:
        store.db.execute("BEGIN IMMEDIATE")
        result, row, event = plan(store, candidate)
        if event is None:
            return result.model_dump(exclude_none=True)
        existing = row is not None
        if not existing:
            # Usage belongs to the actual observation, not also to its header.
            actor = event.agent.model_copy(
                update=dict(
                    input_tokens=None,
                    output_tokens=None,
                    duration_ms=None,
                    tool_calls=None,
                    estimated_usd=None,
                )
            )
            row = store._new_record(
                candidate.problem.model_copy(update=dict(agent=actor))
            )
        seq = store._stage(row, event)
        store._save(row, existing=existing)
        receipt = Decision(
            action=result.action, reason=result.reason, written=True, id=row.id, seq=seq
        )
    return receipt.model_dump(exclude_none=True)
