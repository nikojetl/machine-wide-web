"""Host recipe boundaries and synthetic regression checks."""

import json
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from aen import intake
from aen.engine import Store
from aen.protocol import build
from aen.spec import REQUIRE_SETTINGS, Check
from aen.stdio_client import client
from aen.workflow import Recipe, Report, inspect
from evaluation.pairs89 import PAIRS, item, run
from examples.intake import observe
from examples.workflow import recipe, replay


class Workflow(IsolatedAsyncioTestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "library"
        self.db = self.enterContext(closing(Store(self.path, reviewed=True)))
        self.reader = self.enterContext(
            closing(Store(self.path, readonly=True, reviewed=True))
        )
        self.plan = recipe(self.seed("reference"), self.seed("generation"))

    def seed(self, stage):
        def learn(x):
            return intake.learn(
                self.db, intake.Candidate.model_validate(x, context=REQUIRE_SETTINGS)
            )

        a = learn(observe((3, 7, 1), stage=stage))
        b = observe((8, 6, 4), stage=stage, checker=True)
        b.update(signal="retest", reference=dict(id=a["id"], tip=1, target=1))
        self.assertTrue(learn(b)["written"])
        return a

    def read(self, raw=None):
        with self.reader.snapshot():
            reply = inspect(self.reader, Recipe.model_validate(raw or self.plan))
            Report.model_validate(reply)
            return reply

    def test_schema(self):
        self.assertEqual(
            Recipe.model_json_schema(),
            json.loads(Path("docs/workflow.schema.json").read_text()),
        )
        for fields in [
            dict(id=self.plan["steps"][1]["id"]),
            dict(produces="text"),
            dict(strategies=["private"]),
            dict(strategies=["shared-scale"] * 2),
            dict(criteria=["dimensions"] * 2),
            dict(instructions="hidden"),
            dict(
                environment=dict(
                    name="View fixture",
                    version="1",
                    dependencies=[dict(name="Fixture")],
                )
            ),
        ]:
            raw = deepcopy(self.plan)
            raw["steps"][0].update(fields)
            with self.assertRaises(ValueError):
                Recipe.model_validate(raw)
        for raw in [
            dict(self.plan, steps=[]),
            dict(self.plan, expected="x" * 64),
            dict(self.plan, privacy="private"),
        ]:
            with self.assertRaises(ValueError):
                Recipe.model_validate(raw)

    def test_scope_and_goal(self):
        for changes, reason in [
            (dict(seq=2), "unavailable"),
            (dict(seq=3), "unavailable"),
            (dict(id="exp_" + "0" * 16), "unavailable"),
            (dict(stage="execution"), "objective"),
            (dict(criteria=["geometry"]), "objective"),
            (
                dict(
                    environment=dict(
                        name="Box fixture", version="1.0", condition="quoted-fields"
                    )
                ),
                "scope",
            ),
            (
                dict(environment=dict(name="Box fixture", version="1.0", os="Example")),
                "scope",
            ),
            (
                dict(
                    environment=dict(
                        name="Box fixture",
                        version="1.0",
                        dependencies=[dict(name="Example", version="3")],
                    )
                ),
                "scope",
            ),
        ]:
            raw = deepcopy(self.plan)
            raw["steps"][1].update(changes)
            self.assertEqual(
                self.read(raw),
                dict(
                    trust="untrusted", state="withheld", reason=reason, blocked_step=2
                ),
            )
        self.assertEqual(
            self.read(dict(self.plan, privacy="public-technical"))["reason"],
            "unavailable",
        )

    def test_pin_binds_host_declarations_and_history(self):
        before = self.path.read_bytes()
        self.plan["expected"] = self.read()["fingerprint"]
        self.assertEqual(self.read(), dict(state="retest", trust="untrusted"))
        for changes in [dict(takes="image"), dict(strategies=["match-landmarks"])]:
            raw = deepcopy(self.plan)
            raw["steps"][0].update(changes)
            self.assertEqual(
                self.read(raw),
                dict(state="withheld", trust="untrusted", reason="changed"),
            )
        self.assertEqual(self.path.read_bytes(), before)
        key = self.plan["steps"][0]["id"]
        passed = self.db.get(key).events[-1].data
        failed = Check.model_validate(
            dict(passed.model_dump(), result="outdated", assessment=None)
        )
        self.db.append(key, failed)
        self.assertEqual(self.read()["state"], "withheld")
        self.assertNotIn("fingerprint", self.read())

    def test_age_policy(self):
        self.reader.max_check_age_days = 1
        with patch("aen.engine.now", return_value="2099-01-01T00:00:00Z"):
            self.assertEqual(self.read()["reason"], "recheck")

    def test_only_in_isolated_snapshot(self):
        with self.assertRaises(ValueError):
            inspect(self.reader, Recipe.model_validate(self.plan))
        with self.db.snapshot(), self.assertRaises(ValueError):
            inspect(self.db, Recipe.model_validate(self.plan))
        for flags in [
            dict(snapshot=True),
            dict(clarify=True),
            dict(writable=True),
            dict(discover="lexical"),
            dict(intake=True),
        ]:
            with self.assertRaises(ValueError):
                build(self.reader, workflow=True, lookup_only=True, **flags)
        with self.assertRaises(ValueError):
            build(self.reader, workflow=True)

    async def test_stdio_invalid_shape_and_recovery(self):
        async with client(self.path, "--reviewed", "--lookup-only", "--workflow") as (
            sdk,
            _,
        ):
            for name, args in [
                ("inspect_workflow", dict(self.plan, trace="Do not echo")),
                ("learn_locally", {}),
            ]:
                error = await sdk.call_tool(name, args)
                self.assertTrue(error.isError)
                self.assertNotIn("Do not echo", error.content[0].text)
            good = await sdk.call_tool("inspect_workflow", self.plan)
            self.assertFalse(good.isError)
            self.assertEqual(good.structuredContent, self.read())
            self.assertEqual(
                set(good.structuredContent), {"trust", "state", "fingerprint"}
            )

    async def test_correction(self):
        result = await replay()
        self.assertEqual(result["local_handoffs_checked"], 2)
        self.assertEqual(result["states"]["invalidated"]["reason"], "changed")
        self.assertEqual(result["states"]["unknown_version"]["state"], "withheld")

    def test_duplicate_comparison(self):
        result = run()
        self.assertEqual(result["proposals"], 32)
        self.assertTrue(result["live_context_matches"])
        for trial in result["orders"]:
            self.assertEqual(trial["title"]["false_holds"], 8)
            self.assertEqual(trial["context"]["false_holds"], 0)
            self.assertEqual(
                trial["context"]["errors"], [[i, "loose"] for i in range(8)]
            )

    def test_reverse_requires_tags_and_never_bypasses_shared_error(self):
        title, desc, *_ = PAIRS[0]
        a = item(0, title, desc, True)
        b = item(0, PAIRS[0][5], desc, False)
        self.assertTrue(intake.literal_reverse(a.problem, b.problem))
        untagged = b.problem.model_copy(update=dict(keywords=["format"]))
        self.assertFalse(intake.literal_reverse(a.problem, untagged))

        def shared(x):
            return x.model_copy(
                update=dict(
                    problem=x.problem.model_copy(
                        update=dict(error="Fixture unavailable")
                    )
                )
            )

        self.assertTrue(intake.learn(self.db, shared(a))["written"])
        self.assertEqual(
            intake.preview(self.reader, shared(b))["reason"], "possible-match"
        )
