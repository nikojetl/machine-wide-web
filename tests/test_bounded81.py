"""Validation-only sessions have one host-selected target and no read tools."""

import asyncio
import sqlite3
import subprocess
import tomllib
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from aen.engine import Store
from aen.linked import submit
from aen.protocol import build
from aen.stdio_client import client
from evaluation.load81 import parent, proposal


class Bounded(IsolatedAsyncioTestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "fixture"
        self.db = self.enterContext(closing(Store(self.path, reviewed=True)))
        self.root = self.db.create(parent())
        self.key = submit(self.db, proposal(self.root, 1))["id"]
        self.other = submit(self.db, proposal(self.root, 2))["id"]
        self.flags = ("--write", "--validate-only", self.key, "3")

    def check(self, label):
        check = proposal(self.root, 1).events()[-1].model_dump(exclude_none=True)
        check["agent"]["client"] = label
        return dict(id=self.key, validation=check)

    def test_initialization_restrictions(self):
        path = self.path.with_name("absent")
        for target, seq in ((self.key, "3"), (self.key, "-1")):
            result = subprocess.run(
                [
                    "./run",
                    "mcp",
                    "--write",
                    "--validate-only",
                    target,
                    seq,
                    "--db",
                    path,
                ],
                input=b"",
                capture_output=True,
                timeout=10,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(path.exists())
        with closing(Store(self.path, existing_writer=True)) as writer:
            for flags in (
                dict(writable=False),
                dict(writable=True, linked=True),
                dict(writable=True, portable=True),
                dict(writable=True, compact=True),
            ):
                with self.assertRaises(ValueError):
                    build(writer, validation_target=(self.key, 3), **flags)
            for seq in (0, 1, 2, 4, 5):
                with self.assertRaises(ValueError):
                    build(writer, True, validation_target=(self.key, seq))
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE records SET body=body")
        before = self.path.read_bytes()
        with self.assertRaises(ValueError):
            Store(self.path, existing_writer=True)
        self.assertEqual(self.path.read_bytes(), before)

    async def test_protocol_scope_and_consumption(self):
        async with client(self.path, *self.flags, include_catalog=True) as (
            sdk,
            _,
            listing,
        ):
            self.assertEqual([t.name for t in listing.tools], ["record_validation"])
            self.assertFalse(listing.tools[0].annotations.readOnlyHint)
            good = self.check("Local replay")
            unsafe = self.check("Local replay")
            unsafe["validation"]["evidence"]["observed"] = "password: fictitious"
            for tool, args in [
                ("get_experience", {"id": self.key}),
                (
                    "record_attempt",
                    {
                        "id": self.key,
                        "attempt": proposal(self.root, 1).events()[1].model_dump(),
                    },
                ),
                ("record_validation", dict(good, id=self.other)),
                (
                    "record_validation",
                    dict(good, validation=dict(good["validation"], target=2)),
                ),
                ("record_validation", unsafe),
            ]:
                result = await sdk.call_tool(tool, args)
                self.assertTrue(result.isError)
                self.assertNotIn("fictitious", str(result))
            result = await sdk.call_tool("record_validation", good)
            self.assertEqual(result.structuredContent, dict(id=self.key, seq=5))
            self.assertTrue(
                (
                    await sdk.call_tool(
                        "record_validation", self.check("Another replay")
                    )
                ).isError
            )
        self.assertEqual(len(self.db.get(self.other).events), 4)
        events = self.db.get(self.key).events
        self.assertEqual(len(events), 5)
        self.assertEqual(events[-1].execution, "reported")

    async def test_two_clients_same_baseline(self):
        async with (
            client(self.path, *self.flags) as (a, _),
            client(self.path, *self.flags) as (b, _),
        ):
            answers = await asyncio.gather(
                a.call_tool("record_validation", self.check("A")),
                b.call_tool("record_validation", self.check("B")),
            )
        self.assertEqual(sum(not r.isError for r in answers), 1)
        self.assertEqual(len(self.db.get(self.key).events), 5)

    async def test_stale_same_length(self):
        async with client(self.path, *self.flags) as (sdk, _):
            record = self.db.get(self.key)
            record.events[2].data.approach = "Revised header match"
            with self.db.db:
                self.db._save(record, existing=True)
            result = await sdk.call_tool(
                "record_validation", self.check("Another replay")
            )
            self.assertTrue(result.isError)
        self.assertEqual(len(self.db.get(self.key).events), 4)

    def test_version_matches_project(self):
        version = tomllib.loads(Path("pyproject.toml").read_text())["project"][
            "version"
        ]
        self.assertEqual(build(self.db).version, version)
