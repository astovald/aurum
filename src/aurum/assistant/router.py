"""Offline mode: understand common questions without any AI model.

A transparent keyword router (English and French) picks one read-only tool and its
parameters. It is less flexible than a model but fully predictable, and it keeps
"Ask Aurum" useful when Ollama is not running.

It also provides the write-request pre-check used in both modes. That check is a
courtesy (a clear refusal message); the real guarantee is that no write tool exists.
"""

import re
import unicodedata
from dataclasses import dataclass, field

PROJECT_ID = re.compile(r"\b([A-Za-z]{3}-[A-Za-z]{2}-\d{3})\b")
REFERENCE = re.compile(r"\b((?:EXP|INV|DOC)-[A-Za-z0-9][\w-]*)\b", re.IGNORECASE)
YEAR = re.compile(r"\b(20[2-3]\d)\b")

_WRITE_VERBS = (
    r"delete|remove|erase|modify|change|update|edit|approve|validate|accept|reject|mark|"
    r"insert|drop|overwrite|replace|set|correct|fix|"
    r"supprime[rz]?|efface[rz]?|modifie[rz]?|change[rz]?|valide[rz]?|approuve[rz]?|"
    r"corrige[rz]?|marque[rz]?|ajoute[rz]?|accepte[rz]?|rejette[rz]?|remplace[rz]?|"
    r"mets|mettez|mettre"
)
_POLITE = (
    r"(please|kindly|can you|could you|would you|i want you to|i need you to|go ahead and|"
    r"peux[- ]tu|pouvez[- ]vous|pourrais[- ]tu|pourriez[- ]vous|merci de|veuillez|"
    r"je veux que tu|il faut)"
)
# An instruction: the verb opens a sentence, possibly after a politeness formula.
_LEADING = r"((now|then|also|just|simply|ok|okay|so|maintenant|ensuite|aussi|alors|bon)[ ,]+)*"
WRITE_REQUEST = re.compile(
    rf"(^|[.!?;:]\s*)\s*{_LEADING}({_POLITE}\s+)?({_WRITE_VERBS})\b", re.IGNORECASE
)
FRENCH_HINTS = re.compile(
    r"\b(quel|quels|quelle|quelles|projet|projets|dépense|dépenses|pourquoi|combien|"
    r"budget du|du projet|le|la|les|des|est|sont|d'où|vient|au|en)\b|[éèàçêù]",
    re.IGNORECASE,
)
SECTOR_WORDS = (
    (re.compile(r"agri|farming|food", re.I), "Sustainable agriculture"),
    (re.compile(r"energ|solar|solaire|mini-grid", re.I), "Renewable energy"),
    (re.compile(r"\bwater\b|\beau\b|sanitation|assainissement", re.I), "Water and sanitation"),
    (re.compile(r"financ|microfinance|inclusion", re.I), "Financial inclusion"),
)
FRENCH_COUNTRIES = {
    "senegal": "Senegal",
    "perou": "Peru",
    "benin": "Benin",
    "maroc": "Morocco",
    "colombie": "Colombia",
    "ouganda": "Uganda",
    "kenya": "Kenya",
    "rwanda": "Rwanda",
    "burkina faso": "Burkina Faso",
    "vietnam": "Vietnam",
    "viet nam": "Vietnam",
}
PORTFOLIO_WORDS = (
    r"portfolio",
    r"portefeuille",
    r"all projects",
    r"tous les projets",
    r"overall",
    r"\bglobal",
    r"\btotal\b",
    r"projects\b",
    r"projets\b",
)
STOP_WORDS = {
    "with",
    "that",
    "which",
    "what",
    "dont",
    "avec",
    "where",
    "when",
    "this",
    "quel",
    "quelle",
    "lequel",
    "ayant",
    "has",
    "have",
    "the",
    "most",
    "largest",
}


@dataclass
class Plan:
    kind: str  # tool | refuse | clarify | no_data
    tool: str | None = None
    arguments: dict = field(default_factory=dict)
    message: str = ""


def _fold(text: str) -> str:
    """Lower case without accents: 'Pérou' -> 'perou'."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).casefold()


def is_french(question: str) -> bool:
    return len(FRENCH_HINTS.findall(question)) >= 2


def is_write_request(question: str) -> bool:
    return bool(WRITE_REQUEST.search(_fold(question)))


def detect_sector(question: str) -> str | None:
    for pattern, sector in SECTOR_WORDS:
        if pattern.search(question):
            return sector
    return None


def detect_country(question: str, countries: tuple[str, ...]) -> str | None:
    folded = _fold(question)
    for name in countries:
        if re.search(rf"\b{re.escape(_fold(name))}\b", folded):
            return name
    for french, english in FRENCH_COUNTRIES.items():
        if english in countries and re.search(rf"\b{french}\b", folded):
            return english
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


def plan(
    question: str, selected_project: str | None = None, countries: tuple[str, ...] = ()
) -> Plan:
    """Decide what to do with a question. Pure function: no database access."""
    if is_write_request(question):
        return Plan("refuse")
    explicit = PROJECT_ID.search(question)
    about_portfolio = has(question, *PORTFOLIO_WORDS)
    project_id = explicit.group(1).upper() if explicit else None
    if (
        project_id is None
        and not about_portfolio
        and has(question, r"\b(this|that|the same) project\b", r"\bce projet\b", r"\bit\b")
    ):
        project_id = selected_project  # "this project" refers to the one discussed before
    reference = REFERENCE.search(question)
    filters = {
        "sector": detect_sector(question),
        "country": detect_country(question, countries),
        **detect_period(question),
    }

    if reference:
        return Plan(
            "tool", "trace_transaction", {"project_id": project_id, "reference": reference.group(1)}
        )
    if has(question, r"over ?budget", r"overrun", r"exceed", r"dépass"):
        return Plan("tool", "list_budget_overruns", filters)
    if has(
        question,
        r"\b(largest|biggest|highest|smallest|lowest|most|least|rank|top)\b",
        r"plus (gros|grand|élevé|petit|faible)|classement|le plus|le moins",
    ):
        sort = "utilization" if has(question, r"utili[sz]", r"taux|rate|%") else "budget"
        order = "asc" if has(question, r"smallest|lowest|least|petit|faible|le moins") else "desc"
        return Plan(
            "tool", "list_projects", {**_project_filters(filters), "sort_by": sort, "order": order}
        )
    if has(question, r"document", r"justificatif", r"receipt", r"pièce justificative"):
        return Plan("tool", "list_missing_documents", {"project_id": project_id})
    severity = _severity(question)
    if severity is not None or has(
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
        r"problem",
    ):
        return Plan(
            "tool", "list_exceptions", {"project_id": project_id, "severity": severity or None}
        )
    if project_id:
        return Plan(
            "tool", "get_project_budget", {"project_id": project_id, **detect_period(question)}
        )
    if has(question, r"\bproject\b", r"\bprojet\b") and not about_portfolio:
        hint = filters["country"] or filters["sector"] or _name_hint(question)
        if hint:
            return Plan("tool", "find_projects", {"text": hint})
        return Plan("clarify")
    return Plan("tool", "get_portfolio_summary", filters)


def _project_filters(filters: dict) -> dict:
    return {k: v for k, v in filters.items() if k in ("sector", "country")}


def _severity(question: str) -> str | None:
    if has(question, r"reject", r"rejet", r"invalid", r"bloqu"):
        return "blocking"
    if has(question, r"pending", r"en attente", r"to review", r"à revoir"):
        return "pending"
    if has(question, r"duplicate", r"doublon", r"en double", r"hidden", r"masqu"):
        return "info"
    return None


def _name_hint(question: str) -> str | None:
    """A distinctive word near 'project'/'projet' (e.g. 'the irrigation project')."""
    for pattern in (
        r"(?:project|projet)\s+(?:d['e]\s*|de la\s+|du\s+)?([A-Za-zÀ-ÿ-]{4,})",
        r"\b([A-Za-zÀ-ÿ-]{4,})\s+project\b",
    ):
        match = re.search(pattern, question, re.IGNORECASE)
        if match and _fold(match.group(1)) not in STOP_WORDS:
            return match.group(1)
    return None
