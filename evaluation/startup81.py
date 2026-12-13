"""Replay one development defect with fixed probes and the normal MCP tools."""

import argparse
import asyncio
import json
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from aen.exporting import export_file
from aen.operations import initialize

from .traffic import Calls, catalog_size, client, tokenizer

FIX = "Start one explicit transaction and issue schema statements individually"
TITLE = "SQLite FTS5 initialization after disk full"


def require(ok):
    if not ok:
        raise ValueError("Unexpected storage replay result")


def run_probe(python):
    raw = subprocess.check_output(
        [python, "-I", "-B", "examples/ddl_probe.py"], timeout=15
    )
    result = json.loads(raw)
    bad = dict(tables_after_failure=1, retry=False)
    good = dict(tables_after_failure=0, retry=True)
    require(result["controls"] == dict(implicit=bad, explicit=good, script=bad))
    return result


def observation(run, label):
    return dict(
        agent=dict(client="Python " + run["python"] + " " + label),
        environment=dict(name="SQLite", version=run["sqlite"]),
        evidence=dict(
            method="Count tables at six pages and retry with more space",
            observed="No tables remained and retry succeeded",
            source="Generated in memory database",
        ),
    )


async def replay(interpreters, enc=None, full=False):
    start = perf_counter()
    sessions = []

    @asynccontextmanager
    async def open_session(path, *flags):
        async with client(path, *flags, include_catalog=True) as (sdk, ms, tools):
            sessions.append(
                dict(
                    profile="--validate-only"
                    if "--validate-only" in flags
                    else flags[0],
                    startup_ms=round(ms, 3),
                    catalog=catalog_size(tools, enc),
                )
            )
            yield sdk

    with TemporaryDirectory() as tmp:
        original = Path(tmp) / "source"
        restored = Path(tmp) / "restored"
        export = Path(tmp) / "bundle.json"
        source = run_probe(interpreters[0])
        base = observation(source, "producer")
        problem = dict(
            title=TITLE,
            description="Retry failed after partial table creation during search index setup",
            agent=base["agent"],
            environment=base["environment"],
            keywords=["sqlite", "fts5", "transaction"],
            domain="data",
            privacy="synthetic",
            error="database or disk is full",
        )
        async with open_session(original, "--write") as sdk:
            calls = Calls(sdk)
            key = (await calls.call("contribute_experience", problem=problem))["id"]
            for approach, explanation in [
                (
                    "Use implicit transaction handling",
                    "Table creation was already committed",
                ),
                (
                    "Start a transaction before using executescript",
                    "The script helper committed the pending transaction",
                ),
            ]:
                failed = dict(
                    **base, approach=approach, result="failed", explanation=explanation
                )
                failed["evidence"] = dict(
                    base["evidence"], observed="One table remained and retry failed"
                )
                await calls.call("record_attempt", id=key, attempt=failed)
            seq = (
                await calls.call(
                    "record_attempt",
                    id=key,
                    attempt=dict(**base, approach=FIX, result="succeeded"),
                )
            )["seq"]
            require(seq == 3)
            producer = calls.counts(enc)
        saved = export_file(original, export)
        require(
            saved["records"] == 1
            and initialize(restored, export.read_bytes())["events"] == 3
        )
        results = []
        supported = {source["sqlite"]}
        for python in interpreters[1:]:
            # Get the local software version before lookup. Run the fixed controls afterward.
            version = subprocess.check_output(
                [
                    python,
                    "-I",
                    "-B",
                    "-c",
                    "import sqlite3; print(sqlite3.sqlite_version)",
                ],
                text=True,
                timeout=15,
            ).strip()
            args = dict(
                query="SQLite FTS5 disk full initialization",
                environment=dict(name="SQLite", version=version),
            )
            async with open_session(restored, "--lookup-only", "--reviewed") as sdk:
                reader = Calls(sdk)
                previous = await reader.call("lookup_experience", **args)
            match = version in supported
            require(
                (
                    previous.get("id") == key
                    and previous.get("seq") == seq
                    and previous.get("approach") == FIX
                )
                if match
                else not previous.get("approach")
            )
            current = run_probe(python)
            require(current["sqlite"] == version)
            opts = () if full else ("--validate-only", key, str(seq))
            async with open_session(restored, "--write", *opts) as sdk:
                writer = Calls(sdk)
                await writer.call(
                    "record_validation",
                    id=key,
                    validation=dict(
                        **observation(current, "receiver " + str(len(results) + 1)),
                        target=seq,
                        result="passed",
                    ),
                )
            async with open_session(restored, "--lookup-only", "--reviewed") as sdk:
                after = Calls(sdk)
                now = await after.call("lookup_experience", **args)
                require(
                    now.get("id") == key
                    and now.get("seq") == seq
                    and now.get("approach") == FIX
                    and now.get("trust") == "untrusted"
                )
            supported.add(version)
            results.append(
                dict(
                    probe=current,
                    before="offered" if match else "withheld",
                    after="offered",
                    status=now["status"],
                    lookup=reader.counts(enc),
                    validation=writer.counts(enc),
                    recheck=after.counts(enc),
                )
            )
        return dict(
            producer=source,
            contribution=producer,
            receivers=results,
            model_usage=None,
            encoding=enc.name if enc else None,
            sessions=sessions,
            seconds=round(perf_counter() - start, 3),
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--interpreters",
        nargs=3,
        default=[sys.executable] * 3,
        help="Three trusted local Python executables for the fixed probes",
    )
    parser.add_argument("--tokens", action="store_true")
    parser.add_argument(
        "--full-writer",
        action="store_true",
        help="Use the ordinary writer for the two checks in this disposable trial",
    )
    args = parser.parse_args()
    print(
        json.dumps(
            asyncio.run(
                replay(
                    args.interpreters,
                    tokenizer() if args.tokens else None,
                    args.full_writer,
                )
            ),
            indent=2,
        )
    )
