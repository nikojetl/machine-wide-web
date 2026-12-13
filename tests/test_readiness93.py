"""Compatibility and privacy regressions with synthetic inputs only."""

import json
from contextlib import closing
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import get_args
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch

from aen import coverage, intake
from aen.engine import Store, compatible_failure
from aen.screen import preflight
from aen.spec import REQUIRE_SETTINGS, Agent, Condition, Environment, Evidence, joint
from aen.stdio_client import client
from aen.tabular import csv_checklist, csv_conditions
from evaluation import readiness93
from evaluation.coverage91 import measure
from evaluation.privacy5 import measure as privacy
from examples.joint import ENV, JOINT, observation, query


class Boundaries(TestCase):
    def test_joint_partitions(self):
        labels = [v for v in get_args(Condition.__value__) if joint(v)]
        self.assertEqual(len(labels), 16)

        def env(c):
            return Environment(**ENV, condition=c)

        for a, b in product(labels, repeat=2):
            self.assertEqual(compatible_failure(env(a), env(b)), a == b)
        for broad in (None, "plain-fields", "empty-value", "duplicate-value"):
            self.assertTrue(compatible_failure(env(broad), env(JOINT)))
            self.assertTrue(compatible_failure(env(JOINT), env(broad)))
        self.assertTrue(compatible_failure(env("quoted-fields"), env("csv-multiline")))

    def test_disjoint_and_conflicting_results(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "library"
            with (
                closing(Store(path, reviewed=True)) as writer,
                closing(Store(path, readonly=True, reviewed=True)) as reader,
            ):
                prior = None

                def send(row, expected, **options):
                    nonlocal prior
                    x = observation(row, expected, prior, **options)
                    prior = intake.learn(
                        writer,
                        intake.Candidate.model_validate(x, context=REQUIRE_SETTINGS),
                    )
                    self.assertTrue(prior["written"])

                def read(*conditions):
                    target = coverage.Query.model_validate(
                        query(prior["id"], conditions=conditions)
                    )
                    with reader.snapshot():
                        return coverage.inspect(reader, target)

                one = "csv-plain-empty"
                send("a,b", ["a", "b"], general=True)
                send("a,,b", ["a", "", "b"])
                send("a,,,b", ["a", "", "", "b"])
                self.assertEqual(read(one)["state"], "review")
                self.assertEqual(read(one, JOINT)["state"], "withheld")
                self.assertEqual(
                    [c["state"] for c in read(one, JOINT)["checks"]],
                    ["passed", "blocked"],
                )
                self.assertEqual(
                    read("csv-plain-repeat")["checks"][0]["state"], "untested"
                )
                # A changed expectation is intentionally incompatible within the same scope.
                send("b,,a", ["b", "a"])
                self.assertEqual(read(one)["state"], "withheld")
                raw = observation("x,,y", ["x", "", "y"], prior)
                raw["problem"]["agent"]["input_tokens"] = 51
                candidate = intake.Candidate.model_validate(
                    raw, context=REQUIRE_SETTINGS
                )
                before = reader.get(prior["id"])
                receipt = intake.preview(reader, candidate)
                self.assertEqual(
                    receipt, dict(action="discard", reason="duplicate", written=False)
                )
                self.assertEqual(intake.learn(writer, candidate), receipt)
                self.assertEqual(before, reader.get(prior["id"]))
                raw["evidence"]["method"] = "Compare output cell by cell"
                self.assertTrue(
                    intake.learn(
                        writer,
                        intake.Candidate.model_validate(raw, context=REQUIRE_SETTINGS),
                    )["written"]
                )
                self.assertEqual(read(one)["state"], "withheld")

    def test_no_fallback_on_non_csv_line_breaks(self):
        for mark in "\v\f\x1c\x1d\x1e\x85\u2028\u2029":
            for helper in (csv_checklist, csv_conditions):
                for row in ("a" + mark + "b,,c", '"a' + mark + 'b",c'):
                    with self.assertRaises(ValueError):
                        helper(row, "csv-comma", authorized=True)
        self.assertEqual(
            csv_checklist('"a\nb",c', "csv-comma", authorized=True), ["csv-multiline"]
        )

    def test_check_failure_outputs_only_the_fixed_stage(self):
        with patch.object(
            readiness93, "invoke", side_effect=ValueError("fictional private details")
        ):
            result = readiness93.report()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["checks"], dict(installation="failed"))
        self.assertNotIn("fictional", json.dumps(result))
        with patch.object(
            readiness93, "invoke", return_value=dict(events=7, after={"3.0": 2})
        ):
            with self.assertRaises(ValueError):
                readiness93.version_change()

    def test_privacy(self):
        totals = privacy()
        self.assertEqual((totals["unsafe"], totals["controls"]), (106, 64))
        self.assertEqual((totals["missed"], totals["false_rejections"]), (0, 0))
        with self.assertRaises(ValueError):
            Agent(client="Worker", model="sess", model_version="ionco", effort="okie")
        with self.assertRaises(ValueError):
            Evidence(method="reset", observed="code sample", source="Synthetic")
        with self.assertRaises(ValueError):
            Agent(client="Session reuse limit with secret")
        raw = observation("a,b", ["a", "b"], general=True)
        raw["problem"].update(title="Seed", description="phrase example")
        self.assertEqual(intake.prepare(raw), ("reject", "rejected", None))
        with self.assertRaises(ValueError):
            preflight(json.dumps(dict(name="learn_locally", arguments=raw)).encode())


class Scripts(IsolatedAsyncioTestCase):
    async def test_writer_rejects_without_echo_or_write(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "db"
            with closing(Store(path)):
                pass
            raw = observation("a,b", ["a", "b"], general=True)
            raw["problem"]["agent"]["directed_by"] = dict(
                client="Fictional", model="seed", effort="phrase sentinel"
            )
            async with client(path, "--intake", "--write") as (w, _):
                result = await w.call_tool("learn_locally", raw)
                self.assertTrue(result.isError)
                self.assertNotIn("sentinel", result.model_dump_json())
            with closing(Store(path, readonly=True)) as db:
                self.assertEqual(db.search(), [])

    async def test_rows(self):
        data = await measure(rows=True)
        for phase in ("before", "after"):
            counts = data[phase]["counts"]
            self.assertEqual(counts["exact"], counts["coverage"])
            self.assertEqual(counts["coverage"]["incorrect"], 0)
        self.assertEqual(data["after"]["counts"]["coverage"]["held_working"], 1)
        controls = data["controls"]["separator"]
        self.assertEqual([x["works"] for x in controls], [False, False, True])
        self.assertTrue(
            all(
                x["host"] == "unsupported" and x["unknown"] == "withheld"
                for x in controls
            )
        )
