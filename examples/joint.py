"""Check duplicate removal with two empty placeholders over local stdio."""

import asyncio
import csv
import json
from contextlib import closing
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from aen.engine import Store
from aen.intake import prepare
from aen.stdio_client import client
from aen.tabular import csv_checklist
from evaluation.traffic import Calls

from .intake import require

NAME = "Row cleanup"
ENV = dict(name=NAME, version="1.0", profile="csv-comma")
JOINT = "csv-plain-blanks"
METHODS = (
    "Keep the first occurrence of every value",
    "Deduplicate nonempty cells only",
)


def run_case(text, fixed=False):
    (row,) = csv.reader(StringIO(text, newline=""), strict=True)
    if not fixed:
        return list(dict.fromkeys(row))
    seen = set()
    kept = []
    for value in row:
        if not value or value not in seen:
            kept.append(value)
            if value:
                seen.add(value)
    return kept


def observation(
    text, expected, prior=None, *, target=1, fixed=False, correct=False, general=False
):
    actual = run_case(text, fixed)
    env = dict(ENV)
    if not general:
        (env["condition"],) = csv_checklist(text, ENV["profile"], authorized=True)
    success = actual == expected
    x = dict(
        signal="lesson" if not prior else "correction" if correct else "retest",
        problem=dict(
            title="Keep empty positions during deduplication",
            description="Remove repeated nonempty values and retain every empty cell",
            domain="data",
            keywords=["table", "duplicates"],
            privacy="synthetic",
            environment=env,
            agent=dict(
                client="Fixture builder" if not prior or correct else "Fixture checker",
                model=None,
                effort=None,
            ),
        ),
        approach=METHODS[int(fixed)],
        assessment=dict(
            stage="conversion",
            criteria=dict(completeness="passed" if success else "failed"),
        ),
        evidence=dict(
            method="Compare ordered cells",
            source="Generated row",
            observed="Ordered cells matched"
            if success
            else "One empty position was lost",
        ),
    )
    if prior:
        x["reference"] = dict(id=prior["id"], tip=prior["seq"], target=target)
    _, _, approved = prepare(x, allowed={("synthetic", NAME, "conversion")})
    require(approved is not None)
    return approved


def query(key, seq=1, conditions=(JOINT,)):
    return dict(
        id=key,
        seq=seq,
        environment=ENV,
        privacy="synthetic",
        stage="conversion",
        criteria=["completeness"],
        required_conditions=list(conditions),
    )


async def measure():
    with TemporaryDirectory() as folder:
        path = Path(folder) / "library"
        with closing(Store(path)):
            pass
        async with (
            client(path, "--intake", "--write") as (writer, _),
            client(path, "--reviewed", "--lookup-only", "--coverage") as (reader, _),
            client(path, "--reviewed", "--compact") as (compact, _),
        ):
            w, r, c = Calls(writer), Calls(reader), Calls(compact)
            states = {}
            prior = None

            async def send(text, expected, action, **options):
                nonlocal prior
                args = observation(text, expected, prior, **options)
                prior = await w.call("learn_locally", **args)
                require(prior["written"] and prior["action"] == action)

            async def inspect(name, status, seq=1, conditions=(JOINT,)):
                q = query(prior["id"], seq, conditions)
                answer = await r.call("inspect_coverage", **q)
                require(answer["state"] == status)
                states[name] = dict(
                    state=status, checks=[check["state"] for check in answer["checks"]]
                )
                if conditions == (JOINT,):
                    brief = await c.call(
                        "lookup_experience",
                        query=q["id"],
                        environment=dict(ENV, condition=JOINT),
                    )
                    require(brief.get("seq") == (seq if status == "review" else None))

            await send("a,b", ["a", "b"], "create_experience", general=True)
            await send("a,,b", ["a", "", "b"], "add_validation")
            await send("b,b,c", ["b", "c"], "add_validation")
            await inspect(
                "separate", "review", conditions=("csv-plain-empty", "csv-plain-repeat")
            )
            await inspect(
                "combined", "withheld", conditions=("csv-plain-empty-repeat",)
            )
            # Distinguish repeated named values from repeated empty cells.
            await send("a,,b,a", ["a", "", "b"], "add_validation")
            await inspect(
                "single_empty", "review", conditions=("csv-plain-empty-repeat",)
            )
            await inspect("repeated_blanks", "withheld")
            await send("a,,,b", ["a", "", "", "b"], "report_regression")
            await inspect("two_empty", "withheld")
            await send(
                "a,,,b",
                ["a", "", "", "b"],
                "suggest_correction",
                fixed=True,
                correct=True,
            )
            fix = prior["seq"]
            await inspect("unconfirmed", "withheld", fix)
            await send(
                "x,,y,,z",
                ["x", "", "y", "", "z"],
                "add_validation",
                fixed=True,
                target=fix,
            )
            await inspect("confirmed", "review", fix)
            evidence = await c.call("get_attempt_evidence", id=prior["id"], seq=fix)
            require(
                evidence["attempt"]["data"]["approach"] == METHODS[1]
                and evidence["checks"][0]["data"]["result"] == "passed"
            )
            require(run_case(",p,r,,,q", True) == ["", "p", "r", "", "", "q"])
            await inspect(
                "extra_feature", "withheld", fix, ("csv-plain-blanks-repeat",)
            )
            unknown = await c.call(
                "lookup_experience",
                query=prior["id"],
                environment=dict(ENV, version="2.0", condition=JOINT),
            )
            require(not unknown.get("approach"))
            return dict(
                synthetic=True,
                operators=1,
                model_usage=None,
                states=states,
                corrected_attempt=fix,
                passing_check=prior["seq"],
                fresh_row_passed=True,
                unknown_version="withheld",
                calls=dict(
                    writes=len(w.lines), coverage=len(r.lines), other_reads=len(c.lines)
                ),
            )


if __name__ == "__main__":
    print(json.dumps(asyncio.run(measure()), indent=2))
