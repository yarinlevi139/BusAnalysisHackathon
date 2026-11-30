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

- `Which journey was most taken?` — one concise result and the map.
- `Show the top 5 journeys` — up to five readable rows.
- `Which stops have the most boardings?` — aggregate counts with user-friendly stop names.
- `Where should I order a 20-seat shuttle?` — pickup/dropoff locations, peak demand and illustrative frequency.

## Verification

```bash
python -m unittest discover -s tests -v
```

Offline regression tests cover end-user column selection, privacy-field suppression, top-N display behavior and the existing geographic routing. **Live RDS access, AWS Bedrock tool selection and Streamlit browser display were not tested in this environment.**
