"""Offline single-attempt validation. These functions never write to a library."""

import json
import platform
import re
import secrets
import sqlite3
import time
from collections import Counter
from pathlib import Path
from typing import Annotated, Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import Field, model_validator

from .fixtures import API, BOM, CSV, INI
from .portable_worker import OPERATIONS, SCENARIOS, check, digest
from .spec import ID, Attempt, Closed, Record
from .verification import HEX, VERSION, canonical

WORKER = Path(__file__).with_name("portable_worker.py").resolve()
PIN = "b5fed4417126ae78c332780b92c691abd47b13228ee1fd53368ad0f5c4dd69ea"
TTL = 86400
MAX_LINE = 2048
CaseName = Literal[
    "catalog-1", "catalog-2", "table-semicolon", "table-comma", "config-1", "document-1"
]
Operation = Literal[
    "results",
    "root",
    "nested",
    "comma",
    "semicolon",
    "tab",
    "truthy",
    "boolean",
    "yes",
    "ascii",
    "utf8",
    "utf8-sig",
]
SCOPES = {
    (API, "1.0"): "catalog-1",
    (API, "2.0"): "catalog-2",
    (CSV, "1.0"): "table-semicolon",
    (INI, "1.0"): "config-1",
    (BOM, "1.0"): "document-1",
}


class Target(Closed):
    id: ID
    seq: int = Field(ge=1, le=256)
    scenario: CaseName | None = None


class Specification(Closed):
    protocol: Literal["aen-check-1"]
    id: ID
    seq: int = Field(ge=1, le=256)
    revision: HEX
    worker: Literal[PIN]
    scenario: CaseName
    operation: Operation

    @model_validator(mode="after")
    def validate_operation(self):
        if self.operation not in OPERATIONS[SCENARIOS[self.scenario]]:
            raise ValueError("Different fixture family")
        return self


class Challenge(Closed):
    nonce: HEX
    key: HEX
    spec: Specification


class Observation(Closed):
    protocol: Literal["aen-check-receipt-1"]
    request: HEX
    worker: Literal[PIN]
    python: VERSION
    os: Literal["Darwin", "Linux", "Windows"]
    results: Annotated[list[bool], Field(min_length=2, max_length=2)]


class Signed(Closed):
    payload: Observation
    signature: Annotated[str, Field(pattern="^[0-9a-f]{128}$")]


class Formats(Closed):
    challenge: Challenge
    receipt: Signed


class Archive(Closed):
    protocol: Literal["aen-review-1"]
    records: Annotated[list[Record], Field(min_length=1, max_length=32)]
    proofs: Annotated[list[Formats], Field(min_length=1, max_length=128)]


def reviewed_worker():
    if digest(WORKER.read_bytes()) != PIN:
        raise ValueError("Worker revision unreviewed")
    return WORKER


def bind(record: Record, target: Target):
    """Restrict to synthetic templates, supported scopes and known recipe names."""
    if record.id != target.id or target.seq > len(record.events):
        raise ValueError("Unknown reference")
    event = record.events[target.seq - 1]
    if not isinstance(event.data, Attempt):
        raise ValueError("Reference an attempt")
    attempt = event.data
    # A review may happen on a different Python installation. Keep the
    # issuer's declared runtime in the binding rather than substituting ours.
    env = record.problem.environment
    if (
        env.os not in ("Darwin", "Linux", "Windows")
        or len(env.dependencies) != 1
        or env.dependencies[0].name != "Python"
        or not re.fullmatch(
            r"[0-9]{1,2}\.[0-9]{1,3}\.[0-9]{1,3}", env.dependencies[0].version or ""
        )
    ):
        raise ValueError("Unsupported issuer")
    runtime = {"os": env.os, "dependencies": env.dependencies}
    pair = next(
        (
            (case, scenario)
            for (case, version), scenario in SCOPES.items()
            if case.problem().model_copy(
                update={"environment": case.env("1.0").model_copy(update=runtime)}
            )
            == record.problem
            and attempt.environment == case.env(version).model_copy(update=runtime)
        ),
        None,
    )
    if not pair:
        raise ValueError("Unknown fixture")
    case, original = pair
    operation = OPERATIONS[SCENARIOS[original]][case.options.index(attempt.approach)]
    # Cover the target and every preceding event, not future observations.
    prefix = record.model_dump(exclude_none=True)
    prefix.pop("schema_version")  # later appends can promote the record container
    prefix["events"] = prefix["events"][: target.seq]
    spec = Specification(
        protocol="aen-check-1",
        id=record.id,
        seq=target.seq,
        revision=digest(canonical(prefix)),
        worker=PIN,
        operation=operation,
        scenario=target.scenario or original,
    )
    return spec, original, attempt.result


def ledger(path=":memory:"):
    db = sqlite3.connect(path, timeout=5)
    db.execute("""CREATE TABLE IF NOT EXISTS checks(
        request TEXT PRIMARY KEY, signer TEXT UNIQUE NOT NULL, issued INTEGER NOT NULL,
        challenge BLOB NOT NULL, original TEXT NOT NULL, recorded TEXT NOT NULL,
        state TEXT NOT NULL, receipt BLOB, received INTEGER, revoked INTEGER)""")
    return db


def issue(db, record, target, key):
    reviewed_worker()
    if not re.fullmatch("[0-9a-f]{64}", key) or len(set(key)) == 1:
        raise ValueError("Invalid public key")
    spec, original, recorded = bind(record, target)
    challenge = Challenge(nonce=secrets.token_hex(32), key=key, spec=spec)
    raw = canonical(challenge.model_dump())
    with db:
        db.execute(
            "INSERT INTO checks VALUES(?,?,?,?,?,?,'pending',NULL,NULL,NULL)",
            (digest(raw), key, int(time.time()), raw, original, recorded),
        )
    return raw


def verify_proof(challenge, receipt):
    """Check internal integrity only. Issuance and freshness require the ledger."""
    obs = receipt.payload
    if digest(canonical(challenge.model_dump())) != obs.request:
        raise ValueError("Wrong request")
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(challenge.key)).verify(
            bytes.fromhex(receipt.signature), canonical(obs.model_dump())
        )
    except InvalidSignature:
        raise ValueError("Signature mismatch") from None


def classify(results, changed, recorded):
    if results[0] != results[1]:
        return "mixed"
    if changed:
        return "changed-pass" if all(results) else "changed-fail"
    return "matched" if all(results) == (recorded == "succeeded") else "disputed"


def audit_archive(raw, *, rerun=False):
    """Recompute bindings offline. Never consume a live challenge or import a record."""
    from .screen import unique

    if len(raw) > 512000:
        raise ValueError("Review too large")
    archive = Archive.model_validate(
        json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    )
    records = {r.id: r for r in archive.records}
    if len(records) != len(archive.records) or set(records) != {
        proof.challenge.spec.id for proof in archive.proofs
    }:
        raise ValueError("Duplicate, missing or unused history")
    seen_keys = set()
    targets = set()
    counts = Counter()
    versions = set()
    issuers = set()
    for proof in archive.proofs:
        request = proof.challenge
        spec = request.spec
        ref = (spec.id, spec.seq, spec.scenario)
        if ref in targets or request.key in seen_keys or spec.id not in records:
            raise ValueError("Duplicate or unknown reference")
        expected, original, recorded = bind(
            records[spec.id], Target(id=spec.id, seq=spec.seq, scenario=spec.scenario)
        )
        if spec != expected:
            raise ValueError("Wrong attempt")
        verify_proof(request, proof.receipt)
        obs = proof.receipt.payload
        counts[classify(obs.results, spec.scenario != original, recorded)] += 1
        versions.add(obs.python)
        issuers.add(records[spec.id].problem.environment.dependencies[0].version)
        targets.add(ref)
        seen_keys.add(request.key)
    report = dict(
        proofs=len(targets),
        counts=dict(counts),
        issuer_python=sorted(issuers),
        reported_python=sorted(versions),
        operator_control="unverified",
        freshness_checked=False,
        trust_changed=False,
    )
    if rerun:
        reviewed_worker()
        mismatches = []
        for proof in archive.proofs:
            spec = proof.challenge.spec
            obs = proof.receipt.payload
            if check(spec.scenario, spec.operation) != obs.results:
                mismatches.append(obs.request)
        report["local_replay"] = dict(
            python=platform.python_version(),
            compared=len(targets),
            mismatches=mismatches,
        )
    return report


def accept(db, raw, read_record):
    if not 0 < len(raw) <= MAX_LINE:
        raise ValueError("Invalid size")
    raw = raw.removesuffix(b"\n").removesuffix(b"\r")
    receipt = Signed.model_validate_json(raw)
    if raw != canonical(receipt.model_dump()):
        raise ValueError("Noncanonical receipt")
    obs = receipt.payload
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT signer,issued,challenge,original,recorded FROM checks WHERE request=? AND state='pending' AND revoked IS NULL",
            (obs.request,),
        ).fetchone()
        if not row:
            raise ValueError("Inactive request")
        signer, issued, request, original, recorded = row
        now = int(time.time())
        challenge = Challenge.model_validate_json(request)
        if (
            not 0 <= now - issued < TTL
            or digest(request) != obs.request
            or challenge.key != signer
        ):
            raise ValueError("Stale request or inconsistent ledger")
        verify_proof(challenge, receipt)
        spec = challenge.spec
        current = read_record(spec.id)
        target = Target(id=spec.id, seq=spec.seq, scenario=spec.scenario)
        if bind(current, target) != (spec, original, recorded):
            raise ValueError("Attempt changed")
        state = classify(obs.results, spec.scenario != original, recorded)
        db.execute(
            "UPDATE checks SET state=?,receipt=?,received=? WHERE request=?",
            (state, raw, now, obs.request),
        )
    return dict(
        state=state,
        request=obs.request,
        id=spec.id,
        seq=spec.seq,
        operation=spec.operation,
        original=original,
        scenario=spec.scenario,
        recorded=recorded,
        results=obs.results,
        reported_python=obs.python,
        reported_os=obs.os,
        operator_control="unverified",
        trust_changed=False,
    )


def revoke(db, key):
    with db:
        if not db.execute(
            "UPDATE checks SET revoked=? WHERE signer=? AND revoked IS NULL",
            (int(time.time()), key),
        ).rowcount:
            raise ValueError("Inactive key")


def status(db):
    return dict(
        db.execute(
            """SELECT CASE WHEN revoked IS NOT NULL THEN 'revoked'
        WHEN state='pending' AND (? - issued NOT BETWEEN 0 AND ?) THEN 'expired'
        ELSE state END AS label, COUNT(*) FROM checks GROUP BY label""",
            (int(time.time()), TTL - 1),
        )
    )
