import os
import uiautomator2 as u2
import time
import websocket
import json
import hashlib
import base64
import subprocess
import io
import sys
import asyncio
import websockets
from plyer import notification
import threading
import socket
from datetime import datetime

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8')

# Define base directory and signal file path
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SIGNAL_PATH = os.path.join(BASE_DIR, "stream_found.txt")

# Load configuration
def load_config():
    config_path = os.path.join(BASE_DIR, "config.json")
    try:
        if os.path.exists(config_path):
            with open(config_path, 'r', encoding='utf-8') as f:
                config = json.load(f)
        else:
            config = {}

        # Ensure default anomaly detection settings exist
        if "anomaly_detection" not in config:
            config["anomaly_detection"] = {
                "rolling_window_size": 477,
                "warmup_buckets": 20,
                "anomaly_threshold": 3.0
            }
            with open(config_path, 'w', encoding='utf-8') as f:
                json.dump(config, f, indent=2)

        # Ensure statistics_mode exists (median or average)
        if "statistics_mode" not in config.get("anomaly_detection", {}):
            if "anomaly_detection" not in config:
                config["anomaly_detection"] = {}
            config["anomaly_detection"]["statistics_mode"] = "median"
            with open(config_path, 'w', encoding='utf-8') as f:
                json.dump(config, f, indent=2)

    except Exception as e:
        print(f"Error loading config: {e}")
        return {
            "anomaly_detection": {"anomaly_threshold": 3.0, "statistics_mode": "median"}
        }
    return config

# OBS WebSocket Details (for Nox OBS instance)
obs_password = "m1TAUQ7eAzTQ3bbP"  # Replace with your actual OBS password
ws_connection = None  # OBS WebSocket connection

# Launch Arguments
blacklist_africa = "--blacklistafrica" in sys.argv

# Load the configuration
config = load_config()

# Africa blacklist - use from config or fallback to hard-coded values
blacklisted_african_countries = config.get("blacklist", {}).get("blacklisted_african_countries", [
    "Nigeria", "Kenya", "Ghana", "South Africa", "Egypt", "Algeria", "Morocco",
    "Ethiopia", "Uganda", "Tanzania", "Zambia", "Zimbabwe", "Cameroon", "Senegal",
    "Ivory Coast", "Angola", "Namibia", "Botswana", "Mozambique", "Rwanda",
    "Sudan", "Tunisia", "Somalia", "Niger", "Mali", "Burkina Faso", "Chad",
    "Benin", "Togo", "Libya", "Gabon", "Congo", "DR Congo", "Malawi", "Lesotho",
    "Eswatini", "Mauritania", "Gambia", "Guinea", "Sierra Leone", "Liberia",
    "Djibouti", "Comoros", "Eritrea", "Seychelles", "Cape Verde", "Central African Republic", "India", "Pakistan"
])

# Define the blacklist
blacklisted_words = config.get("blacklist", {}).get("blacklisted_words", [
    "Grupo", "Priv", "Private", "private", "priv", "Pv", "pv", "PV",
    "INDIVIDUAL", "Individual", "GRUPO", "gifts", "Gifts", "rosa",
    "Rosa", "Foto", "FOTO", "SIGO", "Gift", "gift", "=", "grp", "vip",
    "VIP", "Vip", "rose", "Rose", "ROSE", "Privado", "PRIVADO", "privado",
    "PRIVATE", "PRIV", "Grupo", "grupo", "10k", "10K", "5K", "5k", "2K", "2k", "3K", "3k", "Cum",
    "CUM", "cum", "pix", "PIX", "pics", "pls", "plz", "please", "subasta", "SUBASTA", "Subasta",
    "LUSH", "Lush", "lush", "MAX", "DADDY", "Papi", "PAPI", "ZADDY", "video", "Video", "VIDEO", "Reais", "REAIS", "reais", "Squit", "squit", "$",
    "Support", "SUPPORT", "support", "sigo", "Silvana", "99", "Squirt", "squirt", "SQUIRT"
])
blacklisted_emojis = config.get("blacklist", {}).get("blacklisted_emojis", [
    "💄", "🌹", "🦄", "🥒", "🎥", "📷", "🎁", "👑", "🔑", "🔥", "😈", "💋", "❤️", "😀", "😃", "😄", "🥵", "😛", "😝", "👄", "👀", "✨", "🐻", "😘", "🤪", "💦", "🐇", "🤭", "🍒", "🫦", "💕", "😉"
])

# Whitelisted stream titles
whitelisted_titles = [
    "Acabo de chegar",
    "Acabei de chegar aqui",
    "I am new here",
    "я новичку",
    "Я новачок",
    "buraya yeni geldim",
    "Je suis nouveau venu ici",
    "Acabo de llegaar",
    "Я новичок",
    "Acabo de llegar",
    "Ich bin neu hier",
    "buraya yeni geldim",
    "Acabo de llegarm",
]

# Global device variable
device = None

# =============================================================================
# ANOMALY DETECTION SYSTEM - Position-Based Bucket Statistics
# =============================================================================

# Path for persistent bucket history
BUCKET_HISTORY_PATH = os.path.join(BASE_DIR, "bucket_history.json")
RAW_DATA_PATH = os.path.join(BASE_DIR, "raw.json")

# Configuration
TOTAL_STREAMS_PER_CYCLE = 100  # Total streams recorded per cycle
BUCKET_SIZE = 10               # Streams per bucket
NUM_BUCKETS = 10               # Fixed buckets (0-9), each representing a position range
WARMUP_CYCLES = 3              # Number of full cycles to collect before anomaly detection
ANOMALY_THRESHOLD = 3.0        # Deviation score threshold for opening a stream

# Global state for anomaly detection
# bucket_history[bucket_id] = {"median": x, "mad": y}
bucket_history = {i: {"median": 0.0, "mad": 1.0} for i in range(NUM_BUCKETS)}
stream_position = 0            # Current stream position within cycle (0 to TOTAL_STREAMS_PER_CYCLE-1)
cycles_completed = 0           # Number of full cycles completed
warmup_complete = False        # Becomes True after WARMUP_CYCLES full cycles

# Global dict to store raw viewer counts per batch
raw_viewer_counts = {i: [] for i in range(10)}  # batches 0-9


def load_bucket_history():
    """
    Load bucket history from JSON file on startup.
    Now derives bucket stats from raw.json aggregated data.
    """
    global bucket_history, cycles_completed, warmup_complete, stream_position, raw_viewer_counts, config

    # First load raw data - this is the source of truth
    load_raw_data()

    try:
        # Get statistics mode from config (default to median)
        stats_mode = config.get("anomaly_detection", {}).get("statistics_mode", "median")
        
        # Compute bucket stats from raw viewer counts
        for batch_id in range(NUM_BUCKETS):
            counts = raw_viewer_counts.get(batch_id, [])
            if counts:
                if stats_mode == "average":
                    bucket_history[batch_id]["median"] = compute_average(counts)
                    bucket_history[batch_id]["mad"] = compute_std(counts)
                else:
                    bucket_history[batch_id]["median"] = compute_median(counts)
                    bucket_history[batch_id]["mad"] = compute_mad(counts)
            else:
                bucket_history[batch_id]["median"] = 0.0
                bucket_history[batch_id]["mad"] = 1.0

        # Load cycle metadata if bucket_history.json exists
        if os.path.exists(BUCKET_HISTORY_PATH):
            with open(BUCKET_HISTORY_PATH, 'r', encoding='utf-8') as f:
                meta = json.load(f)
                cycles_completed = meta.get("cycles_completed", 0)
                stream_position = meta.get("stream_position", 0)
        else:
            cycles_completed = 0
            stream_position = 0

        # Count total raw entries
        total_entries = sum(len(v) for v in raw_viewer_counts.values())
        warmup_complete = cycles_completed >= WARMUP_CYCLES

        stat_name = "Avg" if stats_mode == "average" else "Median"
        disp_name = "STD" if stats_mode == "average" else "MAD"
        print(f"Loaded bucket history derived from {total_entries} raw entries ({stats_mode} mode)")
        print(f"Cycles completed: {cycles_completed}, Stream position: {stream_position}")
        for i in range(NUM_BUCKETS):
            print(f"  Batch {i}: {stat_name}={bucket_history[i]['median']:.1f}, {disp_name}={bucket_history[i]['mad']:.1f} (n={len(raw_viewer_counts.get(i, []))})")

        if warmup_complete:
            print("Warmup complete - anomaly detection active.")
        else:
            print(f"Warmup: need {WARMUP_CYCLES - cycles_completed} more full cycle(s).")

    except Exception as e:
        print(f"Error loading bucket history: {e}")
        bucket_history = {i: {"median": 0.0, "mad": 1.0} for i in range(NUM_BUCKETS)}
        cycles_completed = 0
        stream_position = 0
        warmup_complete = False


def save_bucket_history():
    """
    Save bucket history to JSON file.
    Stats are derived from raw_viewer_counts aggregated data.
    """
    try:
        # First ensure raw data is saved
        save_raw_data()
        
        # Save bucket stats with cycle metadata
        data = {
            "buckets": {str(i): bucket_history[i] for i in range(NUM_BUCKETS)},
            "cycles_completed": cycles_completed,
            "stream_position": stream_position
        }
        with open(BUCKET_HISTORY_PATH, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2)
        
        total_entries = sum(len(v) for v in raw_viewer_counts.values())
        print(f"Bucket history saved: {NUM_BUCKETS} batches derived from {total_entries} raw entries")
    except Exception as e:
        print(f"Error saving bucket history: {e}")


def compute_median(values):
    """Compute median of a list of numbers."""
    if not values:
        return 0.0
    sorted_vals = sorted(values)
    n = len(sorted_vals)
    mid = n // 2
    if n % 2 == 0:
        return (sorted_vals[mid - 1] + sorted_vals[mid]) / 2.0
    else:
        return sorted_vals[mid]


def compute_average(values):
    """Compute arithmetic mean (average) of a list of numbers."""
    if not values:
        return 0.0
    return sum(values) / len(values)


def compute_mad(values, median=None):
    """Compute Median Absolute Deviation (MAD) of a list of numbers."""
    if not values:
        return 1.0
    if median is None:
        median = compute_median(values)
    deviations = [abs(v - median) for v in values]
    mad_value = compute_median(deviations)
    return mad_value if mad_value > 0 else 1.0


def compute_std(values, average=None):
    """Compute standard deviation of a list of numbers."""
    if not values or len(values) < 2:
        return 1.0
    if average is None:
        average = compute_average(values)
    variance = sum((v - average) ** 2 for v in values) / len(values)
    std_value = variance ** 0.5
    return std_value if std_value > 0 else 1.0


def get_bucket_for_position(position):
    """
    Determine which bucket (0-9) a stream position belongs to.
    Streams 0-9 -> bucket 0
    Streams 10-19 -> bucket 1
    ...
    Streams 90-92 -> bucket 9
    """
    return min(position // BUCKET_SIZE, NUM_BUCKETS - 1)


def add_to_bucket(viewer_count, position):
    """
    Add a viewer count to the raw data pool and recompute that bucket's stats.
    Stats are derived from aggregated raw_viewer_counts.
    Uses the configured statistics_mode (median or average).

    Args:
        viewer_count: The viewer count to add
        position: Current stream position (used to determine bucket)
    """
    global raw_viewer_counts, bucket_history, config

    bucket_id = get_bucket_for_position(position)

    # Add to raw viewer counts for this batch
    raw_viewer_counts[bucket_id].append(viewer_count)

    # Recompute this bucket's stats immediately from aggregated raw data
    counts = raw_viewer_counts[bucket_id]
    if counts:
        # Get statistics mode from config (default to median)
        stats_mode = config.get("anomaly_detection", {}).get("statistics_mode", "median")
        
        if stats_mode == "average":
            # Use average and standard deviation
            bucket_history[bucket_id]["median"] = compute_average(counts)
            bucket_history[bucket_id]["mad"] = compute_std(counts)
        else:
            # Use median and MAD (default)
            bucket_history[bucket_id]["median"] = compute_median(counts)
            bucket_history[bucket_id]["mad"] = compute_mad(counts)


def advance_stream_position():
    """
    Advance stream position and handle cycle completion.
    Returns True if cycle completed, False otherwise.
    """
    global stream_position, cycles_completed, warmup_complete, config

    # Advance stream position
    stream_position += 1

    # Handle cycle completion (93 streams)
    is_cycle_complete = stream_position >= TOTAL_STREAMS_PER_CYCLE

    if is_cycle_complete:
        # Reset position for next cycle
        stream_position = 0
        cycles_completed += 1
        print(f"Cycle {cycles_completed} complete!")

        # Check if warmup is now complete
        if not warmup_complete and cycles_completed >= WARMUP_CYCLES:
            warmup_complete = True
            print(f"Warmup complete! {cycles_completed} cycle(s) of data collected.")

        # Save to persistent storage
        save_bucket_history()

        # Print current stats with correct mode names
        stats_mode = config.get("anomaly_detection", {}).get("statistics_mode", "median")
        stat_name = "Avg" if stats_mode == "average" else "Median"
        disp_name = "STD" if stats_mode == "average" else "MAD"
        print(f"Bucket stats updated ({stats_mode} mode):")
        for i in range(NUM_BUCKETS):
            print(f"  Batch {i}: {stat_name}={bucket_history[i]['median']:.1f}, {disp_name}={bucket_history[i]['mad']:.1f} (n={len(raw_viewer_counts[i])})")
    
    return is_cycle_complete


def get_bucket_history_for_position(position):
    """
    Get the median and MAD for the bucket corresponding to a stream position.
    Returns (median, mad) for that specific bucket.
    """
    bucket_id = get_bucket_for_position(position)
    return bucket_history[bucket_id]["median"], bucket_history[bucket_id]["mad"]


def compute_context_baseline(position):
    """
    Compute the context baseline from the specific bucket's aggregated data.
    Returns (context_median, context_mad) for anomaly scoring based on position.
    """
    median, mad = get_bucket_history_for_position(position)

    if median == 0.0:
        return 0.0, 1.0

    return median, mad if mad > 0 else 1.0


def compute_anomaly_score(viewer_count, context_median, context_mad):
    """
    Compute anomaly score for a viewer count.
    score = (viewer_count - context_median) / context_mad
    Higher score = more anomalous (unusually high viewers)
    """
    if context_mad <= 0:
        context_mad = 1.0
    return (viewer_count - context_median) / context_mad


def is_anomaly(viewer_count, position):
    """
    Determine if a viewer count is anomalous based on position-specific context.
    Returns (is_anomaly, score, context_median, context_mad, bucket_id)
    """
    # During warmup, always return False (no anomaly detection)
    if not warmup_complete:
        return False, 0.0, 0.0, 0.0, get_bucket_for_position(position)

    bucket_id = get_bucket_for_position(position)
    context_median, context_mad = compute_context_baseline(position)
    score = compute_anomaly_score(viewer_count, context_median, context_mad)

    is_anom = score >= ANOMALY_THRESHOLD
    return is_anom, score, context_median, context_mad, bucket_id


def get_bucket_status():
    """Return current bucket status for debugging."""
    status = {
        "stream_position": stream_position,
        "current_bucket_id": get_bucket_for_position(stream_position),
        "cycles_completed": cycles_completed,
        "warmup_complete": warmup_complete
    }
    # Add entry count for each batch
    for i in range(NUM_BUCKETS):
        status[f"batch_{i}_entries"] = len(raw_viewer_counts.get(i, []))
    return status


# =============================================================================
# RAW DATA LOGGING - Log every viewer count extraction
# =============================================================================

# Global dict to store raw viewer counts per batch
raw_viewer_counts = {i: [] for i in range(10)}  # batches 0-9

# Rolling window configuration
MAX_RAW_ENTRIES = 5000  # Maximum total entries across all batches


def enforce_rolling_window():
    """
    Enforce rolling window limit on raw_viewer_counts.
    Removes oldest entries proportionally if total exceeds MAX_RAW_ENTRIES.
    """
    global raw_viewer_counts
    
    total = sum(len(v) for v in raw_viewer_counts.values())
    
    if total <= MAX_RAW_ENTRIES:
        return  # No trimming needed
    
    # Calculate how many entries to remove
    excess = total - MAX_RAW_ENTRIES
    
    # Remove entries proportionally from each batch (oldest first = from the front)
    for batch_id in range(NUM_BUCKETS):
        batch_len = len(raw_viewer_counts[batch_id])
        if batch_len > 0:
            # Remove proportionally based on batch size
            remove_count = min(
                batch_len,
                max(1, int(excess * (batch_len / total)))
            )
            # Remove from the front (oldest entries)
            raw_viewer_counts[batch_id] = raw_viewer_counts[batch_id][remove_count:]
    
    # Double-check and trim any remaining excess from largest batches
    total = sum(len(v) for v in raw_viewer_counts.values())
    if total > MAX_RAW_ENTRIES:
        # Sort batches by size and trim from largest
        batches_by_size = sorted(range(NUM_BUCKETS), key=lambda b: len(raw_viewer_counts[b]), reverse=True)
        for batch_id in batches_by_size:
            if len(raw_viewer_counts[batch_id]) > 100:  # Keep at least 100 per batch
                raw_viewer_counts[batch_id] = raw_viewer_counts[batch_id][10:]
                total = sum(len(v) for v in raw_viewer_counts.values())
                if total <= MAX_RAW_ENTRIES:
                    break
    
    final_total = sum(len(v) for v in raw_viewer_counts.values())
    print(f"Rolling window enforced: trimmed to {final_total} entries (max={MAX_RAW_ENTRIES})")


def load_raw_data():
    """Load raw viewer counts from JSON file on startup."""
    global raw_viewer_counts
    try:
        if os.path.exists(RAW_DATA_PATH):
            with open(RAW_DATA_PATH, 'r', encoding='utf-8') as f:
                data = json.load(f)
                loaded = data.get("batches", {})
                # Convert string keys back to int keys
                raw_viewer_counts = {int(k): v for k, v in loaded.items()}
            total = sum(len(v) for v in raw_viewer_counts.values())
            print(f"Loaded raw viewer counts: {total} entries across {len(raw_viewer_counts)} batches")
        else:
            raw_viewer_counts = {i: [] for i in range(10)}
            print("No raw data file found. Starting fresh.")
    except Exception as e:
        print(f"Error loading raw data: {e}")
        raw_viewer_counts = {i: [] for i in range(10)}


def save_raw_data():
    """Save current raw viewer counts to JSON file."""
    try:
        # Enforce rolling window before saving
        enforce_rolling_window()
        
        data = {
            "batches": raw_viewer_counts,
            "total_entries": sum(len(v) for v in raw_viewer_counts.values())
        }
        with open(RAW_DATA_PATH, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2)
        total = sum(len(v) for v in raw_viewer_counts.values())
        print(f"Raw viewer counts saved: {total} entries")
    except Exception as e:
        print(f"Error saving raw data: {e}")


def log_raw_viewer_count(viewer_count, batch_number):
    """
    Log a viewer count to the specified batch.
    
    Args:
        viewer_count: The raw viewer count value
        batch_number: Which batch this belongs to (0-9)
    """
    raw_viewer_counts[batch_number].append(viewer_count)
    
    # Auto-save every 10 entries to avoid excessive I/O
    if len(raw_viewer_counts[batch_number]) % 10 == 0:
        save_raw_data()


def clear_raw_data():
    """Clear all raw data (useful for starting fresh)."""
    global raw_viewer_counts
    raw_viewer_counts = {i: [] for i in range(10)}
    save_raw_data()
    print("Raw data cleared.")


# Function to do something related to text extraction for the tandem script
def parse_count(text):
    try:
        text = text.upper().replace(',', '').strip()
        if text.endswith("K"):
            return str(int(float(text[:-1]) * 1000))
        elif text.endswith("M"):
            return str(int(float(text[:-1]) * 1000000))
        else:
            # Handle both integers and floats, but be more careful with large numbers
            parsed_value = float(text)
            # For very large numbers, use int conversion directly
            if parsed_value > 1000000:
                return str(int(parsed_value))
            else:
                return str(int(parsed_value))  # Handles plain integers or decimals like "543" or "543.0"
    except Exception as e:
        print(f"Failed to parse viewer count from '{text}': {e}")
        return "0"

# Function to write text to overlap.txt
def write_to_overlap_file(text):
    """Write text to overlap.txt file and append to last_streamer.txt for repetition detection"""
    try:
        overlap_path = os.path.join(BASE_DIR, "overlap.txt")
        with open(overlap_path, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"Text written to {overlap_path}: {text}")

        # Read the current content of last_streamer.txt to check for duplicates
        last_streamer_path = os.path.join(BASE_DIR, "last_streamer.txt")
        existing_content = []
        if os.path.exists(last_streamer_path):
            with open(last_streamer_path, "r", encoding="utf-8") as f:
                existing_content = f.read().strip().splitlines()

        # Filter out any acknowledgment markers (like '#' or '-') from the content
        clean_content = [line for line in existing_content if line.strip() not in ['#', '-', 'ACK']]

        # Check if there are already 2 identical entries in the file, meaning acknowledgment is needed
        should_monitor = False
        if len(clean_content) >= 2 and clean_content[-1] == clean_content[-2]:
            # There are already 2 identical names in the file, start monitoring for acknowledgment
            should_monitor = True
        elif clean_content and clean_content[-1].strip() == text.strip():
            # Current text matches the last entry, append duplicate
            should_monitor = True
            # Append the same name again (creating duplicate)
            with open(last_streamer_path, "a", encoding="utf-8") as f:
                f.write("\n" + text)
            print(f"Duplicate streamer name appended to {last_streamer_path}: {text}")
        else:
            # Just write the new name (overwriting the file)
            with open(last_streamer_path, "w", encoding="utf-8") as f:
                f.write(text)
            print(f"Text written to {last_streamer_path}: {text}")

        # Start monitoring if needed (either because we appended a duplicate or file already has duplicates)
        if should_monitor and text.strip():
            start_monitoring_last_streamer_file()

    except Exception as e:
        print(f"Error writing to overlap.txt or last_streamer.txt: {e}")

def start_monitoring_last_streamer_file():
    """Start a thread to monitor last_streamer.txt for acknowledgment signal"""
    monitor_thread = threading.Thread(target=monitor_last_streamer_file, daemon=True)
    monitor_thread.start()

def monitor_last_streamer_file():
    """Monitor last_streamer.txt for acknowledgment signal and clear file when found"""
    last_streamer_path = os.path.join(BASE_DIR, "last_streamer.txt")

    # Wait for acknowledgment signal
    while True:
        try:
            if os.path.exists(last_streamer_path):
                with open(last_streamer_path, "r", encoding="utf-8") as f:
                    content = f.read().strip()

                # Check if acknowledgment signal is present (any line with '#', '-', or 'ACK')
                lines = content.splitlines()
                has_ack = any(line.strip() in ['#', '-', 'ACK'] for line in lines)

                if has_ack:
                    # Clear the file when acknowledgment is found
                    with open(last_streamer_path, "w", encoding="utf-8") as f:
                        f.write("")
                    print(f"Acknowledgment found and {last_streamer_path} cleared")
                    break

            # Check every 0.5 seconds
            time.sleep(0.5)
        except Exception as e:
            print(f"Error monitoring last_streamer.txt: {e}")
            break

# Function to clear overlap.txt
def clear_overlap_file():
    """Clear the contents of overlap.txt"""
    try:
        overlap_path = os.path.join(BASE_DIR, "overlap.txt")
        with open(overlap_path, "w", encoding="utf-8") as f:
            f.write("")
        print(f"Cleared contents of {overlap_path}")
    except Exception as e:
        print(f"Error clearing overlap.txt: {e}")

# Function to connect to the Nox emulator
def connect_to_device():
    global device
    while True:
        try:
            device = u2.connect('127.0.0.1:62001')
            if device:
                print("Connected to the Nox emulator.")
                return device
        except u2.exceptions.ConnectError:
            print("Failed to connect to the emulator. Retrying...")
            try:
                subprocess.run(["adb", "connect", "127.0.0.1:62001"], check=True)
            except subprocess.CalledProcessError as e:
                print(f"Failed to run adb connect: {e}")
            time.sleep(5)

# Function to send commands to OBS
def send_obs_command(command):
    global ws_connection
    try:
        if ws_connection:
            ws_connection.send(json.dumps(command))
    except Exception as e:
        print(f"Failed to send command to OBS: {e}")

# Function to connect to OBS WebSocket and authenticate
def connect_to_obs():
    global ws_connection
    try:
        ws_connection = websocket.create_connection("ws://localhost:4455")
        print("Connected to OBS WebSocket (Nox).")
        authenticate_with_obs()
    except Exception as e:
        print(f"Failed to connect to OBS: {e}")

# Function to authenticate with OBS WebSocket
def authenticate_with_obs():
    global ws_connection
    try:
        message = ws_connection.recv()
        message_data = json.loads(message)
        if message_data.get("op") == 0:
            auth_data = message_data.get("d", {}).get("authentication")
            if auth_data:
                challenge = auth_data["challenge"]
                salt = auth_data["salt"]
                auth_response = generate_auth_response(challenge, salt, obs_password)
                auth_command = {
                    "op": 1,
                    "d": {
                        "rpcVersion": 1,
                        "authentication": auth_response
                    }
                }
                ws_connection.send(json.dumps(auth_command))
                print("Authentication request sent.")
                auth_result = ws_connection.recv()
                print(f"Authentication result: {auth_result}")
            else:
                print("No authentication required.")
    except Exception as e:
        print(f"Failed to authenticate with OBS: {e}")

# Function to generate the authentication response using SHA-256
def generate_auth_response(challenge, salt, password):
    password_salt_hash = hashlib.sha256((password + salt).encode('utf-8')).digest()
    password_salt_hash_b64 = base64.b64encode(password_salt_hash).decode('utf-8')
    auth_hash = hashlib.sha256((password_salt_hash_b64 + challenge).encode('utf-8')).digest()
    return base64.b64encode(auth_hash).decode('utf-8')

# Global variable to keep track of log entries
stream_counter = 0

# Function to log stream data to OBS1.txt
def log_stream_data(stream_id, timestamp_initiation, initial_count, batch_number, 
                   viewer_count_at_avatar_check=None, like_count_at_avatar_check=None, 
                   avatar_name=None, recording_filename=""):
    """
    Log stream data to OBS1.txt in a structured format.
    
    Args:
        stream_id (int): Unique identifier for the stream
        timestamp_initiation (str): Timestamp when recording was initiated
        initial_count (int): Initial viewer count that triggered recording
        batch_number (int): Batch number of the stream
        viewer_count_at_avatar_check (int): Viewer count at avatar check (optional)
        like_count_at_avatar_check (int): Like count at avatar check (optional)
        avatar_name (str): Name of the streamer or status message (optional)
        recording_filename (str): Recording filename (filled by nox.py)
    """
    try:
        log_path = os.path.join(BASE_DIR, "OBS1.txt")
        
        # Format line differently based on whether we have avatar check data
        if avatar_name is not None and viewer_count_at_avatar_check is not None and like_count_at_avatar_check is not None:
            # Append stage - update existing entry with avatar check data
            # Format: stream_id|timestamp|initial_count|batch_number|updated_viewer_count|like_count|avatar_name|filename
            log_entry = f"{stream_id}|{timestamp_initiation}|{initial_count}|{batch_number}|{viewer_count_at_avatar_check}|{like_count_at_avatar_check}|{avatar_name}|{recording_filename}\n"
        else:
            # Initial stage - log basic data
            # Format: stream_id|timestamp|initial_count|batch_number||||
            log_entry = f"{stream_id}|{timestamp_initiation}|{initial_count}|{batch_number}||||\n"
        
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(log_entry)
        print(f"Stream data logged to {log_path}")
        print(f"Log entry: {log_entry.strip()}")
    except Exception as e:
        print(f"Error logging stream data: {e}")

# Function to update an existing log entry with avatar check data
def update_log_entry_with_avatar_data(stream_id, viewer_count_at_avatar_check, like_count_at_avatar_check, avatar_name):
    """
    Update an existing log entry with avatar check data.
    
    Args:
        stream_id (int): Unique identifier for the stream
        viewer_count_at_avatar_check (int): Viewer count at avatar check
        like_count_at_avatar_check (int): Like count at avatar check
        avatar_name (str): Name of the streamer
    """
    try:
        log_path = os.path.join(BASE_DIR, "OBS1.txt")
        
        # Read all lines
        with open(log_path, "r", encoding="utf-8") as f:
            lines = f.readlines()
        
        # Find the line to update (matching stream_id) - looking from the end (most recent entry)
        updated = False
        for i in range(len(lines) - 1, -1, -1):  # Iterate backwards to find the most recent entry
            parts = lines[i].strip().split("|")
            if len(parts) >= 8 and parts[0] == str(stream_id) and not parts[4]:  # Empty viewer count field
                # Update the line with avatar check data
                parts[4] = str(viewer_count_at_avatar_check)
                parts[5] = str(like_count_at_avatar_check)
                parts[6] = avatar_name
                lines[i] = "|".join(parts) + "\n"
                updated = True
                break
        
        # Write back to file if updated
        if updated:
            with open(log_path, "w", encoding="utf-8") as f:
                f.writelines(lines)
            print(f"Updated log entry for stream_id {stream_id}")
        else:
            print(f"Could not find log entry to update for stream_id {stream_id}")
            
    except Exception as e:
        print(f"Error updating log entry: {e}")

# Function to append "DUD" status to a log entry if it was previously GOLD or PLATINUM
def append_dud_status_if_needed(stream_id):
    """
    Append "DUD" to a log entry if it was previously marked as GOLD or PLATINUM.
    
    Args:
        stream_id (int): Unique identifier for the stream
    """
    try:
        log_path = os.path.join(BASE_DIR, "OBS1.txt")
        
        # Read all lines
        with open(log_path, "r", encoding="utf-8") as f:
            lines = f.readlines()
        
        # Find the line to update (matching stream_id) - looking from the end (most recent entry)
        updated = False
        for i in range(len(lines) - 1, -1, -1):  # Iterate backwards to find the most recent entry
            parts = lines[i].strip().split("|")
            if len(parts) >= 8 and parts[0] == str(stream_id):
                # Check if the entry has GOLD or PLATINUM status in the 8th field (index 7)
                if len(parts) > 7 and parts[7] in ["GOLD", "PLATINUM"]:
                    # Append "DUD" to the status
                    if parts[7]:
                        parts[7] = parts[7] + " DUD"
                    else:
                        parts[7] = "DUD"
                    lines[i] = "|".join(parts) + "\n"
                    updated = True
                    break
        
        # Write back to file if updated
        if updated:
            with open(log_path, "w", encoding="utf-8") as f:
                f.writelines(lines)
            print(f"Appended DUD status to log entry for stream_id {stream_id}")
        else:
            print(f"No GOLD or PLATINUM status found for stream_id {stream_id}, not appending DUD")
            
    except Exception as e:
        print(f"Error appending DUD status: {e}")


# Extract viewer count and act accordingly
def perform_viewer_check(threshold, trigger_time, recording_start_time, save_name, batch_number, stream_id):
    global stream_counter, manual_threshold_passed

    # If manual threshold was passed via PT button, skip this check
    if manual_threshold_passed:
        print(f"Manual threshold passed flag set - skipping {int(trigger_time / 60)}-minute viewer check.")
        return True  # Return True to indicate check is complete (as if passed)

    elapsed = time.time() - recording_start_time
    if elapsed < trigger_time:
        return False  # not time yet

    print(f"{int(trigger_time / 60)}-minute viewer check triggered. Threshold: {threshold}")
    print(f"save_name: {save_name}, batch_number: {batch_number}")
    print("Swiping to reveal overlay...")
    device.swipe(900, 1000, 100, 1000, 0.15)
    time.sleep(2)

    viewer_element = device(resourceId="com.guochao.faceshow:id/online_count_text")
    viewer_exists = viewer_element.exists()
    
    if not viewer_exists:
        print("Viewer count element not found after swipe.")
        # Log this failure
        if save_name:
            # Use the passed stream_id
            current_stream_id = stream_id
            
            timestamp_initiation = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            log_stream_data(
                stream_id=current_stream_id,
                timestamp_initiation=timestamp_initiation,
                initial_count=0,  # Not available
                batch_number=batch_number
            )
            # Update with failure info
            update_log_entry_with_avatar_data(
                stream_id=current_stream_id,
                viewer_count_at_avatar_check="N/A",
                like_count_at_avatar_check="N/A",
                avatar_name="Avatar not extracted - Viewer count element not found"
            )
        return True

    initial_text = viewer_element.info.get("text", "").strip()
    initial_count = int(parse_count(initial_text))
    print(f"Initial viewer count: {initial_count}")

    final_count = initial_count

    if initial_count >= threshold:
        print(f"Viewer count already ≥ {threshold}. Proceeding immediately.")
    else:
        print(f"Viewer count below {threshold}. Waiting for it to change...")

        while True:
            # 🛡 Stream closure safety check
            close_button = device(resourceId="com.guochao.faceshow:id/close")
            close_exists = close_button.exists()
            
            if close_exists:
                print("[SAFETY] Detected stream closure during viewer count wait. Exiting...")
                close_button.click()
                stop_recording()
                # Log this failure
                if save_name:
                    # Use the passed stream_id
                    current_stream_id = stream_id
                    
                    timestamp_initiation = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    log_stream_data(
                        stream_id=current_stream_id,
                        timestamp_initiation=timestamp_initiation,
                        initial_count=initial_count,
                        batch_number=batch_number
                    )
                    # Update with failure info
                    update_log_entry_with_avatar_data(
                        stream_id=current_stream_id,
                        viewer_count_at_avatar_check="N/A",
                        like_count_at_avatar_check="N/A",
                        avatar_name="Avatar not extracted - Stream closed during wait"
                    )
                return True

            viewer_element = device(resourceId="com.guochao.faceshow:id/online_count_text")
            viewer_exists = viewer_element.exists()
            
            if not viewer_exists:
                print("Viewer count element disappeared. Waiting...")
                time.sleep(1)
                continue

            current_text = viewer_element.info.get("text", "").strip()
            current_count = int(parse_count(current_text))

            if current_count != initial_count:
                print(f"Viewer count changed to {current_count}")
                final_count = current_count
                break

            time.sleep(1)

    if final_count >= threshold:
        if save_name:
            # Use the passed stream_id
            current_stream_id = stream_id
            
            # Get timestamp for initiation
            timestamp_initiation = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            
            # Extract avatar name from the immediately available UI element
            avatar_name = "Avatar not extracted"
            try:
                master_name_element = device(resourceId="com.guochao.faceshow:id/master_name")
                facecast_id_element = device(resourceId="com.guochao.faceshow:id/facecast_id")
                if master_name_element.exists:
                    avatar_name = master_name_element.info.get("text", "").strip()
                    if avatar_name:
                        print(f"Streamer name '{avatar_name}' obtained from master_name element")

                        # Also extract facecast ID if available
                        if facecast_id_element.exists:
                            facecast_id_text = facecast_id_element.info.get("text", "").strip()
                            if facecast_id_text:
                                print(f"Streamer ID '{facecast_id_text}' obtained from facecast_id element")
                                # Append to the streamer ID file for chronology
                                try:
                                    id_path = os.path.join(BASE_DIR, "streamer_id.txt")
                                    with open(id_path, "a", encoding="utf-8") as f:
                                        f.write(facecast_id_text + "\n")
                                    print(f"Streamer ID appended to {id_path}")
                                except Exception as e:
                                    print(f"Error appending streamer ID to file: {e}")
                            else:
                                print("Facecast ID element found but text is empty")
                        else:
                            print("Facecast ID element not found, continuing with name only")
                    else:
                        print("Master name element found but text is empty.")
                else:
                    print("Master name element not found.")
            except Exception as e:
                print(f"Error retrieving streamer name from master_name element: {e}")
            
            # Swipe to reveal overlay for second viewer count
            print("Swiping to reveal overlay for second viewer count...")
            device.swipe(900, 1000, 100, 1000, 0.15)
            time.sleep(2)
            
            # Get viewer count at avatar check time (after swipe)
            viewer_count_at_avatar_check = "N/A"
            viewer_at_check_element = device(resourceId="com.guochao.faceshow:id/online_count_text")
            if viewer_at_check_element.exists():
                viewer_at_check_text = viewer_at_check_element.info.get("text", "").strip()
                viewer_count_at_avatar_check = parse_count(viewer_at_check_text)
            
            # Update the log entry with avatar check data
            update_log_entry_with_avatar_data(
                stream_id=current_stream_id,
                viewer_count_at_avatar_check=viewer_count_at_avatar_check,
                like_count_at_avatar_check="N/A",
                avatar_name=avatar_name
            )

        # Always swipe right to hide overlay again, regardless of save_name
        print("Swiping right to hide overlay again.")
        device.swipe(200, 1000, 800, 1000, 0.15)
        time.sleep(1)

    else:
        print(f"Viewer count still below {threshold}. Exiting stream.")
        # Log this failure
        if save_name:
            # Use the passed stream_id
            current_stream_id = stream_id
            
            timestamp_initiation = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            log_stream_data(
                stream_id=current_stream_id,
                timestamp_initiation=timestamp_initiation,
                initial_count=initial_count,
                batch_number=batch_number
            )
            # Update with failure info
            update_log_entry_with_avatar_data(
                stream_id=current_stream_id,
                viewer_count_at_avatar_check="N/A",
                like_count_at_avatar_check="N/A",
                avatar_name="Avatar not extracted - Viewer count below threshold"
            )
        
        close_live_btn = device(resourceId="com.guochao.faceshow:id/close_live")
        if close_live_btn.exists():
            close_live_btn.click()
            print("Tapped close_live button to exit stream.")
        else:
            print("close_live button not found. Swiping as fallback.")
            device.swipe(900, 1000, 100, 1000, 0.15)

    return True




# Start recording and monitor stream
def start_recording(batch_number, stream_id):
    
    command = {
        "op": 6,
        "d": {
            "requestType": "StartRecord",
            "requestId": "start_recording",
            "requestData": {}
        }
    }
    send_obs_command(command)
    print("Recording started.")
    take_obs_screenshot()
    print("Screenshot taken.")

    recording_start_time = time.time()
    recording_duration = 1440  # 24-minute max stream
    start_time = time.time()

    while time.time() - start_time < recording_duration:
        print(f"[DEBUG] Time elapsed: {time.time() - recording_start_time:.2f}s")

        # Cache pop-up elements
        popup_close_button = device(resourceId="com.guochao.faceshow:id/closeIV")
        popup_close_button2 = device(resourceId="com.guochao.faceshow:id/iv_close2")
        popup_exists = popup_close_button.exists()
        popup2_exists = popup_close_button2.exists()

        if popup_exists:
            print("Found pop-up 'closeIV' button. Dismissing pop-up.")
            popup_close_button.click()
        elif popup2_exists:
            print("Found pop-up 'iv_close2' button. Dismissing pop-up.")
            popup_close_button2.click()

        # Cache close button and ivCover elements
        close_button = device(resourceId="com.guochao.faceshow:id/close")
        ivcover_element = device(resourceId="com.guochao.faceshow:id/ivCover")
        close_exists = close_button.exists()
        ivcover_exists = ivcover_element.exists()

        # Check for 'close' button
        if close_exists:
            print("Found 'close' button. Exiting stream.")
            close_button.click()
            stop_recording()
            recording_end_time = time.time()
            recording_elapsed = recording_end_time - recording_start_time
            print(f"Stream closed manually. Recording duration: {recording_elapsed:.2f} seconds.")
            return recording_elapsed

        # Check for 'ivCover' element — means stream has already ended
        if ivcover_exists:
            print("Detected 'ivCover' element. Stream already ended. Returning to main loop...")
            stop_recording()
            recording_end_time = time.time()
            recording_elapsed = recording_end_time - recording_start_time
            print(f"Stream ended via 'ivCover'. Recording duration: {recording_elapsed:.2f} seconds.")
            return recording_elapsed

        # Get thresholds from config
        like_check_thresholds = config.get("thresholds", {}).get("like_check_thresholds", {})


        time.sleep(1)

    print("Recording timer reached end of duration.")
    close_live_button = device(resourceId="com.guochao.faceshow:id/close_live")
    if close_live_button.exists():
        print("Found 'close_live' button. Exiting stream.")
        close_live_button.click()
    else:
        print("No 'close_live' button found at end. Attempting to swipe as fallback.")
        try:
            device.swipe(900, 1000, 100, 1000, 0.15)
        except Exception as e:
            print(f"Swipe failed due to error: {e}. Skipping fallback swipe.")

    stop_recording()
    recording_end_time = time.time()
    recording_elapsed = recording_end_time - recording_start_time
    print(f"Stream closed after max duration. Recording duration: {recording_elapsed:.2f} seconds.")
    return recording_elapsed









# Function to stop OBS recording
def stop_recording():
    command = {
        "op": 6,
        "d": {
            "requestType": "StopRecord",
            "requestId": "stop_recording",
            "requestData": {}
        }
    }
    send_obs_command(command)

# Function to take a screenshot using OBS
def take_obs_screenshot():
    screenshot_path = r"C:\Users\Jack\Desktop\Speculative\ss\screenshot_{}.png".format(time.strftime("%Y%m%d-%H%M%S"))
    command = {
        "op": 6,
        "d": {
            "requestType": "TakeSourceScreenshot",
            "requestId": "take_screenshot",
            "requestData": {
                "sourceName": "Buzz",  # Use the appropriate source name for Nox OBS capture
                "imgFormat": "png",
                "filePath": screenshot_path
            }
        }
    }
    send_obs_command(command)
    print(f"Screenshot command sent. Screenshot will be saved to {screenshot_path}.")

# Function to send a desktop notification and write Nox stream signal
def send_notification(title, viewer_count, batch_number):
    try:
        with open(SIGNAL_PATH, "w") as f:
            f.write("nox")
    except Exception as e:
        print(f"Failed to write stream signal file: {e}")
    # Desktop notification disabled

# Function to reset the feed by swiping down to the top
def reset_to_top():
    print("Resetting to top by swiping down 3 times...")
    for _ in range(4):
        device.swipe(500, 300, 500, 2000, 0.04)
        time.sleep(1)
    print("Feed reset to the top.")

# Function to extract viewer counts and stream titles
def extract_viewer_counts(seen_counts, batch_counts, viewer_counter):
    print(f"Extracting viewer counts, viewer_counter: {viewer_counter}")
    try:
        viewer_elements = list(device(resourceId="com.guochao.faceshow:id/tvOnlineCount"))
        title_elements = list(device(resourceId="com.guochao.faceshow:id/tvInfo"))
        address_elements = list(device(resourceId="com.guochao.faceshow:id/address"))

        # Check minimum required elements (viewer count and title)
        if not viewer_elements or not title_elements:
            print("Required UI elements not found")
            return batch_counts, viewer_counter, False  # Return False for early reset flag
            
        # Get the minimum count to avoid index errors
        min_count = min(len(viewer_elements), len(title_elements))

        # If address elements exist, use them; otherwise default to empty
        address_count = len(address_elements)

        for i in range(min(min_count, 10)):
            # Stop if we've reached the end of the cycle (100 streams)
            if viewer_counter >= 100:
                print(f"Reached end of cycle (100 streams). Stopping extraction.")
                break
                
            try:
                viewer_element = viewer_elements[i]
                title_element = title_elements[i]

                # Safely handle address element (may not exist)
                nationality = "Unknown"
                if i < address_count:
                    try:
                        nationality = address_elements[i].info.get("text", "").strip()
                    except:
                        nationality = "Unknown"

                viewer_count_text = viewer_element.info.get("text", "").strip()
                viewer_count_value = int(parse_count(viewer_count_text))

                print(f"Viewer Count: {viewer_count_value}")

                batch_number = viewer_counter // 10
                if batch_number not in batch_counts:
                    batch_counts[batch_number] = []
                batch_counts[batch_number].append((viewer_count_value, title_element, nationality))

                # Check if we need to open this stream (includes blacklist check)
                should_reset, is_blacklisted = check_thresholds(batch_number, viewer_count_value, title_element, nationality, viewer_element)

                # Only log to raw.json if NOT blacklisted
                if not is_blacklisted:
                    log_raw_viewer_count(viewer_count_value, batch_number)

                # If a long recording was detected, return early to trigger cycle reset
                if should_reset:
                    print("Long recording detected. Triggering early cycle restart.")
                    return batch_counts, viewer_counter, True  # Return True for early reset flag

                viewer_counter += 1
            except Exception as e:
                print(f"Error processing stream element {i}: {e}")
                continue
    except Exception as e:
        print(f"Error in extract_viewer_counts: {e}")

    return batch_counts, viewer_counter, False  # Return False for early reset flag

# Function to check thresholds and trigger stream actions (ANOMALY-BASED)
def check_thresholds(batch_number, viewer_count, title_element, nationality, viewer_element):
    """
    Anomaly-based stream selection.
    Uses the CURRENT stream_position (before incrementing) to check against that bucket's stats.
    
    Returns:
        tuple: (should_reset, is_blacklisted)
            - should_reset: True if a long recording was detected (triggers early cycle restart)
            - is_blacklisted: True if the stream was blacklisted (should not log to raw.json)
    """
    global stream_position

    title_text = title_element.info.get("text", "").strip()

    # Add viewer count to raw data pool and update that bucket's stats
    # Uses current stream_position to determine which bucket this belongs to
    add_to_bucket(viewer_count, stream_position)

    # Reload config for dynamic thresholds and blacklist
    global config
    config = load_config()

    # Get current anomaly threshold from config (using correct block)
    dynamic_threshold = config.get("anomaly_detection", {}).get("anomaly_threshold", 3.0)

    # Check blacklist (still enforced regardless of anomaly detection)
    blacklist_enabled = config.get("blacklist", {}).get("enabled", True)
    is_blacklisted = False

    if blacklist_enabled:
        current_blacklisted_words = config.get("blacklist", {}).get("blacklisted_words", [])
        current_blacklisted_emojis = config.get("blacklist", {}).get("blacklisted_emojis", [])
        current_blacklisted_countries = config.get("blacklist", {}).get("blacklisted_african_countries", [])
        current_muted_words = config.get("blacklist", {}).get("muted_words", [])
        current_muted_emojis = config.get("blacklist", {}).get("muted_emojis", [])
        current_muted_countries = config.get("blacklist", {}).get("muted_countries", [])

        # Check for blacklisted words (excluding muted ones)
        active_blacklisted_words = [word for word in current_blacklisted_words if word not in current_muted_words]
        is_blacklisted = is_blacklisted or any(word in title_text for word in active_blacklisted_words)

        # Check for blacklisted emojis (excluding muted ones)
        active_blacklisted_emojis = [emoji for emoji in current_blacklisted_emojis if emoji not in current_muted_emojis]
        is_blacklisted = is_blacklisted or any(emoji in title_text for emoji in active_blacklisted_emojis)

        # Check for blacklisted countries (excluding muted ones) if blacklist_africa is enabled
        if blacklist_africa:
            active_blacklisted_countries = [country for country in current_blacklisted_countries if country not in current_muted_countries]
            is_blacklisted = is_blacklisted or nationality in active_blacklisted_countries

    if is_blacklisted:
        print(f"[{stream_position}/100] Blacklisted: '{title_text}' ({nationality})")
        advance_stream_position()  # Still advance position even for blacklisted streams
        return False, True  # should_reset=False, is_blacklisted=True

    # During warmup phase, skip anomaly detection
    if not warmup_complete:
        cycles_remaining = WARMUP_CYCLES - cycles_completed
        print(f"[{stream_position}/100] Warmup: {cycles_remaining} cycles left. Count={viewer_count}")
        advance_stream_position()  # Still advance position during warmup
        return False, False  # should_reset=False, is_blacklisted=False

    # Compute anomaly score and determine if this stream is anomalous
    # Uses CURRENT stream_position (before incrementing) to get correct bucket stats
    is_anomalous, score, context_median, context_mad, bucket_id = is_anomaly(viewer_count, stream_position)

    # Use the dynamic threshold for decision
    is_triggered = score >= dynamic_threshold

    print(f"[{stream_position}/100] Anomaly Check: Score={score:.2f}, Threshold={dynamic_threshold}, Count={viewer_count}, "
          f"Median={context_median:.1f}, MAD={context_mad:.1f}")

    if is_triggered:
        print(f"ANOMALY: Opening stream '{title_text}' with {viewer_count} viewers "
              f"(position={stream_position}, bucket={bucket_id}, score={score:.2f})")
        # Write viewer count to viewers1.txt for tandemselect.py display
        try:
            viewers_path = os.path.join(BASE_DIR, "viewers1.txt")
            with open(viewers_path, "w", encoding="utf-8") as f:
                f.write(str(viewer_count))
            print(f"Written to viewers1.txt: {viewer_count}")
        except Exception as e:
            print(f"Error writing viewers1.txt: {e}")
        # Write batch number to batch1.txt for tandemselect.py display
        try:
            batch_path = os.path.join(BASE_DIR, "batch1.txt")
            with open(batch_path, "w", encoding="utf-8") as f:
                f.write(str(batch_number))
            print(f"Written to batch1.txt: {batch_number}")
        except Exception as e:
            print(f"Error writing batch1.txt: {e}")
        result = open_correct_stream(viewer_count, title_element, batch_number, nationality, viewer_element)
        advance_stream_position()  # Advance position after opening stream
        return result, False  # should_reset=result, is_blacklisted=False
    else:
        advance_stream_position()  # Advance position if not triggered
        return False, False  # should_reset=False, is_blacklisted=False


# Function to swipe right after opening a stream
def swipe_right_after_opening():
    time.sleep(0.5)

# Attempt to fetch the live_fb_count value up to 5 times
def try_fetch_fb_count(attempts=5, delay=0.15):
    fb_path = os.path.join(BASE_DIR, "fb_count1.txt")
    last_valid = "0"
    for i in range(attempts):
        try:
            fb_element = device(resourceId="com.guochao.faceshow:id/live_fb_count")
            fb_exists = fb_element.exists

            if fb_exists:
                raw_text = fb_element.info.get("text", "").strip()
                if raw_text:
                    parsed = parse_count(raw_text)
                    print(f"Attempt {i+1}: Found '{raw_text}' -> {parsed}")
                    last_valid = parsed
                    with open(fb_path, "w", encoding="utf-8") as f:
                        f.write(parsed)
                    return last_valid  # Exit early on success
                else:
                    print(f"Attempt {i+1}: Text empty.")
            else:
                print(f"Attempt {i+1}: Element not found.")
        except Exception as e:
            print(f"Attempt {i+1} exception: {e}")
        time.sleep(delay)
    return last_valid

# Global variable for threshold monitoring
manual_threshold_passed = False

# Function to tap on an element with an offset to avoid ad hotspots
def tap_on_anomaly(viewer_element):
    # Cache initial existence check
    exists_now = viewer_element.exists()

    if not exists_now:
        print("Viewer element does not exist. Skipping tap.")
        return

    # Before tapping on any stream, ensure we're on the Latest tab
    latest_tab = device(resourceId="com.guochao.faceshow:id/text_view", text="Latest")
    if latest_tab.exists():
        print("Tapping on Latest tab before tapping on stream.")
        latest_tab.click()

    # Attempt to tap the element with verification
    max_tap_attempts = 3
    tap_success = False

    for attempt in range(max_tap_attempts):
        if not exists_now:
            print(f"Viewer element does not exist during tap attempt {attempt + 1}.")
            break

        # Get element bounds and calculate offset click position
        bounds = viewer_element.info["bounds"]
        x = (bounds["left"] + bounds["right"]) // 2 - 200  # Offset 200px to the left
        y = (bounds["top"] + bounds["bottom"]) // 2  # Middle vertically
        device.click(x, y)
        print(f"Tap attempt {attempt + 1}: Tapped with offset on the anomaly UI element at ({x}, {y}).")

        # Check immediately if stream has already ended
        close_button = device(resourceId="com.guochao.faceshow:id/close")
        if close_button.exists():
            print("Stream has already ended (close button detected immediately after tapping). Treating as ended live loop.")
            close_button.click()
            clear_overlap_file()  # Clear overlap file when stream ends
            return False  # Return False to signal stream was ended

        # Check if ivCover is now visible (indicating successful tap)
        ivcover_element = device(resourceId="com.guochao.faceshow:id/ivCover")
        if ivcover_element.exists():
            print("Tap verified: ivCover element detected.")
            tap_success = True
            break
        else:
            print(f"Tap verification failed: ivCover not detected after tap attempt {attempt + 1}.")

        # Refresh existence check for next iteration
        exists_now = viewer_element.exists()

    if not tap_success:
        print("All tap attempts failed. Proceeding with like count monitoring.")

    # Fetch and save the count properly
    try:
        fb_text = try_fetch_fb_count()
        fb_path = os.path.join(BASE_DIR, "fb_count1.txt")
        with open(fb_path, "w", encoding="utf-8") as f:
            f.write(fb_text)
        print(f"Saved live_fb_count to {fb_path}")
    except Exception as e:
        print(f"Error retrieving or saving live_fb_count: {e}")

    # Reset manual threshold passed flag for new stream
    global manual_threshold_passed
    manual_threshold_passed = False

    # Swipe right immediately to hide the UI overlay - no waiting for name extraction
    print("Swiping right to hide chat HUD immediately...")
    device.swipe(200, 1000, 800, 1000, 0.15)
    time.sleep(0.3)

    # Extract only the streamer ID AFTER the swipe (ID is always visible)
    facecast_id_text = ""
    try:
        facecast_id_element = device(resourceId="com.guochao.faceshow:id/facecast_id")
        if facecast_id_element.exists:
            facecast_id_text = facecast_id_element.info.get("text", "").strip()
            if facecast_id_text:
                print(f"Successfully extracted facecast ID: {facecast_id_text}")
                # Write ID to streamer_id.txt
                try:
                    id_path = os.path.join(BASE_DIR, "streamer_id.txt")
                    with open(id_path, "w", encoding="utf-8") as f:
                        f.write(facecast_id_text)
                    print(f"Streamer ID written to {id_path}")
                except Exception as e:
                    print(f"Error writing streamer ID to file: {e}")
                # Also write ID to overlap.txt for overlap detection
                write_to_overlap_file(facecast_id_text)
            else:
                print("Facecast ID element found but text is empty")
                write_to_overlap_file("")
        else:
            print("Facecast ID element not found")
            write_to_overlap_file("")
    except Exception as e:
        print(f"Error extracting facecast ID: {e}")
        write_to_overlap_file("")
    
    return True  # Return True to indicate stream was opened successfully

# Function A "start_recording_signal function that only tells OBS to start recording.
def start_recording_signal():
    command = {
        "op": 6,
        "d": {
            "requestType": "StartRecord",
            "requestId": f"start_recording_{int(time.time())}",
            "requestData": {}
        }
    }
    send_obs_command(command)
    print("Immediate recording signal sent to OBS.")
    
    # Write a signal file to notify nox.py that recording has started
    try:
        signal_path = os.path.join(BASE_DIR, "recording_started.txt")
        with open(signal_path, "w") as f:
            f.write(str(time.time()))
        print("Recording start signal file written.")
    except Exception as e:
        print(f"Failed to write recording start signal file: {e}")
    
# Function to open the correct stream (with existence check)
def open_correct_stream(viewer_count, title_element, batch_number, nationality, viewer_element):
    global stream_counter
    
    title_text = title_element.info.get("text", "").strip()
    print(f"Attempting to open stream '{title_text}' ({nationality}) for recording...")
    print(f"Viewer count: {viewer_count}, Batch number: {batch_number}")

    if not title_element.exists():
        print("Title element does not exist. Aborting stream open.")
        return False  # Return False to indicate no reset needed

    # Before opening any stream, ensure we're on the Latest tab
    latest_tab = device(resourceId="com.guochao.faceshow:id/text_view", text="Latest")
    if latest_tab.exists():
        print("Tapping on Latest tab before opening stream.")
        latest_tab.click()
        time.sleep(0.3)  # Short delay to ensure tab switch

    # Format fb_count.txt BEFORE tapping
    try:
        fb_text = str(viewer_count)
        combined = f"{fb_text}|{nationality}"
        fb_path = os.path.join(BASE_DIR, "fb_count.txt")
        with open(fb_path, "w", encoding="utf-8") as f:
            f.write(combined)
        print(f"Saved fb_count to {fb_path}: {combined}")
    except Exception as e:
        print(f"Error writing fb_count: {e}")

    # Get unique stream ID and log initial data immediately
    stream_counter += 1
    current_stream_id = stream_counter
    
    # Get timestamp for initiation
    timestamp_initiation = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    
    # Log initial data immediately
    log_stream_data(
        stream_id=current_stream_id,
        timestamp_initiation=timestamp_initiation,
        initial_count=viewer_count,  # Use the viewer count that triggered recording
        batch_number=batch_number
    )

    send_notification(title_text, viewer_count, batch_number)
    start_recording_signal()  # Fire OBS command immediately

    # Tap on the viewer count element instead of the title element
    tap_success = tap_on_anomaly(viewer_element)
    
    # Check if tap_on_anomaly detected an ended stream and returned False
    if tap_success is False:
        print("Stream was already ended. Aborting open_correct_stream without recording.")
        return False  # Don't start recording, just return
    
    time.sleep(1.5)  # Let the stream UI load fully

    # Log anomaly data to data_log.txt after fb_count is fetched
    try:
        fb_path = os.path.join(BASE_DIR, "fb_count1.txt")
        fb_count = "0"
        if os.path.exists(fb_path):
            with open(fb_path, "r", encoding="utf-8") as f:
                fb_count = f.read().strip()
        data_log_path = os.path.join(BASE_DIR, "data_log.txt")
        with open(data_log_path, "a", encoding="utf-8") as f:
            f.write(f"{batch_number}|{viewer_count}|{fb_count}\n")
        print(f"Logged anomaly to data_log.txt: {batch_number}|{viewer_count}|{fb_count}")
    except Exception as e:
        print(f"Error logging to data_log.txt: {e}")

    swipe_right_after_opening()
    recording_duration = start_recording(batch_number, current_stream_id)  # Pass both batch number and stream ID

    # Check if recording duration exceeds 180 seconds
    should_reset_feed = recording_duration >= 180

    close_button = device(resourceId="com.guochao.faceshow:id/close")
    if close_button.exists():
        print("Found 'close' button. Exiting stream.")
        close_button.click()
        print("Closed stream after tapping 'close' button.")
    print(f"Stream recorded and closed successfully. Recording duration: {recording_duration:.2f} seconds. Continuing...")

    # Return whether we should reset the entire cycle
    return should_reset_feed

# Function to send a desktop notification, write the signal for Nox, and log to Notes1.txt
def send_notification(title, viewer_count, batch_number):
    try:
        # Write signal file for Nox
        with open(SIGNAL_PATH, "w") as f:
            f.write("nox")
    except Exception as e:
        print(f"Failed to write stream signal file: {e}")

    # Log to Notes1.txt
    try:
        notes_path = os.path.join(BASE_DIR, "Notes1.txt")
        with open(notes_path, "a", encoding="utf-8") as notes_file:
            timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
            notes_file.write(f"[{timestamp}] Batch: {batch_number} | Title: {title} | Viewer Count: {viewer_count}\n")
        print(f"Logged stream info to {notes_path}")
    except Exception as e:
        print(f"Failed to write to Notes1.txt: {e}")

    # Desktop notification disabled

# Function to reset the feed by swiping down to the top
def reset_to_top():
    # Tap on "Latest" tab to ensure we're on the correct tab
    latest_tab = device(resourceId="com.guochao.faceshow:id/text_view", text="Latest")
    if latest_tab.exists():
        print("Tapping on Latest tab to ensure correct tab is selected.")
        latest_tab.click()
        time.sleep(0.5)
    
    # Check if "Latest" tab is selected before resetting
    latest_tab = device(resourceId="com.guochao.faceshow:id/text_view", text="Latest")
    nearby_tab = device(resourceId="com.guochao.faceshow:id/text_view", text="Nearby")
    party_tab = device(resourceId="com.guochao.faceshow:id/text_view", text="Party")
    
    # Cache existence and selection states
    latest_exists = latest_tab.exists()
    nearby_exists = nearby_tab.exists()
    party_exists = party_tab.exists()
    
    latest_selected = latest_exists and latest_tab.info.get("selected", False)
    nearby_selected = nearby_exists and nearby_tab.info.get("selected", False)
    party_selected = party_exists and party_tab.info.get("selected", False)
    
    # If "Latest" is not selected, we need to swipe to get back to it
    if not latest_selected:
        print("Latest tab is not selected. Checking current tab...")
        
        # Check if "Nearby" is selected
        if nearby_selected:
            print("Nearby tab is selected. Swiping once to get to Latest.")
            device.swipe(300, 1000, 100, 1000, 0.1)  # Swipe from right to left
            time.sleep(1)
        # Check if "Party" is selected
        elif party_selected:
            print("Party tab is selected. Swiping twice to get to Latest.")
            device.swipe(300, 1000, 100, 1000, 0.1)  # First swipe
            time.sleep(1)
            device.swipe(300, 1000, 100, 1000, 0.1)  # Second swipe
            time.sleep(1)
        else:
            print("Unknown tab is selected. Attempting to get back to Latest with one swipe.")
            device.swipe(300, 1000, 100, 1000, 0.1)
            time.sleep(1)
    
    # Now perform the normal reset swipes
    print("Resetting to top by swiping down 4 times...")
    for _ in range(6):
        device.swipe(500, 300, 500, 2000, 0.04)
        time.sleep(1)
    print("Feed reset to the top.")

# Function to perform initial swipes down to reset the feed
def initial_swipe_down():
    print("Performing initial swipe down to reset the feed...")
    for _ in range(0):
        device.swipe(500, 300, 500, 2000, 0.04)
        time.sleep(0)
    print("Initial swipe down completed. Starting main loop...")

# Function to handle incoming WebSocket commands
async def handle_command(websocket, path):
    global device
    try:
        async for message in websocket:
            print(f"Received command: {message}")
            command = json.loads(message)
            action = command.get("action")
            params = command.get("params", {})
            if action == "tap":
                resource_id = params.get("resourceId")
                if resource_id:
                    element = device(resourceId=resource_id)
                    if element.exists():
                        element.click()
                        print(f"Tapped on element with resourceId: {resource_id}")
                    else:
                        print(f"Element with resourceId: {resource_id} not found.")
                else:
                    print("No resourceId provided for tap action.")
            elif action == "swipe":
                start_x = params.get("start_x")
                start_y = params.get("start_y")
                end_x = params.get("end_x")
                end_y = params.get("end_y")
                duration = params.get("duration", 0.5)
                if start_x is not None and start_y is not None and end_x is not None and end_y is not None:
                    device.swipe(start_x, start_y, end_x, end_y, duration)
                    print(f"Swiped from ({start_x}, {start_y}) to ({end_x}, {end_y}) with duration {duration}s")
                else:
                    print("Incomplete swipe parameters provided.")
            elif action == "like_threshold_passed":
                print("Received like threshold passed signal. Performing UI swipe gesture.")
                # Perform the UI swipe gesture (same as the one near the start of a recording)
                # This is the swipe to reveal the overlay
                device.swipe(900, 1000, 100, 1000, 0.15)
                time.sleep(2)
                # Then swipe right to hide the overlay again
                device.swipe(200, 1000, 800, 1000, 0.15)
                print("UI swipe gesture completed.")
            elif action == "pass_all_thresholds":
                print("Received pass all thresholds signal. Performing UI swipe gesture and setting flag.")
                # Perform the UI swipe gesture (same as the one near the start of a recording)
                # This is the swipe to reveal the overlay
                device.swipe(900, 1000, 100, 1000, 0.15)
                time.sleep(2)
                # Then swipe right to hide the overlay again
                device.swipe(200, 1000, 800, 1000, 0.15)
                print("UI swipe gesture completed.")
                # Set flag to indicate ALL thresholds should be passed
                global manual_threshold_passed
                manual_threshold_passed = True
                print("Manual threshold passed flag set - all remaining threshold checks will be skipped.")
            elif action == "connect_device":
                device = connect_to_device()
            elif action == "start_recording":
                start_recording()
            elif action == "stop_recording":
                stop_recording()
            else:
                print(f"Unknown action: {action}")
    except Exception as e:
        print(f"Error handling command: {e}")

# Function to start the WebSocket server on port 8765
def start_websocket_server():
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    start_server = websockets.serve(handle_command, "localhost", 8765)
    loop.run_until_complete(start_server)
    print("WebSocket server started on ws://localhost:8765")
    loop.run_forever()

# Main function
def main():
    global device, stream_position, cycles_completed

    # Load persistent bucket history for anomaly detection (also loads raw data)
    load_bucket_history()

    connect_to_obs()
    import threading
    websocket_thread = threading.Thread(target=start_websocket_server)
    websocket_thread.daemon = True
    websocket_thread.start()

    num_cycles = 1000000

    for cycle in range(num_cycles):
        print(f"Starting cycle {cycle}")
        # Perform initial reset at the beginning of each cycle
        initial_swipe_down()

        seen_counts = set()
        batch_counts = {}
        viewer_counter = 0
        cycle_complete_early = False  # Flag to track if we need to restart cycle early

        while viewer_counter < 100 and not cycle_complete_early:
            try:
                batch_counts, viewer_counter, cycle_complete_early = extract_viewer_counts(seen_counts, batch_counts, viewer_counter)
            except u2.exceptions.ConnectError:
                print("ADB connection lost. Reconnecting...")
                device = connect_to_device()

            # If a stream was opened and we're continuing the cycle, check the tab before swiping
            if cycle_complete_early:
                # Tap on "Latest" tab to ensure we're on the correct tab
                latest_tab = device(resourceId="com.guochao.faceshow:id/text_view", text="Latest")
                if latest_tab.exists():
                    print("Tapping on Latest tab during early cycle completion.")
                    latest_tab.click()
                    time.sleep(0.5)

                # Check if "Latest" tab is selected before continuing
                latest_tab = device(resourceId="com.guochao.faceshow:id/text_view", text="Latest")
                nearby_tab = device(resourceId="com.guochao.faceshow:id/text_view", text="Nearby")
                party_tab = device(resourceId="com.guochao.faceshow:id/text_view", text="Party")

                # Cache existence and selection states
                latest_exists = latest_tab.exists()
                nearby_exists = nearby_tab.exists()
                party_exists = party_tab.exists()

                latest_selected = latest_exists and latest_tab.info.get("selected", False)
                nearby_selected = nearby_exists and nearby_tab.info.get("selected", False)
                party_selected = party_exists and party_tab.info.get("selected", False)

                # If "Latest" is not selected, we need to swipe to get back to it
                if not latest_selected:
                    print("Latest tab is not selected. Checking current tab...")

                    # Check if "Nearby" is selected
                    if nearby_selected:
                        print("Nearby tab is selected. Swiping once to get to Latest.")
                        device.swipe(300, 1000, 100, 1000, 0.1)  # Swipe from right to left
                        time.sleep(1)
                    # Check if "Party" is selected
                    elif party_selected:
                        print("Party tab is selected. Swiping twice to get to Latest.")
                        device.swipe(300, 1000, 100, 1000, 0.1)  # First swipe
                        time.sleep(1)
                        device.swipe(300, 1000, 100, 1000, 0.1)  # Second swipe
                        time.sleep(1)
                    else:
                        print("Unknown tab is selected. Attempting to get back to Latest with one swipe.")
                        device.swipe(300, 1000, 100, 1000, 0.1)
                        time.sleep(1)

            # Only swipe if we haven't triggered early cycle completion
            if not cycle_complete_early and viewer_counter < 100:
                # Tap on "Latest" tab to ensure we're on the correct tab before swiping
                latest_tab = device(resourceId="com.guochao.faceshow:id/text_view", text="Latest")
                if latest_tab.exists():
                    print("Tapping on Latest tab before swiping to next set of streams.")
                    latest_tab.click()
                    time.sleep(0.5)

                # Swipe to next set of streams
                device.swipe(500, 1649, 500, 96, 0.5)
                time.sleep(1)

        # Handle cycle completion (normal or early)
        if cycle_complete_early:
            # Early cycle completion (stream watched for 3+ minutes)
            # MUST reset bucket state to maintain alignment!
            print(f"Cycle {cycle} completed early at position {stream_position}. Resetting bucket state...")

            # Count this as a completed cycle for bucket history purposes
            cycles_completed += 1

            # Reset stream position for next cycle
            stream_position = 0

            # Save the updated cycle count and raw data
            save_bucket_history()

            print(f"Bucket state reset: cycles_completed={cycles_completed}, stream_position={stream_position}")
        else:
            # Normal cycle completion (all 100 streams processed)
            save_raw_data()  # Save raw data at end of each full cycle
            reset_to_top()

if __name__ == "__main__":
    device = connect_to_device()
    main()