"""Chat with a Strands agent about the existing Israeli AWS RDS database.

Setup:
    python -m pip install -r requirements.txt
    # Configure PGHOST (defaults to provided RDS), PGDATABASE, PGUSER, PGPASSWORD.
    # PostgreSQL must have the existing "Ride" and "Stops" tables.
    streamlit run app.py
"""
import os
import json
import queue
import threading
from collections.abc import Iterator

import boto3
import psycopg
from db import connect_readonly, healthcheck, DatabaseConfigurationError
from strands import Agent, tool
from strands.models import BedrockModel
from strands.models.bedrock import CacheConfig
from journey_intents import classify_geographic_request, format_cluster_answer
from table_presenter import curate_table
from geo_insights import (
    analyze_cluster_trips as calculate_cluster_routes,
    recommend_shuttle_routes as calculate_shuttle_plan,
)

MODEL_ID = "us.amazon.nova-lite-v1:0"
REGION = "us-east-1"
MAX_ROWS = 100
MAX_CHART_ROWS = 5000  # chart data is rendered, not sent to the model, so it can hold more rows
CHART_TYPES = ("table", "bar", "pie", "line", "heatmap", "map")

SYSTEM_PROMPT = """You are Bus Insights, a data analyst connected to an EXISTING real PostgreSQL database in Israel.
Use the user's actual PostgreSQL schema; DO NOT request synthetic data imports. Data is not fabricated.
Tables and column names are CASE-SENSITIVE: ALWAYS use quoted "Ride", "Stops", "Routes".

Important: "Ride" records journeys/ride events, each row includes boarding and destination coordinates:
- "Ride"."bordingPointLat", "Ride"."bordingPointLon" (the typo 'bording' is real)
- "Ride"."destinationLat", "Ride"."destinationLon"
- "Ride"."date" is a timestamp; "departureStopId" and "destinationStopId" optionally reference "Stops"."stopId".
- The Ride location columns are VARCHAR. Validate numeric strings before casting to FLOAT.
- "Stops" contains "stopLat", "stopLon", "stopName", "city" (also VARCHAR coordinates).
- "Routes" contains routeId, routeShortName; Ride may reference routeId.
- GTFS "Trips"."tripId" is a VEHICLE schedule ID and is NOT a passenger origin->destination journey.
- Do not use 'boardings', 'stops', 'trip_id', 'boarded_at' or SQLite syntax: those do NOT describe this database.

When asked 'most taken trip', 'where do people board and alight', or to map journeys,
ALWAYS call analyze_cluster_trips; it groups by geographic boarding->destination areas, not vehicle trip ID.
When asked where/when to order a shuttle, ALWAYS call recommend_shuttle_routes;
tell users that recommendations are preliminary demand-only screens, not confirmed unmet capacity.
NEVER answer journey popularity with MAX("Ride"."id"), ORDER BY id DESC, or COUNT of a trip ID.
Always calculate COUNT(*) grouped by geographical origin and destination CLUSTERS.
Ranking is by Ride records, NOT unique passengers. Some records may be incomplete or have missing coordinates.
A nearest named stop is an approximate location and must not be called a verified boarding point.

Stop clusters are spatial grid cells with conservative maximum diameter of radius_m. Adjacent cells
can split near stops: do not claim DBSCAN or exact complete-linkage. The map connector is NOT a road route.
The top-journies cluster-marker statistics are counts within the displayed top journeys, not all rides.
Shuttle planning uses workdays Sunday–Thursday and averaged peak-hour rides over the calendar date span.
Vehicle count, existing services, free seats, operating costs and passenger identities are not known.
There is no duration, transfer, or fare field in the user-provided Ride schema; do not invent those metrics.

Use only SELECT with PostgreSQL syntax for SQL tools. Prefer aggregate counts, avoid selecting any
passenger names, account IDs, or other personal information. Never expose passenger-level records.
For an ordinary greeting do not call tools. When data is required always call a tool, never invent counts.
For charts use visualize. Map charts render with free OpenStreetMap tiles, no API key.
When producing USER-FACING answers, think like a nontechnical passenger or operations planner.
FIRST interpret the user's intent: which location, quantity, time period, comparison or action
would they want to see? Select only the 2-5 fields that answer that question; never dump the
complete SQL result or a database table. Rename SQL aggregates in meaningful English,
e.g. "Boarding area", "Alighting area", "Passenger rides", "Peak hour".
For every request where a TABLE makes the answer easier, call show_user_table with a
read-only aggregated SQL query, select_columns (comma-separated exact SQL result columns),
and friendly_labels (semicolon-separated column:Readable label). Show at most 5 rows normally;
use more only when the user explicitly asks for top N (max 10 shown). Select only aggregated,
non-identifying data. Explain the single most important finding in plain language.
Do not call visualize(chart_type='table') unless necessary; if you do, its table also auto-curates.
Do not show raw IDs, technical cluster keys, raw GPS coordinates, or personal fields unless
location coordinates were specifically requested (personal identifiers are never displayed).
Never render SELECT * as an end-user table. If a query fails, fix it based on the reported error.
Be concise, distinguish estimates from facts.
"""


@tool
def get_schema() -> str:
    """List accessible tables and columns in the configured PostgreSQL schema."""
    schema = os.environ.get("PGSCHEMA", "public")
    sql = """SELECT table_name, column_name, data_type
             FROM information_schema.columns
             WHERE table_schema = %s
             ORDER BY table_name, ordinal_position"""
    with connect_readonly() as conn:
        records = conn.execute(sql, (schema,)).fetchall()
    grouped: dict[str, list[str]] = {}
    for table, column, dtype in records:
        grouped.setdefault(table, []).append(f"{column} {dtype}")
    return "\n".join(f"{table}({', '.join(cols)})"
                     for table, cols in grouped.items()) or f"No accessible tables in schema {schema}."


QUERY_LOG: list[dict] = []


def execute_query(query: str, max_rows: int = MAX_ROWS) -> dict:
    """Execute one SELECT/WITH query against PostgreSQL in a read-only session."""
    query = query.strip()
    # Avoid multi-statement execution. The server also enforces read-only transactions.
    normalized = query.rstrip(";").strip()
    if (not normalized or ";" in normalized or
            not normalized.lower().startswith(("select ", "select\n", "with ", "with\n"))):
        return {"sql": query, "columns": [], "rows": [], "truncated": False,
                "error": "Only a single PostgreSQL SELECT or WITH ... SELECT statement is allowed."}
    try:
        with connect_readonly() as conn:
            with conn.cursor() as cur:
                cur.execute(normalized)
                columns = [d.name for d in cur.description or []]
                rows = cur.fetchmany(max_rows + 1) if columns else []
        return {"sql": normalized, "columns": columns, "rows": rows[:max_rows],
                "truncated": len(rows) > max_rows, "error": None}
    except (psycopg.Error, DatabaseConfigurationError, OSError) as err:
        return {"sql": normalized, "columns": [], "rows": [],
                "truncated": False, "error": str(err)}


@tool
def run_sql(query: str) -> str:
    """Run read-only PostgreSQL SQL on the configured AWS RDS database.

    Args:
        query: A single SELECT (or WITH ... SELECT) statement. Results are capped at 100 rows.
    """
    result = execute_query(query)
    QUERY_LOG.append(result)
    if result["error"]:
        return f"SQL error: {result['error']}. Fix the query and try again."
    if not result["columns"]:
        return "The query returned no result set."
    output = [" | ".join(result["columns"])] + [" | ".join(str(v) for v in row) for row in result["rows"]]
    if not result["rows"]:
        output.append("(no rows)")
    if result["truncated"]:
        output.append(f"(showing first {MAX_ROWS} rows; use GROUP BY or LIMIT to narrow the result)")
    return "\n".join(output)


CHART_LOG: list[dict] = []


def _log_geo_report(report: dict, title: str, display_rows: int = 3) -> None:
    """Shared audit trail for model-tool and deterministic-chat geographic queries."""
    CHART_LOG.append({"chart_type": "od_map", "title": title, "analysis": report, "display_rows": display_rows})
    QUERY_LOG.append({
        "sql": report["source_sql"], "params": report["source_params"],
        "columns": ["origin_cluster", "destination_cluster", "ride_records", "busiest_hour"],
        "rows": [(r["origin_cluster"], r["destination_cluster"], r["rides"],
                  r["busiest_hour"]) for r in report["routes"]],
        "truncated": False, "error": None,
    })



@tool
def show_user_table(
    sql: str,
    title: str,
    select_columns: str = "",
    friendly_labels: str = "",
    max_display_rows: int = 5,
) -> str:
    """Show a concise, readable table that answers the user's actual question.

    Choose the columns as if you were the end user: only the meaningful
    dimensions and metrics, not every database column. Use aggregated SQL.
    Raw SQL stays available only in developer mode.

    Args:
        sql: One read-only SELECT returning aggregated, non-identifying data.
        title: User-friendly title describing the specific question answered.
        select_columns: Comma-separated exact SQL result column names, best 2-5.
        friendly_labels: Semicolon-separated mapping column:Friendly heading (optional).
        max_display_rows: Number of useful rows to show, 1-10. Default 5.
    """
    result = execute_query(sql, max_rows=MAX_ROWS)
    QUERY_LOG.append(result)
    if result["error"]:
        return f"SQL error: {result['error']}. Correct the query and try again."
    if not result["rows"]:
        return "No matching data was found. Tell the user the result is empty."
    try:
        table = curate_table(
            result["columns"], result["rows"], selected=select_columns,
            labels=friendly_labels, row_limit=max_display_rows,
        )
    except (TypeError, ValueError) as err:
        return f"Cannot display this table: {err}"
    table["title"] = title.strip() or "Relevant results"
    CHART_LOG.append(table)
    return (f"Focused table displayed in the app with columns {table['columns']} "
            f"and {len(table['rows'])} rows. Summarize its key result in plain language; "
            "do not reproduce a raw SQL table in the chat text.")


@tool
def visualize(chart_type: str, sql: str, title: str = "",
              x: str = "", y: str = "", color: str = "",
              select_columns: str = "", friendly_labels: str = "") -> str:
    """Render a chart in the app from a SQL query. Also describe the takeaway in your written answer.

    Args:
        chart_type: one of table, bar, pie, line, heatmap, map.
        sql: a single SELECT returning exactly the columns the chart needs, already aggregated.
        title: a short, specific chart title.
        x: result column for the x-axis / category / pie label (the latitude column for a map). Omit for a table.
        y: result column for the y-axis / numeric value (the longitude column for a map). Omit for a table.
        color: optional result column for the series / heatmap intensity / map weight.
        select_columns: For table charts, comma-separated exact result column names (2-5).
        friendly_labels: For tables, semicolon-separated column:Friendly heading mappings.
    """
    chart_type = chart_type.strip().lower()
    x, y, color = x.strip(), y.strip(), color.strip()
    if chart_type not in CHART_TYPES:
        return f"Unknown chart_type '{chart_type}'. Choose one of: {', '.join(CHART_TYPES)}."
    result = execute_query(sql, max_rows=MAX_CHART_ROWS)
    if result["error"]:
        return f"SQL error building the chart: {result['error']}. Fix the query and try again."
    if not result["columns"]:
        return "That query returned no result set, so there is nothing to chart."
    if not result["rows"]:
        return "That query returned no rows, so there is nothing to chart. Loosen the filters and retry."
    missing = [name for name in (x, y, color) if name and name not in result["columns"]]
    if missing:
        return (f"Columns {missing} are not in the query result {result['columns']}. "
                "Use the exact column names from your SELECT.")
    if chart_type == "table":
        try:
            table = curate_table(result["columns"], result["rows"],
                                 selected=select_columns, labels=friendly_labels,
                                 row_limit=5)
        except (ValueError, TypeError) as err:
            return f"Cannot create a readable table: {err}"
        table["title"] = title.strip() or "Relevant results"
        CHART_LOG.append(table)
        return ("A focused table is visible to the user. Summarize the most useful "
                "result without dumping technical fields.")
    CHART_LOG.append({
        "chart_type": chart_type, "title": title.strip(),
        "x": x, "y": y, "color": color, "sql": sql,
        "columns": result["columns"], "rows": result["rows"], "truncated": result["truncated"],
    })
    return (f"Chart ready: a {chart_type} titled {title.strip()!r} with {len(result['rows'])} row(s). "
            "Now state the takeaway in words for the user.")



@tool
def analyze_cluster_trips(
    radius_m: int = 250,
    top_n: int = 10,
    include_local: bool = False,
    date_from: str = "",
    date_to: str = "",
) -> str:
    """Rank origin-coordinate to destination-coordinate journeys from the existing Ride table,
    grouping nearby coordinates into small geographic cells, and draw OpenStreetMap in chat.

    Args:
        radius_m: Maximum grid cell diagonal in meters, 50..3000 (default 250).
        top_n: Number of ranked OD cluster pairs shown, 1..30.
        include_local: Include journeys whose origin and destination are inside the same cluster.
        date_from: Optional YYYY-MM-DD.
        date_to: Optional YYYY-MM-DD.
    """
    try:
        report = calculate_cluster_routes(radius_m=radius_m, top_n=top_n,
                                          include_local=include_local,
                                          date_from=date_from, date_to=date_to)
    except (ValueError, psycopg.Error, DatabaseConfigurationError, OSError, KeyError) as err:
        return f"Geographic analysis failed: {err}"
    _log_geo_report(report, "Most popular passenger journeys in Israel")
    return json.dumps({
        "map_rendered_in_chat": True,
        "summary": report["summary"],
        "top_journeys": [{"rank": r["rank"], "from_cluster": r["origin_cluster"],
                          "to_cluster": r["destination_cluster"],
                          "passenger_rides": r["rides"],
                          "pickup_stop": r["pickup_stop_name"],
                          "dropoff_stop": r["dropoff_stop_name"],
                          "peak_hour": r["busiest_hour"]} for r in report["routes"]],
        "notes": report["notes"]}, ensure_ascii=False)


@tool
def recommend_shuttle_routes(
    radius_m: int = 250,
    top_n: int = 8,
    shuttle_capacity: int = 20,
    date_from: str = "",
    date_to: str = "",
) -> str:
    """Recommend hypothetical shuttle pickup/dropoff stops and departure cadence.

    Uses real Ride coordinates from existing AWS RDS tables.
    Ranks directed geographic OD cluster pairs by average Sunday-Thursday
    riders in the busiest clock hour; excludes intra-cluster journeys.
    Displays the recommended OD links on an OpenStreetMap chat map.
    Important: these are preliminary demand screens, not proof of unmet transit needs.

    Args:
        radius_m: Maximum distance between stops in a cluster, metres (default 250).
        top_n: Number of suggested OD corridors, 1..30.
        shuttle_capacity: Assumed passengers carried by one shuttle departure, 5..100.
        date_from: Optional YYYY-MM-DD.
        date_to: Optional YYYY-MM-DD.
    """
    try:
        report = calculate_shuttle_plan(radius_m=radius_m, top_n=top_n,
                                        shuttle_capacity=shuttle_capacity,
                                        date_from=date_from, date_to=date_to)
    except (ValueError, psycopg.Error, DatabaseConfigurationError, OSError, KeyError) as err:
        return f"Shuttle screening failed: {err}"
    _log_geo_report(report, "Potential shuttle corridors · RDS ride records")
    return json.dumps({
        "map_rendered_in_chat": True,
        "mode": "preliminary shuttle screening using RDS Ride records",
        "assumed_shuttle_capacity": shuttle_capacity,
        "israeli_workdays": report["workdays"],
        "corridors": [{
            "rank": r["rank"], "pickup": r["pickup_stop_name"],
            "dropoff": r["dropoff_stop_name"],
            "from_cluster": r["origin_cluster"], "to_cluster": r["destination_cluster"],
            "peak_time": r["peak_window"],
            "average_weekday_peak_riders_per_hour": r["average_weekday_peak_riders_per_hour"],
            "total_ride_records": r["rides"],
            "suggested_departures_per_peak_hour": r["suggested_departures_per_peak_hour"],
            "suggested_headway_minutes": r["suggested_headway_minutes"],
            "review_status": r["screening_status"],
        } for r in report["routes"]],
        "limitations": report["notes"],
    }, ensure_ascii=False)


_event_queue: queue.Queue | None = None


def _forward_events(**kwargs) -> None:
    """Strands callback: pass streamed text and tool starts to whoever is consuming ask_stream()."""
    if _event_queue is None:
        return
    if kwargs.get("data"):
        _event_queue.put(("text", kwargs["data"]))
    tool_use = kwargs.get("event", {}).get("contentBlockStart", {}).get("start", {}).get("toolUse")
    if tool_use:
        _event_queue.put(("tool", tool_use["name"]))


def _schema_for_prompt() -> str:
    """Embed a compact, relevant portion of the live schema in the agent prompt."""
    try:
        schema = get_schema()
        return "\n".join(line for line in schema.splitlines()
                         if line.startswith(('Ride(', 'Stops(', 'Routes(', 'Route(',
                                             'RideType(', 'StopTimes(', 'BusStation(')))
    except Exception:
        return ""



def build_system_prompt() -> str:
    """Instructions plus the live schema, so the agent never has to spend a turn calling get_schema."""
    schema = _schema_for_prompt()
    if not schema:
        return SYSTEM_PROMPT
    return f"{SYSTEM_PROMPT}\n\nDatabase schema:\n{schema}"


# cache_config strategy='auto' detects whether the model/region supports Bedrock prompt caching and, if so,
# caches the (static) system prompt + schema and the tool definitions so they are not re-billed every turn.
model = BedrockModel(model_id=MODEL_ID, region_name=REGION,
                     cache_config=CacheConfig(strategy="auto", tools_ttl=True))
agent = Agent(model=model, tools=[get_schema, run_sql, show_user_table, visualize, analyze_cluster_trips, recommend_shuttle_routes],
              system_prompt=build_system_prompt(), callback_handler=_forward_events)


class _TagFilter:
    """Removes Nova's <thinking>...</thinking> blocks and <response> tags from streamed text."""

    TAGS = ("<thinking>", "</thinking>", "<response>", "</response>")

    def __init__(self) -> None:
        self._buffer = ""
        self._in_thinking = False

    def feed(self, chunk: str) -> str:
        self._buffer += chunk
        out = []
        while self._buffer:
            if self._in_thinking:
                end = self._buffer.find("</thinking>")
                if end == -1:
                    # Keep a possible partial closing tag for the next chunk.
                    self._buffer = self._buffer[-(len("</thinking>") - 1):]
                    break
                self._buffer = self._buffer[end + len("</thinking>"):]
                self._in_thinking = False
                continue
            start = self._buffer.find("<")
            if start == -1:
                out.append(self._buffer)
                self._buffer = ""
                break
            out.append(self._buffer[:start])
            rest = self._buffer[start:]
            tag = next((t for t in self.TAGS if rest.startswith(t)), None)
            if tag:
                self._in_thinking = tag == "<thinking>"
                self._buffer = rest[len(tag):]
            elif any(t.startswith(rest) for t in self.TAGS):
                self._buffer = rest
                break
            else:
                out.append("<")
                self._buffer = rest[1:]
        return "".join(out)

    def flush(self) -> str:
        rest, self._buffer = ("" if self._in_thinking else self._buffer), ""
        return rest


def check_setup() -> str | None:
    """Validate connectivity and required existing tables without trying to import or write data."""
    try:
        healthcheck()
        with connect_readonly() as conn:
            schema = os.environ.get("PGSCHEMA", "public")
            cols = conn.execute("""SELECT table_name, column_name
                FROM information_schema.columns
                WHERE table_schema=%s AND table_name IN ('Ride','Stops')""",
                (schema,)).fetchall()
        by_table = {}
        for table, column in cols:
            by_table.setdefault(table, set()).add(column)
        must_have = {
            'Ride': {'date', 'bordingPointLat', 'bordingPointLon',
                     'destinationLat', 'destinationLon',
                     'departureStopId', 'destinationStopId'},
            'Stops': {'stopId', 'stopName', 'stopLat', 'stopLon', 'city'},
        }
        for table, required in must_have.items():
            missing = sorted(required - by_table.get(table, set()))
            if missing:
                return (f'Connected to PostgreSQL, but {schema}."{table}" is missing '
                        f'columns: {", ".join(missing)}. Check PGSCHEMA and database schema.')
    except (DatabaseConfigurationError, psycopg.Error, OSError) as err:
        return f"PostgreSQL setup/connection failed: {err}"
    if not os.environ.get("AWS_BEARER_TOKEN_BEDROCK") and boto3.Session().get_credentials() is None:
        return ("No Bedrock credentials found. Set AWS_BEARER_TOKEN_BEDROCK or configure AWS credentials "
                "before starting the chatbot.")
    return None



FOLLOW_UP = "Using the query results above, state the final answer in plain English with the concrete numbers."


def _stream_turn(prompt: str) -> Iterator[tuple[str, str]]:
    """Run one agent call in a background thread, yielding ("text", chunk) and ("tool", name) events."""
    global _event_queue
    events: queue.Queue = queue.Queue()
    errors: list[BaseException] = []
    done = object()

    def run() -> None:
        try:
            agent(prompt)
        except BaseException as err:  # re-raised in the consumer's thread
            errors.append(err)
        finally:
            events.put(done)

    _event_queue = events
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    tag_filter = _TagFilter()
    pending_break = False
    has_text = False
    try:
        while (event := events.get()) is not done:
            kind, value = event
            if kind == "tool":
                pending_break = has_text
                yield event
                continue
            text = tag_filter.feed(value)
            if not has_text:
                text = text.lstrip()
            if text:
                if pending_break:
                    # Separate text written before and after a tool call.
                    text = "\n\n" + text.lstrip()
                    pending_break = False
                has_text = True
                yield ("text", text)
        tail = tag_filter.flush().rstrip()
        if tail:
            yield ("text", tail)
    finally:
        _event_queue = None
        thread.join()
    if errors:
        raise errors[0]


def ask_stream(question: str) -> Iterator[tuple[str, str]]:
    """Stream the agent's reply as ("text", chunk) and ("tool", name) events.

    The SQL queries run during the reply are available in QUERY_LOG afterwards, and any charts the
    model asked for are in CHART_LOG.
    """
    QUERY_LOG.clear()
    CHART_LOG.clear()

    # A weak model can mistake MAX(id) or a scheduled vehicle trip ID for the
    # most common passenger OD journey. Bypass the LLM entirely for recognized
    # geographic ranking / shuttle queries so the answer is always calculated.
    request = classify_geographic_request(question)
    if request is not None:
        yield ("tool", "recommend_shuttle_routes" if request.mode == "shuttles"
               else "analyze_cluster_trips")
        try:
            if request.mode == "shuttles":
                report = calculate_shuttle_plan(
                    radius_m=request.radius_m, top_n=request.top_n,
                    shuttle_capacity=request.capacity,
                    date_from=request.date_from, date_to=request.date_to,
                )
                title = "Potential shuttle corridors · live Ride records"
            else:
                report = calculate_cluster_routes(
                    radius_m=request.radius_m, top_n=request.top_n,
                    include_local=request.include_local,
                    date_from=request.date_from, date_to=request.date_to,
                )
                title = "Most popular origin → destination passenger journeys"
            _log_geo_report(report, title, display_rows=request.display_n)
            yield ("text", format_cluster_answer(report, shuttle=request.mode == "shuttles",
                                                  display_n=request.display_n))
        except (ValueError, psycopg.Error, DatabaseConfigurationError, OSError, KeyError) as err:
            yield ("text", f"Geographic journey analysis failed: {err}. "
                           "No journey ranking has been calculated.")
        return

    has_text = False
    for event in _stream_turn(question):
        has_text = has_text or (event[0] == "text" and bool(event[1].strip()))
        yield event
    if not has_text and QUERY_LOG:
        # The model ran SQL but ended its turn without text, so ask it to summarise the results.
        for event in _stream_turn(FOLLOW_UP):
            has_text = has_text or (event[0] == "text" and bool(event[1].strip()))
            yield event
    if not has_text:
        yield ("text", "The model returned no answer. Try asking the question again.")


def ask(question: str) -> tuple[str, list[dict], list[dict]]:
    """Ask the agent a question. Returns its answer, the SQL queries it ran, and any charts it built."""
    answer = "".join(value for kind, value in ask_stream(question) if kind == "text")
    return answer.strip(), list(QUERY_LOG), list(CHART_LOG)
