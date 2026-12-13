"""Screened portable exports. Never edit or resequence the source history."""

import hashlib
import re
from contextlib import closing

from . import lineage
from .engine import Store
from .json_input import decode
from .operations import inspect, require
from .spec import Link
from .stored import stored_record

MAX_BYTES = 16_000_000
MAX_RECORDS = 10_000


def valid_id(key):
    return isinstance(key, str) and re.fullmatch("exp_[0-9a-f]{16}", key)


def omitted_links(key, body):
    # Screen no user text into the output. Extract only structural references
    # so an unsafe observation can be omitted without validating its prose.
    row = decode(body)
    require(
        isinstance(row, dict)
        and row.get("id") == key
        and isinstance(row.get("events"), list),
        "invalid_history",
    )
    for event in row["events"]:
        data = event.get("data") if isinstance(event, dict) else None
        require(
            isinstance(data, dict)
            and data.get("kind") in ("attempt", "validation", "link"),
            "invalid_history",
        )
        if data["kind"] == "link":
            require(
                valid_id(data.get("other"))
                and data.get("relation") in ("related", "supersedes"),
                "invalid_link",
            )
            yield data["other"], data["relation"]


def assemble(db, exclude):
    require(
        all(valid_id(k) for k in exclude) and len(set(exclude)) == len(exclude),
        "invalid_selection",
    )
    omitted = set(exclude)
    seen = set()
    edges = set()
    boundary = set()
    linked = set()
    count = 0
    raw = bytearray(b'{"format":"aen-1","records":[')
    for key, body in db.execute("SELECT id,body FROM records ORDER BY rowid"):
        require(valid_id(key) and key not in seen, "invalid_history")
        seen.add(key)
        if key in omitted:
            links = omitted_links(key, body)
        else:
            count += 1
            require(count <= MAX_RECORDS, "portable_limit")
            record = stored_record(key, body)
            if count > 1:
                raw.extend(b",")
            item = record.model_dump_json(exclude_none=True).encode()
            require(len(raw) + len(item) + 2 <= MAX_BYTES, "portable_limit")
            raw.extend(item)
            links = (
                (e.data.other, e.data.relation)
                for e in record.events
                if isinstance(e.data, Link)
            )
        for other, relation in links:
            linked.add(other)
            if relation == "supersedes":
                edges.add((other, key))
            if (key in omitted) != (other in omitted):
                boundary.add(other if key in omitted else key)
    require(omitted <= seen and linked <= seen, "unknown_history")
    require(
        edges == set(db.execute("SELECT old,new FROM replacements")),
        "invalid_replacements",
    )
    raw.extend(b"]}")
    return bytes(raw), count, sorted(boundary)


def export_file(source, destination=None, exclude=(), expected=None):
    identity = lineage.file_id(source)
    with closing(Store(source, readonly=True)) as store, store.snapshot():
        raw, count, boundary = assemble(store.db, exclude)
    if boundary:
        require(destination is None, "linked_selection")
        return dict(
            status="blocked",
            reason="linked_selection",
            additional_count=len(boundary),
            additional_ids=boundary[:12],
        )
    digest = hashlib.sha256(raw).hexdigest()
    require(expected is None or digest == expected, "preview_changed")
    # Rehearse actual import, including the standard downgrade of execution labels.
    with closing(Store()) as restored:
        restored.restore(raw)
        report = inspect(restored.db)
        require(report["records"] == count, "invalid_restore")
    require(identity == lineage.file_id(source), "library_changed")
    if destination is not None:
        with lineage.staging(destination, source) as stage:
            require(stage.write_bytes(raw) == len(raw), "incomplete_file")
            require(
                stage.read_bytes() == raw and identity == lineage.file_id(source),
                "verification_failed",
            )
            lineage.publish(stage, destination, source)
    return dict(
        status="saved" if destination else "ready",
        records=count,
        events=report["events"],
        excluded=len(exclude),
        bytes=len(raw),
        sha256=digest,
    )
