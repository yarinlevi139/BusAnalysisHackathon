"""Streamlit UI for the Bus Insights chatbot with geographic route maps.

Run from this folder: streamlit run app.py
"""
import pandas as pd
import streamlit as st

from agent import (CHART_LOG, MAX_ROWS, QUERY_LOG, agent as chat_agent,
                   ask_stream, check_setup, execute_query, get_schema)
from charts import render_charts

st.set_page_config(page_title="Bus Insights", page_icon="🚌", layout="wide")
st.markdown("""
<style>
.block-container { padding-top: 1.4rem; padding-bottom: 5rem; max-width: 1180px; }
.welcome { text-align: center; margin-top: 7vh; margin-bottom: 2rem; }
.welcome h1 { font-size: 2.2rem; font-weight: 650; }
.welcome p { color: #8a8a8a; }

/* Hide the red cluster-distance slider (including its label and spacing). */
[data-testid="stElementContainer"]:has([data-testid="stSlider"]),
[data-testid="stSlider"] {
    display: none !important;
}

/* Hide the large journey/area/date metrics and remove their entire row. */
[data-testid="stHorizontalBlock"]:has(> [data-testid="stColumn"] [data-testid="stMetric"]),
[data-testid="stMetric"] {
    display: none !important;
}
</style>
""", unsafe_allow_html=True)

setup_error = check_setup()
if setup_error:
    st.error(setup_error)
    st.stop()

if "messages" not in st.session_state:
    st.session_state.messages = []

SUGGESTIONS = [
    "Cluster stops within 250 meters and show the most popular journey on a map",
    "Show the busiest boarding-to-destination clusters on a map",
    "Where should I order a 20-seat shuttle? Show pickup, dropoff and peak hours",
    "Recommend 5 shuttle corridors and expected departures per peak hour",
]
TOOL_LABELS = {
    "get_schema": "Checking database schema...",
    "run_sql": "Querying the database...",
    "visualize": "Building a chart...",
    "show_user_table": "Preparing a short, readable table...",
    "analyze_cluster_trips": "Clustering stops and calculating passenger routes...",
    "recommend_shuttle_routes": "Estimating peak demand and shuttle pickup points...",
}


def show_query_result(query: dict, toggle_key: str) -> None:
    if query.get("error"):
        st.error(query["error"])
        return
    if not query.get("columns"):
        st.caption("No result set.")
        return
    if st.toggle("Developer preview of SQL results", key=toggle_key):
        st.dataframe(pd.DataFrame(query["rows"], columns=query["columns"]),
                     hide_index=True, use_container_width=True)
        if query.get("truncated"):
            st.caption(f"Showing first {MAX_ROWS} rows.")
        else:
            st.caption(f"{len(query['rows'])} rows")


def show_queries(queries: list[dict], key_prefix: str) -> None:
    label = "Show SQL" if len(queries) == 1 else f"Show SQL ({len(queries)} queries)"
    with st.expander(label, expanded=False):
        for number, query in enumerate(queries, 1):
            if len(queries) > 1:
                st.caption(f"Query {number}")
            st.code(query["sql"], language="sql")
            if query.get("params"):
                st.caption(f"SQL parameters: {query['params']}")
            show_query_result(query, toggle_key=f"{key_prefix}-{number}")


def stream_reply(prompt: str, chart_prefix: str = "live") -> tuple[str, list[dict], list[dict]]:
    status = st.empty()
    body = st.empty()
    status.caption("Thinking...")
    text = ""
    try:
        for kind, value in ask_stream(prompt):
            if kind == "tool":
                status.caption(TOOL_LABELS.get(value, f"Using {value}..."))
            elif kind == "text":
                text += value
                body.markdown(text + " ▌")
    except Exception as err:
        text += f"\n\nRequest failed: {type(err).__name__}: {err}"
    status.empty()
    body.markdown(text or "No response was returned.")
    charts = list(CHART_LOG)
    if charts:
        render_charts(charts, key_prefix=chart_prefix)
    return text.strip(), list(QUERY_LOG), charts


def chat_view() -> None:
    pending = st.session_state.pop("pending_prompt", None)
    prompt = st.chat_input("Ask about boarding, alighting, routes, or geographic clusters") or pending

    if not st.session_state.messages and not prompt:
        st.markdown('<div class="welcome"><h1>🚌 Bus Insights</h1>'
                    '<p>Understand where passengers board, alight and travel.</p></div>',
                    unsafe_allow_html=True)
        cols = st.columns(2)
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
            st.info("The query returned no result set.")
        else:
            st.dataframe(pd.DataFrame(result["rows"], columns=result["columns"]),
                         hide_index=True, use_container_width=True)
            if result["truncated"]:
                st.caption(f"Showing first {MAX_ROWS} rows.")


with st.sidebar:
    st.header("🚌 Bus Insights")
    if st.button("➕ New chat", use_container_width=True):
        st.session_state.messages = []
        chat_agent.messages.clear()
        st.rerun()
    st.toggle("Developer mode (SQL details)", key="developer_mode",
              help="Hidden by default: the normal chat only shows relevant answers and readable charts.")
    view_options = ["Chat", "SQL console"] if st.session_state.developer_mode else ["Chat"]
    view = st.radio("View", view_options, label_visibility="collapsed")
    st.caption("Live PostgreSQL Ride and Stops tables · read-only analysis")
    if st.session_state.developer_mode:
        with st.expander("Database schema"):
            st.code(get_schema(), language="text")

if view == "Chat":
    chat_view()
else:
    sql_view()
