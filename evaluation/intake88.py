"""Fictional single-operator decisions, using a fresh local MCP reader."""

import argparse
import asyncio
import json
from collections import Counter
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from aen.engine import Store
from aen.intake import Candidate, Decision, prepare
from aen.spec import REQUIRE_SETTINGS, Attempt, Check, Problem
from aen.stdio_client import client

from .traffic import catalog_size, tokenizer

HOLD = "hold_for_evidence"
OMIT = {HOLD, "discard", "reject"}


def proposal():
    return dict(
        signal="lesson",
        problem=dict(
            title="Match camera views across reference sheets",
            description="Keep generated views consistent before conversion",
            keywords=["views", "alignment"],
            domain="testing",
            privacy="synthetic",
            agent=dict(
                client="Drawing client",
                model="Pine 3",
                effort="high",
                directed_by=dict(
                    client="Planner",
                    model="Maple 2",
                    effort="high",
                    identity="operator-reported",
                ),
            ),
            environment=dict(name="Drawing fixture", version="1.0"),
        ),
        approach="Use one origin and a shared scale",
        evidence=dict(
            method="Check generated coordinates",
            source="Synthetic sheet",
            observed="Two outlines agree",
        ),
        assessment=dict(
            stage="reference", criteria=dict(alignment="passed", dimensions="passed")
        ),
    )


def setup(db):
    x = proposal()
    p = Problem.model_validate(x["problem"])

    def create(title, check=None):
        key = db.create(p.model_copy(update=dict(title=title)))
        common = dict(
            agent=p.agent,
            environment=p.environment,
            evidence=x["evidence"],
            assessment=x["assessment"],
        )
        db.append(key, Attempt(**common, approach=x["approach"], result="succeeded"))
        if check:
            if check == "failed":
                common.update(
                    assessment=dict(
                        stage="reference",
                        criteria=dict(alignment="failed", dimensions="passed"),
                    ),
                    evidence=dict(x["evidence"], observed="Offset detected"),
                )
            db.append(key, Check(**common, result=check, target=1))
        return key

    first = create(p.title)
    second = create("Compare generated elevations", "passed")
    third = create("Inspect common origin", "failed")
    return first, second, third


def cases(keys):
    first, second, third = keys
    rows = []

    def add(name, expected, base, **changes):
        row = deepcopy(dict(base, **changes))
        rows.append((name, expected, row))
        return row

    x = proposal()

    def negative(y, verdict="failed"):
        y["assessment"]["criteria"]["alignment"] = verdict
        y["evidence"]["observed"] = "Offsets differ"
        return y

    fresh = dict(
        x,
        problem=dict(
            x["problem"], environment=dict(name="Layout fixture", version="1.0")
        ),
    )
    for name in ("fresh", "mixed", "partial"):
        y = add(name, "create_experience", fresh)
        if name != "fresh":
            negative(y, "partial" if name == "partial" else "failed")
    for signal in ("routine", "transient", "typo"):
        add(signal, "discard", fresh, signal=signal)
    for mark in ("untested", "inconclusive"):
        add(mark, HOLD, fresh)["assessment"]["criteria"]["dimensions"] = mark
    del add("unversioned", HOLD, fresh)["problem"]["environment"]["version"]
    add("dependency", HOLD, fresh)["problem"]["environment"]["dependencies"] = [
        dict(name="Adapter")
    ]
    add("exact", HOLD, x)
    add("reordered", HOLD, x)["problem"]["title"] = (
        "Reference sheets match across camera views"
    )
    add("paraphrase", HOLD, x)["problem"]["title"] = (
        "Keep orthographic drawings consistent"
    )
    root = dict(x, reference=dict(id=first, tip=1))
    check = dict(root, signal="retest", reference=dict(id=first, tip=1, target=1))
    add("copied-method", "discard", root)["problem"]["agent"]["client"] = "Other client"
    y = add(
        "copied-check", "discard", check, reference=dict(id=second, tip=2, target=1)
    )
    y["problem"]["title"] = "Compare generated elevations"
    y["problem"]["agent"]["model"] = "Cedar"
    add("alternative", "add_attempt", root, approach="Use a fixed bounding rectangle")
    negative(add("unnamed-target", HOLD, root))
    add("retest", "add_validation", check)
    negative(add("conflict", "report_regression", check))
    negative(add("different-version", "report_regression", check))["problem"][
        "environment"
    ]["version"] = "2.0"
    fix = dict(
        check, signal="correction", approach="Center every view on the original origin"
    )
    add(
        "replacement",
        "suggest_correction",
        fix,
        reference=dict(id=third, tip=2, target=1),
    )["problem"]["title"] = "Inspect common origin"
    add("stale", HOLD, check)["reference"]["tip"] = 0
    add("swapped", HOLD, check)["problem"]["title"] = "Inspect common origin"
    add("wrong-target", HOLD, check)["reference"]["target"] = 2
    del add("reduced", HOLD, check)["assessment"]["criteria"]["dimensions"]
    add("stage", HOLD, check)["assessment"]["stage"] = "generation"
    add("unjustified", HOLD, fix)
    add("sensitive", "reject", fresh)["problem"]["agent"]["model"] = "session cookie"
    add("unexpected", "reject", fresh)["trace"] = "Fictional"
    del add("effort", "reject", fresh)["problem"]["agent"]["effort"]
    del add("director", "reject", fresh)["problem"]["agent"]["directed_by"]["model"]
    return rows


def grade(rows):
    stats = Counter(useful_kept=0, useful_lost=0, unwanted_kept=0, unwanted_omitted=0)
    for expected, actual in rows:
        if expected in OMIT:
            stats["unwanted_omitted" if actual in OMIT else "unwanted_kept"] += 1
        else:
            stats["useful_lost" if actual in OMIT else "useful_kept"] += 1
    return stats


async def compare(path, rows, enc, first):
    allowed = {
        ("synthetic", software, stage)
        for software in ("Drawing fixture", "Layout fixture")
        for stage in ("reference", "generation")
    }
    before = path.read_bytes()
    filtering_ms = 0
    baseline = []
    outcomes = []
    details = []
    times = []
    requests = []
    replies = []
    async with client(path, "--intake", include_catalog=True) as (
        sdk,
        start,
        listing,
    ):
        tool = "assess_contribution"
        if [t.name for t in listing.tools] != [tool]:
            raise ValueError("Wrong profile")
        for label, expect, args in rows:
            try:
                Candidate.model_validate(args, context=REQUIRE_SETTINGS)
                control = "keep"
            except ValueError:
                control = "reject"
            baseline.append((expect, control))
            if first:
                start_filter = perf_counter()
                local, reason, args = prepare(args, allowed=allowed)
                filtering_ms += (perf_counter() - start_filter) * 1000
                if local:
                    outcomes.append((expect, local))
                    details.append(
                        dict(case=label, expected=expect, actual=local, reason=reason)
                    )
                    continue
            t = perf_counter()
            response = await sdk.call_tool(tool, args)
            times.append(1000 * (perf_counter() - t))
            requests.append(
                json.dumps(dict(name=tool, arguments=args), separators=(",", ":"))
            )
            replies.append(response.content[0].text)
            if response.isError:
                actual = "reject"
                reason = "rejected"
            else:
                item = Decision.model_validate(response.structuredContent)
                if item.written or item.id or item.seq:
                    raise ValueError("Unexpected write or disclosure")
                actual = item.action
                reason = item.reason
            outcomes.append((expect, actual))
            details.append(
                dict(case=label, expected=expect, actual=actual, reason=reason)
            )
    if path.read_bytes() != before:
        raise ValueError("Library changed")

    def count(items):
        return dict(
            bytes=sum(len(t.encode()) for t in items),
            tokens=sum(len(enc.encode_ordinary(t)) for t in items) if enc else None,
        )

    return dict(
        synthetic=True,
        operators=1,
        model_usage=None,
        encoding=enc.name if enc else None,
        unchanged=True,
        filtering_ms=round(filtering_ms, 3),
        calls=len(requests),
        screen_only=grade(baseline),
        policy=grade(outcomes),
        exact_actions=sum(a == b for a, b in outcomes),
        counts=Counter(b for _, b in outcomes),
        catalog=catalog_size(listing, enc),
        requests=count(requests),
        replies=count(replies),
        startup_ms=round(start, 3),
        first_ms=round(times[0], 3),
        warm_median_ms=round(median(times[1:]), 3),
        cases=details,
    )


async def run(enc=None):
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "observations"
        with closing(Store(path)) as db:
            rows = cases(setup(db))
        base = await compare(path, rows, enc, False)
        filtered = await compare(path, rows, enc, True)
        if base["cases"] != filtered["cases"]:
            raise ValueError("Client and server decisions differ")
        base["host_first"] = {
            k: v
            for k, v in filtered.items()
            if k
            in (
                "calls",
                "unchanged",
                "catalog",
                "requests",
                "replies",
                "filtering_ms",
                "startup_ms",
                "first_ms",
                "warm_median_ms",
            )
        }
        base["same_decisions"] = True
        return base


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--tokens", action="store_true")
    args = cli.parse_args()
    print(json.dumps(asyncio.run(run(tokenizer() if args.tokens else None)), indent=2))
