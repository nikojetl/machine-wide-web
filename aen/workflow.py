"""Read-only checks of a host-supplied sequence. Never follow contributed links."""

from typing import Annotated, Literal

from pydantic import Field, model_validator

from . import coverage, reviews
from .spec import Closed, Condition

Artifact = Literal[
    "dimensions", "views", "mesh", "table", "text", "image", "document", "report"
]
Strategy = Literal[
    "shared-scale",
    "lock-origin",
    "check-axes",
    "compare-extents",
    "validate-schema",
    "round-trip",
    "match-landmarks",
    "specify-units",
]
Fingerprint = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class Step(coverage.Target):
    takes: Artifact
    produces: Artifact
    strategies: list[Strategy] = Field(default_factory=list, max_length=4)

    @model_validator(mode="after")
    def precise(self):
        if len(self.strategies) != len(set(self.strategies)):
            raise ValueError("Specify unique strategies")
        return self


class Recipe(Closed):
    format: Literal["mww-workflow-1"]
    privacy: Literal["synthetic", "public-technical"]
    steps: list[Step] = Field(min_length=2, max_length=8)
    expected: Fingerprint | None = None

    @model_validator(mode="after")
    def connected(self):
        if len({s.id for s in self.steps}) != len(self.steps) or any(
            a.produces != b.takes for a, b in zip(self.steps, self.steps[1:])
        ):
            raise ValueError("Specify distinct records with matching handoffs")
        return self


class Report(Closed):
    trust: Literal["untrusted"]
    state: Literal["withheld", "review", "retest"]
    blocked_step: int | None = Field(None, ge=1, le=8)
    reason: coverage.Reason | None = None
    blocked_condition: Condition | None = None
    fingerprint: Fingerprint | None = None


def inspect(store, recipe):
    coverage.require_snapshot(store)
    witness = []
    for i, step in enumerate(recipe.steps, 1):
        row = coverage.record(store, step.id, recipe.privacy)
        for condition in step.required_conditions or (None,):
            reason, _ = coverage.evaluate(store, step, row, condition)
            if reason:
                blocked = dict(
                    trust="untrusted", state="withheld", blocked_step=i, reason=reason
                )
                if condition is not None:
                    blocked["blocked_condition"] = condition
                return blocked
        witness.append(
            [reviews.revision(row, len(row.events)), reviews.history(store.db, step.id)]
        )
    current = reviews.digest(
        [recipe.model_dump(exclude={"expected"}, exclude_none=True), witness]
    )
    if recipe.expected is None:
        return dict(trust="untrusted", state="review", fingerprint=current)
    if recipe.expected != current:
        return dict(trust="untrusted", state="withheld", reason="changed")
    return dict(trust="untrusted", state="retest")
