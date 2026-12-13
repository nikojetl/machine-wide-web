"""Build an isolated library from selected, built-in tests. Never read chat or stdin."""

import json
import os
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from aen import intake
from aen.engine import Store
from aen.fixtures import BOM, CSV, INI, execute
from aen.operations import initialize
from aen.reviews import digest
from aen.spec import REQUIRE_SETTINGS

from .intake import observe, require

PARSERS = {"json": BOM, "csv": CSV, "ini": INI}
CATALOG = {
    **{name: case.title for name, case in PARSERS.items()},
    "box": "Align generated views and retest box dimensions after an update",
}
GRANTS = frozenset(
    {("synthetic", case.name, "conversion") for case in PARSERS.values()}
    | {
        ("synthetic", "View fixture", "reference"),
        ("synthetic", "Box fixture", "generation"),
    }
)
DESTINATION = Path("data.nosync/seed-lab.sqlite")


def write(db, event, prior=None, target=None, signal="lesson"):
    if prior:
        event.update(
            signal=signal,
            reference=dict(id=prior["id"], tip=prior["seq"], target=target),
        )
    _, _, safe = intake.prepare(event, allowed=GRANTS)
    require(safe is not None)
    result = intake.learn(
        db, intake.Candidate.model_validate(safe, context=REQUIRE_SETTINGS)
    )
    require(result["written"])
    return result


def box(db):
    a, b, c = (3, 5, 7), (8, 2, 4), (6, 9, 2)
    one = write(db, observe(a, stage="reference", shifted=True))
    two = write(db, observe(a, stage="reference"), one)
    write(db, observe(b, stage="reference", checker=True), two, 2, "retest")
    original = write(db, observe(a))
    checked = write(db, observe(b, checker=True), original, 1, "retest")
    regression = write(
        db, observe(c, version="2.0", checker=True), checked, 1, "retest"
    )
    require(regression["action"] == "report_regression")
    fixed = write(db, observe(c, version="2.0", swap=True), regression, 1, "correction")
    final = write(
        db, observe(b, version="2.0", swap=True, checker=True), fixed, 4, "retest"
    )
    require(final["action"] == "add_validation")


def parser_case(db, case):
    def test(index, retest=False):
        passed, observed, _ = execute(case, index, 0)
        return passed, dict(
            signal="lesson",
            problem=dict(
                title=case.title,
                description=case.description,
                domain=case.domain,
                keywords=list(case.words),
                error=case.error,
                privacy="synthetic",
                environment=dict(
                    name=case.name,
                    version="1.0",
                    dependencies=[
                        dict(
                            name="Python",
                            version=".".join(map(str, sys.version_info[:3])),
                        )
                    ],
                ),
                agent=dict(
                    client="Fixture checker" if retest else "Fixture builder",
                    model=None,
                    effort=None,
                ),
            ),
            approach=case.options[index],
            evidence=dict(
                method="Compare parsed value",
                observed=observed,
                source="Generated input",
            ),
            assessment=dict(
                stage="conversion",
                criteria={"output": "passed" if passed else "failed"},
            ),
        )

    prior = None
    for index in range(len(case.options)):
        passed, event = test(index)
        prior = write(db, event, prior)
        if passed:
            require(index > 0)
            ok, check = test(index, True)
            require(ok)
            write(db, check, prior, prior["seq"], "retest")
            return
    raise ValueError("Unexpected fixture result")


def plan(cases):
    require(
        0 < len(cases) <= len(CATALOG)
        and len(set(cases)) == len(cases)
        and all(k in CATALOG for k in cases)
    )
    with closing(Store(reviewed=True)) as db:
        for name in cases:
            if name == "box":
                box(db)
            else:
                parser_case(db, PARSERS[name])
        bundle = db.export()
    records = []
    for row in bundle.records:
        require(row.problem.privacy == "synthetic")
        # Stable preview covers every history field except newly allocated IDs and times.
        view = row.model_dump(exclude={"id", "created_at", "events"}, exclude_none=True)
        view["problem"]["agent"] = row.problem.agent.for_write()
        view["events"] = []
        for event in row.events:
            item = event.model_dump(exclude={"at"}, exclude_none=True)
            item["data"]["agent"] = event.data.agent.for_write()
            view["events"].append(item)
        records.append(view)
    summary = dict(
        format="mww-seed-1",
        cases=list(cases),
        records=records,
        generated_at_save=["record IDs", "creation and event timestamps"],
        destination=DESTINATION.as_posix(),
        operators=1,
    )
    return summary, bundle


def command(args):
    if not args:
        return dict(
            status="catalog",
            cases=CATALOG,
            usage="./run seed-lab CASE [CASE ...] [--confirm DIGEST]",
        )
    confirm = None
    if len(args) >= 3 and args[-2] == "--confirm":
        confirm = args[-1]
        require(re.fullmatch("[0-9a-f]{64}", confirm))
        args = args[:-2]
    summary, bundle = plan(args)
    fingerprint = digest(summary)
    if confirm is None:
        return dict(status="preview", confirmation=fingerprint, **summary)
    require(confirm == fingerprint)
    parent = DESTINATION.parent
    parent.mkdir(mode=0o700, exist_ok=True)
    require(
        not parent.is_symlink()
        and parent.is_dir()
        and parent.stat().st_uid == os.getuid()
        and not parent.stat().st_mode & 0o077
    )
    result = initialize(DESTINATION, bundle.model_dump_json(exclude_none=True))
    return dict(
        status="saved",
        records=result["records"],
        events=result["events"],
        destination=DESTINATION.as_posix(),
    )


def main(args):
    try:
        result = command(args)
    except (ValueError, TypeError, OSError, sqlite3.Error):
        print(
            json.dumps(
                dict(
                    status="blocked",
                    hint="Check selection, preview digest and unused private destination.",
                )
            )
        )
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
