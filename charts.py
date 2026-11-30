"""Streamlit chart renderers, including interactive origin/destination maps.

The agent stores chart specs in CHART_LOG; the UI replays them from chat history.
No hotspot map: OD journeys render as directional source→target connectors.
"""
from __future__ import annotations

import math
from types import SimpleNamespace
from html import escape

import folium
import streamlit.components.v1 as components
import altair as alt
import pandas as pd
import streamlit as st
from table_presenter import curate_table, _private, _technical

BLUE = [37, 125, 224, 195]
ORANGE = [242, 114, 48, 230]
RED = [225, 48, 67, 230]
GREY = [125, 137, 153, 115]
CATEGORICAL = ["#257de0", "#f47230", "#00b894", "#f2a600",
               "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
LAT_HINTS = ("lat", "latitude", "gps_lat", "gps_latitude", "origin_latitude")
LON_HINTS = ("lon", "lng", "long", "longitude", "gps_lon", "gps_longitude", "origin_longitude")


def _frame(spec: dict) -> pd.DataFrame:
    return pd.DataFrame(spec.get("rows", []), columns=spec.get("columns", []))


def _col(df: pd.DataFrame, value: str, fallback: int | None = None) -> str | None:
    if value and value in df.columns:
        return value
    if fallback is not None and fallback < len(df.columns):
        return str(df.columns[fallback])
    return None


def _bar(df: pd.DataFrame, spec: dict) -> None:
    cat = _col(df, spec.get("x", ""), 0)
    val = _col(df, spec.get("y", ""), 1)
    series = _col(df, spec.get("color", ""))
    color = (alt.Color(f"{series}:N", scale=alt.Scale(range=CATEGORICAL))
             if series else alt.value(CATEGORICAL[0]))
    chart = alt.Chart(df).mark_bar(cornerRadius=3).encode(
        y=alt.Y(f"{cat}:N", sort="-x"), x=alt.X(f"{val}:Q"),
        color=color, tooltip=list(df.columns),
    )
    st.altair_chart(chart, use_container_width=True)


def _pie(df: pd.DataFrame, spec: dict) -> None:
    cat = _col(df, spec.get("x", ""), 0)
    val = _col(df, spec.get("y", ""), 1)
    chart = alt.Chart(df).mark_arc(innerRadius=55).encode(
        theta=alt.Theta(f"{val}:Q"),
        color=alt.Color(f"{cat}:N", scale=alt.Scale(range=CATEGORICAL)),
        tooltip=list(df.columns),
    )
    st.altair_chart(chart, use_container_width=True)


def _line(df: pd.DataFrame, spec: dict) -> None:
    x = _col(df, spec.get("x", ""), 0)
    y = _col(df, spec.get("y", ""), 1)
    series = _col(df, spec.get("color", ""))
    parsed = pd.to_datetime(df[x], errors="coerce")
    if parsed.notna().mean() > 0.8:
        df = df.assign(**{x: parsed})
        x_enc = alt.X(f"{x}:T")
    else:
        x_enc = alt.X(f"{x}:O")
    color = (alt.Color(f"{series}:N", scale=alt.Scale(range=CATEGORICAL))
             if series else alt.value(CATEGORICAL[0]))
    chart = alt.Chart(df).mark_line(point=True).encode(
        x=x_enc, y=alt.Y(f"{y}:Q"), color=color, tooltip=list(df.columns),
    )
    st.altair_chart(chart, use_container_width=True)


def _heatmap(df: pd.DataFrame, spec: dict) -> None:
    x = _col(spec, "x", df, 0)
    y = _col(spec, "y", df, 1)
    value = _col(spec, "color", df, 2)
    chart = (alt.Chart(df).mark_rect()
             .encode(x=alt.X(f"{x}:O", title=x),
                     y=alt.Y(f"{y}:O", title=y),
                     color=alt.Color(f"{value}:Q", scale=alt.Scale(range=SEQUENTIAL), title=value),
                     tooltip=list(df.columns)))
    st.altair_chart(_style(chart), use_container_width=True)


def _table(df: pd.DataFrame, spec: dict) -> None:
    st.dataframe(df, hide_index=True, use_container_width=True)


def _map(df: pd.DataFrame, spec: dict) -> None:
    lat = _col(spec, "x", df) or _guess(df, LAT_HINTS)
    lon = _col(spec, "y", df) or _guess(df, LON_HINTS)
    if not lat or not lon:
        st.warning("למפה דרושות עמודות קו רוחב וקו אורך. מוצגות השורות כטבלה במקום.")
        _table(df, spec)
        return
    data = df.copy()
    data[lat] = pd.to_numeric(data[lat], errors="coerce")
    data[lon] = pd.to_numeric(data[lon], errors="coerce")
    data = data.dropna(subset=[lat, lon])
    if data.empty:
        st.warning("אין קואורדינטות תקינות למפה. מוצגות השורות כטבלה במקום.")
        _table(df, spec)
        return
    weight = _col(spec, "color", df)
    if weight:
        values = pd.to_numeric(data[weight], errors="coerce").fillna(0.0)
        largest = values.max() or 1.0
        data["_radius"] = 50 + 300 * (values / largest)
    else:
        data["_radius"] = 140
    layer = pdk.Layer(
        "ScatterplotLayer", data=data,
        get_position=f"[{lon}, {lat}]", get_radius="_radius",
        get_fill_color=[37, 125, 224, 160], pickable=True, radius_min_pixels=3,
    )
    st.altair_chart(chart, use_container_width=True)


def _generic_map(df: pd.DataFrame, spec: dict) -> None:
    """Map individual stops with free OpenStreetMap raster tiles, no API key.

    Generic maps used to use st.pydeck_chart, which may ask for a
    Mapbox/CARTO key. Every map type now uses the same Folium/Leaflet renderer.
    """
    lat = _col(df, spec.get("x", "")) or next(
        (c for c in df.columns if str(c).lower() in LAT_HINTS), None)
    lon = _col(df, spec.get("y", "")) or next(
        (c for c in df.columns if str(c).lower() in LON_HINTS), None)
    if not lat or not lon:
        st.warning("This map does not have location columns. Showing a short summary instead.")
        _present_curated_table(df, spec)
        return

    points = df.copy()
    points[lat] = pd.to_numeric(points[lat], errors="coerce")
    points[lon] = pd.to_numeric(points[lon], errors="coerce")
    points = points.dropna(subset=[lat, lon])
    points = points.loc[points[lat].between(-90, 90) & points[lon].between(-180, 180)]
    if points.empty:
        st.info("No valid geographic locations to plot.")
        return

    weight = _col(points, spec.get("color", ""))
    weights = (pd.to_numeric(points[weight], errors="coerce").fillna(0).clip(lower=0)
               if weight else pd.Series(1, index=points.index, dtype=float))
    max_weight = max(1.0, float(weights.max()))
    first = points.iloc[0]
    street_map = folium.Map(
        location=[float(first[lat]), float(first[lon])], zoom_start=12,
        tiles="OpenStreetMap", control_scale=True, prefer_canvas=True,
        width="100%", height="100%",
    )
    markers = []
    for index, r in points.iterrows():
        latitude, longitude = float(r[lat]), float(r[lon])
        radius = 3.5 + 3 * (float(weights.loc[index]) / max_weight) ** 0.5
        descriptions = [f"<b>{escape(str(k))}</b>: {escape(str(v))}"
                        for k, v in r.items() if not str(k).startswith("_")
                        and not _private(str(k)) and not _technical(str(k))][:5]
        folium.CircleMarker(
            [latitude, longitude], radius=radius,
            color="#ffffff", weight=1.5,
            fill=True, fill_color="#257de0", fill_opacity=0.88,
            tooltip=folium.Tooltip(" · ".join(
                f"{escape(str(k))}: {escape(str(v))}" for k, v in r.items()
                if not _private(str(k)) and not _technical(str(k)))[:500]),
            popup=folium.Popup("<div style='min-width:180px'>" +
                               "<br>".join(descriptions) + "</div>", max_width=320),
        ).add_to(street_map)
        markers.append({"latitude": latitude, "longitude": longitude,
                        "color": "#257de0", "label": ""})
    if len(markers) > 1:
        street_map.fit_bounds([[float(points[lat].min()), float(points[lon].min())],
                               [float(points[lat].max()), float(points[lon].max())]],
                              padding=(30, 30), max_zoom=15)
    _show_folium(street_map, _fallback_svg(
        spec.get("title", "Bus stops"), paths=[], markers=markers,
    ), height=535)
    st.caption("Map data © OpenStreetMap contributors. Map tiles require an internet "
               "connection, but never a paid API key.")


def _map_view(points: list[dict]) -> SimpleNamespace:
    """Frame only the visible journey endpoints, not every stop in the city."""
    if not points:
        return SimpleNamespace(latitude=32.0853, longitude=34.7818, zoom=11)
    lats = [float(p["latitude"]) for p in points]
    lons = [float(p["longitude"]) for p in points]
    mid_lat = (min(lats) + max(lats)) / 2
    # Approximate map fit for a 1000x500px map, with generous padding.
    lat_range = max(0.004, (max(lats) - min(lats)) * 1.8)
    lon_range = max(0.004, (max(lons) - min(lons)) * 1.8)
    zoom_lon = math.log2(360 * 920 / (512 * lon_range))
    zoom_lat = math.log2(360 * 460 * math.cos(math.radians(mid_lat)) / (512 * lat_range))
    zoom = min(15.3, max(9.5, min(zoom_lon, zoom_lat)))
    return SimpleNamespace(latitude=mid_lat, longitude=(min(lons) + max(lons))/2,
                         zoom=zoom, pitch=0, bearing=0)


def _curved_connection(start_lon: float, start_lat: float,
                       end_lon: float, end_lat: float, steps: int = 30) -> list[list[float]]:
    """Create a gentle geographic Bezier curve, separated by travel direction.

    This is a visual connection, NOT a route traced along roads. Using PathLayer
    keeps the stroke a fixed, capped number of *screen pixels*, unlike the large
    ribbons previously drawn by LineLayer on some deck.gl versions.
    """
    angle_correction = max(0.25, math.cos(math.radians((start_lat + end_lat) / 2)))
    dx = (end_lon - start_lon) * angle_correction
    dy = end_lat - start_lat
    length = math.hypot(dx, dy)
    if length < 1e-9:
        # Same-cluster journeys are usually excluded, but do not create bad paths.
        return [[start_lon, start_lat], [end_lon, end_lat]]
    bend = min(length * 0.17, 0.008)
    # Unit vector perpendicular to the journey, converted back to degrees.
    bend_lon = -dy / length * bend / angle_correction
    bend_lat = dx / length * bend
    result = []
    for i in range(steps + 1):
        t = i / steps
        bump = 4 * t * (1 - t)
        result.append([
            round(start_lon + (end_lon - start_lon) * t + bend_lon * bump, 7),
            round(start_lat + (end_lat - start_lat) * t + bend_lat * bump, 7),
        ])
    return result


def _cached_report_for_radius(spec: dict, radius_m: int) -> dict:
    """Recalculate exactly the same type of analysis at a different cluster radius."""
    original = spec["analysis"]
    if radius_m == int(original["radius_m"]):
        return original
    if original.get("type") == "shuttle_plan":
        from geo_insights import recommend_shuttle_routes
        return recommend_shuttle_routes(
            radius_m=radius_m,
            top_n=min(30, max(1, len(original.get("routes", [])))),
            shuttle_capacity=int(original.get("capacity", 20)),
            date_from=original.get("date_from", ""),
            date_to=original.get("date_to", ""),
        )
    from geo_insights import analyze_cluster_trips
    return analyze_cluster_trips(
        radius_m=radius_m,
        top_n=min(30, max(1, len(original.get("routes", [])))),
        include_local=bool(original.get("include_local", False)),
        date_from=original.get("date_from", ""),
        date_to=original.get("date_to", ""),
    )


def _fallback_svg(title: str, paths: list[dict], markers: list[dict]) -> str:
    """Always-visible offline backup until Street Map tiles load in the browser.

    This tiny SVG depends on no external web scripts, so a failed tile/CDN
    request cannot leave the Streamlit map region completely white.
    """
    vertices = [v for line in paths for v in line["path"]]
    vertices += [[float(m["longitude"]), float(m["latitude"])] for m in markers]
    if not vertices:
        return '<div style="padding:20px">No geographic data.</div>'
    min_lon = min(x for x, _ in vertices)
    max_lon = max(x for x, _ in vertices)
    min_lat = min(y for _, y in vertices)
    max_lat = max(y for _, y in vertices)
    lat_mid = (min_lat + max_lat) / 2
    # Longitude degrees are physically shorter than latitude degrees.
    aspect = max(0.3, math.cos(math.radians(lat_mid)))
    width, height = 920, 500
    lon_span = max((max_lon - min_lon) * aspect, 0.003)
    lat_span = max(max_lat - min_lat, 0.003)
    scale = min(690 / lon_span, 330 / lat_span)
    mid_lon = (min_lon + max_lon) / 2
    mid_lat = (min_lat + max_lat) / 2

    def xy(lon: float, lat: float) -> tuple[float, float]:
        return (width / 2 + (lon - mid_lon) * aspect * scale,
                height / 2 - (lat - mid_lat) * scale)

    elements = [
        '<rect x="0" y="0" width="920" height="500" fill="#eff5f8"/>',
        '<g stroke="#dce8ef" stroke-width="1">',
    ]
    for x in range(75, 921, 95):
        elements.append(f'<path d="M{x} 0V500"/>')
    for y in range(70, 501, 80):
        elements.append(f'<path d="M0 {y}H920"/>')
    elements.append('</g>')
    for line in paths:
        pts = ' '.join(f'{xy(float(lon), float(lat))[0]:.1f},'
                       f'{xy(float(lon), float(lat))[1]:.1f}'
                       for lon, lat in line["path"])
        col = escape(str(line["color"]), quote=True)
        elements.append(f'<polyline points="{pts}" fill="none" '
                        f'stroke="{col}" stroke-width="{3 if line.get("focused") else 1.5}" '
                        f'stroke-linecap="round" stroke-linejoin="round"/>')
    for marker in markers:
        x, y = xy(float(marker["longitude"]), float(marker["latitude"]))
        col = escape(str(marker["color"]), quote=True)
        label = escape(str(marker["label"]))
        elements.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="7" '
                        f'fill="{col}" stroke="white" stroke-width="2"/>')
        if label:
            elements.append(f'<text x="{x+12:.1f}" y="{y-10:.1f}" '
                            f'fill="#23364b" font-size="13" font-family="sans-serif" '
                            f'font-weight="bold" paint-order="stroke" stroke="white" '
                            f'stroke-width="4">{label}</text>')
    elements.append('<text x="20" y="28" font-size="17" font-weight="bold" '
                    'font-family="sans-serif" fill="#243245">' + escape(title) + '</text>')
    elements.append('<text x="20" y="480" font-size="12" font-family="sans-serif" '
                    'fill="#567086">Coordinate diagram (offline fallback) · Map tiles unavailable</text>')
    return ('<svg xmlns="http://www.w3.org/2000/svg" role="img" '
            'style="width:100%;height:100%;display:block" '
            'viewBox="0 0 920 500" preserveAspectRatio="xMidYMid meet">'
            + ''.join(elements) + '</svg>')


def _show_folium(street_map: folium.Map, backup_svg: str, height: int = 535) -> None:
    """Show an OpenStreetMap basemap, with an SVG fallback if tiles cannot load."""
    html_text = street_map.get_root().render()
    fallback = ('<div id="map-backup" style="position:fixed;inset:0;z-index:999999;'
                'background:#eff5f8;display:block">' + backup_svg + '</div>')
    html_text = html_text.replace('<body>', '<body>' + fallback, 1)
    # Only cover the SVG backup after a real tile image has loaded. If the
    # browser has no network/CDN access, the user still sees journey geometry.
    script = """<script>
    (function () {
      var count = 0;
      function checkTiles() {
        var images = document.querySelectorAll('img.leaflet-tile-loaded');
        var loaded = Array.prototype.some.call(images, function (im) {
          return im.complete && im.naturalWidth > 0;
        });
        if (loaded) {
          var backup = document.getElementById('map-backup');
          if (backup) backup.style.display = 'none';
        } else if (++count < 50) {
          window.setTimeout(checkTiles, 300);
        }
      }
      window.setTimeout(checkTiles, 400);
    })();
    </script>"""
    html_text = html_text.replace('</html>', script + '</html>', 1)
    components.html(html_text, height=height, scrolling=False)


def _od_map(spec: dict, key_prefix: str = "map") -> None:
    original = spec["analysis"]
    radius_options = sorted(set([100, 150, 200, 250, 300, 400, 500, 600,
                                 800, 1000, int(original["radius_m"])]))

    # The map initially focuses on a SINGLE passenger journey. All 40-60
    # cluster circles and all 10 lines are not drawn over one another.
    radius_m = st.select_slider(
        "Maximum distance between stops in a cluster",
        options=radius_options,
        value=int(original["radius_m"]),
        key=f"{key_prefix}-radius",
        help="Each geographic grid cell has a maximum diagonal under this radius; adjacent cells may split close stops."
    )
    report = _cached_report_for_radius(spec, int(radius_m))
    summary = report["summary"]
    clusters = report["clusters"]
    routes = report["routes"]
    is_shuttle = report.get("type") == "shuttle_plan"

    cols = st.columns(4)
    cols[0].metric("Journeys analyzed", f"{summary['total_rides']:,}")
    cols[1].metric("Travel areas", f"{summary['number_of_clusters']:,}")
    cols[2].metric("Journeys between areas", f"{summary['intercluster_rides']:,}")
    cols[3].metric("Dates analyzed", f"{summary.get('first_date') or '?'} – {summary.get('last_date') or '?'}")
    st.caption(f"Maximum cluster diameter: {radius_m} m · "
               f"Within-cluster rides: {summary['within_cluster_rides']:,} · "
               "Map clusters and counts refer to the displayed top journeys")
    if not routes:
        st.info("No journeys match those filters.")
        return

    left, mid, right = st.columns([2.2, 1, 1.2])
    route_by_rank = {int(r["rank"]): r for r in routes}
    selected_rank = left.selectbox(
        "Focus on journey",
        options=list(route_by_rank),
        format_func=lambda rank: (
            f"#{rank} {route_by_rank[rank]['pickup_stop_name']} → "
            f"{route_by_rank[rank]['dropoff_stop_name']} · " +
            (f"{route_by_rank[rank]['average_weekday_peak_riders_per_hour']:.1f} peak riders/h"
             if is_shuttle else f"{route_by_rank[rank]['rides']:,} rides")
        ),
        key=f"{key_prefix}-focus",
    )
    display_n = mid.select_slider(
        "Top routes visible", options=list(range(1, min(10, len(routes)) + 1)),
        value=1, key=f"{key_prefix}-visible",
        help="Draw one route by default; reveal additional journeys if useful."
    )
    show_other_clusters = right.toggle(
        "Other cluster dots", value=False, key=f"{key_prefix}-dots",
        help="Show the other geographic cluster centers as very small dots."
    )
    chosen = route_by_rank[selected_rank]
    displayed = list(routes[:display_n])
    if chosen not in displayed:
        displayed.append(chosen)

    # Thin, directional curves replace giant opaque LineLayer ribbons.
    paths = []
    for route in displayed:
        selected = route["rank"] == selected_rank
        paths.append({
            "path": _curved_connection(
                float(route["origin_longitude"]), float(route["origin_latitude"]),
                float(route["destination_longitude"]), float(route["destination_latitude"])),
            "color": [16, 145, 166, 235] if selected else [89, 112, 149, 105],
            "width": 2.8 if selected else 1.5,
            "title": f"#{route['rank']} {route['origin_cluster']} → {route['destination_cluster']}",
            "detail": (f"{route['rides']:,} passenger journeys · "
                       "from Ride records"),
        })

    # Folium/Leaflet with OpenStreetMap tiles; no API key.
    # No Mapbox or CARTO account/key is required.
    endpoints = []
    for route in displayed:
        for side in ("origin", "destination"):
            endpoints.append({"latitude": float(route[f"{side}_latitude"]),
                              "longitude": float(route[f"{side}_longitude"])})
    focused_points = [
        {"latitude": float(chosen[f"{side}_latitude"]),
         "longitude": float(chosen[f"{side}_longitude"])}
        for side in ("origin", "destination")
    ]
    view = _map_view(endpoints)
    street_map = folium.Map(
        location=[view.latitude, view.longitude], zoom_start=int(round(view.zoom)),
        tiles="OpenStreetMap", control_scale=True, prefer_canvas=True,
        width="100%", height="100%",
    )

    if show_other_clusters:
        for cluster in clusters:
            folium.CircleMarker(
                [float(cluster["latitude"]), float(cluster["longitude"])],
                radius=2.5, color="#93a3b8", weight=1,
                fill=True, fill_color="#93a3b8", fill_opacity=0.45,
                tooltip=(f"{escape(str(cluster['name']))}: "
                         f"{cluster['stop_count']} stops, "
                         f"{cluster['boardings']:,} boardings, "
                         f"{cluster['alightings']:,} alightings"),
            ).add_to(street_map)

    # Draw secondary connections first. All lines are just 2-3 pixels wide.
    for route in sorted(displayed, key=lambda r: r["rank"] == selected_rank):
        focused = route["rank"] == selected_rank
        path_lon_lat = _curved_connection(
            float(route["origin_longitude"]), float(route["origin_latitude"]),
            float(route["destination_longitude"]), float(route["destination_latitude"]),
        )
        folium.PolyLine(
            [(lat, lon) for lon, lat in path_lon_lat],
            color="#0e94a7" if focused else "#7389a4",
            weight=3 if focused else 1.6,
            opacity=0.95 if focused else 0.5,
            tooltip=(f"#{route['rank']} "
                     f"{escape(str(route['pickup_stop_name']))} → "
                     f"{escape(str(route['dropoff_stop_name']))} · "
                     f"{route['rides']:,} passengers"),
        ).add_to(street_map)
        if not focused:
            for side in ("origin", "destination"):
                folium.CircleMarker(
                    [float(route[f"{side}_latitude"]),
                     float(route[f"{side}_longitude"])],
                    radius=3, color="#8da0b6", weight=1,
                    fill=True, fill_color="#8da0b6", fill_opacity=0.8,
                    tooltip=f"#{route['rank']} {escape(str(route[f'{side}_cluster']))}",
                ).add_to(street_map)

    for side, color, caption in [
        ("origin", "#257de0", "START"),
        ("destination", "#f47230", "END"),
    ]:
        lat = float(chosen[f"{side}_latitude"])
        lon = float(chosen[f"{side}_longitude"])
        folium.CircleMarker(
            [lat, lon], radius=7, color="white", weight=2,
            fill=True, fill_color=color, fill_opacity=1.0,
            tooltip=(f"{caption} · {escape(str(chosen[f'{side}_name']))} "
                     f"· {chosen['rides']:,} passengers"),
        ).add_to(street_map)
        folium.Marker(
            [lat, lon],
            icon=folium.DivIcon(html=(
                '<div style="font:600 12px Arial;white-space:nowrap;'
                'color:#253143;text-shadow:0 1px 3px white;'
                'transform:translate(-35%,-29px)">'
                f'{caption} · {escape(str(chosen[f"{side}_name"]))[:44]}</div>'
            )),
        ).add_to(street_map)

    # The initial viewport fits all displayed endpoints with breathing space.
    if len(endpoints) >= 2:
        street_map.fit_bounds(
            [[min(p["latitude"] for p in endpoints), min(p["longitude"] for p in endpoints)],
             [max(p["latitude"] for p in endpoints), max(p["longitude"] for p in endpoints)]],
            padding=(48, 48), max_zoom=14,
        )
    folium.LayerControl(collapsed=True).add_to(street_map)
    _show_folium(street_map, _fallback_svg(
        "Most popular passenger journey",
        paths=[{"path": _curved_connection(
            float(r["origin_longitude"]), float(r["origin_latitude"]),
            float(r["destination_longitude"]), float(r["destination_latitude"])),
            "color": "#0e94a7" if r["rank"] == selected_rank else "#7389a4",
            "focused": r["rank"] == selected_rank} for r in displayed],
        markers=[{"latitude": float(chosen[f"{side}_latitude"]),
                  "longitude": float(chosen[f"{side}_longitude"]),
                  "label": f"{caption}: {chosen[f'{side}_name'][:30]}", "color": color}
                 for side, caption, color in [
                     ("origin", "START", "#257de0"),
                     ("destination", "END", "#f47230"),
                 ]],
    ), height=535)
    st.caption("Blue = boarding cluster · Orange = alighting cluster · "
               "Teal curve = selected journey. Curves connect cluster centers; "
               "they are not physical bus routes or road paths.")
    st.markdown(
        f"**#{chosen['rank']} {chosen['pickup_stop_name']} → "
        f"{chosen['dropoff_stop_name']} · {chosen['rides']:,} ride records**"
    )
    if is_shuttle:
        st.info(
            f"Suggested pickup: **{chosen['pickup_stop_name']}** (nearby stop {chosen['pickup_stop_id'] or 'unknown'}) "
            f"→ dropoff: **{chosen['dropoff_stop_name']}** (nearby stop {chosen['dropoff_stop_id'] or 'unknown'}). "
            f"Peak **{chosen['peak_window']}**, average **{chosen['average_weekday_peak_riders_per_hour']:.1f} "
            f"riders/hour**; demo estimate: **{chosen['suggested_departures_per_peak_hour']} "
            f"departures/hour** for {chosen['shuttle_capacity']}-seat shuttles. "
            "Demand-only screening; existing transit supply and vehicle capacity were not assessed."
        )
    else:
        st.caption(f"Pickup: {chosen['pickup_stop_name']} → "
                   f"dropoff: {chosen['dropoff_stop_name']} · "
                   "Nearest named stops are suggestions, not verified boarding positions")

    # Focused end-user presentation: real named stops, actual demand, and only
    # what matters to the question. Cluster IDs, GPS, and all-stop data are NOT
    # exposed in the passenger-facing table.
    display_count = max(1, min(10, int(spec.get("display_rows", 3)), len(routes)))
    if display_count > 1:
        if is_shuttle:
            items = [{
                "Boarding stop (nearby)": r["pickup_stop_name"],
                "Destination stop (nearby)": r["dropoff_stop_name"],
                "Busiest hour": r["peak_window"],
                "Avg. riders at peak": round(float(r["average_weekday_peak_riders_per_hour"]), 1),
                "Departures/hour (estimate)": r["suggested_departures_per_peak_hour"],
            } for r in routes[:display_count]]
            st.markdown(f"**Top {display_count} shuttle candidates**")
        else:
            items = [{
                "Boarding area (nearby stop)": r["pickup_stop_name"],
                "Destination area (nearby stop)": r["dropoff_stop_name"],
                "Recorded rides": r["rides"],
            } for r in routes[:display_count]]
            st.markdown(f"**Top {display_count} passenger journeys**")
        st.dataframe(pd.DataFrame(items), hide_index=True, use_container_width=True)
    if st.session_state.get("developer_mode", False):
        with st.expander("Technical cluster details · developer only", expanded=False):
            st.dataframe(pd.DataFrame([{
                "Cluster": c["id"],
                "Stop IDs": ", ".join(map(str, c["stop_ids"])),
                "Stop names": ", ".join(c["stop_names"]),
                "Boardings": c["boardings"],
                "Alightings": c["alightings"],
            } for c in clusters]), hide_index=True, use_container_width=True)

    if int(radius_m) != int(original["radius_m"]):
        st.caption("The map and tables were recalculated for the selected cluster diameter. "
                   "The chatbot's written summary refers to its original cluster diameter.")
    st.caption("Ride records with valid origin and destination coordinates; locations are geographically grouped.")



def _present_curated_table(df: pd.DataFrame, spec: dict) -> None:
    # Even old chart specs stored in a Streamlit session must not display every
    # technical column. All table rendering goes through the same safety limit.
    if spec.get("chart_type") == "curated_table":
        data = df.iloc[:10, :5]
        visible_count = len(data)
        available_count = spec.get("available_rows", visible_count)
    else:
        report = curate_table(df.columns.tolist(), list(df.itertuples(index=False, name=None)),
                              row_limit=5)
        data = pd.DataFrame(report["rows"], columns=report["columns"])
        visible_count = len(data)
        available_count = len(df)
    st.dataframe(data, hide_index=True, use_container_width=True)
    if available_count > visible_count:
        st.caption(f"Showing {visible_count} relevant results, not every database row.")


_RENDERERS = {
    "bar": _bar, "pie": _pie, "line": _line, "heatmap": _heatmap,
    "table": _present_curated_table, "curated_table": _present_curated_table,
    "map": _generic_map,
}


def render_chart(spec: dict, chart_key: str = "map") -> None:
    if spec.get("title"):
        st.markdown(f"**{spec['title']}**")
    chart_type = spec.get("chart_type", "table")
    try:
        if chart_type == "od_map":
            _od_map(spec, key_prefix=chart_key)
        else:
            df = _frame(spec)
            if df.empty:
                st.caption("No data to chart.")
                return
            _RENDERERS.get(chart_type, _RENDERERS["table"])(df, spec)
            if spec.get("truncated"):
                st.caption("Chart displays only the first 5,000 rows.")
    except Exception as err:
        st.warning(f"Could not render this {chart_type} visualization: {err}")
        if chart_type == "od_map":
            data = spec.get("analysis", {})
            rows = data.get("routes", [])[:3]
            if rows:
                st.dataframe(pd.DataFrame([{
                    "Boarding area": r.get("pickup_stop_name", "Unknown"),
                    "Destination": r.get("dropoff_stop_name", "Unknown"),
                    "Recorded rides": r.get("rides", 0),
                } for r in rows]), hide_index=True, use_container_width=True)
        else:
            try:
                _present_curated_table(_frame(spec), spec)
            except (TypeError, ValueError):
                st.info("Unable to display a safe summary table for this result.")


def render_charts(specs: list[dict], key_prefix: str = "") -> None:
    """Render stored chart specs with stable, unique Streamlit widget keys."""
    for i, spec in enumerate(specs):
        render_chart(spec, chart_key=f"{key_prefix or 'live'}-chart{i}")
