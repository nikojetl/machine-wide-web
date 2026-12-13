"""Shared counters for local MCP measurements. These are payload sizes, not model usage."""

import json
from statistics import median
from time import perf_counter_ns
from unittest.mock import patch

from aen.stdio_client import client as client


class Calls:
    def __init__(self, session):
        self.session = session
        self.lines = []

    async def call(self, name, **arguments):
        start = perf_counter_ns()
        r = await self.session.call_tool(name, arguments)
        elapsed = (perf_counter_ns() - start) / 1e6
        if r.isError:
            raise ValueError("Unexpected rejection of synthetic call " + name)
        self.lines.append((name, arguments, r.content[0].text, elapsed))
        return r.structuredContent

    def counts(self, enc):
        requests = [
            json.dumps(dict(name=n, arguments=a), separators=(",", ":"))
            for n, a, _, _ in self.lines
        ]
        replies = [text for _, _, text, _ in self.lines]

        def sizes(values):
            return dict(
                bytes=sum(len(v.encode()) for v in values),
                tokens=sum(len(enc.encode_ordinary(v)) for v in values)
                if enc
                else None,
            )

        return dict(
            calls=len(self.lines),
            requests=sizes(requests),
            replies=sizes(replies),
            median_ms=round(median(x[3] for x in self.lines), 4)
            if self.lines
            else None,
        )


def tokenizer():
    try:
        import tiktoken
    except ImportError:
        raise SystemExit(
            "Run ./run setup --evaluation to install the optional tokenizer"
        )
    # A missing or corrupt vocabulary must never cause a network request during evaluation.
    with patch(
        "tiktoken.load.read_file",
        side_effect=SystemExit("Run ./run setup --evaluation to cache the vocabulary"),
    ):
        return tiktoken.get_encoding("o200k_base")


def encode_json(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def catalog_size(tools, enc):
    data = encode_json(tools.model_dump(mode="json", exclude_none=True, by_alias=True))
    return dict(
        bytes=len(data.encode()), tokens=len(enc.encode_ordinary(data)) if enc else None
    )
