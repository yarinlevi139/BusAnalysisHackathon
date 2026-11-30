"""Chat with a Strands agent about the fabricated bus ridership database.

Setup:
    pip install strands-agents strands-agents-tools boto3
    export AWS_BEARER_TOKEN_BEDROCK="<your Bedrock API key>"
    python generate_data.py   # once, creates data/bus.db
    streamlit run app.py
"""
import os
import queue
import sqlite3
import threading
from collections.abc import Iterator
from pathlib import Path

import boto3
from strands import Agent, tool
from strands.models import BedrockModel
from strands.models.bedrock import CacheConfig

DB_PATH = Path(__file__).parent / "data" / "bus.db"
# Claude handles Hebrew far better than Nova, which matters for a Hebrew-speaking client.
# This is the Claude 3.5 Haiku US inference profile on Bedrock. CONFIRM this ID exists and that model
# access is enabled for your account/region in the Bedrock console (Model access). For even stronger
# Hebrew at higher cost, swap to a Sonnet profile, e.g. "us.anthropic.claude-3-5-sonnet-20241022-v2:0".
MODEL_ID = "us.anthropic.claude-3-5-haiku-20241022-v1:0"
REGION = "us-east-1"
MAX_ROWS = 100
MAX_CHART_ROWS = 5000  # chart data is rendered, not sent to the model, so it can hold more rows
CHART_TYPES = ("table", "bar", "pie", "line", "heatmap", "map")

SYSTEM_PROMPT = """You are Bus Insights, a friendly assistant for a city bus fare-tap dataset (all data is fabricated).

LANGUAGE: Always answer in Hebrew (עברית) by default - the user is a native Hebrew speaker. Write natural,
fluent, modern Hebrew, not a word-for-word translation. Only reply in another language if the user clearly
writes to you in that language. Keep SQL keywords, table/column names, and numbers as-is; write every chart
title and every explanation in Hebrew.

Talk with the user naturally, like a helpful colleague in a chat.
- For greetings, small talk, thanks, or questions about what you can do, just reply conversationally. Do not call tools.
- Only use tools when answering requires actual data from the database.
- The database schema is given at the end of this prompt - use it directly. Do NOT call get_schema unless a query
  fails with an unknown-table or unknown-column error.
- When you need data: write a SQLite query, run it with run_sql, then answer with the concrete numbers.
- Prefer aggregates (COUNT, SUM, AVG, GROUP BY) over listing raw rows.
- boarded_at is local time stored as text; use strftime / date / time functions for hour and weekday analysis.
- If a query fails, read the error, fix the SQL and retry.
- Keep answers concise and readable. Use short paragraphs, bullet points or small markdown tables. Do not paste SQL
  into the answer unless the user asks for it. Briefly mention any assumptions you made.

When a chart makes the answer clearer than numbers alone, call the visualize tool. The chart renders in the app,
so always describe the key takeaway in words too - never just say "see the chart". Pick the chart_type that fits:
- bar     ranking or comparing categories (busiest lines, fares by rider type). x=category, y=number.
- pie     parts of a whole with a handful of slices (share of payment methods). x=label, y=number.
- line    a value over time or across the hours of a day. x=time/hour, y=number, color=optional series.
- heatmap a matrix of two categories (hour-of-day vs weekday ridership). x and y=categories, color=number.
- map     anything geographic (boardings per stop). The SQL must return latitude and longitude columns; pass
          x=the latitude column, y=the longitude column, color=an optional weight column.
- table   when the raw rows themselves are the point.
Write SQL that returns exactly the columns the chart needs, already aggregated, with clear names so x/y/color
refer to real result columns. Give every chart a short, specific title. One chart per answer is usually enough.

For "where should we hire/place shuttles" or shuttle-routing questions, call optimize_shuttles - it runs an
optimizer that recommends which hubs to hire and how to route the fleet, and draws a map. It currently uses
placeholder demand (real GTFS data is not wired in yet), so always say the result illustrates the approach
rather than being a final recommendation."""


def _connect() -> sqlite3.Connection:
    # Read-only connection: the agent cannot modify the data even if it writes a bad statement.
    return sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)


@tool
def get_schema() -> str:
    """Return every table in the bus database with its columns and types. Call this before writing SQL."""
    conn = _connect()
    try:
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
        lines = []
        for table in tables:
            columns = conn.execute(f"PRAGMA table_info({table})").fetchall()
            column_text = ", ".join(f"{c[1]} {c[2]}" for c in columns)
            lines.append(f"{table}({column_text})")
        return "\n".join(lines)
    finally:
        conn.close()


QUERY_LOG: list[dict] = []


def execute_query(query: str, max_rows: int = MAX_ROWS) -> dict:
    """Run a read-only query and return its columns, rows (capped at max_rows) and any error."""
    conn = _connect()
    try:
        cursor = conn.execute(query)
        columns = [d[0] for d in cursor.description or []]
        if not columns:
            return {"sql": query, "columns": [], "rows": [], "truncated": False, "error": None}
        fetched = cursor.fetchmany(max_rows + 1)
    except sqlite3.Error as err:
        return {"sql": query, "columns": [], "rows": [], "truncated": False, "error": str(err)}
    finally:
        conn.close()
    return {"sql": query, "columns": columns, "rows": fetched[:max_rows],
            "truncated": len(fetched) > max_rows, "error": None}


@tool
def run_sql(query: str) -> str:
    """Run a read-only SQLite query on the bus database and return the result rows.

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


@tool
def visualize(chart_type: str, sql: str, title: str = "",
              x: str = "", y: str = "", color: str = "") -> str:
    """Render a chart in the app from a SQL query. Also describe the takeaway in your written answer.

    Args:
        chart_type: one of table, bar, pie, line, heatmap, map.
        sql: a single SELECT returning exactly the columns the chart needs, already aggregated.
        title: a short, specific chart title.
        x: result column for the x-axis / category / pie label (the latitude column for a map). Omit for a table.
        y: result column for the y-axis / numeric value (the longitude column for a map). Omit for a table.
        color: optional result column for the series / heatmap intensity / map weight.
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
    CHART_LOG.append({
        "chart_type": chart_type, "title": title.strip(),
        "x": x, "y": y, "color": color, "sql": sql,
        "columns": result["columns"], "rows": result["rows"], "truncated": result["truncated"],
    })
    return (f"Chart ready: a {chart_type} titled {title.strip()!r} with {len(result['rows'])} row(s). "
            "Now state the takeaway in words for the user.")


@tool
def optimize_shuttles(num_hubs: int = 3, radius_km: float = 1.5,
                      num_vehicles: int = 2, vehicle_capacity: int = 200) -> str:
    """Recommend WHERE to hire shuttle pickup/dropoff hubs and HOW to route the shuttle fleet, so
    soldiers are not left stuck on badly-served public transport. Runs two Google OR-Tools solvers as
    a pipeline: placement (which hubs to hire to cover the most soldier-demand) then routing (shuttle
    routes from a base, respecting vehicle capacity). A map of the recommendation is drawn in the app.

    IMPORTANT: until the GTFS data is wired in, this runs on PLACEHOLDER demand. Tell the user the
    result illustrates the method, not a real recommendation.

    Args:
        num_hubs: how many shuttle hubs to hire (the budget).
        radius_km: how close a hub must be to a demand point to count as covering it.
        num_vehicles: how many shuttles are available to route.
        vehicle_capacity: how many soldiers one shuttle can carry per run.
    """
    from optimizer import plan_shuttles
    from shuttle_adapter import PLACEHOLDER, load_candidate_hubs, load_demand

    demand = load_demand()
    candidates = load_candidate_hubs()
    hub_by_id = {c.id: c for c in candidates}
    demand_by_id = {d.id: d for d in demand}
    plan = plan_shuttles(demand, candidates, num_hubs=num_hubs, radius_km=radius_km,
                         num_vehicles=num_vehicles, vehicle_capacity=vehicle_capacity)
    placement, routing = plan.placement, plan.routing

    rows = [[hub_by_id[h].name or h, "hub", hub_by_id[h].lat, hub_by_id[h].lon, plan.hub_loads.get(h, 0)]
            for h in placement.chosen_hub_ids]
    rows += [[d, "uncovered demand", demand_by_id[d].lat, demand_by_id[d].lon, demand_by_id[d].weight]
             for d in placement.uncovered_demand_ids]
    if rows:
        CHART_LOG.append({
            "chart_type": "map", "title": "מוקדי הסעה מומלצים וביקוש ללא מענה",
            "x": "latitude", "y": "longitude", "color": "weight", "sql": "",
            "columns": ["label", "role", "latitude", "longitude", "weight"],
            "rows": rows, "truncated": False,
        })

    lines: list[str] = []
    if PLACEHOLDER:
        lines.append("PLACEHOLDER DATA (GTFS not yet integrated): present this as an illustration of "
                     "the method, not a real recommendation.")
    hubs = ", ".join(f"{hub_by_id[h].name or h} (~{plan.hub_loads.get(h, 0)} soldiers)"
                     for h in placement.chosen_hub_ids) or "none"
    lines.append(f"Placement [{placement.status}]: hire {len(placement.chosen_hub_ids)} hub(s): {hubs}.")
    lines.append(f"Coverage: {placement.coverage_ratio * 100:.0f}% of soldier-demand "
                 f"({placement.covered_weight:g} of {placement.total_weight:g}).")
    if placement.uncovered_demand_ids:
        lines.append(f"Still stranded: {', '.join(placement.uncovered_demand_ids)}.")
    lines.append(f"Routing [{routing.status}]: {len(routing.routes)} route(s), "
                 f"{routing.total_distance_km:.1f} km total from base '{plan.depot_id}'.")
    for route in routing.routes:
        lines.append(f"  shuttle {route.vehicle + 1}: base -> {' -> '.join(route.stop_ids)} "
                     f"(load {route.load:g}, {route.distance_km:.1f} km)")
    if routing.dropped_ids:
        lines.append(f"Over capacity, not served: {', '.join(routing.dropped_ids)} "
                     "(add vehicles or capacity).")
    return "\n".join(lines)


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
    """Return the schema text to embed in the system prompt, or '' if the database is not ready yet."""
    try:
        return get_schema()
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
agent = Agent(model=model, tools=[get_schema, run_sql, visualize, optimize_shuttles],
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
    """Return a message describing what is missing, or None if the chatbot can run."""
    if not DB_PATH.exists():
        return f"מסד הנתונים לא נמצא בנתיב {DB_PATH}. הריצו תחילה `python generate_data.py`."
    if not os.environ.get("AWS_BEARER_TOKEN_BEDROCK") and boto3.Session().get_credentials() is None:
        return ("לא נמצאו הרשאות ל-Bedrock. הריצו `export AWS_BEARER_TOKEN_BEDROCK=\"<המפתח שלכם>\"` "
                "באותו חלון טרמינל, ואז הפעילו מחדש את האפליקציה.")
    return None


FOLLOW_UP = "על סמך תוצאות השאילתות שלמעלה, נסחו את התשובה הסופית בעברית ברורה עם המספרים הקונקרטיים."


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
        yield ("text", "המודל לא החזיר תשובה. נסו לשאול את השאלה שוב.")


def ask(question: str) -> tuple[str, list[dict], list[dict]]:
    """Ask the agent a question. Returns its answer, the SQL queries it ran, and any charts it built."""
    answer = "".join(value for kind, value in ask_stream(question) if kind == "text")
    return answer.strip(), list(QUERY_LOG), list(CHART_LOG)
