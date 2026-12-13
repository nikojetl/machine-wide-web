"""Optional discovery after abstention. No additional actions or trust."""

from pydantic import Field, model_validator

from . import compact, topics
from .spec import Text

MAX_CANDIDATES = 24
MAX_CHOICES = 4


class Answer(compact.Answer):
    titles: list[Text] | None = Field(
        default=None, min_length=1, max_length=MAX_CHOICES
    )

    @model_validator(mode="after")
    def coherent(self):
        if self.titles is not None and (
            self.status != "withheld"
            or self.approach
            or self.seq
            or self.id
            or self.alternatives
            or len(set(self.titles)) != len(self.titles)
        ):
            raise ValueError("Choices are discovery only")
        return self


class BatchAnswer(compact.Closed):
    results: list[Answer] = Field(min_length=1, max_length=compact.BATCH_LIMIT)


def lookup(store, request):
    if not store.db.in_transaction:
        raise ValueError("A single read snapshot is required")
    result = compact.lookup(store, request)
    scope = request.environment
    if (
        result.get("approach")
        or not scope
        or not scope.version
        or not request.tags
        or request.query.casefold().startswith("exp_")
        or result.get("superseded_by")
        or result.get("alternatives")
    ):
        return result
    warnings = result.get("warnings", [])
    if any(
        w
        not in (
            "weak text match",
            "specify source and target",
            "no supported match",
            "candidate limit",
        )
        for w in warnings
    ):
        return result
    if store.db.execute("SELECT 1 FROM scope_dirty LIMIT 1").fetchone():
        return result
    predicate, params = topics.where(request)
    rows = store.db.execute(
        "SELECT id FROM records WHERE id IN (SELECT id FROM scopes WHERE name=? AND version=?)"
        + predicate
        + " LIMIT ?",
        (scope.name.lower(), scope.version.lower(), *params, MAX_CANDIDATES + 1),
    ).fetchall()
    if len(rows) > MAX_CANDIDATES:
        return result
    titles = []
    for (key,) in rows:
        brief = store.brief(key, scope)
        if not brief["solution"] or brief["warnings"]:
            continue
        titles.append(brief["title"])
    if (
        not titles
        or len(titles) > MAX_CHOICES
        or len({s.casefold() for s in titles}) != len(titles)
    ):
        return result
    return dict(
        trust="untrusted",
        status="withheld",
        titles=sorted(titles, key=str.casefold),
        warnings=["clarify task before reuse"],
    )
