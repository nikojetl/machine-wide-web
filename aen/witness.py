"""Standalone worker. No project imports, data files or contributed instructions."""

import configparser
import csv
import hashlib
import io
import json
import platform
import re
import sys
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def matrix():
    # Independently implemented checks. Compare whole values rather than just
    # the first element. Only these fixed test inputs can be executed.
    result = {}
    for version, raw in (
        ("1.0", '{"items":[{"id":7}]}'),
        ("2.0", '{"data":{"items":[{"id":7}]}}'),
    ):
        parsed = json.loads(raw)
        paths = [
            parsed.get("results"),
            parsed.get("items"),
            parsed.get("data", {}).get("items"),
        ]
        result["catalog-" + version] = [v == [{"id": 7}] for v in paths]

    result["table-1.0"] = [
        list(csv.reader(io.StringIO("id;label\n7;pear"), delimiter=d))
        == [["id", "label"], ["7", "pear"]]
        for d in (",", ";", "\t")
    ]

    config = configparser.ConfigParser()
    config.read_string("[view]\na=false\nb=true")
    names = ("a", "b")
    result["config-1.0"] = [
        [f(k) for k in names] == [False, True]
        for f in (
            lambda k: bool(config.get("view", k)),
            lambda k: config.getboolean("view", k),
            lambda k: config.get("view", k) == "yes",
        )
    ]

    outcomes = []
    for encoding in ("ascii", "utf8", "utf-8-sig"):
        try:
            with io.TextIOWrapper(
                io.BytesIO(b'\xef\xbb\xbf{"id":7}'), encoding=encoding
            ) as stream:
                outcomes.append(json.load(stream) == {"id": 7})
        except ValueError:
            outcomes.append(False)
    result["document-1.0"] = outcomes
    return result


def main():
    if sys.argv[1:] not in ([], ["--peer"]):
        raise SystemExit(2)
    peer = bool(sys.argv[1:])
    key = Ed25519PrivateKey.generate()
    print(key.public_key().public_bytes_raw().hex(), flush=True)
    request = sys.stdin.buffer.readline(150)
    if peer:
        if not request.startswith(b"aen-peer-1 "):
            raise SystemExit(2)
        request = request[len(b"aen-peer-1 ") :]
    if not re.fullmatch(rb"[a-f0-9]{64} [a-f0-9]{64}\n", request):
        raise SystemExit(2)
    nonce, digest = request.decode("ascii").split()
    payload = dict(
        protocol="aen-peer-1" if peer else "aen-replay-1",
        nonce=nonce,
        snapshot=digest,
        worker=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        python=platform.python_version(),
        os=platform.system(),
        results=matrix(),
    )
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    print(
        json.dumps(
            dict(payload=payload, signature=key.sign(raw).hex()),
            sort_keys=True,
            separators=(",", ":"),
        )
    )


if __name__ == "__main__":
    main()
