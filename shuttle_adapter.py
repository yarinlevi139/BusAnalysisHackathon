"""Adapter between the real data backend and the schema-agnostic shuttle optimizer.

This is the seam described in optimizer.py: it reads the live PostgreSQL "Ride"/"Stops" schema
(via geo_insights.py, which already does the coordinate validation and grid clustering) and turns
it into the typed DemandPoint / CandidateHub / RouteNode objects the optimizer consumes. Nothing in
optimizer.py knows about SQL - only this module does.

What is and isn't real now:
- Demand: REAL. Where soldiers board, weighted by how many Ride records start there, from
  geo_insights.analyze_cluster_trips (origin clusters of valid boarding coordinates).
- Candidate hubs: REAL. Existing named "Stops" near the demand - the places a hub could be hired.
- Travel matrix: still straight-line (haversine). GTFS/road travel times are not wired in yet;
  load_travel_matrix returns None and the optimizer falls back to great-circle distance.

Search for `TODO(GTFS)` for the one remaining spot that wants real travel times.
"""
from __future__ import annotations

from optimizer import CandidateHub, DemandPoint, RouteNode

# True only while the load_* functions return synthetic data. They now read the real schema, so the
# agent tool no longer needs to warn that the demand/hub numbers are fabricated.
PLACEHOLDER = False

# Degrees of latitude per kilometre (~111 km per degree). Longitude degrees are shorter, but at
# Israel latitudes the difference is modest and we only use this to pre-filter candidate stops.
_KM_PER_DEG_LAT = 111.0


def load_demand(radius_m: int = 500, top_n: int = 30,
                date_from: str = "", date_to: str = "", **_filters) -> list[DemandPoint]:
    """Where soldiers need pickup, weighted by how many Ride records board there.

    Origins are the boarding clusters of the top OD journeys (valid boarding+destination
    coordinates only). Each origin cluster becomes one demand point whose weight is the total
    rides departing it across those journeys.

    `radius_m` controls how finely boardings are grouped; `top_n` how many OD journeys feed the
    demand. `date_from`/`date_to` (YYYY-MM-DD) optionally restrict the period.
    """
    from geo_insights import analyze_cluster_trips

    report = analyze_cluster_trips(radius_m=radius_m, top_n=top_n, include_local=True,
                                   date_from=date_from, date_to=date_to)
    aggregated: dict[str, dict] = {}
    for route in report.get("routes", []):
        cluster_id = route["origin_cluster"]
        entry = aggregated.setdefault(
            cluster_id,
            {"weight": 0.0, "lat": float(route["origin_latitude"]),
             "lon": float(route["origin_longitude"])},
        )
        entry["weight"] += float(route["rides"])
    return [DemandPoint(id=cluster_id, weight=entry["weight"], lat=entry["lat"], lon=entry["lon"])
            for cluster_id, entry in aggregated.items()]


def load_candidate_hubs(demand: list[DemandPoint] | None = None, radius_km: float = 1.5,
                        **_filters) -> list[CandidateHub]:
    """Existing named "Stops" that could serve as shuttle hubs.

    When `demand` is given, only stops within reach of some demand point are kept (a bounding-box
    pre-filter of radius_km plus a margin), which keeps the placement MILP small and relevant. With
    no demand, the whole validated stop catalog is returned.
    """
    from geo_insights import stop_catalog

    stops = stop_catalog()  # (stopId, name, city, lat, lon)
    if demand is not None:
        if not demand:
            return []
        margin_deg = max(radius_km, 0.1) * 1.5 / _KM_PER_DEG_LAT

        def near(lat: float, lon: float) -> bool:
            return any(abs(lat - d.lat) <= margin_deg and abs(lon - d.lon) <= margin_deg * 1.3
                       for d in demand)

        stops = [s for s in stops if near(s[3], s[4])]

    hubs: list[CandidateHub] = []
    for stop_id, name, city, lat, lon in stops:
        label = f"{name}, {city}" if city else str(name)
        hubs.append(CandidateHub(id=f"stop-{stop_id}", name=label, lat=lat, lon=lon))
    return hubs


def load_travel_matrix(nodes: list[RouteNode]) -> list[list[int]] | None:
    """Travel times (metres, integer) between routing nodes, indexed to match `nodes`.

    TODO(GTFS): build this from real road/transit travel times. Returning None makes the optimizer
    fall back to straight-line distance, which is the only remaining placeholder in this pipeline.
    """
    return None
