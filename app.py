"""Streamlit UI for the bus insights chatbot (Hebrew, right-to-left).

Run from this folder:
    streamlit run app.py
"""
import pandas as pd
import streamlit as st

from agent import (CHART_LOG, MAX_ROWS, QUERY_LOG, agent as chat_agent, ask_stream,
                   check_setup, execute_query, get_schema)
from charts import render_charts

st.set_page_config(page_title="תובנות אוטובוסים", page_icon="🚌", layout="centered")

# Right-to-left layout for Hebrew. SQL, code blocks and data tables stay left-to-right.
st.markdown(
    """
    <style>
    .stApp, .block-container { direction: rtl; }
    .block-container { padding-top: 2rem; padding-bottom: 6rem; max-width: 820px; text-align: right; }
    section[data-testid="stSidebar"] { direction: rtl; text-align: right; }
    [data-testid="stChatInput"] textarea { direction: rtl; text-align: right; }
    code, pre, [data-testid="stDataFrame"], [data-testid="stTable"] { direction: ltr; text-align: left; }
    .welcome { text-align: center; margin-top: 8vh; margin-bottom: 2rem; }
    .welcome h1 { font-size: 2rem; font-weight: 600; }
    .welcome p { color: #8a8a8a; }
    </style>
    """,
    unsafe_allow_html=True,
)

setup_error = check_setup()
if setup_error:
    st.error(setup_error)
    st.stop()

if "messages" not in st.session_state:
    st.session_state.messages = []

CHAT_VIEW, SQL_VIEW = "צ'אט", "קונסולת SQL"
SUGGESTIONS = [
    "באיזו תחנה יש הכי הרבה עליות בבקרים של ימי חול?",
    "הצג בתרשים את מספר העליות לפי קו",
    "כמה משפיעים ימי גשם על נפח הנוסעים?",
    "איפה כדאי למקם מוקדי הסעה?",
]
TOOL_LABELS = {
    "get_schema": "בודק את מבנה מסד הנתונים...",
    "run_sql": "מריץ שאילתה על מסד הנתונים...",
    "visualize": "בונה תרשים...",
    "optimize_shuttles": "מחשב מיקום אופטימלי להסעות...",
}


def show_query_result(query: dict, toggle_key: str) -> None:
    if query["error"]:
        st.error(query["error"])
        return
    if not query["columns"]:
        st.caption("אין תוצאות.")
        return
    if st.toggle("הצג נתונים", key=toggle_key):
        st.dataframe(pd.DataFrame(query["rows"], columns=query["columns"]), hide_index=True)
        if query["truncated"]:
            st.caption(f"מוצגות {MAX_ROWS} השורות הראשונות.")
        else:
            st.caption(f"{len(query['rows'])} שורות")


def show_queries(queries: list[dict], key_prefix: str) -> None:
    label = "הצג SQL" if len(queries) == 1 else f"הצג SQL ({len(queries)} שאילתות)"
    with st.expander(label, expanded=False):
        for number, query in enumerate(queries, start=1):
            if len(queries) > 1:
                st.caption(f"שאילתה {number}")
            st.code(query["sql"], language="sql")
            show_query_result(query, toggle_key=f"{key_prefix}-{number}")


def stream_reply(prompt: str) -> tuple[str, list[dict], list[dict]]:
    """Show the assistant's reply as it streams. Returns the text, the SQL it ran, and its charts."""
    status = st.empty()
    body = st.empty()
    status.caption("חושב...")
    text = ""
    try:
        for kind, value in ask_stream(prompt):
            if kind == "tool":
                status.caption(TOOL_LABELS.get(value, f"משתמש בכלי {value}..."))
            else:
                text += value
                body.markdown(text + " ▌")
    except Exception as err:
        text += f"\n\nהבקשה נכשלה: {type(err).__name__}: {err}"
    status.empty()
    body.markdown(text)
    charts = list(CHART_LOG)
    if charts:
        render_charts(charts)
    return text.strip(), list(QUERY_LOG), charts


def chat_view() -> None:
    pending = st.session_state.pop("pending_prompt", None)
    prompt = st.chat_input("שאלו כל דבר על נתוני האוטובוסים") or pending

    if not st.session_state.messages and not prompt:
        st.markdown(
            '<div class="welcome"><h1>🚌 תובנות אוטובוסים</h1>'
            "<p>שאלו אותי כל דבר על נתוני הנסיעות באוטובוסים.</p></div>",
            unsafe_allow_html=True,
        )
        columns = st.columns(2)
        for index, suggestion in enumerate(SUGGESTIONS):
            if columns[index % 2].button(suggestion, key=f"suggestion-{index}", width="stretch"):
                st.session_state.pending_prompt = suggestion
                st.rerun()
        return

    for index, message in enumerate(st.session_state.messages):
        with st.chat_message(message["role"]):
            st.markdown(message["content"])
            if message.get("charts"):
                render_charts(message["charts"], key_prefix=f"msg{index}")
            if message["queries"]:
                show_queries(message["queries"], key_prefix=f"msg{index}")

    if prompt:
        st.session_state.messages.append({"role": "user", "content": prompt, "queries": [], "charts": []})
        with st.chat_message("user"):
            st.markdown(prompt)
        with st.chat_message("assistant"):
            answer, queries, charts = stream_reply(prompt)
            if queries:
                show_queries(queries, key_prefix=f"msg{len(st.session_state.messages)}")
        st.session_state.messages.append(
            {"role": "assistant", "content": answer, "queries": queries, "charts": charts})


def sql_view() -> None:
    st.subheader("קונסולת SQL")
    st.caption("הריצו שאילתות קריאה בלבד ישירות מול מסד הנתונים.")
    sql_text = st.text_area(
        "SQL",
        value="SELECT line_number, COUNT(*) AS boardings\nFROM boardings\nGROUP BY line_number\nORDER BY boardings DESC;",
        height=160,
    )
    if st.button("הרץ שאילתה", type="primary"):
        result = execute_query(sql_text)
        if result["error"]:
            st.error(result["error"])
        elif not result["columns"]:
            st.info("השאילתה לא החזירה תוצאות.")
        else:
            st.dataframe(pd.DataFrame(result["rows"], columns=result["columns"]), hide_index=True)
            if result["truncated"]:
                st.caption(f"מוצגות {MAX_ROWS} השורות הראשונות.")


with st.sidebar:
    st.header("🚌 תובנות אוטובוסים")
    if st.button("➕ שיחה חדשה", width="stretch"):
        st.session_state.messages = []
        chat_agent.messages.clear()
        st.rerun()
    view = st.radio("תצוגה", [CHAT_VIEW, SQL_VIEW], label_visibility="collapsed")
    st.caption("נתונים מדומים. שאלו בשפה חופשית.")
    with st.expander("סכמת מסד הנתונים"):
        st.code(get_schema(), language="text")

if view == CHAT_VIEW:
    chat_view()
else:
    sql_view()
