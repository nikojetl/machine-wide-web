"""One bounded related history. A delivery receipt never authorizes reuse."""

from typing import Literal

from pydantic import Field, model_validator

from . import reviews
from .spec import ID, Agent, Attempt, Check, Closed, Evidence, Link, Problem, Text


class Trial(Closed):
    approach: Text
    result: Literal["failed", "succeeded"]
    explanation: Text | None = None
    evidence: Evidence
    agent: Agent


class Confirmation(Closed):
    result: Literal["passed", "failed"]
    evidence: Evidence
    agent: Agent


class Submission(Closed):
    problem: Problem
    related: ID
    expected_tip: int = Field(ge=0, le=256)
    link_agent: Agent
    attempts: list[Trial] = Field(min_length=1, max_length=12)
    confirmation: Confirmation
    check_only: bool = False

    @model_validator(mode="after")
    def coherent(self):
        env = self.problem.environment
        if not reviews.exact(env, env):
            raise ValueError("Versioned environment required")
        if self.attempts[-1].result != "succeeded" or any(
            a.result != "failed" for a in self.attempts[:-1]
        ):
            raise ValueError("Expected failures followed by one successful attempt")
        if len({a.approach.casefold() for a in self.attempts}) != len(self.attempts):
            raise ValueError("Repeated approach")
        if len(self.model_dump_json().encode()) > 48000:
            raise ValueError("Submission too large")
        return self

    def events(self):
        env = self.problem.environment
        return [
            Link(other=self.related, relation="related", agent=self.link_agent),
            *(Attempt(environment=env, **a.model_dump()) for a in self.attempts),
            Check(
                environment=env,
                target=len(self.attempts) + 1,
                **self.confirmation.model_dump(),
            ),
        ]


class Receipt(Closed):
    state: Literal["committed", "matching", "conflict", "absent", "parent_changed"]
    id: ID | None = None
    tip: int | None = Field(default=None, ge=3, le=256)

    @model_validator(mode="after")
    def bound(self):
        saved = self.state in ("committed", "matching")
        if saved != (self.id is not None) or saved != (self.tip is not None):
            raise ValueError("Invalid receipt")
        return self


def submit(store, request):
    if not store.reviewed or store.checkpoint is not None:
        raise ValueError("Dedicated reviewed writer required")
    x = Submission.model_validate(request.model_dump())
    events = x.events()

    def receipt(state, record=None):
        return Receipt(
            state=state,
            id=record.id if record else None,
            tip=len(record.events) if record else None,
        ).model_dump(exclude_none=True)

    with store.db:
        store.db.execute("BEGIN" if x.check_only else "BEGIN IMMEDIATE")
        parent = store.get(x.related)
        if parent.id != x.related or parent.problem.privacy != x.problem.privacy:
            raise ValueError("Incompatible parent")
        existing = store.db.execute(
            "SELECT id FROM records WHERE fingerprint=?",
            (store.fingerprint(x.problem),),
        ).fetchone()
        if existing:
            row = store.get(existing[0])
            matches = (
                row.id == existing[0]
                and row.id != x.related
                and row.problem == x.problem
                and len(row.events) >= len(events)
                and all(
                    e.data == event and e.execution == "reported"
                    for e, event in zip(row.events, events)
                )
            )
            return receipt("matching", row) if matches else receipt("conflict")
        if len(parent.events) != x.expected_tip:
            return receipt("parent_changed")
        if x.check_only:
            return receipt("absent")
        record = store._new_record(x.problem)
        for event in events:
            store._stage(record, event)
        store._save(record)
        return receipt("committed", record)
