import argparse
import asyncio
import json
import sqlite3
from contextlib import closing
from importlib.util import find_spec
from pathlib import Path

from . import storage
from .engine import Store
from .spec import Bundle

DATA = Path("data.nosync")
DEMO = DATA / "demo.sqlite"
LOCAL = DATA / "library.sqlite"


def main():
    from .discovery import MODES, VECTOR_MODES

    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action",
        choices=[
            *(["demo", "browse"] if find_spec("aen.web") else []),
            "mcp",
            "bench",
            "export",
            "restore",
            "preflight",
            "audit",
            "schema",
            "verify",
        ],
    )
    parser.add_argument(
        "--semantic",
        action="store_true",
        help="Enable pinned local embeddings for MCP searches"
        if find_spec("aen.models")
        else argparse.SUPPRESS,
    )
    parser.add_argument(
        "--cautious",
        action="store_true",
        help="Require version and problem text support on MCP text searches",
    )
    parser.add_argument(
        "--max-check-age-days",
        type=int,
        help="Require a selected passing check recorded within this many days (MCP only)",
    )
    parser.add_argument(
        "--portable",
        action="store_true",
        help="Expose read-only validation specifications for synthetic fixtures over MCP",
    )
    parser.add_argument(
        "--reviewed",
        action="store_true",
        help="Apply local operator decisions and scope warnings on MCP reads",
    )
    parser.add_argument(
        "--corrections",
        action="store_true",
        help="Opt into snapshot lookup or atomic corrections with a reviewed MCP profile",
    )
    parser.add_argument(
        "--revisions",
        action="store_true",
        help="Reviewed multi-step corrections and delivery checks",
    )
    parser.add_argument(
        "--conditional",
        action="store_true",
        help="Confirm unchanged answers in a compact reviewed revision session",
    )
    parser.add_argument(
        "--anchor",
        type=Path,
        help="Require continuity against a separately pinned checkpoint for conditional or objective reads",
    )
    parser.add_argument("--db", type=Path)
    parser.add_argument("--port", type=int, default=8765)
    profile = parser.add_mutually_exclusive_group()
    profile.add_argument("--write", action="store_true")
    profile.add_argument("--compact", action="store_true")
    profile.add_argument(
        "--lookup-only",
        action="store_true",
        help="Only expose reviewed lookup without evidence tools",
    )
    profile.add_argument(
        "--objectives",
        action="store_true",
        help="Read a unique reviewed revision by declared operation and measurement",
    )
    parser.add_argument("--file", type=Path)
    parser.add_argument(
        "--validate-only",
        nargs=2,
        metavar=("ID", "ATTEMPT"),
        help="With mcp --write, allow one check on one unchanged history",
    )
    parser.add_argument(
        "--expect-sha256",
        help="Only save the exact JSON bytes from a prior export preview",
    )
    parser.add_argument(
        "--preview",
        action="store_true",
        help="Rehearse export without writing or displaying records",
    )
    parser.add_argument(
        "--exclude-id",
        action="append",
        default=[],
        help="Omit a whole history from file export or preview. Repeat for linked histories.",
    )
    parser.add_argument(
        "--linked",
        action="store_true",
        help="Only submit or reconcile a complete related history",
    )
    parser.add_argument(
        "--readback", action="store_true", help="Enable compact linked delivery checks"
    )
    parser.add_argument(
        "--retest",
        action="store_true",
        help="Only inspect delivery and current support in one snapshot",
    )
    parser.add_argument(
        "--explain",
        action="store_true",
        help="Show safe field locations for rejected local preflight requests",
    )
    parser.add_argument(
        "--clarify",
        action="store_true",
        help="Return a small unranked list of titles on tagged lookup misses",
    )
    parser.add_argument(
        "--snapshot",
        action="store_true",
        help="With --lookup-only, read one to eight versioned questions in one snapshot",
    )
    parser.add_argument(
        "--discover",
        choices=MODES if find_spec("aen.models") else ("text", "related"),
        help="Only discover untrusted topic titles with a reviewed lookup-only reader",
    )
    parser.add_argument(
        "--require-settings",
        action="store_true",
        help="Require each actor's model and effort or explicit null on writes",
    )
    parser.add_argument(
        "--intake",
        action="store_true",
        help="Preview observations in an existing library. Add --write to store accepted local events",
    )
    parser.add_argument(
        "--workflow",
        action="store_true",
        help="Check host-supplied workflows in a reviewed lookup-only reader",
    )
    parser.add_argument(
        "--workflow-session",
        action="store_true",
        help="Keep one workflow in this read-only stdio process for bounded rechecks",
    )
    parser.add_argument(
        "--coverage",
        action="store_true",
        help="Inspect condition-specific checks of one known attempt",
    )
    args = parser.parse_args()
    if args.coverage and (args.workflow or args.workflow_session):
        parser.error("Choose a single read profile")
    if args.workflow_session:
        if args.workflow:
            parser.error("Select either --workflow or --workflow-session")
        args.workflow = True
    if (args.workflow or args.coverage) and (
        args.action != "mcp"
        or not args.lookup_only
        or not args.reviewed
        or any(
            (
                args.discover,
                args.clarify,
                args.intake,
                args.snapshot,
                args.cautious,
                args.semantic,
                args.write,
            )
        )
    ):
        parser.error("Use mcp --reviewed --lookup-only with one read profile")
    if args.intake:
        if (
            args.action != "mcp"
            or not args.db
            or any(
                (
                    args.semantic,
                    args.cautious,
                    args.max_check_age_days,
                    args.compact,
                    args.lookup_only,
                    args.discover,
                    args.validate_only,
                    args.portable,
                    args.anchor,
                    args.objectives,
                    args.linked,
                    args.revisions,
                    args.corrections,
                    args.clarify,
                    args.snapshot,
                    args.conditional,
                    args.readback,
                    args.retest,
                )
            )
        ):
            parser.error("Use mcp --intake --db PATH without other tool profiles")
        args.reviewed = True
        args.require_settings = True
    if args.require_settings and not (
        (args.action == "mcp" and (args.write or args.intake))
        or args.action == "preflight"
    ):
        parser.error("--require-settings requires mcp --write or preflight")
    if args.discover and (
        not args.lookup_only
        or args.semantic
        or args.clarify
        or args.snapshot
        or args.cautious
    ):
        parser.error(
            "Use --discover with --reviewed --lookup-only and no other search profile"
        )
    if args.snapshot and not args.lookup_only:
        parser.error("--snapshot requires --lookup-only")
    target = None
    if args.validate_only:
        if (
            args.action != "mcp"
            or not args.write
            or any(
                (
                    args.reviewed,
                    args.portable,
                    args.cautious,
                    args.semantic,
                    args.linked,
                    args.readback,
                    args.corrections,
                    args.revisions,
                    args.conditional,
                    args.retest,
                    args.clarify,
                    args.anchor,
                    args.max_check_age_days is not None,
                )
            )
        ):
            parser.error(
                "Use mcp --write --validate-only ID ATTEMPT with an existing library"
            )
        key, number = args.validate_only
        if not (
            number.isascii()
            and number.isdecimal()
            and len(number) <= 3
            and 1 <= int(number) <= 256
        ):
            parser.error("Expected a successful attempt number")
        target = (key, int(number))
    if args.expect_sha256 is not None and (
        args.action != "export" or args.file is None
    ):
        parser.error("--expect-sha256 requires export --file")
    if args.preview or args.exclude_id:
        if args.action != "export" or args.preview == bool(args.file):
            parser.error(
                "Choose export --preview or export --file with optional --exclude-id"
            )
    if args.clarify and not args.lookup_only:
        parser.error("--clarify requires --lookup-only")
    if args.lookup_only and (
        args.action != "mcp" or not args.reviewed or args.portable
    ):
        parser.error("--lookup-only requires mcp --reviewed without --portable")
    if args.explain and args.action != "preflight":
        parser.error("--explain requires preflight")
    if args.retest and not args.objectives:
        parser.error("--retest requires --reviewed --objectives")
    if args.readback and not args.linked:
        parser.error("--readback requires --linked")
    if args.linked and (
        args.action != "mcp"
        or not args.reviewed
        or not args.write
        or any(
            (
                args.semantic,
                args.cautious,
                args.portable,
                args.corrections,
                args.revisions,
                args.conditional,
                args.max_check_age_days is not None,
                args.anchor is not None,
            )
        )
    ):
        parser.error("Use mcp --reviewed --write --linked alone")
    if args.objectives and (
        args.action != "mcp"
        or not args.reviewed
        or any(
            (
                args.cautious,
                args.portable,
                args.corrections,
                args.revisions,
                args.conditional,
                args.semantic,
            )
        )
    ):
        parser.error(
            "Use mcp --reviewed --objectives with optional age limit and checkpoint"
        )
    if args.anchor is not None and not (args.conditional or args.objectives):
        parser.error("--anchor requires --conditional or --objectives")
    if args.conditional and not (args.compact and args.revisions):
        parser.error("--conditional requires mcp --compact --reviewed --revisions")
    if args.revisions and (
        args.action != "mcp"
        or args.corrections
        or not args.reviewed
        or not (args.compact or args.write)
    ):
        parser.error(
            "--revisions requires mcp --reviewed with --compact or --write and excludes --corrections"
        )
    if args.corrections and (
        args.action != "mcp" or not args.reviewed or not (args.compact or args.write)
    ):
        parser.error("--corrections requires mcp --reviewed with --compact or --write")
    if args.reviewed and args.action != "mcp":
        parser.error("--reviewed is an MCP option")
    if args.portable and args.action != "mcp":
        parser.error("--portable is an MCP option")
    if args.cautious and args.action != "mcp":
        parser.error("--cautious is an MCP option")
    if args.max_check_age_days is not None and (
        args.action != "mcp" or not 1 <= args.max_check_age_days <= 36500
    ):
        parser.error("--max-check-age-days requires mcp and 1 to 36500 days")
    encoder = None
    if args.semantic or args.discover in VECTOR_MODES:
        if not find_spec("aen.models"):
            parser.error("This build excludes optional embeddings")
        if args.action != "mcp":
            parser.error("--semantic is an MCP option")
        from .semantic import Encoder

        encoder = Encoder()
    db = args.db or LOCAL
    if args.action in ("audit", "preflight"):
        from .screen import run

        run(
            db if args.action == "audit" else None,
            explain=args.explain,
            require_settings=args.require_settings,
        )
    elif args.action == "verify":
        from .fixtures import seed
        from .verification import verify

        with closing(Store()) as store:
            seed(store)
            report = verify(store.export())
            print(json.dumps(report, indent=2))
            if report["checked"] != report["matched"]:
                raise SystemExit(1)
    elif args.action == "schema":
        print(json.dumps(Bundle.model_json_schema(), indent=2))
    elif args.action in ("demo", "browse"):
        from .web import launch

        launch(DEMO if args.action == "demo" else db, args.port, args.action == "demo")
    elif args.action == "bench":
        from .fixtures import benchmark

        print(json.dumps(benchmark(), indent=2))
    else:
        if db.resolve() == DEMO.resolve() and (args.write or args.action == "restore"):
            parser.error("demo database reserved")
        if args.action == "export" and (args.preview or args.file):
            from .exporting import export_file
            from .operations import Invalid

            if args.file and args.file.resolve() == DEMO.resolve():
                parser.error("demo database reserved")
            try:
                report = export_file(db, args.file, args.exclude_id, args.expect_sha256)
            except Invalid as exc:
                print(json.dumps(dict(status="blocked", reason=str(exc))))
                raise SystemExit(1) from None
            print(json.dumps(report))
            if report["status"] == "blocked":
                raise SystemExit(1)
            return
        if args.action == "restore" and not db.exists():
            from .operations import initialize

            if not args.file or args.file.stat().st_size > 16_000_000:
                parser.error("supply --file up to 16 MB")
            db.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            initialize(db, args.file.read_bytes())
            return
        with closing(
            Store(
                db,
                encoder=encoder,
                existing_writer=target is not None or (args.intake and args.write),
                readonly=args.action == "export"
                or (args.action == "mcp" and not args.write),
                cautious_search=args.cautious,
                reviewed=args.reviewed,
                anchor=args.anchor,
                max_check_age_days=args.max_check_age_days,
            )
        ) as store:
            if args.action == "mcp":
                from .protocol import serve

                asyncio.run(
                    serve(
                        store,
                        args.write,
                        args.compact,
                        args.portable,
                        args.corrections,
                        args.revisions,
                        args.conditional,
                        args.objectives,
                        args.linked,
                        args.readback,
                        args.retest,
                        args.lookup_only,
                        args.clarify,
                        target,
                        args.snapshot,
                        args.discover,
                        args.require_settings,
                        args.intake,
                        args.workflow,
                        args.workflow_session,
                        args.coverage,
                    )
                )
            elif args.action == "export":
                print(store.export().model_dump_json(exclude_none=True))
            elif args.file and args.file.stat().st_size <= 16_000_000:
                store.restore(args.file.read_bytes())
            else:
                parser.error("supply --file up to 16 MB")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, sqlite3.Error, OSError) as error:
        reason = storage.reason(error)
        raise SystemExit(
            storage.MESSAGES[reason]
            if reason
            else "Unable to process local data. Check access, schema and privacy."
        ) from None
