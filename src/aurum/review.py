"""Human review of pending rows: the only manual decision AURUM allows.

A reviewer can accept or reject a PENDING row of an active file version, with a
mandatory reason. The review is appended to `row_review`; the imported decision is never
modified. The latest review of a row decides whether it counts (see
finance.effective_rows); earlier reviews stay visible in `aurum trace`.

Rejected rows (blocking errors) and duplicates cannot be accepted here: their data is
wrong or repeated, so the fix belongs in the source file, followed by a re-import.

Known limit: reviews are attached to a row of one file version. After a replacement,
the rows of the new version start again from their own import decision.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import Engine, insert, select

from aurum import db
from aurum.rules import Decision


class ReviewDecision(StrEnum):
    ACCEPT = "accepted"
    REJECT = "rejected"


class ReviewError(ValueError):
    """The review is not allowed; nothing was recorded."""


@dataclass(frozen=True)
class ReviewResult:
    review_id: int
    row_id: int
    decision: ReviewDecision


def review_row(
    engine: Engine, row_id: int, decision: ReviewDecision, reason: str, operator: str
) -> ReviewResult:
    if not reason.strip():
        raise ReviewError("a review needs a reason")
    with engine.begin() as conn:
        row = conn.execute(
            select(db.expense_row.c.decision, db.project.c.active_file_id, db.expense_row.c.file_id)
            .select_from(db.expense_row)
            .join(db.source_file, db.source_file.c.id == db.expense_row.c.file_id)
            .outerjoin(db.project, db.project.c.project_id == db.source_file.c.project_id)
            .where(db.expense_row.c.id == row_id)
        ).first()
        if row is None:
            raise ReviewError(f"no expense row #{row_id}")
        if row.decision != Decision.PENDING.value:
            raise ReviewError(
                f"row #{row_id} was {row.decision} at import; only pending rows can be "
                "reviewed. Correct the source file and re-import instead."
            )
        if row.active_file_id != row.file_id:
            raise ReviewError(f"row #{row_id} belongs to a file version that is not active")
        review_id = conn.execute(
            insert(db.row_review).values(
                expense_row_id=row_id,
                decision=decision.value,
                reason=reason.strip(),
                operator=operator,
                reviewed_at=datetime.now(UTC).isoformat(timespec="seconds"),
            )
        ).inserted_primary_key[0]
    return ReviewResult(review_id, row_id, decision)
