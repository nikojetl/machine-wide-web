"""Exact category and all-tag filters on existing, validated public labels."""

from collections import Counter

from pydantic import Field

from .spec import Category, Closed, Label
from .stored import stored_record


class TopicRequest(Closed):
    category: Category | None = None
    offset: int = Field(0, ge=0, le=120000)
    limit: int = Field(24, ge=1, le=50)


class Topics(Closed):
    categories: dict[Category, int]
    tags: dict[Label, int]
    next_offset: int | None
    trust: str


def where(filters):
    terms = []
    values = []
    if filters:
        if filters.category:
            terms.append("json_extract(records.body,'$.problem.domain')=?")
            values.append(filters.category)
        for tag in sorted({value.lower() for value in filters.tags}):
            terms.append(
                "EXISTS (SELECT 1 FROM json_each(records.body,'$.problem.keywords') t WHERE lower(t.value)=?)"
            )
            values.append(tag)
    return "".join(" AND " + term for term in terms), values


def list_topics(db, request):
    # Don't return raw index or legacy labels. Validate the whole problem, including
    # the cross-keyword privacy check, before exposing untrusted metadata.
    categories = Counter()
    tags = Counter()
    for key, body in db.execute("SELECT id,body FROM records"):
        problem = stored_record(key, body).problem
        categories[problem.domain] += 1
        if request.category is None or request.category == problem.domain:
            tags.update(set(t.lower() for t in problem.keywords))
    ordered = sorted(tags.items(), key=lambda item: (-item[1], item[0]))
    end = request.offset + request.limit
    return dict(
        categories=dict(sorted(categories.items())),
        tags=dict(ordered[request.offset : end]),
        next_offset=end if end < len(ordered) else None,
        trust="untrusted",
    )
