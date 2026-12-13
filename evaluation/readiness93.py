"""Local portability checks on disposable libraries. No user files or remote reporting."""

import hashlib
import json
import re
import sqlite3
import subprocess
import sys
import tomllib
from contextlib import closing
from pathlib import Path


def require(test):
    if not test:
        raise ValueError("Unexpected check result")


def invoke(command):
    # Only the fixed commands below. Keep subprocess errors and runtime paths local.
    result = subprocess.run(
        ["./run", command],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
        timeout=90,
    )
    return json.loads(result.stdout)


def installation():
    project = tomllib.loads(Path("pyproject.toml").read_text())["project"]
    require(
        project["name"] == "machine-wide-web"
        and re.fullmatch(r"[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}", project["version"])
    )
    schema = Path("docs/experience.schema.json").read_bytes()
    require(json.loads(schema) == invoke("schema"))
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE VIRTUAL TABLE sample USING fts5(text)")
        db.execute("INSERT INTO sample VALUES('temporary example')")
        require(
            db.execute(
                "SELECT count(*) FROM sample WHERE sample MATCH 'example'"
            ).fetchone()
            == (1,)
        )
        require(
            db.execute("""SELECT json_extract('{"n":2}', '$.n')""").fetchone() == (2,)
        )
    return project["version"], hashlib.sha256(schema).hexdigest()


def screening():
    data = invoke("privacy")
    require(data["unsafe"] == 106 and data["controls"] == 64)
    require(data["missed"] == data["false_rejections"] == 0)


def version_change():
    data = invoke("recheck")
    require(
        data["events"] == 7 and data["after"] == {"1.0": 2, "2.0": 6, "3.0": "withheld"}
    )


def combined_inputs():
    data = invoke("joint-replay")
    require(
        data["fresh_row_passed"] is True
        and data["corrected_attempt"] == 6
        and data["passing_check"] == 7
    )
    require(data["unknown_version"] == "withheld")
    for label in (
        "combined",
        "repeated_blanks",
        "two_empty",
        "unconfirmed",
        "extra_feature",
    ):
        require(data["states"][label]["state"] == "withheld")
    require(data["states"]["confirmed"]["state"] == "review")


def recovery():
    data = invoke("startup-replay")
    require(len(data["receivers"]) == 2)
    for result in data["receivers"]:
        require(
            result["after"] == "offered"
            and result["probe"]["controls"]["explicit"]
            == dict(tables_after_failure=0, retry=True)
        )


def report():
    checks = {}
    result = dict(
        format="mww-local-check-1",
        status="failed",
        checks=checks,
        os_family={"darwin": "macOS", "linux": "Linux"}.get(sys.platform, "other"),
        python=".".join(map(str, sys.version_info[:3])),
        sqlite=sqlite3.sqlite_version,
        synthetic=True,
        model_usage=None,
    )
    for name, test in (
        ("installation", installation),
        ("privacy", screening),
        ("version_change", version_change),
        ("combined_inputs", combined_inputs),
        ("recovery", recovery),
    ):
        try:
            value = test()
        except (
            ValueError,
            KeyError,
            TypeError,
            OSError,
            sqlite3.Error,
            subprocess.SubprocessError,
        ):
            checks[name] = "failed"
            return result
        if name == "installation":
            result.update(version=value[0], schema_sha256=value[1])
        checks[name] = "passed"
    result["status"] = "passed"
    return result


if __name__ == "__main__":
    result = report()
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["status"] == "passed" else 1)
