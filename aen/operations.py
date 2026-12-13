"""Local operator tools for owned SQLite libraries. No network or in-place replacement."""

import argparse
import json
import sqlite3
from contextlib import closing
from graphlib import TopologicalSorter
from pathlib import Path
from time import monotonic

from . import lineage, reviews, storage
from .engine import Store, index_text
from .json_input import decode
from .spec import Link, Record


class Invalid(ValueError):
    pass


def require(ok, reason):
    if not ok:
        raise Invalid(reason)


def inspect(db):
    """Check a stable snapshot. No paths or user-controlled strings in the report."""
    require(
        db.execute("PRAGMA integrity_check").fetchall() == [("ok",)], "sqlite_integrity"
    )
    tables = {
        r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    require({"scope_dirty", "scopes"} <= tables, "scope_upgrade_required")
    require(
        not db.execute("SELECT 1 FROM scope_dirty LIMIT 1").fetchone(),
        "scope_refresh_required",
    )
    require(
        {
            r[0].lower()
            for r in db.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='records'"
            )
        }
        >= {"mark_scope_insert", "mark_scope_update"},
        "scope_triggers",
    )
    tracked = lineage.tracked(db)
    if tracked:
        lineage.head(db)
    known = set()
    references = set()
    edges = set()
    graph = TopologicalSorter()
    events = decisions = scopes = 0
    # Iterate the FTS table once, checking the stored projection and its scope index.
    for fid, key, title, text, fingerprint, raw in db.execute(
        "SELECT idx.rowid,idx.id,idx.title,idx.body,r.fingerprint,r.body FROM idx LEFT JOIN records r ON r.id=idx.id"
    ):
        require(raw is not None and key not in known, "search_membership")
        record = Record.model_validate(decode(raw))
        require(
            record.id == key and fingerprint == Store.fingerprint(record.problem),
            "record_identity",
        )
        require(
            title == record.problem.title and text == index_text(record),
            "search_content",
        )
        known.add(key)
        events += len(record.events)
        environments = [record.problem.environment]
        for event in record.events:
            data = event.data
            if isinstance(data, Link):
                references.add(data.other)
                if data.relation == "supersedes":
                    edges.add((data.other, key))
                    graph.add(key, data.other)
            else:
                environments.append(data.environment)
        expected = {
            (s.name.lower(), (s.version or "").lower(), fid) for s in environments
        }
        require(
            set(db.execute("SELECT name,version,fid FROM scopes WHERE id=?", (key,)))
            == expected,
            "scope_mapping",
        )
        scopes += len(expected)
        if "reviews" in tables:
            for row in reviews.history(db, key):
                decision = reviews.Decision(
                    id=key,
                    **{k: row[k] for k in ("action", "reason", "report", "recheck")},
                )
                reviews.validate_pair(record, decision)
                require(
                    max(decision.report, decision.recheck or 0)
                    <= row["tip"]
                    <= len(record.events)
                    and reviews.revision(record, row["tip"]) == row["revision"],
                    "review_history",
                )
                decisions += 1
    require(
        len(known) == db.execute("SELECT count(*) FROM records").fetchone()[0],
        "search_membership",
    )
    require(
        scopes == db.execute("SELECT count(*) FROM scopes").fetchone()[0],
        "scope_mapping",
    )
    if "reviews" in tables:
        require(
            decisions == db.execute("SELECT count(*) FROM reviews").fetchone()[0],
            "review_history",
        )
    require(
        references <= known
        and edges == set(db.execute("SELECT old,new FROM replacements")),
        "record_links",
    )
    graph.prepare()
    return dict(
        status="ok",
        records=len(known),
        events=events,
        reviews=decisions,
        tracked=tracked,
    )


def doctor(path):
    with closing(Store(path, readonly=True)) as store, store.snapshot():
        return inspect(store.db)


def backup(source, destination, *, upgrade=False):
    initial = lineage.file_id(source)
    with lineage.staging(destination, source) as stage:
        deadline = monotonic() + 60

        def progress(status, remaining, total):
            if monotonic() > deadline:
                raise Invalid("backup_timeout")

        with (
            closing(Store(source, readonly=True)) as reader,
            closing(sqlite3.connect(stage)) as target,
        ):
            reader.db.backup(target, pages=128, progress=progress, sleep=0.05)
            reader.guard()
        # Consolidate WAL on the staged copy, never on the source. Verify the
        # actual FTS index in addition to the read-only content comparison.
        with closing(lineage.connect(stage, "rw")) as check:
            require(
                check.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete",
                "snapshot_journal",
            )
            with check:
                check.execute("INSERT INTO idx(idx) VALUES('integrity-check')")
        if upgrade:
            with closing(Store(stage)):
                pass
        report = doctor(stage)
        require(initial == lineage.file_id(source), "library_changed")
        lineage.publish(stage, destination, source)
        return report


def initialize(path, raw=None):
    with lineage.staging(path) as stage:
        with closing(Store(stage)) as store:
            if raw is not None:
                store.restore(raw)
        report = doctor(stage)
        lineage.publish(stage, path)
        return report


def main():
    p = argparse.ArgumentParser(description="Operate only on trusted local libraries.")
    p.add_argument("action", choices=("init", "doctor", "backup", "upgrade-copy"))
    p.add_argument("--db", type=Path, default=Path("data.nosync/library.sqlite"))
    p.add_argument("--file", type=Path)
    a = p.parse_args()
    if (a.action in ("backup", "upgrade-copy")) != (a.file is not None):
        p.error("Only backup and upgrade-copy require --file NEW_FILE")
    try:
        demo = Path("data.nosync/demo.sqlite").resolve()
        if (a.file and a.file.resolve() == demo) or (
            a.action == "init" and a.db.resolve() == demo
        ):
            raise Invalid("reserved_destination")
        if a.action == "init":
            a.db.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            report = initialize(a.db)
        elif a.action == "doctor":
            report = doctor(a.db)
        else:
            report = backup(a.db, a.file, upgrade=a.action == "upgrade-copy")
    except (ValueError, TypeError, OSError, sqlite3.Error, OverflowError) as exc:
        print(
            json.dumps(
                dict(
                    status="failed",
                    reason=str(exc)
                    if isinstance(exc, Invalid)
                    else storage.reason(exc) or "library_or_destination",
                )
            )
        )
        raise SystemExit(1) from None
    print(json.dumps(report))


if __name__ == "__main__":
    main()
