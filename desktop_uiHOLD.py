import json
import os
import shutil
import socket
import subprocess
import threading
import time
import tkinter as tk
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, ttk


HIT_VIEWERS = 100
DEFAULT_REFRESH_SECONDS = 60
MIN_REFRESH_SECONDS = 30
SOURCE_TIKTOK = "TikTok"
SOURCE_BUZZCAST = "BuzzCast Latest"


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
        query = urllib.parse.urlencode({"max_pages": "20"})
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
        columns = ("creator", "viewers", "duration", "followers")
        self.tree = ttk.Treeview(table_frame, columns=columns, show="headings", selectmode="browse")
        self.tree.heading("creator", text="LIVE")
        self.tree.heading("viewers", text="VIEWERS")
        self.tree.heading("duration", text="DURATION")
        self.tree.heading("followers", text="FOLLOWERS")
        self.tree.column("creator", width=116, minwidth=85, anchor="w", stretch=True)
        self.tree.column("viewers", width=70, minwidth=58, anchor="e", stretch=False)
        self.tree.column("duration", width=84, minwidth=75, anchor="center", stretch=False)
        self.tree.column("followers", width=86, minwidth=68, anchor="e", stretch=False)
        self.tree.tag_configure("quiet", foreground="#b7bac4")
        self.tree.tag_configure("hit", foreground="#53c8ff")
        self.tree.tag_configure("high", foreground="#ffc857")
        self.tree.tag_configure("top", foreground="#ff718a")
        self.tree.bind("<Double-1>", self.open_selected_stream)
        scrollbar = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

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
        try:
            data = self.backend.pull(source)
            try:
                self.root.after(0, self.apply_pull_result, data, None, source)
            except tk.TclError:
                pass
        except Exception as error:
            try:
                self.root.after(0, self.apply_pull_result, None, str(error), source)
            except tk.TclError:
                pass

    def apply_pull_result(self, data, error, source=None):
        if self.closed:
            return
        self.pull_in_progress = False
        self.pull_button.configure(state="normal")
        self.source_combo.configure(state="readonly")
        source = source or self.source_var.get()
        self.current_source = source
        if error:
            self.status_label.configure(text=f"{source} refresh failed: {error}")
            self.schedule_auto_refresh()
            return

        self.streams = data.get("streams") or []
        self.streams.sort(key=lambda stream: room_viewers(stream_room(stream, source)), reverse=True)
        new_hits = []
        for stream in self.streams:
            room = stream_room(stream, source)
            if not passes_follower_limit(room_followers(room), self.maximum_followers()):
                continue
            identifier = room_identifier(room, stream)
            hit_key = f"{source}:{identifier}"
            if identifier and room_viewers(room) >= HIT_VIEWERS and hit_key not in self.hit_notified:
                self.hit_notified.add(hit_key)
                new_hits.append((room, stream))
        if new_hits:
            room, stream = new_hits[0]
            owner = room.get("owner") or {}
            creator = owner.get("display_id") or owner.get("nickname") or "LIVE"
            prefix = "@" if source == SOURCE_TIKTOK else ""
            self.hit_label.configure(text=f"HIT: {prefix}{creator} · {room_viewers(room):,} viewers")
            self.root.bell()

        self.render_streams()
        pulled_at = data.get("pulled_at")
        try:
            pulled_time = datetime.fromisoformat(pulled_at.replace("Z", "+00:00")).astimezone().strftime("%H:%M:%S")
        except (AttributeError, TypeError, ValueError, OverflowError):
            pulled_time = time.strftime("%H:%M:%S")
        self.status_label.configure(
            text=f"{len(self.visible_rooms)} shown / {len(self.streams)} active · updated {pulled_time}"
        )
        self.schedule_auto_refresh()

    def render_streams(self):
        if not hasattr(self, "tree"):
            return
        for item in self.tree.get_children():
            self.tree.delete(item)
        self.visible_rooms.clear()
        maximum = self.maximum_followers()
        source = self.current_source

        for stream in self.streams:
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
            follower_text = "?" if followers is None else f"{followers:,}"
            creator_text = f"@{creator}" if source == SOURCE_TIKTOK else creator
            iid = ("buzzcast-" if source == SOURCE_BUZZCAST else "tiktok-") + identifier
            self.tree.insert(
                "",
                "end",
                iid=iid,
                values=(creator_text, f"{viewers:,}", duration_text(room.get("start_time")), follower_text),
                tags=(viewer_band(viewers),),
            )
            self.visible_rooms[iid] = room

    def maximum_followers(self):
        try:
            return max(0, int(self.max_followers_var.get() or "0"))
        except ValueError:
            return 0

    def update_durations(self):
        if self.closed:
            return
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
        owner = room.get("owner") or {}
        if room.get("_source") == SOURCE_BUZZCAST:
            try:
                open_url_in_existing_chrome(room.get("share_url"))
            except (OSError, RuntimeError, ValueError) as error:
                self.status_label.configure(text=str(error))
                return
            self.status_label.configure(text="Opened BuzzCast LIVE in a new tab in your existing Chrome window.")
            return
        handle = owner.get("display_id")
        try:
            open_live_in_existing_chrome(handle)
        except (OSError, RuntimeError, ValueError) as error:
            self.status_label.configure(text=str(error))
            return
        self.status_label.configure(text=f"Opened @{handle} in a new tab in your existing Chrome window.")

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
