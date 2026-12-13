"""Combinations are observations on one logical row. Never synthesize a pass."""

from contextlib import closing
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import get_args
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch

from aen import coverage, intake, workflow
from aen.engine import Store
from aen.spec import REQUIRE_SETTINGS, Condition, Environment, Record, joint
from aen.tabular import csv_checklist
from aen.workflow_session import Binding
from evaluation.workflow89 import seed
from examples.joint import ENV, JOINT, measure, observation, query


def labels(text):
    return csv_checklist(text, "csv-comma", authorized=True)


class Shapes(TestCase):
    def test_grid(self):
        observed = set()
        for shape, missing, duplicate in product(
            ["a", '"a"', '"a\nb"'], range(3), (True, False)
        ):
            values = [shape, "b"] + [""] * missing + (["b"] if duplicate else [])
            for profile, delimiter in [
                ("csv-comma", ","),
                ("csv-tab", "\t"),
                ("csv-semicolon", ";"),
            ]:
                (label,) = csv_checklist(
                    delimiter.join(values), profile, authorized=True
                )
                observed.add(label)
                Environment(name="Test", version="1", profile=profile, condition=label)
        self.assertEqual(
            observed,
            {c for c in get_args(Condition.__value__) if joint(c)}
            | {"plain-fields", "quoted-fields"},
        )
        self.assertEqual(len(observed), 18)

    def test_same_row_only(self):
        self.assertEqual(
            labels("a,,b\r\nx,y,x\r\n"), ["csv-plain-empty", "csv-plain-repeat"]
        )
        self.assertEqual(labels("a,,a"), ["csv-plain-empty-repeat"])
        self.assertEqual(labels("a,,b,"), [JOINT])
        self.assertEqual(labels("a,,a,"), ["csv-plain-blanks-repeat"])
        self.assertEqual(
            labels('"x""z",b,\n"a\r\nb",b,c'), ["csv-multiline", "csv-quoted-empty"]
        )
        with self.assertRaises(ValueError):
            labels('a,b,c\na,,b\na,b,a\n,,c\n"a",b,c')

    def test_requires_dialect_and_version(self):
        for extra in [
            dict(profile=None),
            dict(version=None),
            dict(profile="json-results"),
        ]:
            with self.assertRaises(ValueError):
                Environment.model_validate(dict(ENV, condition=JOINT, **extra))
        with self.assertRaises(PermissionError):
            csv_checklist("x,y", "csv-comma")
        with self.assertRaises(ValueError):
            coverage.Query.model_validate(
                dict(
                    query("exp_0000000000000001"),
                    environment=dict(name="Test", version="1"),
                )
            )


class Joint(IsolatedAsyncioTestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "library"
        self.db = self.enterContext(closing(Store(self.path, reviewed=True)))
        self.reader = self.enterContext(
            closing(Store(self.path, readonly=True, reviewed=True))
        )
        self.prior = None
        self.send("a,b", ["a", "b"], general=True)
        self.key = self.prior["id"]
        self.env = Environment(**ENV, condition=JOINT)

    def send(self, text, expected, **opts):
        data = observation(text, expected, self.prior, **opts)
        x = intake.Candidate.model_validate(data, context=REQUIRE_SETTINGS)
        self.prior = intake.learn(self.db, x)
        self.assertTrue(self.prior["written"])

    def test_promote_and_roundtrip(self):
        self.assertEqual(self.db.get(self.key).schema_version, "1.4")
        self.send("a,a", ["a"])
        self.send("q,r", ["q", "r"], general=True)
        row = self.db.get(self.key)
        self.assertEqual(row.schema_version, "1.5")
        with self.assertRaises(ValueError):
            Record.model_validate(dict(row.model_dump(), schema_version="1.4"))
        with closing(Store()) as restored:
            restored.restore(self.db.export().model_dump_json(exclude_none=True))
            self.assertEqual(restored.get(self.key), row)
        self.prior = None
        data = observation("a,,,b", ["a", "", "", "b"], fixed=True)
        data["problem"]["title"] = "Other table"
        other = intake.learn(
            self.db, intake.Candidate.model_validate(data, context=REQUIRE_SETTINGS)
        )
        self.assertTrue(other["written"])
        self.assertEqual(self.db.get(other["id"]).schema_version, "1.5")

    def test_no_fallback_and_no_transitive_pass(self):
        self.send("q,r", ["q", "r"], general=True)
        self.send("a,,a", ["a", ""])
        for db in (self.db, self.reader):
            self.assertIsNone(db.brief(self.key, self.env)["solution"])
        with self.reader.snapshot():
            answer = coverage.inspect(
                self.reader, coverage.Query.model_validate(query(self.key))
            )
        self.assertEqual(answer["checks"][0]["state"], "untested")

    def test_conflict_is_conservative(self):
        self.send('"a",b', ["a", "b"])
        self.send("a,,,b", ["a", "", "", "b"])
        self.assertIsNotNone(
            self.reader.brief(self.key, Environment(**ENV, condition="quoted-fields"))[
                "solution"
            ]
        )
        self.assertIsNone(self.reader.brief(self.key, self.env)["solution"])

    def test_review_workflow_and_expiry(self):
        # The same host plan is rebound only after a concrete matching check.
        original = observation("a,b", ["a", "b"], general=True)
        original["problem"]["title"] = "Preserve blank positions"
        original["approach"] = "Deduplicate nonempty cells only"
        original["problem"]["environment"]["name"] = "Alternate fixture"
        builder = intake.learn(
            self.db, intake.Candidate.model_validate(original, context=REQUIRE_SETTINGS)
        )
        target = query(builder["id"])
        target.pop("privacy")
        target.update(
            environment=original["problem"]["environment"],
            takes="table",
            produces="dimensions",
        )
        next_stage = seed(self.db, "reference")
        plan = dict(
            format="mww-workflow-1",
            privacy="synthetic",
            steps=[
                target,
                dict(
                    id=next_stage["id"],
                    seq=1,
                    environment=dict(name="View fixture", version="1.0"),
                    stage="reference",
                    criteria=["dimensions", "alignment"],
                    takes="dimensions",
                    produces="views",
                ),
            ],
        )

        def read():
            with self.reader.snapshot():
                return workflow.inspect(
                    self.reader, workflow.Recipe.model_validate(plan)
                )

        self.assertEqual(read()["blocked_condition"], JOINT)
        check = observation("a,,,b", ["a", "", "", "b"], builder, fixed=True)
        check["problem"]["title"] = original["problem"]["title"]
        check["problem"]["environment"]["name"] = "Alternate fixture"
        self.assertTrue(
            intake.learn(
                self.db,
                intake.Candidate.model_validate(check, context=REQUIRE_SETTINGS),
            )["written"]
        )
        bound = Binding.reviewed(plan, read()["fingerprint"])
        self.reader.max_check_age_days = 1
        with patch("aen.engine.now", return_value="2099-01-01T00:00:00Z"):
            self.assertEqual(read()["state"], "withheld")
        target["required_conditions"] = ["csv-quoted-blanks"]
        with self.assertRaises(ValueError):
            bound.arguments(plan)
        self.assertEqual(read()["state"], "withheld")

    async def test_protocol(self):
        report = await measure()
        self.assertTrue(report["fresh_row_passed"])
        self.assertEqual(report["states"]["repeated_blanks"]["checks"], ["untested"])
        self.assertEqual(report["states"]["extra_feature"]["state"], "withheld")
        self.assertEqual(report["passing_check"], 7)
