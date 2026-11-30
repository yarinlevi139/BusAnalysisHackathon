# Bus Insights: Correct passenger journey ranking from real AWS RDS data

This patch fixes the model's incorrect use of `MAX("Ride"."id")` / vehicle trip IDs to decide which journey was most used. **A passenger journey means a boarding GPS cluster → an alighting GPS cluster, counted with `COUNT(*)` over matching `Ride` records.**

## What changed

- **agent.py:** For recognized questions like *"Which trip was most taken?"*, *"Show top 10 popular journeys"*, *"Cluster stops within 250 meters"* and *"Where should I order a shuttle?"*, the app **routes directly to the verified geographic analysis function before involving the language model**. The model cannot substitute the highest record ID as a ranking. Non-geographic questions still use the Strands AI agent.
- **journey_intents.py (NEW, required):** Classifies these requests, parses explicit top-N, radius, dates and shuttle seats, and formats the answer from computed counts. It is not an AI-generated estimate.
- **geo_insights.py:** Counts actual ride records from `Ride` by geographic bin for **both** the boarding coordinate (`bordingPointLat`, `bordingPointLon`) and destination coordinate (`destinationLat`, `destinationLon`). Validates text coordinates, falls back to `Stops` coordinates for invalid/missing ride data. Real named stops in each geographic cell are grouped for map labels; **IDs are only for naming stops, never ranking journeys**.
- **app.py:** The SQL console's default query now groups GPS coordinates (approximately 250 m), instead of grouping the departure/destination stop IDs. The chat continues to show an OpenStreetMap journey map automatically.
- **charts.py:** Uses Folium + free OpenStreetMap (no map API key); unchanged relative to the existing-RDS version.
- **db.py:** Uses your existing `.env` and read-only PostgreSQL RDS connection. No data is written, imported, or created.

## Install

Copy the project files into your Streamlit project, **including the new `journey_intents.py` file**. Preserve your existing `.env` configuration; don't replace it with `.env.example`.

```bash
python -m pip install -r requirements.txt
streamlit run app.py
```

Make sure your VPN is connected if RDS is private. **Do not run `generate_data.py`** for your real RDS database. The project uses existing `Ride` and `Stops` tables as-is.

## Questions to try

- `Which trip was most taken? Show it on the map.`
- `Show the top 10 boarding-to-destination journeys within 250 meters.`
- `Find 5 most popular trips from 2026-11-01 to 2026-11-30.`
- `Where should I order a 20-seat shuttle? Show peak-hour demand.`

Each geographical answer provides the **origin and destination names (approximate), GPS center coordinates, counted Ride records, and an interactive map**. Click **Show SQL** in the chat to inspect the actual aggregation (the SQL executor uses bound parameters).

## Method and limitations

- **No trip ID, record ID, route ID, or stop ID** is used as the OD key. The key is geographic origin cell + destination cell, determined independently from all four GPS coordinates.
- 250 m (configurable) is a **conservative maximum diagonal for each geographic grid cell**, not DBSCAN. Stops on opposite sides of a grid boundary can end up in separate clusters even if nearby. This avoids giant chain-linked clusters. Actual catalog stops inside each cell are listed together.
- The leading pair is ranked by the number of `Ride` records with valid geographic locations, **not the number of unique people**. Some records may represent unusual activity; check your `Ride` business rules before dispatching vehicles.
- Locations for boarding/alighting come from `Ride` where present; `Stops` is a fallback and provides nearby stop names. Stops shown as names are geographic matches, **not verified actual boarding locations for every ride**.
- No journey distance along roads or existing service load/crowding is known. Map lines are visual connections, not road routes. The shuttle tool provides a demand-only screening, not confirmed vehicle orders.
- The SQL may scan many `Ride` records and can exceed your statement timeout on a very large RDS table; specify a narrower date range, or ask your DBA to create optimized read-only views/indexes for repeated analysis.

## Offline tests

```bash
python tests/test_od_routing.py
python tests/test_geo_sql.py
```

The tests mock PostgreSQL and Bedrock; they check that the key user question **does not invoke the language model**, that a map specification is emitted, that the SQL counts geographic OD groups, and that shuttle routing remains intact. These tests **do not** verify connectivity, counts, or map tiles against your private AWS RDS environment.
