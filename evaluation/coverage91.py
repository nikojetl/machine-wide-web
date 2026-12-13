"""Compare three real CSV parsing strategies on generated inputs via local MCP."""

import argparse
import asyncio
import csv
import json
import platform
from contextlib import closing
from copy import deepcopy
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from aen.engine import Store
from aen.intake import prepare
from aen.stdio_client import client
from aen.tabular import csv_checklist, csv_conditions
from aen.workflow_session import Binding
from examples.intake import require

from .boundaries90 import event, output
from .session90 import FLAGS
from .traffic import Calls, catalog_size, tokenizer

CASES = ["plain-fields", "quoted-fields", "embedded-newline", "empty-value"]
METHODS = [
    "Split each line on commas",
    "Read split lines with the CSV reader",
    "Read a newline preserving CSV stream",
]
COVERAGE = ("--reviewed", "--lookup-only", "--coverage")


def sample(condition, value):
    if condition == "quoted-fields":
        return f'"{value},b",c', [[value + ",b", "c"]]
    if condition == "embedded-newline":
        return f'"{value}\nb",c', [[value + "\nb", "c"]]
    if condition == "empty-value":
        return f"{value},,c", [[value, "", "c"]]
    require(condition in (None, "plain-fields"))
    return f"{value},c", [[value, "c"]]


def parse(index, text):
    if index == 0:
        return [line.split(",") for line in text.splitlines()]
    if index == 1:
        return list(csv.reader(text.splitlines(), strict=True))
    require(index == 2)
    return list(csv.reader(StringIO(text, newline=""), strict=True))


def label(text):
    (shape,) = csv_checklist(text, "csv-comma", authorized=True)
    return shape


def trial(
    index,
    prior=None,
    condition=None,
    *,
    correction=False,
    target=1,
    rows=False,
):
    method = 2 if correction or target != 1 else index
    value = "fresh" if prior else "first"
    if condition:
        value = (
            "new confirmation"
            if target != 1
            else "correction"
            if correction
            else "probe"
        )
    text, wanted = sample(condition, value)
    ok = parse(method, text) == wanted
    name = f"CSV fixture {index}"
    env = dict(
        name=name,
        version="1.0",
        profile="csv-comma",
        dependencies=[dict(name="Python", version=platform.python_version())],
    )
    if condition:
        require(condition in csv_conditions(text, "csv-comma", authorized=True))
        env["condition"] = label(text) if rows else condition
    data = dict(
        signal="correction" if correction else "retest" if prior else "lesson",
        problem=dict(
            title="Read comma separated fields",
            description="Preserve all field contents and row boundaries",
            domain="data",
            keywords=["table", "format"],
            privacy="synthetic",
            environment=env,
            agent=dict(
                client="Fixture checker"
                if prior and not correction
                else "Fixture builder",
                model=None,
                effort=None,
            ),
        ),
        approach=METHODS[method],
        assessment=dict(
            stage="conversion", criteria=dict(consistency="passed" if ok else "failed")
        ),
        evidence=dict(
            method="Compare parsed cells",
            source="Generated table",
            observed="All cells matched" if ok else "Cell content differed",
        ),
    )
    if prior:
        data["reference"] = dict(id=prior["id"], tip=prior["seq"], target=target)
    _, _, approved = prepare(data, allowed={("synthetic", name, "conversion")})
    require(approved is not None)
    return approved


def question(index, receipt):
    return dict(
        id=receipt["id"],
        seq=1,
        privacy="synthetic",
        environment=trial(index)["problem"]["environment"],
        stage="conversion",
        criteria=["consistency"],
        required_conditions=CASES.copy(),
    )


async def compare(questions, ordinary, exact, group):
    counts = {
        key: dict(correct=0, incorrect=0, held_working=0, held_failing=0)
        for key in ("unscoped", "exact", "coverage")
    }
    rows = []
    for i, q in enumerate(questions):
        common = dict(query=q["id"], environment=q["environment"])
        broad = await ordinary.call("lookup_experience", **common)
        result = await group.call("inspect_coverage", **q)
        for case, condition, item in zip(
            CASES, q["required_conditions"], result["checks"], strict=True
        ):
            require(item["condition"] == condition)
            advice = await exact.call(
                "lookup_experience",
                query=q["id"],
                environment=dict(q["environment"], condition=condition),
            )
            text, cells = sample(case, "new fixture value")
            ok = parse(i, text) == cells
            votes = dict(
                unscoped=broad.get("seq") == 1,
                exact=advice.get("seq") == 1
                and advice.get("condition") == condition
                and advice.get("status") == "reported reproduction",
                coverage=item["state"] == "passed",
            )
            rows.append(
                [i, condition, ok, votes["unscoped"], votes["exact"], item["state"]]
            )
            for name, vote in votes.items():
                key = (
                    ("correct" if ok else "incorrect")
                    if vote
                    else ("held_working" if ok else "held_failing")
                )
                counts[name][key] += 1
    return dict(counts=counts, rows=rows)


async def controls(path, questions, latest, w, sdk):
    q = deepcopy(questions[2])
    q["environment"]["version"] = "2.0"
    mismatch = await sdk.call("inspect_coverage", **q)
    require(mismatch["state"] == "withheld")
    # The split-lines parser removed embedded newlines. Retest its corrected attempt.
    fix = await w.call(
        "learn_locally", **trial(1, latest[1], "embedded-newline", correction=True)
    )
    require(fix["action"] == "suggest_correction")
    narrow = dict(
        questions[1],
        seq=fix["seq"],
        required_conditions=["embedded-newline", "plain-fields"],
    )
    before = await sdk.call("inspect_coverage", **narrow)
    require(before["checks"][0]["state"] != "passed" and before["tip"] == fix["seq"])
    anchor = dict(id=fix["id"], seq=before["tip"])
    confirmed = await w.call(
        "learn_locally", **trial(1, anchor, "embedded-newline", target=fix["seq"])
    )
    require(confirmed["action"] == "add_validation")
    after = await sdk.call("inspect_coverage", **narrow)
    require([c["state"] for c in after["checks"]] == ["passed", "blocked"])
    # Pair the stream reader with a separate column conversion. Require direct
    # evidence of empty fields in both stages, then test the combined input locally.
    first = event(8)
    second = await w.call("learn_locally", **first)
    general = await w.call("learn_locally", **event(8, second))
    stream = deepcopy(questions[2])
    stream.pop("privacy")
    stream.update(
        takes="text",
        produces="table",
        required_conditions=["quoted-fields", "embedded-newline", "empty-value"],
    )
    columns = dict(
        id=second["id"],
        seq=1,
        environment=first["problem"]["environment"],
        stage="conversion",
        criteria=["completeness"],
        takes="table",
        produces="table",
        required_conditions=["empty-value"],
    )
    plan = dict(format="mww-workflow-1", privacy="synthetic", steps=[stream, columns])
    async with client(path, *FLAGS) as (reader, _):
        r = Calls(reader)
        missing = await r.call("inspect_workflow", **plan)
        require(
            missing.get("blocked_step") == 2
            and missing.get("blocked_condition") == "empty-value"
            and missing.get("reason") == "untested"
        )
        scoped = event(8, general, True)
        scoped["problem"]["environment"]["condition"] = "empty-value"
        checked = await w.call("learn_locally", **scoped)
        require(checked["action"] == "add_validation")
        original = deepcopy(plan)
        reviewed = await r.call("inspect_workflow", **original)
        require(reviewed["state"] == "review")
        pin = reviewed["fingerprint"]
        for step, expected in enumerate([METHODS[2], first["approach"]], 1):
            offset = 0
            while offset is not None:
                page = await r.call(
                    "get_workflow_evidence", expected=pin, step=step, offset=offset
                )
                require(
                    page["attempt"]["data"]["approach"] == expected
                    and all(c["data"]["result"] == "passed" for c in page["checks"])
                )
                offset = page["next_offset"]
        binding = Binding.reviewed(original, pin)
        text = '"one,\ntwo",,three'
        plan["steps"][0]["required_conditions"] = csv_conditions(
            text, "csv-comma", authorized=True
        )
        retest = await r.call("recheck_workflow", **binding.arguments(plan))
        require(retest["state"] == "retest")
        require(output(8, parse(2, text)) == [["three", "", "one,\ntwo"]])
        plan["steps"][0]["required_conditions"].append("duplicate-value")
        gap = await r.call("inspect_workflow", **plan)
        require(
            gap.get("blocked_condition") == "duplicate-value"
            and gap.get("reason") == "untested"
        )
    return dict(
        unknown_version=mismatch["state"],
        corrected_attempt=fix["seq"],
        corrected_checks=after["checks"],
        missing=missing,
        after_probe=retest["state"],
        joint_fixture_passed=True,
        added_requirement=gap,
    )


async def challenge_rows(questions, reader):
    """A new value can fail within the very same label. Re-test before reuse."""
    outcomes = []
    for i, q in enumerate(questions):
        text, wanted = sample("empty-value", "new\u2028line")
        try:
            label(text)
        except ValueError:
            state = "unsupported"
        else:
            raise ValueError("Unrepresented separator needs local review")
        works = parse(i, text) == wanted
        narrow = dict(
            q, required_conditions=[label(sample("empty-value", "simple")[0])]
        )
        unknown = await reader.call(
            "inspect_coverage",
            **dict(narrow, environment=dict(q["environment"], version="2.0")),
        )
        require(unknown["state"] == "withheld")
        outcomes.append(
            dict(
                method=i,
                host=state,
                works=works,
                unknown=unknown["state"],
            )
        )
    return outcomes


async def measure(enc=None, *, rows=False):
    with TemporaryDirectory() as root:
        path = Path(root) / "library"
        with closing(Store(path)):
            pass
        async with (
            client(path, "--intake", "--write") as (writer, _),
            client(path, "--reviewed", "--lookup-only", include_catalog=True) as (
                reader,
                t1,
                c1,
            ),
            client(path, *COVERAGE, include_catalog=True) as (group, t2, c2),
        ):
            w = Calls(writer)
            ordinary, exact, strict = Calls(reader), Calls(reader), Calls(group)
            latest = []
            for i in range(3):
                initial = await w.call("learn_locally", **trial(i))
                latest.append(await w.call("learn_locally", **trial(i, initial)))
            questions = [question(i, x) for i, x in enumerate(latest)]
            if rows:
                for q in questions:
                    q["required_conditions"] = [
                        label(sample(c, "new fixture value")[0]) for c in CASES
                    ]
            before = await compare(questions, ordinary, exact, strict)
            for i in range(3):
                for case in CASES:
                    latest[i] = await w.call(
                        "learn_locally", **trial(i, latest[i], case, rows=rows)
                    )
                    require(latest[i]["written"])
            after = await compare(questions, ordinary, exact, strict)
            calls = {}
            for name, arm, catalog in [
                ("unscoped", ordinary, c1),
                ("exact", exact, c1),
                ("coverage", strict, c2),
                ("writes", w, None),
            ]:
                counts = arm.counts(enc)
                if catalog:
                    counts["catalog"] = catalog_size(catalog, enc)
                calls[name] = counts
            if rows:
                probes = Calls(group)
                results = dict(
                    separator=await challenge_rows(questions, probes),
                    extra_reads=probes.counts(enc),
                )
            else:
                results = await controls(path, questions, latest, w, Calls(group))
            return dict(
                synthetic=True,
                operators=1,
                python=platform.python_version(),
                model_usage=None,
                encoding=enc.name if enc else None,
                methods=METHODS,
                columns=[
                    "method",
                    "condition",
                    "works",
                    "unscoped_selected",
                    "exact_selected",
                    "coverage_state",
                ],
                before=before,
                after=after,
                calls=calls,
                startup_ms=[round(t1, 3), round(t2, 3)],
                controls=results,
            )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--tokens", action="store_true")
    cli.add_argument(
        "--rows",
        action="store_true",
        help="Use exact row labels and run the separator challenge",
    )
    args = cli.parse_args()
    print(
        json.dumps(
            asyncio.run(measure(tokenizer() if args.tokens else None, rows=args.rows)),
            indent=2,
        )
    )
