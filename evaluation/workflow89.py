"""Local payload comparison on one stable, synthetic two-stage history."""

import argparse
import asyncio
import json
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from aen import intake
from aen.engine import Store
from aen.spec import REQUIRE_SETTINGS
from aen.stdio_client import client
from examples.intake import observe, require
from examples.workflow import recipe, verify

from .traffic import Calls, catalog_size, tokenizer


def seed(store, stage):
    def submit(event):
        x = intake.Candidate.model_validate(event, context=REQUIRE_SETTINGS)
        return intake.learn(store, x)

    first = submit(observe((3, 4, 5), stage=stage))
    test = observe((8, 3, 7), stage=stage, checker=True)
    test.update(signal="retest", reference=dict(id=first["id"], tip=1, target=1))
    require(submit(test)["written"])
    return first


def costs(enc, sessions, catalogs):
    counts = Calls(None)
    counts.lines = [line for client in sessions for line in client.lines]
    result = counts.counts(enc)
    result["tool_ms"] = round(sum(x[-1] for x in counts.lines), 3)
    for unit in ("bytes", "tokens"):
        result["total_" + unit] = (
            sum(
                [row[unit] for row in catalogs]
                + [result[k][unit] for k in ("requests", "replies")]
            )
            if enc or unit == "bytes"
            else None
        )
    return result


async def measure(enc):
    with TemporaryDirectory() as folder:
        path = Path(folder) / "library"
        with closing(Store(path, reviewed=True)) as db:
            plan = recipe(seed(db, "reference"), seed(db, "generation"))
        before = path.read_bytes()
        async with (
            client(path, "--reviewed", "--compact", include_catalog=True) as (
                plain,
                t1,
                c1,
            ),
            client(
                path, "--reviewed", "--lookup-only", "--workflow", include_catalog=True
            ) as (flow, t2, c2),
        ):
            a, b, details = Calls(plain), Calls(flow), Calls(plain)
            one, two = catalog_size(c1, enc), catalog_size(c2, enc)

            async def compact():
                for step in plan["steps"]:
                    r = await a.call(
                        "lookup_experience",
                        query=step["id"],
                        environment=step["environment"],
                    )
                    require(
                        r["seq"] == step["seq"]
                        and r["status"] == "reported reproduction"
                        and not r.get("warnings")
                    )

            async def inspect():
                r = await b.call("inspect_workflow", **plan)
                if "expected" in plan:
                    require(r["state"] == "retest")
                else:
                    require(r["state"] == "review")
                return r

            await compact()
            initial = await inspect()
            for step, method in zip(
                plan["steps"],
                ["Share the height", "Supply width height depth"],
                strict=True,
            ):
                d = await details.call(
                    "get_attempt_evidence", id=step["id"], seq=step["seq"]
                )
                require(
                    d["attempt"]["data"]["approach"] == method
                    and len(d["checks"]) == 1
                    and d["checks"][0]["data"]["result"] == "passed"
                    and d["next_offset"] is None
                )
            plan["expected"] = initial["fingerprint"]
            rows = []
            for i in range(1, 9):
                for op in (inspect, compact) if i % 2 else (compact, inspect):
                    await op()
                    verify((11 + i, 7, 9), "1.0", False)
                rows.append(
                    dict(
                        reuses=i,
                        compact=costs(enc, [a, details], [one]),
                        workflow=costs(enc, [b, details], [one, two]),
                    )
                )
        require(before == path.read_bytes())
        return dict(
            synthetic=True,
            operators=1,
            model_usage=None,
            histories=2,
            unchanged=True,
            encoding=enc.name if enc else None,
            compact_catalog=one,
            workflow_catalog=two,
            startup_ms=[round(t1, 3), round(t2, 3)],
            cumulative=rows,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tokens", action="store_true")
    print(
        json.dumps(
            asyncio.run(measure(tokenizer() if parser.parse_args().tokens else None)),
            indent=2,
        )
    )
