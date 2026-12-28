import json
import os
import shutil
import socket
import sqlite3
import statistics
import subprocess
import threading
import time
import tkinter as tk
import urllib.error
import urllib.parse
import urllib.request
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, ttk


HIT_VIEWERS = 100
DEFAULT_REFRESH_SECONDS = 60
MIN_REFRESH_SECONDS = 30
SOURCE_TIKTOK = "TikTok"
SOURCE_BUZZCAST = "BuzzCast Latest"
VIEW_HOT = "Hot Now"
VIEW_RISING = "Rising / Early Breakout"
MAX_PAGES = "20"
MILESTONES = (100, 250, 500, 1000, 2500, 5000, 10000)
SESSION_GAP_SECONDS = 1800
SAME_START_GAP_SECONDS = 21600
COVERAGE_GAP_SECONDS = 600
FOLLOWUP_SECONDS = 1800
EARLY_AGE_SECONDS = 600
BASELINE_VERSION = 1
BASELINE_DAYS = 30
MIN_SUPPORT = 20
LIKELIHOOD_SUPPORT = 30
ALERT_COOLDOWN_SECONDS = 600
RISING_MIN_VPM = 10
RISING_MIN_GAIN = 30
ROCKET_MIN_VIEWERS = 50
PROVISIONAL_ROCKET_VIEWERS = 200
PROVISIONAL_ROCKET_AGE = 300
SCHEMA_V1 = """
CREATE TABLE pulls (
    id TEXT PRIMARY KEY, source TEXT NOT NULL, params_json TEXT NOT NULL,
    started_at REAL NOT NULL, completed_at REAL NOT NULL, status TEXT NOT NULL,
    error TEXT, response_meta_json TEXT, stream_count INTEGER
);
CREATE TABLE observations (
    id INTEGER PRIMARY KEY, pull_id TEXT NOT NULL REFERENCES pulls(id),
    observed_at REAL NOT NULL, source TEXT NOT NULL, room_id TEXT,
    creator_id TEXT, handle TEXT, display_name TEXT, nickname TEXT,
    reported_start REAL, viewers INTEGER, followers INTEGER,
    metrics_json TEXT, stream_json TEXT NOT NULL, room_json TEXT NOT NULL
);
CREATE TRIGGER observations_no_update BEFORE UPDATE ON observations
BEGIN SELECT RAISE(ABORT, 'raw observations are immutable'); END;
CREATE TRIGGER observations_no_delete BEFORE DELETE ON observations
BEGIN SELECT RAISE(ABORT, 'raw observations are immutable'); END;
CREATE TABLE sessions (
    id INTEGER PRIMARY KEY, source TEXT NOT NULL, room_id TEXT NOT NULL,
    reported_start REAL, first_seen REAL NOT NULL, last_seen REAL NOT NULL,
    last_valid_at REAL, peak_viewers INTEGER, status TEXT NOT NULL
);
CREATE INDEX sessions_room ON sessions(source, room_id, last_seen);
CREATE TABLE features (
    observation_id INTEGER PRIMARY KEY, session_id INTEGER NOT NULL, source TEXT NOT NULL,
    observed_at REAL NOT NULL, age REAL, first_seen_age REAL, viewers INTEGER,
    followers INTEGER, peak INTEGER, prev_gap REAL, delta_1m INTEGER, delta_3m INTEGER,
    delta_5m INTEGER, vpm_recent REAL, trend_vpm REAL, accel REAL, lifetime_vpm REAL,
    obs_count INTEGER, quality TEXT
);
CREATE INDEX features_age ON features(source, age, observed_at);
CREATE INDEX features_session ON features(session_id, observed_at);
CREATE TABLE milestones (
    session_id INTEGER NOT NULL, milestone INTEGER NOT NULL,
    below_observation_id INTEGER, above_observation_id INTEGER NOT NULL,
    below_age REAL, above_age REAL, below_at REAL, above_at REAL NOT NULL,
    PRIMARY KEY (session_id, milestone)
);
CREATE TABLE assessments (
    observation_id INTEGER PRIMARY KEY, baseline_version INTEGER NOT NULL, result_json TEXT NOT NULL
);
CREATE TABLE alerts (
    id INTEGER PRIMARY KEY, session_id INTEGER NOT NULL, observation_id INTEGER NOT NULL,
    alert_type TEXT NOT NULL, level INTEGER NOT NULL, reason TEXT NOT NULL,
    created_at REAL NOT NULL, age REAL, viewers INTEGER, metrics_json TEXT,
    support INTEGER, confidence TEXT NOT NULL, startup INTEGER NOT NULL,
    state TEXT NOT NULL, delivered_at REAL, outcome_json TEXT
);
CREATE INDEX alerts_session ON alerts(session_id);
CREATE TABLE alert_state (
    session_id INTEGER NOT NULL, alert_type TEXT NOT NULL, last_level INTEGER NOT NULL,
    last_at REAL NOT NULL, armed INTEGER NOT NULL, PRIMARY KEY (session_id, alert_type)
);
CREATE TABLE outcomes (
    session_id INTEGER PRIMARY KEY, status TEXT NOT NULL, result_json TEXT NOT NULL,
    computed_at REAL NOT NULL
);
CREATE TABLE followups (
    observation_id INTEGER PRIMARY KEY, session_id INTEGER NOT NULL,
    future_peak INTEGER NOT NULL, reached INTEGER NOT NULL, resolved_at REAL NOT NULL
);
"""
MIGRATIONS = (SCHEMA_V1,)


def duration_text(start_time, now=None):
    try:
        started = float(start_time)
    except (TypeError, ValueError):
        return "—"
    if started <= 0:
        return "—"
    if started > 1_000_000_000_000:
        started /= 1000
    seconds = max(0, int((time.time() if now is None else now) - started))
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}"


def viewer_band(viewers):
    if viewers >= 1000:
        return "top"
    if viewers >= 500:
        return "high"
    if viewers >= HIT_VIEWERS:
        return "hit"
    return "quiet"


def passes_follower_limit(followers, maximum):
    if maximum <= 0 or followers is None:
        return True
    return followers <= maximum


def room_viewers(room):
    try:
        return max(0, int(room.get("user_count") or 0))
    except (AttributeError, TypeError, ValueError):
        return 0


def room_followers(room):
    owner = room.get("owner") or {}
    follow_info = owner.get("follow_info") or {}
    try:
        value = follow_info.get("follower_count")
        return None if value is None else max(0, int(value))
    except (AttributeError, TypeError, ValueError):
        return None


def room_identifier(room, stream=None):
    stream = stream or {}
    return str(room.get("id_str") or room.get("id") or stream.get("rid") or "")


def stream_room(stream, source):
    if source != SOURCE_BUZZCAST:
        return stream.get("data") or {}

    follower_count = stream.get("follower_count")
    follow_info = {}
    if follower_count is not None:
        follow_info["follower_count"] = follower_count
    return {
        "id_str": str(stream.get("room_id") or ""),
        "user_count": stream.get("viewer_count"),
        "start_time": stream.get("start_time"),
        "share_url": stream.get("share_url"),
        "_source": SOURCE_BUZZCAST,
        "owner": {
            "display_id": stream.get("username") or "",
            "nickname": stream.get("nickname") or "",
            "follow_info": follow_info,
        },
    }


def live_url(handle):
    return f"https://www.tiktok.com/@{urllib.parse.quote(handle, safe='')}/live"


def visible_chrome_executable():
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    result = {"executable": None}
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    def inspect_window(hwnd, _parameter):
        if not user32.IsWindowVisible(hwnd):
            return True
        class_name = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, class_name, len(class_name))
        if not class_name.value.startswith("Chrome_WidgetWin_"):
            return True

        process_id = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(process_id))
        process = kernel32.OpenProcess(0x1000, False, process_id.value)
        if not process:
            return True
        try:
            executable = ctypes.create_unicode_buffer(32768)
            length = wintypes.DWORD(len(executable))
            if kernel32.QueryFullProcessImageNameW(process, 0, executable, ctypes.byref(length)):
                if Path(executable.value).name.lower() == "chrome.exe":
                    result["executable"] = executable.value
                    return False
        finally:
            kernel32.CloseHandle(process)
        return True

    user32.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.EnumWindows(callback_type(inspect_window), 0)
    return result["executable"]


def open_live_in_existing_chrome(handle):
    if not handle:
        raise ValueError("This stream has no creator handle to open.")
    open_url_in_existing_chrome(live_url(handle))


def open_url_in_existing_chrome(url):
    parsed = urllib.parse.urlsplit(url or "")
    allowed_hosts = {"www.tiktok.com", "www.buzzcast.com", "s.buzzcast.info"}
    if (
        parsed.scheme != "https"
        or parsed.netloc.lower() not in allowed_hosts
        or parsed.username
        or parsed.password
    ):
        raise ValueError("This stream has no trusted HTTPS link to open.")
    executable = visible_chrome_executable()
    if not executable:
        raise RuntimeError("Open a Chrome window first; no new window was launched.")
    subprocess.Popen(
        [executable, "--new-tab", url],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def find_go_executable():
    configured = os.environ.get("GOTIKTOKLIVE_GO")
    if configured and Path(configured).is_file():
        return configured
    discovered = shutil.which("go")
    if discovered:
        return discovered
    portable = Path(r"C:\tools\go\bin\go.exe")
    if portable.is_file():
        return str(portable)
    raise RuntimeError("Go was not found. Install Go or set GOTIKTOKLIVE_GO to go.exe.")


def app_data_directory():
    base = os.environ.get("LOCALAPPDATA")
    if base:
        directory = Path(base) / "gotiktoklive" / "desktop"
    else:
        directory = Path.home() / "AppData" / "Local" / "gotiktoklive" / "desktop"
    directory.mkdir(parents=True, exist_ok=True)
    return directory
def optional_int(value):
    try:
        return None if value is None or value == "" else max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return None
def epoch_seconds(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not 0 < number < float("inf"):
        return None
    return number / 1000 if number > 1_000_000_000_000 else number
def numeric_metrics(value, prefix=""):
    found = {}
    if isinstance(value, dict):
        for key, child in value.items():
            found.update(numeric_metrics(child, f"{prefix}.{key}" if prefix else str(key)))
    elif isinstance(value, (int, float)):
        found[prefix] = value
    return found
def median_slope(points):
    slopes = [
        (later[1] - earlier[1]) / (later[0] - earlier[0]) * 60
        for index, earlier in enumerate(points)
        for later in points[index + 1:]
        if later[0] - earlier[0] >= 10
    ]
    return statistics.median(slopes) if slopes else None
def percentile_rank(values, value):
    below = sum(item < value for item in values)
    equal = sum(item == value for item in values)
    return 100 * (below + 0.5 * equal) / len(values)
def confidence_label(support, widened=False):
    if support < MIN_SUPPORT:
        return "provisional"
    if widened or support < 50:
        return "low"
    return "moderate" if support < 200 else "well-supported"
def age_half_width(age):
    if age < 300:
        return 60
    if age < 900:
        return 150
    if age < 3600:
        return 450
    return age * 0.25
class HistoryStore:
    def __init__(self, path):
        self.path = str(path)
        self.seen_sources = set()
        self._migrate()
    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(self.path, timeout=15)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA synchronous=NORMAL")
            with connection:
                yield connection
        finally:
            connection.close()
    def _migrate(self):
        connection = sqlite3.connect(self.path, timeout=15)
        try:
            connection.execute("PRAGMA journal_mode=WAL")
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version > len(MIGRATIONS):
                raise RuntimeError("The history database was created by a newer version.")
            for index in range(version, len(MIGRATIONS)):
                connection.executescript(f"BEGIN;{MIGRATIONS[index]}PRAGMA user_version={index + 1};COMMIT;")
        finally:
            connection.close()
    def _insert_pull(self, db, source, started, completed, status, error=None, meta=None, count=None):
        pull_id = uuid.uuid4().hex
        db.execute(
            "INSERT INTO pulls VALUES (?,?,?,?,?,?,?,?,?)",
            (pull_id, source, json.dumps({"max_pages": MAX_PAGES}), started, completed, status,
             error, None if meta is None else json.dumps(meta, default=str), count),
        )
        return pull_id
    def record_failure(self, source, started, error):
        with self._connect() as db:
            self._insert_pull(db, source, started, time.time(), "failed", error=error)
    def record_success(self, source, data, started):
        completed = time.time()
        streams = data.get("streams") or []
        meta = {key: value for key, value in data.items() if key != "streams"}
        items = []
        with self._connect() as db:
            pull_id = self._insert_pull(db, source, started, completed, "success", meta=meta, count=len(streams))
            for stream in streams:
                room = stream_room(stream, source)
                owner = room.get("owner") or {}
                item = {
                    "room_id": room_identifier(room, stream) or None,
                    "reported_start": epoch_seconds(room.get("start_time")),
                    "viewers": optional_int(room.get("user_count")),
                    "followers": room_followers(room),
                    "handle": owner.get("display_id") or None,
                    "nickname": owner.get("nickname") or None,
                }
                creator_id = owner.get("id_str") or owner.get("id") or stream.get("user_id")
                cursor = db.execute(
                    "INSERT INTO observations VALUES (NULL,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (pull_id, completed, source, item["room_id"],
                     None if creator_id is None else str(creator_id), item["handle"],
                     owner.get("display_name") or stream.get("display_name"), item["nickname"],
                     item["reported_start"], item["viewers"], item["followers"],
                     json.dumps(numeric_metrics(stream)), json.dumps(stream, default=str),
                     json.dumps(room, default=str)),
                )
                item["observation_id"] = cursor.lastrowid
                items.append(item)
        return self._derive(source, items, completed)
    def _derive(self, source, items, now):
        startup = source not in self.seen_sources
        rows, alerts, cache, touched = {}, [], {}, set()
        with self._connect() as db:
            for item in items:
                if not item["room_id"] or item["room_id"] in rows:
                    continue
                session = self._session_for(db, source, item, now)
                features = self._features(db, source, session, item, now)
                self._milestones(db, session["id"], features)
                assessment = self._assess(db, source, features, cache)
                db.execute(
                    "INSERT INTO assessments VALUES (?,?,?)",
                    (item["observation_id"], BASELINE_VERSION, json.dumps(assessment)),
                )
                alerts.extend(self._alerts(db, features, assessment, item, startup))
                latest = db.execute(
                    "SELECT reason FROM alerts WHERE session_id=? ORDER BY id DESC LIMIT 1", (session["id"],)
                ).fetchone()
                rows[item["room_id"]] = {
                    "features": features,
                    "assessment": assessment,
                    "reason": latest["reason"] if latest else None,
                }
                touched.add(session["id"])
            for session in db.execute(
                "SELECT id, last_seen, status FROM sessions WHERE source=? AND status!='unknown' AND last_seen<?",
                (source, now),
            ).fetchall():
                status = "unknown" if now - session["last_seen"] > SESSION_GAP_SECONDS else "unobserved"
                db.execute("UPDATE sessions SET status=? WHERE id=?", (status, session["id"]))
                if status == "unknown":
                    touched.add(session["id"])
            for session_id in touched:
                self._outcomes(db, session_id, now)
            collected = db.execute(
                "SELECT COUNT(DISTINCT session_id) FROM features WHERE source=? AND age IS NOT NULL", (source,)
            ).fetchone()[0]
        self.seen_sources.add(source)
        calibration = (
            f"{source}: {collected:,} sessions collected. Percentiles need {MIN_SUPPORT}+ "
            "distinct sessions at a similar age."
        )
        return {"rows": rows, "alerts": alerts, "calibration": calibration}
    def _session_for(self, db, source, item, now):
        start = item["reported_start"]
        session = db.execute(
            "SELECT * FROM sessions WHERE source=? AND room_id=? ORDER BY last_seen DESC LIMIT 1",
            (source, item["room_id"]),
        ).fetchone()
        if session is not None:
            known = start is not None and session["reported_start"] is not None
            same_start = known and abs(start - session["reported_start"]) <= 120
            limit = SAME_START_GAP_SECONDS if same_start else SESSION_GAP_SECONDS
            if (known and not same_start) or now - session["last_seen"] > limit:
                session = None
        viewers = item["viewers"]
        valid_at = None if viewers is None else now
        if session is None:
            session_id = db.execute(
                "INSERT INTO sessions VALUES (NULL,?,?,?,?,?,?,?,'observed')",
                (source, item["room_id"], start, now, now, valid_at, viewers),
            ).lastrowid
        else:
            session_id = session["id"]
            peaks = [value for value in (session["peak_viewers"], viewers) if value is not None]
            db.execute(
                "UPDATE sessions SET reported_start=COALESCE(reported_start,?), last_seen=?, "
                "last_valid_at=COALESCE(?,last_valid_at), peak_viewers=?, status='observed' WHERE id=?",
                (start, now, valid_at, max(peaks) if peaks else None, session_id),
            )
        return db.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
    def _features(self, db, source, session, item, now):
        viewers = item["viewers"]
        start = session["reported_start"]
        age = now - start if start is not None and now >= start else None
        history = db.execute(
            "SELECT observed_at, viewers FROM features WHERE session_id=? AND viewers IS NOT NULL "
            "AND observed_at>=? ORDER BY observed_at",
            (session["id"], now - 900),
        ).fetchall()
        count = db.execute(
            "SELECT COUNT(*) FROM features WHERE session_id=? AND viewers IS NOT NULL", (session["id"],)
        ).fetchone()[0] + (viewers is not None)
        feature = {
            "observation_id": item["observation_id"], "session_id": session["id"], "source": source,
            "observed_at": now, "age": age, "first_seen_age": now - session["first_seen"],
            "viewers": viewers, "followers": item["followers"], "peak": session["peak_viewers"],
            "prev_gap": None, "delta_1m": None, "delta_3m": None, "delta_5m": None,
            "vpm_recent": None, "trend_vpm": None, "accel": None, "lifetime_vpm": None,
            "obs_count": count, "quality": "missing-viewers",
        }
        if viewers is not None:
            if history:
                previous = history[-1]
                gap = now - previous["observed_at"]
                feature["prev_gap"] = gap
                if 10 <= gap <= COVERAGE_GAP_SECONDS:
                    feature["vpm_recent"] = (viewers - previous["viewers"]) / gap * 60
            for name, window in (("delta_1m", 60), ("delta_3m", 180), ("delta_5m", 300)):
                near = [row for row in history if 0.5 * window <= now - row["observed_at"] <= 1.75 * window]
                if near:
                    reference = min(near, key=lambda row: abs(now - row["observed_at"] - window))
                    feature[name] = viewers - reference["viewers"]
            points = [(row["observed_at"], row["viewers"]) for row in history if now - row["observed_at"] <= 600]
            points.append((now, viewers))
            if len(points) >= 3:
                feature["trend_vpm"] = median_slope(points)
            if len(points) >= 5 and points[-1][0] - points[0][0] >= 120:
                middle = len(points) // 2
                early, late = points[:middle + 1], points[middle:]
                first, second = median_slope(early), median_slope(late)
                minutes = (points[-1][0] - points[0][0]) / 120
                if first is not None and second is not None and minutes > 0:
                    feature["accel"] = (second - first) / minutes
            if age is not None and age >= 30:
                feature["lifetime_vpm"] = viewers / (age / 60)
            feature["quality"] = "no-start-time" if age is None else "sparse" if count < 3 else "good"
        columns = ",".join(feature)
        marks = ",".join("?" for _ in feature)
        db.execute(f"INSERT INTO features ({columns}) VALUES ({marks})", tuple(feature.values()))
        return feature
    def _milestones(self, db, session_id, feature):
        viewers = feature["viewers"]
        if viewers is None:
            return
        for milestone in MILESTONES:
            if viewers < milestone:
                break
            below = db.execute(
                "SELECT observation_id, age, observed_at FROM features WHERE session_id=? AND viewers<? "
                "AND observed_at<? ORDER BY observed_at DESC LIMIT 1",
                (session_id, milestone, feature["observed_at"]),
            ).fetchone()
            db.execute(
                "INSERT OR IGNORE INTO milestones VALUES (?,?,?,?,?,?,?,?)",
                (session_id, milestone, below["observation_id"] if below else None,
                 feature["observation_id"], below["age"] if below else None, feature["age"],
                 below["observed_at"] if below else None, feature["observed_at"]),
            )
    def _window_rows(self, db, source, age, now, factor, cache):
        bucket = int(age // 30)
        key = (bucket, factor)
        if key not in cache:
            center = bucket * 30 + 15
            half = age_half_width(center) * factor
            low, high = max(0, center - half), center + half
            rows = db.execute(
                "SELECT session_id, age, viewers, followers, trend_vpm, accel FROM features "
                "WHERE source=? AND age BETWEEN ? AND ? AND observed_at<? AND observed_at>=?",
                (source, low, high, now, now - BASELINE_DAYS * 86400),
            ).fetchall()
            cache[key] = (rows, low, high)
        return cache[key]
    def _compare(self, db, feature, signal, cache, followers=None):
        value, age = feature[signal], feature["age"]
        if value is None or age is None:
            return None
        for factor in (1, 2, 4):
            rows, low, high = self._window_rows(
                db, feature["source"], age, feature["observed_at"], factor, cache
            )
            chosen = {}
            for row in rows:
                if row["session_id"] == feature["session_id"] or row[signal] is None:
                    continue
                if followers is not None and (
                    row["followers"] is None or not followers * 0.5 <= row["followers"] <= followers * 2 + 100
                ):
                    continue
                best = chosen.get(row["session_id"])
                if best is None or abs(row["age"] - age) < abs(best["age"] - age):
                    chosen[row["session_id"]] = row
            if len(chosen) >= MIN_SUPPORT:
                break
        values = [row[signal] for row in chosen.values()]
        result = {
            "version": BASELINE_VERSION, "window": [low, high], "support": len(values),
            "confidence": confidence_label(len(values), factor > 1),
            "percentile": None, "median": None, "mad": None,
        }
        if len(values) >= MIN_SUPPORT:
            middle = statistics.median(values)
            result["percentile"] = percentile_rank(values, value)
            result["median"] = middle
            result["mad"] = statistics.median(abs(item - middle) for item in values)
        return result
    def _milestone_rarity(self, db, feature):
        row = db.execute(
            "SELECT milestone, above_age FROM milestones WHERE session_id=? AND above_observation_id=? "
            "ORDER BY milestone DESC LIMIT 1",
            (feature["session_id"], feature["observation_id"]),
        ).fetchone()
        if row is None or row["above_age"] is None:
            return None
        age, now = row["above_age"], feature["observed_at"]
        eligible = (
            "SELECT session_id FROM features WHERE source=? AND age<=? AND observed_at<? "
            "AND observed_at>=? AND session_id!=? AND viewers IS NOT NULL"
        )
        values = (feature["source"], age, now, now - BASELINE_DAYS * 86400, feature["session_id"])
        support = db.execute(f"SELECT COUNT(DISTINCT session_id) FROM ({eligible})", values).fetchone()[0]
        percentile = None
        if support >= MIN_SUPPORT:
            reached = db.execute(
                f"SELECT COUNT(*) FROM milestones WHERE milestone=? AND above_age<=? AND above_at<? "
                f"AND session_id IN ({eligible})",
                (row["milestone"], age, now) + values,
            ).fetchone()[0]
            percentile = 100 * (1 - reached / support)
        return {
            "version": BASELINE_VERSION, "window": [0, age], "support": support,
            "confidence": confidence_label(support), "percentile": percentile,
            "milestone": row["milestone"],
        }
    def _likelihood(self, db, feature):
        viewers, age = feature["viewers"], feature["age"]
        if not viewers or age is None:
            return None
        half = age_half_width(age)
        rising = (feature["trend_vpm"] or 0) >= RISING_MIN_VPM
        rows = db.execute(
            "SELECT f.session_id, f.age, u.reached FROM features f JOIN followups u "
            "ON u.observation_id=f.observation_id WHERE f.source=? AND f.age BETWEEN ? AND ? "
            "AND f.viewers BETWEEN ? AND ? AND (COALESCE(f.trend_vpm,0)>=?)=? "
            "AND u.resolved_at<? AND f.session_id!=?",
            (feature["source"], max(0, age - half), age + half, viewers * 0.67, viewers * 1.5,
             RISING_MIN_VPM, int(rising), feature["observed_at"], feature["session_id"]),
        ).fetchall()
        chosen = {}
        for row in rows:
            best = chosen.get(row["session_id"])
            if best is None or abs(row["age"] - age) < abs(best["age"] - age):
                chosen[row["session_id"]] = row
        if len(chosen) < LIKELIHOOD_SUPPORT:
            return None
        return {"share": sum(row["reached"] for row in chosen.values()) / len(chosen), "support": len(chosen)}
    def _assess(self, db, source, feature, cache):
        breakout = None
        if feature["followers"] is not None:
            breakout = self._compare(db, feature, "viewers", cache, followers=feature["followers"])
        return {
            "level": self._compare(db, feature, "viewers", cache),
            "velocity": self._compare(db, feature, "trend_vpm", cache),
            "acceleration": self._compare(db, feature, "accel", cache),
            "milestone": self._milestone_rarity(db, feature),
            "follower_context": breakout,
            "likelihood": self._likelihood(db, feature),
        }
    def _alerts(self, db, feature, assessment, item, startup):
        viewers, age, trend = feature["viewers"], feature["age"], feature["trend_vpm"]
        if viewers is None:
            return []
        session_id, now = feature["session_id"], feature["observed_at"]
        if viewers < HIT_VIEWERS * 0.7:
            db.execute("UPDATE alert_state SET armed=1 WHERE session_id=? AND alert_type='Hot Now'", (session_id,))
        if trend is not None and trend < RISING_MIN_VPM / 2:
            db.execute("UPDATE alert_state SET armed=1 WHERE session_id=? AND alert_type='Rising Fast'", (session_id,))
        candidates = []
        if viewers >= HIT_VIEWERS:
            candidates.append(("Hot Now", f"{viewers:,} viewers (fixed threshold)", "provisional", None))
        if age is not None and age <= EARLY_AGE_SECONDS and viewers >= ROCKET_MIN_VIEWERS:
            signals = [("audience", assessment["level"]), ("milestone timing", assessment["milestone"])]
            supported = [(name, result) for name, result in signals if result and result["percentile"] is not None]
            unusual = [(name, result) for name, result in supported if result["percentile"] >= 97]
            if unusual:
                name, result = max(unusual, key=lambda entry: entry[1]["percentile"])
                candidates.append((
                    "Early Rocket", f"{name} P{result['percentile']:.0f} at {age / 60:.1f} min",
                    result["confidence"], result["support"],
                ))
            elif not supported and age <= PROVISIONAL_ROCKET_AGE and viewers >= PROVISIONAL_ROCKET_VIEWERS:
                candidates.append((
                    "Early Rocket", f"{viewers:,} viewers at {age / 60:.1f} min (fixed threshold)",
                    "provisional", None,
                ))
        gain = feature["delta_3m"] if feature["delta_3m"] is not None else feature["delta_5m"]
        if (trend is not None and trend >= RISING_MIN_VPM and gain is not None and gain >= RISING_MIN_GAIN
                and (feature["vpm_recent"] or 0) > 0):
            velocity = assessment["velocity"]
            reason = f"+{gain:,} viewers, trend {trend:,.0f}/min"
            if not velocity or velocity["percentile"] is None:
                candidates.append(("Rising Fast", reason + " (fixed threshold)", "provisional", None))
            elif velocity["percentile"] >= 90:
                candidates.append((
                    "Rising Fast", f"{reason}, P{velocity['percentile']:.0f} for age",
                    velocity["confidence"], velocity["support"],
                ))
        context = assessment["follower_context"]
        if viewers >= HIT_VIEWERS and context and context["percentile"] is not None and context["percentile"] >= 97:
            candidates.append((
                "Breakout", f"P{context['percentile']:.0f} for age among similar follower counts",
                context["confidence"], context["support"],
            ))
        level = max([mark for mark in MILESTONES if viewers >= mark], default=0)
        created = []
        for alert_type, reason, confidence, support in candidates:
            state = db.execute(
                "SELECT * FROM alert_state WHERE session_id=? AND alert_type=?", (session_id, alert_type)
            ).fetchone()
            if state is not None and level <= state["last_level"]:
                if not state["armed"] or now - state["last_at"] < ALERT_COOLDOWN_SECONDS:
                    continue
            db.execute(
                "INSERT OR REPLACE INTO alert_state VALUES (?,?,?,?,0)", (session_id, alert_type, level, now)
            )
            alert_id = db.execute(
                "INSERT INTO alerts VALUES (NULL,?,?,?,?,?,?,?,?,?,?,?,?,'new',NULL,NULL)",
                (session_id, feature["observation_id"], alert_type, level, reason, now, age, viewers,
                 json.dumps({"features": feature, "assessment": assessment}), support, confidence, int(startup)),
            ).lastrowid
            created.append({
                "id": alert_id, "type": alert_type, "reason": reason, "confidence": confidence,
                "startup": startup, "followers": item["followers"], "viewers": viewers,
                "creator": item["handle"] or item["nickname"] or "LIVE",
            })
        return created
    def _outcomes(self, db, session_id, now):
        session = db.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
        rows = db.execute(
            "SELECT observation_id, observed_at, age, viewers FROM features "
            "WHERE session_id=? AND viewers IS NOT NULL ORDER BY observed_at",
            (session_id,),
        ).fetchall()
        if not rows:
            return
        times = [row["observed_at"] for row in rows]
        covered = times[:]
        for index in range(len(rows) - 2, -1, -1):
            if times[index + 1] - times[index] <= COVERAGE_GAP_SECONDS:
                covered[index] = covered[index + 1]
        def window_peak(index, seconds):
            end = times[index] + seconds
            later = [row["viewers"] for row in rows[index + 1:] if row["observed_at"] <= end]
            return max(later, default=rows[index]["viewers"])
        peak_index = max(range(len(rows)), key=lambda index: rows[index]["viewers"])
        peak = rows[peak_index]["viewers"]
        followed = covered[0] - times[0] >= FOLLOWUP_SECONDS
        status = "complete" if followed else "unknown" if session["status"] == "unknown" else "pending"
        early = None
        if any(row["age"] is not None and row["age"] <= 1800 and row["viewers"] >= 500 for row in rows):
            early = True
        elif rows[0]["age"] is not None and rows[0]["age"] <= EARLY_AGE_SECONDS:
            if rows[0]["age"] + covered[0] - times[0] >= 1800:
                early = False
        cooled = next((row for row in rows[peak_index + 1:] if row["viewers"] <= peak / 2), None)
        result = {
            "peak": peak,
            "viewer_gain": peak - rows[0]["viewers"],
            "seconds_to_peak": times[peak_index] - times[0],
            "reached_500_in_first_30m": early,
            "seconds_to_half_after_peak": cooled["observed_at"] - times[peak_index] if cooled else None,
            "last_to_peak_ratio": rows[-1]["viewers"] / peak if peak else None,
        }
        db.execute(
            "INSERT OR REPLACE INTO outcomes VALUES (?,?,?,?)", (session_id, status, json.dumps(result), now)
        )
        resolved = {
            row[0] for row in db.execute("SELECT observation_id FROM followups WHERE session_id=?", (session_id,))
        }
        for index, row in enumerate(rows):
            if row["observation_id"] in resolved or covered[index] - times[index] < FOLLOWUP_SECONDS:
                continue
            future = window_peak(index, FOLLOWUP_SECONDS)
            reached = future >= max(row["viewers"] * 2, row["viewers"] + 100)
            db.execute(
                "INSERT INTO followups VALUES (?,?,?,?,?)",
                (row["observation_id"], session_id, future, int(reached), now),
            )
        positions = {row["observation_id"]: index for index, row in enumerate(rows)}
        for alert in db.execute("SELECT id, observation_id FROM alerts WHERE session_id=?", (session_id,)).fetchall():
            index = positions.get(alert["observation_id"])
            if index is None:
                continue
            later = rows[index:]
            best = max(later, key=lambda row: row["viewers"])
            horizons = {
                str(seconds): window_peak(index, seconds) if covered[index] - times[index] >= seconds else None
                for seconds in (300, 900, FOLLOWUP_SECONDS)
            }
            outcome = {
                "observed_future_peak": best["viewers"],
                "future_gain": best["viewers"] - rows[index]["viewers"],
                "seconds_to_peak": best["observed_at"] - times[index],
                "horizon_peaks": horizons,
                "future_milestones": [
                    mark for mark in MILESTONES if rows[index]["viewers"] < mark <= best["viewers"]
                ],
            }
            db.execute("UPDATE alerts SET outcome_json=? WHERE id=?", (json.dumps(outcome), alert["id"]))
    def alert_history(self, limit=200):
        with self._connect() as db:
            return [dict(row) for row in db.execute(
                "SELECT a.*, o.handle, o.nickname, o.source, o.room_json FROM alerts a "
                "JOIN observations o ON o.id=a.observation_id ORDER BY a.id DESC LIMIT ?",
                (limit,),
            )]
    def set_alert_state(self, alert_id, state):
        with self._connect() as db:
            db.execute("UPDATE alerts SET state=? WHERE id=?", (state, alert_id))
    def mark_delivered(self, alert_ids):
        with self._connect() as db:
            db.executemany(
                "UPDATE alerts SET delivered_at=? WHERE id=?", [(time.time(), item) for item in alert_ids]
            )
    def evaluation_summary(self):
        with self._connect() as db:
            alerts = db.execute(
                "SELECT alert_type, age, viewers, outcome_json FROM alerts WHERE startup=0"
            ).fetchall()
            pulls = db.execute(
                "SELECT source, completed_at FROM pulls WHERE status='success' ORDER BY source, completed_at"
            ).fetchall()
            eventual = db.execute(
                "SELECT m.session_id, m.above_at FROM milestones m JOIN outcomes o ON o.session_id=m.session_id "
                "WHERE m.milestone=500 AND m.below_at IS NOT NULL AND o.status='complete'"
            ).fetchall()
            covered = sum(
                db.execute(
                    "SELECT 1 FROM alerts WHERE session_id=? AND startup=0 AND alert_type!='Hot Now' "
                    "AND created_at<? LIMIT 1",
                    (row["session_id"], row["above_at"]),
                ).fetchone() is not None
                for row in eventual
            )
        hours = sum(
            later["completed_at"] - earlier["completed_at"]
            for earlier, later in zip(pulls, pulls[1:])
            if earlier["source"] == later["source"]
            and later["completed_at"] - earlier["completed_at"] <= COVERAGE_GAP_SECONDS
        ) / 3600
        groups = {}
        for alert in alerts:
            early = alert["age"] is not None and alert["age"] <= EARLY_AGE_SECONDS
            groups.setdefault((alert["alert_type"], "early" if early else "established/unknown"), []).append(alert)
        lines = []
        for (alert_type, stage), group in sorted(groups.items()):
            known = []
            for alert in group:
                outcome = json.loads(alert["outcome_json"] or "{}")
                future = (outcome.get("horizon_peaks") or {}).get(str(FOLLOWUP_SECONDS))
                if future is not None:
                    known.append((alert["viewers"], future, outcome))
            text = f"{alert_type} ({stage}): {len(group)} alerts, {len(known)} followed 30m"
            if known:
                worthwhile = sum(future >= max(now * 2, now + 100) for now, future, _ in known)
                lead = statistics.median(item[2]["seconds_to_peak"] for item in known) / 60
                gain = statistics.median(future - now for now, future, _ in known)
                text += f", {worthwhile / len(known):.0%} worthwhile, lead {lead:.0f}m, gain {gain:,.0f}"
            lines.append(text)
        if hours > 0:
            lines.append(f"Alerts per observed hour: {len(alerts) / hours:.1f}")
        if eventual:
            lines.append(f"Early coverage of 500+ breakouts: {covered}/{len(eventual)}")
        return "\n".join(lines) or "Not enough history to evaluate alerts yet."


class BackendClient:
    def __init__(self, module_root):
        self.module_root = Path(module_root)
        self.base_url = None
        self.process = None
        self.binary_path = None
        self.log_path = None
        self.log_file = None
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def connect(self):
        existing = os.environ.get("GOTIKTOKLIVE_API", "http://127.0.0.1:8080").rstrip("/")
        if self._is_ready(existing):
            self.base_url = existing
            return

        go = find_go_executable()
        directory = app_data_directory()
        self.binary_path = directory / f"gotiktoklive-ui-{os.getpid()}.exe"
        build = subprocess.run(
            [go, "build", "-o", str(self.binary_path), "./cmd/ui"],
            cwd=str(self.module_root),
            capture_output=True,
            text=True,
            timeout=180,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if build.returncode != 0:
            output = (build.stdout + "\n" + build.stderr).strip()
            raise RuntimeError("Could not build the local Go feed service:\n" + output[-5000:])

        self.log_path = directory / f"desktop-backend-{os.getpid()}.log"
        self.log_file = self.log_path.open("w", encoding="utf-8")
        self.base_url = self._start_backend()

    def _start_backend(self):
        last_error = "The local feed service did not become ready."
        for _ in range(4):
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
                listener.bind(("127.0.0.1", 0))
                port = listener.getsockname()[1]
            address = f"127.0.0.1:{port}"
            self.process = subprocess.Popen(
                [str(self.binary_path), "-listen", address],
                cwd=str(self.module_root),
                stdin=subprocess.DEVNULL,
                stdout=self.log_file,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            base_url = f"http://{address}"
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline:
                if self.process.poll() is not None:
                    last_error = self._read_startup_error()
                    break
                if self._is_ready(base_url):
                    return base_url
                time.sleep(0.25)
            else:
                last_error = self._read_startup_error()
            self._stop_process()
            if "listen tcp" not in last_error.lower():
                break
        raise RuntimeError("Could not start the local feed service:\n" + last_error)

    def _is_ready(self, base_url):
        try:
            data = self._request(base_url, "/api/state", method="GET", timeout=1)
            if not isinstance(data, dict) or not isinstance(data.get("tracked"), list) or not isinstance(data.get("blocked"), list):
                return False
            capabilities = self._request(base_url, "/api/capabilities", method="GET", timeout=1)
            return isinstance(capabilities, dict) and capabilities.get("buzzcast_latest") is True
        except (OSError, ValueError, urllib.error.URLError, TimeoutError):
            return False

    def _request(self, base_url, path, method="GET", body=None, timeout=60):
        payload = None if body is None else json.dumps(body).encode("utf-8")
        request = urllib.request.Request(
            base_url + path,
            data=payload,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        with self.opener.open(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))

    def pull(self, source=SOURCE_TIKTOK):
        query = urllib.parse.urlencode({"max_pages": MAX_PAGES})
        path = "/api/buzzcast/pull" if source == SOURCE_BUZZCAST else "/api/pull"
        return self._request(self.base_url, path + "?" + query, method="POST", body={}, timeout=180)

    def _read_startup_error(self):
        if self.log_file:
            self.log_file.flush()
        if not self.log_path or not self.log_path.exists():
            return "No backend log was produced."
        try:
            lines = self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            return "\n".join(lines[-20:]) or "The backend exited without an error message."
        except OSError as error:
            return f"Could not read the backend log: {error}"

    def _stop_process(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
        self.process = None

    def close(self):
        self._stop_process()
        if self.log_file:
            self.log_file.close()
            self.log_file = None
        if self.log_path and self.log_path.exists():
            try:
                self.log_path.unlink()
            except OSError:
                pass
        if self.binary_path and self.binary_path.exists():
            try:
                self.binary_path.unlink()
            except OSError:
                pass


class DesktopMonitor:
    def __init__(self, root):
        self.root = root
        self.module_root = Path(__file__).resolve().parent
        self.backend = None
        self.closed = False
        self.pull_in_progress = False
        self.auto_refresh_after = None
        self.streams = []
        self.visible_rooms = {}
        self.hit_notified = set()
        self.source_var = tk.StringVar(value=SOURCE_TIKTOK)
        self.current_source = SOURCE_TIKTOK
        self.topmost_var = tk.BooleanVar(value=True)
        self.auto_refresh_var = tk.BooleanVar(value=True)
        self.max_followers_var = tk.StringVar(value="0")
        self.refresh_seconds_var = tk.StringVar(value=str(DEFAULT_REFRESH_SECONDS))
        self.view_var = tk.StringVar(value=VIEW_HOT)
        self.rows = {}
        self.last_success_at = None
        self.history_window = None
        self.history_error = None
        try:
            self.history = HistoryStore(app_data_directory() / "history.sqlite3")
        except (OSError, RuntimeError, sqlite3.Error) as error:
            self.history = None
            self.history_error = str(error)

        root.title("LIVE Monitor")
        root.geometry("440x820")
        root.minsize(360, 520)
        root.attributes("-topmost", True)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self._configure_style()
        self._build_widgets()
        self.max_followers_var.trace_add("write", lambda *_: self.render_streams())
        threading.Thread(target=self._connect_backend, daemon=True).start()
        self.root.after(1000, self.update_durations)

    def _configure_style(self):
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("TFrame", background="#101116")
        style.configure("TLabel", background="#101116", foreground="#e7e7ec")
        style.configure("TCheckbutton", background="#101116", foreground="#e7e7ec")
        style.configure("TButton", padding=(8, 5))
        style.configure(
            "Treeview",
            background="#191a21",
            fieldbackground="#191a21",
            foreground="#f3f4f6",
            rowheight=27,
            borderwidth=0,
        )
        style.configure(
            "Treeview.Heading",
            background="#292a33",
            foreground="#f3f4f6",
            font=("Segoe UI", 9, "bold"),
        )
        style.map("Treeview", background=[("selected", "#414250")])

    def _build_widgets(self):
        outer = ttk.Frame(self.root, padding=10)
        outer.pack(fill="both", expand=True)

        header = ttk.Frame(outer)
        header.pack(fill="x")
        ttk.Label(header, text="LIVE Monitor", font=("Segoe UI", 15, "bold")).pack(side="left")
        ttk.Checkbutton(
            header,
            text="Always on top",
            variable=self.topmost_var,
            command=self.set_topmost,
        ).pack(side="right")

        source_row = ttk.Frame(outer)
        source_row.pack(fill="x", pady=(10, 0))
        ttk.Label(source_row, text="Feed").pack(side="left")
        self.source_combo = ttk.Combobox(
            source_row,
            textvariable=self.source_var,
            values=(SOURCE_TIKTOK, SOURCE_BUZZCAST),
            state="readonly",
            width=20,
        )
        self.source_combo.pack(side="left", padx=(8, 0))
        self.source_combo.bind("<<ComboboxSelected>>", self.provider_changed)
        view_row = ttk.Frame(outer)
        view_row.pack(fill="x", pady=(6, 0))
        ttk.Label(view_row, text="View").pack(side="left")
        view_combo = ttk.Combobox(
            view_row, textvariable=self.view_var, values=(VIEW_HOT, VIEW_RISING), state="readonly", width=22
        )
        view_combo.pack(side="left", padx=(8, 0))
        view_combo.bind("<<ComboboxSelected>>", lambda _event: self.render_streams())
        ttk.Button(view_row, text="Alerts", command=self.show_alert_history).pack(side="right")

        controls = ttk.Frame(outer)
        controls.pack(fill="x", pady=(6, 6))
        ttk.Label(controls, text="Max followers (0 = all)").grid(row=0, column=0, sticky="w")
        ttk.Entry(controls, textvariable=self.max_followers_var, width=9).grid(row=0, column=1, padx=(6, 12))
        ttk.Label(controls, text="Refresh seconds").grid(row=0, column=2, sticky="w")
        refresh_entry = ttk.Entry(controls, textvariable=self.refresh_seconds_var, width=7)
        refresh_entry.grid(row=0, column=3, padx=(6, 0))
        refresh_entry.bind("<Return>", lambda _event: self.schedule_auto_refresh())
        refresh_entry.bind("<FocusOut>", lambda _event: self.schedule_auto_refresh())
        ttk.Checkbutton(
            controls,
            text="Auto",
            variable=self.auto_refresh_var,
            command=self.schedule_auto_refresh,
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(7, 0))
        self.pull_button = ttk.Button(controls, text="Pull now", command=self.pull_now, state="disabled")
        self.pull_button.grid(row=1, column=2, columnspan=2, sticky="e", pady=(7, 0))
        controls.columnconfigure(2, weight=1)

        self.hit_label = ttk.Label(
            outer,
            text="HIT ALERTS: 100+ viewers",
            foreground="#ff758d",
            font=("Segoe UI", 9, "bold"),
        )
        self.hit_label.pack(fill="x", pady=(4, 6))

        table_frame = ttk.Frame(outer)
        table_frame.pack(fill="both", expand=True)
        columns = ("creator", "viewers", "duration", "followers", "change", "vpm", "rarity")
        self.tree = ttk.Treeview(table_frame, columns=columns, show="headings", selectmode="browse")
        self.tree.heading("creator", text="LIVE")
        self.tree.heading("viewers", text="VIEWERS")
        self.tree.heading("duration", text="DURATION")
        self.tree.heading("followers", text="FOLLOWERS")
        self.tree.column("creator", width=116, minwidth=85, anchor="w", stretch=True)
        self.tree.column("viewers", width=70, minwidth=58, anchor="e", stretch=False)
        self.tree.column("duration", width=84, minwidth=75, anchor="center", stretch=False)
        self.tree.column("followers", width=86, minwidth=68, anchor="e", stretch=False)
        for name, title, width in (("change", "CHANGE", 58), ("vpm", "PER MIN", 58), ("rarity", "RARITY", 54)):
            self.tree.heading(name, text=title)
            self.tree.column(name, width=width, minwidth=48, anchor="e", stretch=False)
        self.tree.configure(displaycolumns=("creator", "viewers", "duration", "followers"))
        self.tree.tag_configure("quiet", foreground="#b7bac4")
        self.tree.tag_configure("hit", foreground="#53c8ff")
        self.tree.tag_configure("high", foreground="#ffc857")
        self.tree.tag_configure("top", foreground="#ff718a")
        self.tree.bind("<Double-1>", self.open_selected_stream)
        self.tree.bind("<<TreeviewSelect>>", self.show_details)
        scrollbar = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        self.detail_label = ttk.Label(outer, text="Select a stream for evidence.", wraplength=410)
        self.detail_label.pack(fill="x", pady=(6, 0))
        self.calibration_label = ttk.Label(
            outer, text="Calibration: provisional (collecting history).", wraplength=410
        )
        self.calibration_label.pack(fill="x", pady=(4, 0))
        self.stale_label = ttk.Label(outer, text="No data yet.", wraplength=410)
        self.stale_label.pack(fill="x")
        self.status_label = ttk.Label(outer, text="Starting local feed service…", wraplength=410)
        self.status_label.pack(fill="x", pady=(8, 0))

    def _connect_backend(self):
        client = BackendClient(self.module_root)
        try:
            client.connect()
        except Exception as error:
            client.close()
            try:
                self.root.after(0, self.show_startup_error, str(error))
            except tk.TclError:
                client.close()
            return
        if self.closed:
            client.close()
            return
        try:
            self.root.after(0, self.backend_ready, client)
        except tk.TclError:
            client.close()

    def backend_ready(self, client):
        if self.closed:
            client.close()
            return
        self.backend = client
        self.pull_button.configure(state="normal")
        self.status_label.configure(text="Connected. Pulling LIVE streams…")
        self.pull_now()

    def show_startup_error(self, message):
        if self.closed:
            return
        self.status_label.configure(text="Could not connect to the LIVE feed service.")
        messagebox.showerror("LIVE Monitor", message, parent=self.root)

    def set_topmost(self):
        self.root.attributes("-topmost", bool(self.topmost_var.get()))

    def pull_now(self):
        if self.backend is None or self.pull_in_progress:
            return
        source = self.source_var.get()
        self.pull_in_progress = True
        self.pull_button.configure(state="disabled")
        self.source_combo.configure(state="disabled")
        self.status_label.configure(text=f"Refreshing {source} streams…")
        threading.Thread(target=self._pull_worker, args=(source,), daemon=True).start()

    def _pull_worker(self, source):
        started = time.time()
        data, failure, report = None, None, None
        try:
            data = self.backend.pull(source)
        except Exception as error:
            failure = str(error)
        if self.history:
            try:
                if failure is None:
                    report = self.history.record_success(source, data, started)
                else:
                    self.history.record_failure(source, started, failure)
                self.history_error = None
            except Exception as error:
                self.history_error = str(error)
        try:
            self.root.after(0, self.apply_pull_result, data, failure, source, report)
        except (tk.TclError, RuntimeError):
            pass
    def apply_pull_result(self, data, error, source=None, report=None):
        if self.closed:
            return
        self.pull_in_progress = False
        self.pull_button.configure(state="normal")
        self.source_combo.configure(state="readonly")
        source = source or self.source_var.get()
        if error:
            retained = f" Showing retained {self.current_source} data." if self.streams else ""
            self.status_label.configure(text=f"{source} refresh failed: {error}{retained}")
            self.schedule_auto_refresh()
            return
        self.current_source = source
        self.last_success_at = time.time()
        self.streams = data.get("streams") or []
        self.streams.sort(key=lambda stream: room_viewers(stream_room(stream, source)), reverse=True)
        self.rows = report["rows"] if report else {}
        if report:
            self.calibration_label.configure(text=report["calibration"])
            self.deliver_alerts(report["alerts"])
        else:
            self.calibration_label.configure(text="History unavailable; fixed-threshold alerts only (provisional).")
            self.deliver_fallback_hits(source)
        self.render_streams()
        if self.history_window is not None and self.history_window.winfo_exists():
            self.refresh_alert_history()
        pulled_at = data.get("pulled_at")
        try:
            pulled_time = datetime.fromisoformat(pulled_at.replace("Z", "+00:00")).astimezone().strftime("%H:%M:%S")
        except (AttributeError, TypeError, ValueError, OverflowError):
            pulled_time = time.strftime("%H:%M:%S")
        warning = f" · history error: {self.history_error}" if self.history_error else ""
        self.status_label.configure(
            text=f"{len(self.visible_rooms)} shown / {len(self.streams)} active · updated {pulled_time}{warning}"
        )
        self.schedule_auto_refresh()
    def deliver_alerts(self, alerts):
        fresh = [alert for alert in alerts if not alert["startup"]]
        if not fresh:
            if alerts:
                self.hit_label.configure(text=f"{len(alerts)} startup alerts saved. Open Alerts to review.")
            return
        maximum = self.maximum_followers()
        shown = [alert for alert in fresh if passes_follower_limit(alert["followers"], maximum)]
        hidden = len(fresh) - len(shown)
        if not shown:
            self.hit_label.configure(text=f"{hidden} new alerts hidden by follower filter. Open Alerts.")
            return
        order = {"Early Rocket": 0, "Breakout": 1, "Rising Fast": 2, "Hot Now": 3}
        top = min(shown, key=lambda alert: (order[alert["type"]], -alert["viewers"]))
        extra = f" · +{len(fresh) - 1} more in Alerts" if len(fresh) > 1 else ""
        self.hit_label.configure(
            text=f"{top['type'].upper()} [{top['confidence']}]: {top['creator']} · {top['reason']}{extra}",
            wraplength=410,
        )
        self.root.bell()
        try:
            self.history.mark_delivered([alert["id"] for alert in shown])
        except sqlite3.Error as error:
            self.history_error = str(error)
    def deliver_fallback_hits(self, source):
        hits = []
        for stream in self.streams:
            room = stream_room(stream, source)
            key = f"{source}:{room_identifier(room, stream)}"
            if not passes_follower_limit(room_followers(room), self.maximum_followers()):
                continue
            if room_viewers(room) >= HIT_VIEWERS and key not in self.hit_notified:
                self.hit_notified.add(key)
                owner = room.get("owner") or {}
                hits.append(owner.get("display_id") or owner.get("nickname") or "LIVE")
        if hits:
            self.hit_label.configure(text=f"PROVISIONAL HITS: {', '.join(hits)}", wraplength=410)
            self.root.bell()

    def render_streams(self):
        if not hasattr(self, "tree"):
            return
        selected = self.tree.selection()
        scroll_position = self.tree.yview()[0]
        for item in self.tree.get_children():
            self.tree.delete(item)
        self.visible_rooms.clear()
        maximum = self.maximum_followers()
        source = self.current_source
        rising_view = self.view_var.get() == VIEW_RISING
        self.tree.configure(displaycolumns=(
            ("creator", "viewers", "duration", "change", "vpm", "rarity")
            if rising_view else ("creator", "viewers", "duration", "followers")
        ))
        ordered = self.streams
        if rising_view:
            ranked = []
            for stream in self.streams:
                row = self.rows.get(room_identifier(stream_room(stream, source), stream))
                if not row:
                    continue
                trend = row["features"]["trend_vpm"] or 0
                percentile = self.best_percentile(row["assessment"])
                alerted = bool(row["reason"]) and not row["reason"].endswith("viewers (fixed threshold)")
                if alerted or trend > 0 or (percentile or 0) >= 90:
                    ranked.append(((alerted, percentile or 0, trend), stream))
            ordered = [stream for _, stream in sorted(ranked, key=lambda entry: entry[0], reverse=True)]
        for stream in ordered:
            room = stream_room(stream, source)
            followers = room_followers(room)
            if not passes_follower_limit(followers, maximum):
                continue
            identifier = room_identifier(room, stream)
            if not identifier:
                continue
            owner = room.get("owner") or {}
            creator = owner.get("display_id") or owner.get("nickname") or "Unknown"
            viewers = room_viewers(room)
            viewer_text = "?" if optional_int(room.get("user_count")) is None else f"{viewers:,}"
            row = self.rows.get(identifier)
            features = row["features"] if row else {}
            change = features.get("delta_1m")
            if change is None:
                change = features.get("delta_3m")
            trend = features.get("trend_vpm")
            if trend is None:
                trend = features.get("vpm_recent")
            percentile = self.best_percentile(row["assessment"]) if row else None
            follower_text = "?" if followers is None else f"{followers:,}"
            creator_text = f"@{creator}" if source == SOURCE_TIKTOK else creator
            iid = ("buzzcast-" if source == SOURCE_BUZZCAST else "tiktok-") + identifier
            if iid in self.visible_rooms:
                continue
            self.tree.insert(
                "",
                "end",
                iid=iid,
                values=(
                    creator_text, viewer_text, duration_text(room.get("start_time")), follower_text,
                    "—" if change is None else f"{change:+,}",
                    "—" if trend is None else f"{trend:+,.0f}",
                    "—" if percentile is None else f"P{percentile:.0f}",
                ),
                tags=(viewer_band(viewers),),
            )
            self.visible_rooms[iid] = room
        kept = [item for item in selected if item in self.visible_rooms]
        if kept:
            self.tree.selection_set(kept)
        self.tree.update_idletasks()
        self.tree.yview_moveto(scroll_position)
    def best_percentile(self, assessment):
        values = [
            assessment[name]["percentile"]
            for name in ("level", "velocity", "acceleration", "milestone")
            if assessment.get(name) and assessment[name]["percentile"] is not None
        ]
        return max(values, default=None)
    def show_details(self, _event=None):
        selected = self.tree.selection()
        if not selected:
            return
        row = self.rows.get(selected[0].split("-", 1)[1])
        if not row:
            self.detail_label.configure(text="No stored evidence for this stream.")
            return
        features, assessment = row["features"], row["assessment"]
        peak = "?" if features["peak"] is None else f"{features['peak']:,}"
        parts = [f"Session peak {peak}", f"data {features['quality']}"]
        for name in ("level", "velocity", "acceleration", "milestone", "follower_context"):
            result = assessment.get(name)
            if not result:
                continue
            rank = "n/a" if result["percentile"] is None else f"P{result['percentile']:.0f}"
            low, high = result["window"]
            parts.append(
                f"{name.replace('_', ' ')} {rank} ({result['confidence']}, {result['support']} sessions, "
                f"{low / 60:.0f}-{high / 60:.0f}m)"
            )
        likelihood = assessment.get("likelihood")
        if likelihood:
            parts.append(
                f"{likelihood['share']:.0%} of {likelihood['support']} similar followed sessions doubled "
                "(+100 minimum) within 30m"
            )
        if row["reason"]:
            parts.append(f"Latest alert: {row['reason']}")
        self.detail_label.configure(text=" · ".join(parts))
    def update_staleness(self):
        if self.last_success_at is None:
            return
        try:
            refresh = int(self.refresh_seconds_var.get())
        except ValueError:
            refresh = DEFAULT_REFRESH_SECONDS
        age = time.time() - self.last_success_at
        state = "STALE" if age > max(180, refresh * 2) else "Fresh"
        self.stale_label.configure(text=f"{state}: {self.current_source} data is {age:.0f}s old.")

    def maximum_followers(self):
        try:
            return max(0, int(self.max_followers_var.get() or "0"))
        except ValueError:
            return 0

    def update_durations(self):
        if self.closed:
            return
        self.update_staleness()
        for iid, room in self.visible_rooms.items():
            if self.tree.exists(iid):
                self.tree.set(iid, "duration", duration_text(room.get("start_time")))
        self.root.after(1000, self.update_durations)

    def provider_changed(self, _event=None):
        if self.backend is not None:
            self.pull_now()

    def open_selected_stream(self, event):
        iid = self.tree.identify_row(event.y)
        room = self.visible_rooms.get(iid)
        if room is None:
            return
        self.open_room(room)
    def open_room(self, room):
        owner = room.get("owner") or {}
        if room.get("_source") == SOURCE_BUZZCAST:
            try:
                open_url_in_existing_chrome(room.get("share_url"))
            except (OSError, RuntimeError, ValueError) as error:
                self.status_label.configure(text=str(error))
                return False
            self.status_label.configure(text="Opened BuzzCast LIVE in a new tab in your existing Chrome window.")
            return True
        handle = owner.get("display_id")
        try:
            open_live_in_existing_chrome(handle)
        except (OSError, RuntimeError, ValueError) as error:
            self.status_label.configure(text=str(error))
            return False
        self.status_label.configure(text=f"Opened @{handle} in a new tab in your existing Chrome window.")
        return True
    def show_alert_history(self):
        if self.history is None:
            messagebox.showinfo("LIVE Monitor", "History is unavailable.", parent=self.root)
            return
        if self.history_window is not None and self.history_window.winfo_exists():
            self.history_window.lift()
            self.refresh_alert_history()
            return
        window = tk.Toplevel(self.root)
        window.title("Alert history")
        window.geometry("760x520")
        window.attributes("-topmost", bool(self.topmost_var.get()))
        self.history_window = window
        columns = ("time", "source", "creator", "type", "confidence", "state", "reason", "outcome")
        self.alert_tree = ttk.Treeview(window, columns=columns, show="headings", selectmode="browse")
        for name, width in zip(columns, (65, 70, 100, 85, 80, 65, 190, 90)):
            self.alert_tree.heading(name, text=name.upper())
            self.alert_tree.column(name, width=width, anchor="w")
        self.alert_tree.pack(fill="both", expand=True)
        self.alert_tree.bind("<Double-1>", lambda _event: self.act_on_alert("opened"))
        buttons = ttk.Frame(window, padding=6)
        buttons.pack(fill="x")
        ttk.Button(buttons, text="Open", command=lambda: self.act_on_alert("opened")).pack(side="left")
        ttk.Button(buttons, text="Dismiss", command=lambda: self.act_on_alert("dismissed")).pack(side="left")
        self.evaluation_label = ttk.Label(window, wraplength=740, padding=6)
        self.evaluation_label.pack(fill="x")
        self.refresh_alert_history()
    def refresh_alert_history(self):
        try:
            alerts = self.history.alert_history()
            summary = self.history.evaluation_summary()
        except sqlite3.Error as error:
            self.status_label.configure(text=f"Could not read alert history: {error}")
            return
        selected = self.alert_tree.selection()
        scroll_position = self.alert_tree.yview()[0]
        self.alert_tree.delete(*self.alert_tree.get_children())
        self.alert_records = {}
        for alert in alerts:
            iid = str(alert["id"])
            outcome = json.loads(alert["outcome_json"] or "{}")
            future = outcome.get("observed_future_peak")
            self.alert_records[iid] = alert
            self.alert_tree.insert("", "end", iid=iid, values=(
                datetime.fromtimestamp(alert["created_at"]).strftime("%H:%M:%S"),
                alert["source"],
                alert["handle"] or alert["nickname"] or "LIVE",
                alert["alert_type"],
                alert["confidence"],
                alert["state"],
                alert["reason"],
                "unknown" if future is None else f"peak {future:,}",
            ))
        kept = [item for item in selected if item in self.alert_records]
        if kept:
            self.alert_tree.selection_set(kept)
        self.alert_tree.yview_moveto(scroll_position)
        self.evaluation_label.configure(text=summary)
    def act_on_alert(self, state):
        selected = self.alert_tree.selection()
        if not selected:
            return
        alert = self.alert_records[selected[0]]
        if state == "opened" and not self.open_room(json.loads(alert["room_json"])):
            return
        try:
            self.history.set_alert_state(alert["id"], state)
        except sqlite3.Error as error:
            self.status_label.configure(text=f"Could not update the alert: {error}")
            return
        self.refresh_alert_history()

    def schedule_auto_refresh(self):
        if self.auto_refresh_after is not None:
            self.root.after_cancel(self.auto_refresh_after)
            self.auto_refresh_after = None
        if not self.auto_refresh_var.get() or self.closed:
            return
        try:
            seconds = int(self.refresh_seconds_var.get())
        except ValueError:
            seconds = DEFAULT_REFRESH_SECONDS
        seconds = min(86400, max(MIN_REFRESH_SECONDS, seconds))
        self.refresh_seconds_var.set(str(seconds))
        self.auto_refresh_after = self.root.after(seconds * 1000, self.pull_now)

    def close(self):
        self.closed = True
        if self.auto_refresh_after is not None:
            try:
                self.root.after_cancel(self.auto_refresh_after)
            except tk.TclError:
                pass
        if self.backend:
            self.backend.close()
        self.root.destroy()


def main():
    root = tk.Tk()
    DesktopMonitor(root)
    root.mainloop()


if __name__ == "__main__":
    main()
