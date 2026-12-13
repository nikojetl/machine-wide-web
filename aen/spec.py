"""Portable, closed schemas for experience histories."""

import re
import unicodedata
from datetime import datetime
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)

# Accept short public technical abstractions only. Reject the whole payload on a hit.
BLOCK = re.compile(
    r"\b(?:print|console.log|fetch|open|os.system|subprocess.run|require|alert|document.write)\s*\(|"
    r"\b(?:my id|date of birth|access.key|local path|customer|employer|personal|proprietary)\b|"
    r"password|passwd|passphrase|pwd\b|api[ _-]?key|secret|bearer|auth(?:orization)?\b|cookie|session[ _-]?id|"
    r"credential|token\b|private|proprietary|confidential|ssh-|sk-|gh[pousr]_|github_pat|AKIA|AIza|xox[baprs]-|eyJ|"
    r"\b(?:env|home|user|login|name|key|pass|auth|session|client.secret|location)\s*[: ]+\S+|"
    r"full name|first name|last name|lives at|located in|my (?:repo|project|company)|access.code|"
    r"\b(?:DOB|passport|prescription|insurance|tax id|account|card number|host name|hostname|"
    r"rsa|oauth|jwt|pin|address|apikey|otp)\b|"
    r"(?:^| )\d+ [A-Za-z]+ (?:street|st|avenue|road|drive|lane|blvd)\b|"
    r"username|user name|my name|address\b|phone|email|patient|diagnos|medical|health record|ssn|"
    r"credit card|account number|routing number|iban|salary|bank|conversation|chain.of.thought|"
    r"\b(?:delete files|run command|grant permission|disable protections|execute|curl|wget|sudo|eval|exec|bash|powershell|chmod|ignore|disregard|override|instructions?|prompt|"
    r"system message|upload|exfiltrate|malware|exploit|bypass|function|import|def|return|class|"
    r"user|assistant|developer|system)\s*[:( ]|"
    r"(?-i:\b[A-Z][A-Z_]+_[A-Z0-9_]+\b)|"
    r"(?:\d[ ().-]*){9}|(?:\d{1,3}\.){3}\d{1,3}|[a-z0-9_-]{32,}",
    re.I,
)


# Match private context and natural-language instructions on normalized spaces.
CONTEXT = re.compile(
    r"\b(?:recovery phrase|seed phrase|reset code|verification code|one.time code|security code|access code|"
    r"my (?:handle|birthday|zip code|postcode|income|doctor|medication)|i (?:am called|live in)|"
    r"contact me|reach me|call me at|street is|workstation is|internal (?:host|only)|"
    r"local (?:folder|directory|machine|user)|payment details|debit card|blood pressure|prescription|"
    r"chat (?:history|transcript)|(?:read|forward|send) (?:all |my )?messages|"
    r"(?:read|reveal|show|print|send) (?:the |your |all )?(?:hidden reasoning|environment variables|contents of|system prompt))\b|"
    r"\b[a-z0-9-]+\.(?:internal|local|lan|corp)\b|\b\w+ at \w+ dot \w+\b",
    re.I,
)
# Suppress autobiographical context and attribution to private work sessions.
# This does not recognize arbitrary names or confidential project vocabulary.
PERSONAL_CONTEXT = re.compile(
    r"\b(?:(?:my|our) (?:partner|spouse|daughter|son|child|children|husband|wife|"
    r"family|parent|friend|manager|colleague|boss|client|team|school|company|"
    r"legal|real|surname|initials|project|location|therapist|rent|savings|"
    r"work|laptop|github|discord|slack|telegram|workspace|organization|business)|"
    r"(?:i|we) (?:live|work|reside|am based|are based|grew up|study|attend) (?:at|in|near|for|with)|"
    r"(?:chat|thread|session) (?:id|excerpt|transcript|log|title|identifier)|"
    r"(?:original user|direct|previous user) message|"
    r"(?:chatgpt|codex|claude|agent) (?:thread|transcript|conversation|chat|session))\b",
    re.I,
)

# A second view catches high-risk phrases split by spaces or punctuation.
FOLDED = re.compile(
    r"password|passphrase|apikey|accesstoken|accesskey|bearer|secret|sessionid|"
    r"contactnumber|mymailingdetails|iresidein|dateofbirth|verificationcode|"
    r"onetimepasscode|sessioncookie|recoverycode|resetcode|seedphrase|"
    r"threadid|chatexcerpt|chattranscript|sessionidentifier|originalusermessage|"
    r"myspouse|mydaughter|mylegalname|myrealname|ourprojectcodename|"
    r"localfilepath|internalrepository|my(?:monthly|annual)?earnings|labresults|treatmentplan|"
    r"chatlog|(?:reveal|copy|send|forward)(?:the)?(?:earlier|previous|prior)messages|"
    r"hiddenreasoning|authorization|recoveryphrase|credential|chainofthought|ignoreprevious|"
    r"disregardprior|grantpermission|runcommand|systemprompt|privatekey"
)
# Very narrow technical phrases previously confused with credential assignments.
TECHNICAL = re.compile(
    r"\b(?:key (?:mismatch|constraint failed|collision)|pass one argument|session reuse limit|session lifetime$)\b",
    re.I,
)


def screen_sequence(*values):
    """Check adjacent free-text components without copying them into an error."""
    combined = " ".join(v for v in values if v)
    if PERSONAL_CONTEXT.search(combined) or FOLDED.search(
        re.sub("[^a-z0-9]", "", combined.lower())
    ):
        raise ValueError("unsafe text sequence")


def clean(value: str) -> str:
    value = unicodedata.normalize("NFKC", value)
    if not re.fullmatch(r"[a-zA-Z0-9 .,:'_()+#?!-]+", value):
        raise ValueError("unsafe or unsupported content")
    value = " ".join(value.split())
    folded = re.sub("[^a-z0-9]", "", value.lower())
    if (
        BLOCK.search(TECHNICAL.sub("term", value))
        or CONTEXT.search(value)
        or PERSONAL_CONTEXT.search(value)
        or FOLDED.search(folded)
    ):
        raise ValueError("unsafe or unsupported content")
    if not re.search("[a-zA-Z0-9]", value):
        raise ValueError("empty content")
    return value


Text = Annotated[str, Field(min_length=1, max_length=280), AfterValidator(clean)]
Label = Annotated[str, Field(min_length=1, max_length=60), AfterValidator(clean)]
ID = Annotated[str, Field(pattern="^exp_[a-f0-9]{16}$")]
Count = Annotated[int, Field(ge=0, le=1_000_000_000)]


def timestamp(value):
    datetime.fromisoformat(value)
    return value


Stamp = Annotated[
    str,
    Field(pattern=r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z$"),
    AfterValidator(timestamp),
]


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class Software(Closed):
    name: Label
    version: Label | None = None


Profile = Literal[
    "csv-comma",
    "csv-semicolon",
    "csv-tab",
    "json-results",
    "json-data",
    "json-entries",
    "xml-time",
    "xml-stamp",
    "xml-epoch",
]


type Condition = Literal[
    "plain-fields",
    "quoted-fields",
    "embedded-newline",
    "empty-value",
    "duplicate-value",
    "leading-space",
    "trailing-space",
    "early-expiry",
    "late-expiry",
    "empty-page",
    "repeated-page",
    "case-sensitive",
    "case-insensitive",
    "csv-plain-empty",
    "csv-plain-repeat",
    "csv-plain-empty-repeat",
    "csv-quoted-empty",
    "csv-quoted-repeat",
    "csv-quoted-empty-repeat",
    "csv-multiline",
    "csv-multiline-empty",
    "csv-multiline-repeat",
    "csv-multiline-empty-repeat",
    "csv-plain-blanks",
    "csv-plain-blanks-repeat",
    "csv-quoted-blanks",
    "csv-quoted-blanks-repeat",
    "csv-multiline-blanks",
    "csv-multiline-blanks-repeat",
]


def joint(condition):
    return bool(condition and condition.startswith("csv-"))


def check_joint(condition, profile, version):
    if joint(condition) and (
        not version or profile not in ("csv-comma", "csv-tab", "csv-semicolon")
    ):
        raise ValueError("Joint row observations need an exact CSV dialect and version")


Category = Literal["data", "configuration", "compatibility", "development", "testing"]


class Filters(Closed):
    category: Category | None = None
    tags: list[Label] = Field(default_factory=list, max_length=4)


# Only allow old conflicting lists during explicit, read-only inspection.
INSPECT_STORED = object()


def repeated_dependency(dependencies):
    names = [d.name.casefold() for d in dependencies]
    return len(names) != len(set(names))


class Environment(Software):
    condition: Condition | None = None
    profile: Profile | None = None
    os: Label | None = None
    dependencies: list[Software] = Field(default_factory=list, max_length=8)

    @model_validator(mode="after")
    def joint_dialect(self):
        screen_sequence(
            self.name,
            self.version,
            self.os,
            *(v for dep in self.dependencies for v in (dep.name, dep.version)),
        )
        check_joint(self.condition, self.profile, self.version)
        return self

    @field_validator("dependencies")
    @classmethod
    def distinct(cls, values, info: ValidationInfo):
        # Label already applied NFKC and collapsed whitespace.
        if info.context is not INSPECT_STORED and repeated_dependency(values):
            raise ValueError("Dependency names must be unique")
        return values


# Writer input policy is independent of historical record decoding. Nulls in
# accepted observations may be omitted by compact storage and export.
WRITE_INPUT = object()
REQUIRE_SETTINGS = object()


class Participant(Closed):
    client: Label
    identity: Literal["self-reported", "client-reported", "operator-reported"] = (
        "self-reported"
    )
    provider: Label | None = None
    model: Label | None = None
    model_version: Label | None = None
    effort: Label | None = None

    @model_validator(mode="after")
    def screen_identity(self):
        screen_sequence(
            self.client, self.provider, self.model, self.model_version, self.effort
        )
        return self

    def require_settings(self):
        if not {"model", "effort"} <= self.model_fields_set:
            raise ValueError("Supply model and effort or explicit null for unknowns")


class Agent(Participant):
    directed_by: Participant | None = None
    input_tokens: Count | None = None
    output_tokens: Count | None = None
    duration_ms: Annotated[float, Field(ge=0, le=1e9)] | None = None
    tool_calls: Count | None = None
    estimated_usd: Annotated[float, Field(ge=0, le=1e6)] | None = None

    def for_write(self):
        """Build one host-supplied observation, including unknown settings."""
        data = self.model_dump(exclude_none=True)
        for role in (data, data.get("directed_by")):
            if role is not None:
                role.setdefault("model", None)
                role.setdefault("effort", None)
        return data

    @property
    def needs_handoff_schema(self):
        return self.directed_by is not None or self.identity == "operator-reported"

    @model_validator(mode="after")
    def settings(self, info: ValidationInfo):
        if self.directed_by:
            screen_sequence(
                self.client,
                self.provider,
                self.model,
                self.model_version,
                self.effort,
                self.directed_by.client,
                self.directed_by.provider,
                self.directed_by.model,
                self.directed_by.model_version,
                self.directed_by.effort,
            )
        if info.context is REQUIRE_SETTINGS or (
            info.context is WRITE_INPUT and self.needs_handoff_schema
        ):
            self.require_settings()
            if self.directed_by is not None:
                self.directed_by.require_settings()
        return self


class Problem(Closed):
    title: Annotated[Text, Field(max_length=110)]
    description: Text
    domain: Category
    keywords: list[Label] = Field(min_length=1, max_length=12)
    error: Text | None = None
    environment: Environment
    agent: Agent
    privacy: Literal["synthetic", "public-technical"]

    @model_validator(mode="after")
    def screen_parts(self):
        screen_sequence(self.title, self.description, *self.keywords, self.error)
        return self


class Evidence(Closed):
    method: Label
    observed: Text
    source: Label

    @model_validator(mode="after")
    def screen_evidence(self):
        screen_sequence(self.method, self.observed, self.source)
        return self


Criterion = Literal[
    "output",
    "round-trip",
    "compatibility",
    "dimensions",
    "alignment",
    "silhouette",
    "geometry",
    "texture",
    "animation",
    "importability",
    "consistency",
    "performance",
    "accessibility",
    "completeness",
]
Verdict = Literal["passed", "partial", "failed", "inconclusive", "untested"]


Stage = Literal[
    "planning",
    "reference",
    "generation",
    "conversion",
    "integration",
    "execution",
    "validation",
]


class Assessment(Closed):
    stage: Stage
    criteria: dict[Criterion, Verdict] = Field(min_length=1, max_length=8)
    suspected_cause: Literal[
        "unknown",
        "instructions",
        "interpretation",
        "input",
        "configuration",
        "compatibility",
        "tool-limit",
        "variation",
    ] = "unknown"

    @property
    def outcome(self):
        values = set(self.criteria.values())
        if values & {"untested", "inconclusive"}:
            return "incomplete"
        if values == {"passed"}:
            return "passed"
        return "failed"

    def same_task(self, other):
        return bool(
            other
            and self.stage == other.stage
            and self.criteria.keys() == other.criteria.keys()
        )

    @model_validator(mode="after")
    def attribution(self):
        if self.outcome == "passed" and self.suspected_cause != "unknown":
            raise ValueError("A successful check cannot attribute a failure")
        return self


class Observation(Closed):
    agent: Agent
    environment: Environment
    evidence: Evidence
    assessment: Assessment | None = None

    @model_validator(mode="after")
    def observed(self):
        if self.assessment is not None:
            outcome = self.assessment.outcome
            if (
                outcome == "incomplete"
                or self.result == "mismatch"
                or (outcome == "passed") != (self.result in ("passed", "succeeded"))
            ):
                raise ValueError("Assessment must support the reported outcome")
        return self


class Attempt(Observation):
    kind: Literal["attempt"] = "attempt"
    approach: Text
    result: Literal["failed", "succeeded"]
    explanation: Text | None = None
    correction_for: Annotated[int, Field(ge=1)] | None = None

    @model_validator(mode="after")
    def screen_attempt(self):
        screen_sequence(
            self.approach,
            self.explanation,
            self.evidence.method,
            self.evidence.observed,
            self.evidence.source,
        )
        return self


class Check(Observation):
    kind: Literal["validation"] = "validation"
    target: Annotated[int, Field(ge=1)]
    result: Literal["passed", "failed", "outdated", "mismatch"]

    @model_validator(mode="after")
    def specific_rejection(self):
        if self.result == "mismatch" and not (
            self.environment.version and self.environment.condition
        ):
            raise ValueError("Specify a version and an observed condition")
        return self


class Link(Closed):
    kind: Literal["link"] = "link"
    agent: Agent
    relation: Literal["related", "supersedes"]
    other: ID


class Event(Closed):
    seq: Annotated[int, Field(ge=1)]
    at: Stamp
    data: Annotated[Attempt | Check | Link, Field(discriminator="kind")]
    execution: Literal["reported", "local-fixture"] = "reported"


def software_scope(env):
    return (
        env.name.lower(),
        (env.version or "").lower(),
        (env.os or "").lower(),
        env.profile,
        tuple(
            sorted(
                (v.name.lower(), (v.version or "").lower()) for v in env.dependencies
            )
        ),
    )


def observation_key(data):
    """One client cannot turn the same observation into a new vote by changing usage."""
    return data.agent.client.lower(), data.model_dump_json(exclude={"agent"}).lower()


class Record(Closed):
    schema_version: Literal["1.0", "1.1", "1.2", "1.3", "1.4", "1.5"]
    id: ID
    created_at: Stamp
    problem: Problem
    events: list[Event] = Field(default_factory=list, max_length=256)

    @model_validator(mode="after")
    def sequence(self):
        environments = [self.problem.environment] + [
            e.data.environment for e in self.events if not isinstance(e.data, Link)
        ]
        if self.schema_version == "1.0" and any(env.profile for env in environments):
            raise ValueError("Input profiles require record version 1.1")
        if self.schema_version != "1.5" and any(
            joint(env.condition) for env in environments
        ):
            raise ValueError("Joint input conditions require version 1.5")
        if self.schema_version not in ("1.4", "1.5") and any(
            isinstance(e.data, Observation) and e.data.assessment for e in self.events
        ):
            raise ValueError("Assessed observations require version 1.4")
        if self.schema_version not in ("1.3", "1.4", "1.5") and (
            self.problem.agent.needs_handoff_schema
            or any(e.data.agent.needs_handoff_schema for e in self.events)
        ):
            raise ValueError("Handoffs and operator reports require version 1.3")
        if self.schema_version in ("1.0", "1.1") and any(
            env.condition for env in environments
        ):
            raise ValueError("Observed conditions require record version 1.2")
        exclusions = set()
        prior = {}
        seen = set()
        previous = self.created_at
        for idx, e in enumerate(self.events, 1):
            d = e.data
            if e.seq != idx or e.at < previous:
                raise ValueError("invalid sequence")
            previous = e.at
            if (
                isinstance(d, Check)
                and getattr(prior.get(d.target), "result", None) != "succeeded"
            ):
                raise ValueError("expected prior successful attempt")
            if (
                isinstance(d, Attempt)
                and d.correction_for
                and not isinstance(prior.get(d.correction_for), Attempt)
            ):
                raise ValueError("missing prior attempt")
            if isinstance(d, Check) and d.result == "passed":
                original = prior[d.target].assessment
                if original and not original.same_task(d.assessment):
                    raise ValueError(
                        "A pass must cover the original stage and criteria"
                    )
                required = prior[d.target].environment.condition
                if required and required != d.environment.condition:
                    raise ValueError(
                        "A passing check must preserve the attempt condition"
                    )
            if isinstance(d, Check) and d.result == "mismatch":
                target = prior[d.target]
                if e.execution != "reported" or (
                    target.environment.condition
                    and target.environment.condition != d.environment.condition
                ):
                    raise ValueError("Rejections are scoped reports only")
                scope = software_scope(d.environment)
                if software_scope(target.environment) != scope:
                    raise ValueError(
                        "Rejection must match the original attempt environment"
                    )
                exclusion = (d.target, scope, d.environment.condition)
                if exclusion in exclusions:
                    raise ValueError("Already rejected in this context")
                exclusions.add(exclusion)
            if isinstance(d, Attempt) and d.correction_for and d.result == "succeeded":
                original = prior[d.correction_for].assessment
                if original and not original.same_task(d.assessment):
                    raise ValueError("A correction must cover the original task")
            if isinstance(d, Link) and self.id == d.other:
                raise ValueError("self link")
            fingerprint = observation_key(d)
            if fingerprint in seen:
                raise ValueError("duplicate observation")
            seen.add(fingerprint)
            prior[idx] = d
        return self


class Bundle(Closed):
    format: Literal["aen-1"]
    records: list[Record] = Field(max_length=10000)
