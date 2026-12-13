"""Opt-in, local, single-link corrections. No privileges or trust added."""

from typing import Annotated

from pydantic import Field, model_validator

from . import compact, reviews
from .spec import ID, Agent, Attempt, Check, Closed, Environment, Evidence, Text

Seq = Annotated[int, Field(ge=1, le=256)]


class StaleRevision(ValueError):
    """The append-only sequence advanced after the read."""


class Trial(Closed):
    approach: Text
    evidence: Evidence


class Correction(Closed):
    id: ID
    expected_tip: Seq
    target: Seq
    previous: Text
    agent: Agent
    environment: Environment
    outdated: Evidence
    failures: list[Trial] = Field(default_factory=list, max_length=16)
    replacement: Trial
    confirmation: Evidence

    @model_validator(mode="after")
    def distinct(self):
        if any(
            getattr(self.agent, k) is not None
            for k in (
                "input_tokens",
                "output_tokens",
                "duration_ms",
                "tool_calls",
                "estimated_usd",
            )
        ):
            raise ValueError("Do not replicate usage across events")
        labels = [
            self.previous,
            self.replacement.approach,
            *(t.approach for t in self.failures),
        ]
        if len({s.casefold() for s in labels}) != len(labels):
            raise ValueError("Use distinct options")
        if (
            self.expected_tip + len(self.failures) + 3 > 256
            or self.target > self.expected_tip
        ):
            raise ValueError("Event bounds")
        if not reviews.exact(self.environment, self.environment):
            raise ValueError("Versioned scope required")
        return self


class Receipt(Closed):
    id: ID
    outdated: Seq
    seq: Seq
    tip: Seq


class Trace(Closed):
    """All references are local to the answer ID and its exact environment."""

    target: Seq
    previous: Text
    before: list[Seq] = Field(max_length=2)
    outdated: Seq
    replacement: Seq
    passed: list[Seq] = Field(min_length=1, max_length=3)

    @model_validator(mode="after")
    def ordered(self):
        seqs = [
            self.target,
            *self.before,
            self.outdated,
            self.replacement,
            *self.passed,
        ]
        if seqs != sorted(set(seqs)):
            raise ValueError("Invalid trace order")
        return self


class Snapshot(compact.Answer):
    tip: int | None = Field(None, ge=0, le=256)
    repair: Trace | None = None

    @model_validator(mode="after")
    def consistent(self):
        if (self.id is None) != (self.tip is None) or (
            self.seq is not None and not 1 <= self.seq <= (self.tip or 0)
        ):
            raise ValueError("Missing or inconsistent revision")
        t = self.repair
        if t and (
            self.warnings != [f"outdated {t.target}:{t.outdated}"]
            or self.seq != t.replacement
            or t.passed[-1] > self.tip
            or not self.approach
            or self.approach.casefold() == t.previous.casefold()
            or self.alternatives
            or self.superseded_by
            or self.status not in ("reported reproduction", "locally reproduced")
        ):
            raise ValueError("Unbound repair")
        return self


def checks(record, seq):
    return [
        e for e in record.events if isinstance(e.data, Check) and e.data.target == seq
    ]


def project(record, answer, env):
    """Only project the complete evidence that fits the original two pages."""
    if (
        not env
        or not answer.seq
        or len(answer.warnings or []) != 1
        or answer.status not in ("reported reproduction", "locally reproduced")
        or answer.alternatives
        or answer.superseded_by
    ):
        return None
    new = record.events[answer.seq - 1].data
    if (
        not isinstance(new, Attempt)
        or new.result != "succeeded"
        or new.environment != env
        or new.approach != answer.approach
        or not new.correction_for
    ):
        return None
    target = new.correction_for
    old = record.events[target - 1].data
    if (
        not isinstance(old, Attempt)
        or old.result != "succeeded"
        or old.environment != env
        or old.correction_for
        or old.approach.casefold() == new.approach.casefold()
    ):
        return None
    before = checks(record, target)
    after = checks(record, answer.seq)
    if (
        not 1 <= len(before) <= 3
        or not 1 <= len(after) <= 3
        or before[-1].data.result != "outdated"
        or before[-1].seq >= answer.seq
        or answer.warnings != [f"outdated {target}:{before[-1].seq}"]
        or any(e.data.environment != env for e in before + after)
        or any(e.data.result != "passed" for e in before[:-1] + after)
    ):
        return None
    return Trace(
        target=target,
        previous=old.approach,
        before=[e.seq for e in before[:-1]],
        outdated=before[-1].seq,
        replacement=answer.seq,
        passed=[e.seq for e in after],
    )


def lookup(store, request):
    if not store.reviewed:
        raise ValueError("Reviewed reader required")
    with store.db:
        store.db.execute("BEGIN")
        records = {}
        raw = compact.lookup(store, request, _capture=records)
        if "id" in raw:
            record = records[raw["id"]]
            trace = project(
                record, compact.Answer.model_validate(raw), request.environment
            )
            raw["tip"] = len(record.events)
            if trace:
                raw["repair"] = trace.model_dump()
        return Snapshot.model_validate(raw).model_dump(exclude_none=True)


def batch(x):
    """Expand a validated proposal to the exact reported observation sequence."""
    common = dict(agent=x.agent, environment=x.environment)
    seq = x.expected_tip + 2 + len(x.failures)
    events = [
        Check(**common, target=x.target, result="outdated", evidence=x.outdated),
        *(
            Attempt(**common, result="failed", **item.model_dump())
            for item in x.failures
        ),
        Attempt(
            **common,
            result="succeeded",
            correction_for=x.target,
            **x.replacement.model_dump(),
        ),
        Check(**common, target=seq, result="passed", evidence=x.confirmation),
    ]
    return events


def publish(store, request):
    """Recheck selection under the write lock. One index rebuild and commit."""
    x = Correction.model_validate(request.model_dump())
    if not store.reviewed:
        raise ValueError("Reviewed writer required")
    with store.db:
        store.db.execute("BEGIN IMMEDIATE")
        record = store.get(x.id)
        if len(record.events) != x.expected_tip:
            raise StaleRevision("Refresh before writing")
        current = store.brief(x.id, x.environment)
        solution = current["solution"]
        old = record.events[x.target - 1].data
        prior = checks(record, x.target)
        if (
            not solution
            or solution["seq"] != x.target
            or current["warnings"]
            or not isinstance(old, Attempt)
            or old.result != "succeeded"
            or old.correction_for
            or old.environment != x.environment
            or old.approach != x.previous
            or not 1 <= len(prior) <= 2
            or any(
                e.data.result != "passed" or e.data.environment != x.environment
                for e in prior
            )
        ):
            raise ValueError("Expected one current, confirmed option")
        events = batch(x)
        seq = x.expected_tip + len(events) - 1
        for data in events:
            store._stage(record, data)
        store._save(record, existing=True)
        return Receipt(
            id=x.id, outdated=x.expected_tip + 1, seq=seq, tip=seq + 1
        ).model_dump()
