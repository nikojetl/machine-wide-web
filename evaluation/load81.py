"""Bounded synthetic local MCP trial. No real libraries or model calls."""

import argparse
import asyncio
import json
import platform
import sqlite3
from collections import Counter
from contextlib import AsyncExitStack, closing
from math import ceil
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from aen.engine import Store
from aen.linked import Submission
from aen.operations import backup, doctor
from aen.readback import Readback
from aen.spec import Problem

from .traffic import Calls, client


def require(ok):
    if not ok:
        raise ValueError("Unexpected load trial result")


def parent():
    return Problem(
        title="Read generated columns",
        description="Identify the expected column in a generated table",
        environment={"name": "Fixture reader", "version": "2.0"},
        keywords=["columns"],
        domain="data",
        agent={"client": "Local producer"},
        privacy="synthetic",
    )


def proposal(key, index):
    problem = parent().model_copy(
        update={"title": f"Read generated columns for table {index}"}
    )

    def obs(label):
        return dict(
            agent=problem.agent,
            evidence=dict(
                method="Compare fixture columns",
                observed=label,
                source="Generated data",
            ),
        )

    return Submission(
        problem=problem,
        related=key,
        expected_tip=0,
        link_agent=problem.agent,
        attempts=[
            dict(approach="Select by position", result="failed", **obs("Wrong column")),
            dict(
                approach=f"Match header for table {index}",
                result="succeeded",
                **obs("Matched column"),
            ),
        ],
        confirmation=dict(result="passed", **obs("Matched new fixture")),
    )


def summarize(peers):
    calls = Calls(None)
    calls.lines = [line for peer in peers for line in peer.lines]
    times = sorted(line[-1] for line in calls.lines)
    traffic = calls.counts(None)
    return dict(
        calls=len(times),
        median_ms=round(median(times), 3),
        p95_ms=round(times[ceil(0.95 * len(times)) - 1], 3),
        request_bytes=traffic["requests"]["bytes"],
        reply_bytes=traffic["replies"]["bytes"],
    )


def verify(path, key, known, final=False):
    with closing(Store(path, readonly=True)) as db:
        rows = db.export().records
        require(rows[0].id == key and not rows[0].events)
        for row in rows[1:]:
            expected = known[row.problem.title]
            require(len(row.events) == 4 and Readback.of(expected).matches(row))
        if final:
            require(len(rows) == len(known) + 1)
        return {row.problem.title: row.id for row in rows[1:]}


async def trial(mode, rounds=60):
    require(mode in ("delete", "wal") and rounds >= 4)
    with TemporaryDirectory() as folder:
        root = Path(folder)
        path = root / "trial"
        with closing(Store(path)) as db:
            require(db.db.execute("PRAGMA journal_mode=" + mode).fetchone()[0] == mode)
            key = db.create(parent())
        # Every fourth round races all writers on exactly the same payload.
        jobs = [
            [r * 4 + (0 if r % 4 == 0 else w) for r in range(rounds)] for w in range(4)
        ]
        tasks = {i: proposal(key, i) for indices in jobs for i in indices}
        known = {t.problem.title: t for t in tasks.values()}
        states = Counter()
        ids = {}
        queues = [asyncio.Queue(), asyncio.Queue()]
        copies = []
        samples = []
        thresholds = {n * rounds: asyncio.Event() for n in (1, 2, 3)}

        async def write(w, peer):
            for number in jobs[w]:
                x = tasks[number]
                resp = await peer.call(
                    "submit_linked_history", **x.model_dump(exclude_none=True)
                )
                require(resp["state"] in ("committed", "matching") and resp["tip"] == 4)
                require(ids.setdefault(x.problem.title, resp["id"]) == resp["id"])
                states[resp["state"]] += 1
                queues[w % 2].put_nowait((number, resp["id"]))
                if states.total() in thresholds:
                    thresholds[states.total()].set()

        async def read(q, peer):
            for _ in range(rounds * 2):
                number, row = await queues[q].get()
                args = dict(
                    query=row,
                    environment=tasks[number].problem.environment.model_dump(
                        exclude_none=True
                    ),
                )
                result = await peer.call("lookup_experience", **args)
                require(
                    result.get("id") == row
                    and result.get("trust") == "untrusted"
                    and result.get("seq") == 3
                    and result.get("approach") == tasks[number].attempts[-1].approach
                )

        async def snapshot(tick, signal):
            await signal.wait()
            before = ids.copy()
            dest = root / f"snapshot-{tick}"
            report = await asyncio.to_thread(backup, path, dest)
            rows = await asyncio.to_thread(verify, dest, key, known)
            require(
                report["events"] == len(rows) * 4 and before.items() <= rows.items()
            )
            copies.append(rows)
            samples.append(
                dict(
                    trigger_receipts=tick,
                    completed_at_receipts=states.total(),
                    histories=len(rows),
                )
            )

        started = perf_counter()
        async with AsyncExitStack() as stack:
            readers = []
            writers = []
            for group, flags in [
                (writers, ("--write", "--reviewed", "--linked"))
            ] * 4 + [(readers, ("--lookup-only", "--reviewed"))] * 2:
                sdk, _ = await stack.enter_async_context(client(path, *flags))
                group.append(Calls(sdk))
            ready = perf_counter()
            async with asyncio.timeout(120), asyncio.TaskGroup() as group:
                for w, peer in enumerate(writers):
                    group.create_task(write(w, peer))
                for q, peer in enumerate(readers):
                    group.create_task(read(q, peer))
                for tick, signal in thresholds.items():
                    group.create_task(snapshot(tick, signal))
            end = perf_counter()
        require(states["committed"] == len(tasks) and states.total() == rounds * 4)
        require(
            verify(path, key, known, True) == ids
            and len(set(ids.values())) == len(tasks)
        )
        require(
            len(copies) == 3 and all(rows.items() <= ids.items() for rows in copies)
        )
        report = doctor(path)
        require(report["events"] == 4 * len(tasks))
        dest = root / "final"
        require(backup(path, dest) == report and verify(dest, key, known, True) == ids)
        return dict(
            journal=mode,
            rounds=rounds,
            writers=len(writers),
            readers=len(readers),
            startup_seconds=round(ready - started, 3),
            workload_seconds=round(end - ready, 3),
            receipts=dict(states),
            writes=summarize(writers),
            lookups=summarize(readers),
            snapshots=sorted(samples, key=lambda row: row["trigger_receipts"]),
            final=report,
        )


async def run(rounds=60):
    return dict(
        python=platform.python_version(),
        sqlite=sqlite3.sqlite_version,
        synthetic=True,
        trials=[await trial(mode, rounds) for mode in ("delete", "wal")],
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--extended",
        action="store_true",
        help="Run 600 rounds per writer instead of 60",
    )
    print(
        json.dumps(
            asyncio.run(run(600 if parser.parse_args().extended else 60)), indent=2
        )
    )
