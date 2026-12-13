"""Optional host-only classification for small, authorized CSV samples."""

import csv
from io import StringIO

DELIMITERS = {"csv-comma": ",", "csv-tab": "\t", "csv-semicolon": ";"}


def csv_conditions(text, profile, *, authorized=False):
    """Separate observations about a sample. These can occur in different rows."""
    return _inspect(text, profile, authorized, False)


def csv_checklist(text, profile, *, authorized=False):
    """One exact shape per logical row, deduplicated. No partial list on overflow."""
    return _inspect(text, profile, authorized, True)


def _inspect(text, profile, authorized, per_row):
    """Return only public checklist labels. Never forward the input or infer coverage."""
    if authorized is not True:
        raise PermissionError("Input inspection disabled")
    if (
        type(text) is not str
        or type(profile) is not str
        or profile not in DELIMITERS
        or not 0 < len(text) <= 32768
        or "\x00" in text
        # str.splitlines() treats these as boundaries, csv.reader treats them
        # as data. Neither checklist can represent that distinction safely.
        or any(c in text for c in "\v\f\x1c\x1d\x1e\x85\u2028\u2029")
    ):
        raise ValueError("Unsupported table")
    delimiter = DELIMITERS[profile]
    quoted = '"' in text
    # The strict reader permits literal quotes inside unquoted fields.
    # Reject them instead of guessing the intended dialect.
    inside = False
    start = True
    i = 0
    while i < len(text):
        char = text[i]
        if char == '"':
            if inside and text[i + 1 : i + 2] == '"':
                i += 1
            elif inside or start:
                inside = not inside
            else:
                raise ValueError("Ambiguous quoting")
        start = not inside and char in (delimiter, "\n", "\r")
        i += 1
    if inside:
        raise ValueError("Unfinished quoted field")
    labels = ["quoted-fields" if quoted else "plain-fields"]
    width = None
    shapes = set()
    newline = empty = duplicate = False
    try:
        stream = StringIO(text, newline="")
        cursor = 0
        for n, row in enumerate(
            csv.reader(stream, delimiter=delimiter, strict=True), 1
        ):
            if width is None:
                width = len(row)
            if (
                n > 256
                or len(row) != width
                or not 2 <= width <= 64
                or any(len(v) > 1024 for v in row)
            ):
                raise ValueError("Unsupported table shape")
            multiline = any("\n" in v or "\r" in v for v in row)
            blank = "" in row
            repeat = len(set(row)) != len(row)
            if per_row:
                end = stream.tell()
                quoted_row = '"' in text[cursor:end]
                cursor = end
                shape = (
                    "multiline" if multiline else "quoted" if quoted_row else "plain"
                )
                blanks = row.count("")
                repeated_nonempty = len(set(row) - {""}) < len(row) - blanks
                if multiline or blank or repeat:
                    shapes.add(
                        "csv-"
                        + shape
                        + ("-blanks" if blanks > 1 else "-empty" if blank else "")
                        + ("-repeat" if repeated_nonempty else "")
                    )
                else:
                    shapes.add(shape + "-fields")
                if len(shapes) > 4:
                    raise ValueError("Too many row shapes for one coverage request")
            newline |= multiline
            empty |= blank
            duplicate |= repeat
    except csv.Error:
        raise ValueError("Invalid table") from None
    if not width:
        raise ValueError("No rows")
    if per_row:
        return sorted(shapes)
    if newline:
        labels.append("embedded-newline")
    if empty:
        labels.append("empty-value")
    if duplicate:
        labels.append("duplicate-value")
    return labels
