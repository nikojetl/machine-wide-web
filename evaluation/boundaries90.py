"""Development control. Hold one plan open as failures reach each position."""

import asyncio
import json
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from aen.engine import Store
from aen.intake import prepare
from aen.stdio_client import client
from aen.workflow_session import Binding
from examples.intake import require

from .session90 import FLAGS
from .traffic import Calls


def output(index, rows):
    # The first eight fictional converters drop empty cells.
    return [
        list(reversed(row)) if index >= 8 else [x for x in reversed(row) if x]
        for row in rows
    ]


def event(index, previous=None, challenge=False):
    rows = [["a", "b", "c"]] if not previous else [["e", "f"], ["g", "h"]]
    if challenge:
        rows = [["a", "", "c"]]
    ok = output(index, rows) == [row[::-1] for row in rows]
    name = f"Table fixture {index}"
    data = dict(
        signal="retest" if previous else "lesson",
        problem=dict(
            title="Reverse table columns",
            description="Preserve empty cells when reversing column order",
            privacy="synthetic",
            domain="testing",
            keywords=["table", "columns"],
            environment=dict(
                name=name,
                version="1.0",
                dependencies=[dict(name="Row fixture", version="1.0")],
            ),
            agent=dict(
                client="Synthetic checker" if previous else "Synthetic builder",
                model=None,
                effort=None,
            ),
        ),
        approach="Reverse columns with fixture defaults",
        assessment=dict(
            stage="conversion", criteria=dict(completeness="passed" if ok else "failed")
        ),
        evidence=dict(
            method="Compare each row",
            source="Generated table",
            observed="All cells present" if ok else "Lost an empty cell",
        ),
    )
    if previous:
        data["reference"] = dict(id=previous["id"], tip=previous["seq"], target=1)
    _, _, approved = prepare(data, allowed={("synthetic", name, "conversion")})
    require(approved is not None)
    return approved


async def measure():
    with TemporaryDirectory() as root:
        path = Path(root) / "library"
        with closing(Store(path)):
            pass
        steps = []
        tested = []
        async with client(path, "--intake", "--write") as (builder, _):
            seed = Calls(builder)
            for i in range(16):
                initial = event(i)
                saved = await seed.call("learn_locally", **initial)
                check = await seed.call("learn_locally", **event(i, saved))
                require(check["action"] == "add_validation")
                tested.append(check)
                steps.append(
                    dict(
                        id=saved["id"],
                        seq=1,
                        environment=initial["problem"]["environment"],
                        stage="conversion",
                        criteria=["completeness"],
                        takes="table",
                        produces="table",
                        strategies=["validate-schema"],
                    )
                )
        blocked = []
        plan = dict(format="mww-workflow-1", privacy="synthetic", steps=steps[:8])
        async with (
            client(path, *FLAGS) as (reader, _),
            client(path, "--intake", "--write") as (writer, _),
        ):
            r, w = Calls(reader), Calls(writer)
            for i in range(9):
                opened = await r.call("inspect_workflow", **plan)
                require(opened["state"] == "review")
                pin = opened["fingerprint"]
                for j, step in enumerate(plan["steps"], 1):
                    evidence = await r.call(
                        "get_workflow_evidence", step=j, expected=pin
                    )
                    require(
                        evidence["id"] == step["id"]
                        and evidence["next_offset"] is None
                        and evidence["checks"][0]["data"]["result"] == "passed"
                    )
                binding = Binding.reviewed(plan, pin)
                repeat = await r.call("recheck_workflow", **binding.arguments(plan))
                require(repeat["state"] == "retest")
                if i == 8:
                    break
                failed = await w.call("learn_locally", **event(i, tested[i], True))
                require(failed["action"] == "report_regression")
                result = await r.call("recheck_workflow", **binding.arguments(plan))
                require(
                    result
                    == dict(
                        trust="untrusted",
                        state="withheld",
                        reason="recheck",
                        blocked_step=i + 1,
                    )
                )
                blocked.append(result["blocked_step"])
                plan["steps"][i] = steps[i + 8]
            original = [["a", "", "c"], ["", "d", ""]]
            current = original
            for i in range(8, 16):
                current = output(i, current)
            require(current == original)
            return dict(
                synthetic=True,
                operators=1,
                model_usage=None,
                distinct_fixtures=16,
                withheld_steps=blocked,
                final_empty_cells_preserved=True,
                seed_calls=len(seed.lines),
                regression_calls=len(w.lines),
                reader_calls=len(r.lines),
            )


if __name__ == "__main__":
    print(json.dumps(asyncio.run(measure()), indent=2))
