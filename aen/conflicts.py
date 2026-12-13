"""Closed local diagnostics. Neither importing nor inspecting one can authorize work."""

import argparse
import json
import sys
from collections import deque
from typing import Annotated, Literal

from pydantic import ConfigDict, Field, model_validator

from .spec import Closed

Index = Annotated[int, Field(ge=0, le=31)]
Matches = Annotated[tuple[Index, ...], Field(max_length=32)]
Reason = Literal[
    "unique",
    "reference_conflict",
    "no_match",
    "tie",
    "invalid_check",
    "budget",
    "direct",
]
Policy = Literal["observe", "on_conflict", "always", "direct"]
LIMIT = 4096


def needs_rule(policy, reason, reference):
    if reason == "direct":
        return True
    if reason == "unique":
        return policy == "always"
    return (
        reason == "reference_conflict"
        and len(reference or ()) == 1
        and policy in ("always", "on_conflict")
    )


class Frozen(Closed):
    model_config = ConfigDict(frozen=True)


class Trace(Frozen):
    options: int = Field(ge=2, le=32)
    policy: Policy
    reason: Reason
    examples: Matches
    reference: Matches | None
    checks: int = Field(ge=0, le=128)
    rule: Literal["skipped", "missing", "scope", "budget", "invalid_check", "tested"]
    first: Matches | None
    second: Matches | None
    rule_checks: int = Field(ge=0, le=64)

    @model_validator(mode="after")
    def validate_trace(self):
        for group in (self.examples, self.reference, self.first, self.second):
            if group is not None and (
                tuple(sorted(set(group))) != group
                or any(i >= self.options for i in group)
            ):
                raise ValueError("Invalid candidate set")
        if (self.policy == "direct") != (self.reason == "direct"):
            raise ValueError("Wrong comparison mode")
        n = len(self.examples)
        if self.checks > 4 * self.options or (self.reason == "direct") != (
            self.checks == 0
        ):
            raise ValueError("Invalid check count")
        if self.reason in ("unique", "reference_conflict"):
            if (
                n != 1
                or self.reference is None
                or self.checks < 2 * self.options + 1
                or (self.examples == self.reference) != (self.reason == "unique")
            ):
                raise ValueError("Inconsistent local finding")
        elif (
            self.reference is not None
            or (n >= 2) != (self.reason == "tie")
            or n == 1
            or (self.reason in ("no_match", "tie") and self.checks < self.options + n)
        ):
            raise ValueError("Unexpected candidates")
        if needs_rule(self.policy, self.reason, self.reference) != (
            self.rule != "skipped"
        ):
            raise ValueError("Wrong rule stage")
        if self.rule == "tested":
            if (
                self.first is None
                or self.second is None
                or self.rule_checks != 2 * self.options
            ):
                raise ValueError("Incomplete rule")
        elif self.first is not None or self.second is not None:
            raise ValueError("Partial results")
        elif self.rule == "invalid_check":
            if not 1 <= self.rule_checks <= 2 * self.options:
                raise ValueError("Invalid rule count")
        elif self.rule_checks:
            raise ValueError("Unexpected checks")
        return self

    def proposed(self):
        if self.rule == "skipped":
            return self.examples[0] if self.reason == "unique" else None
        if self.rule != "tested" or self.first != self.second or len(self.first) != 1:
            return None
        choice = self.first[0]
        if self.policy != "direct" and choice not in self.examples + (
            self.reference or ()
        ):
            return None
        return choice


class Report(Frozen):
    format: Literal["aen-conflict-1"]
    trace: Trace
    required: bool
    library: Literal["skipped", "agree", "disagree", "unsupported", "unavailable"]
    hint: Index | None
    accepted: Index | None

    @model_validator(mode="after")
    def consistent(self):
        proposed = self.trace.proposed()
        if (self.library != "skipped") != (self.required and proposed is not None):
            raise ValueError("Lookup policy mismatch")
        if self.library in ("agree", "disagree"):
            if (
                self.hint is None
                or self.hint >= self.trace.options
                or (self.hint == proposed) != (self.library == "agree")
            ):
                raise ValueError("Inconsistent hint")
        elif self.hint is not None:
            raise ValueError("Unexpected hint")
        expected = proposed if not self.required or self.library == "agree" else None
        if self.accepted != expected:
            raise ValueError("Inconsistent result")
        return self

    @property
    def conflicted(self):
        t = self.trace
        return (
            t.reason == "reference_conflict"
            or self.library == "disagree"
            or (t.rule == "tested" and t.proposed() is None)
        )

    def next_step(self):
        t = self.trace
        if self.accepted is not None:
            return "local_only" if not self.required else "supported"
        if self.library != "skipped":
            return "retry_read" if self.library == "unavailable" else "review_library"
        if t.rule in ("missing", "scope"):
            return "check_binding"
        if t.rule in ("budget", "invalid_check") or t.reason in (
            "invalid_check",
            "budget",
        ):
            return "retry_checks"
        if t.reason in ("no_match", "tie"):
            return "more_examples"
        return "review_requirement"

    def brief(self):
        return dict(
            accepted=self.accepted, conflict=self.conflicted, next=self.next_step()
        )


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Repeated key")
    return obj


def parse(raw: bytes):
    if type(raw) is not bytes or not 1 <= len(raw) <= LIMIT:
        raise ValueError("Invalid local diagnostic")
    try:
        json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        return Report.model_validate_json(raw)
    except (ValueError, RecursionError):
        raise ValueError("Invalid local diagnostic") from None


class Journal:
    """One host session. Sequence numbers do not confer permission."""

    def __init__(self, capacity=32):
        if type(capacity) is not int or not 1 <= capacity <= 128:
            raise ValueError("Expected capacity from 1 to 128")
        self._items = deque(maxlen=capacity)
        self._serial = 0
        self._epoch = 0

    @property
    def epoch(self):
        return self._epoch

    def clear(self):
        self._epoch += 1
        self._items.clear()

    def record(self, report, epoch):
        if type(report) is not Report or epoch != self._epoch:
            raise ValueError("Invalid report or cleared session")
        safe = parse(report.model_dump_json().encode())
        self._serial += 1
        self._items.append((self._serial, safe))
        return self._serial

    def recent(self, *, conflicts_only=False, limit=8):
        if (
            type(conflicts_only) is not bool
            or type(limit) is not int
            or not 1 <= limit <= 32
        ):
            raise ValueError("Invalid history request")
        return [
            dict(seq=i, **r.brief())
            for i, r in self._items
            if not conflicts_only or r.conflicted
        ][-limit:]

    def detail(self, seq):
        if type(seq) is int:
            for i, r in self._items:
                if i == seq:
                    return r
        raise ValueError("No such local diagnostic")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["schema", "check"])
    if parser.parse_args().action == "schema":
        print(json.dumps(Report.model_json_schema(), indent=2))
        return
    try:
        parse(sys.stdin.buffer.read(LIMIT + 1))
    except ValueError:
        print('{"valid":false}')
        raise SystemExit(1) from None
    print('{"valid":true}')


if __name__ == "__main__":
    main()
