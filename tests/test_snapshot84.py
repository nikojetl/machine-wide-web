"""Consistent grouped reads, with a real commit between the first and second lookup."""

import json
import subprocess
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from aen import batch_lookup, compact
from aen.cautious import explicit_conversion
from aen.engine import Store
from aen.fixtures import API, CSV, observe, seed
from aen.protocol import build
from aen.spec import Problem
from aen.stdio_client import client


def query(case, version="1.0", **extra):
    return dict(
        query=case.title,
        environment=case.env(version).model_dump(exclude_none=True),
        **extra,
    )


class Snapshot(IsolatedAsyncioTestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "library"
        self.writer = self.enterContext(closing(Store(self.path, reviewed=True)))
        self.assertEqual(
            self.writer.db.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal"
        )
        self.keys = seed(self.writer)
        self.reader = self.enterContext(
            closing(Store(self.path, reviewed=True, readonly=True))
        )
        self.rows = [
            query(API),
            query(API, "2.0"),
            query(API, "3.0"),
            query(API),
            query(CSV),
        ]

    def test_concurrent_regression_is_visible_only_after_snapshot(self):
        request = compact.Batch(queries=[query(API), query(CSV), query(API)])
        runs = []

        def interleave(store, item):
            answer = compact.lookup(store, item)
            runs.append(item.query)
            if len(runs) == 1:
                _, check = observe(CSV, 1, "C", "1.0", 1, target=2)
                self.assertEqual(check.result, "outdated")
                self.writer.append(self.keys[CSV.name], check)
            return answer

        with self.assertRaises(ValueError):
            compact.lookup_group(self.reader, request, interleave)
        with self.reader.snapshot():
            rows = compact.lookup_group(self.reader, request, interleave)["results"]
        self.assertEqual(runs, [API.title, CSV.title])
        self.assertEqual(rows[1]["approach"], CSV.options[1])
        self.assertEqual(rows[0], rows[2])
        with self.reader.snapshot():
            after = compact.lookup_group(self.reader, request, compact.lookup)[
                "results"
            ]
        self.assertEqual(after[1]["status"], "withheld")
        self.assertNotIn("approach", after[1])

    def test_literal_conversion_requires_both_exact_endpoints(self):
        problem = Problem(
            **{
                **API.problem().model_dump(),
                "keywords": ["conversion"],
                "title": "TOML to JSON",
            }
        )
        self.assertTrue(
            explicit_conversion(
                "How can I turn a TOML file into JSON records?", problem
            )
        )
        for q in (
            "Convert JSON to TOML",
            "Convert TOML to JSON and sort",
            "Never convert TOML to JSON",
            "Convert TOML into a file",
            "Convert TSV to JSON",
            "Convert a TOML file to JSON without comments",
        ):
            self.assertFalse(explicit_conversion(q, problem))
        self.assertFalse(
            explicit_conversion(
                "Convert TOML to JSON",
                problem.model_copy(update=dict(keywords=["other"])),
            )
        )
        self.assertFalse(
            explicit_conversion(
                "Convert TOML to JSON",
                problem.model_copy(update=dict(title="T.ML to JSON")),
            )
        )

    def test_scope_and_bounds(self):
        with self.assertRaises(ValueError):
            build(self.writer, lookup_only=True, snapshot=True)
        for invalid in (
            {},
            {"writable": True, "lookup_only": True},
            {"lookup_only": True, "portable": True},
        ):
            with self.assertRaises(ValueError):
                build(self.reader, snapshot=True, **invalid)
        first = query(API)
        altered = [
            {**first, "environment": {**first["environment"], **change}}
            for change in (
                dict(condition="plain-fields"),
                dict(profile="json-data"),
                dict(os="Other"),
                dict(dependencies=[]),
            )
        ]
        request = compact.Batch(
            queries=[
                first,
                *altered,
                query(API, tags=["parser"]),
                query(API, category="testing"),
                first,
            ]
        )
        self.assertEqual(compact.distinct(request.queries)[1], [0, 1, 2, 3, 4, 5, 6, 0])
        with self.reader.snapshot(), patch.object(compact, "BATCH_BYTES", 64):
            with self.assertRaises(ValueError):
                compact.lookup_group(self.reader, request, compact.lookup)

    async def test_protocol_denies_writes_and_rejects_whole_invalid_input(self):
        before = self.writer.export()
        async with client(
            self.path, "--reviewed", "--lookup-only", "--snapshot", include_catalog=True
        ) as (sdk, _, catalog):
            self.assertEqual(
                [tool.name for tool in catalog.tools], ["lookup_experiences"]
            )
            tool = catalog.tools[0]
            self.assertTrue(tool.annotations.readOnlyHint)
            self.assertEqual(tool.inputSchema["properties"]["queries"]["maxItems"], 8)
            for bad in (
                [],
                self.rows * 2,
                [self.rows[0], {"query": "private sample"}],
                [self.rows[0], dict(self.rows[1], query="session cookie")],
                [dict(self.rows[0], environment=dict(name="Test"))],
                [dict(self.rows[0], extra="private sample")],
            ):
                result = await sdk.call_tool(tool.name, {"queries": bad})
                self.assertTrue(result.isError)
                self.assertIsNone(result.structuredContent)
                for forbidden in (
                    "cookie",
                    "private sample",
                    API.title,
                    API.options[1],
                ):
                    self.assertNotIn(forbidden, str(result))
            for name in (
                "record_validation",
                "lookup_experience",
                "contribute_experience",
                "get_attempt_evidence",
            ):
                self.assertTrue((await sdk.call_tool(name, {})).isError)
            result = await sdk.call_tool(tool.name, dict(queries=self.rows))
            self.assertFalse(result.isError)
            self.assertEqual(
                json.loads(result.content[0].text), result.structuredContent
            )
            rows = result.structuredContent["results"]
            self.assertEqual([x.get("seq") for x in rows], [2, 6, None, 2, 2])
            self.assertTrue(all(x["trust"] == "untrusted" for x in rows))
            self.assertIn("withheld", rows[2]["status"])
        self.assertEqual(before, self.writer.export())

    async def test_grouped_rejects_wrong_shape_count_and_trust(self):
        miss = dict(trust="untrusted")
        for result in (
            dict(results=[miss]),
            dict(results=[miss] * 3),
            dict(results=[miss, dict(trust="trusted")]),
            dict(results=[miss, dict(miss, titles=["title"])]),
        ):
            with self.assertRaises(ValueError):
                await batch_lookup.grouped(
                    AsyncMock(return_value=result), self.rows[:2]
                )
        call = AsyncMock(return_value=dict(results=[miss, miss]))
        result = await batch_lookup.grouped(call, self.rows[:2] + self.rows[:1])
        call.assert_awaited_once_with("lookup_experiences", queries=self.rows[:2])
        self.assertEqual(result, [miss] * 3)
        self.assertIsNot(result[0], result[2])

    async def test_cli_equivalence_and_clarification(self):
        inputs = self.rows + [
            dict(query(API, tags=["json"]), query="Unfamiliar document issue"),
            dict(query(CSV, tags=["csv"]), query="Unfamiliar document issue"),
        ]
        raw = json.dumps(inputs).encode()
        flags = dict(cautious=True, clarify=True)
        ordinary = await batch_lookup.lookup(self.path, raw, **flags)
        grouped = await batch_lookup.lookup(self.path, raw, snapshot=True, **flags)
        self.assertEqual(grouped, ordinary)
        self.assertNotIn("titles", grouped[-2])  # API has a historical warning.
        self.assertEqual(grouped[-1]["titles"], [CSV.title])
        self.assertNotIn("approach", grouped[-1])
        args = [
            "./run",
            "lookup-batch",
            "--snapshot",
            "--clarify",
            "--cautious",
            "--db",
            str(self.path),
        ]
        cli = subprocess.run(
            args, input=raw, capture_output=True, check=True, timeout=15
        )
        self.assertEqual(json.loads(cli.stdout), ordinary)
        bad = subprocess.run(
            args,
            input=json.dumps(
                [inputs[0], dict(inputs[1], query="session cookie")]
            ).encode(),
            capture_output=True,
            timeout=15,
        )
        self.assertNotEqual(bad.returncode, 0)
        self.assertEqual(bad.stdout, b"")
        self.assertNotIn(b"cookie", bad.stderr)
        self.assertNotIn(str(self.path).encode(), bad.stderr)
