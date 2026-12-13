"""Discovery may expose topic labels. It must never become an alternate advice path."""

import json
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from aen import discovery
from aen.engine import Store
from aen.protocol import build
from aen.spec import Agent, Attempt, Check, Environment, Evidence, Link, Problem
from aen.stdio_client import client

AGENT = Agent(client="Generated example")
BASE = Environment(name="Design tool", version="1.0")
OBS = dict(
    agent=AGENT,
    environment=BASE,
    evidence=Evidence(
        method="Synthetic fixture", source="Generated example", observed="Example only"
    ),
)
ARGS = dict(
    query="Apricot",
    tags=["practice"],
    environment=dict(name=BASE.name, version=BASE.version),
)


class Discovery(IsolatedAsyncioTestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "library"
        self.writer = self.enterContext(closing(Store(self.path, reviewed=True)))
        self.start = self.put("Apricot layout")
        self.far = self.put("Cherry layout")
        self.end = self.put("Berry layout")
        self.link(self.start, self.far)
        self.link(self.far, self.end)
        self.link(self.end, self.start)
        self.reader = self.enterContext(
            closing(Store(self.path, readonly=True, reviewed=True))
        )

    def put(
        self,
        title,
        tag="practice",
        env=BASE,
        privacy="synthetic",
        solved=True,
        error=None,
    ):
        key = self.writer.create(
            Problem(
                title=title,
                error=error,
                description="Tiny design example",
                agent=AGENT,
                environment=env,
                keywords=[tag],
                domain="testing",
                privacy=privacy,
            )
        )
        if solved:
            self.writer.append(
                key,
                Attempt(
                    **{**OBS, "environment": env},
                    approach="Hidden method",
                    result="succeeded",
                ),
            )
        return key

    def link(self, a, b, relation="related"):
        self.writer.append(a, Link(agent=AGENT, relation=relation, other=b))

    def menu(self, mode="related", **changes):
        with self.reader.snapshot():
            data = discovery.discover(
                self.reader, discovery.Query(**{**ARGS, **changes}), mode
            )
        return {t.title: t.via for t in discovery.Menu.model_validate(data).topics}

    def test_one_direct_edge_only_and_no_change_to_evidence(self):
        old = self.writer.export()
        self.assertEqual(self.menu("text"), {"Apricot layout": "text"})
        self.assertEqual(
            self.menu(), {"Apricot layout": "text", "Cherry layout": "related"}
        )
        self.assertEqual(
            self.menu(query="Cherry"),
            {"Cherry layout": "text", "Berry layout": "related"},
        )
        self.assertEqual(self.writer.export(), old)
        self.link(self.start, self.end)
        self.assertEqual(self.menu(), {"Apricot layout": "text"})

    def test_ambiguous_titles_and_links_cannot_add_credit(self):
        original = self.writer.brief(self.start, BASE)
        self.link(self.start, self.end)
        changed = self.writer.brief(self.start, BASE)
        for field in ("solution", "status", "warnings"):
            self.assertEqual(original[field], changed[field])
        self.put("APRICOT layout", error="Different observation")
        self.assertEqual(self.menu(), {})

    def test_both_endpoints_must_pass_current_checks(self):
        self.writer.append(self.far, Check(**OBS, target=1, result="outdated"))
        self.assertEqual(self.menu(), {"Apricot layout": "text"})
        self.writer.append(self.start, Check(**OBS, target=1, result="failed"))
        self.assertEqual(self.menu(), {})

    def test_superseded_and_unverified_are_excluded(self):
        self.link(self.end, self.far, "supersedes")
        self.link(self.start, self.put("Marble", solved=False))
        self.assertEqual(self.menu(), {"Apricot layout": "text"})
        self.reader.max_check_age_days = 1
        self.assertEqual(self.menu(), {})

    def test_filters_limits_and_class_boundaries(self):
        self.link(self.start, self.put("Pear", privacy="public-technical"))
        self.link(self.start, self.put("Orange", tag="distant"))
        self.link(
            self.start,
            self.put("Lemon", env=Environment(name=BASE.name, version="3.0")),
        )
        self.assertEqual(self.menu().get("Cherry layout"), "related")
        for changes in (
            dict(environment=dict(name=BASE.name, version="2")),
            dict(tags=["practice", "distant"]),
            dict(category="data"),
            dict(query=self.start),
            dict(environment=dict(**ARGS["environment"], os="Different")),
        ):
            self.assertEqual(self.menu(**changes), {})
        with patch.object(discovery, "MAX_POOL", 2):
            self.assertEqual(self.menu(), {})
        with self.writer.db:
            self.writer.db.execute("UPDATE records SET body=body")
        self.assertEqual(self.menu(), {})

    def test_no_reversed_link_for_explicit_direction(self):
        left = self.put("YAML to TOML", "conversion")
        right = self.put("TOML to YAML", "conversion")
        self.link(left, right)
        self.assertEqual(
            self.menu(query="Convert YAML to TOML", tags=["conversion"]),
            {"YAML to TOML": "text"},
        )

    def test_discovery_cannot_borrow_writer_or_other_profiles(self):
        with self.assertRaises(ValueError):
            build(self.writer, lookup_only=True, discover="related")
        for flag in (
            dict(writable=True),
            dict(snapshot=True),
            dict(clarify=True),
            dict(compact=True),
            dict(portable=True),
            dict(objectives=True),
        ):
            with self.assertRaises(ValueError):
                build(self.reader, lookup_only=True, discover="text", **flag)
        for bad in ("bad", "hybrid", "linked"):
            with self.assertRaises(ValueError):
                build(self.reader, lookup_only=True, discover=bad)
        with self.assertRaises(ValueError):
            discovery.discover(self.reader, discovery.Query(**ARGS), "text")

    def test_semantic_candidates_never_bypass_filters(self):
        class Fake:
            def embed(self, q):
                return q

            def score(self, q, p):
                return 0.8 if p.title == "Cherry layout" else 0.01

        self.reader.encoder = Fake()
        self.assertEqual(
            self.menu("hybrid", query="Something"), {"Cherry layout": "semantic"}
        )
        self.assertEqual(
            self.menu("linked", query="Something"),
            {"Cherry layout": "semantic", "Berry layout": "related"},
        )
        self.writer.append(self.far, Check(**OBS, target=1, result="failed"))
        self.assertEqual(self.menu("linked", query="Something"), {})

    async def test_stdio_privacy_and_output(self):
        before = self.writer.export()
        async with client(
            self.path,
            "--lookup-only",
            "--reviewed",
            "--discover",
            "related",
            include_catalog=True,
        ) as (sdk, _, catalog):
            self.assertEqual([tool.name for tool in catalog.tools], ["discover_topics"])
            self.assertTrue(catalog.tools[0].annotations.readOnlyHint)
            result = await sdk.call_tool("discover_topics", ARGS)
            self.assertFalse(result.isError)
            self.assertEqual(
                json.loads(result.content[0].text), result.structuredContent
            )
            self.assertEqual(
                set(result.structuredContent), {"trust", "status", "topics"}
            )
            menu = discovery.Menu.model_validate(result.structuredContent)
            self.assertEqual([t.via for t in menu.topics], ["text", "related"])
            for key in (self.start, self.far, "Hidden method", "Fixture source"):
                self.assertNotIn(key, str(result))
            for forbidden in (
                "lookup_experience",
                "record_validation",
                "get_experience",
                "contribute_experience",
            ):
                self.assertTrue((await sdk.call_tool(forbidden, {})).isError)
            for bad in (
                dict(query="session cookie"),
                dict(tags=[]),
                dict(environment={"name": BASE.name}),
                dict(extra="unexpected"),
            ):
                rejected = await sdk.call_tool("discover_topics", {**ARGS, **bad})
                self.assertTrue(rejected.isError)
                self.assertIsNone(rejected.structuredContent)
                self.assertNotIn("cookie", str(rejected))
            self.writer.append(self.far, Check(**OBS, target=1, result="failed"))
            refreshed = await sdk.call_tool("discover_topics", ARGS)
            self.assertEqual(len(refreshed.structuredContent["topics"]), 1)
        self.assertEqual(
            len(self.writer.get(self.start).events),
            len(next(r for r in before.records if r.id == self.start).events),
        )
