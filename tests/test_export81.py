"""File export must not silently print records or reactivate withdrawn advice."""

import hashlib
import json
import os
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from aen import exporting, operations
from aen.engine import Store
from aen.fixtures import seed
from aen.spec import Link
from evaluation.load81 import parent


class Exports(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.path = root / "sample"
        self.dest = root / "output.json"
        with closing(Store(self.path)) as db:
            self.key = db.create(parent())
            p = parent().model_copy(update={"title": "Generated alternate"})
            self.other = db.create(p)

    def cli(self, *args):
        return subprocess.run(
            ["./run", "export", "--db", self.path, *args],
            capture_output=True,
            timeout=15,
        )

    def test_private_file_preview_and_stdout(self):
        with closing(Store(self.path)) as db:
            seed(db)
        result = self.cli("--preview")
        preview = json.loads(result.stdout)
        self.assertEqual(preview["status"], "ready")
        self.assertFalse(self.dest.exists())
        r = self.cli("--file", self.dest, "--expect-sha256", preview["sha256"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), {**preview, "status": "saved"})
        raw = self.dest.read_bytes()
        self.assertNotIn(
            self.key.encode(), r.stdout + r.stderr + result.stdout + result.stderr
        )
        self.assertEqual(raw + b"\n", self.cli().stdout)
        self.assertEqual(len(raw), preview["bytes"])
        self.assertEqual(hashlib.sha256(raw).hexdigest(), preview["sha256"])
        self.assertEqual(self.dest.stat().st_mode & 0o777, 0o600)
        restored = self.path.with_name("restored")
        operations.initialize(restored, raw)
        with closing(Store(restored, readonly=True)) as db:
            events = [e for record in db.export().records for e in record.events]
            self.assertTrue(events and all(e.execution == "reported" for e in events))

    def test_changed_since_preview(self):
        preview = exporting.export_file(self.path)
        with closing(Store(self.path)) as db:
            db.create(parent().model_copy(update={"title": "New report"}))
        result = self.cli("--file", self.dest, "--expect-sha256", preview["sha256"])
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)["reason"], "preview_changed")
        self.assertFalse(self.dest.exists())
        self.assertNotIn(b"New report", result.stdout + result.stderr)

    def test_exclude_unsafe_preserves_source(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "UPDATE records SET body=replace(body,'Generated alternate','password: fictitious') WHERE id=?",
                (self.other,),
            )
        before = self.path.read_bytes()
        r = self.cli("--file", self.dest)
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse(self.dest.exists())
        good = self.cli("--exclude-id", self.other, "--file", self.dest)
        self.assertEqual(good.returncode, 0)
        raw = self.dest.read_bytes()
        self.assertEqual([r["id"] for r in json.loads(raw)["records"]], [self.key])
        for token in (self.other.encode(), b"fictitious"):
            self.assertNotIn(
                token, raw + r.stdout + r.stderr + good.stdout + good.stderr
            )
        self.assertEqual(self.path.read_bytes(), before)

    def test_no_crossing_links_in_either_direction(self):
        with closing(Store(self.path)) as db:
            third = db.create(parent().model_copy(update={"title": "Replacement"}))
            db.append(
                self.other,
                Link(other=self.key, relation="related", agent=parent().agent),
            )
            db.append(
                third,
                Link(other=self.other, relation="supersedes", agent=parent().agent),
            )
        for exclude, also in [
            ([self.other], [self.key, third]),
            ([third], [self.other]),
            ([third, self.other], [self.key]),
        ]:
            report = exporting.export_file(self.path, exclude=exclude)
            self.assertEqual(report["status"], "blocked")
            self.assertEqual(report["additional_ids"], sorted(also))
            with self.assertRaises(operations.Invalid):
                exporting.export_file(self.path, self.dest, exclude)
            self.assertFalse(self.dest.exists())
        self.assertEqual(
            exporting.export_file(self.path, self.dest, [self.key, self.other, third])[
                "records"
            ],
            0,
        )
        self.assertEqual(operations.doctor(self.path)["records"], 3)

    def test_selection_rejections(self):
        for keys in ([self.key, self.key], ["exp_" + "f" * 16], ["unknown"]):
            with self.assertRaises(operations.Invalid):
                exporting.export_file(self.path, self.dest, keys)
        for args in (
            ["--exclude-id", self.key],
            ["--preview", "--file", self.dest],
            ["--expect-sha256", "bad"],
        ):
            r = self.cli(*args)
            self.assertNotEqual(r.returncode, 0)
            self.assertFalse(r.stdout)
        self.assertFalse(self.dest.exists())

    def test_fresh_destination_and_limits(self):
        for name, num in (("MAX_BYTES", 90), ("MAX_RECORDS", 1)):
            with (
                patch.object(exporting, name, num),
                self.assertRaises(operations.Invalid),
            ):
                exporting.export_file(self.path, self.dest)
        self.assertFalse(self.dest.exists())
        for dest in (self.path, self.path.with_name("sample-wal")):
            with self.assertRaises(ValueError):
                exporting.export_file(self.path, dest)
        self.dest.write_bytes(b"earlier")
        r = self.cli("--file", self.dest)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.dest.read_bytes(), b"earlier")
        self.assertNotIn(self.key.encode(), r.stdout + r.stderr)

    def test_interrupt_or_replace(self):
        with (
            patch("aen.lineage.os.fsync", side_effect=OSError),
            self.assertRaises(OSError),
        ):
            exporting.export_file(self.path, self.dest)
        self.assertFalse(self.dest.exists())
        self.assertFalse(list(self.path.parent.glob(".aen-stage-*")))
        other = self.path.with_name("new")
        operations.initialize(other)
        inspect = exporting.inspect

        def swap(db):
            os.replace(other, self.path)
            return inspect(db)

        with patch.object(exporting, "inspect", swap), self.assertRaises(ValueError):
            exporting.export_file(self.path, self.dest)
        self.assertFalse(self.dest.exists())
