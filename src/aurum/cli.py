"""Command line interface: aurum generate | import | report | reconcile | trace | history."""

import argparse
import sys
from pathlib import Path

from aurum import SYNTHETIC_DATA_NOTICE, __version__, reporting
from aurum.config import load_settings
from aurum.db import create_db_engine
from aurum.finance import count_excluded_rows, load_project_financials, summarize_portfolio
from aurum.generator import DEFAULT_SEED, generate_reference_workbooks
from aurum.importer import ReplacementRequest, import_paths
from aurum.provenance import (
    check_report_against_files,
    import_history,
    latest_batch_id,
    reconcile_files,
    trace_expense,
)


def build_parser() -> argparse.ArgumentParser:
    settings = load_settings()
    parser = argparse.ArgumentParser(prog="aurum", description=f"AURUM. {SYNTHETIC_DATA_NOTICE}")
    parser.add_argument("--version", action="version", version=f"aurum {__version__}")
    parser.add_argument(
        "--db",
        type=Path,
        default=settings.db_path,
        help=f"SQLite file (env AURUM_DB_PATH, default {settings.db_path})",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    gen = sub.add_parser("generate", help="write the synthetic reference workbooks")
    gen.add_argument("--out", type=Path, default=settings.data_dir)
    gen.add_argument("--seed", type=int, default=DEFAULT_SEED)
    gen.add_argument(
        "--force", action="store_true", help="overwrite existing workbooks with other content"
    )

    imp = sub.add_parser("import", help="import .xlsx files or folders")
    imp.add_argument("paths", type=Path, nargs="+")
    imp.add_argument(
        "--replace",
        action="store_true",
        help="deliberately replace the active version of changed projects",
    )
    imp.add_argument("--reason", default="", help="mandatory with --replace; kept in the log")

    sub.add_parser("report", help="portfolio report (budget, retained, balance, utilization)")

    rec = sub.add_parser("reconcile", help="per-file row reconciliation")
    rec.add_argument("--batch", type=int, help="batch id (default: latest batch)")
    rec.add_argument("--all", action="store_true", help="all batches")

    trace = sub.add_parser("trace", help="show where an expense comes from")
    trace.add_argument("project_id")
    trace.add_argument("reference")

    sub.add_parser("history", help="list every imported file and its outcome")
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    args = build_parser().parse_args(argv)
    settings = load_settings()

    if args.command == "generate":
        try:
            paths = generate_reference_workbooks(args.out, args.seed, overwrite=args.force)
        except FileExistsError as exc:
            print(f"error: {exc}. Use --force to overwrite it deliberately.", file=sys.stderr)
            return 2
        for path in paths:
            print(f"written {path}")
        print(f"[{SYNTHETIC_DATA_NOTICE}]")
        return 0

    engine = create_db_engine(args.db)
    try:
        return _run(args, engine, settings.operator)
    finally:
        engine.dispose()


def _run(args, engine, operator: str) -> int:
    if args.command == "import":
        replacement = None
        if args.replace:
            if not args.reason.strip():
                print(
                    'error: --replace requires --reason "why this version replaces '
                    'the previous one"',
                    file=sys.stderr,
                )
                return 2
            replacement = ReplacementRequest(args.reason)
        missing = [p for p in args.paths if not p.exists()]
        if missing:
            print(f"error: not found: {', '.join(map(str, missing))}", file=sys.stderr)
            return 2
        result = import_paths(engine, args.paths, operator, replacement)
        print(reporting.render_import(result))
        return 0

    with engine.connect() as conn:
        if args.command == "report":
            projects = load_project_financials(conn)
            print(
                reporting.render_portfolio(
                    projects, summarize_portfolio(projects), count_excluded_rows(conn), str(args.db)
                )
            )
        elif args.command == "reconcile":
            batch = None if args.all else (args.batch or latest_batch_id(conn))
            items = reconcile_files(conn, batch)
            checks = check_report_against_files(conn)
            print(reporting.render_reconciliation(items))
            print(reporting.render_totals_check(checks))
            all_ok = all(i.check != "MISMATCH" for i in items) and all(c.ok for c in checks)
            return 0 if all_ok else 1
        elif args.command == "trace":
            traces = trace_expense(conn, args.project_id, args.reference)
            print(reporting.render_trace(args.project_id, args.reference, traces))
            return 0 if traces else 1
        elif args.command == "history":
            print(reporting.render_history(import_history(conn)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
