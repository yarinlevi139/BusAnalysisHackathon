"""Streamlit UI for the Bus Insights chatbot with geographic route maps.

Run from this folder: streamlit run app.py
"""
import pandas as pd
import streamlit as st

from agent import (CHART_LOG, MAX_ROWS, QUERY_LOG, agent as chat_agent,
                   ask_stream, check_setup, execute_query, get_schema)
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
    if query.get("error"):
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
        for number, query in enumerate(queries, 1):
            if len(queries) > 1:
                st.caption(f"שאילתה {number}")
            st.code(query["sql"], language="sql")
            if query.get("params"):
                st.caption(f"SQL parameters: {query['params']}")
            show_query_result(query, toggle_key=f"{key_prefix}-{number}")


def stream_reply(prompt: str, chart_prefix: str = "live") -> tuple[str, list[dict], list[dict]]:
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
    body.markdown(text or "No response was returned.")
    charts = list(CHART_LOG)
    if charts:
        render_charts(charts, key_prefix=chart_prefix)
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
            if cols[index % 2].button(suggestion, key=f"suggestion-{index}",
                                      use_container_width=True):
                st.session_state.pending_prompt = suggestion
                st.rerun()
        return

    for index, message in enumerate(st.session_state.messages):
        with st.chat_message(message["role"]):
            st.markdown(message["content"])
            if message.get("charts"):
                render_charts(message["charts"], key_prefix=f"msg{index}")
            if st.session_state.get("developer_mode", False) and message.get("queries"):
                show_queries(message["queries"], key_prefix=f"msg{index}")

    if prompt:
        st.session_state.messages.append({
            "role": "user", "content": prompt, "queries": [], "charts": []})
        with st.chat_message("user"):
            st.markdown(prompt)
        with st.chat_message("assistant"):
            answer, queries, charts = stream_reply(
                prompt, chart_prefix=f"msg{len(st.session_state.messages)}")
            if st.session_state.get("developer_mode", False) and queries:
                show_queries(queries, key_prefix=f"msg{len(st.session_state.messages)}")
        st.session_state.messages.append({
            "role": "assistant", "content": answer, "queries": queries, "charts": charts})


def sql_view() -> None:
    st.subheader("SQL console")
    st.caption("Run read-only PostgreSQL queries against your AWS RDS database.")
    st.caption("Default SQL ranks geographic origin → destination areas, never Ride IDs. "
               "It uses validated coordinates and ~250 m grid cells; the chatbot's "
               "geographic tool also falls back to Stops coordinates where necessary.")
    sql_text = st.text_area("SQL", value=r"""WITH raw AS (
    SELECT
        BTRIM("bordingPointLat") AS olat,
        BTRIM("bordingPointLon") AS olon,
        BTRIM("destinationLat") AS dlat,
        BTRIM("destinationLon") AS dlon
    FROM "Ride"
), coords AS (
    SELECT olat::double precision AS origin_latitude,
           olon::double precision AS origin_longitude,
           dlat::double precision AS destination_latitude,
           dlon::double precision AS destination_longitude
    FROM raw
    WHERE olat ~ '^[0-9]+(\.[0-9]+)?$'
      AND olon ~ '^[0-9]+(\.[0-9]+)?$'
      AND dlat ~ '^[0-9]+(\.[0-9]+)?$'
      AND dlon ~ '^[0-9]+(\.[0-9]+)?$'
), valid AS (
    SELECT * FROM coords
    WHERE origin_latitude BETWEEN 28.5 AND 34
      AND destination_latitude BETWEEN 28.5 AND 34
      AND origin_longitude BETWEEN 33.5 AND 36.5
      AND destination_longitude BETWEEN 33.5 AND 36.5
)
SELECT ROUND(AVG(origin_latitude)::numeric, 5) AS origin_latitude,
       ROUND(AVG(origin_longitude)::numeric, 5) AS origin_longitude,
       ROUND(AVG(destination_latitude)::numeric, 5) AS destination_latitude,
       ROUND(AVG(destination_longitude)::numeric, 5) AS destination_longitude,
       COUNT(*) AS ride_records
FROM valid
GROUP BY
    FLOOR((origin_latitude - 28) / (250.0 / 1.5 / 111320)),
    FLOOR((origin_longitude - 33) / (250.0 / 1.5 / (111320 * 0.88))),
    FLOOR((destination_latitude - 28) / (250.0 / 1.5 / 111320)),
    FLOOR((destination_longitude - 33) / (250.0 / 1.5 / (111320 * 0.88)))
ORDER BY ride_records DESC
LIMIT 10;""", height=270)
    if st.button("Run query", type="primary"):
        result = execute_query(sql_text)
        if result["error"]:
            st.error(result["error"])
        elif not result["columns"]:
            st.info("השאילתה לא החזירה תוצאות.")
        else:
            st.dataframe(pd.DataFrame(result["rows"], columns=result["columns"]),
                         hide_index=True, use_container_width=True)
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
