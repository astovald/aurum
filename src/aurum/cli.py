"""Command line interface. One small handler per command; figures always come from
finance.py and provenance.py, never from here."""

import argparse
import sys
from pathlib import Path

from aurum import SYNTHETIC_DATA_NOTICE, __version__, reporting
from aurum.benchmark import environment, run_benchmark
from aurum.compare import compare_with_active
from aurum.config import load_settings
from aurum.db import create_db_engine
from aurum.exceptions import list_documents_charged_twice, list_overruns, list_row_exceptions
from aurum.finance import (
    count_excluded_rows,
    load_budget_line_usage,
    load_project_financials,
    summarize_portfolio,
)
from aurum.generator import DEFAULT_SEED, generate_reference_workbooks
from aurum.importer import ReplacementRequest, import_paths
from aurum.portfolio_generator import PORTFOLIO_SEED, SCALE_SEED, generate_portfolio
from aurum.provenance import (
    active_version,
    check_report_against_files,
    import_history,
    latest_batch_id,
    reconcile_files,
    trace_expense,
    trace_row,
)
from aurum.review import ReviewDecision, ReviewError, review_row

PROFILES = {
    # name: (default folder, default count, default seed)
    "reference": ("data/reference", 3, DEFAULT_SEED),
    "portfolio": ("data/portfolio", 30, PORTFOLIO_SEED),
    "scale": ("data/scale300", 300, SCALE_SEED),
}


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

    gen = sub.add_parser("generate", help="write synthetic workbooks")
    gen.add_argument(
        "--profile",
        choices=PROFILES,
        default="reference",
        help="reference: 3 files of the milestone 1 case; portfolio: 30 varied "
        "files with known anomalies; scale: 300 files for measurement",
    )
    gen.add_argument("--out", type=Path, help="output folder (default depends on profile)")
    gen.add_argument("--count", type=int, help="number of workbooks (portfolio/scale)")
    gen.add_argument("--seed", type=int)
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

    proj = sub.add_parser("project", help="one project: figures and budget lines")
    proj.add_argument("project_id")

    exc = sub.add_parser("exceptions", help="anomalies, their effect on totals and actions")
    exc.add_argument("--project")
    exc.add_argument("--severity", choices=("blocking", "pending", "info"))

    rev = sub.add_parser("review", help="accept or reject a pending row, with a reason")
    rev.add_argument("row_id", type=int)
    choice = rev.add_mutually_exclusive_group(required=True)
    choice.add_argument("--accept", action="store_true")
    choice.add_argument("--reject", action="store_true")
    rev.add_argument("--reason", required=True)

    cmp_ = sub.add_parser("compare", help="compare a workbook with the active version")
    cmp_.add_argument("path", type=Path)

    rec = sub.add_parser("reconcile", help="per-file row reconciliation and cross-check")
    rec.add_argument("--batch", type=int, help="batch id (default: latest batch)")
    rec.add_argument("--all", action="store_true", help="all batches")

    trace = sub.add_parser("trace", help="show where an expense comes from")
    trace.add_argument("project_id", nargs="?")
    trace.add_argument("reference", nargs="?")
    trace.add_argument("--row", type=int, help="row id, as listed by aurum exceptions")

    sub.add_parser("history", help="list every imported file and its outcome")

    bench = sub.add_parser("benchmark", help="measure the import of a folder (temporary DB)")
    bench.add_argument("folder", type=Path)
    bench.add_argument("--repeat", type=int, default=3)
    bench.add_argument(
        "--memory", action="store_true", help="also measure peak Python memory (slower)"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    args = build_parser().parse_args(argv)
    if args.command == "generate":
        return cmd_generate(args)
    if args.command == "benchmark":
        return cmd_benchmark(args)
    engine = create_db_engine(args.db)
    try:
        return COMMANDS[args.command](args, engine, load_settings().operator)
    finally:
        engine.dispose()


def error(message: str) -> int:
    print(f"error: {message}", file=sys.stderr)
    return 2


def cmd_generate(args) -> int:
    folder, count, seed = PROFILES[args.profile]
    out = args.out or Path(folder)
    seed = args.seed if args.seed is not None else seed
    try:
        if args.profile == "reference":
            for path in generate_reference_workbooks(out, seed, overwrite=args.force):
                print(f"written {path}")
        else:
            manifest = generate_portfolio(
                out,
                args.count or count,
                seed,
                with_updates=args.profile == "portfolio",
                overwrite=args.force,
            )
            manifest_path = out.parent / f"{out.name}_manifest.json"
            manifest_path.write_text(manifest.to_json(), encoding="utf-8")
            print(f"written {len(manifest.projects)} workbooks to {out}")
            print(f"expected results: {manifest_path}")
            for name, outcome in manifest.updates.items():
                print(f"update file {out.parent / (out.name + '_updates') / name}: {outcome}")
    except FileExistsError as exc:
        return error(f"{exc}. Use --force to overwrite it deliberately.")
    print(f"[{SYNTHETIC_DATA_NOTICE}]")
    return 0


def cmd_import(args, engine, operator: str) -> int:
    replacement = None
    if args.replace:
        if not args.reason.strip():
            return error('--replace requires --reason "why this version replaces the previous one"')
        replacement = ReplacementRequest(args.reason)
    missing = [p for p in args.paths if not p.exists()]
    if missing:
        return error(f"not found: {', '.join(map(str, missing))}")
    print(reporting.render_import(import_paths(engine, args.paths, operator, replacement)))
    return 0


def cmd_report(args, engine, _operator) -> int:
    with engine.connect() as conn:
        projects = load_project_financials(conn)
        print(
            reporting.render_portfolio(
                projects, summarize_portfolio(projects), count_excluded_rows(conn), str(args.db)
            )
        )
    return 0


def cmd_project(args, engine, _operator) -> int:
    project_id = args.project_id.strip().upper()
    with engine.connect() as conn:
        project = next(
            (p for p in load_project_financials(conn) if p.project_id == project_id), None
        )
        if project is None:
            return error(f"no imported project {project_id}")
        print(
            reporting.render_project(
                project,
                active_version(conn, project_id),
                load_budget_line_usage(conn, project_id),
                len(list_row_exceptions(conn, project_id)),
            )
        )
    return 0


def cmd_exceptions(args, engine, _operator) -> int:
    with engine.connect() as conn:
        print(
            reporting.render_exceptions(
                list_row_exceptions(conn, args.project, args.severity),
                list_overruns(conn),
                list_documents_charged_twice(conn),
            )
        )
    return 0


def cmd_review(args, engine, operator: str) -> int:
    decision = ReviewDecision.ACCEPT if args.accept else ReviewDecision.REJECT
    try:
        result = review_row(engine, args.row_id, decision, args.reason, operator)
    except ReviewError as exc:
        return error(str(exc))
    print(
        f"Review #{result.review_id}: row #{result.row_id} {result.decision.value} "
        f"by {operator}. The totals now use this decision; the import decision is kept."
    )
    return 0


def cmd_compare(args, engine, _operator) -> int:
    if not args.path.is_file():
        return error(f"not a file: {args.path}")
    with engine.connect() as conn:
        print(reporting.render_comparison(compare_with_active(conn, args.path)))
    return 0


def cmd_reconcile(args, engine, _operator) -> int:
    with engine.connect() as conn:
        batch = None if args.all else (args.batch or latest_batch_id(conn))
        items = reconcile_files(conn, batch)
        checks = check_report_against_files(conn)
    print(reporting.render_reconciliation(items))
    print(reporting.render_totals_check(checks))
    all_ok = all(i.check != "MISMATCH" for i in items) and all(c.ok for c in checks)
    return 0 if all_ok else 1


def cmd_trace(args, engine, _operator) -> int:
    with engine.connect() as conn:
        if args.row is not None:
            title, traces = f"row #{args.row}", trace_row(conn, args.row)
        elif args.project_id and args.reference:
            title = f"{args.project_id} / {args.reference}"
            traces = trace_expense(conn, args.project_id, args.reference)
        else:
            return error("give PROJECT_ID REFERENCE, or --row ID")
    print(reporting.render_trace(title, traces))
    return 0 if traces else 1


def cmd_history(args, engine, _operator) -> int:
    with engine.connect() as conn:
        print(reporting.render_history(import_history(conn)))
    return 0


def cmd_benchmark(args) -> int:
    if not args.folder.is_dir():
        return error(f"not a folder: {args.folder}")
    runs = run_benchmark(args.folder, max(1, args.repeat), args.memory)
    print(reporting.render_benchmark(args.folder, runs, environment()))
    return 0 if all(run.checks_ok for run in runs) else 1


COMMANDS = {
    "import": cmd_import,
    "report": cmd_report,
    "project": cmd_project,
    "exceptions": cmd_exceptions,
    "review": cmd_review,
    "compare": cmd_compare,
    "reconcile": cmd_reconcile,
    "trace": cmd_trace,
    "history": cmd_history,
}


if __name__ == "__main__":
    sys.exit(main())
