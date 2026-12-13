"""Query terms and conservative relevance checks. No contributed code runs here."""

import re

STOP = frozenset(
    "a an with the to how why does do did for in on and or of is my when i get "
    "as are by it from was during their each using can after at has into will be this that me we our did which would should could what where then still have than instead".split()
)


# Direction is lost when prepositions are stripped for FTS. Only compare
# against an explicit conversion title. This can reject a reverse hit but
# never promotes a weak text match or overrides a version/evidence check.
_CONVERSION = re.compile(r"^(?:convert|transform|translate|transcode)\b", re.I)
_SEPARATOR = re.compile(r"\b(from|to|into)\b")
_FILLER = frozenset(
    "convert converting transform translate transcode change turn format data value values".split()
)
_AMBIGUOUS = re.compile(
    r"\b(and|or|both|not|never|between|versus|vs|compare|reverse|back)\b"
)


def conversion_pair(text):
    text = text.strip().lower()
    text = re.sub(r"^how to +", "", text)
    if _AMBIGUOUS.search(text):
        return None
    if not _SEPARATOR.search(text) and re.search(
        r"\b(encode|decode|express|write|save|render|convert|represent)\b", text
    ):
        text = re.sub(r"\bas\b", "to", text)
    pieces = _SEPARATOR.split(text)
    if len(pieces) == 3:
        left, op, right = pieces
        if op == "from":
            left, right = right, left
    elif len(pieces) == 5:
        prefix, first, left, second, right = pieces
        if first in ("to", "into") and second == "from":
            left, right = right, left
        elif first != "from" or second not in ("to", "into"):
            return None
        if set(words(prefix)) - _FILLER:
            return None
    else:
        return None
    a, b = (set(words(side)) - _FILLER for side in (left, right))
    if a - b and b - a:
        return a - b, b - a
    return None


def exact_conversion(requested, problem):
    """An exact pair with only generic format nouns is a direct title match."""
    if not requested or not any(t.casefold() == "conversion" for t in problem.keywords):
        return False
    offered = conversion_pair(problem.title)
    if not offered:
        return False
    padding = {
        "file",
        "files",
        "record",
        "records",
        "document",
        "documents",
        "image",
        "images",
        "encode",
        "decode",
    }
    return all(
        expected and expected <= actual and (actual - expected) <= padding
        for actual, expected in zip(requested, offered, strict=True)
    )


def tagged_direction(requested, problem, *, strict=False):
    """A bare conversion label needs both endpoints, even with a high BM25 score."""
    if not any(t.casefold() == "conversion" for t in problem.keywords):
        return True
    if not strict and _CONVERSION.match(problem.title):
        return True
    offered = conversion_pair(problem.title)
    if not offered:
        return True
    if not requested:
        return False
    source, target = requested
    before, after = offered
    return bool(
        source & before and target & after and not (source & after or target & before)
    )


def reversed_conversion(requested, title):
    if not requested:
        return False
    offered = conversion_pair(title)
    if not offered:
        return False
    source, target = requested
    before, after = offered
    # Bare titles such as "TSV to CSV" require exact operands on both sides.
    # For a longer sentence, never infer a reversal from a partial match.
    if not _CONVERSION.match(title):
        return source == after and target == before
    return bool(
        source & after and target & before and not (source & before or target & after)
    )


def signature(s):
    return re.sub(r"\b(?:0x[0-9a-f]+|\d{4,})\b", "number", s.casefold())


def words(s):
    return tuple(
        dict.fromkeys(w for w in re.findall(r"[a-z0-9]+", s.lower()) if w not in STOP)
    )


def expression(q):
    # Include the original tokens so software build numbers remain searchable.
    return " OR ".join('"' + w + '"' for w in words(q + " " + signature(q)))


def relevance(query, problem, marked_title, marked_body, scoped=False):
    """Use SQLite's own stemming to measure term overlap independently of BM25."""
    # The input validation alphabet excludes brackets. Highlighted words are
    # exact FTS matches, including stem variants, not substrings.
    marked = set(
        re.findall(r"\[([a-z0-9]+)\]", (marked_title + " " + marked_body).lower())
    )
    terms = set(words(signature(query)))
    if not terms:
        return False
    if problem.error:
        err = words(signature(problem.error))
        if len(err) >= 2 and set(err).issubset(terms):
            return True
    # Do not count more than one inflection for the same matching query token.
    matched = terms & marked
    variants = marked - matched
    for term in sorted(terms - matched):
        stem = next(
            (w for w in sorted(variants) if len(term) >= 4 and w[:4] == term[:4]), None
        )
        if stem:
            matched.add(term)
            variants.remove(stem)
    # Extra description words need not dilute multiple independent matches.
    # A direct software filter helps resolve jargon, never a version mismatch.
    if len(terms) == 1:
        return bool(marked)
    # Product and version matches can swamp the actual symptom. When a
    # product is named, require overlap on the substantive terms as well.
    context = set(words(problem.environment.name))
    if terms & context:
        context.update(w for w in terms if w.isdecimal())
    symptoms = terms - context
    if terms & context and symptoms:
        if len(matched & symptoms) * 2 <= len(symptoms):
            return False
    if (
        len(terms) >= 5
        and len(matched - context) >= 3
        and (scoped or len(matched) * 3 >= len(terms))
    ):
        return True
    return len(matched) >= 2 and len(matched) * 2 >= len(terms)


def focus(marked_title, marked_body):
    """Distinct title hits beat repeated terms in long histories."""
    title = set(re.findall(r"\[([a-z0-9]+)\]", marked_title.lower()))
    body = set(re.findall(r"\[([a-z0-9]+)\]", marked_body.lower()))
    return len(title) * 2 + len(body - title)


# Bounded vocabulary for technical descriptions. Expansion can find a candidate
# without granting it compatibility or changing its evidence status.
GROUPS = tuple(
    tuple(s.split())
    for s in (
        "missing absent lost disappear disappears omitted omits lacks lacking vanished vanishes vanish",
        "repeat repeated repeats duplicate duplicates identical same unchanged",
        "retry retries retrying reattempt rerun reruns replay",
        "record records entry entries",
        "rank ranks priority priorities",
        "empty blank null",
        "order ordering sort sorting sorted",
        "stop stopping exit shutdown close closing termination",
        "startup boot launch booting initialization",
        "pending queued waiting",
        "count counting counts tally",
        "timeout timedout hangs hanging freezes stall stalled",
        "column columns field fields cell cells",
        "header headers heading headings",
        "case casing capitalization uppercase lowercase",
        "delimiter separator separators",
        "merge merges merged collapse collapsed",
        "whitespace spaces space padding indentation",
        "leading start beginning",
        "trailing end ending",
        "old stale outdated",
        "expire expires expired expiry expiration lifetime",
        "evict eviction remove removes drops",
        "capacity full",
        "cursor pointer",
        "label labels",
        "item items",
        "page pages batch batches",
        "job jobs task tasks",
        "worker workers",
        "pagination paging",
        "adjacent neighboring neighbouring",
        "week weeks",
        "unit units",
        "half midpoint",
        "decimal rounding round quantize",
        "validation validate validates validating valid validity",
        "install installation installing",
        "download downloading downloads",
        "backup backups",
        "archive zip",
        "member members file files",
        "number numbered numeric integer numbers",
    )
)
ALIASES = {word: g for g in GROUPS for word in g}
INTENTS = frozenset(
    "install download backup localization translation printing print summary colors colour color font width spacing encryption latency slow alignment permissions wallpaper presentation preview footer notification count blurry truncated truncation clipping icon bold locale capacitychange premature".split()
)


def expanded(q):
    tokens = list(words(q + " " + signature(q)))
    if len(tokens) < 2:
        return expression(q)
    related = sorted(concepts(q))
    for token in tokens:
        related.extend(ALIASES.get(token, ()))
    return " OR ".join('"' + w + '"' for w in dict.fromkeys(tokens + related[:48]))


PHRASES = tuple(
    (re.compile(r"\b(?:" + pattern + r")\b"), value)
    for pattern, value in (
        ("second copy|more than once|appears twice|twice per request", "duplicate"),
        ("times? out", "timeout"),
        ("next attempt", "retry"),
        ("missing (?:priorities|priority|ranks?)", "null rank"),
        ("(?:upper|lower)case letters", "case"),
        ("does not change|never changes|stays the same|remains the same", "unchanged"),
        ("vertical bar|pipe character", "pipe delimiter"),
        ("right side|right of|right hand side", "trailing"),
        ("left side|left of|left hand side", "leading"),
        ("too soon|too early|ahead of time|expires early|prematurely", "premature"),
    )
)


def concepts(text):
    text = text.lower()
    # Interpret word pairs before removing stop words. Direction matters when
    # the same noun occurs on both sides of a fault (early vs overdue expiry).
    for pattern, replacement in PHRASES:
        text = pattern.sub(replacement, text)
    text = re.sub(r"\b(?:takes too long|time limit|timed out)\b", "timeout", text)
    text = re.sub(r"\b(?:another attempt|try again)\b", "retry", text)
    text = re.sub(r"\b(?:blank characters|white space)\b", "whitespace", text)
    text = re.sub(
        r"\b(?:upper to lower case|capital letters)\b", "capitalization", text
    )
    if "capacity" in text.split() and re.search(
        r"\b(increase|decrease|expand|reduce|resize)\b", text
    ):
        text += " capacitychange"
    if "indentation" in text.split():
        text += " leading"
    if any(w in text.split() for w in ("spaces", "whitespace", "space", "padding")):
        text = re.sub(r"\bafter\b", "trailing", text)
        text = re.sub(r"\bbefore\b", "leading", text)
    return frozenset(ALIASES[w][0] if w in ALIASES else w for w in words(text))


def cues(p):
    return concepts(" ".join([p.title, p.description, p.error or "", *p.keywords]))


FORMATS = frozenset(
    "html xml json yaml csv tsv markdown jpeg png webp gif svg pdf parquet avro sqlite toml jsonl".split()
)


def incompatible_formats(terms, available):
    named = terms & FORMATS
    described = available & FORMATS
    return bool(named and described and not named.issubset(described))


def interpret(terms, available, supported, scoped):
    overlap = terms & available
    # A topic match alone is not evidence for a different requested operation.
    opposing = (
        ("leading", "trailing"),
        ("repeat", "missing"),
        ("premature", "old"),
        ("startup", "stop"),
    )
    for left, right in opposing:
        if (left in terms and right in available and left not in available) or (
            right in terms and left in available and right not in available
        ):
            return False, overlap
    if "validation" in terms and "validation" not in available and "check" in terms:
        return False, overlap
    if (terms - available) & INTENTS:
        return False, overlap
    if (
        scoped
        and len(overlap) >= 2
        and (len(overlap) * 2 >= len(terms) or len(overlap) >= 3)
    ):
        supported = True
    return supported, overlap
