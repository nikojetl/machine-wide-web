import tomllib
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from aen.protocol import READ, WRITE


class ProtocolTests(IsolatedAsyncioTestCase):
    async def test_stdio(self):
        with TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "test.sqlite")
            for writable in (True, False):
                params = StdioServerParameters(
                    command=str(Path("run").resolve()),
                    args=["mcp", "--db", path] + (["--write"] if writable else []),
                )
                async with (
                    stdio_client(params) as streams,
                    ClientSession(*streams) as s,
                ):
                    hello = await s.initialize()
                    self.assertEqual(hello.serverInfo.name, "machine-wide-web")
                    self.assertEqual(
                        hello.serverInfo.version,
                        tomllib.loads(Path("pyproject.toml").read_text())["project"][
                            "version"
                        ],
                    )
                    tools = (await s.list_tools()).tools
                    self.assertEqual(
                        {t.name for t in tools}, set(READ | WRITE if writable else READ)
                    )
                    self.assertTrue(all(t.outputSchema for t in tools))

                    async def call(tool, **kwargs):
                        result = await s.call_tool(tool, kwargs)
                        self.assertFalse(result.isError, tool)
                        return result.structuredContent

                    self.assertEqual(
                        (await call("get_network_capabilities"))["writable"], writable
                    )
                    base = dict(
                        agent=dict(client="Sample"),
                        environment=dict(name="Parser", version="1"),
                    )
                    p = dict(
                        **base,
                        title="Missing column",
                        description="Unexpected header",
                        keywords=["CSV"],
                        domain="data",
                        privacy="synthetic",
                    )
                    unsafe = await s.call_tool(
                        "contribute_experience",
                        {"problem": dict(p, title="password: fictitious")},
                    )
                    self.assertTrue(unsafe.isError)
                    self.assertNotIn("fictitious", str(unsafe))
                    if writable:
                        key = (await call("contribute_experience", problem=p))["id"]
                        other = (
                            await call(
                                "contribute_experience",
                                problem=dict(p, title="Header mismatch"),
                            )
                        )["id"]
                        evidence = dict(
                            method="parse",
                            observed="Two columns",
                            source="test fixture",
                        )
                        attempt = dict(
                            **base,
                            approach="Read header",
                            result="succeeded",
                            evidence=evidence,
                        )
                        self.assertEqual(
                            (await call("record_attempt", id=key, attempt=attempt))[
                                "seq"
                            ],
                            1,
                        )
                        check = dict(
                            **base, target=1, result="passed", evidence=evidence
                        )
                        await call("record_validation", id=key, validation=check)
                        self.assertEqual(
                            (await call("get_experience", id=key))["summary"]["status"],
                            "reported reproduction",
                        )
                        await call(
                            "report_outdated_solution",
                            id=key,
                            validation=dict(check, result="outdated"),
                        )
                        await call(
                            "link_experiences",
                            id=key,
                            link=dict(
                                agent=base["agent"], other=other, relation="related"
                            ),
                        )
                    else:
                        self.assertTrue(
                            (
                                await s.call_tool(
                                    "contribute_experience", {"problem": p}
                                )
                            ).isError
                        )
                    self.assertEqual(
                        len((await call("search_experiences", query="csv"))["matches"]),
                        2,
                    )
                    self.assertIsNone(
                        (await call("get_experience", id=key, detail="full"))[
                            "summary"
                        ]["solution"]
                    )
                    self.assertEqual(
                        (await call("get_experience_timeline", id=key, limit=2))[
                            "next_offset"
                        ],
                        2,
                    )
