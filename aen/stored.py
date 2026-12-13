"""Read a stored history using the same JSON rules as portable import."""

from .json_input import decode
from .spec import INSPECT_STORED, Record


def stored_record(key, body, *, inspect_legacy=False):
    # Only retrieval can inspect an old ambiguous dependency list to withhold it.
    record = Record.model_validate(
        decode(body), context=INSPECT_STORED if inspect_legacy else None
    )
    if record.id != key:
        raise ValueError("Mismatched record")
    return record
