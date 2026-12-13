"""Seven history events over real MCP and scoped reads on a disposable synthetic library."""

import argparse
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from aen.fixtures import API, observe
from aen.spec import Agent, Check, Evidence
from evaluation.traffic import Calls, client


def require(value):
    if not value:
        raise ValueError("The local check disagreed with the expected history")


def payload(model):
    data = model.model_dump(mode="json", exclude_none=True)
    if "agent" in data:
        data["agent"] = model.agent.for_write()
    return data


def select(hit, key, version, seq, option):
    """Only recognize the exact local fixture. Never interpret a stored expression."""
    require(hit.get("trust") == "untrusted" and hit.get("id") == key)
    if seq is None:
        require(
            hit.get("status") == "withheld"
            and not hit.get("approach")
            and not hit.get("seq")
        )
        return None
    env = API.env(version)
    expected = [env.name, version, env.os] + [
        d.name + "@" + d.version for d in env.dependencies
    ]
    require(
        hit.get("scope") == expected
        and hit.get("seq") == seq
        and hit.get("approach") == API.options[option]
    )
    return option


async def challenge_version(path, w, key):
    """The host knows the method and controls both generated tests."""
    async with client(path, "--compact", "--reviewed") as (reader, _):
        r = Calls(reader)

        async def lookup(version):
            return await r.call(
                "lookup_experience",
                query=API.title,
                environment=payload(API.env(version)),
            )

        select(await lookup("2.0"), key, "2.0", 6, 2)
        evidence = await r.call("get_attempt_evidence", id=key, seq=6)
        require(
            evidence["attempt"]["data"]["correction_for"] == 2
            and not evidence.get("next_offset")
        )
        for event, field in [(8, "items"), (9, "entries")]:
            generated = {"data": {field: [{"id": 42}]}}
            try:
                observed = generated["data"]["items"][0]["id"]
            except KeyError:
                observed = None
            require(observed == (42 if event == 8 else None))
            check = Check(
                agent=Agent(client="Fixture challenger", model=None, effort=None),
                environment=API.env("2.0"),
                target=6,
                result="passed" if observed == 42 else "failed",
                evidence=Evidence(
                    method="Compare first catalog ID",
                    source="Generated " + field + " list",
                    observed="Found ID 42"
                    if observed == 42
                    else "The items field was missing",
                ),
            )
            receipt = await w.call(
                "record_validation", id=key, validation=payload(check)
            )
            require(receipt["seq"] == event)
            if event == 8:
                select(await lookup("2.0"), key, "2.0", 6, 2)
        blocked = await lookup("2.0")
        require(
            blocked["id"] == key
            and blocked["trust"] == "untrusted"
            and not blocked.get("approach")
            and not blocked.get("seq")
        )
        select(await lookup("1.0"), key, "1.0", 2, 1)
        select(await lookup("3.0"), key, "3.0", None, None)
        page = await r.call("get_attempt_evidence", id=key, seq=6)
        require(
            [(x["seq"], x["data"]["result"]) for x in page["checks"]]
            == [(9, "failed"), (8, "passed"), (7, "passed")]
        )
        return dict(
            target=6,
            fresh_id=42,
            contradiction=9,
            after={"1.0": 2, "2.0": "withheld", "3.0": "withheld"},
            reader=r.counts(None),
        )


async def replay(challenge=False):
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "history.sqlite"
        async with client(path, "--write", "--require-settings") as (writer, _):
            w = Calls(writer)
            key = (
                await w.call("contribute_experience", problem=payload(API.problem()))
            )["id"]

            async def attempt(seq, option, variant=0, corrects=None):
                ok, data = observe(
                    API,
                    option,
                    "C" if variant else "A",
                    f"{1 + variant}.0",
                    variant,
                    correction=corrects,
                )
                require(ok == (seq in (2, 6)))
                result = await w.call("record_attempt", id=key, attempt=payload(data))
                require(result["seq"] == seq)

            await attempt(1, 0)
            await attempt(2, 1)
            async with client(path, "--compact", "--reviewed") as (reader, _):
                r = Calls(reader)

                async def read(version, seq=None, option=None):
                    hit = await r.call(
                        "lookup_experience",
                        query=API.title,
                        environment=payload(API.env(version)),
                    )
                    return select(hit, key, version, seq, option)

                async def check(option, variant, target, seq):
                    ok, data = observe(
                        API,
                        option,
                        "C" if seq == 4 else "B",
                        f"{1 + variant}.0",
                        variant,
                        target=target,
                    )
                    require(ok == (seq != 4))
                    tool = "record_validation" if ok else "report_outdated_solution"
                    result = await w.call(tool, id=key, validation=payload(data))
                    require(result["seq"] == seq)

                old = await read("1.0", 2, 1)
                await check(old, 0, 2, 3)
                await read("2.0")
                # Explicit regression experiment on the *old* method in the isolated fixture.
                await check(old, 1, 2, 4)
                await attempt(5, 0, 1)
                await attempt(6, 2, 1, 2)
                new = await read("2.0", 6, 2)
                await check(new, 1, 6, 7)
                await read("1.0", 2, 1)
                await read("2.0", 6, 2)
                await read("3.0")
                for seq, checks in [
                    (2, [(4, "outdated"), (3, "passed")]),
                    (6, [(7, "passed")]),
                ]:
                    page = await r.call("get_attempt_evidence", id=key, seq=seq)
                    require(
                        page["attempt"]["seq"] == seq
                        and page["trust"] == "untrusted"
                        and not page.get("next_offset")
                    )
                    require(
                        [(e["seq"], e["data"]["result"]) for e in page["checks"]]
                        == checks
                    )
                    require(all(e["data"]["target"] == seq for e in page["checks"]))
                    if seq == 6:
                        require(page["attempt"]["data"]["correction_for"] == 2)
                extra = await challenge_version(path, w, key) if challenge else None
                return dict(
                    **({"challenge": extra} if extra else {}),
                    synthetic=True,
                    operators=1,
                    model_usage=None,
                    events=9 if challenge else 7,
                    before_correction={"2.0": "withheld"},
                    after={"1.0": 2, "2.0": 6, "3.0": "withheld"},
                    writer=w.counts(None),
                    reader=r.counts(None),
                )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "--challenge",
        action="store_true",
        help="Follow the seven events with a fresh test and a contradiction.",
    )
    print(json.dumps(asyncio.run(replay(cli.parse_args().challenge)), indent=2))
