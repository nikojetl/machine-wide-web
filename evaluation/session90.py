"""Stable pair, three real stdio paths, followed by a deliberate evidence change."""

import argparse
import asyncio
import json
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from aen.engine import Store
from aen.stdio_client import client
from aen.workflow_session import Binding
from examples.intake import require
from examples.workflow import recipe, verify

from .traffic import Calls, catalog_size, tokenizer
from .workflow89 import costs, seed

FLAGS = ("--reviewed", "--lookup-only", "--workflow-session")


async def measure(enc=None):
    with TemporaryDirectory() as folder:
        path = Path(folder) / "library"
        with closing(Store(path, reviewed=True)) as db:
            live = recipe(seed(db, "reference"), seed(db, "generation"))
        before = path.read_bytes()
        original = deepcopy(live)
        async with (
            client(path, "--reviewed", "--compact", include_catalog=True) as (
                plain,
                t1,
                c1,
            ),
            client(
                path, "--reviewed", "--lookup-only", "--workflow", include_catalog=True
            ) as (full, t2, c2),
            client(path, *FLAGS, include_catalog=True) as (reader, t3, c3),
        ):
            ordinary, workflow, session = Calls(plain), Calls(full), Calls(reader)
            shared = Calls(plain)
            one, two, three = (catalog_size(c, enc) for c in (c1, c2, c3))

            async def lookup():
                for step in live["steps"]:
                    row = await ordinary.call(
                        "lookup_experience",
                        query=step["id"],
                        environment=step["environment"],
                    )
                    require(
                        row["seq"] == step["seq"]
                        and row["status"] == "reported reproduction"
                        and not row.get("warnings")
                    )

            await lookup()
            prior = await workflow.call("inspect_workflow", **original)
            opening = await session.call("inspect_workflow", **original)
            require(prior == opening and opening["state"] == "review")
            pin = opening["fingerprint"]
            for i, (step, method) in enumerate(
                zip(
                    original["steps"],
                    ("Share the height", "Supply width height depth"),
                    strict=True,
                ),
                1,
            ):
                evidence = await shared.call(
                    "get_attempt_evidence", id=step["id"], seq=step["seq"]
                )
                scoped = await session.call(
                    "get_workflow_evidence", expected=pin, step=i
                )
                require(
                    evidence == scoped
                    and scoped["attempt"]["data"]["approach"] == method
                    and len(scoped["checks"]) == 1
                    and scoped["checks"][0]["data"]["result"] == "passed"
                    and scoped["next_offset"] is None
                )

            binding = Binding.reviewed(original, pin)

            async def full_check():
                result = await workflow.call("inspect_workflow", **live, expected=pin)
                require(result == dict(trust="untrusted", state="retest"))

            async def repeat():
                result = await session.call(
                    "recheck_workflow", **binding.arguments(live)
                )
                require(result == dict(trust="untrusted", state="retest"))

            def counts(i):
                return dict(
                    reuses=i,
                    compact=costs(enc, [ordinary, shared], [one]),
                    workflow=costs(enc, [workflow, shared], [one, two]),
                    session=costs(enc, [session], [three]),
                )

            rows = [counts(0)]
            ops = (lookup, full_check, repeat)
            for i in range(1, 17):
                start = i % 3
                for operation in ops[start:] + ops[:start]:
                    await operation()
                    verify((i + 11, 7, 9), "1.0", False)
                if i in (1, 2, 4, 8, 16):
                    rows.append(counts(i))

            require(before == path.read_bytes())
            # Negative controls after all cost measurements, outside the timed arms.
            altered = deepcopy(live)
            altered["steps"][1]["environment"]["version"] = "2.0"
            try:
                binding.arguments(altered)
            except ValueError:
                pass
            else:
                raise ValueError("Host accepted a changed declaration")
            with closing(Store(path, reviewed=True)) as db:
                key = live["steps"][1]["id"]
                check = db.get(key).events[-1].data
                changed = check.environment.model_copy(update=dict(version="2.0"))
                db.append(
                    key,
                    check.model_copy(
                        update=dict(
                            environment=changed,
                            result="failed",
                            assessment=None,
                            evidence=check.evidence.model_copy(
                                update=dict(observed="Axes differed")
                            ),
                        )
                    ),
                )
            invalid = await session.call("recheck_workflow", **binding.arguments(live))
            control = await workflow.call("inspect_workflow", **live, expected=pin)
            require(
                invalid
                == control
                == dict(trust="untrusted", state="withheld", reason="changed")
            )
            retry = await session.call("recheck_workflow", expected=pin)
            require(retry["reason"] == "unavailable")
            return dict(
                synthetic=True,
                operators=1,
                model_usage=None,
                histories=2,
                stable_before_controls=True,
                encoding=enc.name if enc else None,
                catalogs=dict(compact=one, workflow_extra=two, session=three),
                startup_ms=dict(
                    compact=round(t1, 3),
                    workflow_extra=round(t2, 3),
                    session=round(t3, 3),
                ),
                cumulative=rows,
                controls=dict(
                    host_change="blocked",
                    changed_history=invalid["state"],
                    retry=retry["reason"],
                ),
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
