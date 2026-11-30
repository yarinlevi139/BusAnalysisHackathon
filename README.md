# Bus Insights

A fabricated bus fare-tap dataset in SQLite, plus a Strands agent that answers questions about it by writing SQL.

## Data

`python generate_data.py` writes `data/bus.db` (45 days, 8 lines, 60 stops, 6,000 cards). Every card number, rider, and GPS point is invented.

| Table | Contents |
| --- | --- |
| `boardings` | One row per tap: card, line, trip, vehicle, direction, stop, `boarded_at`, GPS lat/lon, payment method, fare, transfer flag |
| `cards` | Card number and rider type (adult, student, senior, occasional) |
| `lines` / `stops` / `line_stops` | Bus lines, stop locations and zones, and each line's stop order |
| `daily_weather` | Daily condition, temperature, and rain (rain raises ridership) |

## Run

```bash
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

- **Chat**: a ChatGPT-style conversation with the input pinned at the bottom. Replies stream in as they are written. The assistant chats normally and only queries the database when a question needs data; when a chart makes the answer clearer it draws one inline. Those answers have a **Show SQL** expander with the SQL it ran and a **Show data** toggle for the rows (capped at 100). **New chat** clears the conversation.
- **SQL console**: run your own read-only SQL against `data/bus.db`.

Example questions: "Which stop has the most boardings on weekday mornings?", "Chart boardings by line", "Show ridership by hour of day", "Map the busiest stops", "What share of fares are free transfers, by rider type?"

## Charts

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
