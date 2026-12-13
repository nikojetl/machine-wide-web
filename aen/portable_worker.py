"""Standalone aen-check-1 receiver. Only the fixed tests below can run."""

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

OPERATIONS = {
    "catalog": ("results", "root", "nested"),
    "table": ("comma", "semicolon", "tab"),
    "config": ("truthy", "boolean", "yes"),
    "document": ("ascii", "utf8", "utf8-sig"),
}
SCENARIOS = {
    "catalog-1": "catalog",
    "catalog-2": "catalog",
    "table-semicolon": "table",
    "table-comma": "table",
    "config-1": "config",
    "document-1": "document",
}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("ascii")


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def check(scenario, operation):
    """Each local contract has a simple case and an additional boundary case."""
    family = SCENARIOS[scenario]
    if operation not in OPERATIONS[family]:
        raise ValueError("Unsupported operation")
    if family == "catalog":

        def extract(rows):
            root = {"items": rows}
            if scenario == "catalog-2":
                root = {"data": root}
            data = json.loads(json.dumps(root))
            return {
                "results": data.get("results"),
                "root": data.get("items"),
                "nested": data.get("data", {}).get("items"),
            }[operation]

        return [extract(rows) == rows for rows in ([{"id": 7}], [{"id": 0}, {"id": 8}])]
    if family == "table":
        sep = ";" if scenario == "table-semicolon" else ","
        delimiter = {"comma": ",", "semicolon": ";", "tab": "\t"}[operation]
        observations = []
        for label in ("pear", "red" + sep + "blue"):
            raw = f'id{sep}label\n7{sep}"{label}"'
            rows = list(csv.reader(io.StringIO(raw), delimiter=delimiter))
            observations.append(rows == [["id", "label"], ["7", label]])
        return observations
    if family == "config":

        def read(text):
            parser = configparser.ConfigParser()
            parser.read_string("[view]\nmode=" + text)
            if operation == "boolean":
                return parser.getboolean("view", "mode")
            value = parser.get("view", "mode")
            return bool(value) if operation == "truthy" else value == "yes"

        return [
            [read(a), read(b)] == [False, True]
            for a, b in (("false", "true"), ("off", "on"))
        ]
    encoding = {"ascii": "ascii", "utf8": "utf-8", "utf8-sig": "utf-8-sig"}[operation]
    results = []
    for row in ({"id": 7}, {"id": 0, "value": "café"}):
        raw = json.dumps(row, ensure_ascii=False).encode("utf-8-sig")
        try:
            results.append(json.loads(raw.decode(encoding)) == row)
        except ValueError:
            results.append(False)
    return results


def validate(request, key, worker):
    if set(request) != {"nonce", "key", "spec"} or request["key"] != key:
        raise ValueError("Invalid challenge")
    spec = request["spec"]
    if set(spec) != {
        "protocol",
        "id",
        "seq",
        "revision",
        "worker",
        "operation",
        "scenario",
    }:
        raise ValueError("Invalid fields")
    if spec["protocol"] != "aen-check-1" or spec["worker"] != worker:
        raise ValueError("Wrong revision")
    if (
        not re.fullmatch("exp_[a-f0-9]{16}", spec["id"])
        or type(spec["seq"]) is not int
        or not 1 <= spec["seq"] <= 256
    ):
        raise ValueError("Invalid reference")
    for value in (request["nonce"], spec["revision"]):
        if not re.fullmatch("[a-f0-9]{64}", value):
            raise ValueError("Invalid digest")
    if spec["operation"] not in OPERATIONS[SCENARIOS[spec["scenario"]]]:
        raise ValueError("Invalid pairing")
    return spec


def main():
    if sys.argv[1:]:
        raise SystemExit(2)
    worker = digest(Path(__file__).read_bytes())
    secret = Ed25519PrivateKey.generate()
    key = secret.public_key().public_bytes_raw().hex()
    print(key, flush=True)
    line = sys.stdin.buffer.readline(2049)
    if len(line) > 2048 or not line.endswith(b"\n"):
        raise SystemExit(2)
    raw = line[:-1].removesuffix(b"\r")
    request = json.loads(raw)
    if canonical(request) != raw:
        raise ValueError("Noncanonical input")
    spec = validate(request, key, worker)
    payload = dict(
        protocol="aen-check-receipt-1",
        request=digest(raw),
        worker=worker,
        python=platform.python_version(),
        os=platform.system(),
        results=check(spec["scenario"], spec["operation"]),
    )
    print(
        canonical(
            dict(payload=payload, signature=secret.sign(canonical(payload)).hex())
        ).decode("ascii")
    )


if __name__ == "__main__":
    try:
        main()
    except (KeyError, TypeError, ValueError, RecursionError):
        raise SystemExit("Rejected check request") from None
