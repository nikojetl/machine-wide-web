"""Generated rectangle views and box vertices. No images, models or services."""

import asyncio
import json
from contextlib import closing
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory

from aen.engine import Store
from aen.intake import prepare
from aen.stdio_client import client
from evaluation.traffic import Calls


def require(condition):
    if not condition:
        raise ValueError("Unexpected fixture outcome")


def drawing(size, shifted=False):
    width, height, depth = size
    return (width, height), (depth, height + int(shifted))


def generate(views, version, swap):
    (width, height), (depth, _) = views
    supplied = (width, depth, height) if swap else (width, height, depth)
    x, y, z = supplied
    if version == "2.0":
        y, z = z, y
    return list(product((0, x), (0, y), (0, z)))


def observe(
    size, *, stage="generation", version="1.0", swap=False, shifted=False, checker=False
):
    views = drawing(size, shifted)
    if stage == "reference":
        tests = dict(
            dimensions=views[0] == size[:2], alignment=views[0][1] == views[1][1]
        )
        name = "View fixture"
        title = "Align reference views"
        action = "Use separate heights" if shifted else "Share the height"
    else:
        require(views[0][1] == views[1][1])
        vertices = generate(views, version, swap)
        extents = tuple(max(axis) - min(axis) for axis in zip(*vertices, strict=True))
        tests = dict(geometry=len(set(vertices)) == 8, dimensions=extents == size)
        name = "Box fixture"
        title = "Preserve box dimensions"
        action = "Supply width depth height" if swap else "Supply width height depth"
    observed = " and ".join(
        k + (" passed" if ok else " failed") for k, ok in tests.items()
    )
    return dict(
        signal="lesson",
        approach=action,
        problem=dict(
            title=title,
            description="Check generated dimensions",
            domain="testing",
            privacy="synthetic",
            keywords=["dimensions"],
            environment=dict(name=name, version=version),
            agent=dict(
                client="Fixture checker" if checker else "Fixture builder",
                model=None,
                effort=None,
                directed_by=dict(client="Fixture planner", model=None, effort=None),
            ),
        ),
        evidence=dict(
            method="Compare coordinates", source="Generated box", observed=observed
        ),
        assessment=dict(
            stage=stage,
            criteria={k: "passed" if ok else "failed" for k, ok in tests.items()},
        ),
    )


async def replay():
    actions = []
    with TemporaryDirectory() as root:
        path = Path(root) / "library"
        with closing(Store(path)):
            pass
        async with (
            client(path, "--intake", "--write") as (sdk, _),
            client(path, "--compact", "--reviewed") as (reader, _),
        ):
            w, r = Calls(sdk), Calls(reader)

            async def send(event, prev=None, signal="lesson", target=None):
                if prev:
                    event.update(
                        signal=signal,
                        reference=dict(id=prev["id"], tip=prev["seq"], target=target),
                    )
                # Fixed grants from this host, never chosen by a contribution.
                _, _, approved = prepare(
                    event,
                    allowed={
                        ("synthetic", "Box fixture", "generation"),
                        ("synthetic", "View fixture", "reference"),
                    },
                )
                require(approved is not None)
                receipt = await w.call("learn_locally", **approved)
                actions.append(
                    [
                        event["assessment"]["stage"],
                        receipt["action"],
                        receipt["written"],
                    ]
                )
                return receipt

            a, b, c = (3, 5, 7), (8, 2, 4), (6, 9, 2)
            failed = await send(observe(a, stage="reference", shifted=True))
            require(failed["written"])
            fixed = await send(observe(a, stage="reference"), failed)
            require(fixed["seq"] == 2)
            ref = await r.call("get_attempt_evidence", id=failed["id"], seq=1)
            require(
                ref["attempt"]["data"]["assessment"]["criteria"]
                == dict(dimensions="passed", alignment="failed")
            )
            first = await send(observe(a))
            key = first["id"]

            async def lookup(version):
                return await r.call(
                    "lookup_experience",
                    query=key,
                    environment=dict(name="Box fixture", version=version),
                )

            old = await lookup("1.0")
            require(
                old.get("seq") == 1
                and old.get("approach") == "Supply width height depth"
            )
            check = await send(observe(b, checker=True), first, "retest", 1)
            require(check["seq"] == 2)
            copy = await send(observe(b, checker=True), check, "retest", 1)
            require(not copy["written"] and copy["action"] == "discard")
            unseen = await lookup("2.0")
            require(not unseen.get("approach"))
            # Explicit challenge of the fixed local mapping, regardless of withheld advice.
            broken = await send(
                observe(c, version="2.0", checker=True), check, "retest", 1
            )
            require(broken["action"] == "report_regression" and broken["seq"] == 3)
            require(not (await lookup("2.0")).get("approach"))
            update = await send(
                observe(c, version="2.0", swap=True), broken, "correction", 1
            )
            require(update["action"] == "suggest_correction" and update["seq"] == 4)
            new = await lookup("2.0")
            require(
                new.get("seq") == 4
                and new.get("approach") == "Supply width depth height"
            )
            confirmed = await send(
                observe(b, version="2.0", swap=True, checker=True), update, "retest", 4
            )
            require(confirmed["seq"] == 5)
            after = {}
            for version in ("1.0", "2.0", "3.0"):
                answer = await lookup(version)
                after[version] = answer.get("seq", "withheld")
            require(after == {"1.0": 1, "2.0": 4, "3.0": "withheld"})
        with closing(Store(path, readonly=True)) as db:
            rows = db.export().records
            require(len(rows) == 2 and sum(len(row.events) for row in rows) == 7)
            require(all(e.execution == "reported" for row in rows for e in row.events))
        return dict(
            synthetic=True,
            operators=1,
            model_usage=None,
            events=7,
            actions=actions,
            before=unseen["status"],
            after=after,
            writer=w.counts(None),
            reader=r.counts(None),
        )


if __name__ == "__main__":
    print(json.dumps(asyncio.run(replay()), indent=2))
