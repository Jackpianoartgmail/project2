import atexit
import json
import math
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

try:
    import winsound
except ImportError:  # not on Windows; sound is best-effort
    winsound = None


HIT_VIEWERS = 100
DEFAULT_REFRESH_SECONDS = 0
MIN_REFRESH_SECONDS = 0
# Minimum breather after a failed/timed-out pull before retrying. With a
# 0 (minimum-latency) refresh, an immediate retry would pile the next
# request behind a still-running/hung backend handler, so failures back
# off instead of hammering. Successful pulls still re-arm immediately.
RETRY_BACKOFF_SECONDS = 15
FRIEND_SOUND_NAME = "friend.mp3"
# Played once when a stream hits the cyan top-dweller rarity band
# (odds >= 500 or >= 1000 with no growth). Same directory as friend.mp3.
HIT_SOUND_NAME = "hit.mp3"
CUTOFF_AGE_SECONDS = 420
CUTOFF_TOP_N = 3
SOURCE_TIKTOK = "TikTok"
SOURCE_BUZZCAST = "BuzzCast Latest"
# Per-source history databases. BuzzCast keeps the original
# history.sqlite3; TikTok gets its own history_tiktok.sqlite3 so the
# two sources' observations, features, alerts and pulls stay fully
# separate. Each HistoryStore runs the same SCHEMA_V1-V4 migrations
# (including the covering index) against its own file.
HISTORY_BUZZCAST_DB = "history.sqlite3"
HISTORY_TIKTOK_DB = "history_tiktok.sqlite3"
VIEW_HOT = "Hot Now"
VIEW_RISING = "Rising / Early Breakout"
MAX_PAGES = "10"
MILESTONES = (100, 250, 500, 1000, 2500, 5000, 10000)
SESSION_GAP_SECONDS = 1800
SAME_START_GAP_SECONDS = 21600
COVERAGE_GAP_SECONDS = 600
FOLLOWUP_SECONDS = 1800
EARLY_AGE_SECONDS = 600
BASELINE_VERSION = 2
BASELINE_DAYS = 30
# How long a cached _window_rows result stays valid across pulls. The
# window rows for a given (source, age-bucket, factor) barely change
# between pulls a minute apart, so reusing them is safe and avoids
# re-scanning the features table every pull.
WINDOW_CACHE_TTL_SECONDS = 90
MIN_SUPPORT = 20

# Rarity colours for the Rising / Early Breakout RARITY column. The band is
# chosen from the unrounded "1 in N" odds, with the growth gate applied to
# the coral/violet bands only. Colours mean rarity ONLY here - the
# viewer-count colours (quiet/hit/high/top) remain for the Hot Now view.
RARITY_GREY = "#b7bac4"
RARITY_BLUE = "#53c8ff"
RARITY_GOLD = "#ffc857"
RARITY_CORAL = "#ff5c7a"
RARITY_VIOLET = "#d35aff"
# Cyan for the no-growth top-dweller cases: odds >= 500 (or >= 1000)
# with no positive growth. These are still rare/important, so they get
# their own colour instead of falling back to gold.
RARITY_CYAN = "#2fd4e0"
# Green for Early Rocket streams shown via the Early Rocket checkbox.
# An Early Rocket is an alert type: a young stream (age <= 10 min) that
# hits viewer thresholds with rare signals. These are pulled into the
# main Rising UI. They KEEP their rarity band colour (gold/cyan/coral/
# violet/blue/grey) and get a green background tint so they stay
# identifiable without overriding the rarity colour coding. The tint is a
# dark, saturated green: a light green would read as white against the dark
# Treeview base (#191a21) and wash out every row.
EARLY_ROCKET_GREEN = "#5fe37a"
EARLY_ROCKET_BG = "#1e3a28"
# Flash background for a friend row when they come online. The row
# blinks between a bright green and the tree base so the arrival is
# visible at a glance, independent of the (untrusted) sound alert.
FRIEND_FLASH_BG_ON = "#5fe37a"
FRIEND_FLASH_BG_OFF = "#191a21"
FRIEND_FLASH_TICKS = 12
FRIEND_FLASH_INTERVAL_MS = 250
# Maps each rarity colour to the Treeview tag name that carries it.
# rarity_band() returns a colour; the tag applied to a row must be the
# tag NAME registered via tag_configure, not the colour string itself.
RARITY_TAG_BY_COLOR = {
    RARITY_GREY: "rarity_muted",
    RARITY_BLUE: "rarity_blue",
    RARITY_GOLD: "rarity_gold",
    RARITY_CORAL: "rarity_coral",
    RARITY_VIOLET: "rarity_violet",
    RARITY_CYAN: "rarity_cyan",
}
RARITY_LABELS = {
    "level": "audience level",
    "velocity": "velocity",
    "acceleration": "acceleration",
    "milestone": "milestone timing",
}
LIKELIHOOD_SUPPORT = 30
ALERT_COOLDOWN_SECONDS = 600
RISING_MIN_VPM = 10
RISING_MIN_GAIN = 30
ROCKET_MIN_VIEWERS = 50
PROVISIONAL_ROCKET_VIEWERS = 200
PROVISIONAL_ROCKET_AGE = 300

# Blacklist copied from Ardebug.py (blacklisted_words / blacklisted_emojis).
# Ardebug.py itself is not imported: it depends on Android automation
# libraries (uiautomator2, websocket, plyer) and runs top-level code.
# Matching mirrors Ardebug.check_thresholds: case-sensitive substring
# (the list carries multiple case variants for that reason).
# The whitelist (whitelisted_titles) and country list in Ardebug.py are
# intentionally not carried over. BuzzCast only.
BLACKLISTED_WORDS = [
    "Grupo", "Priv", "Private", "private", "priv", "Pv", "pv", "PV",
    "INDIVIDUAL", "Individual", "GRUPO", "gifts", "Gifts", "rosa",
    "Rosa", "Foto", "FOTO", "SIGO", "Gift", "gift", "=", "grp", "vip",
    "VIP", "Vip", "rose", "Rose", "ROSE", "Privado", "PRIVADO", "privado",
    "PRIVATE", "PRIV", "grupo", "10k", "10K", "5K", "5k", "2K", "2k", "3K", "3k", "Cum",
    "CUM", "cum", "pix", "PIX", "pics", "pls", "plz", "please", "subasta", "SUBASTA", "Subasta",
    "LUSH", "Lush", "lush", "MAX", "DADDY", "Papi", "PAPI", "ZADDY", "video", "Video", "VIDEO", "Reais", "REAIS", "reais", "Squit", "squit", "$",
    "Support", "SUPPORT", "support", "sigo", "Silvana", "99", "Squirt", "squirt", "SQUIRT",
]
BLACKLISTED_EMOJIS = [
    "💄", "🌹", "🦄", "🥒", "🎥", "📷", "🎁", "👑", "🔑", "🔥", "😈", "💋", "❤️", "😀", "😃", "😄", "🥵", "😛", "😝", "👄", "👀", "✨", "🐻", "😘", "🤪", "💦", "🐇", "🤭", "🍒", "🫦", "💕", "😉",
]


def is_blacklisted_title(title):
    if not title:
        return False
    text = str(title)
    return any(word in text for word in BLACKLISTED_WORDS) or any(
        emoji in text for emoji in BLACKLISTED_EMOJIS
    )


def stream_title(stream, room=None):
    room = room or {}
    for source in (stream, room):
        for key in ("title", "room_title", "roomTitle", "stream_title", "name", "description", "room_name"):
            value = source.get(key) if isinstance(source, dict) else None
            if value:
                return str(value)
    return ""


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
SCHEMA_V2 = """
CREATE TABLE IF NOT EXISTS identities (
    creator_key TEXT PRIMARY KEY,
    handle TEXT, nickname TEXT, source TEXT,
    priority INTEGER NOT NULL DEFAULT 0,
    blocked INTEGER NOT NULL DEFAULT 0,
    added_at REAL NOT NULL
);
"""
SCHEMA_V3 = """
ALTER TABLE features ADD COLUMN delta_since_last INTEGER;
"""
# SCHEMA_V4: covering index for the rarity-comparison queries in
# _window_rows. Those queries select session_id, age, viewers,
# followers, trend_vpm, accel filtered by source, age range, and
# observed_at range. A covering index on exactly those columns lets
# SQLite serve the whole query from the index (no table lookups),
# which is the main cost as the features table grows. The old
# features_age index (source, age, observed_at) is a prefix of this
# new index, so it is dropped to avoid redundant write overhead.
SCHEMA_V4 = """
CREATE INDEX IF NOT EXISTS features_window_cover
    ON features(source, age, observed_at, session_id, viewers, followers, trend_vpm, accel);
DROP INDEX IF EXISTS features_age;
"""
MIGRATIONS = (SCHEMA_V1, SCHEMA_V2, SCHEMA_V3, SCHEMA_V4)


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
        "title": stream_title(stream),
        "_source": SOURCE_BUZZCAST,
        "owner": {
            "display_id": stream.get("username") or "",
            "nickname": stream.get("nickname") or "",
            "follow_info": follow_info,
        },
    }


def live_url(handle):
    return f"https://www.tiktok.com/@{urllib.parse.quote(handle, safe='')}/live"


def sound_path(name):
    """Resolve a sound file by name.

    Looks in the script directory first (the project folder next to
    desktop_ui.py, where the MP3 files are kept), then falls back to
    app_data_directory(). Returns the first existing path, or None.
    """
    script_dir = Path(__file__).resolve().parent
    for directory in (script_dir, app_data_directory()):
        candidate = directory / name
        if candidate.exists():
            return candidate
    return None

def play_friend_sound():
    """Play the friend-online notification sound. Best-effort, never raises."""
    if winsound is None:
        return
    path = sound_path(FRIEND_SOUND_NAME)
    try:
        if not path:
            return
        winsound.PlaySound(str(path), winsound.SND_FILENAME)
    except (OSError, RuntimeError, ValueError):
        pass

def play_hit_sound():
    """Play the rarity top-dweller (cyan) hit sound. Best-effort, never raises."""
    if winsound is None:
        return
    path = sound_path(HIT_SOUND_NAME)
    try:
        if not path:
            return
        winsound.PlaySound(str(path), winsound.SND_FILENAME)
    except (OSError, RuntimeError, ValueError):
        pass


def identity_from_stream(source, stream, room=None):
    """Resolve a stable identity key plus display name for a stream row.

    The key is derived from room-owned data only (not the stream dict) so that
    the same creator always maps to the same key whether we compute it from the
    right-click menu (room only) or the render loop (room + stream).
    """
    room = room or stream_room(stream, source)
    owner = room.get("owner") or {}
    handle = owner.get("display_id") or None
    nickname = owner.get("nickname") or None
    creator_id = owner.get("id_str") or owner.get("id")
    display = handle or nickname or "Unknown"
    identity = handle or nickname or creator_id or "unknown"
    return f"{source}:{identity}", display, handle, nickname, creator_id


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


def open_url_in_existing_chrome(url, new_window=False):
    # Open any non-empty HTTPS URL in the existing Chrome. The old
    # host allowlist (www.tiktok.com / www.buzzcast.com / s.buzzcast.info)
    # refused valid BuzzCast share URLs whose host did not match exactly
    # (e.g. buzzcast.com without www, or a live subdomain), showing
    # "no trusted HTTPS link" even though the link was fine. Only a
    # genuinely empty/non-HTTPS URL is refused now.
    parsed = urllib.parse.urlsplit(url or "")
    if not parsed.scheme or not parsed.netloc:
        raise ValueError("This stream has no link to open.")
    executable = visible_chrome_executable()
    if not executable:
        raise RuntimeError("Open a Chrome window first; no new window was launched.")
    flag = "--new-window" if new_window else "--new-tab"
    subprocess.Popen(
        [executable, flag, url],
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


def cleanup_orphan_files(directory, current_pid=None):
    """Delete backend exe/log files left behind by crashed runs.

    The Go feed service binary and its log are named with the PID of
    the process that built them (gotiktoklive-ui-<pid>.exe and
    desktop-backend-<pid>.log). On a clean window close, close() unlinks
    them, but a crash or forced kill skips that cleanup and orphans the
    files. Sweep the directory for any such files whose embedded PID is
    not the current process, reclaiming the space from prior crashes.
    Files belonging to the current PID (about to be rebuilt) are kept.
    """
    current_pid = os.getpid() if current_pid is None else current_pid
    patterns = (
        ("gotiktoklive-ui-", ".exe"),
        ("desktop-backend-", ".log"),
    )
    directory = Path(directory)
    if not directory.is_dir():
        return
    for entry in directory.iterdir():
        if not entry.is_file():
            continue
        for prefix, suffix in patterns:
            if entry.name.startswith(prefix) and entry.name.endswith(suffix):
                pid_part = entry.name[len(prefix):-len(suffix)]
                if not pid_part.isdigit():
                    continue
                if int(pid_part) == current_pid:
                    continue
                try:
                    entry.unlink()
                except OSError:
                    pass
                break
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


def rarity_odds(support, exceeding):
    """Return (score, odds, is_open) for a "1 in N" log-rarity score.

    support    = number of distinct comparable sessions
    exceeding  = number of those sessions whose value is >= the current value

    N = (support + 1) / (exceeding + 1);  score = log10(N).
    When exceeding == 0 the true value is at least support+1, so an open "+"
    marker is appended to both the score and the odds. We deliberately avoid
    -log10(1 - percentile/100), which is infinite at P100.
    """
    odds = (support + 1) / (exceeding + 1)
    open_ended = exceeding == 0
    score = math.log10(odds)
    odds_text = odds_label(odds) + ("+" if open_ended else "")
    return score, odds_text, open_ended


def odds_label(odds):
    """Format a "1 in N" label: one decimal below 10, else whole w/ separators."""
    if odds < 10:
        return f"1 in {odds:.1f}"
    return f"1 in {int(round(odds)):,}"


def rarity_score(support, exceeding):
    """Score only (log10 N), or None when there is no score."""
    if support is None or support < MIN_SUPPORT or exceeding is None:
        return None
    return math.log10((support + 1) / (exceeding + 1))


def rarity_text(support, exceeding):
    """Display text for the RARITY column: a "1 in N" label, or None
    when there is no score (below minimum support). The open-ended "+"
    is included when exceeding == 0 (the true N is at least support+1)."""
    if support is None or support < MIN_SUPPORT or exceeding is None:
        return None
    _, odds_text, _ = rarity_odds(support, exceeding)
    return odds_text


def rarity_band(support, exceeding, growth):
    """Colour for the RARITY cell in the Rising view (rarity only).

    growth is True when the stream has positive growth (robust trend or recent
    velocity). Muted grey for no score / below minimum support; blue >=10;
    gold >=100; cyan >=500 (or >=1000) with no growth; coral >=500 AND growth;
    violet >=1000 AND growth.
    """
    if support is None or support < MIN_SUPPORT or exceeding is None:
        return RARITY_GREY
    odds = (support + 1) / (exceeding + 1)
    if odds >= 1000:
        return RARITY_VIOLET if growth else RARITY_CYAN
    if odds >= 500:
        return RARITY_CORAL if growth else RARITY_CYAN
    if odds >= 100:
        return RARITY_GOLD
    if odds >= 10:
        return RARITY_BLUE
    return RARITY_GREY


def rarity_tooltip(result, label):
    """Build the hover-explanation text for a RARITY cell.

    result is a comparison/milestone dict carrying support, exceeding and
    percentile (percentile is only used to sanity-check the count). label is the
    human-readable signal name (e.g. "velocity").
    """
    if not result:
        return ""
    support = result.get("support")
    exceeding = result.get("exceeding")
    if support is None or exceeding is None:
        return ""
    if support < MIN_SUPPORT:
        return f"{label}: insufficient support ({support} sessions)"
    _, odds_text, _ = rarity_odds(support, exceeding)
    conf = result.get("confidence", "provisional")
    return (
        f"{label}: {odds_text}\r\n"
        f"{exceeding} of {support} comparable sessions matched or beat this\r\n"
        f"confidence: {conf}"
    )

def age_half_width(age):
    if age < 300:
        return 60
    if age < 900:
        return 150
    if age < 3600:
        return 450
    return age * 0.25


STATS_BRACKETS = ("Absolute", "1-shot", "0-5m", "5-15m", "15-60m", "60m+")


def age_bracket(age_seconds):
    if age_seconds is None:
        return None
    if age_seconds < 300:
        return "0-5m"
    if age_seconds < 900:
        return "5-15m"
    if age_seconds < 3600:
        return "15-60m"
    return "60m+"
class HistoryStore:
    def __init__(self, path):
        self.path = str(path)
        self.seen_sources = set()
        # Persistent _window_rows cache. Keyed by (source, age-bucket,        # factor) -> (rows, low, high, cached_at). Reused across pulls
        # until WINDOW_CACHE_TTL_SECONDS elapses, which avoids re-scanning
        # the features table for every stream on every pull.
        self._window_cache = {}
        # When False, _window_rows never reads or writes the cache and
        # rebuilds every window from the DB. Used by refresh_lab.py for
        # A/B timing experiments (compare derive speed with vs without
        # the persistent cache).
        self.use_window_cache = True
        self._window_cache_hits = 0
        self._window_cache_misses = 0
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
    def _insert_pull(self, db, source, started, completed, status, error=None, meta=None, count=None, max_pages=MAX_PAGES):
        pull_id = uuid.uuid4().hex
        db.execute(
            "INSERT INTO pulls VALUES (?,?,?,?,?,?,?,?,?)",
            (pull_id, source, json.dumps({"max_pages": max_pages}), started, completed, status,
             error, None if meta is None else json.dumps(meta, default=str), count),
        )
        return pull_id
    def record_failure(self, source, started, error, max_pages=MAX_PAGES):
        with self._connect() as db:
            self._insert_pull(db, source, started, time.time(), "failed", error=error, max_pages=max_pages)
    def record_success(self, source, data, started, blacklist=False, max_pages=MAX_PAGES):
        completed = time.time()
        streams = data.get("streams") or []
        meta = {key: value for key, value in data.items() if key != "streams"}
        items = []
        with self._connect() as db:
            pull_id = self._insert_pull(db, source, started, completed, "success", meta=meta, count=len(streams), max_pages=max_pages)
            for stream in streams:
                room = stream_room(stream, source)
                title = stream_title(stream, room)
                # Blacklist mode (BuzzCast only): never record blacklisted
                # streams, so they are omitted from calibration baselines.
                if blacklist and source == SOURCE_BUZZCAST and is_blacklisted_title(title):
                    continue
                owner = room.get("owner") or {}
                item = {
                    "room_id": room_identifier(room, stream) or None,
                    "reported_start": epoch_seconds(room.get("start_time")),
                    "viewers": optional_int(room.get("user_count")),
                    "followers": room_followers(room),
                    "handle": owner.get("display_id") or None,
                    "nickname": owner.get("nickname") or None,
                    "title": title,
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
        rows, alerts, touched = {}, [], set()
        with self._connect() as db:
            for item in items:
                if not item["room_id"] or item["room_id"] in rows:
                    continue
                session = self._session_for(db, source, item, now)
                features = self._features(db, source, session, item, now)
                self._milestones(db, session["id"], features)
                assessment = self._assess(db, source, features)
                db.execute(
                    "INSERT INTO assessments VALUES (?,?,?)",
                    (item["observation_id"], BASELINE_VERSION, json.dumps(assessment)),
                )
                alerts.extend(self._alerts(db, features, assessment, item, startup))
                latest = db.execute(
                    "SELECT alert_type, reason FROM alerts WHERE session_id=? ORDER BY id DESC LIMIT 1", (session["id"],)
                ).fetchone()
                rows[item["room_id"]] = {
                    "features": features,
                    "assessment": assessment,
                    "reason": latest["reason"] if latest else None,
                    "alert_type": latest["alert_type"] if latest else None,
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
        return {
            "rows": rows, "alerts": alerts, "calibration": calibration,
            "sessions_collected": collected,
        }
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
            "delta_since_last": None,
        }
        if viewers is not None:
            if history:
                previous = history[-1]
                gap = now - previous["observed_at"]
                feature["prev_gap"] = gap
                feature["delta_since_last"] = viewers - previous["viewers"]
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
    def _window_rows(self, db, source, age, now, factor):
        bucket = int(age // 30)
        # source is part of the key: BuzzCast and TikTok rows must not
        # collide in the shared persistent cache.
        key = (source, bucket, factor)
        if self.use_window_cache:
            cached = self._window_cache.get(key)
            if cached is not None and (now - cached[3]) < WINDOW_CACHE_TTL_SECONDS:
                self._window_cache_hits += 1
                return cached[0], cached[1], cached[2]
        self._window_cache_misses += 1
        center = bucket * 30 + 15
        half = age_half_width(center) * factor
        low, high = max(0, center - half), center + half
        rows = db.execute(
            "SELECT session_id, age, viewers, followers, trend_vpm, accel FROM features "
            "WHERE source=? AND age BETWEEN ? AND ? AND observed_at<? AND observed_at>=?",
            (source, low, high, now, now - BASELINE_DAYS * 86400),
        ).fetchall()
        if self.use_window_cache:
            self._window_cache[key] = (rows, low, high, now)
        return rows, low, high
    def _compare(self, db, feature, signal, followers=None):
        value, age = feature[signal], feature["age"]
        if value is None or age is None:
            return None
        for factor in (1, 2, 4):
            rows, low, high = self._window_rows(
                db, feature["source"], age, feature["observed_at"], factor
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
        exceeding = sum(item >= value for item in values) if values else 0
        result = {
            "version": BASELINE_VERSION, "window": [low, high], "support": len(values),
            "confidence": confidence_label(len(values), factor > 1),
            "percentile": None, "median": None, "mad": None, "exceeding": exceeding,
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
        exceeding = 0
        percentile = None
        if support >= MIN_SUPPORT:
            reached = db.execute(
                f"SELECT COUNT(*) FROM milestones WHERE milestone=? AND above_age<=? AND above_at<? "
                f"AND session_id IN ({eligible})",
                (row["milestone"], age, now) + values,
            ).fetchone()[0]
            exceeding = reached
            percentile = 100 * (1 - reached / support)
        return {
            "version": BASELINE_VERSION, "window": [0, age], "support": support,
            "confidence": confidence_label(support), "percentile": percentile,
            "exceeding": exceeding, "milestone": row["milestone"],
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
    def _assess(self, db, source, feature):
        breakout = None
        if feature["followers"] is not None:
            breakout = self._compare(db, feature, "viewers", followers=feature["followers"])
        return {
            "level": self._compare(db, feature, "viewers"),
            "velocity": self._compare(db, feature, "trend_vpm"),
            "acceleration": self._compare(db, feature, "accel"),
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
                _, _odds_text, _ = rarity_odds(result["support"], result.get("exceeding", 0))
                candidates.append((
                    "Early Rocket", f"{name} {_odds_text} at {age / 60:.1f} min",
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
                _, _rf_odds, _ = rarity_odds(velocity["support"], velocity.get("exceeding", 0))
                candidates.append((
                    "Rising Fast", f"{reason}, {_rf_odds} for age",
                    velocity["confidence"], velocity["support"],
                ))
        context = assessment["follower_context"]
        if viewers >= HIT_VIEWERS and context and context["percentile"] is not None and context["percentile"] >= 97:
            _, _bo_odds, _ = rarity_odds(context["support"], context.get("exceeding", 0))
            candidates.append((
                "Breakout", f"{_bo_odds} for age among similar follower counts",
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
    def leaderboard_stats(self, source=None, bracket="Absolute"):
        """Per-session aggregate stats for the leaderboard.

        Returns a list of dicts, one per session that has at least one
        viewer observation, sorted by peak viewers descending. Each row
        carries the full breakdown so the user can eyeball what is significant.
        """
        with self._connect() as db:
            feature_rows = db.execute(
                "SELECT f.session_id, f.observed_at, f.age, f.first_seen_age, f.viewers, "
                "f.prev_gap, f.vpm_recent, f.trend_vpm, f.accel, f.lifetime_vpm, "
                "f.obs_count, f.quality, o.handle, o.nickname, o.display_name "
                "FROM features f JOIN observations o ON o.id=f.observation_id "
                "WHERE f.viewers IS NOT NULL ORDER BY f.session_id, f.observed_at"
            ).fetchall()
            milestone_rows = db.execute(
                "SELECT session_id, milestone, above_age, above_at FROM milestones ORDER BY milestone"
            ).fetchall()
            outcome_rows = db.execute("SELECT session_id, status, result_json FROM outcomes").fetchall()
            session_rows = db.execute("SELECT * FROM sessions").fetchall()

        milestones_by_session = {}
        for row in milestone_rows:
            milestones_by_session.setdefault(row["session_id"], []).append(
                (row["milestone"], row["above_age"], row["above_at"])
            )
        outcomes_by_session = {}
        for row in outcome_rows:
            try:
                outcomes_by_session[row["session_id"]] = (row["status"], json.loads(row["result_json"] or "{}"))
            except (ValueError, TypeError):
                outcomes_by_session[row["session_id"]] = (row["status"], {})
        sessions_by_id = {row["id"]: dict(row) for row in session_rows}

        grouped = {}
        for row in feature_rows:
            grouped.setdefault(row["session_id"], []).append(row)

        stats = []
        for session_id, obs in grouped.items():
            session = sessions_by_id.get(session_id, {})
            source_name = session.get("source")
            handle = next((r["handle"] for r in obs if r["handle"]), None)
            nickname = next((r["nickname"] for r in obs if r["nickname"]), None)
            display = handle or nickname or (obs[0]["display_name"] or "Unknown")
            peak = max(r["viewers"] for r in obs)
            peak_obs = next(r for r in obs if r["viewers"] == peak)
            times = [r["observed_at"] for r in obs]
            duration = max(times) - min(times)
            intervals = [times[i + 1] - times[i] for i in range(len(times) - 1)]
            max_interval = max(intervals) if intervals else 0.0
            age_at_peak = peak_obs["age"]
            if age_at_peak is None:
                age_at_peak = peak_obs["observed_at"] - session.get("first_seen", peak_obs["observed_at"])
            bracket_name = age_bracket(age_at_peak)
            is_one_shot = len(obs) == 1
            # A one-shot session gets its own "1-shot" label, but still matches
            # its age bracket so it is never excluded from the age views.
            display_bracket = "1-shot" if is_one_shot else (bracket_name or "unknown")
            if source is not None and source_name != source:
                continue
            if bracket == "1-shot":
                if not is_one_shot:
                    continue
            elif bracket != "Absolute" and bracket_name != bracket:
                continue
            milestones = milestones_by_session.get(session_id, [])
            outcome_status, outcome = outcomes_by_session.get(session_id, ("unknown", {}))
            stats.append({
                "session_id": session_id,
                "identity": display,
                "handle": handle,
                "nickname": nickname,
                "source": source_name,
                "bracket": display_bracket,
                "age_at_peak": age_at_peak,
                "duration": duration,
                "peak": peak,
                "max_interval": max_interval,
                "peak_vpm": peak_obs["vpm_recent"],
                "trend_vpm": peak_obs["trend_vpm"],
                "accel": max((r["accel"] for r in obs if r["accel"] is not None), default=None),
                "lifetime_vpm": peak_obs["lifetime_vpm"],
                "milestones": [m for m, _a, _at in milestones],
                "milestone_count": len(milestones),
                "obs_count": len(obs),
                "quality": obs[0]["quality"],
                "status": outcome_status,
                "seconds_to_peak": outcome.get("seconds_to_peak"),
                "viewer_gain": outcome.get("viewer_gain"),
                "last_to_peak_ratio": outcome.get("last_to_peak_ratio"),
            })
        stats.sort(key=lambda row: row["peak"], reverse=True)
        for index, row in enumerate(stats, start=1):
            row["rank"] = index
        return stats
    def set_alert_state(self, alert_id, state):
        with self._connect() as db:
            db.execute("UPDATE alerts SET state=? WHERE id=?", (state, alert_id))
    def mark_delivered(self, alert_ids):
        with self._connect() as db:
            db.executemany(
                "UPDATE alerts SET delivered_at=? WHERE id=?", [(time.time(), item) for item in alert_ids]
            )
    def identity_key(self, source, handle, nickname, creator_id=None):
        identity = creator_id or handle or nickname or "unknown"
        return f"{source}:{identity}"
    def set_identity(self, source, handle, nickname, creator_id=None, priority=False, blocked=False):
        key = self.identity_key(source, handle, nickname, creator_id)
        # Single upsert write (no read in the transaction). A read-then-write
        # sequence in a deferred transaction returns SQLITE_BUSY immediately
        # under WAL when the pull worker commits in between, ignoring the busy
        # timeout; one write statement acquires the lock upfront so the timeout
        # (and retry) actually applies instead of raising "database is locked".
        with self._connect() as db:
            db.execute(
                """
                INSERT INTO identities (creator_key, handle, nickname, source, priority, blocked, added_at)
                VALUES (?,?,?,?,?,?,?)
                ON CONFLICT(creator_key) DO UPDATE SET
                    handle=excluded.handle,
                    nickname=excluded.nickname,
                    source=excluded.source,
                    priority=CASE WHEN excluded.priority=1 THEN 1 ELSE identities.priority END,
                    blocked=CASE WHEN excluded.blocked=1 THEN 1 ELSE identities.blocked END
                """,
                (key, handle, nickname, source, int(bool(priority)), int(bool(blocked)), time.time()),
            )
        return key

    def get_identity(self, creator_key):
        with self._connect() as db:
            row = db.execute("SELECT * FROM identities WHERE creator_key=?", (creator_key,)).fetchone()
            return dict(row) if row else None
    def list_identities(self):
        with self._connect() as db:
            return [dict(row) for row in db.execute("SELECT * FROM identities ORDER BY added_at DESC")]
    def priority_keys(self):
        with self._connect() as db:
            return {
                row["creator_key"]
                for row in db.execute("SELECT creator_key FROM identities WHERE priority=1").fetchall()
            }
    def blocked_keys(self):
        with self._connect() as db:
            return {
                row["creator_key"]
                for row in db.execute("SELECT creator_key FROM identities WHERE blocked=1").fetchall()
            }
    def clear_identity(self, creator_key, field):
        if field not in ("priority", "blocked"):
            raise ValueError("field must be 'priority' or 'blocked'")
        with self._connect() as db:
            db.execute(f"UPDATE identities SET {field}=0 WHERE creator_key=?", (creator_key,))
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
        # Safety net: if the process is killed or exits without a clean
        # window close, atexit still stops the backend subprocess and
        # unlinks its exe/log so they do not accumulate. close() is
        # idempotent, so this is safe alongside an explicit close().
        atexit.register(self.close)

    def connect(self):
        existing = os.environ.get("GOTIKTOKLIVE_API", "http://127.0.0.1:8080").rstrip("/")
        if self._is_ready(existing):
            self.base_url = existing
            return

        go = find_go_executable()
        directory = app_data_directory()
        # Clear exe/log files orphaned by previous crashed runs before
        # writing the new PID-named binary.
        cleanup_orphan_files(directory)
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

    def pull(self, source=SOURCE_BUZZCAST, max_pages=MAX_PAGES):
        query = urllib.parse.urlencode({"max_pages": str(max_pages)})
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
        # Identifiers fetched in the most recent successful pull for the
        # current source. render_streams only shows streams in this set:
        # a stream not fetched is not live anymore, so it is dropped.
        self._fetched_ids = set()
        self.visible_rooms = {}
        self.hit_notified = set()
        # Keys already triggered the hit.mp3 sound for the cyan
        # top-dweller band, so we only play it once per stream.
        self.cyan_hit_notified = set()
        self.source_var = tk.StringVar(value=SOURCE_BUZZCAST)
        self.current_source = SOURCE_BUZZCAST
        self.blacklist_var = tk.BooleanVar(value=True)
        self.cutoff_var = tk.BooleanVar(value=False)
        self.purge_down_threshold_var = tk.StringVar(value="2")
        self.down_strikes = {}
        self.topmost_var = tk.BooleanVar(value=True)
        self.auto_refresh_var = tk.BooleanVar(value=True)
        self.max_followers_var = tk.StringVar(value="0")
        self.refresh_seconds_var = tk.StringVar(value=str(DEFAULT_REFRESH_SECONDS))
        self.pages_var = tk.StringVar(value=str(MAX_PAGES))
        # Rising-view filter: only show gold-and-up rarity streams
        # (gold, cyan, coral, violet). Blue and grey are hidden from the
        # UI but still recorded for data. Default on.
        self.top_rarity_filter_var = tk.BooleanVar(value=True)
        # When on, Early Rocket alert streams are shown in the Rising UI
        # (even if hidden by the Gold+ filter) and coloured green.
        self.early_rocket_var = tk.BooleanVar(value=True)
        # When on, console diagnostics print a per-pull timing
        # breakdown (backend pull, history/derive, render) so we can
        # see what is slow and experiment with speedups.
        self.diagnostic_var = tk.BooleanVar(value=False)
        # Plain bool mirror of diagnostic_var, safe to read from the
        # pull worker thread (Tk vars must only be touched on the
        # main thread). Set in pull_now before the thread starts.
        self._diag_enabled = False
        self.view_var = tk.StringVar(value=VIEW_HOT)
        self.rows = {}
        self.last_success_at = None
        self.history_window = None
        self.history_error = None
        self.priority_online = set()
        self.blocked_keys_cache = set()
        self.priority_keys_cache = set()
        self.friends_tree = None
        self._flash_timer = None
        self._flash_state = {}
        self.sessions_collected = 0
        self.last_refresh_time = ""
        self.identity_menu = None
        self._rarity_tooltip = None
        self._rarity_tooltip_label = None
        self._rarity_tooltip_text = None
        self.stats_window = None
        self.stats_tree = None
        self.stats_records = []
        self.stats_sort_key = "peak"
        self.stats_sort_reverse = True
        # Per-source history databases: BuzzCast keeps the original
        # history.sqlite3, TikTok gets its own history_tiktok.sqlite3.
        # Both are pulled in parallel on every refresh and never share a
        # SQLite file, so their derive stages run concurrently with no
        # lock contention. self.history is the BuzzCast store (the
        # original) and is also the identity/friends/priority store,
        # since identity keys are already source-scoped ("TikTok:handle").
        self.histories = {}
        self.history_errors = {}
        for _source, _db_name in (
            (SOURCE_BUZZCAST, HISTORY_BUZZCAST_DB),
            (SOURCE_TIKTOK, HISTORY_TIKTOK_DB),
        ):
            try:
                self.histories[_source] = HistoryStore(
                    app_data_directory() / _db_name
                )
            except (OSError, RuntimeError, sqlite3.Error) as error:
                self.histories[_source] = None
                self.history_errors[_source] = str(error)
        self.history = self.histories.get(SOURCE_BUZZCAST)
        self.history_error = self.history_errors.get(SOURCE_BUZZCAST)
        # Per-source cached pull results, so switching the Feed
        # dropdown re-renders instantly from the last pull of that
        # source while both sources keep pulling in parallel.
        self._source_state = {
            source: {
                "streams": [], "rows": {}, "last_success_at": None, "error": None,
                "fetched_ids": set(),
            }
            for source in (SOURCE_BUZZCAST, SOURCE_TIKTOK)
        }
        # Number of pull workers still in flight. Both sources are
        # pulled on every refresh; the button stays disabled until
        # both have reported back.
        self._pending_pulls = 0
        self._load_identity_caches()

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
        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True)
        outer = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(outer, text="Monitor")

        header = ttk.Frame(outer)
        header.pack(fill="x")
        ttk.Label(header, text="LIVE Monitor", font=("Segoe UI", 15, "bold")).pack(side="left")
        ttk.Checkbutton(
            header,
            text="blacklist mode",
            variable=self.blacklist_var,
            command=self.render_streams,
        ).pack(side="left", padx=(16, 0))
        ttk.Checkbutton(
            header,
            text="7m cutoff",
            variable=self.cutoff_var,
            command=self.render_streams,
        ).pack(side="left", padx=(0, 16))
        ttk.Label(header, text="purge down after").pack(side="left", padx=(0, 4))
        self.purge_down_entry = ttk.Entry(
            header,
            textvariable=self.purge_down_threshold_var,
            width=3,
        )
        self.purge_down_entry.pack(side="left")
        self.purge_down_threshold_var.trace_add(
            "write", lambda *_: self.render_streams()
        )
        ttk.Label(header, text="down moves").pack(side="left", padx=(4, 16))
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
        ttk.Button(view_row, text="Stats", command=self.show_stats_window).pack(side="right", padx=(0, 0))

        controls = ttk.Frame(outer)
        controls.pack(fill="x", pady=(6, 6))
        ttk.Label(controls, text="Max followers (0 = all)").grid(row=0, column=0, sticky="w")
        ttk.Entry(controls, textvariable=self.max_followers_var, width=9).grid(row=0, column=1, padx=(6, 12))
        ttk.Label(controls, text="Refresh seconds").grid(row=0, column=2, sticky="w")
        refresh_entry = ttk.Entry(controls, textvariable=self.refresh_seconds_var, width=7)
        refresh_entry.grid(row=0, column=3, padx=(6, 0))
        refresh_entry.bind("<Return>", lambda _event: self._normalize_refresh())
        refresh_entry.bind("<FocusOut>", lambda _event: self._normalize_refresh())
        ttk.Label(controls, text="Pages").grid(row=0, column=4, sticky="w", padx=(10, 0))
        pages_entry = ttk.Entry(controls, textvariable=self.pages_var, width=7)
        pages_entry.grid(row=0, column=5, padx=(6, 0))
        pages_entry.bind("<Return>", lambda _event: self._normalize_pages())
        pages_entry.bind("<FocusOut>", lambda _event: self._normalize_pages())
        ttk.Checkbutton(
            controls,
            text="Gold+ only (hide blue/grey)",
            variable=self.top_rarity_filter_var,
            command=self.render_streams,
        ).grid(row=0, column=6, padx=(14, 0), sticky="w")
        ttk.Checkbutton(
            controls,
            text="Early Rockets (green)",
            variable=self.early_rocket_var,
            command=self.render_streams,
        ).grid(row=0, column=7, padx=(14, 0), sticky="w")
        ttk.Checkbutton(
            controls,
            text="Diagnostics",
            variable=self.diagnostic_var,
            command=lambda: None,
        ).grid(row=1, column=7, padx=(14, 0), sticky="w", pady=(7, 0))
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
        columns = ("creator", "rarity", "viewers", "duration", "followers", "change", "vpm")
        self.tree = ttk.Treeview(table_frame, columns=columns, show="headings", selectmode="browse")
        self.tree.heading("creator", text="LIVE")
        self.tree.heading("viewers", text="VIEWERS")
        self.tree.heading("duration", text="DURATION")
        self.tree.heading("followers", text="FOLLOWERS")
        self.tree.column("creator", width=116, minwidth=85, anchor="w", stretch=True)
        self.tree.column("viewers", width=70, minwidth=58, anchor="e", stretch=False)
        self.tree.column("duration", width=84, minwidth=75, anchor="center", stretch=False)
        self.tree.column("followers", width=86, minwidth=68, anchor="e", stretch=False)
        for name, title, width in (("change", "CHANGE", 58), ("vpm", "PER MIN", 58), ("rarity", "RARITY", 88)):
            self.tree.heading(name, text=title)
            self.tree.column(name, width=width, minwidth=48, anchor="e", stretch=False)
        self.tree.configure(displaycolumns=("creator", "viewers", "duration", "followers"))
        self.tree.tag_configure("quiet", foreground="#b7bac4")
        self.tree.tag_configure("hit", foreground="#53c8ff")
        self.tree.tag_configure("high", foreground="#ffc857")
        self.tree.tag_configure("top", foreground="#ff718a")
        self.tree.tag_configure("up", foreground="#5fe37a")
        self.tree.tag_configure("rarity_early_rocket", background=EARLY_ROCKET_BG)
        self.tree.tag_configure("down", foreground="#ff6b6b")
        for _band, _col in (("rarity_muted", RARITY_GREY), ("rarity_blue", RARITY_BLUE),
                            ("rarity_gold", RARITY_GOLD), ("rarity_cyan", RARITY_CYAN),
                            ("rarity_coral", RARITY_CORAL),
                            ("rarity_violet", RARITY_VIOLET)):
            self.tree.tag_configure(_band, foreground=_col)
        self.tree.bind("<Double-1>", self.open_selected_stream)
        self.tree.bind("<Motion>", self._show_rarity_tooltip)
        self.tree.bind("<Leave>", self._hide_rarity_tooltip)
        self.tree.bind("<MouseWheel>", self._hide_rarity_tooltip)
        self.tree.bind("<Button-3>", self.show_identity_menu)
        scrollbar = ttk.Scrollbar(table_frame, orient="vertical", command=self._tree_scroll)
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        # Bottom panel: a compact stats line (sessions collected + data
        # age / last refresh) above the friends list. The friends list
        # lives here at the bottom of the Monitor tab; a friend coming
        # online flashes their row so the arrival is seen, not just heard.
        self.stats_label = ttk.Label(
            outer, text="No data yet.", wraplength=410
        )
        self.stats_label.pack(fill="x", pady=(6, 0))
        friends_panel = ttk.Frame(outer)
        friends_panel.pack(fill="x", pady=(0, 4))
        ttk.Label(
            friends_panel,
            text="Friends - double-click to open, right-click to manage",
            wraplength=410,
        ).pack(fill="x", pady=(0, 4))
        # Blocked identities never appear here, so the BLOCKED column
        # would always be blank - drop it and keep the list clean.
        friends_columns = ("name", "source", "status", "priority")
        self.friends_tree = ttk.Treeview(
            friends_panel, columns=friends_columns, show="headings",
            selectmode="browse", height=5,
        )
        self.friends_tree.heading("name", text="IDENTITY")
        self.friends_tree.heading("source", text="SOURCE")
        self.friends_tree.heading("status", text="STATUS")
        self.friends_tree.heading("priority", text="PRIORITY")
        self.friends_tree.column("name", width=150, minwidth=90, anchor="w", stretch=True)
        self.friends_tree.column("source", width=110, minwidth=80, anchor="w", stretch=False)
        self.friends_tree.column("status", width=90, minwidth=70, anchor="w", stretch=False)
        self.friends_tree.column("priority", width=70, minwidth=55, anchor="center", stretch=False)
        self.friends_tree.tag_configure("online", foreground="#53c8ff")
        self.friends_tree.tag_configure("offline", foreground="#b7bac4")
        self.friends_tree.tag_configure("flash_on", background=FRIEND_FLASH_BG_ON)
        self.friends_tree.tag_configure("flash_off", background=FRIEND_FLASH_BG_OFF)
        self.friends_tree.bind("<Double-1>", self.open_friend_stream)
        self.friends_tree.bind("<Button-3>", self.show_friend_menu)
        friends_scroll = ttk.Scrollbar(friends_panel, orient="vertical", command=self.friends_tree.yview)
        self.friends_tree.configure(yscrollcommand=friends_scroll.set)
        self.friends_tree.pack(side="left", fill="both", expand=True)
        friends_scroll.pack(side="right", fill="y")
        ttk.Button(friends_panel, text="Refresh", command=self.refresh_friends).pack(fill="x", pady=(4, 0))
        self.refresh_friends()
        self.status_label = ttk.Label(outer, text="Starting local feed service…", wraplength=410)
        self.status_label.pack(fill="x", pady=(6, 0))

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

    def _diag(self, label, **fields):
        """Print a console readout for diagnostics. Does nothing unless
        the diagnostics checkbox is on. Safe to call from any thread.
        """
        if not getattr(self, "_diag_enabled", False):
            return
        parts = [f"[DIAG] {label}"]
        for key, value in fields.items():
            parts.append(f"{key}={value}")
        print(" | ".join(parts), flush=True)

    def pull_now(self):
        if self.backend is None or self.pull_in_progress:
            return
        # Mirror the diagnostics checkbox into a plain bool so the
        # pull worker thread can read it safely (Tk vars are main-thread
        # only).
        self._diag_enabled = bool(self.diagnostic_var.get())
        # Pull BOTH sources in parallel. Each source has its own
        # HistoryStore (its own SQLite file in WAL mode), so the two
        # derive stages run concurrently with no lock contention and
        # no slowdown: the wall-clock cost is the slower source, not the
        # sum. This builds the TikTok database alongside BuzzCast.
        sources = (SOURCE_BUZZCAST, SOURCE_TIKTOK)
        self.pull_in_progress = True
        self._pending_pulls = len(sources)
        self.pull_button.configure(state="disabled")
        self.source_combo.configure(state="disabled")
        self.status_label.configure(text="Refreshing BuzzCast + TikTok streams…")
        for source in sources:
            threading.Thread(target=self._pull_worker, args=(source,), daemon=True).start()

    def _pull_worker(self, source):
        started = time.time()
        data, failure, report = None, None, None
        history = self.histories.get(source)
        max_pages = self.max_pages()
        self._diag("pull start", source=source, max_pages=max_pages)
        pull_start = time.time()
        try:
            data = self.backend.pull(source, max_pages=max_pages)
        except Exception as error:
            failure = str(error)
        pull_elapsed = time.time() - pull_start
        stream_count = len(data.get("streams") or []) if data else 0
        if failure:
            self._diag("backend pull FAILED", elapsed_s=f"{pull_elapsed:.2f}", error=failure[:120])
        else:
            self._diag("backend pull done", elapsed_s=f"{pull_elapsed:.2f}", streams=stream_count)
        if history:
            derive_start = time.time()
            try:
                if failure is None:
                    report = history.record_success(source, data, started, blacklist=self.blacklist_var.get(), max_pages=max_pages)
                else:
                    history.record_failure(source, started, failure, max_pages=max_pages)
                self.history_errors[source] = None
            except Exception as error:
                self.history_errors[source] = str(error)
            derive_elapsed = time.time() - derive_start
            rows = len(report["rows"]) if report else 0
            alerts = len(report["alerts"]) if report else 0
            self._diag("history+derive done", source=source, elapsed_s=f"{derive_elapsed:.2f}", rows=rows, alerts=alerts)
        total_elapsed = time.time() - started
        self._diag("worker complete", source=source, total_s=f"{total_elapsed:.2f}")
        try:
            self.root.after(0, self.apply_pull_result, data, failure, source, report)
        except (tk.TclError, RuntimeError):
            pass

    def apply_pull_result(self, data, error, source=None, report=None):
        if self.closed:
            return
        source = source or self.source_var.get()
        state = self._source_state.setdefault(
            source, {"streams": [], "rows": {}, "last_success_at": None, "error": None}
        )
        if error:
            state["error"] = error
            backoff = max(self.refresh_seconds(), RETRY_BACKOFF_SECONDS)
            self.status_label.configure(
                text=f"{source} refresh failed: {error} (retrying in {backoff}s)"
            )
        else:
            state["error"] = None
            state["streams"] = data.get("streams") or []
            state["streams"].sort(key=lambda stream: room_viewers(stream_room(stream, source)), reverse=True)
            # Record which streams were actually fetched this pull. A
            # stream absent from this set is not live anymore and is
            # dropped from the hot list. On a failed pull this set is
            # left untouched, so a transient failure retains the last
            # good list instead of blanking it.
            state["fetched_ids"] = set()
            for _stream in state["streams"]:
                _ident = room_identifier(stream_room(_stream, source), _stream)
                if _ident:
                    state["fetched_ids"].add(_ident)
            state["rows"] = report["rows"] if report else {}
            state["last_success_at"] = time.time()
        # Only the currently-displayed source drives the tree render and
        # alert delivery. The other source's result is stored so a feed
        # switch re-renders instantly, but does not disturb the view.
        if source == self.current_source:
            self.last_success_at = state["last_success_at"]
            self.streams = state["streams"]
            self.rows = state["rows"]
            self._fetched_ids = state["fetched_ids"]
            self._update_down_strikes()
            if report:
                self.sessions_collected = report.get("sessions_collected", 0)
                self.deliver_alerts(report["alerts"], history=self.histories.get(source))
            else:
                self.deliver_fallback_hits(source)
            render_start = time.time()
            self.render_streams()
            self.check_priority_online(source)
            self.check_cyan_hits(source)
            render_elapsed = time.time() - render_start
            self._diag("render done", source=source, elapsed_s=f"{render_elapsed:.2f}", shown=len(self.visible_rooms), active=len(self.streams))
            if self.history_window is not None and self.history_window.winfo_exists():
                self.refresh_alert_history()
            pulled_at = data.get("pulled_at") if data else None
            try:
                pulled_time = datetime.fromisoformat(pulled_at.replace("Z", "+00:00")).astimezone().strftime("%H:%M:%S")
            except (AttributeError, TypeError, ValueError, OverflowError):
                pulled_time = time.strftime("%H:%M:%S")
            self.last_refresh_time = pulled_time
            self.update_stats_line()
            self.status_label.configure(
                text=f"{len(self.visible_rooms)} shown / {len(self.streams)} active · updated {pulled_time}"
            )
        # Re-arm only when every source has reported back.
        self._pending_pulls -= 1
        if self._pending_pulls > 0:
            return
        self.pull_in_progress = False
        self.pull_button.configure(state="normal")
        self.source_combo.configure(state="readonly")
        if self.current_source in self.history_errors and self.history_errors[self.current_source]:
            warning = f" · history error: {self.history_errors[self.current_source]}"
        else:
            warning = ""
        if not self.status_label.cget("text").startswith("Refreshing"):
            self.status_label.configure(text=self.status_label.cget("text") + warning)
        self.schedule_auto_refresh()

    def _update_down_strikes(self):
        for room_id, row in self.rows.items():
            features = row.get("features") or {}
            delta = features.get("delta_since_last")
            if delta is None or delta >= 0:
                self.down_strikes[room_id] = 0
            else:
                self.down_strikes[room_id] = self.down_strikes.get(room_id, 0) + 1

    def deliver_alerts(self, alerts, history=None):
        # history routes mark_delivered to the correct per-source
        # store (alerts live in the source's own DB).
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
        store = history or self.history
        try:
            if store:
                store.mark_delivered([alert["id"] for alert in shown])
        except sqlite3.Error as error:
            self.history_error = str(error)
    def deliver_fallback_hits(self, source):
        hits = []
        blocked = self.blocked_keys_cache
        for stream in self.streams:
            room = stream_room(stream, source)
            key = f"{source}:{room_identifier(room, stream)}"
            if (
                self.blacklist_var.get()
                and source == SOURCE_BUZZCAST
                and is_blacklisted_title(room.get("title") or stream_title(stream, room))
            ):
                continue
            if blocked:
                _ikey, _display, _handle, _nick, _cid = identity_from_stream(source, stream, room)
                if _ikey in blocked:
                    continue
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
        self._hide_rarity_tooltip()
        self.visible_rooms.clear()
        maximum = self.maximum_followers()
        source = self.current_source
        blocked = self.blocked_keys_cache
        rising_view = self.view_var.get() == VIEW_RISING
        self.tree.configure(displaycolumns=(
            ("creator", "rarity", "viewers", "duration", "change", "vpm")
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
                _rname, rarity = self.best_rarity(row["assessment"])
                rarity_score = None
                if rarity is not None:
                    _s = rarity["support"]
                    _e = rarity.get("exceeding", 0)
                    if _s >= MIN_SUPPORT:
                        rarity_score = math.log10((_s + 1) / (_e + 1))
                alerted = bool(row["reason"]) and not row["reason"].endswith("viewers (fixed threshold)")
                # Early Rockets always rank in (even provisional/fixed-threshold
                # ones), so they reach the display loop for the green tag.
                is_early_rocket = row.get("alert_type") == "Early Rocket"
                if alerted or is_early_rocket or trend > 0 or (rarity_score or 0) >= 1.0:
                    ranked.append(((alerted or is_early_rocket, rarity_score or 0, trend), stream))
            ordered = [stream for _, stream in sorted(ranked, key=lambda entry: entry[0], reverse=True)]
        now = time.time()
        top3_ids = {id(s) for s in ordered[:3]} if (rising_view and self.cutoff_var.get()) else None
        for stream in ordered:
            room = stream_room(stream, source)
            followers = room_followers(room)
            if not passes_follower_limit(followers, maximum):
                continue
            identifier = room_identifier(room, stream)
            if not identifier:
                continue
            # Only show streams that were actually fetched in the most
            # recent successful pull. A stream not fetched is not live
            # anymore, so it is dropped from the hot list.
            if identifier not in self._fetched_ids:
                continue
            row = self.rows.get(identifier)
            features = row["features"] if row else {}
            delta = features.get("delta_since_last")
            if (
                self.blacklist_var.get()
                and source == SOURCE_BUZZCAST
                and is_blacklisted_title(room.get("title") or stream_title(stream, room))
            ):
                continue
            if blocked:
                _key, _display, _handle, _nick, _cid = identity_from_stream(source, stream, room)
                if _key in blocked:
                    continue
            threshold = self.purge_down_threshold()
            if threshold > 0 and self.down_strikes.get(identifier, 0) >= threshold:
                continue
            if top3_ids is not None:
                start = epoch_seconds(room.get("start_time"))
                age = (now - start) if start is not None else None
                if age is not None and age > CUTOFF_AGE_SECONDS and id(stream) not in top3_ids:
                    continue
            owner = room.get("owner") or {}
            creator = owner.get("display_id") or owner.get("nickname") or "Unknown"
            viewers = room_viewers(room)
            viewer_text = "?" if optional_int(room.get("user_count")) is None else f"{viewers:,}"
            change = features.get("delta_1m")
            if change is None:
                change = features.get("delta_3m")
            trend = features.get("trend_vpm")
            if trend is None:
                trend = features.get("vpm_recent")
            rarity_name, rarity = self.best_rarity(row["assessment"]) if row else (None, None)
            rarity_value = None
            rarity_tag = None
            rarity_band_colour = None
            if rarity is not None:
                _sup = rarity["support"]
                _exc = rarity.get("exceeding", 0)
                if _sup >= MIN_SUPPORT:
                    rarity_value = rarity_text(_sup, _exc)
                    rarity_band_colour = rarity_band(_sup, _exc, trend is not None and trend > 0)
                    rarity_tag = RARITY_TAG_BY_COLOR.get(
                        rarity_band_colour,
                        "rarity_muted",
                    )
            # Early Rocket flag: a young stream (age <= 10 min) that hit
            # viewer thresholds with rare signals. When the Early Rockets
            # checkbox is on, these are shown in the Rising UI (bypassing
            # the Gold+ filter) and coloured green.
            is_early_rocket = bool(row) and row.get("alert_type") == "Early Rocket"
            show_early_rocket = rising_view and self.early_rocket_var.get() and is_early_rocket
            # Gold+ filter: in the Rising view, hide streams whose rarity
            # band is blue or grey (below gold). They are still recorded
            # for data - this only gates UI display. Early Rockets bypass
            # the filter when the Early Rockets checkbox is on.
            if (
                rising_view
                and self.top_rarity_filter_var.get()
                and not show_early_rocket
                and (rarity_band_colour is None or rarity_band_colour in (RARITY_BLUE, RARITY_GREY))
            ):
                continue
            follower_text = "?" if followers is None else f"{followers:,}"
            creator_text = f"@{creator}" if source == SOURCE_TIKTOK else creator
            iid = ("buzzcast-" if source == SOURCE_BUZZCAST else "tiktok-") + identifier
            if iid in self.visible_rooms:
                continue
            if rising_view:
                if show_early_rocket:
                    # Keep the rarity colour AND mark the row as an Early
                    # Rocket with a background tint - never replace the
                    # rarity tag, so rarity colours are not overridden.
                    tags = (rarity_tag or "rarity_muted", "rarity_early_rocket")
                else:
                    tags = (rarity_tag or "rarity_muted",)
            else:
                tags = (viewer_band(viewers),)
            v_arrow = ""
            if delta is not None:
                if delta > 0:
                    v_arrow = "▲"
                    if not rising_view:
                        tags = (viewer_band(viewers), "up")
                elif delta < 0:
                    v_arrow = "▼"
                    if not rising_view:
                        tags = (viewer_band(viewers), "down")
            h_arrow = ""
            if trend is not None:
                h_arrow = "▶" if trend > 0 else "◀" if trend < 0 else ""
            arrows = (v_arrow + h_arrow).strip()
            if arrows:
                viewer_text = f"{viewer_text} {arrows}"
            self.tree.insert(
                "",
                "end",
                iid=iid,
                values=(
                    creator_text,
                    "—" if rarity_value is None else rarity_value,
                    viewer_text, duration_text(room.get("start_time")), follower_text,
                    "—" if change is None else f"{change:+,}",
                    "—" if trend is None else f"{trend:+,.0f}",
                ),
                tags=tags,
            )
            self.visible_rooms[iid] = room
        kept = [item for item in selected if item in self.visible_rooms]
        if kept:
            self.tree.selection_set(kept)
        self.tree.update_idletasks()
        self.tree.yview_moveto(scroll_position)

    def best_rarity(self, assessment):
        """Return (name, result) of the rarest signal among level, velocity,
        acceleration and milestone timing. Excludes follower_context. Returns
        (None, None) when no signal has a usable score."""
        best_name = None
        best_result = None
        best_score = None
        for name in ("level", "velocity", "acceleration", "milestone"):
            result = assessment.get(name)
            if not result:
                continue
            support = result.get("support")
            exceeding = result.get("exceeding")
            if support is None or exceeding is None or support < MIN_SUPPORT:
                continue
            score = math.log10((support + 1) / (exceeding + 1))
            if best_score is None or score > best_score:
                best_name, best_result, best_score = name, result, score
        return best_name, best_result

    def _tree_scroll(self, action, *args):
        self._hide_rarity_tooltip()
        self.tree.yview(action, *args)

    def _show_rarity_tooltip(self, event):
        if self.view_var.get() != VIEW_RISING:
            self._hide_rarity_tooltip()
            return
        column = self.tree.identify_column(event.x)
        if column != "7":
            self._hide_rarity_tooltip()
            return
        iid = self.tree.identify_row(event.y)
        if not iid:
            self._hide_rarity_tooltip()
            return
        row = self.rows.get(iid.split("-", 1)[1])
        if not row:
            self._hide_rarity_tooltip()
            return
        name, result = self.best_rarity(row["assessment"])
        if not result:
            self._hide_rarity_tooltip()
            return
        label = RARITY_LABELS.get(name, name)
        text = rarity_tooltip(result, label)
        if not text:
            self._hide_rarity_tooltip()
            return
        if self._rarity_tooltip is not None and self._rarity_tooltip_text == text:
            # already showing this exact tooltip; just reposition
            x = event.x_root + 14
            y = event.y_root + 14
            _w = self.root.winfo_width()
            _h = self.root.winfo_height()
            _tw = self._rarity_tooltip.winfo_reqwidth()
            _th = self._rarity_tooltip.winfo_reqheight()
            if x + _tw > _w + self.root.winfo_x():
                x = event.x_root - _tw - 6
            if y + _th > _h + self.root.winfo_y():
                y = event.y_root - _th - 6
            self._rarity_tooltip.wm_geometry(f"+{x}+{y}")
            return
        self._hide_rarity_tooltip()
        win = tk.Toplevel(self.root)
        win.wm_overrideredirect(True)
        win.wm_attributes("-topmost", True)
        label_widget = ttk.Label(
            win, text=text, justify="left", wraplength=280,
            background="#1f2330", foreground="#e8eaf0", padding=(6, 4),
            borderwidth=1, relief="solid"
        )
        label_widget.pack()
        x = event.x_root + 14
        y = event.y_root + 14
        # keep it on screen
        _w = self.root.winfo_width()
        _h = self.root.winfo_height()
        _tw = win.winfo_reqwidth()
        _th = win.winfo_reqheight()
        if x + _tw > _w + self.root.winfo_x():
            x = event.x_root - _tw - 6
        if y + _th > _h + self.root.winfo_y():
            y = event.y_root - _th - 6
        win.wm_geometry(f"+{x}+{y}")
        self._rarity_tooltip = win
        self._rarity_tooltip_label = label_widget
        self._rarity_tooltip_text = text

    def _hide_rarity_tooltip(self, _event=None):
        if self._rarity_tooltip is not None:
            try:
                self._rarity_tooltip.destroy()
            except tk.TclError:
                pass
            self._rarity_tooltip = None
            self._rarity_tooltip_label = None
            self._rarity_tooltip_text = None

    def show_identity_menu(self, event):
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        self.tree.selection_set(iid)
        room = self.visible_rooms.get(iid)
        if room is None:
            return
        source = self.current_source
        key, display, handle, nickname, creator_id = identity_from_stream(source, {}, room)
        record = self.history.get_identity(key) if self.history else None
        menu = tk.Menu(self.root, tearoff=0)
        is_priority = bool(record and record["priority"])
        is_blocked = bool(record and record["blocked"])
        if is_priority:
            menu.add_command(label="Remove priority", command=lambda: self.set_priority(key, display, handle, nickname, creator_id, source, False))
        else:
            menu.add_command(label="Set priority", command=lambda: self.set_priority(key, display, handle, nickname, creator_id, source, True))
        menu.add_separator()
        if is_blocked:
            menu.add_command(label="Unblock", command=lambda: self.set_block(key, display, handle, nickname, creator_id, source, False))
        else:
            menu.add_command(label="Block", command=lambda: self.set_block(key, display, handle, nickname, creator_id, source, True))
        menu.add_separator()
        menu.add_command(label="Open in new window", command=lambda: self.open_room(room, new_window=True))
        menu.tk_popup(event.x_root, event.y_root)
    def _load_identity_caches(self):
        """Snapshot blocked/priority keys into memory so the UI never blocks on
        a DB read during render. Refreshed after every identity write."""
        if self.history is None:
            self.blocked_keys_cache = set()
            self.priority_keys_cache = set()
            return
        try:
            self.blocked_keys_cache = self.history.blocked_keys()
            self.priority_keys_cache = self.history.priority_keys()
        except sqlite3.Error:
            pass

    def _run_identity_write(self, write_fn):
        """Run a DB identity mutation off the main thread, then refresh the UI.

        Blocking writes on the Tk thread freezes the app when the pull worker
        holds the SQLite write lock; this keeps the UI responsive.
        """
        def worker():
            try:
                write_fn()
            except Exception as error:
                self.history_error = str(error)
            try:
                self.root.after(0, self._refresh_after_identity)
            except tk.TclError:
                pass
        threading.Thread(target=worker, daemon=True).start()

    def _refresh_after_identity(self):
        self._load_identity_caches()
        self.refresh_friends()
        self.render_streams()

    def set_priority(self, key, display, handle, nickname, creator_id, source, on):
        if self.history:
            self._run_identity_write(
                lambda: self.history.set_identity(source, handle, nickname, creator_id, priority=on)
            )
    def set_block(self, key, display, handle, nickname, creator_id, source, on):
        if self.history:
            self._run_identity_write(
                lambda: self.history.set_identity(source, handle, nickname, creator_id, blocked=on)
            )
    def refresh_friends(self):
        if self.friends_tree is None:
            return
        selected = self.friends_tree.selection()
        scroll_position = self.friends_tree.yview()[0]
        for item in self.friends_tree.get_children():
            self.friends_tree.delete(item)
        self.friend_records = {}
        if not self.history:
            return
        try:
            identities = self.history.list_identities()
        except sqlite3.Error:
            return
        online = self.priority_online
        for record in identities:
            # Blocked identities are hidden from the friends list entirely:
            # a block means do not surface them, not "show them but flagged".
            if record["blocked"]:
                continue
            iid = record["creator_key"]
            name = record["handle"] or record["nickname"] or record["creator_key"]
            status = "online" if iid in online else "offline"
            self.friend_records[iid] = record
            tag_list = [status]
            if iid in self._flash_state:
                tag_list.append("flash_on" if self._flash_state[iid]["on"] else "flash_off")
            self.friends_tree.insert(
                "", "end", iid=iid,
                values=(name, record["source"], status.upper(), "yes" if record["priority"] else ""),
                tags=tuple(tag_list),
            )
        kept = [item for item in selected if item in self.friend_records]
        if kept:
            self.friends_tree.selection_set(kept)
        self.friends_tree.yview_moveto(scroll_position)
    def show_friend_menu(self, event):
        iid = self.friends_tree.identify_row(event.y)
        if not iid:
            return
        self.friends_tree.selection_set(iid)
        record = self.friend_records.get(iid)
        if not record:
            return
        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(label="Toggle priority", command=lambda: self.toggle_friend(iid, "priority"))
        menu.add_command(label="Toggle block", command=lambda: self.toggle_friend(iid, "blocked"))
        menu.add_separator()
        menu.add_command(label="Remove identity", command=lambda: self.remove_friend(iid))
        menu.tk_popup(event.x_root, event.y_root)
    def toggle_friend(self, iid, field):
        record = self.friend_records.get(iid)
        if not record or not self.history:
            return
        on = not bool(record[field])
        self._run_identity_write(
            lambda: self.history.set_identity(
                record["source"], record["handle"], record["nickname"], None,
                priority=on if field == "priority" else False,
                blocked=on if field == "blocked" else False,
            )
        )
    def remove_friend(self, iid):
        if not self.history:
            return
        self._run_identity_write(
            lambda: (self.history.clear_identity(iid, "priority"),
                     self.history.clear_identity(iid, "blocked"))
        )
    def open_friend_stream(self, _event=None):
        selected = self.friends_tree.selection()
        if not selected:
            return
        record = self.friend_records.get(selected[0])
        if not record:
            return
        room = {
            "id_str": record["creator_key"],
            "share_url": None,
            "owner": {"display_id": record["handle"], "nickname": record["nickname"]},
        }
        self.open_room(room)
    def notify_priority_online(self, key, display):
        if key in self.priority_online:
            return
        self.priority_online.add(key)
        self.hit_label.configure(text=f"FRIEND ONLINE: {display}", wraplength=410)
        self._start_flash(key)
        play_friend_sound()
        try:
            self.root.bell()
        except tk.TclError:
            pass

    def _start_flash(self, key):
        """Begin blinking a friend row's background when they come online.
        The flash is independent of the sound alert so the arrival is
        visible even if the sound is missed."""
        if self.friends_tree is None:
            return
        if not self.friends_tree.exists(key):
            return
        self._flash_state[key] = {
            "iid": key, "left": FRIEND_FLASH_TICKS, "on": True,
        }
        if self._flash_timer is None:
            self._flash_timer = self.root.after(
                FRIEND_FLASH_INTERVAL_MS, self._flash_tick
            )

    def _flash_tick(self):
        self._flash_timer = None
        if self.closed:
            return
        for key in list(self._flash_state):
            state = self._flash_state[key]
            if key not in self.priority_online:
                # went offline mid-flash: settle and stop
                if self.friends_tree.exists(state["iid"]):
                    self.friends_tree.item(state["iid"], tags=("offline",))
                del self._flash_state[key]
                continue
            state["left"] -= 1
            on = state["on"]
            state["on"] = not on
            if state["left"] <= 0:
                if self.friends_tree.exists(state["iid"]):
                    self.friends_tree.item(state["iid"], tags=("online",))
                del self._flash_state[key]
            else:
                bg_tag = "flash_on" if on else "flash_off"
                if self.friends_tree.exists(state["iid"]):
                    self.friends_tree.item(state["iid"], tags=("online", bg_tag))
        if self._flash_state and not self.closed:
            self._flash_timer = self.root.after(
                FRIEND_FLASH_INTERVAL_MS, self._flash_tick
            )
    def check_priority_online(self, source):
        if self.history is None:
            return
        priority_keys = self.priority_keys_cache
        blocked_keys = self.blocked_keys_cache
        if not priority_keys:
            self.priority_online.clear()
            self.refresh_friends()
            return
        online = set()
        for stream in self.streams:
            key, display, _handle, _nick, _cid = identity_from_stream(source, stream)
            if key in priority_keys and key not in blocked_keys:
                online.add(key)
                self.notify_priority_online(key, display)
        self.priority_online = online
        self.refresh_friends()
    def check_cyan_hits(self, source):
        """Play hit.mp3 once per stream when its rarity band is cyan
        (odds >= 500 or >= 1000 with no growth) - the top-dweller tier.
        Best-effort; never raises. Streams are still recorded for data
        regardless of whether the sound plays."""
        hits = []
        for stream in self.streams:
            room = stream_room(stream, source)
            identifier = room_identifier(room, stream)
            if not identifier:
                continue
            key = f"{source}:{identifier}"
            if key in self.cyan_hit_notified:
                continue
            row = self.rows.get(identifier)
            if not row:
                continue
            _rname, rarity = self.best_rarity(row["assessment"])
            if not rarity:
                continue
            _sup = rarity.get("support")
            _exc = rarity.get("exceeding")
            if _sup is None or _exc is None or _sup < MIN_SUPPORT:
                continue
            trend = row["features"].get("trend_vpm") or 0
            if rarity_band(_sup, _exc, trend > 0) == RARITY_CYAN:
                self.cyan_hit_notified.add(key)
                owner = room.get("owner") or {}
                hits.append(
                    owner.get("display_id") or owner.get("nickname") or "LIVE"
                )
        if hits:
            self.hit_label.configure(
                text=f"CYAN TOP-DWELLER: {', '.join(hits)}", wraplength=410
            )
            play_hit_sound()
            try:
                self.root.bell()
            except tk.TclError:
                pass
    def update_staleness(self):
        self.update_stats_line()

    def update_stats_line(self):
        if self.last_success_at is None:
            self.stats_label.configure(text="No data yet.")
            return
        age = time.time() - self.last_success_at
        refresh = self.refresh_seconds()
        state = "stale" if age > max(180, refresh * 2) else "fresh"
        refreshed = self.last_refresh_time or "—"
        self.stats_label.configure(
            text=f"{self.sessions_collected:,} sessions · data {state} {age:.0f}s · refreshed {refreshed}"
        )

    def maximum_followers(self):
        try:
            return max(0, int(self.max_followers_var.get() or "0"))
        except ValueError:
            return 0

    def purge_down_threshold(self):
        try:
            return max(0, int(self.purge_down_threshold_var.get() or "0"))
        except ValueError:
            return 0

    def max_pages(self):
        """Requested page count for the next pull, clamped to 0-1000.
        0 means fetch until the source reports no more (endPage / HasMore
        is false). Falls back to MAX_PAGES when the input is not a number."""
        try:
            pages = int(self.pages_var.get().strip())
        except (ValueError, AttributeError):
            return int(MAX_PAGES)
        return max(0, min(1000, pages))

    def _normalize_pages(self):
        self.pages_var.set(str(self.max_pages()))

    def refresh_seconds(self):
        """Requested refresh interval in seconds, clamped to 0-86400.
        0 means minimum-latency: re-pull as soon as the current pull
        completes (no idle wait). Falls back to DEFAULT_REFRESH_SECONDS
        when the input is not a number."""
        try:
            seconds = int(self.refresh_seconds_var.get().strip())
        except (ValueError, AttributeError):
            return DEFAULT_REFRESH_SECONDS
        return max(MIN_REFRESH_SECONDS, min(86400, seconds))

    def _normalize_refresh(self):
        self.refresh_seconds_var.set(str(self.refresh_seconds()))
        self.schedule_auto_refresh()

    def update_durations(self):
        if self.closed:
            return
        self.update_staleness()
        for iid, room in self.visible_rooms.items():
            if self.tree.exists(iid):
                self.tree.set(iid, "duration", duration_text(room.get("start_time")))
        self.root.after(1000, self.update_durations)

    def provider_changed(self, _event=None):
        # Both sources are pulled in parallel on every refresh, so
        # switching the Feed just re-renders from the cached result of
        # the newly-selected source (instant) instead of re-pulling.
        self.current_source = self.source_var.get()
        state = self._source_state.get(self.current_source) or {}
        self.streams = state.get("streams") or []
        self.rows = state.get("rows") or {}
        self.last_success_at = state.get("last_success_at")
        self._fetched_ids = state.get("fetched_ids") or set()
        if self.current_source in self.history_errors:
            self.history_error = self.history_errors[self.current_source]
        self._update_down_strikes()
        self.render_streams()
        self.check_priority_online(self.current_source)
        self.check_cyan_hits(self.current_source)
        self.update_staleness()

    def open_selected_stream(self, event):
        iid = self.tree.identify_row(event.y)
        room = self.visible_rooms.get(iid)
        if room is None:
            return
        self.open_room(room)
    def open_room(self, room, new_window=False):
        owner = room.get("owner") or {}
        mode = "new window" if new_window else "new tab"
        if room.get("_source") == SOURCE_BUZZCAST:
            try:
                open_url_in_existing_chrome(room.get("share_url"), new_window=new_window)
            except (OSError, RuntimeError, ValueError) as error:
                self.status_label.configure(text=str(error))
                return False
            self.status_label.configure(text=f"Opened BuzzCast LIVE in a {mode} in your existing Chrome.")
            return True
        handle = owner.get("display_id")
        try:
            open_url_in_existing_chrome(live_url(handle), new_window=new_window)
        except (OSError, RuntimeError, ValueError) as error:
            self.status_label.configure(text=str(error))
            return False
        self.status_label.configure(text=f"Opened @{handle} in a {mode} in your existing Chrome.")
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
            # Alerts live in each source's own DB, so merge both.
            # Alert ids are per-DB autoincrement, so key rows by
            # source:id to avoid collisions between the two stores.
            alerts = []
            for _source in (SOURCE_BUZZCAST, SOURCE_TIKTOK):
                store = self.histories.get(_source)
                if store is None:
                    continue
                alerts.extend(store.alert_history())
            summary_parts = []
            for _source in (SOURCE_BUZZCAST, SOURCE_TIKTOK):
                store = self.histories.get(_source)
                if store is None:
                    continue
                summary_parts.append(store.evaluation_summary())
            summary = "\n".join(part for part in summary_parts if part)
        except sqlite3.Error as error:
            self.status_label.configure(text=f"Could not read alert history: {error}")
            return
        selected = self.alert_tree.selection()
        scroll_position = self.alert_tree.yview()[0]
        self.alert_tree.delete(*self.alert_tree.get_children())
        self.alert_records = {}
        # Sort newest first across both stores.
        alerts.sort(key=lambda alert: alert["created_at"], reverse=True)
        for alert in alerts:
            iid = f"{alert['source']}:{alert['id']}"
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
        # Alerts live in each source's own DB, so route the state
        # update to the store that holds this alert.
        store = self.histories.get(alert.get("source")) or self.history
        try:
            if store:
                store.set_alert_state(alert["id"], state)
        except sqlite3.Error as error:
            self.status_label.configure(text=f"Could not update the alert: {error}")
            return
        self.refresh_alert_history()

    STATS_COLUMNS = (
        ("rank", "#", 34, True),
        ("identity", "IDENTITY", 120, False),
        ("source", "SOURCE", 96, False),
        ("bracket", "BRACKET", 70, False),
        ("age_at_peak", "AGE@PEAK", 78, True),
        ("duration", "DURATION", 84, True),
        ("peak", "PEAK", 70, True),
        ("max_interval", "MAX GAP", 78, True),
        ("peak_vpm", "PEAK VPM", 78, True),
        ("trend_vpm", "TREND VPM", 82, True),
        ("accel", "ACCEL", 70, True),
        ("milestones", "MILESTONES", 96, False),
        ("obs_count", "OBS", 50, True),
        ("status", "STATUS", 80, False),
    )

    def show_stats_window(self):
        if self.history is None:
            messagebox.showinfo("LIVE Monitor", "History is unavailable.", parent=self.root)
            return
        if self.stats_window is not None and self.stats_window.winfo_exists():
            self.stats_window.lift()
            self.refresh_stats_window()
            return
        window = tk.Toplevel(self.root)
        window.title("Stats Leaderboard")
        window.geometry("1100x640")
        window.attributes("-topmost", bool(self.topmost_var.get()))
        self.stats_window = window

        filter_row = ttk.Frame(window, padding=(8, 8, 8, 0))
        filter_row.pack(fill="x")
        ttk.Label(filter_row, text="Source").pack(side="left")
        self.stats_source_var = tk.StringVar(value="All")
        source_combo = ttk.Combobox(
            filter_row, textvariable=self.stats_source_var,
            values=("All", SOURCE_TIKTOK, SOURCE_BUZZCAST), state="readonly", width=16,
        )
        source_combo.pack(side="left", padx=(6, 16))
        source_combo.bind("<<ComboboxSelected>>", lambda _e: self.refresh_stats_window())
        ttk.Label(filter_row, text="Bracket").pack(side="left")
        self.stats_bracket_var = tk.StringVar(value="Absolute")
        bracket_combo = ttk.Combobox(
            filter_row, textvariable=self.stats_bracket_var,
            values=STATS_BRACKETS, state="readonly", width=12,
        )
        bracket_combo.pack(side="left", padx=(6, 0))
        bracket_combo.bind("<<ComboboxSelected>>", lambda _e: self.refresh_stats_window())
        ttk.Button(filter_row, text="Refresh", command=self.refresh_stats_window).pack(side="right")

        table_frame = ttk.Frame(window, padding=(8, 0))
        table_frame.pack(fill="both", expand=True)
        self.stats_tree = ttk.Treeview(
            table_frame,
            columns=[c[0] for c in self.STATS_COLUMNS],
            show="headings", selectmode="browse",
        )
        for key, heading, width, numeric in self.STATS_COLUMNS:
            self.stats_tree.heading(key, text=heading, command=lambda k=key: self._stats_sort(k))
            self.stats_tree.column(key, width=width, minwidth=40,
                                   anchor="e" if numeric else "w", stretch=key in ("identity",))
        self.stats_tree.tag_configure("top", foreground="#ff718a")
        self.stats_tree.tag_configure("high", foreground="#ffc857")
        self.stats_tree.tag_configure("hit", foreground="#53c8ff")
        self.stats_tree.pack(side="left", fill="both", expand=True)
        scrollbar = ttk.Scrollbar(table_frame, orient="vertical", command=self.stats_tree.yview)
        self.stats_tree.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")

        self.stats_summary_label = ttk.Label(window, wraplength=1080, padding=(8, 0))
        self.stats_summary_label.pack(fill="x")
        self.refresh_stats_window()

    STATS_NUMERIC_KEYS = frozenset(
        {"rank", "peak", "age_at_peak", "duration", "max_interval", "peak_vpm", "trend_vpm", "accel", "obs_count"}
    )

    def _stats_sort(self, key):
        if self.stats_sort_key == key:
            self.stats_sort_reverse = not self.stats_sort_reverse
        else:
            self.stats_sort_key = key
            self.stats_sort_reverse = key in self.STATS_NUMERIC_KEYS
        self.refresh_stats_window()

    def _stats_value(self, row, key):
        value = row.get(key)
        if key in ("age_at_peak", "duration", "max_interval"):
            return "—" if value is None else f"{value / 60:.1f}m"
        if key in ("peak_vpm", "trend_vpm", "accel"):
            return "—" if value is None else f"{value:+,.0f}"
        if key == "peak":
            return "—" if value is None else f"{value:,}"
        if key == "milestones":
            return ",".join(str(m) for m in (value or [])) or "—"
        if key == "obs_count":
            return "—" if value is None else str(value)
        if key == "rank":
            return str(value)
        return value or "—"

    def _leaderboard_stats(self, source, bracket):
        # Stats live in each source's own DB. When source is None
        # ("All"), merge both stores' leaderboards. Each store's
        # session_id is a per-DB autoincrement, so prefix the row
        # with its source to avoid collisions.
        rows = []
        stores = (
            [self.histories.get(source)] if source
            else [self.histories.get(SOURCE_BUZZCAST), self.histories.get(SOURCE_TIKTOK)]
        )
        for store in stores:
            if store is None:
                continue
            for row in store.leaderboard_stats(source=source, bracket=bracket):
                row = dict(row)
                row["_source"] = row.get("source") or source
                rows.append(row)
        return rows

    def refresh_stats_window(self):
        if self.stats_tree is None:
            return
        try:
            source = None if self.stats_source_var.get() == "All" else self.stats_source_var.get()
            bracket = self.stats_bracket_var.get()
            stats = self._leaderboard_stats(source, bracket)
        except sqlite3.Error as error:
            self.stats_summary_label.configure(text=f"Could not read stats: {error}")
            return
        key = self.stats_sort_key
        reverse = self.stats_sort_reverse
        if key in self.STATS_NUMERIC_KEYS:
            stats.sort(key=lambda row: (row.get(key) is None, row.get(key) if row.get(key) is not None else 0),
                       reverse=reverse)
        else:
            stats.sort(key=lambda row: (row.get(key) is None, str(row.get(key) or "")), reverse=reverse)
        # re-rank after sorting
        for index, row in enumerate(stats, start=1):
            row["rank"] = index
        selected = self.stats_tree.selection()
        scroll_position = self.stats_tree.yview()[0]
        self.stats_tree.delete(*self.stats_tree.get_children())
        self.stats_records = {}
        for row in stats:
            iid = f"{row.get('_source', '')}:{row['session_id']}"
            band = "top" if (row["peak"] or 0) >= 1000 else "high" if (row["peak"] or 0) >= 500 else "hit" if (row["peak"] or 0) >= 100 else None
            tags = (band,) if band else ()
            values = tuple(self._stats_value(row, c[0]) for c in self.STATS_COLUMNS)
            self.stats_tree.insert("", "end", iid=iid, values=values, tags=tags)
            self.stats_records[iid] = row
        kept = [item for item in selected if item in self.stats_records]
        if kept:
            self.stats_tree.selection_set(kept)
        self.stats_tree.yview_moveto(scroll_position)
        peak_values = [row["peak"] for row in stats if row["peak"] is not None]
        summary = f"{len(stats)} sessions · bracket {bracket}"
        if peak_values:
            summary += f" · top peak {max(peak_values):,} · median peak {int(statistics.median(peak_values)):,}"
        self.stats_summary_label.configure(text=summary)

    def schedule_auto_refresh(self, force_seconds=None):
        if self.auto_refresh_after is not None:
            self.root.after_cancel(self.auto_refresh_after)
            self.auto_refresh_after = None
        if not self.auto_refresh_var.get() or self.closed:
            return
        if force_seconds is not None:
            # Transient retry delay (e.g. failure backoff). Does not touch
            # the user's refresh input; it only delays the next attempt.
            seconds = max(0, int(force_seconds))
        else:
            seconds = self.refresh_seconds()
            self.refresh_seconds_var.set(str(seconds))
        # 0 = minimum-latency: re-arm for the next event-loop tick so the
        # next pull starts as soon as the current one completes.
        self.auto_refresh_after = self.root.after(seconds * 1000, self.pull_now)

    def close(self):
        self.closed = True
        if self.auto_refresh_after is not None:
            try:
                self.root.after_cancel(self.auto_refresh_after)
            except tk.TclError:
                pass
        if self._flash_timer is not None:
            try:
                self.root.after_cancel(self._flash_timer)
            except tk.TclError:
                pass
            self._flash_timer = None
        if self.backend:
            self.backend.close()
        self.root.destroy()


def main():
    root = tk.Tk()
    DesktopMonitor(root)
    root.mainloop()


if __name__ == "__main__":
    main()
