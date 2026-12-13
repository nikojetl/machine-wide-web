"""Reviewed, bounded correction histories and read-back after uncertain delivery."""

import re
from typing import Literal

from pydantic import Field, model_validator

from . import compact, reviews
from .corrections import Correction, Seq, batch, checks
from .spec import ID, Attempt, Closed, Text

MAX_CHANGES = 4


class Prior(Closed):
    seq: Seq
    approach: Text
    passed: list[Seq] = Field(min_length=1, max_length=2)
    outdated: Seq


class Revision(compact.Answer):
    tip: int | None = Field(None, ge=0, le=256)
    prior: list[Prior] = Field(default_factory=list, max_length=MAX_CHANGES)
    passed: list[Seq] = Field(default_factory=list, max_length=3)

    @model_validator(mode="after")
    def consistent(self):
        if (self.id is None) != (self.tip is None):
            raise ValueError("Missing revision")
        if self.seq is None:
            if self.approach or self.prior or self.passed:
                raise ValueError("Unbound history")
            return self
        if (
            not self.approach
            or not self.passed
            or not self.tip
            or self.seq < 1
            or self.alternatives
            or self.superseded_by
            or self.status not in ("reported reproduction", "locally reproduced")
        ):
            raise ValueError("Unverified choice")
        ordered = []
        expected = []
        labels = [self.approach.casefold()]
        for row in self.prior:
            ordered.extend([row.seq, *row.passed, row.outdated])
            expected.append(f"outdated {row.seq}:{row.outdated}")
            labels.append(row.approach.casefold())
        ordered.extend([self.seq, *self.passed])
        if (
            ordered != sorted(set(ordered))
            or ordered[-1] > self.tip
            or len(set(labels)) != len(labels)
        ):
            raise ValueError("Invalid history order")
        notes = self.warnings or []
        local = []
        last = 0
        for warning in notes:
            match = re.fullmatch(
                r"(outdated|other scope) ([1-9][0-9]{0,2}):([1-9][0-9]{0,2})", warning
            )
            if not match:
                raise ValueError("Unresolved warning")
            label, target, event = match.groups()
            a, b = int(target), int(event)
            if not a < b <= self.tip or b <= last:
                raise ValueError("Bad warning references")
            last = b
            if label == "outdated":
                local.append(warning)
            elif a in ordered or b in ordered:
                raise ValueError("Overlapping scope")
        if len(notes) > MAX_CHANGES or local != expected:
            raise ValueError("Incomplete history")
        return self


def project(record, answer, env):
    if not env or not reviews.exact(env, env):
        raise ValueError("Versioned scope required")
    seq = answer["seq"]
    prior = []
    seen = set()
    while True:
        d = record.events[seq - 1].data
        if (
            not isinstance(d, Attempt)
            or d.result != "succeeded"
            or d.environment != env
        ):
            raise ValueError("Missing scoped attempt")
        seen.add(seq)
        tests = checks(record, seq)
        if not tests or len(tests) > 3 or any(t.data.environment != env for t in tests):
            raise ValueError("Incomplete checks")
        if seq == answer["seq"]:
            if answer["approach"] != d.approach:
                raise ValueError("Wrong label")
            passed = [t.seq for t in tests]
        else:
            negative = tests.pop()
            if negative.data.result != "outdated" or len(prior) >= MAX_CHANGES:
                raise ValueError("Missing final outdated report")
            prior.append(
                Prior(
                    seq=seq,
                    approach=d.approach,
                    passed=[t.seq for t in tests],
                    outdated=negative.seq,
                )
            )
        if any(t.data.result != "passed" for t in tests):
            raise ValueError("Conflicting evidence")
        if not d.correction_for:
            break
        seq = d.correction_for
    # Do not use chronology to pick one branch, even if a competing claim
    # has less evidence than the current selection.
    if any(
        isinstance(e.data, Attempt)
        and e.data.result == "succeeded"
        and e.data.environment == env
        and e.seq not in seen
        for e in record.events
    ):
        raise ValueError("Competing history")
    return Revision(**answer, prior=prior[::-1], passed=passed)


def select(store, request, *, _capture=None):
    records = {} if _capture is None else _capture
    raw = compact.lookup(store, request, _capture=records)
    if "id" in raw:
        record = records[raw["id"]]
        raw["tip"] = len(record.events)
        if "seq" in raw:
            try:
                return project(record, raw, request.environment)
            except ValueError:
                for field in ("seq", "approach", "profile", "condition", "scope"):
                    raw.pop(field, None)
                raw["status"] = "withheld"
                raw.setdefault("warnings", []).append(
                    "revision history requires review"
                )
    return Revision.model_validate(raw)


def lookup(store, request):
    if not store.reviewed:
        raise ValueError("Reviewed reader required")
    with store.db:
        store.db.execute("BEGIN")
        return select(store, request).model_dump(
            exclude_defaults=True, exclude_none=True
        )


class Update(Correction):
    check_only: bool = False


class Delivery(Closed):
    id: ID
    state: Literal["committed", "matching", "absent", "diverged"]
    tip: int = Field(ge=0, le=256)
    seq: Seq | None = None


def reconcile(record, x, events):
    # Exact content at the original positions, including client and evidence.
    # This is not proof of authorship or a current recommendation.
    tip = len(record.events)
    state = "diverged"
    seq = None
    if tip >= x.expected_tip:
        previous = record.events[x.target - 1].data
        if (
            isinstance(previous, Attempt)
            and previous.result == "succeeded"
            and previous.approach == x.previous
            and previous.environment == x.environment
        ):
            if tip == x.expected_tip:
                state = "absent"
            else:
                saved = record.events[x.expected_tip : x.expected_tip + len(events)]
                if len(saved) == len(events) and all(
                    e.execution == "reported" and e.data == d
                    for e, d in zip(saved, events, strict=True)
                ):
                    state = "matching"
                    seq = saved[-2].seq
    return Delivery(id=x.id, state=state, tip=tip, seq=seq)


def publish(store, request):
    if not store.reviewed:
        raise ValueError("Reviewed writer required")
    x = Update.model_validate(request.model_dump())
    events = batch(x)
    with store.db:
        store.db.execute("BEGIN" if x.check_only else "BEGIN IMMEDIATE")
        record = store.get(x.id)
        receipt = reconcile(record, x, events)
        if not x.check_only and receipt.state == "absent":
            query = compact.Lookup(query=x.id, environment=x.environment)
            current = select(store, query)
            if (
                current.seq != x.target
                or current.approach != x.previous
                or len(current.passed) > 2
                or len(current.warnings or []) >= MAX_CHANGES
                or any(
                    p.approach.casefold() == x.replacement.approach.casefold()
                    for p in current.prior
                )
            ):
                raise ValueError("Refresh or review before writing")
            for event in events:
                store._stage(record, event)
            store._save(record, existing=True)
            # Abort the entire transaction if the new history would be ambiguous.
            if select(store, query).seq != len(record.events) - 1:
                raise ValueError("No single usable revision")
            receipt = Delivery(
                id=x.id,
                state="committed",
                tip=len(record.events),
                seq=len(record.events) - 1,
            )
        return receipt.model_dump(exclude_none=True)
