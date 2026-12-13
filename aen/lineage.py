"""Opt-in branch continuity. The trusted checkpoint stays outside the library."""

import argparse
import hashlib
import json
import os
import sqlite3
import struct
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from .reviews import install as install_reviews

MARKS = "aen_lineage_v1"
TRIGGERS = {
    f"aen_track_{table}_{op}": f"""CREATE TRIGGER aen_track_{table}_{op} AFTER {op} ON {table}
    BEGIN INSERT INTO aen_lineage_v1(mark) VALUES(randomblob(16)); END"""
    for table in ("records", "replacements", "reviews")
    for op in ("INSERT", "UPDATE", "DELETE")
}


def require(ok):
    if not ok:
        raise ValueError("Library continuity unavailable")


SIDECARS = ("-wal", "-shm", "-journal")


def check_name(path):
    require(not path.name.casefold().endswith(SIDECARS))


def check_new(path):
    check_name(path)
    for suffix in SIDECARS:
        require(not os.path.lexists(str(path) + suffix))


def file_id(path):
    try:
        x = path.stat()
        check_name(path)
        require(x.st_nlink == 1 and path.is_file() and not path.is_symlink())
        return x.st_dev, x.st_ino
    except OSError:
        raise ValueError("Reopen the local files") from None


def connect(path, mode):
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=" + mode, uri=True, timeout=2)
    db.execute("PRAGMA trusted_schema=OFF")
    if mode == "ro":
        db.isolation_level = None  # Only explicit read snapshots open transactions.
        db.execute("PRAGMA query_only=ON")
    return db


def tracked(db):
    return (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (MARKS,)
        ).fetchone()
        is not None
    )


def reset_on_import(db):
    """Called inside the successful portable restore transaction, including empty bundles."""
    if tracked(db):
        db.execute("DELETE FROM aen_lineage_v1")
        db.execute("INSERT INTO aen_lineage_v1 VALUES(0,randomblob(16))")


def head(db):
    triggers = dict(
        db.execute(
            "SELECT name,sql FROM sqlite_master WHERE type='trigger' AND name GLOB 'aen_track_*'"
        )
    )
    require(triggers == TRIGGERS)
    row = db.execute("""SELECT root.mark,tip.position,tip.mark FROM aen_lineage_v1 root,
        aen_lineage_v1 tip WHERE root.position=0 ORDER BY tip.position DESC LIMIT 1""").fetchone()
    require(
        row
        and type(row[1]) is int
        and row[1] >= 0
        and all(type(x) is bytes and len(x) == 16 for x in (row[0], row[2]))
    )
    return row


def contains(db, point):
    root, n, mark = point
    require(
        db.execute(
            """SELECT 1 FROM aen_lineage_v1 root, aen_lineage_v1 old
        WHERE root.position=0 AND root.mark=? AND old.position=? AND old.mark=?""",
            (root, n, mark),
        ).fetchone()
    )


def validate_destination(destination, *sources):
    require(not os.path.lexists(destination))
    for source in sources:
        for suffix in ("", "-wal", "-shm", "-journal"):
            require(destination.resolve() != Path(str(source.resolve()) + suffix))
            require(source.resolve() != Path(str(destination.resolve()) + suffix))
    check_new(destination)


def read_point(side):
    point = side.execute(
        "SELECT root,position,mark FROM checkpoint_v1 WHERE id=1"
    ).fetchone()
    require(
        point
        and type(point[1]) is int
        and point[1] >= 0
        and all(type(x) is bytes and len(x) == 16 for x in (point[0], point[2]))
    )
    return point


def stage_checkpoint(stage, point):
    with closing(connect(stage, "rw")) as side, side:
        side.execute("BEGIN IMMEDIATE")
        side.execute(
            "CREATE TABLE checkpoint_v1(id INTEGER PRIMARY KEY CHECK(id=1), root BLOB NOT NULL, position INTEGER NOT NULL, mark BLOB NOT NULL)"
        )
        side.execute("INSERT INTO checkpoint_v1 VALUES(1,?,?,?)", point)
    with closing(connect(stage, "ro")) as check:
        require(
            read_point(check) == point
            and check.execute("PRAGMA quick_check").fetchone() == ("ok",)
        )


@contextmanager
def staging(destination, *sources):
    validate_destination(destination, *sources)
    with TemporaryDirectory(prefix=".aen-stage-", dir=destination.parent) as folder:
        stage = Path(folder) / "private"
        stage.touch(mode=0o600, exist_ok=False)
        yield stage


def publish(stage, destination, *sources):
    validate_destination(destination, *sources)
    with stage.open("rb") as f:
        os.fsync(f.fileno())
    # Both names are on the same filesystem. link fails if a racing writer won.
    os.link(stage, destination)
    # Retire the private alias immediately, before returning a usable path.
    stage.unlink()


def pin(library, anchor):
    """Operator action on an existing AEN library. Never replace an old checkpoint."""
    library, anchor = Path(library), Path(anchor)
    initial = file_id(library)
    with staging(anchor, library) as stage, closing(connect(library, "rw")) as db:
        with db:
            db.execute("BEGIN IMMEDIATE")
            require(
                {
                    x[0]
                    for x in db.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    )
                }
                >= {"records", "replacements", "idx", "scope_dirty"}
            )
            if not tracked(db):
                install_reviews(db)
                db.execute(
                    "CREATE TABLE aen_lineage_v1(position INTEGER PRIMARY KEY, mark BLOB NOT NULL CHECK(length(mark)=16))"
                )
                reset_on_import(db)
                for statement in TRIGGERS.values():
                    db.execute(statement)
            point = head(db)
            stage_checkpoint(stage, point)
            require(file_id(library) == initial)
        # Recheck after the library commit, holding the writer lock through publication.
        with db:
            db.execute("BEGIN IMMEDIATE")
            require(file_id(library) == initial and head(db) == point)
            publish(stage, anchor, library)


class Checkpoint:
    """Serialize observations of one trusted checkpoint, across reader processes."""

    def __init__(self, library, anchor):
        self.library, self.anchor = Path(library), Path(anchor)
        self.files = file_id(self.library), file_id(self.anchor)
        require(self.files[0] != self.files[1])
        self.last = None
        self.failed = False

    def guard(self):
        require(
            not self.failed
            and self.files == (file_id(self.library), file_id(self.anchor))
        )

    @contextmanager
    def snapshot(self, db):
        """Do not release a response until checkpoint commit succeeds."""
        in_query = False
        try:
            self.guard()
            with closing(connect(self.anchor, "rw")) as side, side, db:
                side.execute("BEGIN IMMEDIATE")
                old = read_point(side)
                db.execute("BEGIN")
                current = head(db)
                contains(db, old)
                if self.last is not None:
                    require(old[1] >= self.last[1])
                    contains(db, self.last)
                self.guard()
                in_query = True
                yield
                in_query = False
                self.guard()
                if current != old:
                    require(
                        side.execute(
                            "UPDATE checkpoint_v1 SET position=?,mark=? WHERE id=1",
                            current[1:],
                        ).rowcount
                        == 1
                    )
            self.last = current
            self.guard()
        except (ValueError, sqlite3.Error, OSError):
            if not in_query:
                self.failed = True
            raise


RECOVERY = struct.Struct(">8s16sQ16s")
MAGIC = b"AEN-PIN1"


def save(library, anchor, target):
    """Store a private, checksummed copy of a freshly observed checkpoint."""
    library, anchor, target = map(Path, (library, anchor, target))
    check = Checkpoint(library, anchor)
    with staging(target, library, anchor) as stage:
        with closing(connect(library, "ro")) as db, check.snapshot(db):
            pass
        payload = RECOVERY.pack(MAGIC, *check.last)
        stage.write_bytes(payload + hashlib.sha256(payload).digest())
        check.guard()
        publish(stage, target, library, anchor)


def recover(library, anchor, source):
    """Require the independently retained point to match the current tip exactly."""
    library, anchor, source = map(Path, (library, anchor, source))
    initial = file_id(library), file_id(source)
    require(initial[0] != initial[1])
    with source.open("rb") as handle:
        packet = handle.read(RECOVERY.size + 33)
    require(len(packet) == RECOVERY.size + 32)
    payload = packet[:-32]
    require(hashlib.sha256(payload).digest() == packet[-32:])
    magic, root, n, mark = RECOVERY.unpack(payload)
    require(magic == MAGIC)
    with (
        staging(anchor, library, source) as stage,
        closing(connect(library, "rw")) as db,
        db,
    ):
        db.execute("BEGIN IMMEDIATE")
        point = head(db)
        require(point == (root, n, mark))
        stage_checkpoint(stage, point)
        require(initial == (file_id(library), file_id(source)))
        publish(stage, anchor, library, source)


def inspect(library, anchor):
    """Read only. No checkpoint advancement or enrollment."""
    library, anchor = Path(library), Path(anchor)
    initial = file_id(library)
    if not os.path.lexists(anchor):
        with closing(connect(library, "ro")) as db:
            require(
                db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='records'"
                ).fetchone()
            )
            return dict(status="missing" if tracked(db) else "untracked")
    check = Checkpoint(library, anchor)
    with (
        closing(connect(anchor, "ro")) as side,
        closing(connect(library, "ro")) as db,
        side,
        db,
    ):
        side.execute("BEGIN")
        old = read_point(side)
        db.execute("BEGIN")
        current = head(db)
        contains(db, old)
        check.guard()
        require(initial == file_id(library))
        return dict(
            status="current" if old == current else "behind",
            changes=current[1] - old[1],
            tracked_changes=current[1],
        )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("pin", "check", "inspect", "save", "recover"))
    p.add_argument("--db", required=True, type=Path)
    p.add_argument("--anchor", required=True, type=Path)
    p.add_argument("--file", type=Path)
    args = p.parse_args()
    try:
        require((args.action in ("save", "recover")) == (args.file is not None))
        if args.action == "inspect":
            result = inspect(args.db, args.anchor)
            print(json.dumps(result))
            if result["status"] in ("missing", "untracked"):
                raise SystemExit(1)
            return
        from .__main__ import DEMO

        if args.action != "check":
            require(
                not args.db.samefile(DEMO)
                if DEMO.exists()
                else args.db.resolve() != DEMO.resolve()
            )
        if args.action == "pin":
            pin(args.db, args.anchor)
            status = "pinned"
        elif args.action == "save":
            save(args.db, args.anchor, args.file)
            status = "saved"
        elif args.action == "recover":
            recover(args.db, args.anchor, args.file)
            status = "recovered"
        else:
            checkpoint = Checkpoint(args.db, args.anchor)
            with closing(connect(args.db, "ro")) as db, checkpoint.snapshot(db):
                pass
            status = "continuous"
        print(json.dumps(dict(status=status)))
    except (OSError, sqlite3.Error, ValueError, RuntimeError):
        print(json.dumps(dict(status="refused")))
        raise SystemExit(1)


if __name__ == "__main__":
    main()
