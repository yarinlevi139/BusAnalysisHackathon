"""Generate SYNTHETIC passenger OD demand using REAL Israeli GTFS bus stops.

One row = one passenger journey; origin+destination WGS84 coordinates identify
an OD pair. There is intentionally NO trip_id, vehicle_id or departure table.

Default: python generate_data.py
  Downloads the latest official Israel Ministry of Transport GTFS once to
  data/israel-public-transportation.zip (~170 MB), then uses stops.txt.
Or: python generate_data.py --gtfs path/to/israel-public-transportation.zip
Or: python generate_data.py --gtfs path/to/stops.txt

The stop locations and names come from GTFS; travel demand, arrival times,
fares, and passenger identities are entirely simulated. This does NOT claim
that the generated journeys follow real bus lines or observed demand.
"""
from __future__ import annotations

import argparse
import csv
import io
import math
import random
import sqlite3
import tempfile
import urllib.request
import zipfile
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime, time, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent
DEFAULT_DB = BASE / "data" / "bus.db"
GTFS_CACHE = BASE / "data" / "israel-public-transportation.zip"
GTFS_URL = "https://gtfs.mot.gov.il/gtfsfiles/israel-public-transportation.zip"
START_DATE = date(2026, 10, 1)
DAYS = 45
RIDES = 110_000
SEED = 42

# REAL geography of Israeli metropolitan areas used only to select real GTFS
# bus stop positions. Centers are approximate demand-area anchors, not stops.
HUBS = {
    "Tel Aviv Center": (32.0744, 34.7935),
    "Tel Aviv University": (32.1159, 34.8067),
    "Tel Aviv Central": (32.0561, 34.7802),
    "Ramat Gan": (32.0850, 34.8165),
    "Petah Tikva": (32.0914, 34.8837),
    "Holon": (32.0164, 34.7770),
    "Bat Yam": (32.0235, 34.7528),
    "Rishon LeZion": (31.9737, 34.8050),
}

# Illustrative commuting patterns across real locations; NOT measured demand.
COMMUTES = [
    ("Rishon LeZion", "Tel Aviv Center", 20),
    ("Holon", "Tel Aviv Center", 17),
    ("Petah Tikva", "Tel Aviv Center", 15),
    ("Bat Yam", "Tel Aviv Central", 12),
    ("Ramat Gan", "Tel Aviv University", 10),
    ("Rishon LeZion", "Tel Aviv University", 9),
    ("Holon", "Ramat Gan", 9),
    ("Bat Yam", "Tel Aviv University", 8),
]
CARD_MIX = {"adult": 0.65, "student": 0.20, "senior": 0.10, "occasional": 0.05}
SIMULATED_FARES = {"adult": 6.0, "student": 3.0, "senior": 3.0, "occasional": 6.0}


def distance_m(a_lat: float, a_lon: float, b_lat: float, b_lon: float) -> float:
    phi1, phi2 = math.radians(a_lat), math.radians(b_lat)
    dlat, dlon = phi2 - phi1, math.radians(b_lon - a_lon)
    x = math.sin(dlat / 2)**2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlon / 2)**2
    return 12_742_000 * math.asin(min(1.0, math.sqrt(x)))


def obtain_gtfs(path: str) -> Path:
    if path:
        found = Path(path).expanduser().resolve()
        if not found.is_file():
            raise FileNotFoundError(f"GTFS source not found: {found}")
        return found
    if GTFS_CACHE.is_file() and GTFS_CACHE.stat().st_size > 1000:
        return GTFS_CACHE
    GTFS_CACHE.parent.mkdir(parents=True, exist_ok=True)
    print("Downloading official Israeli GTFS feed (first run only)...")
    request = urllib.request.Request(GTFS_URL, headers={"User-Agent": "BusInsightsDemo/1.0"})
    tmp_path = None
    try:
        with urllib.request.urlopen(request, timeout=100) as response:
            with tempfile.NamedTemporaryFile(dir=GTFS_CACHE.parent, delete=False, suffix=".zip") as tmp:
                tmp_path = Path(tmp.name)
                while chunk := response.read(1024 * 1024):
                    tmp.write(chunk)
        if not zipfile.is_zipfile(tmp_path):
            raise ValueError("Downloaded file is not a valid GTFS ZIP.")
        tmp_path.replace(GTFS_CACHE)
        return GTFS_CACHE
    except Exception as exc:
        raise RuntimeError(
            "Could not download the official GTFS feed. Download " + GTFS_URL +
            " in a browser and run: python generate_data.py --gtfs path/to/file.zip"
        ) from exc
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def load_official_stops(gtfs: Path) -> list[dict]:
    """Read only stops.txt (streaming), not enormous GTFS stop_times/trips."""
    if gtfs.suffix.lower() == ".zip":
        with zipfile.ZipFile(gtfs) as archive:
            choices = [n for n in archive.namelist() if n.lower().endswith("stops.txt")]
            if not choices:
                raise ValueError("GTFS ZIP has no stops.txt")
            with archive.open(choices[0]) as raw:
                return _read_stops(io.TextIOWrapper(raw, encoding="utf-8-sig", newline=""))
    with gtfs.open(encoding="utf-8-sig", newline="") as stream:
        return _read_stops(stream)


def _read_stops(stream) -> list[dict]:
    result = []
    reader = csv.DictReader(stream)
    needed = {"stop_id", "stop_name", "stop_lat", "stop_lon"}
    if not needed.issubset(set(reader.fieldnames or [])):
        raise ValueError("Expect GTFS stops.txt with stop_id, stop_name, stop_lat, stop_lon")
    for row in reader:
        if (row.get("location_type") or "0").strip() not in ("", "0"):
            continue
        try:
            lat, lon = float(row["stop_lat"]), float(row["stop_lon"])
        except (ValueError, TypeError):
            continue
        if not (29.3 <= lat <= 33.4 and 34.2 <= lon <= 35.9):
            continue
        result.append({"gtfs_stop_id": row["stop_id"].strip(),
                       "stop_code": (row.get("stop_code") or "").strip(),
                       "name": row["stop_name"].strip() or "Unnamed stop",
                       "latitude": round(lat, 6), "longitude": round(lon, 6)})
    return result


def select_stops(all_stops: list[dict], *, stops_per_hub: int = 11) -> tuple[list[dict], dict]:
    """Choose actual, well-separated stops within 1.8 km of each metro anchor."""
    selected = []
    chosen_ids = set()
    hub_to_stops = {}
    for hub, (lat, lon) in HUBS.items():
        nearby = sorted(
            ((distance_m(lat, lon, s["latitude"], s["longitude"]), s)
             for s in all_stops if abs(s["latitude"] - lat) < .025
             and abs(s["longitude"] - lon) < .03),
            key=lambda item: item[0],
        )
        local = []
        # One physical pole per site; keep some pairs close enough for clustering.
        for meters, stop in nearby:
            if meters > 1800 or stop["gtfs_stop_id"] in chosen_ids:
                continue
            if any(distance_m(stop["latitude"], stop["longitude"], other["latitude"], other["longitude"]) < 85 for other in local):
                continue
            chosen_ids.add(stop["gtfs_stop_id"])
            local.append(stop)
            if len(local) >= stops_per_hub:
                break
        if len(local) < 3:
            raise ValueError(f"Not enough authentic GTFS stops near {hub} ({len(local)}). Use a current Israel GTFS file.")
        hub_to_stops[hub] = local
        for stop in local:
            selected.append({**stop, "hub": hub, "stop_id": len(selected) + 1})
    by_gtfs = {s["gtfs_stop_id"]: s for s in selected}
    return selected, {hub: [by_gtfs[s["gtfs_stop_id"]] for s in items]
                      for hub, items in hub_to_stops.items()}


def build_rows(stops_by_hub: dict, *, days: int, rides: int, seed: int) -> list[tuple]:
    rng = random.Random(seed)
    commutes = [(a, b) for a, b, _ in COMMUTES]
    weights = [w for _, _, w in COMMUTES]
    home_choice = list(HUBS)
    start = START_DATE
    weekdays = [start + timedelta(days=i) for i in range(days)]
    dayweights = [1.0 if d.weekday() in (6, 0, 1, 2, 3)
                  else (0.72 if d.weekday() == 4 else 0.30)
                  for d in weekdays]  # Israel: Sunday-Thursday workweek
    rows = []
    for i in range(rides):
        day = rng.choices(weekdays, weights=dayweights, k=1)[0]
        a_hub, b_hub = rng.choices(commutes, weights=weights, k=1)[0]
        purpose = "commute" if rng.random() < .78 else "other"
        if purpose == "commute":
            outbound = rng.random() < 0.5
            a_hub, b_hub = (a_hub, b_hub) if outbound else (b_hub, a_hub)
            hour = int(round(rng.gauss(7.7 if outbound else 17.1, 0.9)))
        else:
            a_hub, b_hub = rng.sample(home_choice, 2)
            hour = rng.randint(9, 21)
        hour = max(5, min(22, hour))
        # Major interchange stops attract repeat demand, while the surrounding
        # authentic GTFS stops still participate in the spatial clusters.
        def pick_stop(hub: str) -> dict:
            local = stops_by_hub[hub]
            weights = [0.58, 0.25] + [0.17 / max(1, len(local)-2)] * (len(local)-2)
            return rng.choices(local, weights=weights, k=1)[0]

        boarding = pick_stop(a_hub)
        alighting = pick_stop(b_hub)
        if boarding["stop_id"] == alighting["stop_id"]:
            continue
        depart = datetime.combine(day, time(hour, rng.randint(0, 59), rng.randint(0, 59)))
        kms = distance_m(boarding["latitude"], boarding["longitude"],
                         alighting["latitude"], alighting["longitude"]) / 1000
        estimated_minutes = max(5, min(120, round(5 + kms / rng.uniform(14, 26) * 60 + rng.uniform(0, 6))))
        arrival = depart + timedelta(minutes=estimated_minutes)
        card_type = rng.choices(list(CARD_MIX), weights=list(CARD_MIX.values()), k=1)[0]
        is_transfer = int(rng.random() < .07)
        fare = 0 if is_transfer else SIMULATED_FARES[card_type]
        # Origin/destination canonical lat/lon ARE exact positions from GTFS.
        rows.append((f"CARD-{rng.randrange(1, 18000):05d}", card_type,
                     boarding["stop_id"], alighting["stop_id"],
                     boarding["latitude"], boarding["longitude"],
                     alighting["latitude"], alighting["longitude"],
                     depart.isoformat(sep=" "), arrival.isoformat(sep=" "),
                     purpose, is_transfer, fare))
    rows.sort(key=lambda r: r[8])
    return rows


def write_database(path: Path, stops: list[dict], rows: list[tuple], source: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path = path.resolve()
    # Build atomically: a failed generation does not destroy the old DB.
    with tempfile.NamedTemporaryFile(prefix="bus_new_", suffix=".db", dir=path.parent, delete=False) as temp:
        tmp = Path(temp.name)
    try:
        with closing(sqlite3.connect(tmp)) as conn, conn:
            conn.executescript("""
            PRAGMA foreign_keys=ON;
            CREATE TABLE stops (
                stop_id INTEGER PRIMARY KEY,
                gtfs_stop_id TEXT NOT NULL UNIQUE,
                stop_code TEXT,
                stop_name TEXT NOT NULL,
                zone TEXT NOT NULL,
                latitude REAL NOT NULL,
                longitude REAL NOT NULL
            );
            CREATE TABLE boardings (
                boarding_id INTEGER PRIMARY KEY,
                card_number TEXT NOT NULL,
                card_type TEXT NOT NULL,
                origin_stop_id INTEGER NOT NULL REFERENCES stops(stop_id),
                destination_stop_id INTEGER NOT NULL REFERENCES stops(stop_id),
                origin_latitude REAL NOT NULL,
                origin_longitude REAL NOT NULL,
                destination_latitude REAL NOT NULL,
                destination_longitude REAL NOT NULL,
                boarded_at TEXT NOT NULL,
                alighted_at TEXT NOT NULL,
                purpose TEXT NOT NULL,
                is_transfer INTEGER NOT NULL,
                fare_paid REAL NOT NULL,
                CHECK(origin_stop_id != destination_stop_id)
            );
            CREATE TABLE data_metadata (name TEXT PRIMARY KEY, value TEXT NOT NULL);
            """)
            conn.executemany("INSERT INTO stops VALUES (?,?,?,?,?,?,?)", [
                (s["stop_id"], s["gtfs_stop_id"], s["stop_code"], s["name"], s["hub"],
                 s["latitude"], s["longitude"]) for s in stops
            ])
            conn.executemany("""INSERT INTO boardings (
                card_number, card_type, origin_stop_id, destination_stop_id,
                origin_latitude, origin_longitude, destination_latitude,
                destination_longitude, boarded_at, alighted_at, purpose,
                is_transfer, fare_paid
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""", rows)
            conn.executemany("INSERT INTO data_metadata VALUES (?,?)", [
                ("stop_coordinates", "Authentic WGS84 GTFS bus stops from Israeli Ministry of Transport"),
                ("source_filename", source.name),
                ("passenger_demand", "SYNTHETIC / NOT observed ridership"),
                ("route_network", "Not modeled; OD connections are not actual bus routes"),
                ("trip_definition", "Exact origin_latitude+origin_longitude -> destination_latitude+destination_longitude"),
            ])
            conn.executescript("""
            CREATE INDEX idx_boardings_time ON boardings(boarded_at);
            CREATE INDEX idx_boardings_od ON boardings(origin_latitude, origin_longitude,
                                                       destination_latitude, destination_longitude);
            CREATE INDEX idx_boardings_origin ON boardings(origin_stop_id);
            CREATE INDEX idx_boardings_destination ON boardings(destination_stop_id);
            CREATE INDEX idx_boardings_card ON boardings(card_number);
            """)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gtfs", default="", help="Path to official GTFS ZIP or extracted stops.txt")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--days", type=int, default=DAYS)
    parser.add_argument("--rides", type=int, default=RIDES)
    parser.add_argument("--seed", type=int, default=SEED)
    args = parser.parse_args()
    if not 1 <= args.days <= 366 or not 1 <= args.rides <= 2_000_000:
        parser.error("--days must be 1..366 and --rides 1..2,000,000")
    source = obtain_gtfs(args.gtfs)
    stops, by_hub = select_stops(load_official_stops(source))
    rides = build_rows(by_hub, days=args.days, rides=args.rides, seed=args.seed)
    write_database(args.db, stops, rides, source)
    print(f"Created {args.db}: {len(stops)} stop locations supplied by {source.name}; "
          f"{len(rides):,} SYNTHETIC passenger OD journeys.")
    print("No trip_id, no vehicle run identifiers. Rank trips by origin/destination coordinates.")


if __name__ == "__main__":
    main()
