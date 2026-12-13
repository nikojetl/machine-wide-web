"""Read a linked delivery and current support inside one reviewed snapshot."""

from typing import Annotated, Literal

from pydantic import Field, model_validator

from . import objectives, readback
from .spec import ID, Closed

Challenge = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]


class Probe(Closed):
    challenge: Challenge
    delivery: readback.Readback
    objective: objectives.Objective


class Answer(Closed):
    challenge: Challenge
    state: Literal[
        "candidate",
        "absent",
        "conflict",
        "parent_changed",
        "ambiguous",
        "incompatible",
        "withheld",
    ]
    id: ID | None = None
    tip: int | None = Field(default=None, ge=3, le=256)

    @model_validator(mode="after")
    def consistent(self):
        candidate = self.state == "candidate"
        if candidate != (self.id is not None) or candidate != (self.tip is not None):
            raise ValueError("Only a candidate carries a revision")
        return self


def inspect(store, probe):
    if not store.reviewed:
        raise ValueError("Reviewed reader required")
    p = Probe.model_validate(probe.model_dump())
    x = p.delivery

    def result(state, **fields):
        return Answer(challenge=p.challenge, state=state, **fields).model_dump(
            exclude_none=True
        )

    with objectives._snapshot(store):
        receipt = readback._compare(store, x)
        if receipt["state"] != "matching":
            return result(receipt["state"])
        if len(store.get(x.related).events) != x.expected_tip:
            return result("parent_changed")
        child = store.get(receipt["id"])
        request = objectives.Request(
            objective=p.objective, environment=child.problem.environment
        )
        reply = objectives.Reply.model_validate(objectives._lookup(store, request))
        if reply.state != "candidate":
            return result(reply.state)
        answer = reply.answer
        if (
            answer.id != child.id
            or answer.tip != receipt["tip"]
            or answer.seq != x.count - 1
            or x.count not in answer.passed
            or answer.approach != child.events[x.count - 2].data.approach
        ):
            return result("withheld")
        return result("candidate", id=child.id, tip=answer.tip)
