"""Live, read-only route clustering and shuttle-demand screening over real PostgreSQL tables.

Uses public."Ride", public."Stops"; no imported or fabricated boardings table.
A passenger journey is one Ride record with valid boarding+destination coordinates.
Clusters are bounded geographic grid cells, not GTFS vehicle trip IDs.
They are at most the requested radius across (conservative bound, Israel latitudes).
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
import math

from db import connect_readonly

EARTH_RADIUS = 6_371_000.0
# Accept strings containing an ordinary decimal number only. Never cast arbitrary varchar to float.
DECIMAL_PATTERN = r'^[-+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)$'


def _safe_float(col: str, axis: str) -> str:
    lower, upper = (28.5, 34.0) if axis == 'lat' else (33.5, 36.5)
    return (f"CASE WHEN btrim({col}) ~ '{DECIMAL_PATTERN}' "
            f"THEN CASE WHEN btrim({col})::double precision BETWEEN {lower} AND {upper} "
            f"THEN btrim({col})::double precision END END")


def _validate(radius_m, top_n, date_from, date_to) -> tuple[int, int, list]:
    radius_m, top_n = int(radius_m), int(top_n)
    if not 50 <= radius_m <= 3000:
        raise ValueError("radius_m must be 50..3000 meters")
    if not 1 <= top_n <= 30:
        raise ValueError("top_n must be 1..30")
    params = []
    if date_from:
        params.append(date.fromisoformat(date_from))
    if date_to:
        params.append(date.fromisoformat(date_to))
    if date_from and date_to and date_to < date_from:
        raise ValueError("date_to must be after or equal to date_from")
    return radius_m, top_n, params


def _date_filter(date_from: str, date_to: str) -> str:
    bits = ['r."date" IS NOT NULL']
    if date_from:
        bits.append('r."date" >= %s::date')
    if date_to:
        bits.append('r."date" < (%s::date + INTERVAL \'1 day\')')
    return ' AND '.join(bits)


def _grid_size(radius_m: int) -> tuple[float, float]:
    # A cell's diagonal is < radius_m anywhere in Israel: even at 28.5°N,
    # cos(latitude) < 0.88. No transitive DBSCAN chaining into giant clusters.
    return radius_m / 1.5 / 111_320.0, radius_m / 1.5 / (111_320.0 * 0.88)


def _source_sql(date_from: str, date_to: str) -> str:
    # Ride coordinates are the source of truth. Stop catalog coordinates are
    # fallback ONLY if the ride's coordinate is absent or invalid.
    def coord(ride_column: str, stop_column: str, axis: str) -> str:
        return ("COALESCE(" + _safe_float(ride_column, axis) + ", " +
                _safe_float(stop_column, axis) + ")")

    origin_lat = coord('r."bordingPointLat"', 'so."stopLat"', 'lat')
    origin_lon = coord('r."bordingPointLon"', 'so."stopLon"', 'lon')
    dest_lat = coord('r."destinationLat"', 'sd."stopLat"', 'lat')
    dest_lon = coord('r."destinationLon"', 'sd."stopLon"', 'lon')
    return f"""WITH raw_rides AS (
      SELECT r."date" AS ridden_at,
             {origin_lat} AS origin_latitude,
             {origin_lon} AS origin_longitude,
             {dest_lat} AS destination_latitude,
             {dest_lon} AS destination_longitude
      FROM "Ride" AS r
      LEFT JOIN "Stops" AS so ON so."stopId" = r."departureStopId"
      LEFT JOIN "Stops" AS sd ON sd."stopId" = r."destinationStopId"
      WHERE {_date_filter(date_from, date_to)}
    ), valid_rides AS (
      SELECT * FROM raw_rides
      WHERE origin_latitude BETWEEN 28.5 AND 34.0
        AND destination_latitude BETWEEN 28.5 AND 34.0
        AND origin_longitude BETWEEN 33.5 AND 36.5
        AND destination_longitude BETWEEN 33.5 AND 36.5
    ), cells AS (
      SELECT ridden_at, origin_latitude, origin_longitude,
             destination_latitude, destination_longitude,
             floor((origin_latitude - 28.0) / %s)::bigint AS ox,
             floor((origin_longitude - 33.0) / %s)::bigint AS oy,
             floor((destination_latitude - 28.0) / %s)::bigint AS dx,
             floor((destination_longitude - 33.0) / %s)::bigint AS dy
      FROM valid_rides
    ), hourly AS (
      SELECT ox, oy, dx, dy, EXTRACT(HOUR FROM ridden_at)::int AS hr,
             COUNT(*)::bigint AS cnt,
             COUNT(*) FILTER (
               WHERE EXTRACT(ISODOW FROM ridden_at) IN (1,2,3,4,7)
             )::bigint AS workday_cnt,
             AVG(origin_latitude) AS o_lat, AVG(origin_longitude) AS o_lon,
             AVG(destination_latitude) AS d_lat, AVG(destination_longitude) AS d_lon,
             MIN(ridden_at)::date AS first_date, MAX(ridden_at)::date AS last_date
      FROM cells
      GROUP BY ox, oy, dx, dy, EXTRACT(HOUR FROM ridden_at)::int
    ), pairs AS (
      SELECT ox, oy, dx, dy, SUM(cnt)::bigint AS rides,
             MAX(workday_cnt)::bigint AS peak_workday_rides,
             jsonb_object_agg(hr::text, workday_cnt) AS workday_hours,
             SUM(cnt * o_lat)/NULLIF(SUM(cnt),0) AS origin_latitude,
             SUM(cnt * o_lon)/NULLIF(SUM(cnt),0) AS origin_longitude,
             SUM(cnt * d_lat)/NULLIF(SUM(cnt),0) AS destination_latitude,
             SUM(cnt * d_lon)/NULLIF(SUM(cnt),0) AS destination_longitude,
             MIN(first_date) AS first_date, MAX(last_date) AS last_date
      FROM hourly GROUP BY ox, oy, dx, dy
    ), overall AS (
      SELECT COALESCE(SUM(rides),0)::bigint AS total_rides,
             COALESCE(SUM(rides) FILTER (WHERE ox != dx OR oy != dy),0)::bigint AS intercluster_rides,
             MIN(first_date) AS first_date, MAX(last_date) AS last_date
      FROM pairs
    ), top_pairs AS (
      SELECT * FROM pairs
      WHERE (%s::boolean OR ox != dx OR oy != dy)
      ORDER BY {{ranking}}, rides DESC, ox, oy, dx, dy
      LIMIT %s
    )
    SELECT t.ox,t.oy,t.dx,t.dy,t.rides,t.peak_workday_rides,t.workday_hours,
           t.origin_latitude,t.origin_longitude,t.destination_latitude,t.destination_longitude,
           a.total_rides,a.intercluster_rides,a.first_date,a.last_date
    FROM top_pairs t CROSS JOIN overall a"""


def _distance(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    a, b = math.radians(lat1), math.radians(lat2)
    dlat, dlon = b-a, math.radians(lon2-lon1)
    h = math.sin(dlat/2)**2 + math.cos(a)*math.cos(b)*math.sin(dlon/2)**2
    return 2 * EARTH_RADIUS * math.asin(min(1, math.sqrt(h)))


def _named_stops() -> list[tuple]:
    # In Israel Stops is a national reference table, not the fabricated 'stops'.
    # Do not load any passenger attributes or identities.
    sql = 'SELECT "stopId", "stopName", city, "stopLat", "stopLon" FROM "Stops"'
    with connect_readonly() as conn:
        rows = conn.execute(sql).fetchall()
    result = []
    for sid, name, city, lat, lon in rows:
        try:
            latitude, longitude = float(lat), float(lon)
            if 28.5 <= latitude <= 34.0 and 33.5 <= longitude <= 36.5:
                result.append((int(sid), str(name or 'Unknown stop'), str(city or ''), latitude, longitude))
        except (ValueError, TypeError, OverflowError):
            continue
    return result


def stop_catalog() -> list[tuple]:
    """Public: the national "Stops" reference catalog as (stopId, name, city, lat, lon).

    Only stops with valid Israel-range coordinates are returned. This is the seam the shuttle
    adapter uses to turn real transit stops into candidate shuttle hubs.
    """
    return _named_stops()


def _named_nearby(stops: list[tuple], lat: float, lon: float, radius_m: int):
    # Grid-binned ride coordinates might differ slightly from GTFS station coords;
    # nearest station is a SUGGESTION, not necessarily the boarding ID of all rides.
    best, best_d = None, float('inf')
    max_delta = max(radius_m, 350) / 105000.0
    for station in stops:
        sid, name, city, slat, slon = station
        if abs(slat-lat) > max_delta or abs(slon-lon) > max_delta*1.3:
            continue
        dist = _distance(lat, lon, slat, slon)
        if dist < best_d:
            best, best_d = station, dist
    if best is not None and best_d <= max(radius_m, 350):
        return best[0], f"{best[1]}{', '+best[2] if best[2] else ''}", round(best_d)
    return None, f"Location near {lat:.5f}, {lon:.5f}", None


def _workdays_between(start: date | None, end: date | None) -> int:
    if start is None or end is None:
        return 0
    days = (end-start).days
    if days < 0 or days > 3650:
        raise ValueError("Selected data period is longer than 10 years; please specify date_from/date_to")
    return sum((start+timedelta(days=n)).isoweekday() in (1,2,3,4,7) for n in range(days+1))


def _calculate(radius_m: int, top_n: int, include_local: bool,
               date_from: str, date_to: str, shuttle_capacity: int | None):
    radius_m, top_n, dates = _validate(radius_m, top_n, date_from, date_to)
    lat_step, lon_step = _grid_size(radius_m)
    sql = _source_sql(date_from, date_to).replace(
        '{ranking}', 'peak_workday_rides DESC' if shuttle_capacity is not None else 'rides DESC')
    params = [*dates, lat_step, lon_step, lat_step, lon_step, include_local, top_n]
    with connect_readonly() as conn:
        records = conn.execute(sql, params).fetchall()
    if not records:
        raise ValueError("No rides with valid boarding AND destination coordinates were found. "
                         "Check Ride coordinate fields and/or choose a wider date range.")
    places = _named_stops()
    # Group the ACTUAL Stops catalog by the SAME geographic bins used to group
    # the rides. We do not use stop IDs to define a journey. Stop IDs only label
    # named stations inside each geographic cluster (the plotted OD numbers come
    # entirely from Ride's boarding/alighting GPS coordinates).
    stop_cells: dict[tuple[int, int], list[tuple]] = {}
    for station in places:
        sid, name, city, latitude, longitude = station
        cell = (math.floor((latitude - 28.0) / lat_step),
                math.floor((longitude - 33.0) / lon_step))
        stop_cells.setdefault(cell, []).append(station)

    total = int(records[0][11])
    inter = int(records[0][12])
    first_date, last_date = records[0][13], records[0][14]
    workdays = _workdays_between(first_date, last_date)
    clusters = {}
    routes = []
    for index, (ox,oy,dx,dy,count,peak,weekday_hours,olat,olon,dlat,dlon,*_) in enumerate(records, 1):
        okey = (int(ox),int(oy)); dkey = (int(dx),int(dy))
        for key,lat,lon,field in [(okey,olat,olon,'boardings'),(dkey,dlat,dlon,'alightings')]:
            if key not in clusters:
                actual_stops = sorted(stop_cells.get(key, []), key=lambda station: station[0])
                if actual_stops:
                    nearest = min(actual_stops, key=lambda station:
                                  _distance(float(lat), float(lon), station[3], station[4]))
                    sid = nearest[0]
                    name = f"{nearest[1]}{', ' + nearest[2] if nearest[2] else ''}"
                    ids = [station[0] for station in actual_stops]
                    names = [f"{station[1]}{', ' + station[2] if station[2] else ''}"
                             for station in actual_stops]
                else:
                    sid, name, _ = _named_nearby(places, float(lat), float(lon), radius_m)
                    ids = [sid] if sid is not None else []
                    names = [name]
                clusters[key] = {'id': f'C{len(clusters)+1}', 'name': name,
                                 'stop_names': names[:30],
                                 'latitude': float(lat), 'longitude': float(lon),
                                 'stop_count': len(actual_stops),
                                 'stop_ids': ids[:100],
                                 'boardings': 0, 'alightings':0}
            clusters[key][field] += int(count)  # counts ONLY among returned top journeys
        origin = clusters[okey]; dest = clusters[dkey]
        ohour = {int(h):int(n) for h,n in (weekday_hours or {}).items()}
        peak_hour, peak_n = (sorted(ohour.items(), key=lambda p:(-p[1],p[0]))[0]
                             if ohour else (None, 0))
        average_peak = round(peak_n/workdays, 2) if workdays else 0
        dep = math.ceil(average_peak/shuttle_capacity) if (shuttle_capacity is not None
              and average_peak >= shuttle_capacity/2) else 0
        routes.append({
            'rank':index,
            'origin_cluster':origin['id'], 'destination_cluster':dest['id'],
            'origin_name':origin['name'], 'destination_name':dest['name'],
            'origin_latitude':float(olat),'origin_longitude':float(olon),
            'destination_latitude':float(dlat),'destination_longitude':float(dlon),
            'rides':int(count),'share_of_all_rides_percent':round(100*int(count)/max(total,1),2),
            'busiest_hour':peak_hour,'weekday_rides_in_peak_hour':peak_n,
            'average_weekday_peak_riders_per_hour':average_peak,
            'pickup_stop_id': origin['stop_ids'][0] if origin['stop_ids'] else None,
            'pickup_stop_name':origin['name'],
            'dropoff_stop_id':dest['stop_ids'][0] if dest['stop_ids'] else None,
            'dropoff_stop_name':dest['name'],
            'average_duration_minutes':None,'transfer_percent':None,'average_fare':None,
            'shuttle_capacity':shuttle_capacity,
            'suggested_departures_per_peak_hour':dep,
            'suggested_headway_minutes':round(60/dep) if dep else None,
            'peak_window':f'{peak_hour:02d}:00-{(peak_hour+1)%24:02d}:00' if peak_hour is not None else 'Unknown',
            'screening_status':'Review corridor' if dep else 'Insufficient demand for sample threshold',
        })
    summary = {'total_rides':total, 'intercluster_rides':inter,
               'within_cluster_rides':total-inter,
               'number_of_clusters':len(clusters),'number_of_stops':len(places),
               'catalog_stop_clusters':len(stop_cells),
               'average_duration_minutes':None,'transfer_percent':None,'average_fare':None,
               'number_of_israeli_workdays':workdays,
               'top_boarding_cluster':None,'top_alighting_cluster':None,
               'first_date':str(first_date),'last_date':str(last_date)}
    base = {'radius_m':radius_m, 'date_from':date_from,'date_to':date_to,
            'clusters':list(clusters.values()),'routes':routes, 'summary':summary,
            'source_sql':sql, 'source_params':params,'workdays':workdays,
            'notes':('These are Ride records with valid boarding AND destination coordinates, not '
                     'unique passengers. Coordinates come from Ride (Stops used only if missing). '
                     'Geographic cells conservatively fit within radius_m, but adjacent cells can '
                     'split nearby stops. Named Stops inside each cell are grouped for labels; '
                     'map boarding/alighting counts are for the TOP returned journeys only. '
                     'Nearby named stops are not verified actual boarding positions. '
                     'Shuttle frequency is illustrative: no existing service capacity, crowding or road suitability data.')}
    if shuttle_capacity is not None:
        base.update(type='shuttle_plan', capacity=shuttle_capacity)
        if not workdays:
            raise ValueError('No Sunday–Thursday workdays found in the selected period')
    else:
        base.update(type='cluster_routes', include_local=include_local)
    return base


def analyze_cluster_trips(radius_m: int = 250, top_n: int = 10,
                          include_local: bool = False,
                          date_from: str = '', date_to: str = '') -> dict:
    return _calculate(radius_m, top_n, include_local, date_from, date_to, None)


def recommend_shuttle_routes(radius_m: int = 250, top_n: int = 8,
                             shuttle_capacity: int = 20,
                             date_from: str = '', date_to: str = '') -> dict:
    shuttle_capacity = int(shuttle_capacity)
    if not 5 <= shuttle_capacity <= 100:
        raise ValueError('shuttle_capacity must be 5..100')
    return _calculate(radius_m, top_n, False, date_from, date_to, shuttle_capacity)
