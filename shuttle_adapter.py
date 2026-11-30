"""Adapter between the data backend and the shuttle optimizer.

=============================================================================================
SCAFFOLD / PLACEHOLDER. Everything below returns hard-coded synthetic data so the optimizer
pipeline and the agent tool can run end-to-end today. It is NOT derived from the real data.

When the GTFS / Zuzu-backend schema is added (by the coworker), replace the bodies of the
load_* functions with real queries. Nothing in optimizer.py has to change - it only ever sees
the typed DemandPoint / CandidateHub / RouteNode objects these functions return.

Search for `TODO(GTFS)` for every spot that needs real data.
=============================================================================================
"""
from __future__ import annotations

from optimizer import CandidateHub, DemandPoint, RouteNode

# Flip to False once the load_* functions below read real data. The agent tool reads this to warn
# the user that any numbers it reports are illustrative, not real.
PLACEHOLDER = True

# Synthetic cluster roughly around the fabricated city centre (see generate_data.py CENTER_*).
_CENTER_LAT, _CENTER_LON = 32.0853, 34.7818


def load_demand(**filters) -> list[DemandPoint]:
    """Where (and, later, when) soldiers need pickup/dropoff, weighted by how many.

    TODO(GTFS): derive this from real trips - e.g. soldier origin/destination demand per stop and
    time window, ideally filtered to OD pairs the public network serves badly (long wait, many
    transfers, no service at the needed time). `filters` is where day/hour/zone selectors will go.
    """
    raw = [
        ("base-gate", 120, 0.012, -0.004),
        ("train-north", 90, -0.018, 0.021),
        ("mall-junction", 60, 0.025, 0.015),
        ("south-depot", 45, -0.022, -0.028),
        ("university", 75, 0.031, -0.019),
        ("old-port", 30, -0.006, 0.034),
        ("hills-end", 25, 0.038, 0.030),
    ]
    return [DemandPoint(id=i, weight=w, lat=_CENTER_LAT + dlat, lon=_CENTER_LON + dlon)
            for i, w, dlat, dlon in raw]


def load_candidate_hubs(**filters) -> list[CandidateHub]:
    """Places a shuttle hub could be hired.

    TODO(GTFS): use real candidate locations - existing transit stops, known pickup points, or a
    grid of feasible spots. Here we reuse a spread of synthetic points near the demand.
    """
    raw = [
        ("hub-A", "Central interchange", 0.010, 0.000),
        ("hub-B", "North rail", -0.015, 0.018),
        ("hub-C", "East mall", 0.024, 0.012),
        ("hub-D", "South yard", -0.020, -0.025),
        ("hub-E", "Campus", 0.030, -0.016),
        ("hub-F", "Port", -0.004, 0.030),
    ]
    return [CandidateHub(id=i, name=name, lat=_CENTER_LAT + dlat, lon=_CENTER_LON + dlon)
            for i, name, dlat, dlon in raw]


def load_travel_matrix(nodes: list[RouteNode]) -> list[list[int]] | None:
    """Travel times (metres, integer) between routing nodes, indexed to match `nodes`.

    TODO(GTFS): build this from real road/transit travel times. Returning None makes the optimizer
    fall back to straight-line distance, which is fine for the scaffold.
    """
    return None
