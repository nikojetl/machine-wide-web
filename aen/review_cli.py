"""Local operator review. No contribution, web or MCP method can write this log."""

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from .lineage import file_id
from .reviews import Decision, active, apply, history, preview
from .stored import stored_record


class Library:
    """Do not initialize, index or migrate a database opened for review."""

    def __init__(self, db):
        self.db = db

    def get(self, key):
        row = self.db.execute("SELECT body FROM records WHERE id=?", (key,)).fetchone()
        if not row:
            raise ValueError("Unknown history")
        return stored_record(key, row[0])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["list", "resolve", "reopen"])
    parser.add_argument("--db", type=Path, default=Path("data.nosync/library.sqlite"))
    parser.add_argument("--id", required=True)
    parser.add_argument("--report", type=int)
    parser.add_argument("--recheck", type=int)
    parser.add_argument("--reason", choices=["wrong-fixture", "incorrect-expectation"])
    parser.add_argument("--confirm")
    args = parser.parse_args()
    if (
        not args.db.is_file()
        or args.db.resolve() == Path("data.nosync/demo.sqlite").resolve()
    ):
        raise ValueError("Use an existing local library")
    identity = file_id(args.db)
    mode = "rw" if args.confirm and args.action != "list" else "ro"
    uri = args.db.resolve().as_uri() + "?mode=" + mode
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        if file_id(args.db) != identity:
            raise ValueError("Library changed")
        store = Library(db)
        if args.action == "list":
            record = store.get(args.id)
            rows = history(db, args.id)
            return dict(id=args.id, history=rows, resolutions=active(record, rows))
        choice = Decision(
            id=args.id,
            report=args.report,
            recheck=args.recheck,
            action=args.action,
            reason=args.reason or "reconsider",
        )
        return (
            apply(store, choice, args.confirm)
            if args.confirm
            else preview(store, choice)
        )


if __name__ == "__main__":
    try:
        print(json.dumps(main(), indent=2))
    except (ValueError, OSError, sqlite3.Error):
        raise SystemExit(
            "Review rejected. Check the library, report, later pass, exact scope and preview."
        ) from None
