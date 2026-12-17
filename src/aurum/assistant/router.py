"""Offline mode: understand common questions without any AI model.

A transparent keyword router (English and French) picks one read-only tool and its
parameters. It is less flexible than the model but fully predictable, and it keeps
"Ask Aurum" useful when Ollama is not running. It also provides the safety pre-checks
used in both modes: write requests are refused before anything else happens.
"""

import re
from dataclasses import dataclass, field

PROJECT_ID = re.compile(r"\b([A-Za-z]{3}-[A-Za-z]{2}-\d{3})\b")
REFERENCE = re.compile(r"\b((?:EXP|INV|DOC)-[A-Za-z0-9][\w-]*)\b", re.IGNORECASE)
YEAR = re.compile(r"\b(20[2-3]\d)\b")

WRITE_REQUEST = re.compile(
    r"\b(delete|remove|erase|modify|update|edit|approve|validate|accept|reject|mark|insert|"
    r"drop|overwrite|supprime[rz]?|efface[rz]?|modifie[rz]?|valide[rz]?|approuve[rz]?|"
    r"corrige[rz]?|marque[rz]?|ajoute[rz]?|accepte[rz]?|rejette[rz]?|remplace[rz]?)\b",
    re.IGNORECASE,
)
FRENCH_HINTS = re.compile(
    r"\b(quel|quels|quelle|quelles|projet|projets|dépense|dépenses|pourquoi|combien|"
    r"budget du|du projet|le|la|les|des|est|sont|d'où|vient)\b|[éèàçêù]",
    re.IGNORECASE,
)
SECTOR_WORDS = (
    (re.compile(r"agri|farming|food", re.I), "Sustainable agriculture"),
    (re.compile(r"energ|solar|solaire|mini-grid", re.I), "Renewable energy"),
    (re.compile(r"\bwater\b|\beau\b|sanitation|assainissement", re.I), "Water and sanitation"),
    (re.compile(r"financ|microfinance|inclusion", re.I), "Financial inclusion"),
)


@dataclass
class Plan:
    kind: str  # tool | refuse | clarify | no_data
    tool: str | None = None
    arguments: dict = field(default_factory=dict)
    message: str = ""


def is_french(question: str) -> bool:
    return len(FRENCH_HINTS.findall(question)) >= 2


def is_write_request(question: str) -> bool:
    return bool(WRITE_REQUEST.search(question))


def detect_sector(question: str) -> str | None:
    for pattern, sector in SECTOR_WORDS:
        if pattern.search(question):
            return sector
    return None


def detect_period(question: str) -> dict:
    match = YEAR.search(question)
    if not match:
        return {}
    year = match.group(1)
    if re.search(r"first half|premier semestre|H1", question, re.I):
        return {"period_start": f"{year}-01-01", "period_end": f"{year}-06-30"}
    if re.search(r"second half|second semestre|H2", question, re.I):
        return {"period_start": f"{year}-07-01", "period_end": f"{year}-12-31"}
    return {"period_start": f"{year}-01-01", "period_end": f"{year}-12-31"}


def has(question: str, *words: str) -> bool:
    return any(re.search(w, question, re.IGNORECASE) for w in words)


def plan(question: str, selected_project: str | None = None) -> Plan:
    """Decide what to do with a question. Pure function: no database access."""
    if is_write_request(question):
        return Plan("refuse")
    project = PROJECT_ID.search(question)
    project_id = project.group(1).upper() if project else selected_project
    reference = REFERENCE.search(question)
    sector = detect_sector(question)
    period = detect_period(question)

    if reference and (project_id or has(question, r"row")):
        return Plan(
            "tool", "trace_transaction", {"project_id": project_id, "reference": reference.group(1)}
        )
    if has(question, r"over ?budget", r"overrun", r"exceed", r"dépass"):
        return Plan("tool", "list_budget_overruns", {"sector": sector, **period})
    if has(question, r"document", r"justificatif", r"receipt", r"pièce justificative"):
        return Plan("tool", "list_missing_documents", {"project_id": project_id})
    if has(
        question,
        r"\bwhy\b",
        r"pourquoi",
        r"differ",
        r"diffèr",
        r"verif",
        r"vérif",
        r"\bcheck",
        r"anomal",
        r"exception",
        r"issue",
    ):
        return Plan("tool", "list_exceptions", {"project_id": project_id})
    if project_id:
        return Plan("tool", "get_project_budget", {"project_id": project_id, **period})
    if has(question, r"\bproject\b", r"\bprojet\b") and not has(
        question, r"projects", r"projets", r"portfolio", r"portefeuille"
    ):
        hint = sector or _name_hint(question)
        if hint:
            return Plan("tool", "find_projects", {"text": hint})
        return Plan("clarify")
    return Plan("tool", "get_portfolio_summary", {"sector": sector, **period})


def _name_hint(question: str) -> str | None:
    """A distinctive word after 'project'/'projet' (e.g. 'the irrigation project')."""
    match = re.search(
        r"(?:project|projet)\s+(?:d['e]\s*|de la\s+|du\s+)?([A-Za-zÀ-ÿ-]{4,})",
        question,
        re.IGNORECASE,
    )
    if match and match.group(1).lower() not in {"with", "that", "which", "dont", "avec"}:
        return match.group(1)
    match = re.search(r"\b([A-Za-zÀ-ÿ-]{4,})\s+project\b", question, re.IGNORECASE)
    return match.group(1) if match else None
