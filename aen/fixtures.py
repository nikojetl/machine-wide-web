"""Deterministic clients. Only built-in Python functions can run, never payload text."""

import configparser
import csv
import json
import platform
import random
from contextlib import closing
from dataclasses import dataclass
from statistics import median
from time import perf_counter_ns

from .engine import Store
from .spec import Agent, Attempt, Check, Environment, Evidence, Problem, Software


def read_api(option, variant):
    raw = ['{"items":[{"id":7}]}', '{"data":{"items":[{"id":7}]}}'][variant]
    value = json.loads(raw)
    for part in [["results"], ["items"], ["data", "items"]][option]:
        value = value[part]
    return value[0]["id"] == 7


CSV_SAMPLES = ("id;label\n7;pear", "id,label\n7,pear")


def read_csv(option, variant):
    raw = CSV_SAMPLES[variant]
    row = next(csv.DictReader(raw.splitlines(), delimiter=[",", ";", "\t"][option]))
    return row == {"id": "7", "label": "pear"}


def read_config(option, variant):
    def parse(raw):
        parser = configparser.ConfigParser()
        parser.read_string("[view]\ncompact=" + raw)
        section = parser["view"]
        return [
            lambda: bool(section["compact"]),
            lambda: section.getboolean("compact"),
            lambda: section["compact"] == "yes",
        ][option]()

    return parse("false") is False and parse("true") is True


def read_json(option, variant):
    raw = b'\xef\xbb\xbf{"id":7}'
    return json.loads(raw.decode(["ascii", "utf-8", "utf-8-sig"][option])) == {"id": 7}


@dataclass(frozen=True)
class Case:
    title: str
    description: str
    name: str
    domain: str
    words: tuple
    error: str
    options: tuple
    causes: tuple
    test: object
    expected: str

    def env(self, version):
        return Environment(
            name=self.name,
            version=version,
            os=platform.system(),
            dependencies=[Software(name="Python", version=platform.python_version())],
        )

    def problem(self):
        return Problem(
            title=self.title,
            description=self.description,
            domain=self.domain,
            environment=self.env("1.0"),
            keywords=list(self.words),
            error=self.error,
            agent=Agent(client="Agent A"),
            privacy="synthetic",
        )


API = Case(
    "API response changed shape",
    "Read the first item ID from a catalog response. The expected list is missing from the results field.",
    "Catalog API",
    "compatibility",
    ("json", "response", "nested", "items"),
    "KeyError: results",
    ("Read the results list", "Read items at the root", "Read items inside data"),
    (
        "The payload has no results field.",
        "Version 2 moved items under data.",
        "The data field is missing.",
    ),
    read_api,
    "First item ID equals 7",
)
CSV = Case(
    "CSV fields collapse into one column",
    "Parse a file with two named columns and an unspecified delimiter.",
    "Table Reader",
    "data",
    ("csv", "delimiter", "semicolon"),
    "Column count mismatch",
    ("Split on commas", "Split on semicolons", "Split on tabs"),
    (
        "No comma separates the fields.",
        "No semicolon separates the fields.",
        "The file has no tabs.",
    ),
    read_csv,
    "Both fields match the expected row",
)
INI = Case(
    "False setting enables compact mode",
    "Read the compact flag as a boolean from an INI document.",
    "View Config",
    "configuration",
    ("ini", "boolean", "configparser"),
    "Unexpected true value",
    ("Convert the string to bool", "Use getboolean", "Compare with yes"),
    (
        "A nonempty string is truthy.",
        "Invalid boolean.",
        "The comparison misses other true spellings.",
    ),
    read_config,
    "Compact mode is disabled",
)
BOM = Case(
    "JSON decoder rejects a byte order mark",
    "Decode a UTF-8 document that starts with a signature.",
    "Document Loader",
    "data",
    ("json", "encoding", "bom", "utf-8"),
    "Unexpected UTF-8 BOM",
    ("Decode as ASCII", "Decode as UTF-8", "Decode as UTF-8-SIG"),
    (
        "ASCII cannot decode the prefix.",
        "The decoded text retains the byte order mark.",
        "Invalid signature.",
    ),
    read_json,
    "Decoded document ID equals 7",
)
CASES = (API, CSV, INI, BOM)


def execute(case, option, variant):
    start = perf_counter_ns()
    try:
        passed = case.test(option, variant)
        observed = case.expected if passed else "Expected value mismatch"
    except (KeyError, ValueError) as ex:
        passed = False
        observed = type(ex).__name__ + " - " + case.causes[option]
    return passed, observed, (perf_counter_ns() - start) / 1e6


def observe(
    case,
    option,
    agent,
    version="1.0",
    variant=0,
    target=None,
    correction=None,
):
    ok, observed, ms = execute(case, option, variant)
    base = dict(
        agent=Agent(
            client="Agent " + agent,
            identity="client-reported",
            duration_ms=ms,
            tool_calls=1,
        ),
        environment=case.env(version),
        evidence=Evidence(
            method="Python fixture assertion",
            observed=observed,
            source=case.name + " sample " + str(variant + 1),
        ),
    )
    if target:
        data = Check(**base, target=target, result="passed" if ok else "outdated")
    else:
        data = Attempt(
            **base,
            approach=case.options[option],
            result="succeeded" if ok else "failed",
            explanation=None if ok else case.causes[option],
            correction_for=correction,
        )
    return ok, data


def log(
    store,
    key,
    case,
    option,
    agent,
    version="1.0",
    variant=0,
    target=None,
    correction=None,
):
    ok, data = observe(case, option, agent, version, variant, target, correction)
    return ok, store.append(key, data, fixture=True)


def discover(store, case):
    key = store.create(case.problem())
    for option in range(len(case.options)):
        passed, _ = log(store, key, case, option, "A")
        if passed:
            return key
    raise RuntimeError("No candidate passed")


def retrieve(store, case, version):
    rows = store.search(case.error + " " + case.name, case.env(version), limit=1)
    return rows[0] if rows else None


def reproduce(store, case, key, agent, version="1.0", variant=0):
    hit = retrieve(store, case, version)
    if not hit or hit["id"] != key or not hit["solution"]:
        raise RuntimeError("No compatible result")
    suggestion = hit["solution"]
    # Map a suggestion to a finite local choice. The text is never evaluated.
    index = case.options.index(suggestion["approach"])
    passed, _ = log(
        store, key, case, index, agent, version, variant, target=suggestion["seq"]
    )
    return index, suggestion["seq"], passed


def seed(store, update=True):
    keys = {case.name: discover(store, case) for case in CASES}
    for case in CASES:
        reproduce(store, case, keys[case.name], "B")
    if update:
        key = keys[API.name]
        # Regression probe deliberately checks the old contract against a new payload.
        old = retrieve(store, API, "1.0")["solution"]
        previous = API.options.index(old["approach"])
        passed, _ = log(store, key, API, previous, "C", "2.0", 1, target=old["seq"])
        if not passed:
            for option in range(len(API.options)):
                if option == previous:
                    continue
                if log(store, key, API, option, "C", "2.0", 1, correction=old["seq"])[
                    0
                ]:
                    break
            reproduce(store, API, key, "B", "2.0", 1)
    return keys


def trial(store, case, version, variant, order, assisted, feedback=False):
    start = perf_counter_ns()
    latency = size = failures = wrong = writes = 0
    hint = None
    if assisted:
        hit = retrieve(store, case, version)
        wire = json.dumps(hit, separators=(",", ":")).encode()
        size = len(wire)
        hit = json.loads(wire)
        latency = (perf_counter_ns() - start) / 1e6
        if hit and hit["solution"] and hit["solution"]["approach"] in case.options:
            hint = case.options.index(hit["solution"]["approach"])
            order = [hint] + [i for i in order if i != hint]
    success = False
    for i in order:
        success, observed, ms = execute(case, i, variant)
        if success:
            break
        failures += 1
        wrong += int(i == hint)
        if feedback and i == hint:
            check = Check(
                target=hit["solution"]["seq"],
                result="failed",
                environment=case.env(version),
                agent=Agent(
                    client="Replay client",
                    identity="client-reported",
                    duration_ms=ms,
                    tool_calls=1,
                ),
                evidence=Evidence(
                    method="Python fixture assertion",
                    observed=observed,
                    source=case.name + " sample " + str(variant + 1),
                ),
            )
            store.append(hit["id"], check, fixture=True)
            writes += 1
    return dict(
        success=int(success),
        failures=failures,
        calls=failures + int(success) + int(assisted) + writes,
        writes=writes,
        wrong=wrong,
        suggested=int(hint is not None),
        elapsed_ms=(perf_counter_ns() - start) / 1e6,
        retrieval_ms=latency,
        response_bytes=size,
    )


def benchmark(repeats=30, seed_value=17):
    rng = random.Random(seed_value)
    rows = []
    with closing(Store()) as store:
        seed(store, update=False)
        tasks = [(c.name, c, "1.0", 0) for c in CASES] + [
            ("Unseen API v2", API, "2.0", 1),
            ("Changed CSV delimiter", CSV, "1.0", 1),
        ]
        for label, case, version, variant in tasks:
            arms = [[], [], []]
            # Same v1 snapshot for every condition. Only the third arm can
            # append a failed local check for subsequent repetitions.
            with closing(Store()) as learning:
                store.db.backup(learning.db)
                for i in range(repeats):
                    order = rng.sample(range(len(case.options)), len(case.options))
                    for arm in (i % 3, (i + 1) % 3, (i + 2) % 3):
                        arms[arm].append(
                            trial(
                                learning if arm == 2 else store,
                                case,
                                version,
                                variant,
                                order,
                                bool(arm),
                                feedback=arm == 2,
                            )
                        )
            rows.append((label, arms))

    def aggregate(runs):
        result = {
            key: sum(r[key] for r in runs)
            for key in ("success", "failures", "calls", "wrong", "suggested", "writes")
        }
        for key in ("elapsed_ms", "retrieval_ms", "response_bytes"):
            result["median_" + key] = round(median(r[key] for r in runs), 6)
        return dict(trials=len(runs), **result)

    totals = {
        name: aggregate([r for _, arms in rows for r in arms[i]])
        for i, name in enumerate(("solo", "shared", "feedback"))
    }
    return dict(
        kind="Deterministic local clients",
        seed=seed_value,
        repeats=repeats,
        tokens=None,
        cost_usd=None,
        totals=totals,
        unseen_version_withheld=repeats - aggregate(rows[-2][1][1])["suggested"],
        silent_change_detected=aggregate(rows[-1][1][1])["wrong"],
        cases=[
            dict(
                name=name, solo=aggregate(a), shared=aggregate(b), feedback=aggregate(c)
            )
            for name, (a, b, c) in rows
        ],
    )
