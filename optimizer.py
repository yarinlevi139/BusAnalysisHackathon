"""Shuttle-planning optimizers built on Google OR-Tools.

This module is deliberately **schema-agnostic**: it knows nothing about SQLite, GTFS or the Zuzu
backend. It takes plain typed inputs (demand points, candidate hubs) and returns typed results, so
it does not have to change when the real data schema is wired in - only `shuttle_adapter.py` does.

Two stages, meant to run as a pipeline (`plan_shuttles`):

1. Placement - Maximal Covering Location Problem (MCLP), solved as a MIP with CP-SAT.
   "Given candidate hub locations and where soldiers actually need pickup/dropoff, which K hubs
   should we hire so the most soldier-demand is within reach of a shuttle?" Answers *where*.

2. Routing - Capacitated Vehicle Routing Problem (CVRP), solved with the OR-Tools routing solver.
   "Given the chosen hubs and how many soldiers each must move, what routes should the shuttle
   fleet drive from its base, respecting vehicle capacity?" Answers *how to run them*.

Distances here are straight-line (haversine). When GTFS lands, pass a real travel-time matrix into
`solve_routing(distance_matrix=...)` and a real coverage map into `solve_placement` to replace the
radius heuristic - the solver code stays the same.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from ortools.constraint_solver import pywrapcp, routing_enums_pb2
from ortools.sat.python import cp_model

_WEIGHT_SCALE = 1000  # CP-SAT objectives must be integer; scale fractional demand weights up


# --------------------------------------------------------------------------- inputs

@dataclass(frozen=True)
class DemandPoint:
    """A place (and implicitly a time slice) where soldiers need to be picked up or dropped off."""
    id: str
    weight: float  # soldiers / trips needing coverage - the thing we want to cover the most of
    lat: float
    lon: float


@dataclass(frozen=True)
class CandidateHub:
    """A location a shuttle hub could be hired at."""
    id: str
    lat: float
    lon: float
    name: str = ""


@dataclass(frozen=True)
class RouteNode:
    """A node in the routing graph (the depot, or a hub a shuttle must visit)."""
    id: str
    lat: float
    lon: float
    demand: int = 0


# --------------------------------------------------------------------------- results

@dataclass(frozen=True)
class PlacementResult:
    chosen_hub_ids: list[str]
    covered_weight: float
    total_weight: float
    coverage_ratio: float
    uncovered_demand_ids: list[str]
    assignments: dict[str, str]  # demand_id -> the chosen hub it is assigned to
    status: str


@dataclass(frozen=True)
class VehicleRoute:
    vehicle: int
    stop_ids: list[str]  # in visit order, excluding the depot
    load: float
    distance_km: float


@dataclass(frozen=True)
class RoutingResult:
    routes: list[VehicleRoute]
    total_distance_km: float
    dropped_ids: list[str]  # hubs no vehicle could serve within capacity
    status: str


@dataclass(frozen=True)
class PlanResult:
    placement: PlacementResult
    routing: RoutingResult
    depot_id: str
    hub_loads: dict[str, int] = field(default_factory=dict)


# --------------------------------------------------------------------------- geometry

def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in kilometres."""
    radius = 6371.0088
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * radius * math.asin(math.sqrt(a))


def build_coverage(demand: list[DemandPoint], candidates: list[CandidateHub],
                   radius_km: float) -> dict[str, list[str]]:
    """Map each demand point to the candidate hubs within radius_km of it.

    This straight-line radius is the placeholder for a real reachability test. With GTFS you would
    instead mark a hub as covering a demand point when a soldier can get between them within an
    acceptable travel time, and pass that map in directly.
    """
    coverage: dict[str, list[str]] = {}
    for d in demand:
        within = [c.id for c in candidates
                  if haversine_km(d.lat, d.lon, c.lat, c.lon) <= radius_km]
        coverage[d.id] = within
    return coverage


# --------------------------------------------------------------------------- placement (MCLP)

def solve_placement(demand: list[DemandPoint], candidates: list[CandidateHub], *,
                    num_hubs: int, radius_km: float, time_limit_s: float = 5.0,
                    coverage: dict[str, list[str]] | None = None) -> PlacementResult:
    """Pick at most num_hubs candidate hubs to maximise covered soldier-demand (MCLP via CP-SAT).

    Pass a precomputed `coverage` map (demand_id -> list of candidate_ids that can serve it) to
    override the straight-line radius - that is the seam for GTFS travel-time reachability.
    """
    if not demand or not candidates or num_hubs < 1:
        return PlacementResult([], 0.0, sum(d.weight for d in demand), 0.0,
                               [d.id for d in demand], {}, "EMPTY")

    hub_by_id = {c.id: c for c in candidates}
    if coverage is None:
        coverage = build_coverage(demand, candidates, radius_km)

    model = cp_model.CpModel()
    open_hub = {c.id: model.NewBoolVar(f"open_{c.id}") for c in candidates}
    is_covered = {d.id: model.NewBoolVar(f"cov_{d.id}") for d in demand}

    model.Add(sum(open_hub.values()) <= num_hubs)
    for d in demand:
        covering = [open_hub[cid] for cid in coverage.get(d.id, []) if cid in open_hub]
        if covering:
            model.Add(is_covered[d.id] <= sum(covering))
        else:
            model.Add(is_covered[d.id] == 0)

    model.Maximize(sum(int(round(d.weight * _WEIGHT_SCALE)) * is_covered[d.id] for d in demand))

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = max(0.1, time_limit_s)
    status = solver.Solve(model)
    status_name = solver.StatusName(status)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return PlacementResult([], 0.0, sum(d.weight for d in demand), 0.0,
                               [d.id for d in demand], {}, status_name)

    chosen = {c.id for c in candidates if solver.Value(open_hub[c.id]) == 1}
    assignments: dict[str, str] = {}
    for d in demand:
        reachable_chosen = [cid for cid in coverage.get(d.id, []) if cid in chosen]
        if reachable_chosen:
            assignments[d.id] = min(
                reachable_chosen,
                key=lambda cid: haversine_km(d.lat, d.lon, hub_by_id[cid].lat, hub_by_id[cid].lon),
            )

    covered_weight = sum(d.weight for d in demand if d.id in assignments)
    total_weight = sum(d.weight for d in demand)
    uncovered = [d.id for d in demand if d.id not in assignments]
    return PlacementResult(
        chosen_hub_ids=sorted(chosen),
        covered_weight=covered_weight,
        total_weight=total_weight,
        coverage_ratio=(covered_weight / total_weight if total_weight else 0.0),
        uncovered_demand_ids=uncovered,
        assignments=assignments,
        status=status_name,
    )


# --------------------------------------------------------------------------- routing (CVRP)

_ROUTING_STATUS = {0: "NOT_SOLVED", 1: "SUCCESS", 2: "FAIL", 3: "FAIL_TIMEOUT", 4: "INVALID"}


def solve_routing(depot: RouteNode, stops: list[RouteNode], *, num_vehicles: int,
                  vehicle_capacity: int, time_limit_s: float = 5.0,
                  distance_matrix: list[list[int]] | None = None) -> RoutingResult:
    """Route num_vehicles shuttles from the depot over the stops, respecting capacity (CVRP).

    Stops that cannot be served within capacity are dropped (reported in `dropped_ids`) rather than
    making the problem infeasible. Pass `distance_matrix` (metres, integer, indexed [depot]+stops) to
    use real GTFS/road travel times instead of straight-line distance.
    """
    if not stops or num_vehicles < 1:
        return RoutingResult([], 0.0, [s.id for s in stops], "EMPTY")

    nodes = [depot] + list(stops)
    n = len(nodes)
    if distance_matrix is None:
        distance_matrix = [[int(round(haversine_km(a.lat, a.lon, b.lat, b.lon) * 1000))
                            for b in nodes] for a in nodes]

    manager = pywrapcp.RoutingIndexManager(n, num_vehicles, 0)
    routing = pywrapcp.RoutingModel(manager)

    def distance_cb(from_index: int, to_index: int) -> int:
        return distance_matrix[manager.IndexToNode(from_index)][manager.IndexToNode(to_index)]

    transit_index = routing.RegisterTransitCallback(distance_cb)
    routing.SetArcCostEvaluatorOfAllVehicles(transit_index)

    demands = [0] + [max(0, int(round(s.demand))) for s in stops]

    def demand_cb(from_index: int) -> int:
        return demands[manager.IndexToNode(from_index)]

    demand_index = routing.RegisterUnaryTransitCallback(demand_cb)
    routing.AddDimensionWithVehicleCapacity(
        demand_index, 0, [int(vehicle_capacity)] * num_vehicles, True, "Capacity")

    # Let the solver drop a stop (at a cost) instead of returning no solution when capacity is tight.
    drop_penalty = sum(max(row) for row in distance_matrix) * n + 1
    for node in range(1, n):
        routing.AddDisjunction([manager.NodeToIndex(node)], drop_penalty)

    params = pywrapcp.DefaultRoutingSearchParameters()
    params.first_solution_strategy = routing_enums_pb2.FirstSolutionStrategy.PATH_CHEAPEST_ARC
    params.local_search_metaheuristic = routing_enums_pb2.LocalSearchMetaheuristic.GUIDED_LOCAL_SEARCH
    params.time_limit.FromSeconds(int(max(1, round(time_limit_s))))

    solution = routing.SolveWithParameters(params)
    status = _ROUTING_STATUS.get(routing.status(), str(routing.status()))
    if solution is None:
        return RoutingResult([], 0.0, [s.id for s in stops], status)

    routes: list[VehicleRoute] = []
    visited: set[int] = set()
    for vehicle in range(num_vehicles):
        index = routing.Start(vehicle)
        sequence: list[str] = []
        route_metres = 0
        load = 0
        while not routing.IsEnd(index):
            node = manager.IndexToNode(index)
            if node != 0:
                sequence.append(nodes[node].id)
                visited.add(node)
                load += demands[node]
            nxt = solution.Value(routing.NextVar(index))
            route_metres += routing.GetArcCostForVehicle(index, nxt, vehicle)
            index = nxt
        if sequence:
            routes.append(VehicleRoute(vehicle=vehicle, stop_ids=sequence,
                                       load=float(load), distance_km=route_metres / 1000.0))

    dropped = [nodes[k].id for k in range(1, n) if k not in visited]
    total_km = sum(r.distance_km for r in routes)
    return RoutingResult(routes=routes, total_distance_km=total_km, dropped_ids=dropped, status=status)


# --------------------------------------------------------------------------- pipeline

def plan_shuttles(demand: list[DemandPoint], candidates: list[CandidateHub], *,
                  num_hubs: int, radius_km: float, num_vehicles: int, vehicle_capacity: int,
                  depot: RouteNode | None = None, time_limit_s: float = 5.0,
                  coverage: dict[str, list[str]] | None = None) -> PlanResult:
    """Run placement, then route the fleet over the chosen hubs weighted by assigned demand.

    If no depot is given, a notional base at the centroid of the chosen hubs is used - replace this
    with the real shuttle base location when it is known.
    """
    placement = solve_placement(demand, candidates, num_hubs=num_hubs, radius_km=radius_km,
                                time_limit_s=time_limit_s, coverage=coverage)

    hub_by_id = {c.id: c for c in candidates}
    hub_loads: dict[str, int] = {h: 0 for h in placement.chosen_hub_ids}
    for d in demand:
        hub = placement.assignments.get(d.id)
        if hub in hub_loads:
            hub_loads[hub] += int(round(d.weight))

    stops = [RouteNode(id=h, lat=hub_by_id[h].lat, lon=hub_by_id[h].lon, demand=hub_loads[h])
             for h in placement.chosen_hub_ids]

    if depot is None and stops:
        depot = RouteNode(id="DEPOT", demand=0,
                          lat=sum(s.lat for s in stops) / len(stops),
                          lon=sum(s.lon for s in stops) / len(stops))
    elif depot is None:
        depot = RouteNode(id="DEPOT", lat=0.0, lon=0.0, demand=0)

    routing = solve_routing(depot, stops, num_vehicles=num_vehicles,
                            vehicle_capacity=vehicle_capacity, time_limit_s=time_limit_s)
    return PlanResult(placement=placement, routing=routing, depot_id=depot.id, hub_loads=hub_loads)
