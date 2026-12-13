"""Client-only observation. Return a closed vocabulary and never the input."""

import json
import re
from dataclasses import dataclass
from typing import Literal

from .spec import Condition, Profile

MAX_TEXT = 8192
MAX_ROWS = 64
DELIMITERS = {"csv-comma": ",", "csv-semicolon": ";", "csv-tab": "\t"}
Task = Literal["table", "page", "margin", "case"]


@dataclass(frozen=True)
class Signal:
    profile: Profile | None = None
    condition: Condition | None = None
    stop: (
        Literal["unsupported", "ambiguous", "need-example", "invalid-example"] | None
    ) = None


def bounded(value):
    return type(value) is str and len(value) <= MAX_TEXT and "\x00" not in value


def pattern(separator):
    # A field is wholly quoted or entirely unquoted. Only doubled quotes escape.
    field = rf'(?:"(?:[^"]|"")*"|[^"\r\n{separator}]*)'
    return re.compile(rf"({field}){separator}({field})(?:\r\n|\n|\Z)")


ROWS = {profile: pattern(sep) for profile, sep in DELIMITERS.items()}


def cells(value, profile):
    """Recognize a bounded two-column dialect without trusting a header."""
    if not bounded(value) or not value or profile not in ROWS:
        raise ValueError("Unsupported table")
    pos = 0
    rows = []
    while pos < len(value):
        row = ROWS[profile].match(value, pos)
        if row is None or len(rows) >= MAX_ROWS:
            raise ValueError("Invalid table")
        pos = row.end()
        rows.append(row.groups())
    return rows


def table(value):
    found = []
    for profile in DELIMITERS:
        try:
            rows = cells(value, profile)
        except ValueError:
            continue
        fields = [field for row in rows for field in row]
        if any("\n" in s or "\r" in s for s in fields):
            condition = "embedded-newline"
        elif any(s.startswith('"') for s in fields):
            condition = "quoted-fields"
        else:
            condition = "plain-fields"
        found.append(Signal(profile, condition))
    if len(found) != 1:
        return Signal(stop="ambiguous" if found else "unsupported")
    return found[0]


def unique(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("Duplicate field")
    return value


def page(value):
    """Recognize a single page. No cursors, links, or further requests."""
    if not bounded(value):
        raise ValueError("Invalid input")
    try:
        data = json.loads(value, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        raise ValueError("Invalid page") from None
    if type(data) is not dict or len(data) != 1:
        raise ValueError("Expected one envelope")
    field, rows = next(iter(data.items()))
    if field == "data" and type(rows) is dict and set(rows) == {"items"}:
        rows = rows["items"]
    elif field not in ("entries", "results"):
        raise ValueError("Unknown envelope")
    if (
        type(rows) is not list
        or len(rows) > MAX_ROWS
        or any(
            type(r) is not dict
            or set(r) != {"id"}
            or type(r["id"]) is not int
            or not 0 <= r["id"] <= 2**53 - 1
            for r in rows
        )
    ):
        raise ValueError("Unsupported item")
    return "json-" + field, rows


def valid_input(task, value):
    if task == "case":
        return (
            type(value) is tuple and len(value) == 2 and all(bounded(v) for v in value)
        )
    return task in ("margin", "table", "page") and bounded(value)


def infer(task: Task, value, example=None) -> Signal:
    """Structural facts come from the input. Intent comes from a trusted example."""
    if not valid_input(task, value):
        return Signal(stop="unsupported")
    if task == "table":
        return table(value)
    if task == "page":
        try:
            profile, rows = page(value)
        except ValueError:
            return Signal(stop="unsupported")
        return Signal(profile, None if rows else "empty-page")
    if example is None:
        return Signal(stop="need-example")
    if (
        type(example) is not tuple
        or len(example) != 2
        or not valid_input(task, example[0])
    ):
        return Signal(stop="invalid-example")
    raw, expected = example
    if task == "margin" and bounded(expected):
        choices = {"leading-space": raw.lstrip(), "trailing-space": raw.rstrip()}
    elif task == "case" and type(expected) is bool:
        left, right = raw
        choices = {
            "case-sensitive": left == right,
            "case-insensitive": left.casefold() == right.casefold(),
        }
    else:
        return Signal(stop="invalid-example")
    matches = [label for label, result in choices.items() if result == expected]
    if len(matches) != 1:
        return Signal(stop="ambiguous" if matches else "invalid-example")
    return Signal(condition=matches[0])
