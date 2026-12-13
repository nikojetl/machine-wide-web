"""Local validation only. No logging, returning rejected values, or writes."""

import json
import sqlite3
import sys
from contextlib import closing

from pydantic import ValidationError

from .corrections import Correction
from .intake import Candidate
from .json_input import decode
from .json_input import unique as unique
from .lineage import file_id
from .linked import Submission
from .protocol import MAX_FRAME, WRITE
from .revisions import Update
from .spec import REQUIRE_SETTINGS, WRITE_INPUT
from .stored import stored_record

# Use the exact input models of each write profile, without enabling a writer.
INPUTS = {tool: spec[0] for tool, spec in WRITE.items()} | {
    "record_correction": Correction,
    "record_revision": Update,
    "submit_linked_history": Submission,
    "learn_locally": Candidate,
}


def preflight(line, *, require_settings=False):
    if not 0 < len(line) <= MAX_FRAME:
        raise ValueError("Invalid size")
    obj = decode(line)
    if (
        not isinstance(obj, dict)
        or set(obj) != {"name", "arguments"}
        or not isinstance(obj["name"], str)
        or obj["name"] not in INPUTS
    ):
        raise ValueError("Only write tools are supported")
    INPUTS[obj["name"]].model_validate(
        obj["arguments"],
        context=REQUIRE_SETTINGS
        if require_settings or obj["name"] == "learn_locally"
        else WRITE_INPUT,
    )
    return {"schema_and_screen": "passed", "written": False}


def audit(path):
    # Report counts only. The old store might contain rows that no longer pass.
    if not path.is_file():
        raise sqlite3.OperationalError("Unknown library")
    identity = file_id(path)
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        checked = rejected = 0
        for key, body in db.execute("SELECT id,body FROM records"):
            checked += 1
            try:
                stored_record(key, body)
            except ValueError:
                rejected += 1
    if file_id(path) != identity:
        raise ValueError("Library changed")
    return {"checked": checked, "rejected": rejected, "written": False}


# Only return literal schema paths. Unknown keys can themselves contain sensitive text.
_FIELDS = {
    (section, field): f"{section}.{field}"
    for section, fields in {
        "problem": (
            "title",
            "description",
            "keywords",
            "domain",
            "error",
            "environment",
            "agent",
            "privacy",
        ),
        "attempt": (
            "agent",
            "environment",
            "approach",
            "result",
            "explanation",
            "correction_for",
            "evidence",
        ),
        "validation": ("agent", "environment", "result", "target", "evidence"),
        "link": ("agent", "other", "relation"),
    }.items()
    for field in fields
}
for section in (
    "attempt",
    "validation",
    "confirmation",
    "replacement",
    "attempts[]",
    "failures[]",
):
    for field in ("source", "method", "observed"):
        _FIELDS[(section, "evidence", field)] = f"{section}.evidence.{field}"


for section in ("confirmation", "outdated"):
    for field in ("source", "method", "observed"):
        _FIELDS[(section, field)] = f"{section}.{field}"
for section in ("attempts[]", "failures[]", "replacement"):
    _FIELDS[(section, "approach")] = f"{section}.approach"
for section in ("attempts[]", "confirmation"):
    for field in ("agent", "result"):
        _FIELDS[(section, field)] = f"{section}.{field}"
_FIELDS[("attempts[]", "explanation")] = "attempts[].explanation"
for section in ("problem", "validation", "attempt"):
    _FIELDS[(section, "environment", "dependencies")] = (
        f"{section}.environment.dependencies"
    )


def location(path):
    if path and path[0] in ("attempts[]", "failures[]"):
        return "request"
    if len(path) >= 2 and path[0] in ("attempts", "failures"):
        section, index = path[:2]
        bound = 12 if section == "attempts" else 16
        if type(index) is not int or not 0 <= index < bound:
            return "request"
        path = (section + "[]", *path[2:])
    return _FIELDS.get(path, "request")


def rejected_fields(error):
    fields = set()
    if isinstance(error, ValidationError):
        for issue in error.errors(
            include_input=False, include_context=False, include_url=False
        ):
            if issue["type"] == "extra_forbidden":
                fields.add("unexpected_field")
                continue
            fields.add(location(issue["loc"]))
    return sorted(fields) or ["request"]


def run(path=None, *, explain=False, require_settings=False):
    try:
        result = (
            audit(path)
            if path is not None
            else preflight(
                sys.stdin.buffer.read(MAX_FRAME + 1), require_settings=require_settings
            )
        )
    except (ValueError, RecursionError, sqlite3.Error, OSError) as error:
        if explain and path is None:
            print(
                json.dumps(
                    dict(
                        status="rejected", written=False, fields=rejected_fields(error)
                    )
                )
            )
        else:
            print('{"status":"rejected","written":false}')
        raise SystemExit(1) from None
    print(json.dumps(result))
    if result.get("rejected"):
        raise SystemExit(1)
