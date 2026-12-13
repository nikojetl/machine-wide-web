"""Paired local checks with real stdio lookups. No model, external calls or user library."""

import argparse
import asyncio
import json
import random
from contextlib import AsyncExitStack, closing
from dataclasses import replace
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from aen.engine import Store
from aen.fixtures import API, CASES, CSV, CSV_SAMPLES, execute, seed
from examples.economic_client import Task
from examples.selective import Job, LocalChoices, resolve, table_scope

from .traffic import Calls, catalog_size, client, tokenizer

MODES = (
    "local",
    "sequential",
    "snapshot",
    "first",
    "memory",
    "memory_first",
    "guarded_memory",
    "guarded",
    "profiled_local",
    "profiled",
    "direct_local",
)
PROFILES = {
    "sequential": "single",
    "snapshot": "snapshot",
    "first": "snapshot",
    "memory_first": "snapshot",
    "guarded": "snapshot",
    "profiled": "snapshot",
}


def workload(rounds=30, seed_value=17):
    # Same case-major draw order as the original six-case benchmark. Transpose
    # only after shuffling. A round is a set of independent tasks ready together.
    rng = random.Random(seed_value)
    batches = [[] for _ in range(rounds)]
    cases = [(f, "1.0", 0) for f in CASES] + [(API, "2.0", 1), (CSV, "1.0", 1)]
    for case, version, variant in cases:
        task = Task(
            query=case.error + " " + case.name,
            environment=case.env(version),
            labels=case.options,
        )

        def check(index, f=case, v=variant):
            return execute(f, index, v)[0]

        for batch in batches:
            batch.append(
                Job(
                    task,
                    tuple(rng.sample(range(len(case.options)), len(case.options))),
                    check,
                )
            )
    return batches


def profile_batch(batch, direct=False):
    # The legacy library has no CSV profile. Both dialects must abstain there.
    result = list(batch)
    positions = [
        i for i, row in enumerate(batch) if row.task.environment.name == CSV.name
    ]
    for i, sample in zip(positions, CSV_SAMPLES, strict=True):
        row = table_scope(batch[i], sample)
        if direct:
            # Stronger host-only control: use the observed separator as a local parser choice.
            first = {"csv-comma": 0, "csv-semicolon": 1, "csv-tab": 2}[
                row.task.environment.profile
            ]
            row = replace(
                row, order=(first,) + tuple(j for j in row.order if j != first)
            )
        result[i] = row
    return result


async def study(path, rounds=30, enc=None, seed_value=17):
    if path.exists() or path.is_symlink():
        raise ValueError("Use a new temporary library")
    t = perf_counter()
    with closing(Store(path)) as writer:
        seed(writer, update=False)
    setup = round((perf_counter() - t) * 1000, 3)
    batches = workload(rounds, seed_value)
    memories = {
        mode: LocalChoices(guard_conflicts=mode not in ("memory", "memory_first"))
        for mode in (
            "memory",
            "memory_first",
            "guarded_memory",
            "guarded",
            "profiled_local",
            "profiled",
            "direct_local",
        )
    }
    outcomes = {mode: [] for mode in MODES}
    elapsed = {mode: [] for mode in MODES}
    calls = {}
    catalogs = {}
    async with AsyncExitStack() as stack:
        readers = {}
        for name, flags in (("single", ()), ("snapshot", ("--snapshot",))):
            session, startup, catalog = await stack.enter_async_context(
                client(
                    path, "--lookup-only", "--reviewed", *flags, include_catalog=True
                )
            )
            readers[name] = session
            catalogs[name] = dict(
                startup_ms=round(startup, 3), **catalog_size(catalog, enc)
            )
        for mode, profile in PROFILES.items():
            calls[mode] = Calls(readers[profile])
        for number, batch in enumerate(batches):
            start = number % len(MODES)
            for mode in MODES[start:] + MODES[:start]:
                adapter = calls[mode].call if mode in calls else None
                begin = perf_counter()
                rows = (
                    profile_batch(batch, mode == "direct_local")
                    if mode in ("profiled_local", "profiled", "direct_local")
                    else batch
                )
                row = await resolve(
                    rows,
                    adapter,
                    first=mode in ("first", "memory_first", "guarded", "profiled"),
                    memory=memories.get(mode),
                    sequential=mode == "sequential",
                )
                elapsed[mode].append((perf_counter() - begin) * 1000)
                outcomes[mode].extend(row)
    if outcomes["sequential"] != outcomes["snapshot"]:
        raise ValueError("Lookup routing changed results")
    results = {}
    for mode, values in outcomes.items():
        counts = calls[mode].counts(enc) if mode in calls else None
        probes = sum(len(job.tried) for job in values)
        successful = sum(job.accepted is not None for job in values)
        tool_calls = counts["calls"] if counts else 0
        tokens = None
        if enc:
            tokens = (
                sum(counts[k]["tokens"] for k in ("requests", "replies"))
                if counts
                else 0
            )
        results[mode] = dict(
            tasks=len(values),
            passed=successful,
            local_checks=probes,
            failed_checks=probes - successful,
            questions=sum(job.queried for job in values),
            table_observations=2 * rounds
            if mode in ("profiled_local", "profiled", "direct_local")
            else 0,
            conflicting_after_batch=sum(job.conflicting for job in values),
            suggestions=sum(job.suggested is not None for job in values),
            wrong_suggestions=sum(
                job.suggested is not None and job.suggested != job.accepted
                for job in values
            ),
            repeated_local_choice=sum(job.remembered for job in values),
            checks_plus_calls=probes + tool_calls,
            work_ms=round(sum(elapsed[mode]), 3),
            median_batch_ms=round(median(elapsed[mode]), 3),
            profile=PROFILES.get(mode),
            payload_tokens=tokens,
            including_one_catalog_tokens=tokens + catalogs[PROFILES[mode]]["tokens"]
            if enc and tool_calls
            else tokens,
            mcp=counts,
        )
    return dict(
        kind="Synthetic local clients",
        rounds=rounds,
        seed=seed_value,
        producer_ms=setup,
        task_count=sum(map(len, batches)),
        model_usage=None,
        encoding=enc.name if enc else None,
        readers=catalogs,
        results=results,
    )


async def main(enc=None, repeat=False):
    runs = []
    for seed_value in range(17, 22) if repeat else (17,):
        with TemporaryDirectory() as folder:
            runs.append(
                await study(Path(folder) / "library", enc=enc, seed_value=seed_value)
            )
    print(json.dumps(runs if repeat else runs[0], indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tokens", action="store_true")
    parser.add_argument(
        "--repeat",
        action="store_true",
        help="Repeat with five fixed shuffle seeds, resetting each library and local session",
    )
    args = parser.parse_args()
    asyncio.run(main(tokenizer() if args.tokens else None, args.repeat))
