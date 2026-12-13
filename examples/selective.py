"""Use a bounded local check before revealing an unresolved technical question."""

from collections import OrderedDict
from dataclasses import dataclass, replace
from typing import Callable

from aen.batch_lookup import grouped
from aen.compact import BATCH_LIMIT
from aen.context import table

from .economic_client import Router, Task, candidate


@dataclass(frozen=True)
class Job:
    task: Task
    order: tuple[int, ...]
    check: Callable[[int], bool]

    def __post_init__(self):
        if (
            not isinstance(self.task, Task)
            or not callable(self.check)
            or type(self.order) is not tuple
            or any(type(i) is not int for i in self.order)
            or sorted(self.order) != list(range(len(self.task.labels)))
        ):
            raise ValueError("Use a complete host-owned test order")


def table_scope(job, sample):
    """Classify a two-column sample locally. Never retain the input or guess a dialect."""
    signal = table(sample)
    env = job.task.environment
    if (
        signal.stop
        or env.profile not in (None, signal.profile)
        or env.condition not in (None, signal.condition)
    ):
        raise ValueError("Missing, ambiguous or conflicting table evidence")
    env = env.model_copy(
        update=dict(profile=signal.profile, condition=signal.condition)
    )
    return replace(job, task=job.task.model_copy(update=dict(environment=env)))


@dataclass(frozen=True)
class Outcome:
    accepted: int | None
    tried: tuple[int, ...]
    queried: bool
    suggested: int | None
    remembered: bool
    conflicting: bool


class LocalChoices:
    """Last passing local index. Keep one instance per trusted session and recheck every hit."""

    def __init__(self, *, guard_conflicts=True):
        self._recent = OrderedDict()
        self._checks = OrderedDict()
        self.guard_conflicts = guard_conflicts

    def observe(self, task, index, passed):
        if not self.guard_conflicts:
            return
        key = Router.key(task)
        good, bad = self._checks.pop(key, (set(), set()))
        (good if passed else bad).add(index)
        self._checks[key] = (good, bad)
        if len(self._checks) > 128:
            expired, _ = self._checks.popitem(last=False)
            self._recent.pop(expired, None)

    def conflicted(self, task):
        row = self._checks.get(Router.key(task))
        return bool(row and not row[0].isdisjoint(row[1]))

    def previous(self, task):
        return None if self.conflicted(task) else self._recent.get(Router.key(task))

    def replace(self, task, index):
        key = Router.key(task)
        self._recent.pop(key, None)
        if index is not None and not self.conflicted(task):
            if type(index) is not int or not 0 <= index < len(task.labels):
                raise ValueError("Unexpected index")
            self._recent[key] = index
            if len(self._recent) > 128:
                self._recent.popitem(last=False)


async def resolve(jobs, call=None, *, first=True, memory=None, sequential=False):
    """Accept only literal True from a host assertion. The adapter returns MCP structuredContent.

    With no adapter, search locally. With first=True defer any call until local trials
    finish. With memory, test the last accepted index first even when it previously passed.
    """
    if not 1 <= len(jobs) <= BATCH_LIMIT or any(
        not isinstance(job, Job) for job in jobs
    ):
        raise ValueError("Expected one to eight local jobs")
    n = len(jobs)
    orders = [list(job.order) for job in jobs]
    tried = [[] for _ in jobs]
    accepted = [None] * n
    hints = [None] * n
    remembered = [False] * n
    pending = []

    def test(i):
        index = orders[i].pop(0)
        tried[i].append(index)
        passed = jobs[i].check(index) is True
        if memory is not None:
            memory.observe(jobs[i].task, index, passed)
        if passed:
            accepted[i] = index
            return True
        return False

    # Decide the initial order from the same pre-batch state for every job.
    previous = [
        memory.previous(job.task) if memory is not None else None for job in jobs
    ]
    for i, old in enumerate(previous):
        if old is not None:
            remembered[i] = True
            orders[i].remove(old)
            orders[i].insert(0, old)
        if (first or remembered[i]) and test(i):
            continue
        if call is not None and len(orders[i]) > 1:
            pending.append(i)

    # Contradictory local observations mean the current scope cannot distinguish
    # the inputs. Skip the request, then continue only with host-owned checks.
    if memory is not None:
        pending = [i for i in pending if not memory.conflicted(jobs[i].task)]
    if pending:
        requests = [
            dict(
                query=jobs[i].task.query,
                environment=jobs[i].task.environment.model_dump(
                    exclude_none=True, exclude_defaults=True
                ),
            )
            for i in pending
        ]
        if sequential:
            replies = [await call("lookup_experience", **req) for req in requests]
        else:
            replies = await grouped(call, requests)
        for i, reply in zip(pending, replies, strict=True):
            hint = candidate(jobs[i].task, reply)
            hints[i] = hint
            if hint is not None and hint in orders[i]:
                orders[i].remove(hint)
                orders[i].insert(0, hint)
    for i, job in enumerate(jobs):
        while accepted[i] is None and orders[i]:
            test(i)
        if memory is not None:
            memory.replace(job.task, accepted[i])
    return [
        Outcome(
            accepted[i],
            tuple(tried[i]),
            i in pending,
            hints[i],
            remembered[i],
            memory is not None and memory.conflicted(jobs[i].task),
        )
        for i in range(n)
    ]
