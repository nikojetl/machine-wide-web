"""Fixed label comparisons, isolated SQLite preview, and optional CPU embeddings."""

import argparse
import json
from collections import Counter
from contextlib import closing
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from aen import intake
from aen.engine import Store
from aen.semantic import Encoder, passage
from aen.spec import REQUIRE_SETTINGS

from .intake88 import proposal

PAIRS = json.loads(Path(__file__).with_name("pairs89.json").read_text())
DUPLICATES = {"renamed", "loose"}


def item(i, title, description, same):
    x = proposal()
    x["problem"].update(
        title=title,
        description=description,
        keywords=["conversion", "format"],
        environment=dict(name=f"Conversion fixture {i}", version="1.0"),
    )
    x.update(
        assessment=dict(stage="conversion", criteria=dict(output="passed")),
        approach="First fixture mapping" if same else "Alternate fixture mapping",
        evidence=dict(
            method="Fixture comparison",
            observed="Output matched",
            source="Generated example",
        ),
    )
    return intake.Candidate.model_validate(x, context=REQUIRE_SETTINGS)


def generate(path, reverse):
    with closing(Store(path, reviewed=True)) as db:
        for i in reversed(range(len(PAIRS))) if reverse else range(len(PAIRS)):
            receipt = intake.learn(db, item(i, *PAIRS[i][:2], True))
            if not receipt["written"]:
                raise ValueError("Unexpected setup hold")


def cases(reader):
    for i, (
        title,
        description,
        rename,
        loose,
        summary,
        reverse,
        adjacent,
        other,
    ) in enumerate(PAIRS):
        record = reader.get(
            reader.db.execute(
                "SELECT id FROM records WHERE fingerprint=?",
                (reader.content_key(title, f"Conversion fixture {i}", None),),
            ).fetchone()[0]
        )
        for kind, name, desc in (
            ("renamed", rename, description),
            ("loose", loose, summary),
            ("reverse", reverse, description),
            ("adjacent", adjacent, other if i % 2 else description),
        ):
            yield i, kind, item(i, name, desc, kind == "renamed"), record


def detect(x, row, mode, encoder):
    a, b = x.problem, row.problem
    if mode != "title" and intake.literal_reverse(a, b):
        return False
    if intake.overlap(a.title, b.title):
        return True
    if mode == "title":
        return False
    if intake.context_match(x, row):
        return True
    if mode == "vector" and intake.comparable(x, row):
        return encoder.score(encoder.embed(passage(a)), b) >= 0.68
    return False


def evaluate(items, mode, encoder):
    hits = Counter()
    elapsed = []
    errors = []
    for i, kind, x, record in items:
        start = perf_counter()
        hold = detect(x, record, mode, encoder)
        elapsed.append((perf_counter() - start) * 1000)
        hits[kind] += int(hold)
        if hold != (kind in DUPLICATES):
            errors.append([i, kind])
    return dict(
        held=dict(hits),
        missed=sum(k in DUPLICATES for _, k in errors),
        false_holds=sum(k not in DUPLICATES for _, k in errors),
        errors=errors,
        total_ms=round(sum(elapsed), 4),
        median_ms=round(median(elapsed), 4),
    )


def run(vectors=False):
    arms = ["title", "context"]
    encoder = None
    load_ms = None
    if vectors:
        t = perf_counter()
        encoder = Encoder()
        load_ms = round((perf_counter() - t) * 1000, 3)
        arms.append("vector")
    results = []
    with TemporaryDirectory() as root:
        for reverse in (False, True):
            path = Path(root) / str(reverse)
            generate(path, reverse)
            before = path.read_bytes()
            with closing(Store(path, reviewed=True, readonly=True)) as reader:
                items = list(cases(reader))
                trial = {mode: evaluate(items, mode, encoder) for mode in arms}
                for _, _, x, row in items:
                    response = intake.preview(reader, x)
                    expected = (
                        "hold_for_evidence"
                        if detect(x, row, "context", None)
                        else "create_experience"
                    )
                    if response["action"] != expected or response["written"]:
                        raise ValueError("Different live admission decision")
                results.append(trial)
            if before != path.read_bytes():
                raise ValueError("Unexpected write")
    if any(results[0][arm]["errors"] != results[1][arm]["errors"] for arm in arms):
        raise ValueError("Order dependence")
    return dict(
        synthetic=True,
        operators=1,
        model_usage=None,
        proposals=len(items),
        encoder_load_ms=load_ms,
        repeat_agrees=True,
        live_context_matches=True,
        orders=results,
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    from importlib.util import find_spec

    if find_spec("aen.models") is not None:
        cli.add_argument("--vectors", action="store_true")
    else:
        cli.set_defaults(vectors=False)
    print(json.dumps(run(cli.parse_args().vectors), indent=2))
