"""Small display helpers shared by the dashboard pages.

They only FORMAT values that service.py returns; they never compute a figure.
Text that may come from workbooks goes through `plain` (tables, st.text) or `md_escape`
(alerts and captions, which Streamlit renders as Markdown).
"""

import re
from decimal import Decimal

import pandas as pd
import streamlit as st

from aurum.exports import safe_cell
from aurum.reporting import clean
from aurum.schemas import ProjectSummary

# Every ASCII punctuation character can be backslash-escaped in Markdown. Escaping them
# all disables links, images, emphasis, Streamlit colour/icon directives (":...:") and
# LaTeX ("$"), so untrusted text is displayed exactly as it is.
_MARKDOWN_PUNCTUATION = re.compile(r"([\\`*_{}\[\]()#+\-.!|<>~$:=\"'&%^/?,;@])")


def plain(value: object) -> str:
    """Untrusted text as one safe line (control and invisible characters replaced)."""
    return clean(value)


def md_escape(value: object) -> str:
    """Untrusted text for a Markdown-rendering element (st.error, st.caption, ...)."""
    return _MARKDOWN_PUNCTUATION.sub(r"\\\1", plain(value))


def fmt_amount(value: Decimal | None) -> str:
    """'12,345.67' (thousands separator, 2 decimals). Formatting only, no arithmetic."""
    return "" if value is None else f"{value:,.2f}"


def fmt_pct(value: Decimal | None) -> str:
    return "n/a (not computable)" if value is None else f"{value:.2f}%"


def status_text(project: ProjectSummary) -> str:
    """Status in words, so that it never depends on colour."""
    if project.status == "OVER BUDGET":
        return f"OVER BUDGET by {fmt_amount(project.overrun)} {project.currency}"
    if project.status == "no budget":
        return "No budget (rate not computable)"
    return "Within budget"


def show_table(rows: list[dict], empty_text: str = "No rows.") -> None:
    """A read-only table whose column labels are the keys of the row dicts."""
    if not rows:
        st.text(empty_text)
        return
    # Streamlit's own "Download as CSV" button on every table does not neutralise formulas,
    # so text cells get the same protection as AURUM's exports (leading quote).
    safe_rows = [
        {k: safe_cell(v) if isinstance(v, str) else v for k, v in row.items()} for row in rows
    ]
    st.dataframe(pd.DataFrame(safe_rows), hide_index=True)


def show_scope(description: str, budget_note: str, has_period: bool) -> None:
    """Which perimeter the page covers, and the budget rule when a period is set."""
    st.caption("Scope: " + md_escape(description))
    if has_period:
        st.warning(budget_note)
