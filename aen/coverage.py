"""Condition-specific evidence checks shared by single attempts and workflows."""

from typing import Annotated, Literal

from pydantic import Field, model_validator

from . import reviews
from .compact import Reference, Versioned
from .spec import Attempt, Check, Closed, Condition, Criterion, Stage, check_joint

Conditions = Annotated[
    list[Condition],
    Field(min_length=1, max_length=4, json_schema_extra={"uniqueItems": True}),
]
Reason = Literal["unavailable", "scope", "objective", "recheck", "untested", "changed"]


class Target(Reference):
    stage: Stage
    environment: Versioned
    criteria: list[Criterion] = Field(min_length=1, max_length=8)
    required_conditions: Conditions | None = None
    retested_from: Versioned | None = Field(
        None,
        description="Original attempt scope. Requires direct checks at destination.",
    )

    @model_validator(mode="after")
    def exact_target(self):
        if not reviews.exact(self.environment, self.environment) or len(
            self.criteria
        ) != len(set(self.criteria)):
            raise ValueError("Specify unique criteria and versioned dependencies")
        if self.retested_from and not reviews.exact(
            self.retested_from, self.retested_from
        ):
            raise ValueError("Specify versioned origin dependencies")
        required = self.required_conditions
        if required and (
            self.environment.condition is not None
            or len(set(required)) != len(required)
        ):
            raise ValueError("Use distinct conditions and omit environment.condition")
        for label in required or ():
            check_joint(label, self.environment.profile, self.environment.version)
        return self


class Query(Target):
    privacy: Literal["synthetic", "public-technical"]
    required_conditions: Conditions = Field(...)


class Result(Closed):
    condition: Condition
    state: Literal["passed", "untested", "blocked"]
    check: int | None = Field(None, ge=1, le=256)
    reason: Reason | None = None


class Report(Closed):
    tip: int | None = Field(None, ge=1, le=256)
    trust: Literal["untrusted"]
    state: Literal["withheld", "review"]
    checks: list[Result] = Field(min_length=1, max_length=4)


def require_snapshot(store):
    if not (store.readonly and store.reviewed and store.db.in_transaction):
        raise ValueError("Use a reviewed read snapshot")
    if store.db.execute("SELECT 1 FROM scope_dirty LIMIT 1").fetchone():
        raise ValueError("Refresh library")


def record(store, key, privacy):
    if not store.db.execute("SELECT 1 FROM records WHERE id=?", (key,)).fetchone():
        return None
    row = store.get(key)
    return row if row.problem.privacy == privacy else None


def evaluate(store, target, row, condition):
    """Return a reason or the exact check sequence selected by the reviewed reader."""
    if row is None or target.seq > len(row.events):
        return "unavailable", None
    attempt = row.events[target.seq - 1].data
    if not isinstance(attempt, Attempt) or attempt.result != "succeeded":
        return "unavailable", None
    wanted = target.environment
    if condition is not None:
        wanted = wanted.model_copy(update={"condition": condition})
    # Only explicit coverage requests can specialize a general attempt.
    scope = (
        target.environment
        if condition and not attempt.environment.condition
        else wanted
    )
    origin = target.retested_from
    if origin is not None:
        if not reviews.exact(origin, attempt.environment) or not reviews.comparable(
            origin, scope
        ):
            return "scope", None
    elif not reviews.exact(scope, attempt.environment):
        return "scope", None
    rubric = attempt.assessment
    if (
        not rubric
        or rubric.stage != target.stage
        or rubric.criteria.keys() != set(target.criteria)
    ):
        return "objective", None
    selection = []
    missing = set()
    brief = store._brief_record(
        row,
        wanted,
        selection=selection,
        missing_joint=missing,
        retested=origin is not None,
    )
    solution = brief["solution"]
    if not solution and not brief["superseded_by"] and target.seq in missing:
        return "untested", None
    if (
        not solution
        or solution["seq"] != target.seq
        or "specify input condition" in brief["warnings"]
    ):
        return "recheck", None
    if not selection or not solution["checked_at"]:
        return ("untested" if condition else "recheck"), None
    chosen = selection[0]
    data = chosen.data
    if condition and data.environment.condition != condition:
        return "untested", None
    if not reviews.exact(wanted, data.environment):
        return "scope", None
    if not (
        isinstance(data, Check)
        and data.target == target.seq
        and data.result == "passed"
        and rubric.same_task(data.assessment)
    ):
        return "recheck", None
    return None, chosen.seq


def inspect(store, query):
    require_snapshot(store)
    row = record(store, query.id, query.privacy)
    checks = []
    for condition in query.required_conditions:
        reason, seq = evaluate(store, query, row, condition)
        if reason == "untested":
            checks.append(dict(condition=condition, state="untested"))
        elif reason:
            checks.append(dict(condition=condition, state="blocked", reason=reason))
        else:
            checks.append(dict(condition=condition, state="passed", check=seq))
    report = dict(
        trust="untrusted",
        state="review" if all(c["state"] == "passed" for c in checks) else "withheld",
        checks=checks,
    )
    if row is not None and any(
        c.get("reason") not in ("scope", "objective", "unavailable") for c in checks
    ):
        report["tip"] = len(row.events)
    return report
