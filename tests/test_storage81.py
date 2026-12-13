"""All SQLite faults below use bounded, disposable synthetic databases."""

import errno
import os
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from aen import operations, storage
from aen.engine import Store
from aen.lineage import file_id
from aen.linked import submit
from evaluation.load81 import parent, proposal, trial

BOUNDED = """
import asyncio,sys
from contextlib import closing
from aen.engine import Store
from aen.protocol import serve
with closing(Store(sys.argv[1],reviewed=True)) as store:
    store.db.execute("PRAGMA busy_timeout=30")
    if sys.argv[2]=="limited":
        n=store.db.execute("PRAGMA page_count").fetchone()[0]
        store.db.execute(f"PRAGMA max_page_count={n}")
    asyncio.run(serve(store,True,linked=True))
"""


class Storage(IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / "fixture"

    def test_capacity_failure_during_initialization(self):
        original = sqlite3.connect
        for n in (2, 6, 10, 12, 13):
            path = self.root / str(n)

            def limited(*args, **kwargs):
                db = original(*args, **kwargs)
                db.execute(f"PRAGMA max_page_count={n}")
                return db

            with (
                patch("sqlite3.connect", limited),
                self.assertRaises(sqlite3.Error) as caught,
            ):
                Store(path)
            self.assertEqual(storage.reason(caught.exception), "storage_full")
            with closing(original(path)) as db:
                self.assertEqual(
                    db.execute("select count(*) from sqlite_master").fetchone(), (0,)
                )
            with closing(Store(path)) as store:
                store.create(parent())
            self.assertEqual(operations.doctor(path)["records"], 1)

    def test_cold_race(self):
        gate = Barrier(8, timeout=10)

        def start(_):
            gate.wait()
            with closing(Store(self.path)) as store:
                return store.db.execute("SELECT count(*) FROM records").fetchone()

        with ThreadPoolExecutor(8) as pool:
            self.assertEqual(list(pool.map(start, range(8))), [(0,)] * 8)
        self.assertEqual(operations.doctor(self.path)["records"], 0)

    def test_peer_journal_during_creation(self):
        # Reproduce a peer opening the file between our missing-file check
        # and the sidecar check. Its transaction is rolled back before we join.
        from aen import lineage

        original = lineage.check_new

        def interleave(path):
            self.assertFalse(path.exists())
            with closing(sqlite3.connect(path)) as peer:
                peer.execute("BEGIN IMMEDIATE")
                peer.execute("CREATE TABLE transient(value)")
                self.assertTrue(Path(str(path) + "-journal").exists())
                try:
                    original(path)
                finally:
                    peer.rollback()

        with patch.object(lineage, "check_new", side_effect=interleave) as probe:
            with closing(Store(self.path)) as db:
                db.create(parent())
            probe.assert_called_once_with(self.path)
        self.assertEqual(operations.doctor(self.path)["records"], 1)

    def test_alias_during_creation_is_refused(self):
        from aen import lineage

        other = self.root / "separate"
        other.touch()

        def interleave(path):
            path.symlink_to(other)
            Path(str(path) + "-journal").write_bytes(b"sample")
            raise ValueError("Peer changed")

        with (
            patch.object(lineage, "check_new", side_effect=interleave),
            self.assertRaises(ValueError),
        ):
            Store(self.path)
        self.assertEqual(other.read_bytes(), b"")

    def test_alias_and_sidecar_controls(self):
        for suffix in ("-wal", "-shm", "-journal"):
            side = self.root / ("fixture" + suffix)
            with self.assertRaises(ValueError):
                operations.initialize(side)
            side.write_bytes(b"example")
            for target in (side, self.path):
                with self.assertRaises(ValueError):
                    Store(target)
            self.assertFalse(self.path.exists())
            self.assertEqual(side.read_bytes(), b"example")
            side.unlink()
        with closing(Store(self.path)) as writer:
            alias = self.root / "alias"
            os.link(self.path, alias)
            for action in (
                lambda: Store(alias),
                lambda: operations.doctor(alias),
                lambda: writer.create(parent()),
            ):
                with self.assertRaises(ValueError):
                    action()
            alias.unlink()
            self.assertEqual(operations.doctor(self.path)["records"], 0)
            writer.create(parent())
        self.assertEqual(operations.doctor(self.path)["records"], 1)

    def test_replaced_writer(self):
        with closing(Store(self.path, reviewed=True)) as stale:
            key = stale.create(parent())
            old = self.root / "old"
            self.path.rename(old)
            operations.initialize(self.path)
            with self.assertRaises(ValueError):
                stale.guard()
            with self.assertRaises((ValueError, sqlite3.Error)):
                submit(stale, proposal(key, 1))
        self.assertEqual(operations.doctor(old)["records"], 1)
        self.assertEqual(operations.doctor(self.path)["records"], 0)

    def test_backup_without_space(self):
        operations.initialize(self.path)
        dest = self.root / "copy"
        for stage in ("fsync", "link"):
            e = OSError(errno.ENOSPC, "synthetic")
            with (
                patch("aen.lineage.os." + stage, side_effect=e),
                self.assertRaises(OSError) as caught,
            ):
                operations.backup(self.path, dest)
            self.assertEqual(storage.reason(caught.exception), "storage_full")
            self.assertFalse(dest.exists())
            self.assertEqual(list(self.root.glob(".aen-stage-*")), [])
            self.assertEqual(operations.doctor(self.path)["records"], 0)
        operations.backup(self.path, dest)
        self.assertNotEqual(file_id(self.path), file_id(dest))

    async def test_real_mcp_capacity_and_lock(self):
        for mode in ("delete", "wal"):
            path = self.root / mode
            with closing(Store(path, reviewed=True)) as writer:
                writer.db.execute("PRAGMA journal_mode=" + mode)
                parent_id = writer.create(parent())
                params = StdioServerParameters(
                    command=sys.executable,
                    args=["-B", "-c", BOUNDED, str(path), "limited"],
                )
                async with (
                    stdio_client(params) as streams,
                    ClientSession(*streams) as sdk,
                ):
                    await sdk.initialize()

                    async def send(number, check=False):
                        x = proposal(parent_id, number)
                        x.check_only = check
                        return await sdk.call_tool(
                            "submit_linked_history", x.model_dump(exclude_none=True)
                        )

                    with writer.db:
                        writer.db.execute("BEGIN IMMEDIATE")
                        result = await send(0)
                        self.assertTrue(result.isError)
                        self.assertEqual(
                            result.content[0].text, storage.MESSAGES["library_busy"]
                        )
                    for number in range(30):
                        result = await send(number)
                        if result.isError:
                            self.assertEqual(
                                result.content[0].text, storage.MESSAGES["storage_full"]
                            )
                            break
                        self.assertEqual(result.structuredContent["state"], "committed")
                    else:
                        self.fail("Page cap not exercised")
                    self.assertEqual(
                        (await send(number, True)).structuredContent["state"], "absent"
                    )
                    report = operations.doctor(path)
                    self.assertEqual(
                        (report["records"], report["events"]), (number + 1, number * 4)
                    )
                request = proposal(parent_id, number)
                self.assertEqual(submit(writer, request)["state"], "committed")
                self.assertEqual(submit(writer, request)["state"], "matching")
                self.assertEqual(operations.doctor(path)["events"], 4 * (number + 1))

    async def test_parallel_sessions(self):
        report = await trial("delete", 4)
        self.assertEqual(report["receipts"], {"committed": 13, "matching": 3})
        self.assertEqual(report["lookups"]["calls"], 16)
        self.assertEqual(report["final"]["events"], 52)
