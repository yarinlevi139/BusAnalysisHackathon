"""Render the chart specs produced by the agent's visualize tool.

A spec is the dict appended to agent.CHART_LOG: chart_type, title, x, y, color, columns, rows.
Charts use Altair (bar, pie, line, heatmap, table) and pydeck (map), both of which ship with
Streamlit, so there is no extra dependency. Colours come from the data-viz skill's validated,
colourblind-safe palette (light mode).
"""
import altair as alt
import pandas as pd
import pydeck as pdk
import streamlit as st

# Validated categorical palette - assign in order, never cycled (dataviz skill, light mode).
CATEGORICAL = ["#257de0", "#f47230", "#00b894", "#f2a600",
               "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
# Single-hue blue ramp for sequential magnitude (heatmaps), light -> dark.
SEQUENTIAL = ["#cce3fd", "#9dc8f7", "#519ced", "#257de0", "#1b64be", "#0e3d7e"]
SURFACE = "#ffffff"
AXIS_INK = "#666666"
GRID = "#e7e7e7"

LAT_HINTS = ("lat", "latitude", "gps_lat", "gps_latitude")
LON_HINTS = ("lon", "lng", "long", "longitude", "gps_lon", "gps_longitude")


def _frame(spec: dict) -> pd.DataFrame:
    return pd.DataFrame(spec["rows"], columns=spec["columns"])


def _col(spec: dict, key: str, df: pd.DataFrame, fallback_index: int | None = None) -> str | None:
    """Resolve a column the model named; fall back to a positional column if it did not."""
    name = (spec.get(key) or "").strip()
    if name and name in df.columns:
        return name
    if fallback_index is not None and len(df.columns) > fallback_index:
        return df.columns[fallback_index]
    return None


def _guess(df: pd.DataFrame, hints: tuple[str, ...]) -> str | None:
    for column in df.columns:
        if column.lower() in hints:
            return column
    return None


def _style(chart: alt.Chart) -> alt.Chart:
    return (chart
            .configure_view(strokeWidth=0)
            .configure_axis(labelColor=AXIS_INK, titleColor=AXIS_INK,
                            gridColor=GRID, domainColor="#c2c2c2", tickColor="#c2c2c2")
            .configure_legend(labelColor=AXIS_INK, titleColor=AXIS_INK))


def _bar(df: pd.DataFrame, spec: dict) -> None:
    category = _col(spec, "x", df, 0)
    value = _col(spec, "y", df, 1)
    series = _col(spec, "color", df)
    color = (alt.Color(f"{series}:N", scale=alt.Scale(range=CATEGORICAL), title=series)
             if series else alt.value(CATEGORICAL[0]))
    chart = (alt.Chart(df).mark_bar(cornerRadius=4)
             .encode(y=alt.Y(f"{category}:N", sort="-x", title=None),
                     x=alt.X(f"{value}:Q", title=value),
                     color=color, tooltip=list(df.columns)))
    st.altair_chart(_style(chart), use_container_width=True)


def _pie(df: pd.DataFrame, spec: dict) -> None:
    label = _col(spec, "x", df, 0)
    value = _col(spec, "y", df, 1)
    chart = (alt.Chart(df).mark_arc(innerRadius=60, stroke=SURFACE, strokeWidth=2)
             .encode(theta=alt.Theta(f"{value}:Q", stack=True),
                     color=alt.Color(f"{label}:N", scale=alt.Scale(range=CATEGORICAL), title=label),
                     tooltip=list(df.columns)))
    st.altair_chart(_style(chart), use_container_width=True)


def _line(df: pd.DataFrame, spec: dict) -> None:
    x = _col(spec, "x", df, 0)
    y = _col(spec, "y", df, 1)
    series = _col(spec, "color", df)
    parsed = pd.to_datetime(df[x], errors="coerce")
    if parsed.notna().mean() > 0.8:  # mostly real timestamps -> temporal axis
        df = df.assign(**{x: parsed})
        x_enc = alt.X(f"{x}:T", title=None)
    else:
        x_enc = alt.X(f"{x}:O", title=x)
    color = (alt.Color(f"{series}:N", scale=alt.Scale(range=CATEGORICAL), title=series)
             if series else alt.value(CATEGORICAL[0]))
    chart = (alt.Chart(df).mark_line(point=True, strokeWidth=2)
             .encode(x=x_enc, y=alt.Y(f"{y}:Q", title=y), color=color, tooltip=list(df.columns)))
    st.altair_chart(_style(chart), use_container_width=True)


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
        st.warning("This map needs latitude and longitude columns. Showing the rows as a table instead.")
        _table(df, spec)
        return
    data = df.copy()
    data[lat] = pd.to_numeric(data[lat], errors="coerce")
    data[lon] = pd.to_numeric(data[lon], errors="coerce")
    data = data.dropna(subset=[lat, lon])
    if data.empty:
        st.warning("No valid coordinates to map. Showing the rows as a table instead.")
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
    view = pdk.ViewState(latitude=float(data[lat].mean()), longitude=float(data[lon].mean()), zoom=11)
    tooltip = {"text": "\n".join(f"{c}: {{{c}}}" for c in df.columns)}
    st.pydeck_chart(pdk.Deck(layers=[layer], initial_view_state=view, tooltip=tooltip))


_RENDERERS = {"bar": _bar, "pie": _pie, "line": _line, "heatmap": _heatmap, "map": _map, "table": _table}


def render_chart(spec: dict) -> None:
    """Render one chart spec, with its title. Falls back to a table on any rendering error."""
    df = _frame(spec)
    if df.empty:
        st.caption("No data to chart.")
        return
    if spec.get("title"):
        st.markdown(f"**{spec['title']}**")
    renderer = _RENDERERS.get(spec["chart_type"], _table)
    try:
        renderer(df, spec)
    except Exception as err:  # a bad spec should never crash the chat
        st.caption(f"Could not render this {spec['chart_type']} chart ({err}); showing the data instead.")
        st.dataframe(df, hide_index=True, use_container_width=True)
    if spec.get("truncated"):
        st.caption("Chart shows the first 5,000 rows.")


def render_charts(specs: list[dict], key_prefix: str = "") -> None:
    for spec in specs:
        render_chart(spec)
