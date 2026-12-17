"""Read-only HTTP API (FastAPI). Every response comes from service.py.

- Read-only by design: imports, replacements and reviews go through the CLI or the
  dashboard, which call the same core functions and keep their audit trail.
- Listens on 127.0.0.1 only by default (`aurum api`); nothing is exposed on the network.
- Query parameters are validated by Pydantic/FastAPI; lists are bounded (max 1000 rows).
"""

from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import PlainTextResponse
from sqlalchemy import Connection

from aurum import SYNTHETIC_DATA_NOTICE, __version__, service
from aurum.db import create_db_engine
from aurum.exports import EXPORTS, export_csv
from aurum.indicators import INDICATORS
from aurum.schemas import (
    ExceptionReport,
    Expense,
    FilterOptions,
    ImportedFile,
    PortfolioSummary,
    ProjectDetail,
    Trace,
)
from aurum.scope import Scope, ScopeError

Text = Annotated[str | None, Query(max_length=200)]


def create_app(db_path: Path) -> FastAPI:
    engine = create_db_engine(db_path)
    app = FastAPI(
        title="AURUM API",
        version=__version__,
        description=f"Read-only API. {SYNTHETIC_DATA_NOTICE}.",
    )

    def connection() -> Iterator[Connection]:
        with engine.connect() as conn:
            yield conn

    def scope(
        period_start: date | None = None,
        period_end: date | None = None,
        programme: Text = None,
        donor: Text = None,
        country: Text = None,
        sector: Text = None,
        project_id: Text = None,
    ) -> Scope:
        try:
            return Scope(period_start, period_end, programme, donor, country, sector, project_id)
        except ScopeError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    Conn = Annotated[Connection, Depends(connection)]
    Filters = Annotated[Scope, Depends(scope)]

    @app.get("/health")
    def health(conn: Conn) -> dict:
        return {
            "status": "ok",
            "notice": SYNTHETIC_DATA_NOTICE,
            "data_version": service.data_version(conn),
        }

    @app.get("/portfolio", response_model=PortfolioSummary)
    def portfolio(conn: Conn, filters: Filters):
        return service.portfolio(conn, filters)

    @app.get("/projects/{project_id}", response_model=ProjectDetail)
    def project(project_id: str, conn: Conn, filters: Filters):
        detail = service.project_detail(conn, project_id[:40], filters)
        if detail is None:
            raise HTTPException(status_code=404, detail="project not found in this scope")
        return detail

    @app.get("/expenses", response_model=list[Expense])
    def expenses(
        conn: Conn,
        filters: Filters,
        decision: Annotated[
            str | None, Query(pattern="^(accepted|pending|rejected|duplicate|empty)$")
        ] = None,
        limit: Annotated[int, Query(ge=1, le=service.MAX_PAGE)] = 200,
        offset: Annotated[int, Query(ge=0)] = 0,
    ):
        return service.expenses(conn, filters, decision, limit, offset)

    @app.get("/exceptions", response_model=ExceptionReport)
    def exceptions(
        conn: Conn,
        filters: Filters,
        severity: Annotated[str | None, Query(pattern="^(blocking|pending|info)$")] = None,
    ):
        return service.exception_report(conn, filters, severity)

    @app.get("/rows/{row_id}/trace", response_model=Trace)
    def trace(row_id: int, conn: Conn):
        result = service.trace(conn, row_id)
        if result is None:
            raise HTTPException(status_code=404, detail="row not found")
        return result

    @app.get("/imports", response_model=list[ImportedFile])
    def imports(conn: Conn):
        return service.imports(conn)

    @app.get("/filters", response_model=FilterOptions)
    def filters(conn: Conn):
        return service.filter_options(conn)

    @app.get("/indicators")
    def indicators() -> list[dict]:
        return [indicator.__dict__ for indicator in INDICATORS]

    @app.get("/exports/{name}.csv", response_class=PlainTextResponse)
    def export(name: str, conn: Conn, filters: Filters):
        if name not in EXPORTS:
            raise HTTPException(status_code=404, detail=f"unknown export; use {list(EXPORTS)}")
        return PlainTextResponse(export_csv(conn, name, filters), media_type="text/csv")

    app.state.engine = engine
    return app
