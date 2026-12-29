#!/usr/bin/env python3
"""refresh_lab.py - isolated refresh/pull experiment harness.

Imports the refresh logic (BackendClient, HistoryStore and the helpers
they use) directly from desktop_ui, so the lab always runs the SAME code
as the main app. It runs configurable pull loops and prints a per-stage
timing breakdown for each pull, plus a summary at the end. This lets us
test how the refresh functions and run fast experiments to find speedups
(try different --max-pages, --iterations, --blacklist, --fresh-db, etc).

The lab reports the two derive speedups so you can A/B test them:
- Covering index (features_window_cover): reported at startup.
- Persistent _window_rows cache: report cache hits/misses per pull and
  in the summary. Use --no-cache to disable it and compare derive speed
  with vs without the cache.

Run:
    python refresh_lab.py --iterations 5 --max-pages 10
    python refresh_lab.py --iterations 10 --max-pages 5 --fresh-db
    python refresh_lab.py --source "TikTok" --max-pages 3
    python refresh_lab.py --db C:\\path\\to\\history.sqlite3 --clear
    python refresh_lab.py --use-main-db --iterations 3   # measure real DB
    python refresh_lab.py --use-main-db --no-cache --iterations 3  # A/B

No Tkinter window is opened - this is a pure console harness.
"""
import argparse
import os
import sqlite3
import statistics
import sys
import tempfile
import time
from pathlib import Path

# Import the refresh machinery from the main app. desktop_ui imports
# tkinter at module level, but only builds a GUI inside main() (guarded
# by __main__), so importing it here is safe on a machine with tkinter.
from desktop_ui import (
    SOURCE_BUZZCAST,
    SOURCE_TIKTOK,
    BackendClient,
    HistoryStore,
    app_data_directory,
    MAX_PAGES as DEFAULT_MAX_PAGES,
)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Isolated refresh/pull experiment harness.",
    )
    parser.add_argument(
        "--source",
        choices=[SOURCE_BUZZCAST, SOURCE_TIKTOK],
        default=SOURCE_BUZZCAST,
        help="Which source to pull (default: %(default)s)",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=int(DEFAULT_MAX_PAGES),
        help="Pages to request per pull (default: %(default)s)",
    )
    parser.add_argument(
        "--iterations",
        type=int,
        default=1,
        help="Number of pulls to run (default: %(default)s)",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=0.0,
        help="Seconds to wait between pulls (default: %(default)s)",
    )
    parser.add_argument(
        "--db",
        default=None,
        help="SQLite path. Defaults to a fresh temp DB each run.",
    )
    parser.add_argument(
        "--use-main-db",
        action="store_true",
        help="Use the main app history DB (app_data_directory/history.sqlite3) "
        "instead of a fresh temp DB.",
    )
    parser.add_argument(
        "--clear",
        action="store_true",
        help="Delete the DB before running (experiment isolation).",
    )
    parser.add_argument(
        "--blacklist",
        dest="blacklist",
        action="store_true",
        default=True,
        help="Apply title blacklist (BuzzCast only, default: on)",
    )
    parser.add_argument(
        "--no-blacklist",
        dest="blacklist",
        action="store_false",
        help="Skip the title blacklist filter.",
    )
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="Disable the persistent _window_rows cache (forces a DB scan "
        "every pull). Use for A/B timing against the cached default.",
    )
    parser.add_argument(
        "--base-url",
        default=None,
        help="Use an existing backend at this URL instead of building/starting "
        "one. (Also honours the GOTIKTOKLIVE_API env var.)",
    )
    parser.add_argument(
        "--both",
        action="store_true",
        help="Pull BuzzCast AND TikTok in parallel, each into its own "
        "database (history.sqlite3 + history_tiktok.sqlite3). Mirrors the "
        "main app. Reports both sources so you can confirm the parallel "
        "derive adds no slowdown (each source uses a separate SQLite file "
        "in WAL mode, so no lock contention).",
    )
    return parser.parse_args(argv)


def resolve_db_path(args):
    """Pick the SQLite path and optionally clear it before use."""
    if args.db:
        path = Path(args.db)
    elif args.use_main_db:
        path = app_data_directory() / "history.sqlite3"
    else:
        # Fresh temp DB per run: reproducible, isolated experiments.
        tmp = tempfile.NamedTemporaryFile(
            prefix="refresh_lab_", suffix=".sqlite3", delete=False
        )
        tmp.close()
        path = Path(tmp.name)
    if args.clear and path.exists():
        try:
            path.unlink()
        except OSError as error:
            print(f"[LAB] could not clear DB {path}: {error}", file=sys.stderr)
    return path


def report_index(db_path):
    """Report which features indexes exist (covering index check)."""
    try:
        conn = sqlite3.connect(str(db_path))
        indexes = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND name LIKE 'features%'"
            )
        ]
        conn.close()
    except sqlite3.Error as error:
        print(f"[LAB] could not read indexes: {error}", file=sys.stderr)
        return
    cover = "features_window_cover" in indexes
    print(f"[LAB] features indexes: {indexes}")
    if cover:
        print("[LAB] covering index (features_window_cover): present")
    else:
        print("[LAB] covering index (features_window_cover): MISSING - run once "
              "to apply the SCHEMA_V4 migration")


def run_pull(backend, history, source, max_pages, blacklist, index):
    """Run one full pull + derive cycle and return a timing record.

    Returns a dict with per-stage timings, counts, and cache stats.
    Mirrors the _pull_worker flow in desktop_ui but without the UI
    render stage.
    """
    record = {"iter": index}
    started = time.time()
    record["started"] = started

    # Snapshot cache counters before the pull so we can report deltas.
    hits_before = history._window_cache_hits
    misses_before = history._window_cache_misses

    # Stage 1: backend pull (HTTP request to the Go server).
    pull_start = time.time()
    data = None
    failure = None
    try:
        data = backend.pull(source, max_pages=max_pages)
    except Exception as error:  # noqa: BLE001 - report any failure
        failure = str(error)
    record["pull_s"] = time.time() - pull_start

    if failure is not None:
        record["failure"] = failure
        record["total_s"] = time.time() - started
        return record

    streams = data.get("streams") or []
    record["streams"] = len(streams)

    # Stage 2: history record_success + _derive (DB work).
    derive_start = time.time()
    report = history.record_success(
        source, data, started, blacklist=blacklist, max_pages=max_pages
    )
    record["derive_s"] = time.time() - derive_start
    record["rows"] = len(report["rows"]) if report else 0
    record["alerts"] = len(report["alerts"]) if report else 0

    # Cache stats for this pull (deltas since the snapshot).
    record["cache_hits"] = history._window_cache_hits - hits_before
    record["cache_misses"] = history._window_cache_misses - misses_before
    record["cache_entries"] = len(history._window_cache)

    record["total_s"] = time.time() - started
    return record


def print_record(record):
    if "failure" in record:
        print(
            f"[iter {record['iter']}] FAILED in {record['total_s']:.2f}s "
            f"- {record['failure'][:120]}",
            flush=True,
        )
        return
    print(
        f"[iter {record['iter']}] pull={record['pull_s']:.2f}s "
        f"derive={record['derive_s']:.2f}s "
        f"total={record['total_s']:.2f}s "
        f"streams={record['streams']} rows={record['rows']} "
        f"alerts={record['alerts']} "
        f"cache={record['cache_hits']}hit/{record['cache_misses']}miss",
        flush=True,
    )


def run_pull_both(backend, histories, max_pages, blacklist, index):
    """Pull both sources in parallel, each into its own HistoryStore.

    Mirrors the app: two worker threads, separate SQLite files (WAL
    mode), so the derive stages run concurrently with no lock
    contention. Returns a combined record with per-source detail.
    """
    import threading

    sources = (SOURCE_BUZZCAST, SOURCE_TIKTOK)
    results = {}

    def worker(source):
        history = histories[source]
        if history is None:
            results[source] = {
                "iter": index, "failure": "no history store for " + source,
                "total_s": 0.0,
            }
            return
        results[source] = run_pull(
            backend, history, source, max_pages, blacklist, index
        )

    threads = []
    for source in sources:
        t = threading.Thread(target=worker, args=(source,), daemon=True)
        threads.append(t)
        t.start()
    for t in threads:
        t.join()

    # Combine into one record for the summary.
    bc = results.get(SOURCE_BUZZCAST, {})
    tk = results.get(SOURCE_TIKTOK, {})
    combined = {
        "iter": index,
        "buzzcast": bc,
        "tiktok": tk,
        "wall_s": max(bc.get("total_s", 0), tk.get("total_s", 0)),
        "both_ok": all("failure" not in r for r in (bc, tk) if r),
    }
    return combined


def print_pull_both(record):
    bc = record.get("buzzcast", {})
    tk = record.get("tiktok", {})
    def line(tag, r):
        if "failure" in r:
            return f"    {tag}: FAILED - {r.get('failure', '')[:80]}"
        return (
            f"    {tag}: pull={r.get('pull_s', 0):.2f}s "
            f"derive={r.get('derive_s', 0):.2f}s "
            f"streams={r.get('streams', 0)} rows={r.get('rows', 0)} "
            f"alerts={r.get('alerts', 0)} "
            f"cache={r.get('cache_hits', 0)}hit/{r.get('cache_misses', 0)}miss"
        )
    print(f"[iter {record['iter']}] (parallel, wall={record['wall_s']:.2f}s)", flush=True)
    print(line("BuzzCast", bc), flush=True)
    print(line("TikTok ", tk), flush=True)


def print_summary(records, source, max_pages, blacklist, cache_on):
    successes = [r for r in records if "failure" not in r]
    failures = [r for r in records if "failure" in r]
    if not successes:
        print(f"\n[SUMMARY] all {len(records)} run(s) failed.")
        return

    def stat(key):
        values = [r[key] for r in successes]
        return (
            f"min={min(values):.2f} max={max(values):.2f} "
            f"mean={statistics.mean(values):.2f} med={statistics.median(values):.2f}"
        )

    print("\n[SUMMARY] " + "-" * 56)
    print(
        f"source={source} max_pages={max_pages} "
        f"blacklist={'on' if blacklist else 'off'} "
        f"cache={'on' if cache_on else 'off'}"
    )
    print(f"runs: {len(successes)} ok / {len(failures)} failed")
    print(f"backend pull : {stat('pull_s')}")
    print(f"history+derive: {stat('derive_s')}")
    print(f"total        : {stat('total_s')}")
    last_streams = successes[-1].get("streams", 0)
    last_rows = successes[-1].get("rows", 0)
    last_alerts = successes[-1].get("alerts", 0)
    print(
        f"last pull    : streams={last_streams} rows={last_rows} "
        f"alerts={last_alerts}"
    )
    total_hits = sum(r.get("cache_hits", 0) for r in successes)
    total_misses = sum(r.get("cache_misses", 0) for r in successes)
    print(
        f"window cache : {total_hits} hits / {total_misses} misses "
        f"(entries={successes[-1].get('cache_entries', 0)})"
    )
    print("-" * 63)


def _print_summary_both(records, max_pages, blacklist, cache_on):
    successes = [r for r in records if r.get("both_ok")]
    failures = [r for r in records if not r.get("both_ok")]
    print("\n[SUMMARY] " + "-" * 56)
    print(
        f"sources=BuzzCast+TikTok (parallel) max_pages={max_pages} "
        f"blacklist={'on' if blacklist else 'off'} "
        f"cache={'on' if cache_on else 'off'}"
    )
    print(f"runs: {len(successes)} ok / {len(failures)} failed")

    def stat(tag, key):
        vals = [r[tag].get(key, 0) for r in successes if tag in r]
        if not vals:
            return "n/a"
        return (
            f"min={min(vals):.2f} max={max(vals):.2f} "
            f"mean={statistics.mean(vals):.2f} med={statistics.median(vals):.2f}"
        )

    print(f"wall clock   : {stat('wall', 'wall_s')}")
    print(f"BuzzCast pull: {stat('buzzcast', 'pull_s')}")
    print(f"BuzzCast derive: {stat('buzzcast', 'derive_s')}")
    print(f"TikTok pull  : {stat('tiktok', 'pull_s')}")
    print(f"TikTok derive: {stat('tiktok', 'derive_s')}")

    last = successes[-1] if successes else {}
    bc = last.get("buzzcast", {})
    tk = last.get("tiktok", {})
    print(
        f"last pull    : BuzzCast streams={bc.get('streams',0)} rows={bc.get('rows',0)} "
        f"| TikTok streams={tk.get('streams',0)} rows={tk.get('rows',0)}"
    )
    bc_hits = sum(r.get("buzzcast", {}).get("cache_hits", 0) for r in successes)
    bc_miss = sum(r.get("buzzcast", {}).get("cache_misses", 0) for r in successes)
    tk_hits = sum(r.get("tiktok", {}).get("cache_hits", 0) for r in successes)
    tk_miss = sum(r.get("tiktok", {}).get("cache_misses", 0) for r in successes)
    print(f"BuzzCast cache: {bc_hits} hits / {bc_miss} misses")
    print(f"TikTok  cache: {tk_hits} hits / {tk_miss} misses")
    print("-" * 63)


def main(argv=None):
    args = parse_args(argv)
    if args.iterations < 1:
        print("--iterations must be >= 1", file=sys.stderr)
        return 2

    db_path = resolve_db_path(args)
    print(f"[LAB] db = {db_path}", flush=True)
    # Backend: either an existing URL or build+start the local Go server.
    backend = BackendClient(Path(__file__).resolve().parent)
    if args.base_url:
        os.environ["GOTIKTOKLIVE_API"] = args.base_url
    try:
        backend.connect()
    except Exception as error:  # noqa: BLE001
        print(f"[LAB] backend connect failed: {error}", file=sys.stderr)
        backend.close()
        return 1
    print(f"[LAB] backend = {backend.base_url}", flush=True)

    history = HistoryStore(db_path)
    # Report indexes AFTER construction - HistoryStore._migrate runs
    # the SCHEMA_V4 migration (covering index) on first connect.
    report_index(db_path)
    history.use_window_cache = not args.no_cache

    records = []
    try:
        if args.both:
            # Dual-source parallel mode: build a separate HistoryStore
            # per source, mirroring the main app.
            base_dir = app_data_directory()
            histories = {
                SOURCE_BUZZCAST: HistoryStore(base_dir / "history.sqlite3"),
                SOURCE_TIKTOK: HistoryStore(base_dir / "history_tiktok.sqlite3"),
            }
            for source, store in histories.items():
                store.use_window_cache = not args.no_cache
                report_index(base_dir / (
                    "history.sqlite3" if source == SOURCE_BUZZCAST
                    else "history_tiktok.sqlite3"
                ))
            print(
                f"[LAB] running {args.iterations} parallel pull(s), "
                f"sources=BuzzCast+TikTok, max_pages={args.max_pages}, "
                f"cache={'on' if not args.no_cache else 'off'}",
                flush=True,
            )
            for index in range(1, args.iterations + 1):
                record = run_pull_both(
                    backend, histories, args.max_pages, args.blacklist, index
                )
                records.append(record)
                print_pull_both(record)
                if index < args.iterations and args.interval > 0:
                    time.sleep(args.interval)
            _print_summary_both(records, args.max_pages, args.blacklist,
                               not args.no_cache)
        else:
            print(
                f"[LAB] running {args.iterations} pull(s), source={args.source}, "
                f"max_pages={args.max_pages}, cache={'on' if history.use_window_cache else 'off'}",
                flush=True,
            )
            for index in range(1, args.iterations + 1):
                record = run_pull(
                    backend,
                    history,
                    args.source,
                    args.max_pages,
                    args.blacklist,
                    index,
                )
                records.append(record)
                print_record(record)
                if index < args.iterations and args.interval > 0:
                    time.sleep(args.interval)
            print_summary(records, args.source, args.max_pages, args.blacklist,
                          history.use_window_cache)
    finally:
        backend.close()
    # Keep a temp DB around only if it was created for this run; the user
    # may want to inspect it. Mention it so it is not lost silently.
    if db_path.name.startswith("refresh_lab_"):
        print(f"[LAB] temp DB kept at: {db_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
