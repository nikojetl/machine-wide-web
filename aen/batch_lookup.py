"""Small read-only client. Validate all requests before opening a local MCP session."""

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

from .clarify import Answer as Choices
from .clarify import BatchAnswer as BatchChoices
from .compact import BATCH_LIMIT, Answer, Batch, BatchAnswer, distinct
from .json_input import decode
from .protocol import MAX_FRAME
from .stdio_client import client

LIMIT = BATCH_LIMIT


def parse(raw):
    if not 0 < len(raw) <= MAX_FRAME:
        raise ValueError("Invalid size")
    data = decode(raw)
    if type(data) is not list or not 1 <= len(data) <= LIMIT:
        raise ValueError("Expected a bounded list")
    return Batch(queries=data).model_dump(exclude_none=True, exclude_unset=True)[
        "queries"
    ]


async def grouped(call, queries, *, clarify=False):
    """Use one request and expand exact duplicates locally. No state survives."""
    unique, positions = distinct(Batch(queries=queries).queries)
    args = [item.model_dump(exclude_none=True, exclude_unset=True) for item in unique]
    result = await call("lookup_experiences", queries=args)
    rows = (BatchChoices if clarify else BatchAnswer).model_validate(result).results
    if len(rows) != len(unique):
        raise ValueError("Incomplete batch")
    return [rows[i].model_dump(exclude_none=True) for i in positions]


async def lookup(path, raw, *, cautious=False, clarify=False, snapshot=False):
    queries = parse(raw)
    if not path.is_file():
        raise ValueError("Choose an existing library")
    answers = []
    async with client(
        path.resolve(),
        "--lookup-only",
        "--reviewed",
        *(["--cautious"] if cautious else []),
        *(["--clarify"] if clarify else []),
        *(["--snapshot"] if snapshot else []),
        include_catalog=True,
    ) as (sdk, _, catalog):
        tool_name = "lookup_experiences" if snapshot else "lookup_experience"
        if [tool.name for tool in catalog.tools] != [tool_name]:
            raise ValueError("Wrong profile")

        async def call(name, **args):
            result = await sdk.call_tool(name, args)
            if result.isError:
                raise ValueError("Rejected lookup")
            return result.structuredContent

        if snapshot:
            return await grouped(call, queries, clarify=clarify)
        for args in queries:
            answers.append(
                (Choices if clarify else Answer)
                .model_validate(await call(tool_name, **args))
                .model_dump(exclude_none=True)
            )
    return answers


def main():
    parser = argparse.ArgumentParser(
        description="Read 1 to 8 versioned lookup objects as a JSON array on stdin."
    )
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument(
        "--cautious",
        action="store_true",
        help="Require stronger text overlap and explicit direction on tagged conversions",
    )
    parser.add_argument(
        "--clarify",
        action="store_true",
        help="Allow title-only clarification on tagged misses",
    )
    parser.add_argument(
        "--snapshot",
        action="store_true",
        help="One MCP call and read snapshot for all queries",
    )
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)
    try:
        raw = sys.stdin.buffer.read(MAX_FRAME + 1)
        result = asyncio.run(
            lookup(
                args.db,
                raw,
                cautious=args.cautious,
                clarify=args.clarify,
                snapshot=args.snapshot,
            )
        )
    except Exception:
        # Never print the submitted query, database path or a partial answer.
        raise SystemExit(
            "Lookup rejected. Check the library, request shape and versioned environment."
        ) from None
    print(json.dumps(result, separators=(",", ":")))


if __name__ == "__main__":
    main()
