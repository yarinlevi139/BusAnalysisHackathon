"""Deterministic routing and phrasing for passenger origin/destination questions.

A model may still handle ordinary chat and arbitrary analysis, but ranking a
passenger journey MUST come from aggregated OD coordinates, never MAX("Ride"."id")
or a vehicle/schedule trip identifier.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import re


@dataclass(frozen=True)
class GeographicRequest:
    mode: str  # 'journeys' or 'shuttles'
    radius_m: int = 250
    top_n: int = 10
    capacity: int = 20
    date_from: str = ""
    date_to: str = ""
    include_local: bool = False
    display_n: int = 3  # amount of detail actually requested, not query retrieval size


_JOURNEY_RANK = re.compile(
    r"\b(?:most\s+(?:taken|used|frequent|popular|common|travelled|traveled)|"
    r"top\s*(?:\d+\s*)?|busiest|highest\s+(?:demand|traffic))\b"
    r".{0,85}\b(?:trip|trips|journey|journeys|ride|rides|route|routes|"
    r"origin|destination|corridor|corridors|travel|pair|pairs)\b",
    re.I | re.S,
)
_JOURNEY_REVERSE = re.compile(
    r"\b(?:trip|trips|journey|journeys|ride|rides|route|routes|corridor|corridors)\b"
    r".{0,75}\b(?:most\s+(?:taken|used|frequent|popular|common)|busiest|top\s*\d*)\b",
    re.I | re.S,
)
_SHUTTLE = re.compile(r"\b(shuttle|shuttles|pickup|pick-up|drop-?off|fleet|vehicle\s+capacity)\b", re.I)
_GEO = re.compile(r"\b(cluster|clusters|clustering|boardings?\s+(?:to|and|vs)\s+(?:alight|destination)|"
                  r"origin\s*(?:to|[-–>]+)\s*destination|od\s+(?:pair|matrix|route|analysis)|"
                  r"where\s+people\s+travel|passenger\s+flows?)\b", re.I)


def classify_geographic_request(question: str) -> GeographicRequest | None:
    """Only hijack sufficiently explicit OD and shuttle questions.

    Generic questions (e.g. 'show last 10 rides') stay in the normal AI path.
    Explicit unsupported time/category filters also stay with the agent rather
    than silently dropping them.
    """
    q = question.strip()
    if not q:
        return None
    shuttle = bool(_SHUTTLE.search(q) and re.search(
        r"\b(?:where|recommend|plan|order|need|demand|route|routes|peak|schedule|corridor|best)\b",
        q, re.I,
    ))
    geographic = bool(_JOURNEY_RANK.search(q) or _JOURNEY_REVERSE.search(q) or
                      _GEO.search(q) or re.search(r"\bmost\s+taken\b", q, re.I))
    hebrew = any(phrase in q for phrase in ("הנסיעה הכי נפוצה", "המסלול הכי פופולרי",
                                            "הנסיעות הכי נפוצות", "אשכולות תחנות", "הנסיעה המבוקשת"))
    if not (shuttle or geographic or hebrew):
        return None

    # Narrowed queries should not be presented as an all-day all-network result.
    if re.search(r"\b(?:morning|evening|afternoon|weekends?|only\s+(?:line|route|city)|"
                 r"between\s+\d{1,2}\s*(?:am|pm|:)|last\s+\d+\s+(?:days|weeks|months))\b", q, re.I):
        return None

    radius = 250
    rm = re.search(r"\b(\d{2,4})\s*(?:m|meters?|metres?)\b", q, re.I)
    if rm:
        radius = int(rm.group(1))
    radius = max(50, min(3000, radius))

    n = 8 if shuttle else 10
    display_n = 3
    m = re.search(r"\btop\s*(\d{1,2})\b|\b(\d{1,2})\s+(?:most\s+)?(?:popular|used|taken|busiest|top)\b", q, re.I)
    if m:
        n = min(30, max(1, int(m.group(1) or m.group(2))))
        display_n = min(10, n)
    elif re.search(r"\b(?:the|single)\s+(?:most\s+)?(?:popular|used|taken|busiest)\b|\bwhich\s+(?:trip|journey|route)\b", q, re.I):
        n = 10  # still show alternatives on the map, but just the winner in the text
        display_n = 1

    capacity = 20
    cap = re.search(r"\b(\d{1,3})\s*[- ]?(?:seat|passenger)\b", q, re.I)
    if cap:
        capacity = int(cap.group(1))
    capacity = max(5, min(100, capacity))

    dates = re.findall(r"\b(?:20\d{2}-\d{2}-\d{2})\b", q)
    date_from = date_to = ""
    if dates:
        for d in dates[:2]:
            date.fromisoformat(d)  # validate before database call
        if len(dates) >= 2:
            date_from, date_to = dates[:2]
        elif re.search(r"\b(?:on|during|for)\s+20\d{2}-\d{2}-\d{2}\b", q, re.I):
            date_from = date_to = dates[0]
        else:
            return None  # ambiguous starting/ending date

    include_local = bool(re.search(r"\b(?:include\s+(?:same|local|within)|including\s+same|within[- ]cluster)\b", q, re.I))
    return GeographicRequest(mode="shuttles" if shuttle else "journeys",
                             radius_m=radius, top_n=n, capacity=capacity,
                             date_from=date_from, date_to=date_to,
                             include_local=include_local, display_n=display_n)


def format_cluster_answer(report: dict, shuttle: bool = False, display_n: int = 3) -> str:
    """Human-focused Hebrew summary: named locations and actionable counts, not raw IDs.

    This text is shown to the user verbatim (it bypasses the language model), so it is written
    in Hebrew to match the rest of the app. Numbers and stop names are kept as-is.
    """
    routes = report.get("routes", [])
    radius = report["radius_m"]
    summary = report["summary"]
    if not routes:
        return (f"לא נמצאו זוגות מוצא ← יעד בגודל אשכול של {radius} מ'. "
                "נסו טווח תאריכים אחר או כללו נסיעות בתוך אותו אשכול.")

    first = routes[0]
    source = str(first.get('pickup_stop_name') or first.get('origin_name') or 'אזור עלייה לא ידוע')
    target = str(first.get('dropoff_stop_name') or first.get('destination_name') or 'יעד לא ידוע')
    rides = int(first['rides'])
    if shuttle:
        lines = [
            "**סינון ביקוש להסעות — המועמד ההיסטורי המוביל**",
            f"**איסוף:** {source}  ←  **הורדה:** {target}",
            f"**{rides:,} רשומות נסיעה** במסדרון הזה.",
            f"**השעה העמוסה ביותר:** {first.get('peak_window', 'לא ידוע')}; "
            f"כ-**{float(first.get('average_weekday_peak_riders_per_hour') or 0):,.1f} "
            "נוסעים ביום עבודה** בשעה זו.",
            f"**תדירות להמחשה:** {first.get('suggested_departures_per_peak_hour', '?')} "
            f"יציאות לשעה להסעה בת {first.get('shuttle_capacity', '?')} מושבים.",
            "אלה הערכות ביקוש בלבד; קיבולת האוטובוסים הקיימת ועלויות התפעול לא נמדדו.",
        ]
    else:
        lines = [
            "**הנסיעה הפופולרית ביותר · עלייה ← יעד**",
            f"**ממוצא:** {source}",
            f"**ליעד:** {target}",
            f"**{rides:,} רשומות נסיעה** ({first.get('share_of_all_rides_percent', '?')}% "
            "מהנסיעות עם מיקום תקין).",
        ]
    requested = min(10, max(1, int(display_n)), len(routes))
    if requested > 1:
        lines.extend(['', f"**{requested} הנסיעות המובילות**", '',
                      '| אזור עלייה | אזור יעד | נסיעות |',
                      '|---|---|---:|'])
        for r in routes[:requested]:
            origin = str(r.get('pickup_stop_name') or r.get('origin_name') or 'לא ידוע').replace('|', '/')
            destination = str(r.get('dropoff_stop_name') or r.get('destination_name') or 'לא ידוע').replace('|', '/')
            lines.append(f"| {origin} | {destination} | {int(r['rides']):,} |")
    lines.extend([
        '',
        f"מבוסס על **{int(summary['total_rides']):,}** נסיעות עם קואורדינטות תקינות; "
        f"גודל אשכול **{radius} מ'**; "
        f"תקופה **{summary.get('first_date') or 'לא ידוע'}–{summary.get('last_date') or 'לא ידוע'}**.",
        "המפה מקשרת בין מרכזי אשכולות גאוגרפיים, ולא מסלולי כביש בפועל. "
        "שמות התחנות הסמוכות הם קירוב; הרשומות אינן נוסעים ייחודיים.",
    ])
    return "\n\n".join(lines)
