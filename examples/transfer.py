"""A passing check can miss an axis swap. Challenge it with unequal dimensions."""

import argparse
import asyncio
import json
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from aen.engine import Store
from aen.intake import prepare
from aen.stdio_client import client
from aen.workflow_session import Binding
from evaluation.session90 import FLAGS
from evaluation.traffic import Calls, catalog_size, tokenizer
from evaluation.workflow89 import costs

from .intake import observe, require
from .workflow import recipe, verify


async def replay(enc=None):
    states = {}
    with TemporaryDirectory() as folder:
        path = Path(folder) / "library"
        with closing(Store(path)):
            pass
        async with (
            client(path, "--intake", "--write", include_catalog=True) as (
                writer,
                wt,
                wc,
            ),
            client(path, *FLAGS, include_catalog=True) as (reader, rt, rc),
        ):
            w, r = Calls(writer), Calls(reader)

            async def submit(
                size,
                prior=None,
                stage="generation",
                version="1.0",
                fixed=False,
                correction=False,
                target=1,
            ):
                event = observe(
                    size,
                    stage=stage,
                    version=version,
                    swap=fixed,
                    checker=bool(prior) and not correction,
                )
                if prior:
                    event.update(
                        signal="correction" if correction else "retest",
                        reference=dict(id=prior["id"], tip=prior["seq"], target=target),
                    )
                _, _, payload = prepare(
                    event,
                    allowed={
                        ("synthetic", "Box fixture", "generation"),
                        ("synthetic", "View fixture", "reference"),
                    },
                )
                require(payload is not None)
                receipt = await w.call("learn_locally", **payload)
                require(receipt["written"])
                return receipt

            async def inspect(label, plan, expected="withheld"):
                answer = await r.call("inspect_workflow", **plan)
                require(answer["state"] == expected and answer["trust"] == "untrusted")
                states[label] = answer["state"]
                return answer.get("fingerprint")

            async def review(label, plan, fixed=False):
                pin = await inspect(label, plan, "review")
                actions = [
                    "Share the height",
                    "Supply width depth height"
                    if fixed
                    else "Supply width height depth",
                ]
                for i, step in enumerate(plan["steps"], 1):
                    page = await r.call("get_workflow_evidence", expected=pin, step=i)
                    require(
                        page.get("next_offset") is None and page["id"] == step["id"]
                    )
                    attempt = page["attempt"]
                    data = attempt["data"]
                    require(
                        attempt["seq"] == step["seq"]
                        and data["approach"] == actions[i - 1]
                    )
                    origin = step.get("retested_from", step["environment"])
                    require(data["environment"]["version"] == origin["version"])
                    results = [
                        entry["data"]["result"]
                        for entry in page["checks"]
                        if entry["data"]["environment"]["version"]
                        == step["environment"]["version"]
                    ]
                    require(results == ["passed"])
                return Binding.reviewed(plan, pin)

            a, b = (3, 4, 5), (7, 2, 6)
            one = await submit(a, stage="reference")
            await submit(b, one, stage="reference")
            two = await submit(a)
            prior = await submit(b, two)
            default = recipe(one, two)
            step = default["steps"][1]
            origin = step["environment"]
            step["environment"] = dict(origin, version="2.0")
            plan = deepcopy(default)
            plan["steps"][1]["retested_from"] = origin
            await inspect("only_original_checks", plan)
            # Equal depth and height hide the version change.
            positive = await submit((3, 5, 5), prior, version="2.0")
            require(positive["action"] == "add_validation")
            await inspect("strict_after_pass", default)
            unknown = deepcopy(plan)
            unknown["steps"][1]["environment"]["version"] = "3.0"
            await inspect("untested_version", unknown)
            binding = await review("direct_retest", plan)
            args = binding.arguments(plan)
            before = await r.call("recheck_workflow", **args)
            require(before["state"] == "retest")
            states["before_challenge"] = before["state"]

            challenge = (7, 3, 9)
            negative = await submit(challenge, positive, version="2.0")
            require(negative["action"] == "report_regression")
            after = await r.call("recheck_workflow", **args)
            require(after["state"] == "withheld" and after["blocked_step"] == 2)
            states["after_challenge"] = after["state"]
            await inspect("conflicting_checks", plan)
            fix = await submit(
                challenge, negative, version="2.0", fixed=True, correction=True
            )
            require(fix["action"] == "suggest_correction")
            corrected = deepcopy(default)
            corrected["steps"][1]["seq"] = fix["seq"]
            await inspect("correction_alone", corrected)
            await submit((5, 7, 2), fix, version="2.0", fixed=True, target=fix["seq"])
            current = await review("correction_checked", corrected, True)
            final = await r.call("recheck_workflow", **current.arguments(corrected))
            require(final["state"] == "retest")
            verify((11, 8, 3), "2.0", True)
            states["fresh_local_check"] = "passed"
            catalogs = [catalog_size(c, enc) for c in (wc, rc)]
            return dict(
                synthetic=True,
                operators=1,
                model_usage=None,
                states=states,
                startup_ms=round(wt + rt, 3),
                catalogs=catalogs,
                writer=w.counts(enc),
                reader=r.counts(enc),
                combined=costs(enc, [w, r], catalogs),
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tokens", action="store_true")
    print(
        json.dumps(
            asyncio.run(replay(tokenizer() if parser.parse_args().tokens else None)),
            indent=2,
        )
    )
