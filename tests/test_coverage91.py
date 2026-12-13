"""Exact, scoped coverage with no implicit approval of combinations."""

import json
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch

from aen import coverage, intake, workflow
from aen.engine import Store
from aen.protocol import build
from aen.spec import REQUIRE_SETTINGS, Link
from aen.stdio_client import client
from aen.tabular import csv_conditions
from aen.workflow_session import Binding, Repeat, Session
from evaluation.coverage91 import COVERAGE, measure, question, trial


class Tables(TestCase):
    def test_authorized_only(self):
        for opt in (False, 1, "true", None):
            with self.assertRaises(PermissionError):
                csv_conditions("fixture,cell", "csv-comma", authorized=opt)
        with self.assertRaises(PermissionError):
            csv_conditions(None, "csv-comma")

    def test_approved_labels_only(self):
        for text, profile, expected in [
            ("a,b\nc,d", "csv-comma", ["plain-fields"]),
            ('"a""x";b', "csv-semicolon", ["quoted-fields"]),
            (
                "one\tone\t",
                "csv-tab",
                ["plain-fields", "empty-value", "duplicate-value"],
            ),
            (
                '"a,\r\nb",,x,x',
                "csv-comma",
                ["quoted-fields", "embedded-newline", "empty-value", "duplicate-value"],
            ),
            ('"a""b","a""b"', "csv-comma", ["quoted-fields", "duplicate-value"]),
        ]:
            self.assertEqual(csv_conditions(text, profile, authorized=True), expected)

    def test_invalid_or_oversize_no_fallback(self):
        for bad in [
            b"not text",
            None,
            "",
            "x",
            "x,y\nq",
            '"x,y',
            'a,b"c',
            '"a"x,b',
            "a,\x00",
            "a,b\n\n",
            "a,b\n" * 257,
            "v," * 64 + "v",
            "a" * 1025 + ",b",
            "x" * 32769,
        ]:
            with self.assertRaises(ValueError):
                csv_conditions(bad, "csv-comma", authorized=True)
        with self.assertRaises(ValueError) as caught:
            csv_conditions("private sample", "unspecified", authorized=True)
        self.assertNotIn("private", str(caught.exception))


class Coverage(IsolatedAsyncioTestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "library"
        self.db = self.enterContext(closing(Store(self.path, reviewed=True)))
        self.reader = self.enterContext(
            closing(Store(self.path, readonly=True, reviewed=True))
        )
        self.a = self.learn(trial(2))
        self.b = self.learn(trial(2, self.a))
        self.q = question(2, self.b)

    def learn(self, x):
        return intake.learn(
            self.db, intake.Candidate.model_validate(x, context=REQUIRE_SETTINGS)
        )

    def read(self, **updates):
        query = coverage.Query.model_validate(dict(self.q, **updates))
        with self.reader.snapshot():
            result = coverage.inspect(self.reader, query)
        coverage.Report.model_validate(result)
        return result

    def test_strict_schema(self):
        self.assertEqual(
            coverage.Query.model_json_schema(),
            json.loads(Path("docs/coverage.schema.json").read_text()),
        )
        for key in self.q:
            bad = deepcopy(self.q)
            del bad[key]
            with self.assertRaises(ValueError):
                coverage.Query.model_validate(bad)
        for value in [
            [],
            ["unknown"],
            None,
            ["plain-fields"] * 2,
            self.q["required_conditions"] + ["duplicate-value"],
        ]:
            with self.assertRaises(ValueError):
                self.read(required_conditions=value)
        for changes in [
            dict(condition="empty-value"),
            dict(version=None),
            dict(dependencies=[dict(name="Library")]),
        ]:
            with self.assertRaises(ValueError):
                self.read(environment=dict(self.q["environment"], **changes))
        with self.assertRaises(ValueError):
            self.read(criteria=["consistency", "consistency"])

    def test_general_pass_is_never_direct_coverage(self):
        before = self.read()
        self.assertEqual(before["state"], "withheld")
        self.assertEqual([c["state"] for c in before["checks"]], ["untested"] * 4)
        self.assertEqual(before["tip"], 2)
        receipt = self.learn(trial(2, self.b, "empty-value"))
        self.assertEqual(receipt["action"], "add_validation")
        checks = self.read()["checks"]
        self.assertEqual(
            checks[-1], dict(condition="empty-value", state="passed", check=3)
        )
        self.assertEqual([c["state"] for c in checks[:3]], ["untested"] * 3)
        self.assertEqual(
            self.learn(trial(2, self.b, "quoted-fields"))["reason"], "refresh"
        )
        self.assertEqual(
            self.learn(trial(2, receipt, "empty-value"))["reason"], "duplicate"
        )
        with closing(Store()) as copy:
            copy.restore(self.db.export().model_dump_json(exclude_none=True))
            self.assertEqual(copy.get(self.a["id"]), self.db.get(self.a["id"]))

    def test_reject_changed_task_and_broadening(self):
        scoped = self.learn(trial(0, condition="plain-fields"))
        for condition in (None, "empty-value"):
            self.assertEqual(
                self.learn(trial(0, scoped, condition))["reason"], "different-task"
            )
        data = trial(2, self.b, "plain-fields")
        data["problem"]["environment"]["profile"] = "csv-tab"
        self.assertEqual(self.learn(data)["reason"], "different-task")
        data = trial(2, self.b, "plain-fields")
        data["assessment"]["criteria"] = {"geometry": "passed"}
        self.assertEqual(self.learn(data)["reason"], "different-task")

    def test_changing_context_never_counts(self):
        self.learn(trial(2, self.b, "plain-fields"))
        for edits in [
            dict(os="Test"),
            dict(profile="csv-tab"),
            dict(version="2.0"),
            dict(dependencies=[]),
            dict(dependencies=[dict(name="Python", version="3.0")]),
        ]:
            result = self.read(environment=dict(self.q["environment"], **edits))
            self.assertEqual(result["checks"][0]["reason"], "scope")
            self.assertNotIn("tip", result)
        for edits in [
            dict(id="exp_0000000000000000"),
            dict(privacy="public-technical"),
            dict(seq=99),
            dict(seq=2),
            dict(criteria=["output"]),
            dict(stage="reference"),
        ]:
            result = self.read(**edits)
            self.assertNotIn("tip", result)
            self.assertEqual(result["state"], "withheld")

    def test_compatible_subset_check_does_not_count(self):
        sample = trial(2, self.b, "plain-fields")
        sample["problem"]["environment"]["os"] = "Synthetic OS"
        self.assertTrue(self.learn(sample)["written"])
        self.assertEqual(self.read()["checks"][0]["reason"], "scope")

    def test_expiry_conflict_and_replacement(self):
        self.learn(trial(2, self.b, "plain-fields"))
        self.reader.max_check_age_days = 1
        with patch("aen.engine.now", return_value="2099-01-01T00:00:00Z"):
            self.assertEqual(self.read()["checks"][0]["state"], "blocked")
        self.assertEqual(self.read()["checks"][0]["state"], "passed")
        key = self.a["id"]
        passed = self.db.get(key).events[-1].data
        other = self.learn(trial(0))
        self.db.append(
            other["id"], Link(agent=passed.agent, relation="supersedes", other=key)
        )
        self.assertEqual(self.read()["checks"][0]["state"], "blocked")

    def test_same_timestamp_identifies_selected_check(self):
        with patch.object(
            self.db, "_timestamp", return_value="2099-01-01T00:00:00.000000Z"
        ):
            receipt = self.learn(trial(2, self.b, "plain-fields"))
            self.learn(trial(2, receipt, "quoted-fields"))
        self.assertEqual([item["check"] for item in self.read()["checks"][:2]], [3, 4])

    def test_isolated_profile(self):
        for flags in [
            dict(),
            dict(lookup_only=True, workflow=True),
            dict(lookup_only=True, clarify=True),
            dict(lookup_only=True, writable=True),
            dict(lookup_only=True, snapshot=True),
        ]:
            with self.assertRaises(ValueError):
                build(self.reader, coverage=True, **flags)
        with self.assertRaises(ValueError):
            coverage.inspect(self.reader, coverage.Query.model_validate(self.q))
        with self.db.snapshot(), self.assertRaises(ValueError):
            coverage.inspect(self.db, coverage.Query.model_validate(self.q))

    async def test_session_rechecks_conditions(self):
        snapshots = []
        for index, prev in [(2, self.b), (1, self.learn(trial(1)))]:
            self.learn(trial(index, prev, "plain-fields"))
            q = question(index, prev)
            q.pop("privacy")
            snapshots.append(
                dict(
                    q,
                    takes="table",
                    produces="table",
                    required_conditions=["plain-fields"],
                )
            )
        raw = dict(format="mww-workflow-1", privacy="synthetic", steps=snapshots)
        session = Session()
        self.addCleanup(session.clear)
        with self.reader.snapshot():
            pin = session.dispatch(self.reader, workflow.Recipe.model_validate(raw))[
                "fingerprint"
            ]
        binding = Binding.reviewed(raw, pin)
        args = binding.arguments(raw)
        raw["steps"][1]["required_conditions"].append("empty-value")
        with self.assertRaises(ValueError):
            binding.arguments(raw)
        passed = self.db.get(self.a["id"]).events[-1].data
        self.db.append(
            self.a["id"],
            passed.model_copy(update=dict(result="failed", assessment=None)),
        )
        with self.reader.snapshot():
            reply = session.dispatch(self.reader, Repeat(**args))
            self.assertEqual(reply["blocked_condition"], "plain-fields")
            self.assertEqual(reply["state"], "withheld")
            self.assertEqual(
                session.dispatch(self.reader, Repeat(**args))["reason"], "unavailable"
            )

    async def test_real_stdio_no_raw_input_or_fields(self):
        before = self.path.read_bytes()
        async with client(self.path, *COVERAGE, include_catalog=True) as (
            sdk,
            _,
            catalog,
        ):
            self.assertEqual([t.name for t in catalog.tools], ["inspect_coverage"])
            for name, raw in [
                ("inspect_coverage", dict(self.q, rows="Never echo")),
                ("learn_locally", {}),
            ]:
                error = await sdk.call_tool(name, raw)
                self.assertTrue(error.isError)
                self.assertNotIn("Never echo", error.content[0].text)
            good = await sdk.call_tool("inspect_coverage", self.q)
            self.assertEqual(good.structuredContent, self.read())
            for restricted in (
                "approach",
                "agent",
                "environment",
                "fingerprint",
                "observed",
                self.a["id"],
            ):
                self.assertNotIn(restricted, good.content[0].text)
        self.assertEqual(before, self.path.read_bytes())

    async def test_csv_controls(self):
        data = await measure()
        self.assertEqual(data["before"]["counts"]["unscoped"]["incorrect"], 3)
        for stage in ("before", "after"):
            values = data[stage]["counts"]
            self.assertEqual(values["exact"], values["coverage"])
            self.assertEqual(values["coverage"]["incorrect"], 0)
        self.assertEqual(data["after"]["counts"]["coverage"]["held_working"], 3)
        self.assertEqual(data["calls"]["coverage"]["calls"], 6)
        self.assertEqual(data["controls"]["added_requirement"]["reason"], "untested")
