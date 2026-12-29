"""Launcher for the gotiktoklive desktop UI.

Run this instead of desktop_ui.py directly. It launches the app and
automatically restarts it whenever desktop_ui.py changes on disk, so
dropping an updated script into this folder takes effect without you
having to close and reopen the app manually.

Usage:
    python run_gotiktoklive.py

Drop a new desktop_ui.py next to this launcher and, within about a
second, the app restarts on the new code. Close the app window and the
launcher exits with it.
"""

import hashlib
import os
import subprocess
import sys
import time
from pathlib import Path

# The app script this launcher runs and watches. Resolved next to this
# launcher so it works regardless of the current working directory.
APP_SCRIPT = Path(__file__).resolve().with_name("desktop_ui.py")

# How often to check the app script for changes while the app runs.
POLL_SECONDS = 1.0

# Grace period after detecting a change, to let the file write finish.
RELOAD_GRACE = 1.5


def _timestamp():
    return time.strftime("%H:%M:%S")


def script_signature():
    """Hash the app script so any change (content or otherwise) is caught."""
    try:
        return hashlib.sha256(APP_SCRIPT.read_bytes()).hexdigest()
    except OSError:
        return None


def kill_tree(proc):
    """Terminate the app and its child backend process.

    On Windows, taskkill /T kills the whole process tree, which also stops
    the Go feed-service backend the app spawns, so no backend is orphaned
    on reload. On other platforms, fall back to terminate().
    """
    if os.name == "nt" and proc.poll() is None:
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
            capture_output=True,
            text=True,
        )
    else:
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


def main():
    if not APP_SCRIPT.is_file():
        print(f"ERROR: app script not found: {APP_SCRIPT}")
        sys.exit(1)

    print(f"Launching {APP_SCRIPT.name} - auto-reloads when the file changes.")
    print("Drop a new desktop_ui.py here and this launcher restarts the app.")

    target = script_signature()

    while True:
        print(f"\n[{_timestamp()}] starting app...")
        proc = subprocess.Popen(
            [sys.executable, "-u", str(APP_SCRIPT)],
            cwd=str(APP_SCRIPT.parent),
        )

        need_reload = False
        while True:
            try:
                proc.wait(timeout=POLL_SECONDS)
                break  # app exited on its own (e.g. user closed the window)
            except subprocess.TimeoutExpired:
                sig = script_signature()
                if sig is not None and sig != target:
                    print(
                        f"[{_timestamp()}] desktop_ui.py changed - "
                        "reloading with the new code..."
                    )
                    kill_tree(proc)
                    time.sleep(RELOAD_GRACE)
                    target = script_signature() or target
                    need_reload = True
                    break

        if not need_reload:
            print(
                f"\n[{_timestamp()}] app exited (code {proc.returncode}); "
                "stopping launcher."
            )
            break

    print("Launcher stopped.")


if __name__ == "__main__":
    main()
