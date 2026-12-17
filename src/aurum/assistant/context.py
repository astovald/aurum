"""Per-session conversation context. One SessionContext per user session, never shared.

It keeps what the conversation is about (filters, period, selected project), the data
version the answers were computed on, and a short history. When the data changes (new
import, replacement or review), earlier results are dropped so that no stale figure is
reused.
"""

from collections import deque
from dataclasses import dataclass, field

MAX_TURNS = 6  # question/answer pairs kept for the model


@dataclass
class Turn:
    question: str
    answer: str


@dataclass
class SessionContext:
    session_id: str
    filters: dict[str, str] = field(default_factory=dict)  # same keys as ScopeParams
    project_id: str | None = None
    data_version: str | None = None
    history: deque = field(default_factory=lambda: deque(maxlen=MAX_TURNS))
    notices: list[str] = field(default_factory=list)

    def reset(self) -> None:
        self.filters.clear()
        self.project_id = None
        self.history.clear()
        self.notices.clear()

    def sync(self, current_version: str) -> bool:
        """Drop the history if the data changed since the last answer. Returns True then."""
        if self.data_version is not None and self.data_version != current_version:
            self.history.clear()
            self.notices.append(
                "The data changed since the previous answer (new import or "
                "review): earlier results were discarded."
            )
            self.data_version = current_version
            return True
        self.data_version = current_version
        return False

    def remember(self, question: str, answer: str) -> None:
        self.history.append(Turn(question[:500], answer[:1500]))

    def describe(self) -> str:
        parts = [f"{k}={v}" for k, v in sorted(self.filters.items())]
        if self.project_id:
            parts.append(f"selected project={self.project_id}")
        return ", ".join(parts) or "no filter, no selected project"


class SessionStore:
    """Sessions keyed by an opaque id. Each id gets its own context."""

    def __init__(self) -> None:
        self._sessions: dict[str, SessionContext] = {}

    def get(self, session_id: str) -> SessionContext:
        if session_id not in self._sessions:
            self._sessions[session_id] = SessionContext(session_id)
        return self._sessions[session_id]

    def drop(self, session_id: str) -> None:
        self._sessions.pop(session_id, None)
