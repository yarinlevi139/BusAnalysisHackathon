# Bus Insights — focused, user-friendly tables

This version uses the existing **AWS RDS PostgreSQL** `"Ride"` and `"Stops"` tables. It **does not** import or modify your data. It builds on the fixed geographic origin→destination ranking, Strands Agents, Nova Lite and OpenStreetMap project.

## What changed

- **New `table_presenter.py`**: Limits each end-user table to **5 relevant columns and 5 rows by default** (hard cap: 5 columns, 10 rows), changes technical field names to understandable headings, and excludes known personal identifiers.
- **Agent `show_user_table` tool**: The LLM chooses the SQL aggregate, the fields that answer the user's question, friendly column headings, and the number of useful results. The application validates its choices and limits the display. If the model chooses a missing column, safe, user-friendly fallbacks are chosen.
- **Updated agent prompt**: Explicitly asks the LLM to act as a nontechnical end user and show the smallest useful answer with a brief explanation; not to dump raw database rows, trip IDs or coordinates for ordinary questions.
- **Existing `visualize(table)`**: Now uses the same curated presentation logic, even if the model uses the old table visualization tool.
- **Geographic OD questions**: A request for *the most popular journey* shows **one named origin, named destination and passenger count**. Asking for top 5 shows up to five named journeys; maps remain available. Complex shuttle data is shown in a few meaningful fields rather than technical IDs.
- **Streamlit UI**: Raw SQL and database schema are hidden in the normal chat. A **Developer mode (SQL details)** toggle exposes technical inspection features, including the SQL console. The chat does not display raw query tables by default.

### Example (illustrative only)

When asked **"What are the busiest boarding-to-destination journeys?"**, the user sees a clear result like:

| Boarding area | Destination | Passenger rides |
|---|---|---:|
| Tel Aviv Central | Ramat Gan | 1,250 |
| Rothschild | Petah Tikva | 850 |

No `Ride.id`, `tripId`, database column codes or raw latitude/longitude clutter the answer. These numbers are **examples, not results from your private database**.

The regular developer SQL console intentionally remains available only when developer mode is selected. **Developer mode is a presentation toggle, not access control.** For a shared or public deployment, enforce PostgreSQL privileges and application authentication, and restrict raw SQL tools as appropriate.

## Install

1. Back up the current project and extract the ZIP into the project folder. Include **`table_presenter.py`** and **`journey_intents.py`**.
2. Keep your existing `.env` with PostgreSQL credentials — **do not overwrite it**.
3. Keep the required VPN connected if your RDS is private.
4. Run:

```bash
python -m pip install -r requirements.txt
streamlit run app.py
```

### Suggested queries
pip install strands-agents strands-agents-tools boto3 streamlit pandas ortools
python generate_data.py
export AWS_BEARER_TOKEN_BEDROCK="<your Bedrock API key>"   # same terminal as the next step
streamlit run app.py
```

## Language (Hebrew)

The client is a native Hebrew speaker, so the app is **Hebrew with a right-to-left layout** and the agent answers in Hebrew by default (SQL, code, and data tables stay left-to-right). Two things make this work:

- **Model** — `MODEL_ID` in [agent.py](agent.py) is a **Claude** model on Bedrock (`us.anthropic.claude-3-5-haiku-20241022-v1:0`), which is far more fluent in Hebrew than Nova. **Confirm the model ID and enable model access** for your account/region in the Bedrock console (*Model access*). For even stronger Hebrew at higher cost, switch to a Sonnet profile. If you revert to Nova, expect weaker Hebrew.
- **Prompt** — the `LANGUAGE:` line at the top of `SYSTEM_PROMPT` in [agent.py](agent.py) tells the agent to answer in Hebrew. Edit that line to change the default language.

The app opens at http://localhost:8501. Use the sidebar to switch between two views:

- `Which journey was most taken?` — one concise result and the map.
- `Show the top 5 journeys` — up to five readable rows.
- `Which stops have the most boardings?` — aggregate counts with user-friendly stop names.
- `Where should I order a 20-seat shuttle?` — pickup/dropoff locations, peak demand and illustrative frequency.

## Verification

```bash
python -m unittest discover -s tests -v
```

Offline regression tests cover end-user column selection, privacy-field suppression, top-N display behavior and the existing geographic routing. **Live RDS access, AWS Bedrock tool selection and Streamlit browser display were not tested in this environment.**
The agent has a `visualize` tool: it passes a chart type, a SQL query, and which result columns map to x / y / color, and the app renders it. Chart data is read straight from SQLite (up to 5,000 rows) instead of being piped through the model.

- `bar`, `pie`, `line`, `heatmap`, `table` render with **Altair**; `map` renders with **pydeck**.
- Both libraries ship with Streamlit, so there is no extra dependency to install.
- [charts.py](charts.py) holds the rendering logic and uses a validated, colourblind-safe palette.

The SQL connection is read-only. You can also open `data/bus.db` in any SQLite client. `agent.py` can still be imported on its own; it exposes `ask()` (returning the answer, the SQL queries and the charts), `ask_stream()` and `check_setup()`.

## Shuttle optimization (Google OR-Tools)

The agent's longer-term goal is to recommend **where to hire shuttles to pick up and drop off soldiers so they are not left stuck on badly-served public transport**. The `optimize_shuttles` tool runs two OR-Tools solvers as a pipeline and draws the result on a map:

1. **Placement** — a Maximal Covering Location MIP (CP-SAT): pick the best *K* hubs to hire so the most soldier-demand is within reach.
2. **Routing** — a capacitated Vehicle Routing Problem (OR-Tools routing): route the shuttle fleet from a base over the chosen hubs, respecting vehicle capacity.

- [optimizer.py](optimizer.py) — the solvers. **Schema-agnostic**: pure typed inputs/outputs, so it does not change when the real data lands.
- [shuttle_adapter.py](shuttle_adapter.py) — the seam between the data backend and the solvers. **Currently a scaffold returning placeholder demand** (search `TODO(GTFS)`). When the GTFS / Zuzu-backend schema is added, replace the `load_*` function bodies with real queries; nothing in `optimizer.py` changes.

Until then, `optimize_shuttles` runs on placeholder data and says so — it demonstrates the method, not a real recommendation.
