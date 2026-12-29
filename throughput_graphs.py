"""Throughput graphs: streamers, viewers, and coral+ streamer size per hour.

One self-contained script. Run it from the project folder:

    python throughput_graphs.py

It connects to the live history database (the same one desktop_ui.py
uses), runs both throughput queries, and displays two graphs using
matplotlib:

    GRAPH 1 - Streamers observed per hour (distinct streamers)
    GRAPH 2 - Average viewers per hour (mean viewer count)
    GRAPH 3 - Coral+ streamers' viewer sizes per hour (first consecutive hit)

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


def fetch_coral_plus_hourly(conn):
    """Return hourly viewer sizes for each streamer's first coral+ run hit.

    Consecutive means consecutive pulls in which the streamer qualifies. A
    later drop below coral+ breaks the run; a subsequent rise qualifies again.
    This is only a graph query and does not block or alter the monitor UI.
    """
    rows = conn.execute(
        """
        WITH ordered_pulls AS (
            SELECT id, source,
                   ROW_NUMBER() OVER (PARTITION BY source ORDER BY completed_at, id) AS pull_seq
            FROM pulls
            WHERE status = 'success'
        ),
        qualifying AS (
            SELECT o.id, o.source, o.room_id, o.observed_at, o.viewers,
                   p.pull_seq,
                   CASE WHEN EXISTS (
                       SELECT 1
                       FROM json_each(a.result_json) AS signal
                       WHERE signal.key IN ('level', 'velocity', 'acceleration', 'milestone')
                         AND COALESCE(json_extract(signal.value, '$.support'), 0) >= 20
                         AND COALESCE(json_extract(signal.value, '$.exceeding'), 0) >= 0
                         AND ((json_extract(signal.value, '$.support') + 1.0) /
                              (json_extract(signal.value, '$.exceeding') + 1.0)) >=
                             CASE WHEN signal.key = 'level' THEN 500 ELSE 1000 END
                         AND COALESCE(f.trend_vpm, 0) > 0
                   ) THEN 1 ELSE 0 END AS is_coral_plus
            FROM observations o
            JOIN ordered_pulls p ON p.id = o.pull_id
            JOIN assessments a ON a.observation_id = o.id
            JOIN features f ON f.observation_id = o.id
            WHERE o.observed_at IS NOT NULL
              AND o.viewers IS NOT NULL
              AND o.room_id IS NOT NULL
        ),
        flagged AS (
            SELECT q.*,
                   LAG(is_coral_plus) OVER (
                       PARTITION BY source, room_id ORDER BY pull_seq, observed_at, id
                   ) AS previous_is_coral_plus
            FROM qualifying q
        ),
        first_hits AS (
            SELECT id, observed_at, viewers
            FROM flagged
            WHERE is_coral_plus = 1
              AND (previous_is_coral_plus IS NULL OR previous_is_coral_plus = 0)
        )
        SELECT strftime('%Y-%m-%d %H:00:00', observed_at, 'unixepoch') AS hour,
               AVG(viewers) AS avg_viewers,
               COUNT(*) AS streamers
        FROM first_hits
        GROUP BY hour
        ORDER BY hour
        """
    ).fetchall()

    hours = [dt.datetime.strptime(row[0], "%Y-%m-%d %H:%M:%S") for row in rows]
    viewers = [row[1] for row in rows]
    counts = [row[2] for row in rows]
    return hours, viewers, counts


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
        coral_hours, coral_viewers, coral_counts = fetch_coral_plus_hourly(conn)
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

    # ---- Graph 3: Coral+ streamer sizes per hour ----
    fig3, ax3 = plt.subplots(figsize=(11, 5))
    if coral_hours:
        ax3.plot(coral_hours, coral_viewers, marker="D", linestyle="-",
                 color="#ff5c7a", linewidth=2)
        for x, y, count in zip(coral_hours, coral_viewers, coral_counts):
            ax3.annotate(f"{y:,.0f}\n(n={count})", (x, y),
                         textcoords="offset points", xytext=(0, 8),
                         ha="center", fontsize=7)
    else:
        ax3.text(0.5, 0.5, "No coral+ streams found", transform=ax3.transAxes,
                 ha="center", va="center")
    ax3.set_title("Coral+ Streams: Viewer Size by Hour", fontsize=14, fontweight="bold")
    ax3.set_xlabel("Hour")
    ax3.set_ylabel("Average viewers at first consecutive hit")
    ax3.grid(True, alpha=0.3)
    if coral_hours:
        ax3.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M"))
        ax3.xaxis.set_major_locator(mdates.HourLocator(interval=1))
    fig3.autofmt_xdate(rotation=30)
    fig3.tight_layout()

    print(f"Showing 3 graphs across {len(hours)} hours "
          f"({hours[0].strftime('%Y-%m-%d %H:%M')} -> {hours[-1].strftime('%Y-%m-%d %H:%M')}).")
    print("Close the graph windows to exit.")

    plt.show()
    return 0


if __name__ == "__main__":
    sys.exit(main())
