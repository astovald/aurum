"""Ask Aurum page: questions in natural language, with verified figures shown apart.

- One SessionContext per browser session (st.session_state), never shared.
- The model's text is displayed as PLAIN TEXT (st.text): never Markdown, never HTML.
- Amounts are only taken from answer.figures, computed by AURUM's tools, and shown in a
  separate table; the generated text is never the source of a figure.
- Answers use the sidebar filters, like every other page.
- An answer is shown only while the data and the filters it was computed on are unchanged;
  after an import, a review, a replacement or a filter change it is withdrawn.
- Any failure of the assistant is shown on the page; the page itself never crashes.
"""

import json
import uuid

import streamlit as st
from sqlalchemy import Engine

from aurum import service
from aurum.assistant.agent import Answer, Assistant
from aurum.assistant.context import SessionContext
from aurum.assistant.llm import OllamaClient
from aurum.dashboard.components import md_escape, plain, show_table
from aurum.reporting import clean_block
from aurum.scope import Scope

SESSION_KEY = "ask_session"
ANSWER_KEY = "ask_last_answer"
TOGGLE_KEY = "ask_use_llm"
FIGURES_TITLE = "Verified figures (computed by AURUM, not by the model)"


def session_context() -> SessionContext:
    """This browser session's conversation context (created on first use)."""
    if SESSION_KEY not in st.session_state:
        st.session_state[SESSION_KEY] = SessionContext(session_id=uuid.uuid4().hex)
    return st.session_state[SESSION_KEY]


def scope_filters(scope: Scope) -> dict[str, str]:
    return {name: value for name, value in scope.as_dict().items() if value is not None}


def make_client() -> tuple[OllamaClient | None, str | None]:
    """The local Ollama client, or None with the reason (e.g. a non-local URL)."""
    try:
        return OllamaClient(), None
    except ValueError as exc:
        return None, str(exc)


def show_mode(client: OllamaClient | None, problem: str | None, use_llm: bool) -> bool:
    """Show which mode will answer. Returns True when the local model will be used."""
    llm_ready = use_llm and client is not None and client.available()
    model = client.name if client is not None else "none"
    mode = "LLM (local model)" if llm_ready else "offline (deterministic router)"
    st.text(f"Mode: {mode} | model: {plain(model)}")
    if problem:
        st.warning("Local model disabled: " + md_escape(problem))
    elif use_llm and not llm_ready:
        st.caption("The local model is not reachable: answers come from the offline router.")
    return llm_ready


def current_state(engine: Engine, scope: Scope) -> tuple[str, dict]:
    """What an answer depends on: the data version and the active filters."""
    with engine.connect() as conn:
        return service.data_version(conn), scope_filters(scope)


def ask(
    engine: Engine,
    client,
    llm_ready: bool,
    session: SessionContext,
    question: str,
    state: tuple[str, dict],
):
    try:
        answer = Assistant(engine, client, use_llm=llm_ready).ask(question, session)
    except Exception as exc:  # the page must stay usable whatever the assistant does
        st.error("The assistant could not answer: " + md_escape(exc))
        return
    st.session_state[ANSWER_KEY] = (question, answer, state)


def withdraw_stale_answer(session: SessionContext, state: tuple[str, dict]) -> None:
    stored = st.session_state.get(ANSWER_KEY)
    if stored is not None and stored[2] != state:
        st.session_state.pop(ANSWER_KEY)
        session.sync(state[0])  # drops the history if the data changed
        session.notices.append(
            "The data or the filters changed since the last answer: it "
            "was withdrawn. Ask again to get current figures."
        )


def show_answer(question: str, answer: Answer) -> None:
    st.subheader("Question")
    st.text(plain(question))
    st.subheader("Answer")
    st.text(clean_block(answer.text))
    st.caption(f"Answered in {md_escape(answer.mode)} mode ({md_escape(answer.kind)}).")
    st.subheader(FIGURES_TITLE)
    show_table(
        [
            {"Figure": plain(f.label), "Value": f.display(), "Source": plain(f.source)}
            for f in answer.figures
        ],
        "No figure in this answer.",
    )
    st.subheader("Sources")
    show_table([{"Source": plain(s)} for s in dict.fromkeys(answer.sources)], "No source cited.")
    st.subheader("Tool calls")
    show_table(
        [
            {
                "Tool": plain(c.get("tool")),
                "Arguments": plain(json.dumps(c.get("arguments"), default=str, ensure_ascii=False)),
                "Error": plain(c.get("error", "")),
            }
            for c in answer.tool_calls
        ],
        "No tool was called.",
    )
    for warning in answer.warnings:
        st.warning(md_escape(warning))


def render(engine: Engine, scope: Scope) -> None:
    st.title("Ask Aurum")
    st.markdown(
        "Ask a question about the portfolio, a project or an expense, in English or French. "
        "The assistant is **read-only**. Amounts are never taken from the generated text: "
        "they appear in the verified figures table, computed by AURUM."
    )
    session = session_context()
    if st.button("Reset conversation", key="ask_reset"):
        session.reset()
        st.session_state.pop(ANSWER_KEY, None)
    session.filters.clear()
    session.filters.update(scope_filters(scope))
    state = current_state(engine, scope)
    withdraw_stale_answer(session, state)
    client, problem = make_client()
    st.session_state.setdefault(TOGGLE_KEY, True)
    use_llm = st.toggle("Use the local model (Ollama) when available", key=TOGGLE_KEY)
    llm_ready = show_mode(client, problem, use_llm)
    st.text("Session context (applied to the answers): " + plain(session.describe()))
    question = st.chat_input("Your question (e.g. What is the portfolio total?)")
    if question:
        ask(engine, client, llm_ready, session, question, state)
    for notice in session.notices:
        st.info(md_escape(notice))
    session.notices.clear()  # each notice is shown once
    if ANSWER_KEY in st.session_state:
        show_answer(*st.session_state[ANSWER_KEY][:2])
