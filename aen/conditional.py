"""Session-bound, read-only conditional replies for reviewed revision lookups."""

import base64
import hashlib
import json
import secrets
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, model_validator

from . import compact, reviews, revisions
from .spec import Closed

Reference = Annotated[
    str, Field(pattern="^[A-Za-z0-9_-]{16}$", min_length=16, max_length=16)
]


class Lookup(compact.Lookup):
    known: Reference | None = None


class Reply(Closed):
    trust: Literal["untrusted"]
    answer: revisions.Revision | None = None
    ref: Reference | None = None
    same: Reference | None = None

    @model_validator(mode="after")
    def consistent(self):
        if self.same is not None:
            if self.answer is not None or self.ref is not None:
                raise ValueError("Ambiguous response")
        elif self.answer is None or bool(self.answer.seq) != bool(self.ref):
            raise ValueError("Missing result or invalid reference")
        return self


class Reader:
    """One process-local namespace. The reference conveys no authority."""

    def __init__(self, store):
        if not store.reviewed:
            raise ValueError("Reviewed store required")
        self.store = store
        self._key = secrets.token_bytes(32)
        self._identity = self._file()

    def _file(self):
        path = self.store.db.execute("PRAGMA database_list").fetchone()[2]
        if not path:
            return None
        try:
            info = Path(path).stat()
        except OSError:
            raise ValueError("Reopen the library") from None
        return info.st_dev, info.st_ino

    def guard(self):
        if not self.store.reviewed or self._file() != self._identity:
            raise ValueError("Reopen the reviewed library")

    @contextmanager
    def snapshot(self):
        self.guard()
        if self.store.checkpoint is not None:
            with self.store.checkpoint.snapshot(self.store.db):
                yield
        else:
            with self.store.db:
                self.store.db.execute("BEGIN")
                yield
        self.guard()

    def _reference(self, request, record, answer):
        # Nothing from the history is sent back as a client-supplied identifier.
        state = [
            request.model_dump(),
            record.model_dump(),
            answer.model_dump(),
            reviews.history(self.store.db, record.id),
            self.store.cautious_search,
            self.store.max_check_age_days,
            bool(self.store.encoder),
        ]
        data = json.dumps(state, sort_keys=True, separators=(",", ":")).encode()
        digest = hashlib.blake2s(data, key=self._key, digest_size=12).digest()
        return base64.urlsafe_b64encode(digest).decode("ascii")

    def lookup(self, x):
        query = compact.Lookup.model_validate(x.model_dump(exclude={"known"}))
        with self.snapshot():
            records = {}
            answer = revisions.select(self.store, query, _capture=records)
            ref = (
                self._reference(query, records[answer.id], answer)
                if answer.seq
                else None
            )
            if ref and ref == x.known:
                reply = Reply(trust="untrusted", same=ref)
            else:
                reply = Reply(trust="untrusted", answer=answer, ref=ref)
        return reply.model_dump(exclude_none=True, exclude_defaults=True)
