"""Open the bundled local MCP server. Host code alone selects the startup options."""

from contextlib import asynccontextmanager
from pathlib import Path
from time import perf_counter_ns

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


@asynccontextmanager
async def client(path, flag, *options, include_catalog=False):
    params = StdioServerParameters(
        command=str(Path(__file__).resolve().parents[1] / "run"),
        args=["mcp", "--db", str(path), flag, *options],
    )
    start = perf_counter_ns()
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        await session.initialize()
        catalog = await session.list_tools()
        startup = (perf_counter_ns() - start) / 1e6
        yield (session, startup, catalog) if include_catalog else (session, startup)
