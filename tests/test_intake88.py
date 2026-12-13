"""Local intake boundaries, atomicity, strict settings and workflow evidence."""

import asyncio
import json
import subprocess
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from jsonschema import Draft202012Validator

from aen import intake
from aen.engine import Store
from aen.protocol import build
from aen.screen import preflight
from aen.spec import REQUIRE_SETTINGS, Attempt, Check, Link, Problem, Record
from aen.stdio_client import client
from evaluation.intake88 import cases, proposal, run, setup
from examples.intake import replay


def parse(raw):
    return intake.Candidate.model_validate(raw, context=REQUIRE_SETTINGS)


class Intake(IsolatedAsyncioTestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "library"
        self.db = self.enterContext(closing(Store(self.path, reviewed=True)))
        self.reader = self.enterContext(
            closing(Store(self.path, readonly=True, reviewed=True))
        )

    def learn(self, x):
        return intake.learn(self.db, parse(x))

    def test_preview_changes_nothing(self):
        rows = cases(setup(self.db))
        before = self.path.read_bytes()
        for label, expected, args in rows:
            with self.subTest(label=label):
                if expected == "reject":
                    with self.assertRaises(ValueError):
                        parse(args)
                    continue
                actual = intake.preview(self.reader, parse(args))
                self.assertFalse(actual["written"])
                self.assertNotIn("id", actual)
                self.assertEqual(actual["action"], expected)
        self.assertEqual(before, self.path.read_bytes())

    def test_client_omits_disallowed_and_unknown_content(self):
        raw = proposal()
        grant = {("synthetic", "Drawing fixture", "reference")}
        self.assertEqual(intake.prepare(raw), ("discard", "disabled", None))
        self.assertEqual(intake.prepare(raw, allowed=grant)[2], raw)
        self.assertEqual(
            intake.prepare(dict(raw, signal="typo"), allowed=grant),
            ("discard", "routine", None),
        )
        self.assertEqual(
            intake.prepare(dict(raw, trace="session cookie"), allowed=grant),
            ("reject", "rejected", None),
        )
        raw["problem"]["privacy"] = "public-technical"
        self.assertIsNone(intake.prepare(raw, allowed=grant)[2])

    def test_strict_preflight(self):
        def screen(x):
            return preflight(
                json.dumps(dict(name="learn_locally", arguments=x)).encode()
            )

        x = proposal()
        self.assertFalse(screen(x)["written"])
        for k in ("model", "effort"):
            for role in (x["problem"]["agent"], x["problem"]["agent"]["directed_by"]):
                value = role.pop(k)
                with self.assertRaises(ValueError):
                    screen(x)
                role[k] = value
        for bad in (
            {"output": "poor"},
            {"private-field": "passed"},
            {},
            {"dimensions": "unrated"},
        ):
            with self.assertRaises(ValueError):
                screen(dict(x, assessment=dict(stage="generation", criteria=bad)))

    def test_assessment_survives_and_cannot_be_weakened(self):
        x = proposal()
        x["assessment"]["criteria"]["dimensions"] = "partial"
        x["assessment"]["suspected_cause"] = "variation"
        x["problem"]["agent"]["input_tokens"] = 17
        key = self.learn(x)["id"]
        row = self.db.get(key)
        self.assertEqual(row.schema_version, "1.4")
        self.assertIsNone(row.problem.agent.input_tokens)
        self.assertEqual(row.events[0].data.agent.input_tokens, 17)
        self.assertEqual(row.events[0].data.result, "failed")
        self.assertIsNone(self.db.brief(key)["solution"])
        raw = row.model_dump()
        with self.assertRaises(ValueError):
            Record.model_validate(dict(raw, schema_version="1.3"))
        raw["events"][0]["data"]["result"] = "succeeded"
        with self.assertRaises(ValueError):
            Record.model_validate(raw)
        with closing(Store()) as other:
            other.restore(self.db.export().model_dump_json(exclude_none=True))
            self.assertEqual(other.get(key), row)

    def test_generic_writer_cannot_certify_reduced_checks(self):
        key = self.learn(proposal())["id"]
        data = (
            self.db.get(key)
            .events[0]
            .data.model_dump(
                exclude={"kind", "approach", "result", "explanation", "correction_for"}
            )
        )
        for a in (None, dict(stage="reference", criteria=dict(alignment="passed"))):
            partial = dict(data, assessment=a)
            with self.assertRaises(ValueError):
                self.db.append(key, Check(**partial, target=1, result="passed"))
            with self.assertRaises(ValueError):
                self.db.append(
                    key,
                    Attempt(
                        **partial,
                        result="succeeded",
                        correction_for=1,
                        approach="Alternate",
                    ),
                )
        self.assertEqual(len(self.db.get(key).events), 1)

    def test_atomicity_and_limits(self):
        x = proposal()
        with patch("aen.engine.scopes.replace", side_effect=ValueError):
            with self.assertRaises(ValueError):
                self.learn(x)
        self.assertEqual(self.db.export().records, [])
        self.assertEqual(
            self.db.db.execute("SELECT count(*) FROM idx").fetchone()[0], 0
        )
        key = self.learn(x)["id"]
        with patch.object(intake, "MAX_PEERS", 0):
            self.assertEqual(self.learn(x)["reason"], "scope-limit")
        x["problem"]["privacy"] = "public-technical"
        x["reference"] = dict(id=key, tip=1)
        self.assertEqual(self.learn(x)["reason"], "refresh")
        self.assertEqual(len(self.db.get(key).events), 1)

    def test_stale_preview_and_superseded(self):
        key = self.learn(proposal())["id"]
        x = dict(proposal(), reference=dict(id=key, tip=1, target=1), signal="retest")
        self.assertEqual(
            intake.preview(self.reader, parse(x))["action"], "add_validation"
        )
        self.assertTrue(self.learn(x)["written"])
        self.assertEqual(self.learn(x)["reason"], "refresh")
        replacement = self.db.create(Problem(**dict(x["problem"], title="Replacement")))
        self.db.append(
            replacement,
            Link(
                agent=self.db.get(key).problem.agent, other=key, relation="supersedes"
            ),
        )
        x["reference"]["tip"] = 2
        self.assertEqual(self.learn(x)["reason"], "refresh")

    def test_pass_after_failure_does_not_erase_conflict(self):
        key = self.learn(proposal())["id"]
        x = dict(proposal(), reference=dict(id=key, tip=1, target=1), signal="retest")
        x["assessment"]["criteria"]["alignment"] = "failed"
        self.assertEqual(self.learn(x)["action"], "report_regression")
        x["reference"]["tip"] = 2
        x["assessment"]["criteria"]["alignment"] = "passed"
        self.assertTrue(self.learn(x)["written"])
        self.assertIsNone(self.db.brief(key)["solution"])
        x.update(signal="correction", approach="New method")
        x["reference"]["tip"] = 3
        self.assertEqual(self.learn(x)["reason"], "no-regression")

    def test_repeated_failed_check_is_one_observation(self):
        key = self.learn(proposal())["id"]
        x = dict(proposal(), reference=dict(id=key, tip=1, target=1), signal="retest")
        x["assessment"]["criteria"]["dimensions"] = "partial"
        self.assertTrue(self.learn(x)["written"])
        x["reference"]["tip"] = 2
        x["problem"]["agent"]["client"] = "Copy"
        x["assessment"]["suspected_cause"] = "tool-limit"
        self.assertEqual(self.learn(x)["reason"], "duplicate")
        self.assertEqual(len(self.db.get(key).events), 2)

    def test_launch_guards(self):
        for store, writable in ((self.db, False), (self.reader, True)):
            with self.assertRaises(ValueError):
                build(store, writable=writable, require_settings=True, intake=True)
        for flags in (
            dict(compact=True),
            dict(lookup_only=True),
            dict(objectives=True),
        ):
            with self.assertRaises(ValueError):
                build(self.reader, require_settings=True, intake=True, **flags)
        absent = self.path.with_name("absent")
        for flags in (["--write"], ["--write", "--linked"], ["--compact"]):
            r = subprocess.run(
                ["./run", "mcp", "--intake", "--db", str(absent), *flags],
                capture_output=True,
                input=b"",
                timeout=10,
            )
            self.assertNotEqual(r.returncode, 0)
            self.assertFalse(absent.exists())

    async def test_stdio_profiles_and_budget(self):
        for write in (False, True):
            flags = ["--write"] if write else []
            name = "learn_locally" if write else "assess_contribution"
            async with client(self.path, "--intake", *flags, include_catalog=True) as (
                sdk,
                _,
                catalog,
            ):
                self.assertEqual([t.name for t in catalog.tools], [name])
                tool = catalog.tools[0]
                self.assertEqual(tool.annotations.readOnlyHint, not write)
                Draft202012Validator(tool.inputSchema).validate(proposal())
                x = proposal()
                bad = deepcopy(x)
                bad["evidence"]["observed"] = "session cookie"
                failed = await sdk.call_tool(name, bad)
                self.assertTrue(failed.isError)
                self.assertNotIn("cookie", str(failed))
                self.assertTrue(
                    (
                        await sdk.call_tool(
                            "contribute_experience", dict(problem=x["problem"])
                        )
                    ).isError
                )
                for _ in range(intake.MAX_CALLS - 2):
                    result = await sdk.call_tool(name, dict(x, signal="routine"))
                    self.assertFalse(result.isError)
                    self.assertFalse(result.structuredContent["written"])
                self.assertTrue((await sdk.call_tool(name, x)).isError)
        self.assertEqual(self.db.export().records, [])

    async def test_concurrent_sessions(self):
        async with (
            client(self.path, "--intake", "--write") as (a, _),
            client(self.path, "--intake", "--write") as (b, _),
        ):

            async def both(x):
                responses = await asyncio.gather(
                    *(s.call_tool("learn_locally", x) for s in (a, b))
                )
                self.assertFalse(any(r.isError for r in responses))
                result = [r.structuredContent for r in responses]
                self.assertEqual(sum(r["written"] for r in result), 1)
                return next(r for r in result if r["written"])

            key = (await both(proposal()))["id"]
            await both(
                dict(
                    proposal(), signal="retest", reference=dict(id=key, tip=1, target=1)
                )
            )
            self.assertEqual(len(self.db.get(key).events), 2)

    async def test_full_preview_matches_local_screen(self):
        result = await run()
        self.assertTrue(result["unchanged"] and result["same_decisions"])
        self.assertEqual(result["calls"], 31)
        self.assertEqual(result["host_first"]["calls"], 20)
        self.assertEqual(result["policy"]["useful_lost"], 0)
        self.assertEqual(result["policy"]["unwanted_kept"], 0)
        self.assertLess(
            result["host_first"]["requests"]["bytes"], result["requests"]["bytes"]
        )

    async def test_workflow(self):
        result = await replay()
        self.assertEqual(result["after"], {"1.0": 1, "2.0": 4, "3.0": "withheld"})
        self.assertEqual(result["events"], 7)
