"""Content comparison for a lost receipt. Never a credential or trust grant."""

import hashlib
import hmac
import json
from typing import Literal

from pydantic import Field

from .linked import Submission
from .spec import ID, Closed, Label, Text


def content(problem, events):
    body = [
        problem.model_dump(mode="json"),
        # The v1 submission shape never carried assessment fields.
        [e.model_dump(mode="json", exclude={"assessment"}) for e in events],
    ]
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(b"aen-linked-v1\0" + canonical.encode()).hexdigest()


class Readback(Closed):
    related: ID
    expected_tip: int = Field(ge=0, le=256)
    title: Text = Field(max_length=110)
    software: Label
    error: Text | None = None
    privacy: Literal["synthetic", "public-technical"]
    count: int = Field(ge=3, le=14)
    digest: str = Field(pattern="^[0-9a-f]{64}$")

    @classmethod
    def of(cls, submission):
        x = Submission.model_validate(submission.model_dump())
        p = x.problem
        events = x.events()
        return cls(
            related=x.related,
            expected_tip=x.expected_tip,
            title=p.title,
            software=p.environment.name,
            error=p.error,
            privacy=p.privacy,
            count=len(events),
            digest=content(p, events),
        )

    def matches(self, row):
        prefix = row.events[: self.count]
        if len(prefix) != self.count or any(e.execution != "reported" for e in prefix):
            return False
        first, *attempts, last = [e.data for e in prefix]
        if (
            first.kind != "link"
            or first.other != self.related
            or first.relation != "related"
            or last.kind != "validation"
        ):
            return False
        if any(a.kind != "attempt" for a in attempts):
            return False
        try:
            x = Submission(
                problem=row.problem,
                related=self.related,
                expected_tip=self.expected_tip,
                link_agent=first.agent,
                attempts=[
                    a.model_dump(
                        exclude={"environment", "kind", "correction_for", "assessment"}
                    )
                    for a in attempts
                ],
                confirmation=last.model_dump(
                    exclude={"environment", "kind", "target", "assessment"}
                ),
            )
        except ValueError:
            return False
        return x.events() == [e.data for e in prefix] and hmac.compare_digest(
            self.digest, content(row.problem, x.events())
        )


def reconcile(store, request):
    if not store.reviewed or store.checkpoint is not None:
        raise ValueError("Dedicated reviewed writer required")
    x = Readback.model_validate(request.model_dump())
    with store.db:
        store.db.execute("BEGIN")
        return _compare(store, x)


def _compare(store, x):
    if not store.reviewed or not store.db.in_transaction:
        raise ValueError("Reviewed snapshot required")
    parent = store.get(x.related)
    if parent.id != x.related or parent.problem.privacy != x.privacy:
        raise ValueError("Incompatible parent")
    fingerprint = store.content_key(x.title, x.software, x.error)
    existing = store.db.execute(
        "SELECT id FROM records WHERE fingerprint=?", (fingerprint,)
    ).fetchone()
    if existing is None:
        return dict(
            state="absent" if len(parent.events) == x.expected_tip else "parent_changed"
        )
    row = store.get(existing[0])
    if (
        row.id != existing[0]
        or row.id == parent.id
        or row.problem.privacy != x.privacy
        or store.fingerprint(row.problem) != fingerprint
        or not x.matches(row)
    ):
        return dict(state="conflict")
    return dict(state="matching", id=row.id, tip=len(row.events))
