"""Private-pipe handshake and signed local synthetic replay. Never updates trust."""

import hashlib
import json
import platform
import secrets
import select
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Annotated, Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import Field

from .fixtures import API, BOM, CSV, INI
from .spec import Attempt, Check, Closed

WORKER = Path(__file__).resolve().with_name("witness.py")
SUITE = {API: "catalog", CSV: "table", INI: "config", BOM: "document"}
HEX = Annotated[str, Field(pattern="^[a-f0-9]{64}$")]
VERSION = Annotated[str, Field(pattern=r"^[0-9]{1,2}\.[0-9]{1,3}\.[0-9]{1,3}$")]
MATRIX = {"catalog-1.0", "catalog-2.0", "table-1.0", "config-1.0", "document-1.0"}


class Payload(Closed):
    protocol: Literal["aen-replay-1", "aen-peer-1"]
    nonce: HEX
    snapshot: HEX
    worker: HEX
    python: VERSION
    os: Literal["Darwin", "Linux", "Windows"]
    results: dict[str, Annotated[list[bool], Field(min_length=3, max_length=3)]]


class Receipt(Closed):
    payload: Payload
    signature: Annotated[str, Field(pattern="^[a-f0-9]{128}$")]


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("ascii")


def snapshot(bundle):
    return hashlib.sha256(canonical(bundle.model_dump(exclude_none=True))).hexdigest()


def compare(bundle, receipt, pinned_key, nonce, *, peer=False):
    """Check a single pinned transcript. A stored copy does not establish freshness."""
    parsed = Receipt.model_validate(receipt)
    p = parsed.payload
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(pinned_key)).verify(
            bytes.fromhex(parsed.signature), canonical(p.model_dump())
        )
    except InvalidSignature:
        raise ValueError("Invalid signature") from None
    if (
        p.protocol != ("aen-peer-1" if peer else "aen-replay-1")
        or p.nonce != nonce
        or p.snapshot != snapshot(bundle)
        or set(p.results) != MATRIX
        or p.worker != hashlib.sha256(WORKER.read_bytes()).hexdigest()
        or (
            not peer
            and (p.os != platform.system() or p.python != platform.python_version())
        )
    ):
        raise ValueError("Unexpected challenge, snapshot, code or environment")
    seen = set()
    rows = []
    for record in bundle.records:
        case = next((case for case in SUITE if case.problem() == record.problem), None)
        if not case or case in seen:
            raise ValueError("Only the built-in synthetic suite is supported")
        seen.add(case)
        for event in record.events:
            data = event.data
            if event.execution != "local-fixture" or not isinstance(
                data, (Attempt, Check)
            ):
                raise ValueError("Unsupported event")
            attempt = (
                record.events[data.target - 1].data if isinstance(data, Check) else data
            )
            version = data.environment.version
            name = f"{SUITE[case]}-{version}"
            if name not in MATRIX or data.environment != case.env(version):
                raise ValueError("Unsupported environment")
            option = case.options.index(attempt.approach)
            passed = p.results[name][option]
            expected = data.result in ("passed", "succeeded")
            rows.append(
                dict(
                    id=record.id,
                    seq=event.seq,
                    fixture=name,
                    option=option,
                    recorded=data.result,
                    replayed=passed,
                    agrees=passed == expected,
                )
            )
    if seen != set(SUITE) or not rows:
        raise ValueError("Missing demo suite")
    return dict(
        checked=len(rows),
        matched=sum(r["agrees"] for r in rows),
        failed_outcomes=sum(not r["replayed"] for r in rows),
        events=rows,
    )


def exchange(challenge, *, peer=False):
    # The supervisor trusts its own fixed child process, not a key supplied
    # inside a receipt. The private key exists only for this worker lifetime.
    with (
        tempfile.TemporaryDirectory() as sandbox,
        subprocess.Popen(
            [sys.executable, "-I", "-B", str(WORKER), *(["--peer"] if peer else [])],
            cwd=sandbox,
            env={},
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        ) as child,
    ):
        try:
            if not select.select([child.stdout], [], [], 10)[0]:
                raise TimeoutError("Worker failed to start")
            key = child.stdout.readline(66).strip().decode("ascii")
            if len(key) != 64:
                raise ValueError("Missing worker handshake")
            request = challenge(key)
            output, _ = child.communicate((request + "\n").encode("ascii"), timeout=10)
            if child.returncode or len(output) > 8192:
                raise ValueError("Worker failed")
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
    return key, output


def verify(bundle):
    nonce = secrets.token_hex(32)
    key, output = exchange(lambda key: f"{nonce} {snapshot(bundle)}")
    receipt = json.loads(output)
    report = compare(bundle, receipt, key, nonce)
    return dict(
        **report, public_key=key, receipt=receipt, scope="local synthetic replay"
    )
