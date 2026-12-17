"""Read-only tools the assistant may call. The model never touches SQL, files or the shell.

Each tool:
- declares its parameters as a Pydantic model (validated server-side, bounded strings,
  fixed patterns), so a malformed or malicious call is refused before any query runs;
- calls service.py only (parameterised SQLAlchemy queries, read-only);
- returns JSON-safe data with at most MAX_ITEMS items, plus "verified figures" and source
  references that the interface shows independently of the generated text.

Text coming from workbooks (names, suppliers, labels...) is untrusted data: it is
truncated, stripped of control characters and returned inside "data" only.
"""

import unicodedata
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import Connection

from aurum import service
from aurum.assistant.router import detect_sector
from aurum.money import format_money
from aurum.provenance import trace_expense, trace_reference
from aurum.scope import Scope

MAX_ITEMS = 20
MAX_TEXT = 120
PROJECT_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$"


class ToolError(ValueError):
    """The call was refused (unknown tool or invalid parameters). Nothing was queried."""


@dataclass(frozen=True)
class VerifiedFigure:
    label: str
    value: Decimal | None  # None = not computable (e.g. utilization with a zero budget)
    unit: str  # "EUR", "%", "rows"
    source: str  # how it was obtained: tool name and scope

    def display(self) -> str:
        if self.value is None:
            return "n/a (not computable)"
        if self.unit == "%":
            return f"{self.value:.2f}%"
        if self.unit == "rows":
            return f"{self.value:.0f}"
        return f"{self.value:,.2f} {self.unit}"


@dataclass
class ToolResult:
    tool: str
    data: dict
    figures: list[VerifiedFigure] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)


def safe_text(value: object) -> str:
    """Untrusted text: no control/format characters, bounded length."""
    text = "" if value is None else str(value)
    text = "".join(" " if unicodedata.category(c) in {"Cc", "Cf", "Zl", "Zp"} else c for c in text)
    return text[:MAX_TEXT]


class Params(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ScopeParams(Params):
    period_start: date | None = None
    period_end: date | None = None
    programme: str | None = Field(default=None, max_length=100)
    donor: str | None = Field(default=None, max_length=100)
    country: str | None = Field(default=None, max_length=60)
    sector: str | None = Field(default=None, max_length=60)


class ProjectParams(Params):
    project_id: str = Field(pattern=PROJECT_ID_PATTERN)
    period_start: date | None = None
    period_end: date | None = None


class OptionalProjectParams(Params):
    project_id: str | None = Field(default=None, pattern=PROJECT_ID_PATTERN)


class ExceptionParams(OptionalProjectParams):
    severity: Literal["blocking", "pending", "info"] | None = None


class TraceParams(Params):
    project_id: str | None = Field(default=None, pattern=PROJECT_ID_PATTERN)
    reference: str | None = Field(default=None, max_length=60, pattern=r"^[\w .\-/]+$")
    row_id: int | None = Field(default=None, ge=1, le=10**9)


class ListProjectsParams(ScopeParams):
    sort_by: Literal["budget", "retained", "utilization", "overrun"] = "budget"
    order: Literal["asc", "desc"] = "desc"
    limit: int = Field(default=10, ge=1, le=MAX_ITEMS)


class FindParams(Params):
    text: str = Field(min_length=2, max_length=60)


# --- tools -----------------------------------------------------------------------------------


def resolve_scope(conn: Connection, p: ScopeParams) -> Scope:
    """Map approximate filter values ('agriculture', 'kenya') to existing values.

    A value is accepted when it equals an existing value or is contained in exactly one
    of them (letter case ignored). Otherwise the call is refused with the valid values,
    so the model can retry: a filter never silently matches nothing.
    """
    options = service.filter_options(conn)
    choices = {
        "programme": options.programmes,
        "donor": options.donors,
        "country": options.countries,
        "sector": options.sectors,
    }
    values = {}
    for name, existing in choices.items():
        wanted = getattr(p, name)
        values[name] = None if wanted is None else _resolve(name, wanted, existing)
    return Scope(
        p.period_start,
        p.period_end,
        values["programme"],
        values["donor"],
        values["country"],
        values["sector"],
    )


def _resolve(name: str, wanted: str, existing: list[str]) -> str:
    key = wanted.casefold()
    exact = [x for x in existing if x.casefold() == key]
    partial = [x for x in existing if key in x.casefold()]
    if exact or len(partial) == 1:
        return (exact or partial)[0]
    listed = ", ".join(safe_text(x) for x in existing[:MAX_ITEMS])
    raise ToolError(f"no single {name} matches {safe_text(wanted)!r}; valid values: {listed}")


def get_portfolio_summary(conn: Connection, p: ScopeParams) -> ToolResult:
    scope = resolve_scope(conn, p)
    summary = service.portfolio(conn, scope)
    source = f"get_portfolio_summary ({scope.describe()})"
    figures = []
    for t in summary.totals:
        figures += [
            VerifiedFigure(f"Portfolio budget ({t.currency})", t.budget, t.currency, source),
            VerifiedFigure(f"Portfolio retained ({t.currency})", t.retained, t.currency, source),
            VerifiedFigure(f"Portfolio balance ({t.currency})", t.balance, t.currency, source),
            VerifiedFigure(f"Portfolio utilization ({t.currency})", t.utilization_pct, "%", source),
            VerifiedFigure(f"Projects ({t.currency})", Decimal(t.project_count), "rows", source),
        ]
    data = {
        "scope": scope.describe(),
        "budget_note": scope.budget_note,
        "totals": [
            t.model_dump(mode="json", exclude={"budget_cents", "retained_cents"})
            for t in summary.totals
        ],
        "rows_not_in_totals": summary.rows_not_in_totals,
    }
    return ToolResult("get_portfolio_summary", data, figures, ["aurum report"])


def get_project_budget(conn: Connection, p: ProjectParams) -> ToolResult:
    project_id = p.project_id.upper()
    scope = Scope(p.period_start, p.period_end, project_id=project_id)
    detail = service.project_detail(conn, project_id, scope)
    if detail is None:
        return ToolResult("get_project_budget", {"found": False, "project_id": project_id})
    s = detail.project
    source = f"get_project_budget {project_id}"
    figures = [
        VerifiedFigure(f"{project_id} approved budget", s.budget, s.currency, source),
        VerifiedFigure(f"{project_id} retained expenses", s.retained, s.currency, source),
        VerifiedFigure(f"{project_id} balance", s.balance, s.currency, source),
        VerifiedFigure(f"{project_id} utilization", s.utilization_pct, "%", source),
    ]
    if s.overrun:
        figures.append(VerifiedFigure(f"{project_id} overrun", s.overrun, s.currency, source))
    data = {
        "found": True,
        "project_id": project_id,
        "name": safe_text(s.project_name),
        "sector": s.sector,
        "country": safe_text(s.country),
        "status": s.status,
        "currency": s.currency,
        "budget_note": detail.scope.budget_note,
        "budget": str(s.budget),
        "retained": str(s.retained),
        "balance": str(s.balance),
        "utilization_pct": None if s.utilization_pct is None else str(s.utilization_pct),
        "budget_lines": [
            {"line": safe_text(x.line_code), "budget": str(x.budget), "retained": str(x.retained)}
            for x in detail.budget_lines[:MAX_ITEMS]
        ],
        "budget_lines_total": len(detail.budget_lines),
        "budget_lines_truncated": len(detail.budget_lines) > MAX_ITEMS,
        "open_issues": detail.issue_count,
    }
    sources = [f"{detail.active_file_name} > {detail.budget_cell} (approved budget)"]
    return ToolResult("get_project_budget", data, figures, sources)


def list_budget_overruns(conn: Connection, p: ScopeParams) -> ToolResult:
    scope = resolve_scope(conn, p)
    report = service.exception_report(conn, scope)
    source = f"list_budget_overruns ({scope.describe()})"
    items = report.overruns[:MAX_ITEMS]
    figures = []
    for o in items:
        figures += [
            VerifiedFigure(f"{o.project_id} approved budget", o.budget, o.currency, source),
            VerifiedFigure(f"{o.project_id} retained expenses", o.retained, o.currency, source),
            VerifiedFigure(f"{o.project_id} overrun", o.overrun, o.currency, source),
        ]
    data = {
        "scope": scope.describe(),
        "count": len(report.overruns),
        "truncated": len(report.overruns) > MAX_ITEMS,
        "overruns": [
            {
                "project_id": o.project_id,
                "budget": str(o.budget),
                "retained": str(o.retained),
                "overrun": str(o.overrun),
                "currency": o.currency,
            }
            for o in items
        ],
    }
    return ToolResult("list_budget_overruns", data, figures, ["aurum exceptions"])


def _issue_rows(
    conn: Connection, project_id: str | None, severity: str | None, rule_code: str | None
) -> tuple[list, int]:
    scope = Scope(project_id=project_id.upper()) if project_id else Scope()
    rows = service.exception_report(conn, scope, severity).row_issues
    if rule_code:
        rows = [r for r in rows if r.rule_code == rule_code]
    return rows[:MAX_ITEMS], len(rows)


def _issue_data(rows) -> list[dict]:
    return [
        {
            "row_id": r.row_id,
            "project_id": r.project_id,
            "reference": safe_text(r.reference),
            "rule": r.rule_code,
            "severity": r.severity,
            "decision": r.decision,
            "effect_on_totals": r.effect_on_totals,
            "excel_location": safe_text(r.excel_location),
            "observed": safe_text(r.observed),
        }
        for r in rows
    ]


def list_missing_documents(conn: Connection, p: OptionalProjectParams) -> ToolResult:
    rows, total = _issue_rows(conn, p.project_id, None, "DOCUMENT_MISSING")
    source = "list_missing_documents"
    data = {"count": total, "truncated": total > MAX_ITEMS, "rows": _issue_data(rows)}
    figures = [VerifiedFigure("Rows without supporting document", Decimal(total), "rows", source)]
    return ToolResult(
        "list_missing_documents", data, figures, [safe_text(r.excel_location) for r in rows]
    )


def list_exceptions(conn: Connection, p: ExceptionParams) -> ToolResult:
    rows, total = _issue_rows(conn, p.project_id, p.severity, None)
    data = {
        "count": total,
        "truncated": total > MAX_ITEMS,
        "rows": _issue_data(rows),
        "note": "An exception is a point to check, never evidence of fraud.",
    }
    figures = [VerifiedFigure("Row issues listed", Decimal(total), "rows", "list_exceptions")]
    return ToolResult("list_exceptions", data, figures, [safe_text(r.excel_location) for r in rows])


def trace_transaction(conn: Connection, p: TraceParams) -> ToolResult:
    if p.row_id is None and not p.reference:
        raise ToolError("give row_id, or a reference (and optionally project_id)")
    if p.row_id is not None:
        traces = [service.trace(conn, p.row_id)]
    else:
        found = (
            trace_expense(conn, p.project_id, p.reference)
            if p.project_id
            else trace_reference(conn, p.reference)
        )
        traces = [service.trace(conn, t.row_id) for t in found]
    traces = [t for t in traces if t is not None]
    truncated = len(traces) > MAX_ITEMS
    traces = traces[:MAX_ITEMS]
    if not traces:
        return ToolResult("trace_transaction", {"found": False})
    figures = [
        VerifiedFigure(
            f"{t.reference or t.row_id} amount",
            t.amount,
            t.currency or "",
            f"trace_transaction row #{t.row_id}",
        )
        for t in traces
        if t.amount is not None
    ]
    data = {
        "found": True,
        "truncated": truncated,
        "rows": [
            {
                "row_id": t.row_id,
                "project_id": t.project_id,
                "reference": safe_text(t.reference),
                "decision": t.decision,
                "import_decision": t.import_decision,
                "counted_in_totals": t.counted_in_totals,
                "amount": None if t.amount is None else str(t.amount),
                "currency": t.currency,
                "excel_location": safe_text(t.excel_location),
                "sha256": t.sha256,
                "issues": [{"rule": i["rule_code"], "severity": i["severity"]} for i in t.issues],
                "reviews": [{"decision": r["decision"], "at": r["reviewed_at"]} for r in t.reviews],
            }
            for t in traces
        ],
    }
    return ToolResult(
        "trace_transaction",
        data,
        figures,
        [f"{safe_text(t.excel_location)} (SHA-256 {t.sha256[:12]})" for t in traces],
    )


def list_projects(conn: Connection, p: ListProjectsParams) -> ToolResult:
    """Projects in scope ranked by budget, retained, utilization or overrun."""
    scope = resolve_scope(conn, p)
    projects = service.portfolio(conn, scope).projects
    key = {
        "budget": lambda x: x.budget,
        "retained": lambda x: x.retained,
        "overrun": lambda x: x.overrun,
        "utilization": lambda x: (
            x.utilization_pct if x.utilization_pct is not None else Decimal(-1)
        ),
    }[p.sort_by]
    ranked = sorted(projects, key=key, reverse=p.order == "desc")[: p.limit]
    source = f"list_projects ({scope.describe()}, by {p.sort_by} {p.order})"
    figures = []
    for x in ranked:
        figures += [
            VerifiedFigure(f"{x.project_id} approved budget", x.budget, x.currency, source),
            VerifiedFigure(f"{x.project_id} retained expenses", x.retained, x.currency, source),
            VerifiedFigure(f"{x.project_id} utilization", x.utilization_pct, "%", source),
        ]
    data = {
        "scope": scope.describe(),
        "count": len(projects),
        "truncated": len(projects) > len(ranked),
        "sorted_by": p.sort_by,
        "order": p.order,
        "projects": [
            {
                "project_id": x.project_id,
                "name": safe_text(x.project_name),
                "budget": str(x.budget),
                "retained": str(x.retained),
                "utilization_pct": None if x.utilization_pct is None else str(x.utilization_pct),
                "status": x.status,
            }
            for x in ranked
        ],
    }
    return ToolResult("list_projects", data, figures, ["aurum report"])


def find_projects(conn: Connection, p: FindParams) -> ToolResult:
    """Projects whose id, name, sector or country contains the text (case ignored).

    French or informal sector words ('agricole', 'solaire', 'eau') also match the sector.
    """
    needle = p.text.casefold()
    sector = detect_sector(p.text)
    matches = [
        x
        for x in service.portfolio(conn).projects
        if needle in " ".join((x.project_id, x.project_name, x.sector, x.country)).casefold()
        or x.sector == sector
    ]
    data = {
        "count": len(matches),
        "truncated": len(matches) > MAX_ITEMS,
        "projects": [
            {
                "project_id": x.project_id,
                "name": safe_text(x.project_name),
                "sector": x.sector,
                "country": safe_text(x.country),
            }
            for x in matches[:MAX_ITEMS]
        ],
    }
    return ToolResult("find_projects", data)


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    params: type[Params]
    run: object


TOOLS = {
    t.name: t
    for t in (
        Tool(
            "get_portfolio_summary",
            "Portfolio totals (budget, retained expenses, balance, utilization) for optional "
            "filters: period, programme, donor, country, sector.",
            ScopeParams,
            get_portfolio_summary,
        ),
        Tool(
            "get_project_budget",
            "Budget, retained expenses, balance, utilization, status and budget lines of one "
            "project, by its exact project_id (e.g. AGR-SN-001).",
            ProjectParams,
            get_project_budget,
        ),
        Tool(
            "list_budget_overruns",
            "Projects whose retained expenses exceed their approved budget, with optional "
            "filters (sector, programme, donor, country, period).",
            ScopeParams,
            list_budget_overruns,
        ),
        Tool(
            "list_missing_documents",
            "Expense rows without supporting document, optionally for one project.",
            OptionalProjectParams,
            list_missing_documents,
        ),
        Tool(
            "list_exceptions",
            "Rows that need verification or are NOT counted in the totals (rejected, pending, "
            "duplicate), with rule, effect on totals and Excel location. Use it to explain why "
            "a project total differs from its source file. Optional: one project, one severity.",
            ExceptionParams,
            list_exceptions,
        ),
        Tool(
            "trace_transaction",
            "Where an expense comes from: file, sheet, Excel row, hash, decision, issues. "
            "Give project_id and reference, or row_id.",
            TraceParams,
            trace_transaction,
        ),
        Tool(
            "list_projects",
            "Projects ranked by budget, retained expenses, utilization or overrun (largest "
            "or smallest first), with optional filters. At most 20 projects.",
            ListProjectsParams,
            list_projects,
        ),
        Tool(
            "find_projects",
            "Find projects whose id, name, sector or country contains a text. Use it to "
            "resolve a project mentioned by name, sector or country.",
            FindParams,
            find_projects,
        ),
    )
}


def run_tool(conn: Connection, name: str, arguments: dict | None) -> ToolResult:
    """Validate then run one tool. Unknown tools and invalid parameters raise ToolError."""
    tool = TOOLS.get(name)
    if tool is None:
        raise ToolError(f"unknown tool {safe_text(name)!r}; only read-only tools exist")
    try:
        params = tool.params.model_validate(arguments or {})
    except ValidationError as exc:
        details = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
        raise ToolError(f"invalid parameters for {name}: {details}") from exc
    return tool.run(conn, params)


def ollama_tool_specs() -> list[dict]:
    """Tool descriptions in the JSON-schema format Ollama's /api/chat expects."""
    specs = []
    for tool in TOOLS.values():
        schema = tool.params.model_json_schema()
        schema.pop("title", None)
        specs.append(
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": schema,
                },
            }
        )
    return specs


def money_text(value: Decimal | None, currency: str) -> str:
    return "n/a" if value is None else format_money(int(value * 100), currency)
