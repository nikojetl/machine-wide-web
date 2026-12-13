"""Operator decisions are local, reversible and separate from experience events."""

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

from pydantic import Field, model_validator

from .spec import ID, Attempt, Check, Closed, software_scope


class Decision(Closed):
    id: ID
    report: int = Field(ge=2, le=256)
    action: Literal["resolve", "reopen"]
    reason: Literal["wrong-fixture", "incorrect-expectation", "reconsider"]
    recheck: int | None = Field(None, ge=3, le=256)

    @model_validator(mode="after")
    def consistent(self):
        if self.action == "resolve":
            if (
                self.reason == "reconsider"
                or not self.recheck
                or self.recheck <= self.report
            ):
                raise ValueError("Choose a later check and a reason")
        elif self.reason != "reconsider" or self.recheck is not None:
            raise ValueError("Reopen takes no pass")
        return self


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def revision(record, tip):
    if not 1 <= tip <= len(record.events):
        return None
    data = record.model_dump(exclude_none=True)
    data.pop("schema_version")
    data["events"] = data["events"][:tip]
    return digest(data)


def exact(a, b):
    if not a or not b or not a.version:
        return False
    names = {d.name.casefold() for d in a.dependencies if d.version}
    return (
        len(names) == len(a.dependencies)
        and a.condition == b.condition
        and software_scope(a) == software_scope(b)
    )


def comparable(origin, destination):
    """A new test may change versions or platform but must preserve task context."""
    return (
        exact(origin, origin)
        and exact(destination, destination)
        and origin.name.lower() == destination.name.lower()
        and origin.profile == destination.profile
        and origin.condition == destination.condition
        and (not origin.os or bool(destination.os))
        and {d.name.casefold() for d in origin.dependencies}
        <= {d.name.casefold() for d in destination.dependencies}
    )


def validate_pair(record, decision):
    events = record.events
    if record.id != decision.id or decision.report > len(events):
        raise ValueError("Unknown reference")
    negative = events[decision.report - 1].data
    if not isinstance(negative, Check) or negative.result not in ("failed", "mismatch"):
        raise ValueError("Only failures and mismatches can be reviewed")
    target = events[negative.target - 1].data
    if decision.action == "resolve":
        if decision.recheck > len(events):
            raise ValueError("Unknown pass")
        positive = events[decision.recheck - 1].data
        if not (
            isinstance(positive, Check)
            and positive.result == "passed"
            and positive.target == negative.target
            and exact(negative.environment, positive.environment)
            and exact(negative.environment, target.environment)
        ):
            raise ValueError("Require identical attempt, failure and recheck scope")
    return negative.target


def history(db, key):
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='reviews'"
    ).fetchone():
        return []
    rows = db.execute(
        """SELECT number,at,report,action,reason,recheck,tip,revision
                       FROM reviews WHERE id=? ORDER BY number""",
        (key,),
    )
    names = [col[0] for col in rows.description]
    return [dict(zip(names, row)) for row in rows]


def active(record, rows):
    latest = {row["report"]: row for row in rows}
    verified = {}
    revisions = {}
    for report, row in latest.items():
        if row["action"] != "resolve":
            continue
        tip = row["tip"]
        if tip not in revisions:
            revisions[tip] = revision(record, tip)
        if not revisions[tip] or revisions[tip] != row["revision"]:
            continue
        decision = Decision(
            id=record.id,
            **{k: row[k] for k in ("report", "action", "reason", "recheck")},
        )
        validate_pair(record, decision)
        if decision.recheck <= tip:
            verified[report] = decision.recheck
    return verified


def preview(store, decision):
    record = store.get(decision.id)
    target = validate_pair(record, decision)
    rows = history(store.db, record.id)
    resolved = active(record, rows)
    if (decision.report in resolved) != (decision.action == "reopen"):
        raise ValueError("Already in that state")
    tip = len(record.events)
    fields = dict(
        **decision.model_dump(),
        tip=tip,
        revision=revision(record, tip),
        previous=rows[-1]["number"] if rows else 0,
    )
    selected = [
        target,
        decision.report,
        decision.recheck or resolved.get(decision.report),
    ]
    from .lineage import head, tracked

    proof = fields
    if tracked(store.db):
        root, position, mark = head(store.db)
        proof = [fields, root.hex(), position, mark.hex()]
    return dict(
        **fields,
        confirmation=digest(proof),
        trust="untrusted",
        evidence=[record.events[i - 1].model_dump(exclude_none=True) for i in selected],
    )


def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS reviews(
        number INTEGER PRIMARY KEY,id TEXT NOT NULL,at TEXT NOT NULL,report INTEGER NOT NULL,
        action TEXT NOT NULL,reason TEXT NOT NULL,recheck INTEGER,tip INTEGER NOT NULL,revision TEXT NOT NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS reviews_by_id ON reviews(id,number)")


def apply(store, decision, confirmation):
    """Recompute the preview under the writer lock. Only the local CLI calls this on disk."""
    db = store.db
    with db:
        db.execute("BEGIN IMMEDIATE")
        plan = preview(store, decision)
        if plan["confirmation"] != confirmation:
            raise ValueError("Stale preview")
        install(db)
        stamp = datetime.now(timezone.utc).isoformat()
        cur = db.execute(
            """INSERT INTO reviews(id,at,report,action,reason,recheck,tip,revision)
            VALUES(:id,:at,:report,:action,:reason,:recheck,:tip,:revision)""",
            dict(**plan, at=stamp),
        )
        return dict(
            number=cur.lastrowid, **decision.model_dump(), at=stamp, trust_changed=False
        )


@dataclass
class Effects:
    blocked: set
    basis: dict
    notes: list


def assess(db, record, wanted, checks, compatible):
    """Group identical approach labels within this history. No popularity votes."""
    negatives = [e for e in checks if e.data.result != "passed"]
    if not negatives:
        return Effects(set(), {}, [])
    decisions = active(record, history(db, record.id))
    labels = {
        e.seq: e.data.approach.casefold()
        for e in record.events
        if isinstance(e.data, Attempt)
    }
    blocked = set()
    basis = {}
    notes = []
    for e in negatives:
        c = e.data
        ref = f"{c.target}:{e.seq}"
        if not compatible(c.environment, wanted):
            notes.append("other scope " + ref)
        elif e.seq in decisions and exact(c.environment, wanted):
            seq = decisions[e.seq]
            basis[c.target] = max(seq, basis.get(c.target, 0))
            notes.append(f"reviewed {ref}/{seq}")
        else:
            blocked.update(
                seq for seq, label in labels.items() if label == labels[c.target]
            )
            notes.append(f"{c.result} {ref}")
    # Reposting a reviewed label cannot replace its approved check with a newer claim.
    approved = {labels[seq] for seq in basis}
    blocked.update(
        seq for seq, label in labels.items() if label in approved and seq not in basis
    )
    if len(notes) > 4:
        notes = notes[:2] + [f"{len(notes) - 4} more checks"] + notes[-2:]
    return Effects(blocked, basis, notes)
