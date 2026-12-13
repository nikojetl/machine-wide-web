"""Rebuild a private library from screened whole histories, never in place."""

import argparse
import hashlib
import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path

from . import lineage, storage
from .engine import Store
from .exporting import MAX_BYTES, MAX_RECORDS, assemble, omitted_links, valid_id
from .operations import Invalid, doctor, inspect, require
from .stored import stored_record


def selection(db, requested):
    """Keep entire connected components, including both ends of supersession."""
    require(
        len(requested) <= MAX_RECORDS and all(valid_id(key) for key in requested),
        "invalid_selection",
    )
    manual = set(requested)
    require(len(manual) == len(requested), "invalid_selection")
    # Bound even rejected source histories. No unbounded graph or text dump.
    count, size = db.execute(
        "SELECT count(*),coalesce(sum(length(CAST(body AS BLOB))),0) FROM records"
    ).fetchone()
    require(count <= MAX_RECORDS and size <= MAX_BYTES, "source_limit")
    neighbors = defaultdict(set)
    rejected, known = set(), set()
    for key, body in db.execute("SELECT id,body FROM records"):
        require(valid_id(key) and key not in known, "invalid_history")
        known.add(key)
        for other, _ in omitted_links(key, body):
            neighbors[key].add(other)
            neighbors[other].add(key)
        try:
            stored_record(key, body)
        except ValueError:
            rejected.add(key)
    require(manual <= known and neighbors.keys() <= known, "unknown_history")
    excluded = rejected | manual
    require(excluded, "no_exclusions")
    pending = list(excluded)
    while pending:
        for other in neighbors[pending.pop()]:
            if other not in excluded:
                pending.append(other)
                excluded.add(other)
    require(excluded != known, "no_survivors")
    raw, kept, boundary = assemble(db, sorted(excluded))
    require(not boundary and kept == len(known - excluded), "linked_selection")
    has_reviews = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='reviews'"
    ).fetchone()
    report = dict(
        reviews_not_copied=db.execute("SELECT count(*) FROM reviews").fetchone()[0]
        if has_reviews
        else 0,
        records=kept,
        rejected=len(rejected),
        requested=len(manual - rejected),
        linked=len(excluded - rejected - manual),
        excluded=len(excluded),
        tracked_source=lineage.tracked(db),
    )
    # Bind approval to the selected output and groups, never to rejected prose.
    plan = json.dumps(
        [report, sorted(rejected), sorted(manual), sorted(excluded)],
        separators=(",", ":"),
        sort_keys=True,
    ).encode()
    return (
        raw,
        report,
        hashlib.sha256(b"mww-recovery-1\0" + plan + b"\0" + raw).hexdigest(),
    )


def recover(source, requested=(), destination=None, confirmation=None):
    require((destination is None) == (confirmation is None), "confirmation_required")
    if destination is not None:
        require(
            destination.resolve() != Path("data.nosync/demo.sqlite").resolve(),
            "reserved_destination",
        )
        lineage.validate_destination(destination, source)
    with closing(Store(source, readonly=True)) as reader:
        version = reader.db.execute("PRAGMA data_version").fetchone()
        with reader.snapshot():
            raw, report, digest = selection(reader.db, requested)
        require(destination is None or confirmation == digest, "preview_changed")
        with closing(Store()) as test:
            test.restore(raw)
            expected = inspect(test.db)
        require(expected["records"] == report["records"], "verification_failed")
        report.update(events=expected["events"], confirmation=digest, status="ready")

        def guard():
            reader.guard()
            require(
                version == reader.db.execute("PRAGMA data_version").fetchone(),
                "source_changed",
            )

        guard()
        if destination is not None:
            with lineage.staging(destination, source) as stage:
                with closing(Store(stage)) as fresh:
                    fresh.restore(raw)
                require(doctor(stage) == expected, "verification_failed")
                guard()
                lineage.publish(stage, destination, source)
            report["status"] = "saved"
    return report


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # Never reflect an invalid flag, path or identifier.
        raise Invalid("invalid_arguments")


def main():
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--exclude-id", action="append", default=[])
    parser.add_argument("--file", type=Path)
    parser.add_argument("--confirm")
    try:
        args = parser.parse_args()
        report = recover(args.db, args.exclude_id, args.file, args.confirm)
    except (
        ValueError,
        TypeError,
        OSError,
        sqlite3.Error,
        OverflowError,
        RuntimeError,
    ) as error:
        reason = (
            str(error)
            if isinstance(error, Invalid)
            else storage.reason(error) or "library_or_destination"
        )
        print(json.dumps(dict(status="blocked", reason=reason)))
        raise SystemExit(1) from None
    print(json.dumps(report))


if __name__ == "__main__":
    main()
