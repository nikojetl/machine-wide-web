"""Local recovery must not disclose rejected text or reactivate an old answer."""

import json
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from aen import lineage, recovery
from aen.engine import Store
from aen.fixtures import API, seed
from aen.operations import Invalid, doctor
from aen.spec import Link
from evaluation.load81 import parent


class Recovery(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.db = self.root / "input.sqlite"
        self.out = self.root / "recovered.sqlite"
        with closing(Store(self.db)) as db:
            self.a, self.b, self.c, self.d = [
                db.create(parent().model_copy(update={"title": "Generated row " + n}))
                for n in "abcd"
            ]
            for start, other, relation in (
                (self.b, self.a, "supersedes"),
                (self.c, self.b, "related"),
            ):
                db.append(
                    start, Link(agent=parent().agent, relation=relation, other=other)
                )

    def cli(self, *args, ok=True):
        result = subprocess.run(
            ["./run", "recover-copy", "--db", self.db, *args],
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(result.returncode, 0 if ok else 1)
        self.assertEqual(result.stderr, b"")
        for value in (
            self.a,
            self.b,
            self.c,
            self.d,
            "SampleHidden",
            "Generated row",
            str(self.root),
        ):
            self.assertNotIn(value.encode(), result.stdout)
        return json.loads(result.stdout)

    def sql(self, command, *args):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute(command, args)

    def test_rejects_and_link_closure(self):
        self.sql(
            "UPDATE records SET body=replace(body,'Generated row b','seed phrase SampleHidden') WHERE id=?",
            self.b,
        )
        before = self.db.read_bytes()
        plan = self.cli()
        self.assertEqual(plan["status"], "ready")
        self.assertEqual(
            [plan[k] for k in ("records", "rejected", "linked", "excluded")],
            [1, 1, 2, 3],
        )
        self.assertFalse(self.out.exists())
        result = self.cli("--file", self.out, "--confirm", plan["confirmation"])
        self.assertEqual(result, dict(plan, status="saved"))
        self.assertEqual(self.db.read_bytes(), before)
        self.assertEqual(self.out.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(b"SampleHidden", self.out.read_bytes())
        with closing(Store(self.out, readonly=True)) as clean:
            self.assertEqual([r.id for r in clean.export().records], [self.d])
            self.assertFalse(clean.search(self.a))
            self.assertFalse(clean.search("SampleHidden"))

    def test_remove_component_from_either_end(self):
        for key in (self.a, self.b, self.c):
            plan = recovery.recover(self.db, [key])
            self.assertEqual(
                (plan["requested"], plan["linked"], plan["rejected"]), (1, 2, 0)
            )
        with self.assertRaisesRegex(Invalid, "no_survivors"):
            recovery.recover(self.db, [self.c, self.d])
        with self.assertRaisesRegex(Invalid, "no_exclusions"):
            recovery.recover(self.db)

    def test_kept_component_and_prior_execution(self):
        with closing(Store(self.db)) as db:
            key = seed(db)[API.name]
        anchor = self.root / "anchor"
        lineage.pin(self.db, anchor)
        plan = recovery.recover(self.db, [self.d])
        self.assertTrue(plan["tracked_source"])
        recovery.recover(self.db, [self.d], self.out, plan["confirmation"])
        self.assertFalse(doctor(self.out)["tracked"])
        with closing(Store(self.out, readonly=True)) as clean:
            self.assertEqual(clean.replacements(self.a), [self.b])
            self.assertEqual(clean.brief(self.a)["status"], "superseded")
            self.assertTrue(
                all(e.execution == "reported" for e in clean.get(key).events)
            )
        self.assertTrue(doctor(self.db)["tracked"])

    def test_stale_or_changed_selection(self):
        marker = recovery.recover(self.db, [self.a])["confirmation"]
        with self.assertRaisesRegex(Invalid, "preview_changed"):
            recovery.recover(self.db, [self.b], self.out, marker)
        with closing(Store(self.db)) as db:
            db.create(parent())
        with self.assertRaisesRegex(Invalid, "preview_changed"):
            recovery.recover(self.db, [self.a], self.out, marker)
        self.assertFalse(self.out.exists())

    def test_changed_while_staging(self):
        marker = recovery.recover(self.db, [self.a])["confirmation"]

        def changed(path):
            with closing(Store(self.db)) as db:
                db.create(parent())
            return doctor(path)

        with (
            patch.object(recovery, "doctor", side_effect=changed),
            self.assertRaisesRegex(Invalid, "source_changed"),
        ):
            recovery.recover(self.db, [self.a], self.out, marker)
        self.assertFalse(self.out.exists())
        self.assertFalse(list(self.root.glob(".aen-stage-*")))

    def test_bad_graph(self):
        self.sql("DELETE FROM replacements")
        with self.assertRaisesRegex(Invalid, "invalid_replacements"):
            recovery.recover(self.db, [self.c])
        self.sql("UPDATE records SET body='not json' WHERE id=?", self.b)
        self.assertEqual(self.cli(ok=False)["status"], "blocked")

    def test_no_overwrite_or_sidecars(self):
        plan = recovery.recover(self.db, [self.a])
        self.out.write_bytes(b"older")
        for target in (self.out, self.db, Path(str(self.db) + "-wal")):
            with self.assertRaises(ValueError):
                recovery.recover(self.db, [self.a], target, plan["confirmation"])
        self.assertEqual(self.out.read_bytes(), b"older")

    def test_bad_arguments_and_bounds(self):
        for args in (
            ("--confirm", "SampleHidden"),
            ("--file", self.out),
            ("--exclude-id", "SampleHidden"),
            ("--SampleHidden",),
            ("--exclude-id", self.a, "--exclude-id", self.a),
        ):
            self.assertEqual(self.cli(*args, ok=False)["status"], "blocked")
        for bound in ("MAX_RECORDS", "MAX_BYTES"):
            with (
                patch.object(recovery, bound, 1),
                self.assertRaisesRegex(Invalid, "source_limit"),
            ):
                recovery.recover(self.db, [self.a])
        self.assertFalse(self.out.exists())
