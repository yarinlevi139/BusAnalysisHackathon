"""Small, readable, privacy-aware data tables for the passenger-facing chat.

The agent chooses the useful fields and their friendly labels. This module
validates that choice, limits the number of displayed columns/rows and removes
known personal identifiers. SQL itself runs separately in read-only mode.
"""
from __future__ import annotations

import re
from collections.abc import Sequence

MAX_VISIBLE_COLUMNS = 5
MAX_VISIBLE_ROWS = 10

# These fields must never appear in a passenger-facing table (even when asked).
PRIVATE_TOKENS = (
    'passengerid', 'localaccountid', 'myidfid', 'globalaccountid',
    'shortglobalaccountid', 'uuid', 'passengerreference', 'personid',
    'identitynumber', 'identityid', 'redfileid', 'email', 'telephone',
    'phonenumber', 'mobilenumber', 'phone', 'creditcard', 'cardnumber',
    'personalid', 'userid', 'token', 'password',
)

# Don't lead with identifiers or raw GPS, unless those fields were explicitly
# selected and they help answer the user's request. Never automatically show PII.
TECHNICAL_NAMES = {
    'id', 'rideid', 'tripid', 'routeid', 'stopid', 'agencyid',
    'origincluster', 'destinationcluster', 'fromcluster', 'tocluster',
    'departurestopid', 'destinationstopid', 'codeoperator',
    'originlatitude', 'originlongitude', 'destinationlatitude',
    'destinationlongitude', 'bordingpointlat', 'bordingpointlon',
    'stoplat', 'stoplon', 'lat', 'lon', 'longitude', 'latitude',
}

ALIASES = {
    'originname': 'Boarding area', 'destinationname': 'Destination',
    'pickupstopname': 'Boarding stop (nearby)',
    'dropoffstopname': 'Alighting stop (nearby)',
    'origin': 'From', 'destination': 'To', 'from': 'From', 'to': 'To',
    'stopname': 'Stop', 'city': 'City', 'routeshortname': 'Bus line',
    'ridedate': 'Date', 'date': 'Date',
'riderecords': 'Passenger rides',
    'passengerrides': 'Passenger rides', 'rides': 'Passenger rides',
    'boardingcount': 'Boardings', 'boardings': 'Boardings',
    'alightingcount': 'Alightings', 'alightings': 'Alightings',
    'peakwindow': 'Busiest hour', 'peakhour': 'Busiest hour',
    'busiesthour': 'Busiest hour', 'ridersperhour': 'Riders per hour',
    'averageweekdaypeakridersperhour': 'Average riders at peak',
    'suggesteddeparturesperpeakhour': 'Suggested departures/hour',
    'suggestedheadwayminutes': 'Approx. minutes between shuttles',
    'shareofallridespercent': 'Share of rides (%)',
    'rank': 'Rank', 'count': 'Number of rides', 'total': 'Total',
}


def _norm(s: str) -> str:
    return re.sub(r'[^a-z0-9]', '', str(s).lower())


def _private(s: str) -> bool:
    return any(token in _norm(s) for token in PRIVATE_TOKENS)


def _technical(s: str) -> bool:
    normalized = _norm(s)
    return normalized in TECHNICAL_NAMES or normalized.endswith('id') or normalized.endswith('latitude') or normalized.endswith('longitude')


def _split_columns(selected: str | Sequence[str] | None) -> list[str]:
    if not selected:
        return []
    if isinstance(selected, str):
        return [part.strip() for part in selected.split(',') if part.strip()]
    return [str(part).strip() for part in selected if str(part).strip()]


def _label_mapping(labels: str | dict | None) -> dict[str, str]:
    if isinstance(labels, dict):
        return {str(k).strip().lower(): str(v).strip() for k, v in labels.items()}
    out: dict[str, str] = {}
    for chunk in (labels or '').split(';'):
        if ':' in chunk:
            source, value = chunk.split(':', 1)
            if source.strip() and value.strip():
                out[source.strip().lower()] = value.strip()[:60]
    return out


def _friendly(column: str, labels: dict[str, str]) -> str:
    if column.lower() in labels:
        return labels[column.lower()]
    if _norm(column) in ALIASES:
        return ALIASES[_norm(column)]
    result = re.sub(r'([a-z0-9])([A-Z])', r'\1 \2', column).replace('_', ' ').strip()
    return result[:1].upper() + result[1:]


def _priority(column: str, question: str) -> int:
    c, q = _norm(column), question.lower()
    priority = 0
    # Location and quantity are useful for most transport questions.
    for term, p in (
        ('pickup', 35), ('dropoff', 35), ('originname', 35),
        ('destinationname', 35), ('stopname', 30), ('city', 25),
        ('rides', 30), ('count', 28), ('boardings', 30),
        ('alightings', 30), ('hour', 24), ('date', 20),
        ('line', 20), ('rank', 15), ('share', 15),
    ):
        if term in c:
            priority += p
    # Prefer fields relevant to the user's current question.
    if any(word in q for word in ('where', 'location', 'stop', 'city', 'area', 'מקום', 'איפה')):
        if any(t in c for t in ('stop', 'city', 'origin', 'destination', 'pickup', 'dropoff')):
            priority += 40
    if any(word in q for word in ('when', 'hour', 'time', 'morning', 'peak', 'מתי', 'שעה')):
        if any(t in c for t in ('hour', 'date', 'time', 'peak')):
            priority += 40
    if any(word in q for word in ('shuttle', 'capacity', 'departure', 'שאטל')):
        if any(t in c for t in ('peak', 'departures', 'headway', 'pickup', 'dropoff')):
            priority += 45
    if any(word in q for word in ('how many', 'most', 'number', 'count', 'כמה', 'הכי')):
        if any(t in c for t in ('rides', 'count', 'boardings', 'alightings', 'total')):
            priority += 45
    return priority


def curate_table(
    columns: Sequence[str], rows: Sequence[Sequence], *,
    selected: str | Sequence[str] | None = None,
    labels: str | dict | None = None,
    question: str = '',
    row_limit: int = 5,
) -> dict:
    """Return a user-facing table spec from validated SQL rows.

    Explicit selections come from the LLM, but the UI enforces privacy and
    upper bounds. Without selections, choose columns by user intent, not by
    the database's column order. All displayed values come from the query.
    """
    row_limit = max(1, min(MAX_VISIBLE_ROWS, int(row_limit)))
    original = [str(c) for c in columns]
    safe = [c for c in original if not _private(c)]
    wanted = _split_columns(selected)
    by_lower = {c.lower(): c for c in safe}
    chosen = []
    for c in wanted:
        actual = by_lower.get(c.lower())
        if actual and actual not in chosen:
            chosen.append(actual)
    if not chosen:
        nontechnical = [c for c in safe if not _technical(c)]
        candidates = nontechnical or [c for c in safe if not _private(c) and _norm(c) not in {'id', 'tripid'}]
        indexes = {c: i for i, c in enumerate(original)}
        chosen = sorted(candidates, key=lambda c: (-_priority(c, question), indexes[c]))
    chosen = chosen[:MAX_VISIBLE_COLUMNS]
    if not chosen:
        raise ValueError('No suitable non-sensitive columns to display. Ask an aggregate question instead.')
    indexes = [original.index(c) for c in chosen]
    label_map = _label_mapping(labels)
    display_labels = []
    used = set()
    for c in chosen:
        label = _friendly(c, label_map)
        if label.lower() in used:
            label = f'{label} ({c})'
        display_labels.append(label)
        used.add(label.lower())
    return {
        'chart_type': 'curated_table',
        'columns': display_labels,
        'rows': [tuple(row[i] for i in indexes) for row in list(rows)[:row_limit]],
        'source_columns': chosen,
        'displayed_rows': min(len(rows), row_limit),
        'available_rows': len(rows),
        'truncated': len(rows) > row_limit,
    }
