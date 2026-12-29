"""Throughput graphs: streamers per hour + average viewers per hour.

One self-contained script. Run it from the project folder:

    python throughput_graphs.py

It connects to the live history database (the same one desktop_ui.py
uses), runs both throughput queries, and displays two graphs using
matplotlib:

    GRAPH 1 - Streamers observed per hour (distinct streamers)
    GRAPH 2 - Average viewers per hour (mean viewer count)

Requirements:
    pip install matplotlib
    (tkinter is already present - it powers the desktop monitor)

Press Enter in the terminal after the graphs close to exit.
"""
import os
import sqlite3
import sys
from pathlib import Path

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
    import datetime as dt
except ImportError:
    print("matplotlib is not installed. Install it with:")
    print("    pip install matplotlib")
    sys.exit(1)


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


def main():
    db_path = database_path()
    if not db_path.exists():
        print(f"Database not found at:\n  {db_path}")
        print("Run the desktop monitor at least once so it creates history.sqlite3.")
        return 1

    print(f"Reading: {db_path}\n")

    conn = sqlite3.connect(str(db_path))
    try:
        hours, streamers, avg_viewers, obs_counts = fetch_hourly(conn)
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

    print(f"Showing 2 graphs across {len(hours)} hours "
          f"({hours[0].strftime('%Y-%m-%d %H:%M')} -> {hours[-1].strftime('%Y-%m-%d %H:%M')}).")
    print("Close the graph windows to exit.")

    plt.show()
    return 0


if __name__ == "__main__":
    sys.exit(main())
