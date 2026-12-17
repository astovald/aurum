"""The scope of a view: which projects and which expense dates are included.

One Scope object travels from the screen (or the API query, or the assistant tool call)
to finance.py, so that a screen, its export and its API response always cover exactly
the same perimeter and show the same figures.

Period rule: the period filters EXPENSES by date. Budgets are always the approved budget
for the whole project duration; they are never pro-rated to the period. Every view that
uses a period says so (see Scope.budget_note).
"""

from dataclasses import asdict, dataclass
from datetime import date


class ScopeError(ValueError):
    """Invalid filter values."""


@dataclass(frozen=True)
class Scope:
    period_start: date | None = None
    period_end: date | None = None
    programme: str | None = None
    donor: str | None = None
    country: str | None = None
    sector: str | None = None
    project_id: str | None = None

    def __post_init__(self):
        if self.period_start and self.period_end and self.period_end < self.period_start:
            raise ScopeError("period end is before period start")
        for name in ("programme", "donor", "country", "sector", "project_id"):
            value = getattr(self, name)
            if value is not None and (not value.strip() or len(value) > 200):
                raise ScopeError(f"invalid {name} filter")
        if self.project_id is not None:
            object.__setattr__(self, "project_id", self.project_id.strip().upper())

    @property
    def has_period(self) -> bool:
        return self.period_start is not None or self.period_end is not None

    def includes_date(self, value: date | None) -> bool:
        if not self.has_period:
            return True
        if value is None:
            return False
        if self.period_start and value < self.period_start:
            return False
        return not (self.period_end and value > self.period_end)

    def describe(self) -> str:
        parts = []
        if self.has_period:
            start = self.period_start.isoformat() if self.period_start else "start"
            end = self.period_end.isoformat() if self.period_end else "today"
            parts.append(f"expenses dated {start} to {end}")
        for name in ("programme", "donor", "country", "sector", "project_id"):
            value = getattr(self, name)
            if value:
                parts.append(f"{name.replace('_', ' ')} = {value}")
        return "; ".join(parts) or "all projects, all dates"

    @property
    def budget_note(self) -> str:
        if self.has_period:
            return (
                "Budget = approved budget for the WHOLE project duration (not pro-rated "
                "to the period); retained = accepted expenses dated in the period."
            )
        return "Budget = approved budget for the whole project duration."

    def as_dict(self) -> dict:
        return {k: (v.isoformat() if isinstance(v, date) else v) for k, v in asdict(self).items()}


ALL = Scope()
