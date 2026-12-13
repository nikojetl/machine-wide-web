"""Bounded host-side routing. The network can only reorder local candidates."""

import asyncio
import math
import re
from collections import OrderedDict
from dataclasses import dataclass
from typing import Literal

from pydantic import Field, model_validator

from aen.compact import Answer
from aen.spec import ID, Closed, Environment, Label, Text


class Task(Closed):
    """All fields are host-controlled. Only query and environment travel."""

    query: ID | Text
    environment: Environment
    labels: tuple[Label, ...] = Field(min_length=2, max_length=32)

    @model_validator(mode="after")
    def unambiguous(self):
        if not self.environment.version or len(set(self.labels)) != len(self.labels):
            raise ValueError("Expected version and distinct options")
        return self


@dataclass(frozen=True)
class Costs:
    attempt_ms: float
    lookup_ms: float

    def __post_init__(self):
        for v in (self.attempt_ms, self.lookup_ms):
            if type(v) not in (float, int) or not math.isfinite(v) or v <= 0:
                raise ValueError("Use measured positive costs")


@dataclass
class History:
    observations: int = 0
    hit_distance: float = 0
    rejected: int = 0

    def skipped(self, remaining):
        # Two prior hits at half the search depth, one miss, one wrong hint.
        return ((remaining - 1) * (1 + self.hit_distance) - (1 + self.rejected)) / (
            4 + self.observations
        )

    def worthwhile(self, remaining, cost):
        return (
            remaining > 1 and self.skipped(remaining) * cost.attempt_ms > cost.lookup_ms
        )

    def observe(self, position, count, passed):
        self.observations += 1
        if position is not None:
            if passed:
                self.hit_distance += position / max(1, count - 1)
            else:
                self.rejected += 1


def candidate(task, reply):
    try:
        answer = Answer.model_validate(reply)
    except ValueError:
        return None
    e = task.environment
    scope = [e.name, e.version, e.os or ""]
    scope.extend(d.name + "@" + (d.version or "") for d in e.dependencies)
    if (
        not answer.id
        or not answer.seq
        or not 1 <= answer.seq <= 256
        or (task.query.startswith("exp_") and task.query != answer.id)
        or answer.privacy not in ("synthetic", "public-technical")
        or answer.status not in ("reported reproduction", "locally reproduced")
        or answer.scope != scope
        or answer.profile != e.profile
        or answer.condition != e.condition
        or any(
            not re.fullmatch(r"other scope [1-9][0-9]{0,2}:[1-9][0-9]{0,2}", note)
            for note in (answer.warnings or [])
        )
        or answer.alternatives
        or answer.superseded_by
        or answer.approach not in task.labels
    ):
        return None
    return task.labels.index(answer.approach)


@dataclass(frozen=True)
class Result:
    accepted: int | None
    tried: tuple[int, ...]
    confirmations: int
    cache: str
    lookup: str
    predicted_ms: float | None


Mode = Literal["scan", "cache", "always", "adaptive", "prefilled", "after_cache"]


def session_policy(records, *, state="cold"):
    """Choose before starting MCP. Only pass comparable, local host measurements.

    Each row is a previous same-size batch, with equal correctness and coverage
    required. A ready reader already has current calibration for this workload.
    """
    if state not in ("cold", "library", "ready"):
        raise ValueError("Unknown session state")
    if not records:
        return "cache"
    sizes = set()
    for record in records:
        a = record["modes"]["adaptive"]["totals"]
        b = record["modes"]["cache"]["totals"]
        sizes.add((record["block_kib"], b["tasks"]))
        if (
            any(a[k] != b[k] for k in ("tasks", "wrong", "withheld", "correct"))
            or a["wrong"]
        ):
            return "cache"
        costs = [a["work_ms"]]
        if state != "ready":
            costs.extend(
                [record["reader_startup_ms"], record["calibration"]["work_ms"]]
            )
        if state == "cold":
            costs.extend(
                [record["producer"]["startup_ms"], record["producer"]["work_ms"]]
            )
        if any(
            type(v) not in (float, int) or not math.isfinite(v) or v <= 0
            for v in [*costs, b["work_ms"]]
        ):
            raise ValueError("Use positive measured timings")
        if sum(costs) >= b["work_ms"]:
            return "cache"
    return "adaptive" if len(sizes) == 1 else "cache"


class Router:
    """One session, one authorized host. Never share state across operators."""

    def __init__(self, mode: Mode = "adaptive"):
        if mode not in (
            "scan",
            "cache",
            "always",
            "adaptive",
            "prefilled",
            "after_cache",
        ):
            raise ValueError("Unsupported route")
        self.mode = mode
        self.memo = OrderedDict()
        self.history = OrderedDict()

    @staticmethod
    def key(task):
        return (task.query, task.environment.model_dump_json(), task.labels)

    @staticmethod
    def _put(mapping, key, value):
        mapping[key] = value
        mapping.move_to_end(key)
        if len(mapping) > 128:
            mapping.popitem(last=False)

    def remember(self, task, index):
        if type(index) is not int or not 0 <= index < len(task.labels):
            raise ValueError("Unknown choice")
        self._put(self.memo, self.key(task), index)

    async def solve(self, task, costs, call, probe, confirm, *, limit=None):
        """Supply pure local checks. Neither callback receives returned text."""
        count = len(task.labels)
        if limit is None:
            limit = count
        if type(limit) is not int or not 1 <= limit <= count:
            raise ValueError("Invalid check budget")
        remaining = list(range(count))
        tried = []
        confirmations = 0
        use_cache = self.mode in ("cache", "prefilled", "adaptive", "after_cache")
        key = self.key(task)
        cache = "empty" if use_cache else "off"
        route = "skip"
        predicted = None

        def test(index):
            nonlocal confirmations
            remaining.remove(index)
            tried.append(index)
            if probe(index) is not True:
                return False
            confirmations += 1
            if confirm(index) is not True:
                return False
            if use_cache:
                self.remember(task, index)
            return True

        def result(i=None):
            return Result(i, tuple(tried), confirmations, cache, route, predicted)

        if use_cache and key in self.memo:
            index = self.memo.pop(key)
            if test(index):
                cache = "hit"
                return result(index)
            cache = "rejected"
            if len(tried) >= limit:
                return result()

        group = (task.environment.name, task.labels)
        track = self.history.get(group, History())
        depth = min(len(remaining), limit - len(tried))
        if self.mode == "adaptive":
            predicted = track.skipped(depth) * costs.attempt_ms
        if self.mode in ("always", "after_cache") or (
            self.mode == "adaptive" and track.worthwhile(depth, costs)
        ):
            try:
                reply = await asyncio.wait_for(
                    call(
                        "lookup_experience",
                        query=task.query,
                        environment=task.environment.model_dump(
                            exclude_none=True, exclude_defaults=True
                        ),
                    ),
                    timeout=2,
                )
                index = candidate(task, reply)
                route = "miss"
            except (OSError, ValueError, EOFError):
                route = "unavailable"
                index = None
            position = remaining.index(index) if index in remaining else None
            passed = False
            if position is not None:
                passed = test(index)
                route = "hit" if passed else "rejected"
            if self.mode == "adaptive":
                track.observe(
                    position, len(remaining) + int(position is not None), passed
                )
                self._put(self.history, group, track)
            if passed:
                return result(index)

        for index in remaining.copy():
            if len(tried) >= limit:
                break
            if test(index):
                return result(index)
        return result()
