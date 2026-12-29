"""Throughput graphs: streamers, viewers, and every rare anomaly datapoint.

One self-contained script. Run it from the project folder:

    python throughput_graphs.py

It connects to the live history database (the same one desktop_ui.py
uses), runs its queries, and displays three graphs using
matplotlib:

    GRAPH 1 - Streamers observed per hour (distinct streamers)
    GRAPH 2 - Average viewers per hour (mean viewer count)
    GRAPH 3 - Every rare anomaly datapoint, labelled in the UI's "1 in N"
              rarity format (filter: rarity score >= 1.0, i.e. 1 in 10 or rarer)

Requirements:
    pip install matplotlib
    (tkinter is already present - it powers the desktop monitor)

Press Enter in the terminal after the graphs close to exit.
"""
import os
import sqlite3
import sys
from pathlib import Path

import datetime as dt

# Reuse the UI script's rarity logic verbatim, so the graph's "1 in N" labels
# and its rare/anomaly filter can never drift from what desktop_ui.py shows.
# (desktop_ui imports tkinter, which is present wherever the monitor runs.)
from desktop_ui import rarity_score, rarity_text, rarity_band

# "Rare" threshold, taken straight from desktop_ui.rising_row_included():
# a row is rarity-rare when rarity_score is not None and >= 1.0.
RARE_SCORE_MIN = 1.0

# Signal order used by desktop_ui.best_rarity() (tie-break order).
SIGNAL_ORDER = ("level", "velocity", "acceleration", "milestone")

try:
    import matplotlib
    # Prefer the Tk backend so graphs open in an interactive window.
    # Fall back to matplotlib's default if TkAgg isn't available.
    try:
        matplotlib.use("TkAgg")
    except Exception:
        pass
    import matplotlib.pyplot as plt
    import matplotlib.dates as mdates
    from matplotlib.ticker import MaxNLocator
except ImportError:
    plt = mdates = MaxNLocator = None


def database_path():
    """Resolve the history.sqlite3 path exactly as desktop_ui.py does."""
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / "gotiktoklive" / "desktop" / "history.sqlite3"
    return Path.home() / "AppData" / "Local" / "gotiktoklive" / "desktop" / "history.sqlite3"


def fetch_hourly(conn):
    """Return (hours, streamers, avg_viewers, obs_count) per hour, sorted.

    hours       - list of datetime objects (hour buckets, local-ish/UTC)
    streamers   - distinct streamers observed in that hour
    avg_viewers - mean viewer count (NULL viewers ignored)
    obs_count   - number of viewer readings behind the average
    """
    # Hour bucket from epoch seconds. observed_at is epoch SECONDS.
    hour_expr = "strftime('%Y-%m-%d %H:00:00', observed_at, 'unixepoch')"

    # Graph 1: distinct streamers per hour.
    streamer_rows = conn.execute(
        f"""
        SELECT {hour_expr} AS hour,
               COUNT(DISTINCT source || ':' || room_id) AS streamers
        FROM observations
        WHERE observed_at IS NOT NULL
        GROUP BY hour
        ORDER BY hour
        """
    ).fetchall()

    # Graph 2: average viewers per hour.
    viewer_rows = conn.execute(
        f"""
        SELECT {hour_expr} AS hour,
               ROUND(AVG(viewers), 1) AS avg_viewers,
               COUNT(viewers) AS observations
        FROM observations
        WHERE observed_at IS NOT NULL
        GROUP BY hour
        ORDER BY hour
        """
    ).fetchall()

    # Merge into one ordered series keyed by hour string.
    merged = {}
    for hour, streamers in streamer_rows:
        merged.setdefault(hour, {"streamers": 0, "avg_viewers": None, "obs": 0})
        merged[hour]["streamers"] = streamers
    for hour, avg_viewers, obs in viewer_rows:
        merged.setdefault(hour, {"streamers": 0, "avg_viewers": None, "obs": 0})
        merged[hour]["avg_viewers"] = avg_viewers
        merged[hour]["obs"] = obs

    hours_dt = []
    streamers = []
    avg_viewers = []
    obs_counts = []
    for hour in sorted(merged):
        hours_dt.append(dt.datetime.strptime(hour, "%Y-%m-%d %H:%M:%S"))
        streamers.append(merged[hour]["streamers"])
        avg_viewers.append(merged[hour]["avg_viewers"])
        obs_counts.append(merged[hour]["obs"])

    return hours_dt, streamers, avg_viewers, obs_counts


def fetch_rare_anomalies(conn):
    """Return EVERY individual anomaly datapoint that fulfils the rare
    criteria, each labelled in the UI's "1 in N" rarity format.

    This replaces the previous coral+ query. That change averaged viewers into
    a single hourly point per streamer and filtered to "coral+" (odds >= 500/
    1000) - neither was asked for. Here we return ONE ROW PER OBSERVATION,
    every single datapoint, and we lean on desktop_ui.py for the rarity maths
    so the graph cannot drift from the UI:

      * the "1 in N" label  -> desktop_ui.rarity_text()
      * the colour          -> desktop_ui.rarity_band()
      * the "rare" filter   -> desktop_ui.rarity_score() >= RARE_SCORE_MIN,
        the same threshold desktop_ui.rising_row_included() uses for a
        rarity-rare row.

    For each observation we keep only its single rarest signal - the same pick
    desktop_ui.best_rarity() makes.

    Returns a list of dicts:
        observed_at (datetime), viewers, source, room_id, signal,
        support, exceeding, score, odds_text, band_color
    """
    rows = conn.execute(
        """
        SELECT o.id AS observation_id, o.observed_at, o.viewers,
               o.source, o.room_id,
               signal.key AS signal_key,
               CAST(COALESCE(json_extract(signal.value, '$.support'), 0) AS REAL) AS support,
               CAST(COALESCE(json_extract(signal.value, '$.exceeding'), 0) AS REAL) AS exceeding,
               COALESCE(f.trend_vpm, 0) AS trend_vpm
        FROM observations o
        JOIN pulls p ON p.id = o.pull_id AND p.status = 'success'
        JOIN assessments a ON a.observation_id = o.id
        JOIN features f ON f.observation_id = o.id
        CROSS JOIN json_each(a.result_json) AS signal
        WHERE signal.key IN ('level', 'velocity', 'acceleration', 'milestone')
          AND o.observed_at IS NOT NULL
          AND o.viewers IS NOT NULL
          AND o.room_id IS NOT NULL
        ORDER BY o.observed_at, o.id
        """
    ).fetchall()

    # Group the raw signal rows by observation, then let the UI script's own
    # rarity functions decide the rarest signal and whether it is "rare".
    by_obs = {}
    for (obs_id, observed_at, viewers, source, room_id, signal_key,
         support, exceeding, trend_vpm) in rows:
        bucket = by_obs.setdefault(obs_id, {
            "observed_at": observed_at,
            "viewers": viewers,
            "source": source,
            "room_id": room_id,
            "signals": [],
        })
        bucket["signals"].append({
            "signal": signal_key,
            "support": support,
            "exceeding": exceeding,
            "trend_vpm": trend_vpm,
        })

    points = []
    for obs in by_obs.values():
        best = None
        best_score = None
        # Visit signals in desktop_ui.best_rarity()'s fixed order so exact
        # ties resolve the same way the UI does.
        for s in sorted(obs["signals"],
                        key=lambda s: SIGNAL_ORDER.index(s["signal"])):
            score = rarity_score(s["support"], s["exceeding"])
            if score is None:
                continue  # below minimum support -> not a usable signal
            if best_score is None or score > best_score:
                best, best_score = s, score
        if best is None:
            continue  # no qualifying signal at all
        if best_score < RARE_SCORE_MIN:
            continue  # does not fulfil the rare criteria
        points.append({
            "observed_at": dt.datetime.utcfromtimestamp(obs["observed_at"]),
            "viewers": obs["viewers"],
            "source": obs["source"],
            "room_id": obs["room_id"],
            "signal": best["signal"],
            "support": best["support"],
            "exceeding": best["exceeding"],
            "score": best_score,
            "odds_text": rarity_text(best["support"], best["exceeding"]),
            "band_color": rarity_band(best["support"], best["exceeding"],
                                     best["trend_vpm"] > 0),
        })
    return points


def main():
    db_path = database_path()
    if not db_path.exists():
        print(f"Database not found at:\n  {db_path}")
        print("Run the desktop monitor at least once so it creates history.sqlite3.")
        return 1

    print(f"Reading: {db_path}\n")

    if plt is None:
        print("matplotlib is not installed. Install it with:")
        print("    pip install matplotlib")
        return 1

    conn = sqlite3.connect(str(db_path))
    try:
        hours, streamers, avg_viewers, obs_counts = fetch_hourly(conn)
        rare_points = fetch_rare_anomalies(conn)
    finally:
        conn.close()

    if not hours:
        print("No observations in the database yet. Run the monitor to collect data.")
        return 1

    # ---- Graph 1: Streamers per hour ----
    fig1, ax1 = plt.subplots(figsize=(11, 5))
    ax1.plot(hours, streamers, marker="o", linestyle="-", color="#2f7ddb", linewidth=2)
    ax1.set_title("Throughput: Streamers per hour", fontsize=14, fontweight="bold")
    ax1.set_xlabel("Hour")
    ax1.set_ylabel("Distinct streamers observed")
    ax1.grid(True, alpha=0.3)
    ax1.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M"))
    ax1.xaxis.set_major_locator(mdates.HourLocator(interval=1))
    fig1.autofmt_xdate(rotation=30)
    # Annotate each point with its value.
    for x, y in zip(hours, streamers):
        ax1.annotate(str(y), (x, y), textcoords="offset points",
                     xytext=(0, 8), ha="center", fontsize=8)
    ax1.yaxis.set_major_locator(MaxNLocator(integer=True))
    fig1.tight_layout()

    # ---- Graph 2: Average viewers per hour ----
    fig2, ax2 = plt.subplots(figsize=(11, 5))
    ax2.plot(hours, avg_viewers, marker="s", linestyle="-", color="#e08a1e", linewidth=2)
    ax2.set_title("Throughput: Average viewers per hour", fontsize=14, fontweight="bold")
    ax2.set_xlabel("Hour")
    ax2.set_ylabel("Average viewers")
    ax2.grid(True, alpha=0.3)
    ax2.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M"))
    ax2.xaxis.set_major_locator(mdates.HourLocator(interval=1))
    fig2.autofmt_xdate(rotation=30)
    for x, y, obs in zip(hours, avg_viewers, obs_counts):
        if y is not None:
            ax2.annotate(f"{y:g}\n(n={obs})", (x, y), textcoords="offset points",
                         xytext=(0, 8), ha="center", fontsize=7)
    fig2.tight_layout()

    # ---- Graph 3: Every rare anomaly datapoint, in the UI's 1-in-N rarity ----
    fig3, ax3 = plt.subplots(figsize=(11, 5))
    if rare_points:
        xs = [p["observed_at"] for p in rare_points]
        ys = [p["viewers"] for p in rare_points]
        colors = [p["band_color"] for p in rare_points]
        # One marker per datapoint (no averaging), coloured by the UI rarity band.
        ax3.scatter(xs, ys, c=colors, s=45, edgecolors="#1f2330",
                    linewidths=0.5, zorder=3)
        # Annotate EVERY single datapoint with its "1 in N" rarity label.
        for p in rare_points:
            ax3.annotate(p["odds_text"], (p["observed_at"], p["viewers"]),
                         textcoords="offset points", xytext=(0, 6),
                         ha="center", fontsize=6, color="#333333")
    else:
        ax3.text(0.5, 0.5, "No rare anomaly datapoints found",
                 transform=ax3.transAxes, ha="center", va="center")
    ax3.set_title("Rare anomaly datapoints: viewer size (1 in N rarity)",
                  fontsize=14, fontweight="bold")
    ax3.set_xlabel("Time observed")
    ax3.set_ylabel("Viewers")
    ax3.grid(True, alpha=0.3)
    if rare_points:
        ax3.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M"))
        ax3.xaxis.set_major_locator(mdates.HourLocator(interval=1))
    fig3.autofmt_xdate(rotation=30)
    fig3.tight_layout()

    print(f"Showing 3 graphs across {len(hours)} hours "
          f"({hours[0].strftime('%Y-%m-%d %H:%M')} -> {hours[-1].strftime('%Y-%m-%d %H:%M')}).")
    print(f"Rare anomaly datapoints (1 in 10 or rarer): {len(rare_points)}")
    print("Close the graph windows to exit.")

    plt.show()
    return 0


if __name__ == "__main__":
    sys.exit(main())
