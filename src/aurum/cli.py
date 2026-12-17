"""Command line interface. One small handler per command; figures always come from
finance.py and provenance.py, never from here."""

import argparse
import subprocess
import sys
from datetime import date
from pathlib import Path

from aurum import SYNTHETIC_DATA_NOTICE, __version__, reporting
from aurum.benchmark import environment, run_benchmark
from aurum.compare import compare_with_active
from aurum.config import load_settings
from aurum.db import create_db_engine
from aurum.exceptions import (
    list_documents_charged_twice,
    list_line_overruns,
    list_overruns,
    list_row_exceptions,
)
from aurum.exports import export_all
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
from aurum.scope import Scope, ScopeError

LOCAL_HOST = "127.0.0.1"
DASHBOARD_APP = Path(__file__).parent / "dashboard" / "app.py"


def add_scope_options(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group("scope (same filters as the dashboard and the API)")
    group.add_argument(
        "--from",
        dest="period_start",
        type=date.fromisoformat,
        help="expenses dated from YYYY-MM-DD (budgets stay full-duration)",
    )
    group.add_argument(
        "--to", dest="period_end", type=date.fromisoformat, help="expenses dated up to YYYY-MM-DD"
    )
    for name in ("programme", "donor", "country", "sector"):
        group.add_argument(f"--{name}")


def scope_from(args) -> Scope:
    return Scope(
        args.period_start,
        args.period_end,
        args.programme,
        args.donor,
        args.country,
        args.sector,
        getattr(args, "project", None),
    )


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

    report = sub.add_parser("report", help="portfolio report (budget, retained, balance, %%)")
    add_scope_options(report)
    report.add_argument("--project", help="one project only (same as the other views)")

    proj = sub.add_parser("project", help="one project: figures and budget lines")
    proj.add_argument("project_id")

    exc = sub.add_parser("exceptions", help="anomalies, their effect on totals and actions")
    exc.add_argument("--project")
    exc.add_argument("--severity", choices=("blocking", "pending", "info"))
    add_scope_options(exc)

    exp = sub.add_parser("export", help="CSV exports for Power BI, with a manifest")
    exp.add_argument("--out", type=Path, default=Path("var/exports"))
    exp.add_argument("--project")
    add_scope_options(exp)

    api = sub.add_parser("api", help="start the read-only API (local only by default)")
    api.add_argument("--host", default=LOCAL_HOST)
    api.add_argument("--port", type=int, default=8000)

    dash = sub.add_parser("dashboard", help="start the Streamlit dashboard (local only)")
    dash.add_argument("--port", type=int, default=8501)

    ask = sub.add_parser("ask", help="ask a question (local model if available, else offline)")
    ask.add_argument("question")
    ask.add_argument("--offline", action="store_true", help="never use the local model")

    ev = sub.add_parser("assistant-eval", help="score the assistant on the 10 reference questions")
    ev.add_argument("--mode", choices=("offline", "llm"), default="offline")
    ev.add_argument("--out", type=Path, help="write the detailed JSON report here")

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
    if hasattr(args, "period_start"):
        try:
            scope_from(args)
        except ScopeError as exc:
            return error(str(exc))
    if args.command == "generate":
        return cmd_generate(args)
    if args.command == "benchmark":
        return cmd_benchmark(args)
    if args.command == "assistant-eval":
        return cmd_assistant_eval(args)
    if args.command != "import" and not args.db.exists():
        return error(
            f"no database at {args.db}. Check --db / AURUM_DB_PATH, or run "
            "'aurum import <folder>' first."
        )
    if args.command == "api":
        return cmd_api(args)
    if args.command == "dashboard":
        return cmd_dashboard(args)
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
    if args.count is not None and (args.profile == "reference" or args.count < 1):
        return error("--count needs the portfolio or scale profile and a positive number")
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
    result = import_paths(engine, args.paths, operator, replacement)
    print(reporting.render_import(result))
    attention = [f for f in result.files if f.outcome.value in ("rejected", "conflict")]
    if attention:
        print(
            f"{len(attention)} file(s) rejected or in conflict: nothing was taken from them. "
            "Exit code 1."
        )
        return 1
    return 0


def cmd_report(args, engine, _operator) -> int:
    scope = scope_from(args)
    with engine.connect() as conn:
        projects = load_project_financials(conn, scope)
        excluded = count_excluded_rows(conn, scope)
    totals = summarize_portfolio(projects)
    print(reporting.render_portfolio(projects, totals, excluded, str(args.db), scope))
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
    scope = scope_from(args)
    with engine.connect() as conn:
        rows = list_row_exceptions(conn, scope.project_id, args.severity, scope)
        overruns = list_overruns(conn, scope)
        shared = list_documents_charged_twice(conn, scope)
        lines = list_line_overruns(conn, scope)
    print(reporting.render_exceptions(rows, overruns, shared, lines))
    return 0


def cmd_review(args, engine, operator: str) -> int:
    decision = ReviewDecision.ACCEPT if args.accept else ReviewDecision.REJECT
    try:
        result = review_row(engine, args.row_id, decision, args.reason, operator)
    except ReviewError as exc:
        return error(str(exc))
    print(
        f"Review #{result.review_id}: row #{result.row_id} {result.decision.value} "
        f"by {reporting.clean(operator)}. The totals now use this decision; the import "
        "decision is kept."
    )
    return 0


def cmd_compare(args, engine, _operator) -> int:
    if not args.path.is_file():
        return error(f"not a file: {args.path}")
    with engine.connect() as conn:
        result = compare_with_active(conn, args.path)
    print(reporting.render_comparison(result))
    return 2 if result.status == "error" else 0


def cmd_reconcile(args, engine, _operator) -> int:
    with engine.connect() as conn:
        latest = latest_batch_id(conn)
        if args.batch is not None and not 1 <= args.batch <= (latest or 0):
            return error(f"no import batch #{args.batch} (batches: 1 to {latest or 0})")
        batch = None if args.all else (args.batch or latest)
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


def cmd_export(args, engine, _operator) -> int:
    scope = scope_from(args)
    with engine.connect() as conn:
        manifest = export_all(conn, args.out, scope)
    print(f"CSV files and {manifest.name} written to {args.out} ({scope.describe()})")
    print("Power BI recipe: docs/POWERBI.md")
    return 0


def cmd_api(args) -> int:
    import uvicorn

    from aurum.api import create_app

    if args.host != LOCAL_HOST:
        print(
            f"warning: listening on {args.host} exposes the API beyond this computer.",
            file=sys.stderr,
        )
    uvicorn.run(create_app(args.db, allowed_hosts=[args.host]), host=args.host, port=args.port)
    return 0


def cmd_dashboard(args) -> int:
    command = [
        sys.executable,
        "-m",
        "streamlit",
        "run",
        str(DASHBOARD_APP),
        "--server.address",
        LOCAL_HOST,
        "--server.port",
        str(args.port),
        "--server.headless",
        "true",
        "--browser.gatherUsageStats",
        "false",
        "--server.maxUploadSize",
        "20",
        "--",
        "--db",
        str(args.db),
    ]
    return subprocess.call(command)  # noqa: S603 - fixed command, no shell


def cmd_ask(args, engine, _operator) -> int:
    from aurum.assistant.agent import Assistant
    from aurum.assistant.context import SessionContext
    from aurum.assistant.llm import OllamaClient

    client = None
    if not args.offline:
        try:
            client = OllamaClient()
        except ValueError as exc:  # e.g. AURUM_OLLAMA_URL not local: answer offline
            print(f"warning: local model disabled ({exc}); offline answer.", file=sys.stderr)
    assistant = Assistant(engine, client, use_llm=client is not None)
    answer = assistant.ask(args.question, SessionContext("cli"))
    print(reporting.render_answer(answer))
    return 0


def cmd_assistant_eval(args) -> int:
    import json
    import tempfile

    from aurum.assistant.agent import Assistant
    from aurum.assistant.evaluation import build_evaluation_database, run_evaluation, summary
    from aurum.assistant.llm import OllamaClient

    client = OllamaClient()
    if args.mode == "llm" and not client.available():
        return error(f"{client.name} is not available (is Ollama running, model pulled?)")
    with tempfile.TemporaryDirectory(prefix="aurum-eval-") as tmp:
        engine = build_evaluation_database(Path(tmp))
        try:
            assistant = Assistant(engine, client, use_llm=args.mode == "llm")
            result = summary(run_evaluation(assistant))
        finally:
            engine.dispose()
    result["mode"] = args.mode if args.mode == "offline" else f"llm ({client.name}, real run)"
    print(reporting.render_evaluation(result))
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(result, indent=1, default=str), encoding="utf-8")
    return 0 if result["passed"] == result["questions"] else 1


def cmd_benchmark(args) -> int:
    if not args.folder.is_dir():
        return error(f"not a folder: {args.folder}")
    runs = run_benchmark(args.folder, max(1, args.repeat), args.memory)
    print(reporting.render_benchmark(args.folder, runs, environment()))
    return 0 if all(run.checks_ok for run in runs) else 1


COMMANDS = {
    "ask": cmd_ask,
    "export": cmd_export,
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
