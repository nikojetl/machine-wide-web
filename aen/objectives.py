"""Explicit host objectives carried by two exact, public problem keywords."""

from contextlib import contextmanager
from typing import Annotated, Literal

from pydantic import AfterValidator, Field, model_validator

from . import compact, reviews, revisions, topics
from .conflicts import Frozen
from .spec import Closed, Environment, Filters, Problem, clean

PREFIXES = ("aen-op-", "aen-unit-")
LIMIT = 64


class Objective(Frozen):
    operation: Annotated[
        str,
        Field(
            max_length=22, pattern=r"^[a-z][a-z0-9]*(?:-[a-z][a-z0-9]*)*-v[1-9][0-9]?$"
        ),
        AfterValidator(clean),
    ]
    measure: Literal["sqlite-ticks", "elapsed-ms", "row-order", "bytes", "count"]

    def tags(self):
        return [PREFIXES[0] + self.operation, PREFIXES[1] + self.measure]

    def attach(self, problem: Problem):
        data = problem.model_dump()
        if any(t.lower().startswith(PREFIXES) for t in problem.keywords):
            raise ValueError("Problem already declares an objective")
        data["keywords"] += self.tags()
        return Problem.model_validate(data)


class Request(Closed):
    objective: Objective
    environment: Environment

    @model_validator(mode="after")
    def versioned(self):
        if not reviews.exact(self.environment, self.environment):
            raise ValueError("Version the software and each distinct dependency")
        return self


class Reply(Closed):
    trust: Literal["untrusted"]
    objective: Objective
    state: Literal["candidate", "absent", "incompatible", "ambiguous", "withheld"]
    answer: revisions.Revision | None = None

    @model_validator(mode="after")
    def consistent(self):
        if self.state == "candidate":
            if self.answer is None or self.answer.seq is None:
                raise ValueError("Candidate needs a verified revision")
        elif self.answer is not None:
            raise ValueError("Refusal cannot carry a suggestion")
        return self


@contextmanager
def _snapshot(store):
    if store.checkpoint is not None:
        with store.checkpoint.snapshot(store.db):
            yield
    else:
        with store.db:
            store.db.execute("BEGIN")
            yield


def lookup(store, request):
    if not store.reviewed:
        raise ValueError("Expected a reviewed objective reader")
    req = Request.model_validate(request.model_dump())
    with _snapshot(store):
        return _lookup(store, req)


def _lookup(store, req):
    if not store.reviewed or not store.db.in_transaction:
        raise ValueError("Reviewed snapshot required")
    goal, env = req.objective, req.environment

    def reply(state, answer=None):
        return Reply(
            trust="untrusted", objective=goal, state=state, answer=answer
        ).model_dump(exclude_none=True, exclude_defaults=True)

    predicate, args = topics.where(Filters(tags=goal.tags()))
    if store.db.execute("SELECT 1 FROM scope_dirty LIMIT 1").fetchone():
        return reply("withheld")
    keys = store.db.execute(
        "SELECT id FROM records WHERE id IN (SELECT id FROM scopes WHERE name=?)"
        + predicate
        + " LIMIT ?",
        (env.name.lower(), *args, LIMIT + 1),
    ).fetchall()
    if not keys:
        return reply("absent")
    if len(keys) > LIMIT:
        return reply("ambiguous")
    match = None
    for (key,) in keys:
        record = store.get(key)
        if record.id != key:
            return reply("withheld")
        declared = [
            t.lower() for t in record.problem.keywords if t.lower().startswith(PREFIXES)
        ]
        if sorted(declared) != sorted(goal.tags()):
            return reply("ambiguous")
        environments = [record.problem.environment] + [
            getattr(e.data, "environment", None) for e in record.events
        ]
        if not any(item == env for item in environments):
            continue
        if match is not None:
            return reply("ambiguous")
        match = key
    if match is None:
        return reply("incompatible")
    answer = revisions.select(store, compact.Lookup(query=match, environment=env))
    if answer.seq is None:
        return reply("withheld")
    return reply("candidate", answer)
