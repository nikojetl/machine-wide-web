"""Fixed local DDL controls. No input data, contributed statements or database files."""

import json
import platform
import sqlite3
from contextlib import closing


def probe(style):
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("PRAGMA page_size=4096")
        db.execute("PRAGMA max_page_count=6")
        history = "CREATE TABLE history(id TEXT PRIMARY KEY, body TEXT)"
        search = "CREATE VIRTUAL TABLE search USING fts5(body)"
        try:
            with db:
                if style != "implicit":
                    db.execute("BEGIN IMMEDIATE")
                if style == "script":
                    db.executescript(history + ";" + search + ";")
                else:
                    db.execute(history)
                    db.execute(search)
        except sqlite3.Error as exc:
            if exc.sqlite_errorcode != sqlite3.SQLITE_FULL:
                raise
        else:
            raise RuntimeError("Capacity limit not exercised")
        left = db.execute(
            "SELECT count(*) FROM sqlite_master WHERE type='table'"
        ).fetchone()[0]
        db.execute("PRAGMA max_page_count=128")
        try:
            with db:
                db.execute("BEGIN IMMEDIATE")
                db.execute(history)
                db.execute(search)
        except sqlite3.Error:
            retry = False
        else:
            retry = True
        return dict(tables_after_failure=left, retry=retry)


if __name__ == "__main__":
    print(
        json.dumps(
            dict(
                python=platform.python_version(),
                sqlite=sqlite3.sqlite_version,
                controls={
                    style: probe(style) for style in ("implicit", "explicit", "script")
                },
            )
        )
    )
