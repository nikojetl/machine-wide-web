"""A final text check. Never changes ranking or authorizes a withheld answer."""

import re

from .retrieval import concepts, conversion_pair, signature, tagged_direction


def exact(query, problem):
    text = query.strip().casefold()
    return text == problem.title.casefold() or bool(
        problem.error and signature(text) == signature(problem.error)
    )


def grams(term):
    # No approximation of short labels or numeric version components.
    if len(term) < 5 or not term.isalpha():
        return frozenset()
    return frozenset(term[i : i + 3] for i in range(len(term) - 2))


def explicit_conversion(query, problem):
    """Only discount grammatical wrappers around two ordered literal endpoints."""
    if "conversion" not in {tag.casefold() for tag in problem.keywords}:
        return False
    parts = problem.title.casefold().split(" to ")
    if len(parts) != 2 or not all(parts):
        return False
    source, target = map(re.escape, parts)
    # Escape untrusted titles and require the entire question to match.
    return bool(
        re.fullmatch(
            r"(?:(?:how can i|how do i|how to|please) )?(?:turn|convert|transform) "
            r"(?:(?:an?|the) )?"
            + source
            + r"(?: (?:file|document|image|data|records))? "
            r"(?:to|into) (?:(?:an?|the) )?"
            + target
            + r"(?: (?:file|document|image|format|records))?[?.]?",
            query.strip().casefold(),
        )
    )


def enough(query, problem, available):
    if exact(query, problem):
        return True
    if not tagged_direction(conversion_pair(query), problem, strict=True):
        return False
    if explicit_conversion(query, problem):
        return True
    context = concepts(problem.environment.name)
    wanted = concepts(query) - context
    available = available - context
    common = wanted & available
    matched = len(common)
    required = max(2, (2 * len(wanted) + 2) // 3)
    if matched >= required:
        return True
    if min(len(wanted), len(available)) < required:
        return False
    # Greedy one-to-one matching. Prefer the highest Dice similarity, with
    # lexical tie breaking for reproducibility. Exact matches are reserved.
    indexed = [(word, grams(word)) for word in available - common]
    pairs = []
    for term in wanted - common:
        a = grams(term)
        if not a:
            continue
        for word, b in indexed:
            if b:
                dice = 2 * len(a & b) / (len(a) + len(b))
                if dice >= 0.7:
                    pairs.append((-dice, term, word))
    used = set()
    taken = set()
    for _, term, word in sorted(pairs):
        if term not in used and word not in taken:
            used.add(term)
            taken.add(word)
            matched += 1
            if matched >= required:
                return True
    return False
