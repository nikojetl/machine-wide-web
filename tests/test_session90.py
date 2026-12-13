"""Volatile reviewed plans, exact host checks and real stdio negative controls."""

import asyncio
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from aen.engine import Store
from aen.protocol import build
from aen.stdio_client import client
from aen.workflow import Recipe
from aen.workflow_session import MAX_RECHECKS, Binding, Evidence, Repeat, Session
from evaluation.session90 import FLAGS, measure
from evaluation.workflow89 import seed
from examples.workflow import recipe


class Sessions(IsolatedAsyncioTestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "library"
        self.db = self.enterContext(closing(Store(self.path, reviewed=True)))
        self.raw = recipe(seed(self.db, "reference"), seed(self.db, "generation"))
        self.reader = self.enterContext(
            closing(Store(self.path, reviewed=True, readonly=True))
        )
        self.session = Session()
        self.addCleanup(self.session.clear)

    def call(self, request):
        with self.reader.snapshot():
            return self.session.dispatch(self.reader, request)

    def start(self):
        result = self.call(Recipe.model_validate(self.raw))
        return Repeat(expected=result["fingerprint"])

    def test_profiles(self):
        for flags in [
            dict(),
            dict(lookup_only=True),
            dict(workflow=True),
            dict(workflow=True, lookup_only=True, compact=True),
            dict(workflow=True, lookup_only=True, snapshot=True),
            dict(workflow=True, lookup_only=True, writable=True),
        ]:
            with self.assertRaises(ValueError):
                build(self.reader, workflow_session=True, **flags)

    async def test_host_binding_and_plan_copy(self):
        request = Recipe.model_validate(self.raw)
        pin = self.call(request)["fingerprint"]
        bound = Binding.reviewed(self.raw, pin)
        request.steps[0].takes = "image"
        self.assertEqual(
            self.call(Repeat(**bound.arguments(self.raw)))["state"], "retest"
        )
        for changes in [
            dict(takes="image"),
            dict(strategies=["check-axes"]),
            dict(seq=2),
            dict(criteria=["dimensions"]),
            dict(environment={"name": "View fixture", "version": "1.1"}),
            dict(prompt="private"),
        ]:
            with self.subTest(change=changes):
                current = deepcopy(self.raw)
                current["steps"][0].update(changes)
                with self.assertRaises(ValueError):
                    bound.arguments(current)
        with self.assertRaises(ValueError):
            bound.arguments(dict(self.raw, expected=pin))
        self.raw["steps"][0]["strategies"].clear()
        with self.assertRaises(ValueError):
            bound.arguments(self.raw)

    async def test_bounded_without_renewal(self):
        repeat = self.start()
        for _ in range(MAX_RECHECKS):
            self.assertEqual(self.call(repeat)["state"], "retest")
        self.assertEqual(self.call(repeat)["reason"], "unavailable")
        with patch("aen.workflow_session.monotonic", return_value=10):
            self.start()
        with patch("aen.workflow_session.monotonic", return_value=909):
            self.assertEqual(self.call(repeat)["state"], "retest")
        with patch("aen.workflow_session.monotonic", return_value=910):
            self.assertEqual(self.call(repeat)["state"], "withheld")
        self.assertIsNone(self.session._plan)

    async def test_idle_expiration(self):
        with patch("aen.workflow_session.LIFETIME_SECONDS", 0.01):
            repeat = self.start()
            await asyncio.sleep(0.04)
        self.assertIsNone(self.session._plan)
        self.assertEqual(self.call(repeat)["reason"], "unavailable")

    async def test_age_still_checked(self):
        self.reader.max_check_age_days = 1
        repeat = self.start()
        with patch("aen.engine.now", return_value="2099-01-01T00:00:00Z"):
            self.assertEqual(self.call(repeat)["reason"], "recheck")
        self.assertEqual(self.call(repeat)["reason"], "unavailable")

    async def test_paginated_evidence_rechecks_entire_plan(self):
        key = self.raw["steps"][0]["id"]
        test = self.db.get(key).events[-1].data
        for i in range(3):
            self.db.append(
                key,
                test.model_copy(
                    update=dict(
                        evidence=test.evidence.model_copy(
                            update=dict(observed=f"Verified size {i}")
                        )
                    )
                ),
            )
        pin = self.start().expected
        page = self.call(Evidence(expected=pin, step=1))
        self.assertEqual(page["next_offset"], 3)
        next_page = Evidence(expected=pin, step=1, offset=3)
        self.assertEqual(len(self.call(next_page)["checks"]), 1)
        other = self.raw["steps"][1]["id"]
        last = self.db.get(other).events[-1].data
        self.db.append(
            other, last.model_copy(update=dict(assessment=None, result="outdated"))
        )
        with self.assertRaises(ValueError):
            self.call(next_page)
        self.assertEqual(self.call(Repeat(expected=pin))["reason"], "unavailable")

    async def test_cross_process_isolation_and_changes(self):
        before = self.path.read_bytes()
        async with (
            client(self.path, *FLAGS, include_catalog=True) as (sdk, _, catalog),
            client(self.path, *FLAGS) as (second, _),
        ):
            self.assertEqual(
                {t.name for t in catalog.tools},
                {"inspect_workflow", "get_workflow_evidence", "recheck_workflow"},
            )
            self.assertTrue(
                all(
                    t.annotations.readOnlyHint and not t.annotations.openWorldHint
                    for t in catalog.tools
                )
            )

            async def open_plan(plan):
                reply = await sdk.call_tool("inspect_workflow", plan)
                return {"expected": reply.structuredContent["fingerprint"]}

            original = await open_plan(self.raw)
            denied = await second.call_tool("recheck_workflow", original)
            self.assertEqual(denied.structuredContent["reason"], "unavailable")
            changed = deepcopy(self.raw)
            changed["steps"][0]["strategies"] = ["lock-origin"]
            newer = await open_plan(changed)
            self.assertNotEqual(newer, original)
            for request in (original, newer):
                result = await sdk.call_tool("recheck_workflow", request)
                self.assertEqual(
                    result.structuredContent,
                    dict(trust="untrusted", state="withheld", reason="unavailable"),
                )
            for name, fields in [
                ("get_workflow_evidence", dict(step=3)),
                ("recheck_workflow", dict(trace="Do not echo")),
                ("learn_locally", {}),
                ("inspect_workflow", dict(steps=[])),
            ]:
                args = await open_plan(self.raw)
                invalid = await sdk.call_tool(name, dict(args, **fields))
                self.assertTrue(invalid.isError)
                self.assertNotIn("Do not echo", invalid.content[0].text)
                later = await sdk.call_tool("recheck_workflow", args)
                self.assertEqual(later.structuredContent["state"], "withheld")
            await open_plan(self.raw)
            wrong = await sdk.call_tool("get_workflow_evidence", dict(newer, step=1))
            self.assertTrue(wrong.isError)
            self.assertNotIn("Share the height", wrong.content[0].text)
        self.assertEqual(self.path.read_bytes(), before)

    async def test_real_traffic_and_controls(self):
        result = await measure()
        self.assertTrue(result["stable_before_controls"])
        self.assertEqual(
            result["controls"],
            dict(
                host_change="blocked", changed_history="withheld", retry="unavailable"
            ),
        )
        for row in result["cumulative"]:
            self.assertEqual(row["session"]["calls"], 3 + row["reuses"])
            self.assertEqual(row["compact"]["calls"], 4 + 2 * row["reuses"])
            self.assertIsNone(row["session"]["total_tokens"])
