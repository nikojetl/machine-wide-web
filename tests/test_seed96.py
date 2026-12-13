"""No transcript reader. Reproduce a category from a fixed local menu."""

import io
import json
import os
import subprocess
from contextlib import closing, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch

from aen import intake
from aen.engine import Store
from aen.exporting import export_file
from aen.screen import audit, preflight
from aen.spec import Agent, Environment, Evidence
from aen.stdio_client import client
from evaluation.privacy5 import ALLOWED, BLOCKED
from examples import seed_lab
from examples.intake import observe


class Safety(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.out = self.root / "local" / "sample.sqlite"
        self.enterContext(patch.object(seed_lab, "DESTINATION", self.out))

    def test_no_unreviewed_data(self):
        self.assertEqual(seed_lab.command([])["status"], "catalog")
        with (
            patch("sys.stdin", None),
            patch.dict(os.environ, {"USER": "FictionalMarker"}),
        ):
            preview = seed_lab.command(["box"])
        self.assertNotIn("FictionalMarker", json.dumps(preview))
        self.assertEqual(preview, seed_lab.command(["box"]))
        self.assertFalse(self.out.parent.exists())
        self.assertEqual(len(preview["records"]), 2)
        for row in preview["records"]:
            self.assertNotIn("id", row)
            self.assertEqual(row["problem"]["privacy"], "synthetic")
            for event in row["events"]:
                self.assertNotIn("at", event)
                agent = event["data"]["agent"]
                for actor in (agent, agent["directed_by"]):
                    self.assertIsNone(actor["model"])
                    self.assertIsNone(actor["effort"])

    def test_rejected_inputs_not_reflected(self):
        for args in [
            ["FictionalMarker"],
            ["box", "--file", "FictionalMarker"],
            ["box", "--confirm", "FictionalMarker"],
            ["ini", "ini"],
            ["--confirm", "a" * 64],
        ]:
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(seed_lab.main(args), 1)
            self.assertNotIn("FictionalMarker", out.getvalue())
        self.assertFalse(self.out.parent.exists())

    def test_replayed_approval_fails(self):
        pin = seed_lab.command(["csv", "ini"])["confirmation"]
        for selection in [["csv"], ["ini", "csv"], ["json", "ini"]]:
            with self.assertRaises(ValueError):
                seed_lab.command(selection + ["--confirm", pin])
        self.assertFalse(self.out.parent.exists())
        args = ["csv", "ini", "--confirm", pin]
        self.assertEqual(seed_lab.command(args)["status"], "saved")
        self.assertEqual(self.out.stat().st_mode & 0o777, 0o600)
        before = self.out.read_bytes()
        with self.assertRaises(ValueError):
            seed_lab.command(args)
        self.assertEqual(before, self.out.read_bytes())

    def test_destination_boundary(self):
        args = ["box", "--confirm", seed_lab.command(["box"])["confirmation"]]
        self.out.parent.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ValueError):
            seed_lab.command(args)
        self.out.parent.unlink()
        self.out.parent.mkdir()
        self.out.parent.chmod(0o755)
        with self.assertRaises(ValueError):
            seed_lab.command(args)
        self.out.parent.chmod(0o700)
        Path(str(self.out) + "-journal").touch()
        with self.assertRaises(ValueError):
            seed_lab.command(args)
        self.assertFalse(self.out.exists())

    def test_restore_and_export_recheck(self):
        _, bundle = seed_lab.plan(["ini"])
        bad = bundle.model_dump(exclude_none=True)
        bad["records"][0]["events"][0]["data"]["agent"]["model"] = "My team is Sample"
        with closing(Store()) as db:
            with self.assertRaises(ValueError):
                db.restore(json.dumps(bad))
            self.assertFalse(db.export().records)
        legacy = self.root / "legacy.sqlite"
        with closing(Store(legacy)) as db:
            db.restore(bundle.model_dump_json())
            with db.db:
                db.db.execute(
                    "UPDATE records SET body=?", (json.dumps(bad["records"][0]),)
                )
        self.assertEqual(audit(legacy)["rejected"], 1)
        target = self.root / "portable.json"
        with self.assertRaises(ValueError):
            export_file(legacy, target)
        self.assertFalse(target.exists())

    def test_controls_and_fragments(self):
        self.assertEqual(len(ALLOWED), len(set(ALLOWED)))
        for sensitive in [
            "Check session lifetime sample",
            "Session lifetime: example",
            "Session lifetime cookie",
        ]:
            with self.assertRaises(ValueError):
                Agent(client=sensitive)
        for build in [
            lambda: Agent(
                client="Fixture",
                effort="My",
                directed_by=dict(client="partner is Sample"),
            ),
            lambda: Environment(name="My legal", version="surname is Sample"),
            lambda: Environment(
                name="Tool", dependencies=[dict(name="Chat", version="excerpt follows")]
            ),
            lambda: Evidence(method="My", observed="team is Demo", source="Fixture"),
        ]:
            with self.assertRaises(ValueError):
                build()
        raw = observe((3, 5, 7))
        raw["approach"] = "Direct"
        raw["evidence"]["method"] = "message from Demo"
        self.assertEqual(intake.prepare(raw)[0], "reject")
        with self.assertRaises(ValueError):
            preflight(json.dumps(dict(name="learn_locally", arguments=raw)).encode())

    def test_cli_ignores_stdin(self):
        check = subprocess.run(
            ["./run", "seed-lab", "ini"],
            input=b"FictionalMarker",
            timeout=30,
            capture_output=True,
            check=True,
        )
        self.assertEqual(json.loads(check.stdout)["status"], "preview")
        self.assertNotIn(b"FictionalMarker", check.stdout + check.stderr)


class Protocol(IsolatedAsyncioTestCase):
    async def test_lookup_and_rejected_contributions(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        path = root / "library.sqlite"
        with patch.object(seed_lab, "DESTINATION", path):
            names = list(seed_lab.CATALOG)
            preview = seed_lab.command(names)
            report = seed_lab.command(names + ["--confirm", preview["confirmation"]])
        self.assertEqual((report["records"], report["events"]), (5, 18))
        before = path.read_bytes()
        async with client(path, "--compact", "--reviewed") as (sdk, _):
            for version, seq in [("1.0", 1), ("2.0", 4), ("3.0", None)]:
                result = await sdk.call_tool(
                    "lookup_experience",
                    dict(
                        query="Preserve box dimensions",
                        environment=dict(name="Box fixture", version=version),
                    ),
                )
                self.assertFalse(result.isError)
                self.assertEqual(result.structuredContent.get("seq"), seq)
        async with client(path, "--intake", "--write") as (sdk, _):
            for sample in BLOCKED["personal_context"]:
                event = observe((1, 2, 3))
                event["problem"]["agent"]["directed_by"]["client"] = sample
                result = await sdk.call_tool("learn_locally", event)
                self.assertTrue(result.isError)
                self.assertNotIn(sample, str(result))
        self.assertEqual(path.read_bytes(), before)
