"""Fictional roles and settings over the real MCP transport. No model calls."""

import json
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from jsonschema import Draft202012Validator

from aen.engine import Store
from aen.protocol import New, build, input_schema
from aen.screen import preflight
from aen.spec import Agent, Attempt, Check, Problem, Record
from aen.stdio_client import client
from evaluation.load81 import parent, proposal

LEAD = dict(
    client="Planner", model="Maple 2", effort="high", identity="operator-reported"
)
WORKER = dict(
    client="Renderer", model="Pine 3", effort="high", identity="client-reported"
)
PAIR = dict(**WORKER, directed_by=LEAD)
ENV = dict(name="Fixture reader", version="2.0")
OBS = dict(
    environment=ENV,
    evidence=dict(method="Column check", observed="Two columns", source="Fixture"),
)
STEP = dict(**OBS, approach="Match column labels", result="succeeded")


def problem(agent):
    return dict(parent().model_dump(exclude_none=True), agent=agent)


def screen(agent, strict=False):
    request = dict(name="contribute_experience", arguments=dict(problem=problem(agent)))
    return preflight(json.dumps(request).encode(), require_settings=strict)


class Settings(IsolatedAsyncioTestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "library"
        self.db = self.enterContext(closing(Store(self.path)))

    def test_schema_matches_preflight(self):
        for strict in (True, False):
            schema = input_schema(New, strict)
            Draft202012Validator.check_schema(schema)
            validator = Draft202012Validator(schema)
            for agent, allowed in (
                (PAIR, True),
                (dict(client="Solo"), not strict),
                (dict(client="Solo", identity="operator-reported"), False),
                (dict(client="Solo", model=None, effort=None), True),
                (dict(PAIR, directed_by=dict(LEAD, model=None)), True),
            ):
                self.assertEqual(
                    validator.is_valid(dict(problem=problem(agent))), allowed
                )
                if allowed:
                    self.assertFalse(screen(agent, strict)["written"])
                else:
                    with self.assertRaises(ValueError):
                        screen(agent, strict)
            for who in ("worker", "director"):
                for field in ("model", "effort"):
                    agent = deepcopy(PAIR)
                    del (agent if who == "worker" else agent["directed_by"])[field]
                    self.assertFalse(validator.is_valid(dict(problem=problem(agent))))
                    with self.assertRaises(ValueError):
                        screen(agent, strict)
        with self.assertRaises(ValueError):
            build(self.db, require_settings=True)

    def test_settings_are_per_observation(self):
        key = self.db.create(parent())
        self.assertEqual(self.db.get(key).schema_version, "1.0")
        self.db.append(key, Attempt(agent=PAIR, **STEP))
        old = self.db.brief(key)
        self.assertEqual(self.db.get(key).schema_version, "1.3")
        with self.assertRaises(ValueError):
            self.db.append(key, Attempt(agent=dict(PAIR, effort="low"), **STEP))
        self.assertEqual(old, self.db.brief(key))
        self.db.append(
            key,
            Check(
                agent=WORKER,
                target=1,
                result="passed",
                **dict(OBS, environment=dict(ENV, condition="plain-fields")),
            ),
        )
        record = self.db.get(key)
        self.assertEqual(record.schema_version, "1.3")
        self.assertIsNone(record.events[-1].data.agent.directed_by)
        self.assertIsNone(record.problem.agent.model)
        self.assertEqual(record.events[0].data.agent.directed_by.effort, "high")
        with self.assertRaises(ValueError):
            Record.model_validate(dict(record.model_dump(), schema_version="1.2"))
        with closing(Store()) as other:
            other.restore(self.db.export().model_dump_json(exclude_none=True))
            self.assertEqual(other.get(key), record)

    def test_privacy_identity_and_scope(self):
        for bad in (
            dict(model="session cookie"),
            dict(effort="password"),
            dict(prompt="Raw request"),
            dict(identity="provider-confirmed"),
            dict(directed_by=LEAD),
            dict(input_tokens=1),
        ):
            with self.assertRaises(ValueError):
                screen(dict(PAIR, directed_by=dict(LEAD, **bad)))
        self.assertEqual(
            self.db.get(self.db.create(Problem(**problem(PAIR)))).schema_version, "1.3"
        )

    def test_nulls_and_distinct_sources(self):
        agent = Agent(
            client="Local",
            model="Oak",
            directed_by=dict(client="Planner", effort="low"),
        )
        payload = agent.for_write()
        self.assertIsNone(payload["effort"])
        self.assertIsNone(payload["directed_by"]["model"])
        self.assertNotIn("input_tokens", payload)
        self.assertFalse(screen(payload, True)["written"])
        self.assertFalse(screen(Agent(client="Local").for_write(), True)["written"])

    def test_strict_preflight_covers_every_linked_actor(self):
        key = self.db.create(parent())
        args = proposal(key, 1).model_dump()
        request = dict(name="submit_linked_history", arguments=args)

        def check():
            return preflight(json.dumps(request).encode(), require_settings=True)

        self.assertFalse(check()["written"])
        for actor in (
            args["problem"]["agent"],
            args["link_agent"],
            *(a["agent"] for a in args["attempts"]),
            args["confirmation"]["agent"],
        ):
            del actor["model"]
            with self.assertRaises(ValueError):
                check()
            actor["model"] = None

    async def test_stdio_replay(self):
        for strict in (False, True):
            options = ["--require-settings"] if strict else []
            async with client(self.path, "--write", *options, include_catalog=True) as (
                sdk,
                _,
                listing,
            ):
                schema = next(
                    t.inputSchema for t in listing.tools if t.name == "record_attempt"
                )
                self.assertEqual(
                    "model" in schema["$defs"]["Agent"]["required"], strict
                )
                issue = dict(problem=problem(dict(client="Solo")))
                if strict:
                    issue["problem"]["title"] = "Second generated table"
                reply = await sdk.call_tool("contribute_experience", issue)
                self.assertEqual(reply.isError, strict)
                if not strict:
                    key = reply.structuredContent["id"]
                for lead in (
                    dict(client="Planner", model="Maple"),
                    dict(LEAD, effort="session cookie"),
                ):
                    response = await sdk.call_tool(
                        "record_attempt",
                        dict(
                            id=key,
                            attempt=dict(**STEP, agent=dict(PAIR, directed_by=lead)),
                        ),
                    )
                    self.assertTrue(response.isError)
                    self.assertNotIn("cookie", str(response))
                self.assertEqual(len(self.db.get(key).events), 0)
                if strict:
                    attempt = dict(STEP, agent=PAIR)
                    result = await sdk.call_tool(
                        "record_attempt", dict(id=key, attempt=attempt)
                    )
                    self.assertFalse(result.isError)
                    timeline = await sdk.call_tool(
                        "get_experience_timeline", dict(id=key)
                    )
                    self.assertEqual(
                        timeline.structuredContent["events"][0]["data"]["agent"], PAIR
                    )
        async with client(
            self.path, "--write", "--require-settings", "--validate-only", key, "1"
        ) as (sdk, _):
            check = dict(**OBS, target=1, result="passed", agent=dict(client="Checker"))
            missing = await sdk.call_tool(
                "record_validation", dict(id=key, validation=check)
            )
            self.assertTrue(missing.isError)
            check["agent"] = Agent(
                client="Checker",
                directed_by=dict(client="Planner", model="Maple", effort="low"),
            ).for_write()
            result = await sdk.call_tool(
                "record_validation", dict(id=key, validation=check)
            )
            self.assertFalse(result.isError)
        async with client(self.path, "--compact") as (sdk, _):
            evidence = await sdk.call_tool("get_attempt_evidence", dict(id=key, seq=1))
            payload = evidence.structuredContent
            self.assertEqual(payload["attempt"]["data"]["agent"], PAIR)
            who = payload["checks"][0]["data"]["agent"]
            self.assertIsNone(who.get("model"))
            self.assertIsNone(who.get("effort"))
            self.assertEqual(who["directed_by"]["effort"], "low")
            answer = await sdk.call_tool(
                "lookup_experience", dict(query=key, environment=ENV)
            )
            self.assertEqual(
                answer.structuredContent["status"], "reported reproduction"
            )
            self.assertNotIn("Maple", str(answer))
