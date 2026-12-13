"""An origin is a binding constraint. Only the destination check counts."""

from contextlib import closing
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch

from aen import coverage, intake
from aen.engine import Store
from aen.spec import REQUIRE_SETTINGS, Link
from aen.stdio_client import client
from aen.workflow_session import Binding
from evaluation.coverage91 import COVERAGE, question, trial
from evaluation.traffic import Calls
from examples.transfer import replay
from examples.workflow import recipe


class Scope(TestCase):
    def setUp(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "library"
        self.db = self.enterContext(closing(Store(path, reviewed=True)))
        self.reader = self.enterContext(
            closing(Store(path, readonly=True, reviewed=True))
        )
        x = trial(2)
        env = x["problem"]["environment"]
        env.update(os="First", dependencies=[dict(name="Parser", version="1")])
        self.a = self.write(x)
        self.to = dict(
            env,
            os="Second",
            version="2.0",
            dependencies=[dict(name="Parser", version="2")],
        )
        self.q = dict(
            question(2, self.a),
            retested_from=env,
            environment=self.to,
            required_conditions=["plain-fields"],
        )

    def write(self, event):
        result = intake.learn(
            self.db, intake.Candidate.model_validate(event, context=REQUIRE_SETTINGS)
        )
        self.assertTrue(result["written"])
        return result

    def check(self, prior, condition="plain-fields", **updates):
        x = trial(2, prior, condition)
        env = dict(self.to, **updates)
        if condition:
            env["condition"] = condition
        x["problem"]["environment"] = env
        return self.write(x)

    def read(self, **changes):
        q = coverage.Query.model_validate(dict(self.q, **changes))
        with self.reader.snapshot():
            return coverage.inspect(self.reader, q)

    def test_explicit_origin_and_direct_destination(self):
        self.assertEqual(self.read()["state"], "withheld")
        b = self.check(self.a, None)
        self.assertEqual(self.read()["state"], "withheld")
        self.check(b)
        self.assertEqual(
            self.read()["checks"],
            [dict(condition="plain-fields", state="passed", check=3)],
        )
        for edits in [
            dict(retested_from=None),
            dict(retested_from=dict(self.q["retested_from"], version="1.1")),
            dict(retested_from=dict(self.q["retested_from"], os=None)),
            dict(environment=dict(self.to, os="Third")),
            dict(environment=dict(self.to, version="3.0")),
            dict(environment=dict(self.to, name="Another")),
            dict(environment=dict(self.to, profile="csv-tab")),
            dict(
                environment=dict(
                    self.to, dependencies=[dict(name="Parser", version="3")]
                )
            ),
            dict(stage="reference"),
            dict(criteria=["alignment"]),
            dict(seq=2),
            dict(required_conditions=["plain-fields", "quoted-fields"]),
            dict(privacy="public-technical"),
        ]:
            with self.subTest(edits=edits):
                self.assertEqual(self.read(**edits)["state"], "withheld")

    def test_missing_context_even_with_a_pass(self):
        b = self.check(self.a, os=None)
        self.check(b, dependencies=[])
        for edits in [dict(os=None), dict(dependencies=[])]:
            self.assertEqual(
                self.read(environment=dict(self.to, **edits))["checks"][0]["reason"],
                "scope",
            )
        for bad in [
            True,
            {},
            dict(self.to, dependencies=[dict(name="Parser")]),
            dict(self.to, trace="fixture"),
        ]:
            with self.assertRaises(ValueError):
                self.read(retested_from=bad)

    def test_expiration_and_supersession(self):
        self.check(self.a)
        self.reader.max_check_age_days = 1
        with patch("aen.engine.now", return_value="2099-01-01T00:00:00Z"):
            self.assertEqual(self.read()["state"], "withheld")
        self.assertEqual(self.read()["state"], "review")
        new = self.write(trial(0))
        self.db.append(
            new["id"],
            Link(
                agent=self.db.get(new["id"]).problem.agent,
                relation="supersedes",
                other=self.a["id"],
            ),
        )
        self.assertEqual(self.read()["state"], "withheld")

    def test_origin_part_of_binding(self):
        plan = recipe(self.a, dict(id="exp_0000000000000000", seq=1))
        version = plan["steps"][1]
        version["retested_from"] = dict(version["environment"], version="0.9")
        pin = Binding.reviewed(plan, "a" * 64)
        changed = deepcopy(plan)
        changed["steps"][1].pop("retested_from")
        with self.assertRaises(ValueError):
            pin.arguments(changed)

    def test_narrow_origin_preserved(self):
        first = self.write(trial(1, condition="plain-fields"))
        after = trial(1, first, "plain-fields")
        after["problem"]["environment"]["version"] = "2.0"
        self.write(after)
        q = question(1, first)
        origin = dict(q["environment"], condition="plain-fields")
        q.update(
            retested_from=origin,
            environment=dict(q["environment"], version="2.0"),
            required_conditions=["plain-fields"],
        )
        self.assertEqual(self.read(**q)["state"], "review")
        q["required_conditions"] = ["empty-value"]
        self.assertEqual(self.read(**q)["checks"][0]["reason"], "scope")


class Protocol(IsolatedAsyncioTestCase):
    async def test_joint_requires_exact_test(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "library"
        with closing(Store(path)):
            pass
        async with (
            client(path, "--intake", "--write") as (sdk, _),
            client(path, *COVERAGE) as (reader, _),
        ):
            w, r = Calls(sdk), Calls(reader)
            first = await w.call("learn_locally", **trial(2))
            base = question(2, first)
            origin = base["environment"]
            destination = dict(origin, version="2.0")
            test = trial(2, first, "embedded-newline", rows=True)
            joint = test["problem"]["environment"]["condition"]
            base.update(environment=destination, required_conditions=[joint])
            prior = first
            for rows in (False, True):
                x = trial(2, prior, "embedded-newline", rows=rows)
                x["problem"]["environment"]["version"] = "2.0"
                prior = await w.call("learn_locally", **x)
                self.assertTrue(prior["written"])
                ans = await r.call("inspect_coverage", **base, retested_from=origin)
                self.assertEqual(ans["state"], "review" if rows else "withheld")
                strict = await r.call("inspect_coverage", **base)
                self.assertEqual(strict["state"], "withheld")
            self.assertEqual(ans["checks"][0]["check"], 3)

    async def test_regression_revokes_live_session(self):
        report = await replay()
        self.assertEqual(report["states"]["after_challenge"], "withheld")
        self.assertEqual(report["states"]["fresh_local_check"], "passed")
        self.assertIsNone(report["combined"]["total_tokens"])
