"""Shared strict decoder for host-controlled JSON boundaries."""

import json
import math


def unique(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError("Duplicate field")
    return obj


def invalid_constant(_):
    raise ValueError("Non-finite number")


def finite_number(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Non-finite number")
    return number


def check_depth(text):
    # Limit containers before allocating a deep tree, independent of Python version.
    quoted = escaped = False
    depth = 0
    for char in text:
        if escaped:
            escaped = False
        elif quoted and char == "\\":
            escaped = True
        elif char == '"':
            quoted = not quoted
        elif not quoted:
            if char in "[{":
                depth += 1
                if depth > 48:
                    raise ValueError("Request nested too deeply")
            elif char in "]}":
                depth -= 1


def decode(raw):
    try:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        if not isinstance(raw, str):
            raise ValueError("Expected JSON text")
        check_depth(raw)
        return json.loads(
            raw,
            object_pairs_hook=unique,
            parse_constant=invalid_constant,
            parse_float=finite_number,
        )
    except RecursionError:
        raise ValueError("Request nested too deeply") from None
