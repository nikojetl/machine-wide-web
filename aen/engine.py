"""One transactional JSON document per problem. Only this module writes the index."""

import json
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

from . import cautious, reviews, scopes, topics
from .json_input import decode
from .retrieval import (
    concepts,
    conversion_pair,
    cues,
    exact_conversion,
    expanded,
    expression,
    focus,
    incompatible_formats,
    interpret,
    relevance,
    reversed_conversion,
    signature,
    tagged_direction,
)
from .semantic import hybrid_support
from .spec import (
    Attempt,
    Bundle,
    Check,
    Environment,
    Event,
    Filters,
    Link,
    Problem,
    Record,
    joint,
    repeated_dependency,
)
from .stored import stored_record


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def fits(actual, wanted):
    if getattr(actual, "condition", None) and actual.condition != getattr(
        wanted, "condition", None
    ):
        return False
    if getattr(actual, "profile", None) != getattr(wanted, "profile", None):
        return False
    if not wanted:
        return True
    for key in ("name", "os", "version"):
        if (val := getattr(wanted, key, None)) and val.lower() != (
            getattr(actual, key) or ""
        ).lower():
            return False
    return all(
        any(fits(dep, req) for dep in actual.dependencies)
        for req in getattr(wanted, "dependencies", [])
    )


# Only opposing observations rule one another out. Quoted fields, for
# example, can also contain embedded newlines. Never use an unrelated label
# as proof that a known failure is irrelevant.
OPPOSITES = {
    frozenset(pair)
    for pair in (
        ("plain-fields", "quoted-fields"),
        ("plain-fields", "embedded-newline"),
        ("leading-space", "trailing-space"),
        ("early-expiry", "late-expiry"),
        ("case-sensitive", "case-insensitive"),
    )
}


def compatible_failure(actual, wanted):
    """Missing details on a negative report cannot establish compatibility."""
    if not wanted:
        return True

    # The joint CSV vocabulary partitions a single logical row. A failure
    # in a different partition cannot establish failure here. Broad legacy
    # labels can still overlap, and no pass transfers across partitions.
    if (
        joint(actual.condition)
        and joint(wanted.condition)
        and actual.condition != wanted.condition
    ):
        return False

    def shape(label):
        if joint(label):
            return "plain-fields" if label.startswith("csv-plain-") else "quoted-fields"
        return label

    if frozenset((shape(actual.condition), shape(wanted.condition))) in OPPOSITES:
        return False
    for key in ("name", "os", "version", "profile"):
        a, b = getattr(actual, key, None), getattr(wanted, key, None)
        if a and b and a.casefold() != b.casefold():
            return False
    # A regression on a different *known* dependency version does not
    # invalidate a result on the requested one. Unknowns remain conservative.
    for requested in wanted.dependencies:
        for dep in actual.dependencies:
            if (
                dep.name.casefold() == requested.name.casefold()
                and dep.version
                and requested.version
                and dep.version.casefold() != requested.version.casefold()
            ):
                return False
    return True


def summary(
    r,
    wanted=None,
    replaced_by=None,
    *,
    review_db=None,
    selection=None,
    missing_joint=None,
    retested=False,
):
    # A malformed negative report must not be dismissed as a different version.
    environments = [
        r.problem.environment,
        *(e.data.environment for e in r.events if not isinstance(e.data, Link)),
    ]
    if wanted is not None:
        environments.append(wanted)
    if any(
        env.dependencies and repeated_dependency(env.dependencies)
        for env in environments
    ):
        return dict(
            id=r.id,
            title=r.problem.title,
            privacy=r.problem.privacy,
            status="superseded" if replaced_by else "withheld",
            solution=None,
            warnings=["ambiguous dependency list"],
            superseded_by=replaced_by or [],
            failures=sum(
                isinstance(e.data, Attempt) and e.data.result == "failed"
                for e in r.events
            ),
        )
    checks = [e for e in r.events if isinstance(e.data, Check)]
    warnings = []
    if replaced_by:
        warnings.append("superseded")
    effects = None
    if review_db is not None:
        effects = reviews.assess(review_db, r, wanted, checks, compatible_failure)
        warnings.extend(effects.notes)
    elif any(c.data.result == "outdated" for c in checks):
        warnings.append("outdated evidence")
    if not effects and any(c.data.result == "failed" for c in checks):
        warnings.append("conflict")
    if not effects and any(c.data.result == "mismatch" for c in checks):
        warnings.append("conditional rejection")
    if not (wanted and wanted.condition) and any(
        not isinstance(e.data, Link) and e.data.environment.condition for e in r.events
    ):
        warnings.append("specify input condition")
    choices = []
    # A missing profile must not silently fall back to unscoped evidence
    # once the history contains an input-specific observation.
    needs_profile = bool(
        r.problem.environment.profile
        or any(
            e.data.environment.profile for e in r.events if not isinstance(e.data, Link)
        )
    )
    if needs_profile and not (wanted and wanted.profile):
        warnings.append("input profile required")
    for e in r.events:
        d = e.data
        if (
            (needs_profile and not (wanted and wanted.profile))
            or not isinstance(d, Attempt)
            or d.result != "succeeded"
        ):
            continue
        tests = [c for c in checks if c.data.target == e.seq]
        if effects:
            if e.seq in effects.blocked:
                continue
            if e.seq in effects.basis:
                tests = [c for c in tests if c.seq == effects.basis[e.seq]]
        elif any(
            c.data.result != "passed" and compatible_failure(c.data.environment, wanted)
            for c in tests
        ):
            continue
        passes = [
            c
            for c in tests
            if c.data.result == "passed" and fits(c.data.environment, wanted)
        ]
        if any(
            isinstance(later.data, Attempt)
            and later.data.correction_for == e.seq
            and later.data.result == "succeeded"
            and fits(later.data.environment, wanted)
            for later in r.events
        ):
            continue
        if not (passes or fits(d.environment, wanted)):
            continue
        # A group of single-feature passes is never evidence of a joint input.
        if wanted and joint(wanted.condition):
            origin = (
                wanted
                if d.environment.condition
                else wanted.model_copy(update={"condition": None})
            )
            # Under an explicit transfer request, include competing retested
            # methods too. Every joint pass must still match the destination.
            if not d.assessment or not (
                reviews.exact(origin, d.environment)
                or (retested and reviews.comparable(d.environment, origin))
            ):
                continue
            passes = [
                c
                for c in passes
                if reviews.exact(c.data.environment, wanted)
                and d.assessment.same_task(c.data.assessment)
            ]
            if not passes:
                if missing_joint is not None:
                    missing_joint.add(e.seq)
                if "joint check required" not in warnings:
                    warnings.append("joint check required")
                continue
        # Prefer a pass on the exact input condition over evidence that never specified it.
        if wanted and wanted.condition:
            exact = [
                c for c in passes if c.data.environment.condition == wanted.condition
            ]
            if exact or d.environment.condition == wanted.condition:
                passes = exact
        local = [c for c in passes if c.execution == "local-fixture"]
        chosen = local or passes
        evidence_env = (chosen[-1].data if chosen else d).environment
        exact_condition = bool(
            wanted and wanted.condition and evidence_env.condition == wanted.condition
        )
        choices.append(
            ((2 if local else int(bool(passes)), exact_condition), e.seq, d, chosen)
        )
    best = max(choices) if choices and not replaced_by else None
    alternatives = []
    if best:
        # Do not let event order settle competing, equally supported claims.
        unique = {}
        for strength, seq, action, checks_for_action in choices:
            if strength == best[0]:
                unique[action.approach] = dict(id=r.id, seq=seq)
        if len(unique) > 1:
            warnings.append("competing approaches")
            alternatives = list(unique.values())[:3]
            best = None
    status = "superseded" if replaced_by else "unverified"
    solution = None
    if best:
        strength, seq, d, tests = best
        if selection is not None and tests:
            selection.append(tests[-1])
        status = (
            "locally reproduced"
            if strength[0] == 2
            else "reported reproduction"
            if tests
            else "self-reported"
        )
        if wanted and wanted.condition and not strength[1]:
            warnings.append("condition untested")
        solution = dict(
            seq=seq,
            approach=d.approach,
            environment=(tests[-1].data if tests else d).environment.model_dump(
                exclude_none=True
            ),
            checked_at=tests[-1].at if tests else None,
        )
    elif not replaced_by and (
        warnings
        or (
            wanted
            and any(
                isinstance(event.data, Attempt) and event.data.result == "succeeded"
                for event in r.events
            )
        )
    ):
        # An existing fix that does not fit is different from a never-solved problem.
        status = "withheld"
    if wanted and not best and not alternatives:
        warnings.append("no supported match")
    return dict(
        id=r.id,
        title=r.problem.title,
        **({"alternatives": alternatives} if alternatives else {}),
        privacy=r.problem.privacy,
        status=status,
        solution=solution,
        warnings=warnings,
        superseded_by=replaced_by or [],
        failures=sum(
            isinstance(e.data, Attempt) and e.data.result == "failed" for e in r.events
        ),
    )


def index_text(r):
    p = r.problem
    terms = [
        p.domain,
        *p.keywords,
        p.description,
        p.error or "",
        signature(p.error or ""),
    ]
    for d in [p, *(e.data for e in r.events)]:
        if isinstance(d, Link) or (isinstance(d, Check) and d.result == "mismatch"):
            continue
        env = d.environment
        terms.extend([env.os or "", env.profile or ""])
        for pkg in [env, *env.dependencies]:
            terms.extend([pkg.name, pkg.version or ""])
        if isinstance(d, Attempt):
            terms.extend([d.approach, d.explanation or ""])
        if hasattr(d, "evidence"):
            terms.append(d.evidence.observed)
    return " ".join(terms)


def validated_candidate(key, body):
    record = stored_record(key, body, inspect_legacy=True)
    return record, cues(record.problem)


def check_schema(db, *, empty=False):
    objects = db.execute("SELECT name,sql,type FROM sqlite_master").fetchall()
    if empty and not objects:
        return False
    tables = {name: sql for name, sql, kind in objects if kind == "table"}
    for table, expected in (
        ("records", ("id", "fingerprint", "body")),
        ("idx", ("id", "title", "body")),
        ("replacements", ("old", "new")),
    ):
        if (
            table not in tables
            or tuple(r[1] for r in db.execute(f"PRAGMA table_info({table})"))
            != expected
        ):
            raise ValueError("Not an experience library")
    if "using fts5" not in tables["idx"].lower():
        raise ValueError("Missing search index")
    return True


class Store:
    def __init__(
        self,
        path=":memory:",
        *,
        encoder=None,
        cautious_search=False,
        max_check_age_days=None,
        reviewed=False,
        anchor=None,
        readonly=False,
        existing_writer=False,
    ):
        if max_check_age_days is not None and (
            type(max_check_age_days) is not int or not 1 <= max_check_age_days <= 36500
        ):
            raise ValueError("Expected 1 to 36500 days")
        self.max_check_age_days = max_check_age_days
        self.cautious_search = cautious_search
        self.reviewed = reviewed
        self.encoder = encoder
        self.readonly = readonly or anchor is not None
        self._file = None
        if existing_writer and (self.readonly or path == ":memory:"):
            raise ValueError("Use an existing writable library")
        if path != ":memory:" and not self.readonly:
            from .lineage import check_name, check_new, file_id

            source = Path(path)
            check_name(source)
            if not existing_writer and not source.exists():
                source.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                try:
                    check_new(source)
                except ValueError:
                    # A concurrent creator may already have a live journal.
                    # Only join a real, unaliased file. Never create beside an
                    # orphaned sidecar or remove another writer's journal.
                    file_id(source)
                else:
                    try:
                        source.touch(mode=0o600, exist_ok=False)
                    except FileExistsError:
                        pass
            self._file = (source, file_id(source))
        # A private bounded cache for read paths only. Use the body as the key
        # to respect edits by other connections without trusting timestamps.
        self._validated = lru_cache(maxsize=256)(validated_candidate)
        self.checkpoint = None
        if anchor is not None:
            from .lineage import Checkpoint, connect

            if not reviewed or path == ":memory:":
                raise ValueError("Anchored reads need a reviewed file")
            self.checkpoint = Checkpoint(path, anchor)
            self.db = connect(Path(path), "ro")
            try:
                with self.checkpoint.snapshot(self.db):
                    pass
            except BaseException:
                self.db.close()
                raise
            return
        if readonly:
            from .lineage import connect, file_id

            source = Path(path)
            identity = file_id(source)
            self.db = connect(source, "ro")
            try:
                self._file = (source, identity)
                self.guard()
                check_schema(self.db)
            except BaseException:
                self.db.close()
                raise
            return
        if existing_writer:
            from .lineage import connect

            self.db = connect(source, "rw")
        else:
            self.db = sqlite3.connect(path, timeout=5)
        try:
            self.db.execute("PRAGMA trusted_schema=OFF")
            self.guard()
            if existing_writer:
                check_schema(self.db)
                self.db.execute("SELECT 1 FROM scopes LIMIT 1")
                if self.db.execute("SELECT 1 FROM scope_dirty LIMIT 1").fetchone():
                    raise ValueError("Scope refresh required")
            elif check_schema(self.db, empty=True):
                scopes.install(self.db)
            else:
                self._install()
            self.guard()
        except BaseException:
            self.db.close()
            raise

    def _install(self):
        # A failed FTS or scope creation must leave no partial schema.
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.guard()
            if not check_schema(self.db, empty=True):
                self.db.execute(
                    "CREATE TABLE records(id TEXT PRIMARY KEY, fingerprint TEXT UNIQUE, body TEXT)"
                )
                self.db.execute(
                    "CREATE VIRTUAL TABLE idx USING fts5(id UNINDEXED,title,body, tokenize='porter unicode61')"
                )
                self.db.execute(
                    "CREATE TABLE replacements(old TEXT,new TEXT,PRIMARY KEY(old,new))"
                )
                scopes.install_locked(self.db)
            self.guard()

    def guard(self):
        if self._file:
            from .lineage import file_id

            source, identity = self._file
            if file_id(source) != identity:
                raise ValueError("Library changed. Reopen the connection.")

    @contextmanager
    def snapshot(self):
        self.guard()
        with self.db:
            self.db.execute("BEGIN")
            yield
        self.guard()

    def close(self):
        self._validated.cache_clear()
        self.db.close()

    def get(self, key):
        row = self.db.execute("SELECT body FROM records WHERE id=?", (key,)).fetchone()
        if not row:
            raise ValueError("unknown record")
        return stored_record(key, row[0], inspect_legacy=True)

    def brief(self, key, wanted=None, *, _capture=None):
        record = self.get(key)
        if _capture is not None:
            _capture[key] = record
        return self._brief_record(record, wanted)

    def _brief_record(
        self, record, wanted, *, selection=None, missing_joint=None, retested=False
    ):
        """Use a parsed record in the caller's snapshot. Only a surviving solution counts."""
        return self._require_recent(
            summary(
                record,
                wanted,
                self.replacements(record.id),
                selection=selection,
                missing_joint=missing_joint,
                retested=retested,
                review_db=self.db if self.reviewed else None,
            )
        )

    def _require_recent(self, item):
        """Screen the selected pass, leaving old evidence and conflicts intact."""
        if self.max_check_age_days is None or not item["solution"]:
            return item
        stamp = item["solution"]["checked_at"]
        reason = "passing check required"
        if stamp:
            age = datetime.fromisoformat(now()) - datetime.fromisoformat(stamp)
            if timedelta(0) <= age <= timedelta(days=self.max_check_age_days):
                return item
            reason = (
                "future check timestamp" if age < timedelta(0) else "recheck required"
            )
        item.update(status="withheld", solution=None)
        item["warnings"].append(reason)
        return item

    def replacements(self, key):
        return [
            row[0]
            for row in self.db.execute(
                "SELECT new FROM replacements WHERE old=? ORDER BY new", (key,)
            )
        ]

    @staticmethod
    def content_key(title, software, error):
        return json.dumps([title, software, error or ""], ensure_ascii=True).lower()

    @classmethod
    def fingerprint(cls, p):
        return cls.content_key(p.title, p.environment.name, p.error)

    def _save(self, record, *, existing=False):
        self.guard()
        r = Record.model_validate(record.model_dump())
        fingerprint = self.fingerprint(r.problem)
        if existing:
            self.db.execute(
                "UPDATE records SET body=? WHERE id=?",
                (r.model_dump_json(exclude_none=True), r.id),
            )
        else:
            self.db.execute(
                "INSERT INTO records VALUES(?,?,?)",
                (r.id, fingerprint, r.model_dump_json(exclude_none=True)),
            )
        scopes.replace(self.db, r, index_text(r), existing=existing)
        self.guard()

    def _new_id(self):
        return "exp_" + secrets.token_hex(8)

    def _timestamp(self):
        return now()

    def _new_record(self, problem: Problem):
        return Record(
            schema_version="1.5"
            if joint(problem.environment.condition)
            else "1.3"
            if problem.agent.needs_handoff_schema
            else "1.2"
            if problem.environment.condition
            else "1.1"
            if problem.environment.profile
            else "1.0",
            id=self._new_id(),
            created_at=self._timestamp(),
            problem=problem,
        )

    def create(self, problem: Problem):
        with self.db:
            r = self._new_record(problem)
            self._save(r)
            return r.id

    def _link(self, key, d):
        self.get(d.other)
        if d.relation == "supersedes":
            if self.db.execute(
                """WITH RECURSIVE path(x) AS (
                VALUES(?) UNION SELECT new FROM replacements JOIN path ON old=x
            ) SELECT 1 FROM path WHERE x=?""",
                (key, d.other),
            ).fetchone():
                raise ValueError("supersession cycle")
            self.db.execute("INSERT INTO replacements VALUES(?,?)", (d.other, key))

    def _stage(self, r, data, *, fixture=False):
        event = Event(
            seq=len(r.events) + 1,
            at=self._timestamp(),
            data=data,
            execution="local-fixture" if fixture else "reported",
        )
        if r.schema_version == "1.5" or (
            not isinstance(data, Link) and joint(data.environment.condition)
        ):
            r.schema_version = "1.5"
        elif r.schema_version == "1.4" or (
            not isinstance(data, Link) and data.assessment is not None
        ):
            r.schema_version = "1.4"
        elif r.schema_version == "1.3" or data.agent.needs_handoff_schema:
            r.schema_version = "1.3"
        elif not isinstance(data, Link) and data.environment.condition:
            r.schema_version = "1.2"
        elif (
            not isinstance(data, Link)
            and data.environment.profile
            and r.schema_version == "1.0"
        ):
            r.schema_version = "1.1"
        r.events.append(event)
        return event.seq

    def append(self, key, data, *, fixture=False, expected=None):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            r = self.get(key)
            if expected is not None and r != expected:
                raise ValueError("Prior history changed")
            if isinstance(data, Link):
                self._link(key, data)
            seq = self._stage(r, data, fixture=fixture)
            self._save(r, existing=True)
            return seq

    def export(self):
        records = []
        for key, body in self.db.execute("SELECT id,body FROM records ORDER BY rowid"):
            records.append(stored_record(key, body))
        return Bundle(format="aen-1", records=records)

    def restore(self, raw):
        if len(raw.encode("utf-8") if isinstance(raw, str) else raw) > 16_000_000:
            raise ValueError("bundle too large")
        self.guard()
        bundle = Bundle.model_validate(decode(raw))
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.db.execute("SELECT 1 FROM records").fetchone():
                raise ValueError("restore requires empty database")
            seen = set()
            for r in bundle.records:
                if r.id in seen:
                    raise ValueError("duplicate id")
                seen.add(r.id)
                for e in r.events:
                    e.execution = "reported"
                self._save(r)
            for r in bundle.records:
                for e in r.events:
                    if isinstance(e.data, Link):
                        self._link(r.id, e.data)
            from .lineage import reset_on_import

            reset_on_import(self.db)
            self.guard()

    def search(
        self,
        query="",
        environment: Environment | None = None,
        limit=5,
        offset=0,
        *,
        filters: Filters | None = None,
        _capture=None,
    ):
        if len(query) > 300 or not 1 <= limit <= 50 or not 0 <= offset <= 10000:
            raise ValueError("invalid search bounds")
        predicate, params = topics.where(filters)
        q = query.strip().lower()
        if not q:
            rows = self.db.execute(
                "SELECT id FROM records WHERE 1"
                + predicate
                + " ORDER BY rowid LIMIT ? OFFSET ?",
                (*params, limit, offset),
            )
            return [self.brief(k, environment, _capture=_capture) for (k,) in rows]
        if q.startswith("exp_"):
            if (
                offset
                or not self.db.execute(
                    "SELECT 1 FROM records WHERE id=?" + predicate, (q, *params)
                ).fetchone()
            ):
                return []
            return [self.brief(q, environment, _capture=_capture)]
        match = expanded(q) if environment else expression(q)
        terms_wanted = concepts(q)
        direction = conversion_pair(q)
        if not match:
            return []
        rows = scopes.matches(self.db, match, environment, predicate, params)
        # Read one extra score to detect an incomplete tie. No evidence from
        # the overflow row is returned or used to promote a candidate.
        truncated = len(rows) > scopes.CANDIDATE_LIMIT
        tied_at_limit = truncated and rows[0][1] == rows[-1][1]
        rows = rows[: scopes.CANDIDATE_LIMIT]
        vector = None
        if self.encoder:
            vector = self.encoder.embed(q)
            rows = list(rows)
            # Include paraphrases with zero keyword overlap in small stores.
            # Never let a broad query trigger an unbounded embedding job.
            count = self.db.execute("SELECT count(*) FROM records").fetchone()[0]
            if len(rows) < count <= scopes.CANDIDATE_LIMIT:
                extra = self.db.execute(
                    """SELECT records.body,0,'','',records.id FROM records WHERE id NOT IN
                    (SELECT id FROM idx WHERE idx MATCH ?) """
                    + predicate
                    + " ORDER BY records.rowid",
                    (match, *params),
                )
                rows.extend(extra)
        candidates = []
        screening = {}
        has_replacements = bool(
            self.db.execute("SELECT 1 FROM replacements LIMIT 1").fetchone()
        )
        for body, score, title, terms, key in rows:
            r, available = (
                self._validated(key, body)
                if isinstance(body, str) and len(body) <= 8192
                else validated_candidate(key, body)
            )
            # Optional request-local side channel for snapshot projection. Never
            # put full records into summaries or reuse them across requests.
            if _capture is not None:
                _capture[r.id] = r
            scoped = bool(environment and fits(r.problem.environment, environment))
            supported = relevance(q, r.problem, title, terms, scoped)
            lexical_focus = focus(title, terms)
            relevance_score = lexical_focus
            if vector is not None:
                similarity = self.encoder.score(vector, r.problem)
                supported = hybrid_support(
                    supported, similarity, focus(title, "") // 2, q, r.problem.error
                )
                if not supported and not lexical_focus:
                    continue
                relevance_score = min(lexical_focus, 8) * 0.055 + similarity
            if scoped and exact_conversion(direction, r.problem):
                supported = True
            supported, overlap = interpret(terms_wanted, available, supported, scoped)
            reverse = reversed_conversion(direction, r.problem.title)
            wrong_format = incompatible_formats(terms_wanted, available)
            missing_direction = not tagged_direction(direction, r.problem)
            if reverse or wrong_format or missing_direction:
                supported = False
            info = summary(
                r,
                environment,
                self.replacements(r.id) if has_replacements else None,
                review_db=self.db if self.reviewed else None,
            )
            compatible = bool(info["solution"] or scoped)
            if not supported:
                info["solution"] = None
                info.pop("alternatives", None)
                info["warnings"].append(
                    "reverse conversion"
                    if reverse
                    else "different format"
                    if wrong_format
                    else "specify source and target"
                    if missing_direction
                    else "weak text match"
                )
                if info["status"] != "superseded":
                    info["status"] = "withheld"
            exact_error = bool(
                r.problem.error and signature(q) == signature(r.problem.error)
            )
            exact_title = q == r.problem.title.casefold()
            rank = (
                not supported,
                not compatible if environment else False,
                not exact_error,
                not exact_title,
                -len(overlap) if environment else 0,
                -relevance_score,
                score * (1.15 if info["status"] == "locally reproduced" else 1),
                not bool(info["solution"]),
            )
            if self.cautious_search and info["solution"]:
                screening[r.id] = (r.problem, available)
            candidates.append((rank, info, overlap))
        candidates.sort(key=lambda pair: pair[0])
        resolve(candidates)
        page = [item for _, item, _ in candidates[offset : offset + limit]]
        if truncated:
            for item in page:
                if tied_at_limit:
                    item["solution"] = None
                    item.pop("alternatives", None)
                    if item["status"] != "superseded":
                        item["status"] = "withheld"
                    item["warnings"].append("too many equal matches")
                else:
                    item["warnings"].append("candidate limit")
        if self.cautious_search:
            for item in page:
                if not item["solution"]:
                    continue
                problem, available = screening[item["id"]]
                if (
                    not environment
                    or not environment.version
                    or not cautious.enough(q, problem, available)
                ):
                    item.update(status="withheld", solution=None)
                    item["warnings"].append(
                        "version required"
                        if not environment or not environment.version
                        else "insufficient problem terms"
                    )
        return [self._require_recent(item) for item in page]


def resolve(candidates):
    """Do not let BM25 or insertion order decide between indistinguishable symptoms."""
    if len(candidates) < 2:
        return
    rank, first, matched = candidates[0]
    if not first["solution"]:
        return
    # Exact signature ties require inspecting both records, even if one title
    # is a better match. Otherwise group equal title and symptom coverage.
    tied = [first]
    for other, item, overlap in candidates[1:]:
        if other[:3] != rank[:3] or not item["solution"]:
            continue
        # Scoped two-concept hits can share context but disagree on the
        # only remaining symptom. Avoid breaking that tie by term frequency.
        split = (
            rank[4] < 0
            and rank[3]
            and other[3]
            and len(matched) == len(overlap) == 2
            and len(matched & overlap) == 1
        )
        if (
            split
            or not rank[2]
            or (rank[3] == other[3] and overlap == matched and matched)
        ):
            tied.append(item)
    if len({x["solution"]["approach"] for x in tied}) < 2:
        return
    refs = [dict(id=x["id"], seq=x["solution"]["seq"]) for x in tied[:3]]
    for item in tied:
        item.update(status="withheld", solution=None, alternatives=refs)
        item["warnings"].append("ambiguous match")
