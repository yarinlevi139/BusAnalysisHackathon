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
pip install strands-agents strands-agents-tools boto3 streamlit pandas
python generate_data.py
export AWS_BEARER_TOKEN_BEDROCK="<your Bedrock API key>"   # same terminal as the next step
streamlit run app.py
```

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
