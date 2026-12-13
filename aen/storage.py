"""Closed diagnostics for local failures. Never include the underlying message."""

import errno
import sqlite3

MESSAGES = {
    "storage_full": "Storage full. Stop writing. Check capacity and verify the library before resuming.",
    "library_busy": "Library busy. Check current state before retrying a write.",
    "storage_io": "Storage unavailable. Check the library and recover before resuming.",
}


def reason(error):
    if isinstance(error, sqlite3.Error):
        code = getattr(error, "sqlite_errorcode", 0) & 255
        if code == sqlite3.SQLITE_FULL:
            return "storage_full"
        if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            return "library_busy"
        if code in (sqlite3.SQLITE_IOERR, sqlite3.SQLITE_CORRUPT):
            return "storage_io"
    if isinstance(error, OSError) and error.errno in (
        errno.ENOSPC,
        getattr(errno, "EDQUOT", errno.ENOSPC),
    ):
        return "storage_full"
    return None
