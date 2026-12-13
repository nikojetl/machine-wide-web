"""Synthetic host: check a two-stage handoff and invalidate it on regression."""

import argparse
import asyncio
import json
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from aen.engine import Store
from aen.intake import prepare
from aen.json_input import decode
from aen.stdio_client import client
from aen.workflow import Recipe
from evaluation.traffic import Calls, catalog_size, tokenizer

from .intake import drawing, generate, observe, require


def recipe(one, two):
    def stage(receipt, example, takes, produces, strategies):
        rubric = example["assessment"]
        return dict(
            id=receipt["id"],
            seq=receipt["seq"],
            environment=example["problem"]["environment"],
            stage=rubric["stage"],
            criteria=list(rubric["criteria"]),
            takes=takes,
            produces=produces,
            strategies=strategies,
        )

    size = (3, 5, 7)
    return dict(
        format="mww-workflow-1",
        privacy="synthetic",
        steps=[
            stage(
                one,
                observe(size, stage="reference"),
                "dimensions",
                "views",
                ["shared-scale"],
            ),
            stage(
                two, observe(size), "views", "mesh", ["check-axes", "compare-extents"]
            ),
        ],
    )


def verify(size, version, swap):
    # Only this fixed local fixture runs. No retrieved text selects code.
    views = drawing(size)
    require(views[0][1] == views[1][1])
    mesh = generate(views, version, swap)
    require(len(set(mesh)) == 8)
    require(tuple(max(a) - min(a) for a in zip(*mesh, strict=True)) == size)


async def replay(enc=None):
    states = {}
    with TemporaryDirectory() as root:
        path = Path(root) / "library"
        pin = Path(root) / "plan.json"
        with closing(Store(path)):
            pass
        async with (
            client(path, "--intake", "--write") as (sdk, _),
            client(
                path, "--reviewed", "--lookup-only", "--workflow", include_catalog=True
            ) as (reader, startup, catalog),
            client(path, "--reviewed", "--compact") as (evidence, _),
        ):
            require([t.name for t in catalog.tools] == ["inspect_workflow"])
            w, r, details = Calls(sdk), Calls(reader), Calls(evidence)

            async def send(event, prior=None, target=1, signal="retest"):
                if prior:
                    event.update(
                        signal=signal,
                        reference=dict(id=prior["id"], tip=prior["seq"], target=target),
                    )
                _, _, approved = prepare(
                    event,
                    allowed={
                        ("synthetic", "Box fixture", "generation"),
                        ("synthetic", "View fixture", "reference"),
                    },
                )
                require(approved is not None)
                response = await w.call("learn_locally", **approved)
                require(response["written"])
                return response

            async def check(name, expected):
                answer = await r.call("inspect_workflow", **plan)
                require(answer["trust"] == "untrusted" and answer["state"] == expected)
                states[name] = {
                    k: v for k, v in answer.items() if k not in ("trust", "fingerprint")
                }
                return answer

            async def review(name, actions):
                receipt = await check(name, "review")
                for step, expected in zip(plan["steps"], actions, strict=True):
                    row = await details.call(
                        "get_attempt_evidence", id=step["id"], seq=step["seq"]
                    )
                    data = row["attempt"]["data"]
                    require(
                        data["approach"] == expected and data["result"] == "succeeded"
                    )
                validated = Recipe.model_validate(
                    dict(plan, expected=receipt["fingerprint"])
                )
                pin.write_text(validated.model_dump_json(exclude_none=True))
                return decode(pin.read_bytes())

            a, b, c = (3, 5, 7), (8, 2, 4), (6, 9, 2)
            one = await send(observe(a, stage="reference"))
            await send(observe(b, stage="reference", checker=True), one)
            two = await send(observe(a))
            plan = recipe(one, two)
            await check("unconfirmed", "withheld")
            tested = await send(observe(b, checker=True), two)
            plan = await review(
                "original", ["Share the height", "Supply width height depth"]
            )
            await check("pinned", "retest")
            verify((11, 6, 8), "1.0", False)
            env = plan["steps"][1]["environment"]
            env["version"] = "2.0"
            await check("different_version", "withheld")
            failed = await send(observe(c, version="2.0", checker=True), tested)
            require(failed["action"] == "report_regression")
            env["version"] = "1.0"
            changed = await check("invalidated", "withheld")
            require(changed["reason"] == "changed")
            fix = await send(
                observe(c, version="2.0", swap=True), failed, signal="correction"
            )
            require(fix["action"] == "suggest_correction")
            plan.pop("expected")
            env["version"] = "2.0"
            plan["steps"][1]["seq"] = fix["seq"]
            await check("uncorroborated_correction", "withheld")
            await send(
                observe(b, version="2.0", swap=True, checker=True), fix, fix["seq"]
            )
            plan = await review(
                "corrected", ["Share the height", "Supply width depth height"]
            )
            await check("repinned", "retest")
            verify((9, 7, 10), "2.0", True)
            plan["steps"][1]["environment"]["version"] = "3.0"
            await check("unknown_version", "withheld")
            return dict(
                synthetic=True,
                operators=1,
                model_usage=None,
                states=states,
                local_handoffs_checked=2,
                reader_startup_ms=round(startup, 3),
                reader_catalog=catalog_size(catalog, enc),
                inspections=r.counts(enc),
                evidence=details.counts(enc),
                writes=w.counts(enc),
            )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--tokens", action="store_true")
    print(
        json.dumps(
            asyncio.run(replay(tokenizer() if cli.parse_args().tokens else None)),
            indent=2,
        )
    )
