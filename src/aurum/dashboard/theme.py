"""Visual identity of the dashboard: sober night blue, off-white, matte gold.

The CSS below is our own static text. It is the ONLY place where the dashboard passes
`unsafe_allow_html=True`; data from workbooks is never rendered as HTML or Markdown.
Colour is never the only carrier of information: statuses are always written in words.
"""

import streamlit as st

NIGHT_BLUE = "#14213D"
OFF_WHITE = "#F7F5F0"
MATTE_GOLD = "#B8954A"
INK = "#1F2430"
MUTED_LINE = "#D9D4C7"

PAGE_TITLE = "AURUM - financial monitoring demonstrator"

_CSS = f"""
<style>
.stApp {{ background-color: {OFF_WHITE}; color: {INK}; }}
[data-testid="stSidebar"] {{ background-color: {NIGHT_BLUE}; }}
[data-testid="stSidebar"] * {{ color: {OFF_WHITE}; }}
[data-testid="stSidebar"] input, [data-testid="stSidebar"] [data-baseweb="select"] * {{
    color: {INK};
}}
h1, h2, h3 {{ color: {NIGHT_BLUE}; }}
h1 {{ border-bottom: 3px solid {MATTE_GOLD}; padding-bottom: 0.3rem; }}
[data-testid="stMetric"] {{
    background-color: #FFFFFF;
    border: 1px solid {MUTED_LINE};
    border-left: 4px solid {MATTE_GOLD};
    border-radius: 4px;
    padding: 0.5rem 0.8rem;
}}
[data-testid="stMetricValue"] {{ font-size: 1.35rem; color: {NIGHT_BLUE}; }}
[data-testid="stMetricValue"] div, [data-testid="stMetricValue"] p {{
    overflow: visible; white-space: normal; text-overflow: clip; font-size: 1.35rem;
}}
.stButton button, .stDownloadButton button, [data-testid="stFormSubmitButton"] button {{
    border: 1px solid {NIGHT_BLUE};
}}
</style>
"""


def apply_theme() -> None:
    """Inject the static CSS block (our own constant, never data)."""
    st.markdown(_CSS, unsafe_allow_html=True)
