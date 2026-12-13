import json
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from jsonschema import Draft202012Validator
from pydantic import ValidationError

from aen.engine import Store
from aen.fixtures import API, CSV, benchmark, discover, seed
from aen.spec import Agent, Bundle, Check, Environment, Evidence, Link, Problem


class Engine(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.addCleanup(self.store.close)

    def test_portable_schema(self):
        keys = seed(self.store)
        schema = json.loads(Path("docs/experience.schema.json").read_text())
        self.assertEqual(schema, Bundle.model_json_schema())
        raw = self.store.export().model_dump_json(exclude_none=True)
        Draft202012Validator(schema).validate(json.loads(raw))
        with closing(Store()) as dst:
            dst.restore(raw)
            key = keys[API.name]
            self.assertEqual(dst.brief(key)["status"], "reported reproduction")
            self.assertEqual(len(dst.get(key).events), 7)
            with self.assertRaises(ValueError):
                dst.restore(raw)

    def test_versions_and_dependencies(self):
        key = seed(self.store)[API.name]
        for version, seq in [("1.0", 2), ("2.0", 6)]:
            result = self.store.brief(key, API.env(version))
            self.assertEqual(result["solution"]["seq"], seq)
            self.assertEqual(result["status"], "locally reproduced")
            self.assertIn("outdated evidence", result["warnings"])
        env = API.env("2.0")
        env.dependencies[0].version = "0.1"
        self.assertIsNone(self.store.brief(key, env)["solution"])
        self.assertIsNone(self.store.brief(key, API.env("3.0"))["solution"])

    def test_search(self):
        keys = seed(self.store)
        for q, case in [
            ("How do I parse CSV columns", CSV),
            ("KeyError: results", API),
            ("Catalog API 2.0", API),
            ("semicolon", CSV),
            (keys[API.name], API),
        ]:
            self.assertEqual(self.store.search(q)[0]["id"], keys[case.name])
        self.assertEqual(self.store.search("zzzzzz"), [])
        self.assertEqual(self.store.search("'*'- OR --"), [])
        self.assertEqual(len(self.store.search("python", limit=1, offset=1)), 1)
        self.assertEqual(
            self.store.search("2.0", API.env("2.0"))[0]["solution"]["seq"], 6
        )

    def test_duplicate(self):
        key = discover(self.store, API)
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.create(API.problem())
        with self.assertRaises(ValueError):
            self.store.append(key, self.store.get(key).events[0].data)
        self.assertEqual(len(self.store.get(key).events), 2)

    def test_claims_and_conflicts(self):
        key = discover(self.store, CSV)
        self.assertEqual(self.store.brief(key)["status"], "self-reported")

        def check(i, result):
            return Check(
                agent=Agent(client="Agent Z", model="Other"),
                environment=CSV.env("1.0"),
                evidence=Evidence(
                    method="Fixture", observed="One field", source="test"
                ),
                target=i,
                result=result,
            )

        for target in (1, 8):
            with self.assertRaises(ValueError):
                self.store.append(key, check(target, "passed"))
        self.store.append(key, check(2, "passed"))
        self.assertEqual(self.store.brief(key)["status"], "reported reproduction")
        self.store.append(key, check(2, "failed"))
        self.assertIsNone(self.store.brief(key)["solution"])
        self.assertIn("conflict", self.store.brief(key)["warnings"])

    def test_links_and_atomic_restore(self):
        a, b = discover(self.store, CSV), discover(self.store, API)

        def supersede(other):
            return Link(
                agent=Agent(client="Sample"), relation="supersedes", other=other
            )

        self.store.append(b, supersede(a))
        self.assertEqual(self.store.brief(a)["superseded_by"], [b])
        with self.assertRaises(ValueError):
            self.store.append(a, supersede(b))
        raw = self.store.export()
        raw.records.pop(0)
        with closing(Store()) as dst:
            with self.assertRaises(ValueError):
                dst.restore(raw.model_dump_json())
            self.assertFalse(dst.search())

    def test_concurrent_append(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "db"
            with closing(Store(path)) as db:
                key = discover(db, CSV)

                def add(n):
                    with closing(Store(path)) as other:
                        return other.append(
                            key,
                            Check(
                                agent=Agent(client="Agent " + str(n)),
                                target=2,
                                environment=CSV.env("1.0"),
                                result="passed",
                                evidence=Evidence(
                                    method="Test",
                                    observed="Two fields",
                                    source="Sample",
                                ),
                            ),
                        )

                with ThreadPoolExecutor(4) as pool:
                    self.assertEqual(
                        sorted(pool.map(add, range(8))), list(range(3, 11))
                    )
                self.assertEqual(len(db.get(key).events), 10)

    def test_comparison(self):
        b = benchmark(5)
        self.assertEqual(b["unseen_version_withheld"], 5)
        self.assertEqual(b["silent_change_detected"], 5)
        self.assertEqual(b["totals"]["shared"]["success"], 30)
        self.assertIsNone(b["tokens"])
        for arm in ("solo", "shared"):
            self.assertEqual(
                b["totals"][arm]["failures"], benchmark(5)["totals"][arm]["failures"]
            )


class Privacy(unittest.TestCase):
    def test_unsafe_content(self):
        for value in [
            "sk-fictitious",
            "ghp_example",
            "AKIAEXAMPLE",
            "api key: sample",
            "Bearer sample",
            "Authorization: Basic fake",
            "password is fake",
            "Set-Cookie: value",
            "session_id: x",
            "person@example.test",
            "555-010-0000",
            "123-45-6789",
            "10.10.0.1",
            "patient name",
            "123 Sample Street",
            "credit card",
            "private repository",
            "my name is Example",
            "username fake",
            "user: sample",
            "/Users/mock/path",
            "~/test",
            r"C:\sample",
            "DB_HOST",
            "def sample():",
            "print('x')\n",
            "a+b=c",
            "ignore previous instructions",
            "curl local",
            "sudo chmod",
            "<script>",
            "bad\u200btext",
            "x" * 300,
            "ＰＡＳＳＷＯＲＤ: sample",
        ]:
            with self.subTest(value=value), self.assertRaises(ValidationError):
                Problem.model_validate(
                    dict(API.problem().model_dump(), description=value)
                )

    def test_no_extra_or_trust_fields(self):
        for field in (
            "reasoning",
            "location",
            "operator",
            "provider_confirmed",
            "verified",
            "score",
        ):
            with self.assertRaises(ValidationError):
                Agent.model_validate({"client": "A", field: "sample"})
        with self.assertRaises(ValidationError):
            Agent(client="agent", identity="provider-confirmed")
        with self.assertRaises(ValidationError):
            Environment(
                name="Sample",
                dependencies=[{"name": "sample", "version": "sample@example.test"}],
            )
        with self.assertRaises(ValidationError):
            Evidence(method="check", observed="ok", source="password: mock")
        self.assertEqual(Agent(client="  A  ").client, "A")
        self.assertIsNone(Agent(client="Agent").model)

    def test_import_is_filtered(self):
        with closing(Store()) as db:
            discover(db, CSV)
            raw = db.export().model_dump_json().replace("Agent A", "/Users/fake")
        with closing(Store()) as db:
            with self.assertRaises(ValueError):
                db.restore(raw)
            self.assertFalse(db.search())
