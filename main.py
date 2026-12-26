"""
The OG Downloader - small GUI for yt-dlp (Windows, macOS, Linux)

Run it:      python og_downloader.py      (macOS / Linux: python3 og_downloader.py)
             On Windows you can also just double-click it.
Shortcut:    the button inside the app adds it to your Desktop (Windows),
             Applications folder (macOS) or app menu (Linux).

Needs Python 3.10+ with Tkinter.

Paste a link from YouTube, TikTok, Instagram, Facebook, X/Twitter, Snapchat,
LinkedIn, Reddit, Vimeo, Twitch, Pinterest, Dailymotion and well over a
thousand other sites (anything yt-dlp supports).

Tick "Download the whole playlist" to grab every video of a playlist. They are
saved in their own folder, numbered in playlist order.

Everything it needs (yt-dlp, ffmpeg, a JavaScript runtime) is installed
automatically the first time you press Download, into the app's own private
folder (~/.og_downloader). Your system Python is left untouched. yt-dlp is also kept up to
date automatically, because websites change often.

If a site says "Sign in to confirm you're not a bot" or "login required", pick
your browser in the "Browser login" box. The app then borrows your login from
that browser (make sure you're logged in to that site there).
"""

import importlib
import json
import os
import plistlib
import queue
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, font as tkfont, messagebox, ttk

# pythonw.exe has no console, so stdout/stderr can be None. Make them safe.
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w")

IS_WINDOWS = os.name == "nt"
IS_MAC = sys.platform == "darwin"

APP_NAME = "The OG Downloader"
SCRIPT_PATH = os.path.abspath(__file__)
SCRIPT_DIR = os.path.dirname(SCRIPT_PATH)
DEFAULT_DIR = os.path.join(os.path.expanduser("~"), "Movies" if IS_MAC else "Videos",
                           "OG Downloads")
SETTINGS_FILE = os.path.join(os.path.expanduser("~"), ".og_downloader.json")
OLD_SETTINGS_FILE = os.path.join(os.path.expanduser("~"), ".yt_downloader_gui.json")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
UPDATE_EVERY_DAYS = 3
# Private environment for yt-dlp and friends. One per Python version, so upgrading
# Python simply builds a fresh one.
ENV_DIR = os.path.join(os.path.expanduser("~"), ".og_downloader",
                       f"env-py{sys.version_info[0]}{sys.version_info[1]}")
ENV_BIN = os.path.join(ENV_DIR, "Scripts" if IS_WINDOWS else "bin")
ENV_PYTHON = os.path.join(ENV_BIN, "python.exe" if IS_WINDOWS else "python")

NO_BROWSER = "None"
BROWSERS = [NO_BROWSER, "Firefox", "Chrome", "Edge", "Brave", "Opera", "Vivaldi"]
if IS_MAC:
    BROWSERS.append("Safari")

# Make the taskbar treat this as its own app (needed for clean pinning) + sharp text
if os.name == "nt":
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("OGDownloader.GUI")
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------------------
# Settings + setup helpers
# ---------------------------------------------------------------------------
SETTINGS_LOCK = threading.RLock()


def load_settings():
    try:
        path = SETTINGS_FILE if os.path.exists(SETTINGS_FILE) else OLD_SETTINGS_FILE
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def save_settings(data):
    try:
        tmp = SETTINGS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, SETTINGS_FILE)  # never leaves a half-written file
    except Exception:  # noqa: BLE001
        pass


def update_settings(**changes):
    """Change some settings without wiping the others."""
    with SETTINGS_LOCK:
        data = load_settings()
        data.update(changes)
        save_settings(data)


def update_due():
    last = load_settings().get("last_update", 0)
    try:
        return (time.time() - float(last)) > UPDATE_EVERY_DAYS * 86400
    except Exception:  # noqa: BLE001
        return True


def add_env_paths():
    """Make packages in the private environment importable (ahead of system ones)."""
    if not os.path.exists(ENV_PYTHON):
        return
    try:
        out = subprocess.run(
            [ENV_PYTHON, "-c",
             "import sysconfig as s; print(s.get_path('purelib')); print(s.get_path('platlib'))"],
            capture_output=True, text=True, check=True, timeout=60, creationflags=NO_WINDOW)
        for path in reversed(list(dict.fromkeys(out.stdout.splitlines()))):
            if os.path.isdir(path) and path not in sys.path:
                sys.path.insert(0, path)
    except Exception:  # noqa: BLE001
        pass
    importlib.invalidate_caches()


def run_setup(command):
    try:
        result = subprocess.run(command, capture_output=True, text=True, errors="replace",
                                timeout=600, creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        raise RuntimeError("Installing took too long. Check your internet and try again.")
    if result.returncode != 0:
        lines = ((result.stderr or "") + (result.stdout or "")).strip().splitlines()
        raise RuntimeError("Setup failed. " + (lines[-1] if lines else ""))


def ensure_env():
    """Create the private environment if it is missing or half-built."""
    check = [ENV_PYTHON, "-c", "import pip"]
    if os.path.exists(ENV_PYTHON):
        try:
            run_setup(check)
            return
        except Exception:  # noqa: BLE001
            pass
    shutil.rmtree(ENV_DIR, ignore_errors=True)
    try:
        run_setup([sys.executable, "-m", "venv", ENV_DIR])
        run_setup(check)
    except Exception as e:  # noqa: BLE001
        shutil.rmtree(ENV_DIR, ignore_errors=True)
        hint = ("" if IS_WINDOWS or IS_MAC else
                " On Ubuntu/Debian run: sudo apt install python3-venv")
        raise RuntimeError(f"Couldn't create the app's environment.{hint} ({e})")


def pip_install(*packages):
    ensure_env()
    run_setup([ENV_PYTHON, "-m", "pip", "install", "-U", "--quiet",
               "--disable-pip-version-check", "--no-warn-script-location", *packages])
    add_env_paths()


def install_ytdlp():
    """Install/upgrade yt-dlp. curl-cffi lets it impersonate a real browser, which
    some sites (TikTok, Cloudflare-protected ones) need. Fall back without it."""
    try:
        pip_install("yt-dlp[default,curl-cffi]")
    except Exception:  # noqa: BLE001
        pip_install("yt-dlp[default]")


URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)


def extract_url(text):
    """Pull a link out of whatever was pasted (e.g. 'Look at this https://vm.tiktok.com/abc')."""
    text = (text or "").strip()
    found = URL_RE.search(text)
    if found:
        return found.group(0).rstrip(".,;)")
    if text and " " not in text and "." in text:
        return "https://" + text  # e.g. 'tiktok.com/@user/video/123'
    return None


def can_import(name):
    import importlib.util

    try:
        return importlib.util.find_spec(name) is not None
    except Exception:  # noqa: BLE001
        return False


def find_in_env(exe_name):
    path = os.path.join(ENV_BIN, exe_name + (".exe" if IS_WINDOWS else ""))
    return path if os.path.exists(path) else None


def find_ffmpeg(report):
    path = shutil.which("ffmpeg")
    if path:
        return path
    try:
        if not can_import("imageio_ffmpeg"):
            report("First-time setup: getting ffmpeg...")
            pip_install("imageio-ffmpeg")
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # noqa: BLE001
        return None


def find_deno():
    return shutil.which("deno") or find_in_env("deno")


def find_js_runtime(report):
    path = find_deno()
    if not path:
        try:
            report("First-time setup: getting a JavaScript runtime...")
            pip_install("deno")
            path = find_deno()
        except Exception:  # noqa: BLE001
            pass
    if path:
        return {"deno": {"path": path}}
    node = shutil.which("node")  # last resort (old versions don't work)
    return {"node": {"path": node}} if node else None


class QuietLogger:
    """yt-dlp logger that prints nothing (the GUI shows status instead)."""

    def debug(self, msg): pass
    def info(self, msg): pass
    def warning(self, msg): pass
    def error(self, msg): pass


def fmt_speed(bytes_per_sec):
    if not bytes_per_sec:
        return ""
    return f"{bytes_per_sec / 1_000_000:.1f} MB/s"


def friendly_error(msg, browser):
    """Turn yt-dlp's long error text into something a human can act on."""
    low = msg.lower()

    if ("could not copy" in low and "cookie" in low) or "dpapi" in low \
            or "failed to decrypt" in low or "cookies database" in low:
        return (f"Couldn't read the login from {browser}. Close {browser} completely and "
                f"try again, or choose Firefox (Chrome and Edge often block this).")

    if browser == "Safari" and ("not permitted" in low or "cookie" in low and "permission" in low):
        return ("macOS blocked access to Safari's login. Allow it under System Settings > "
                "Privacy & Security > Full Disk Access, or use Firefox.")

    needs_login = any(t in low for t in (
        "sign in to confirm", "not a bot", "login required", "you need to log in",
        "log in to", "logged in", "logged-in", "private video", "this video is private",
        "account is private", "rate-limit reached", "--cookies",
    ))
    if needs_login:
        if browser:
            return (f"The site still wants a login. Make sure you're logged in to that site "
                    f"in {browser}, close {browser} completely, then try again. "
                    f"(Firefox is the most reliable choice.)")
        return ("This site wants you to be logged in (or to prove you're not a bot). "
                "Choose your browser in \"Browser login\" (Firefox works best), make sure "
                "you're logged in to that site there, then press Download again. "
                "Turning off a VPN can also help.")

    if "no space left" in low or "errno 28" in low:
        return "Your disk is full. Free some space or choose another folder."

    if "permission denied" in low or "access is denied" in low:
        return "Your system blocked writing to that folder. Choose another folder and try again."

    if "http error 404" in low:
        return "Nothing was found at that link (error 404). Check it and copy it again."

    if "getaddrinfo" in low or "name resolution" in low or "timed out" in low:
        return "Network problem. Check your internet connection and try again."

    if "unsupported url" in low:
        return ("That link isn't supported, or it doesn't point to a video. Copy the link "
                "of the post itself (use the Share > Copy link option).")

    if ("no video" in low or "there is no video" in low or "no video formats" in low
            or "no media" in low):
        return "That post doesn't seem to contain a video (it may be only a photo or text)."

    if "429" in low or "too many requests" in low:
        return "The site is limiting requests. Wait a few minutes and try again."

    if ("not available in your country" in low or "geo" in low and "restrict" in low):
        return "This video is blocked in your country. A VPN might get around it."

    if "video unavailable" in low or "has been removed" in low or "does not exist" in low:
        return "This video is unavailable. It may have been deleted or made private."

    return msg


def make_mac_app():
    """A tiny .app bundle in ~/Applications that starts this script."""
    app = os.path.join(os.path.expanduser("~"), "Applications", f"{APP_NAME}.app")
    macos = os.path.join(app, "Contents", "MacOS")
    os.makedirs(macos, exist_ok=True)
    launcher = os.path.join(macos, "launch")
    # Apps started from Finder get a bare PATH; add Homebrew so ffmpeg/deno are found
    with open(launcher, "w", encoding="utf-8") as f:
        f.write('#!/bin/sh\nexport PATH="$PATH:/opt/homebrew/bin:/usr/local/bin"\n'
                f"exec {shlex.quote(sys.executable)} {shlex.quote(SCRIPT_PATH)}\n")
    os.chmod(launcher, 0o755)
    with open(os.path.join(app, "Contents", "Info.plist"), "wb") as f:
        plistlib.dump({"CFBundleName": APP_NAME, "CFBundleExecutable": "launch",
                       "CFBundleIdentifier": "local.ogdownloader",
                       "CFBundlePackageType": "APPL"}, f)
    return app


def desktop_quote(value):
    """Quote one argument for the Exec line of a .desktop file."""
    for ch in ("\\", '"', "`", "$"):
        value = value.replace(ch, "\\" + ch)
    return '"' + value.replace("\\", "\\\\").replace("%", "%%") + '"'


def make_linux_launcher():
    data = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    folder = os.path.join(data, "applications")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, "og-downloader.desktop")
    with open(path, "w", encoding="utf-8") as f:
        f.write("[Desktop Entry]\nType=Application\n"
                f"Name={APP_NAME}\n"
                f"Exec={desktop_quote(sys.executable)} {desktop_quote(SCRIPT_PATH)}\n"
                "Icon=folder-download\nTerminal=false\nCategories=AudioVideo;Network;\n")
    os.chmod(path, 0o755)
    return path


# ---------------------------------------------------------------------------
# The GUI
# ---------------------------------------------------------------------------
class App:
    BG = "#f5f6f8"

    def __init__(self, root):
        self.root = root
        self.q = queue.Queue()
        self.env = None          # filled in after first-time setup
        self.busy = False
        self.indeterminate = False
        self.cancel = threading.Event()
        self.closing = False
        self.started_url = ""

        settings = load_settings()
        self.folder = tk.StringVar(value=settings.get("folder", DEFAULT_DIR))
        saved_browser = settings.get("browser", NO_BROWSER)
        self.browser = tk.StringVar(
            value=saved_browser if saved_browser in BROWSERS else NO_BROWSER)
        self.url = tk.StringVar()
        self.playlist = tk.BooleanVar(value=False)

        root.title(APP_NAME)
        root.resizable(False, False)
        root.configure(bg=self.BG)
        try:
            root.attributes("-topmost", False)
        except Exception:  # noqa: BLE001
            pass

        ui = ("Segoe UI" if IS_WINDOWS
              else tkfont.nametofont("TkDefaultFont").actual("family"))

        style = ttk.Style()
        try:
            style.theme_use("vista" if IS_WINDOWS else "clam")
        except Exception:  # noqa: BLE001
            pass
        style.configure("TFrame", background=self.BG)
        style.configure("TLabel", background=self.BG, font=(ui, 10))
        style.configure("TCheckbutton", background=self.BG, font=(ui, 10))
        style.configure("TButton", font=(ui, 10), padding=5)
        style.configure("Big.TButton", font=(ui, 11, "bold"), padding=8)

        frame = ttk.Frame(root, padding=18)
        frame.pack(fill="both", expand=True)
        scale = max(1.0, root.winfo_fpixels("1i") / 96)  # Windows display scaling
        frame.columnconfigure(0, weight=1, minsize=int(440 * scale))

        ttk.Label(frame, text="Video link (YouTube, TikTok, Instagram, Facebook, X, "
                              "Snapchat, LinkedIn...)").grid(row=0, column=0, sticky="w")
        self.url_entry = ttk.Entry(frame, textvariable=self.url, font=(ui, 10))
        self.url_entry.grid(row=1, column=0, sticky="ew", pady=(2, 10), ipady=3)
        ttk.Button(frame, text="Paste", command=self.paste).grid(
            row=1, column=1, padx=(8, 0), pady=(2, 10))

        ttk.Label(frame, text="Save to").grid(row=2, column=0, sticky="w")
        ttk.Entry(frame, textvariable=self.folder, font=(ui, 10)).grid(
            row=3, column=0, sticky="ew", pady=(2, 10), ipady=3)
        ttk.Button(frame, text="Browse...", command=self.browse).grid(
            row=3, column=1, padx=(8, 0), pady=(2, 10))

        # Browser login (only needed when YouTube asks "confirm you're not a bot")
        login = ttk.Frame(frame)
        login.grid(row=4, column=0, columnspan=2, sticky="w", pady=(0, 12))
        ttk.Label(login, text="Browser login (for private posts / sign-in errors):").pack(
            side="left")
        self.browser_box = ttk.Combobox(login, textvariable=self.browser, values=BROWSERS,
                                        state="readonly", width=10, font=(ui, 10))
        self.browser_box.pack(side="left", padx=(8, 0))
        self.browser_box.bind("<<ComboboxSelected>>", self.on_browser_change)

        self.playlist_box = ttk.Checkbutton(
            frame, text="Download the whole playlist (if the link is a playlist)",
            variable=self.playlist)
        self.playlist_box.grid(row=5, column=0, columnspan=2, sticky="w", pady=(0, 10))

        self.btn = ttk.Button(frame, text="Download MP4", style="Big.TButton",
                              command=self.start)
        self.btn.grid(row=6, column=0, columnspan=2, sticky="ew")

        self.bar = ttk.Progressbar(frame, mode="determinate", maximum=100)
        self.bar.grid(row=7, column=0, columnspan=2, sticky="ew", pady=(12, 4))

        self.status = tk.Label(frame, text="Paste a link and press Download.",
                               bg=self.BG, fg="#444", font=(ui, 9),
                               wraplength=int(530 * scale), justify="left", anchor="w")
        self.status.grid(row=8, column=0, columnspan=2, sticky="w")

        bottom = ttk.Frame(frame)
        bottom.grid(row=9, column=0, columnspan=2, sticky="w", pady=(10, 0))
        ttk.Button(bottom, text="Open folder", command=self.open_folder).pack(side="left")
        ttk.Button(bottom, text=("Create desktop shortcut (to pin)" if IS_WINDOWS
                         else "Add to Applications" if IS_MAC else "Add to app menu"),
                   command=self.create_shortcut).pack(side="left", padx=8)
        self.cancel_btn = ttk.Button(bottom, text="Cancel", command=self.cancel_download,
                                     state="disabled")
        self.cancel_btn.pack(side="left")
        root.protocol("WM_DELETE_WINDOW", self.on_close)

        self.url_entry.bind("<Return>", lambda e: self.start())
        self.url_entry.focus_set()

        # Prefill with a link if one is on the clipboard
        try:
            clip = root.clipboard_get().strip()
            if URL_RE.match(clip) and len(clip) < 2000:
                self.url.set(extract_url(clip))
        except Exception:  # noqa: BLE001
            pass

        root.after(100, self.poll)

    # ----- small UI helpers -------------------------------------------------
    def set_status(self, text, color="#444"):
        if len(text) > 320:  # a huge error must not stretch the window off screen
            text = text[:317] + "..."
        self.status.config(text=text, fg=color)

    def cancel_download(self):
        if self.busy:
            self.cancel.set()
            self.cancel_btn.config(state="disabled")
            self.set_status("Cancelling...")

    def on_close(self):
        if not self.busy:
            self.root.destroy()
            return
        if messagebox.askyesno(APP_NAME, "A download is running. Stop it and close?",
                               parent=self.root):
            self.closing = True
            self.cancel_download()
            self.root.withdraw()
            # Let the download stop cleanly, but never hang around longer than 8 s
            self.root.after(8000, self.root.destroy)
            if not self.busy:
                self.root.destroy()

    def on_browser_change(self, _event=None):
        update_settings(browser=self.browser.get())

    def paste(self):
        try:
            text = self.root.clipboard_get().strip()
            self.url.set(extract_url(text) or text)
        except Exception:  # noqa: BLE001
            self.set_status("Clipboard is empty.", "#b00020")

    def browse(self):
        chosen = filedialog.askdirectory(initialdir=self.folder.get() or DEFAULT_DIR)
        if chosen:
            self.folder.set(os.path.normpath(chosen))
            update_settings(folder=self.folder.get())

    def get_folder(self):
        folder = self.folder.get().strip().strip('"') or DEFAULT_DIR
        return os.path.abspath(os.path.expandvars(os.path.expanduser(folder)))

    def open_folder(self):
        try:
            folder = self.get_folder()
            os.makedirs(folder, exist_ok=True)
            if IS_WINDOWS:
                os.startfile(folder)
            else:
                subprocess.Popen(["open" if IS_MAC else "xdg-open", folder])
        except Exception as e:  # noqa: BLE001
            self.set_status(f"Can't open that folder: {e}", "#b00020")

    def create_shortcut(self):
        if not IS_WINDOWS:
            try:
                path = make_mac_app() if IS_MAC else make_linux_launcher()
                where = ("Drag it to your Dock to keep it there." if IS_MAC
                         else "Find it in your app menu.")
                self.set_status(f"Shortcut created. {where}\n({path})", "#1b7f3b")
            except Exception as e:  # noqa: BLE001
                self.set_status(f"Could not create the shortcut: {e}", "#b00020")
            return
        pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        if not os.path.exists(pyw):
            pyw = sys.executable
        # Paths go in through environment variables, so characters such as $ or quotes
        # in a folder name are never executed as PowerShell code.
        ps = '''
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$d = [Environment]::GetFolderPath('Desktop')
$lnk = Join-Path $d ($env:YTD_NAME + '.lnk')
$s = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
$s.TargetPath = $env:YTD_PYW
$s.Arguments = '"' + $env:YTD_SCRIPT + '"'
$s.WorkingDirectory = $env:YTD_DIR
$s.IconLocation = $env:YTD_PYW + ',0'
$s.Description = $env:YTD_NAME
$s.Save()
Write-Output $lnk
'''
        env = dict(os.environ, YTD_NAME=APP_NAME, YTD_PYW=pyw,
                   YTD_SCRIPT=SCRIPT_PATH, YTD_DIR=SCRIPT_DIR)

        def run():
            try:
                result = subprocess.run(
                    ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                    env=env, capture_output=True, encoding="utf-8", errors="replace",
                    creationflags=NO_WINDOW, check=True, timeout=60)
                self.post("note", ("Shortcut created on your Desktop. Right-click it -> "
                                   "Pin to taskbar / Pin to Start.\n("
                                   + result.stdout.strip() + ")", "#1b7f3b"))
            except Exception as e:  # noqa: BLE001
                self.post("note", (f"Could not create the shortcut: {e}", "#b00020"))

        self.set_status("Creating shortcut...")
        threading.Thread(target=run, daemon=True).start()

    # ----- thread -> UI messages --------------------------------------------
    def post(self, kind, value=None):
        self.q.put((kind, value))

    def poll(self):
        try:
            while True:
                kind, val = self.q.get_nowait()
                if kind == "status":
                    if not self.cancel.is_set():
                        self.set_status(val)
                elif kind == "note":
                    if not self.busy:
                        self.set_status(*val)
                elif kind == "cancelled":
                    self.finish()
                    self.bar["value"] = 0
                    self.set_status("Cancelled. Press Download again to resume.")
                elif kind == "indeterminate":
                    if not self.indeterminate:
                        self.bar.configure(mode="indeterminate")
                        self.bar.start(12)
                        self.indeterminate = True
                elif kind == "progress":
                    if self.indeterminate:
                        self.bar.stop()
                        self.bar.configure(mode="determinate")
                        self.indeterminate = False
                    self.bar["value"] = val
                elif kind == "done":
                    self.finish()
                    self.bar["value"] = 100
                    self.set_status(f"Done! Saved: {val}", "#1b7f3b")
                    if self.url.get().strip() == self.started_url:
                        self.url.set("")
                    self.url_entry.focus_set()
                elif kind == "error":
                    self.finish()
                    self.bar["value"] = 0
                    self.set_status(f"Could not download: {val}", "#b00020")
        except queue.Empty:
            pass
        if self.closing and not self.busy:
            self.root.destroy()
            return
        self.root.after(100, self.poll)

    def finish(self):
        if self.indeterminate:
            self.bar.stop()
            self.bar.configure(mode="determinate")
            self.indeterminate = False
        self.busy = False
        self.btn.config(state="normal")
        self.browser_box.config(state="readonly")
        self.playlist_box.config(state="normal")
        self.cancel_btn.config(state="disabled")

    # ----- download ----------------------------------------------------------
    def start(self):
        if self.busy:
            return
        raw = self.url.get().strip()
        if not raw:
            self.set_status("Please paste a link first.", "#b00020")
            return
        url = extract_url(raw)
        if not url:
            self.set_status("That doesn't look like a link. Copy the post's link and paste it.",
                            "#b00020")
            return
        try:
            folder = self.get_folder()
            os.makedirs(folder, exist_ok=True)
        except Exception as e:  # noqa: BLE001
            self.set_status(f"Can't use that folder: {e}", "#b00020")
            return
        browser = self.browser.get()
        browser = None if browser == NO_BROWSER else browser
        update_settings(folder=folder, browser=self.browser.get())

        self.busy = True
        self.started_url = raw
        self.cancel.clear()
        self.cancel_btn.config(state="normal")
        self.btn.config(state="disabled")
        self.browser_box.config(state="disabled")
        self.playlist_box.config(state="disabled")
        self.bar["value"] = 0
        self.set_status("Starting...")
        threading.Thread(target=self.worker,
                         args=(url, folder, browser, self.playlist.get()),
                         daemon=True).start()

    def ensure_ready(self):
        if self.env and self.env["ffmpeg"] and self.env["js"]:
            return self.env

        self.post("indeterminate")
        if not (can_import("yt_dlp") and can_import("yt_dlp_ejs")):
            self.post("status", "First-time setup: installing yt-dlp (about a minute)...")
            install_ytdlp()
            update_settings(last_update=time.time())
        elif update_due():
            # Sites change constantly; an old yt-dlp is the #1 cause of errors.
            self.post("status", "Checking for yt-dlp updates...")
            try:
                install_ytdlp()
                update_settings(last_update=time.time())
            except Exception:  # noqa: BLE001
                pass  # offline or pip hiccup: carry on with what we have

        report = lambda msg: self.post("status", msg)  # noqa: E731
        self.env = {
            "ffmpeg": find_ffmpeg(report),
            "js": find_js_runtime(report),
        }
        return self.env

    def worker(self, url, folder, browser, playlist):
        try:
            env = self.ensure_ready()
            import yt_dlp

            # Highest resolution first; H.264/AAC only as a tie-breaker (see format_sort).
            attempts = ["bv*+ba/b", None] if env["ffmpeg"] else ["b", None]

            def check_cancel():
                if self.cancel.is_set():
                    raise yt_dlp.utils.DownloadCancelled()

            check_cancel()

            def common_opts():
                o = {
                    "quiet": True,
                    "no_warnings": True,
                    "noprogress": True,
                    "logger": QuietLogger(),
                    "windowsfilenames": True,
                    "socket_timeout": 30,
                }
                if env["js"]:
                    o["js_runtimes"] = env["js"]
                if env["ffmpeg"]:
                    o["ffmpeg_location"] = env["ffmpeg"]
                if browser:
                    o["cookiesfrombrowser"] = (browser.lower(),)
                return o

            # If "whole playlist" is ticked, peek at the link first to see if it IS a
            # playlist and how many videos it holds (fast: titles only, no downloading).
            is_list = False
            total = 0
            if playlist:
                self.post("indeterminate")
                self.post("status", "Reading playlist...")
                probe = common_opts()
                probe.update({"extract_flat": "in_playlist", "skip_download": True,
                              "noplaylist": False})
                try:
                    with yt_dlp.YoutubeDL(probe) as ydl:
                        pinfo = ydl.extract_info(url, download=False)
                except yt_dlp.utils.DownloadError as e:
                    self.post("error", friendly_error(str(e).replace("ERROR: ", "", 1), browser))
                    return
                check_cancel()
                if pinfo and pinfo.get("_type") == "playlist":
                    is_list = True
                    total = len([e for e in (pinfo.get("entries") or []) if e])

            last_update = [0.0]
            live = []

            def skip_live(info_dict, *, incomplete=False):
                check_cancel()
                if info_dict.get("is_live"):
                    live.append(True)
                    return "Live streams are skipped"
                return None

            def progress_hook(d):
                check_cancel()
                if d["status"] == "downloading":
                    now = time.monotonic()
                    if now - last_update[0] < 0.2:  # don't flood the UI (lag)
                        return
                    last_update[0] = now
                info_d = d.get("info_dict") or {}
                idx, n = info_d.get("playlist_index"), info_d.get("n_entries")
                prefix = f"Video {idx}/{n}:  " if (is_list and idx and n) else ""
                if d["status"] == "downloading":
                    total_b = d.get("total_bytes") or d.get("total_bytes_estimate")
                    done = d.get("downloaded_bytes") or 0
                    pct = None
                    if total_b:
                        pct = done / total_b * 100
                    elif d.get("fragment_count"):
                        pct = (d.get("fragment_index") or 0) / d["fragment_count"] * 100
                    if pct is not None:
                        self.post("progress", min(pct, 100))
                        self.post("status",
                                  f"{prefix}Downloading... {min(pct, 100):.0f}%  "
                                  f"{fmt_speed(d.get('speed'))}")
                    else:
                        # Size unknown: show a moving bar and the amount so far
                        self.post("indeterminate")
                        self.post("status",
                                  f"{prefix}Downloading... {done / 1_000_000:.1f} MB  "
                                  f"{fmt_speed(d.get('speed'))}")
                elif d["status"] == "finished":
                    self.post("status", f"{prefix}Almost done, finishing up...")

            def pp_hook(d):
                check_cancel()
                if d["status"] == "started" and d.get("postprocessor") != "MoveFiles":
                    self.post("indeterminate")
                    self.post("status", "Converting to MP4...")

            saved = []  # filenames of videos that finished completely

            def post_hook(filename):
                saved.append(filename)

            # The video id keeps names unique: without it, a second video with the same
            # title was silently treated as "already downloaded".
            if is_list:
                # Playlists get their own folder, with numbered files in playlist order
                name_tpl = os.path.join("%(playlist_title).60B",
                                        "%(playlist_index)03d - %(title).80B [%(id).40B].%(ext)s")
            else:
                name_tpl = "%(title).90B [%(id).40B].%(ext)s"

            last_error = None
            for fmt in attempts:
                del saved[:]
                opts = common_opts()
                opts.update({
                    "outtmpl": name_tpl,
                    "paths": {"home": folder},
                    "match_filter": skip_live,
                    "noplaylist": not playlist,
                    "progress_hooks": [progress_hook],
                    "postprocessor_hooks": [pp_hook],
                    "post_hooks": [post_hook],
                })
                if is_list:
                    # Skip videos that are private/deleted instead of stopping everything
                    opts["ignoreerrors"] = "only_download"
                else:
                    opts["playlistend"] = 25  # safety net: no whole profiles by accident
                if env["ffmpeg"]:
                    opts["merge_output_format"] = "mp4"
                    # Single-file downloads can be webm etc.: repackage them as MP4
                    opts["postprocessors"] = [{
                        "key": "FFmpegVideoRemuxer",
                        "preferedformat": "webm>mp4/mkv>mp4/flv>mp4/mov>mp4",
                    }]
                    opts["format_sort"] = ["res", "fps", "vcodec:h264", "acodec:m4a"]
                if fmt:
                    opts["format"] = fmt

                try:
                    self.post("status",
                              f"Playlist found: {total} videos. Starting..." if is_list
                              else "Fetching video info...")
                    with yt_dlp.YoutubeDL(opts) as ydl:
                        info = ydl.extract_info(url, download=True)

                    if is_list:
                        count = len(saved)
                        where = os.path.dirname(saved[0]) if saved else None
                        if not count:
                            # Fall back to what yt-dlp reports (covers already-downloaded files)
                            for e in ((info or {}).get("entries") or []):
                                for rd in ((e or {}).get("requested_downloads") or []):
                                    if rd.get("filepath"):
                                        count += 1
                                        where = where or os.path.dirname(rd["filepath"])
                        if count:
                            of = f" of {total}" if total else ""
                            label = os.path.basename(where) if where else folder
                            self.post("done", f"{count}{of} videos in the folder \"{label}\"")
                            return
                        self.post("status", "Nothing downloaded, trying another format...")
                        continue

                    if live and not saved:
                        self.post("error", "That's a live stream. Try again after it ends.")
                        return
                    downloads = (info or {}).get("requested_downloads") or []
                    path = saved[-1] if saved else (
                        downloads[0].get("filepath") if downloads else None)
                    if len(saved) > 1:
                        name = f"{len(saved)} videos in {folder}"
                    elif path:
                        name = os.path.basename(path)
                    elif (info or {}).get("entries") is not None and not info["entries"]:
                        self.post("error", "No videos were found at that link.")
                        return
                    else:
                        name = (info or {}).get("title", "video")
                    if not env["ffmpeg"]:
                        name += "  (ffmpeg is missing, so quality may be lower)"
                    self.post("done", name)
                    return
                except yt_dlp.utils.DownloadError as e:
                    last_error = e
                    if "format is not available" in str(e).lower():
                        self.post("status", "That format isn't available, trying another...")
                        continue
                    break

            if last_error:
                msg = str(last_error).replace("ERROR: ", "", 1)
            elif is_list:
                msg = ("No videos could be downloaded. They may be private or deleted, or "
                       "the site wants a login: try the Browser login box.")
            else:
                msg = "Unknown error"
            if "format is not available" in msg.lower() and not env["js"]:
                how = ("winget install DenoLand.Deno" if IS_WINDOWS else
                       "brew install deno" if IS_MAC else
                       "curl -fsSL https://deno.land/install.sh | sh")
                msg += (f"\n\nNo JavaScript runtime was found. Open a terminal, run "
                        f"'{how}', then restart this app.")
            self.post("error", friendly_error(msg, browser))

        except Exception as e:  # noqa: BLE001
            if self.cancel.is_set():
                self.post("cancelled")
            else:
                self.post("error", friendly_error(str(e), browser))

def main():
    root = tk.Tk()
    if sys.version_info < (3, 10):
        root.withdraw()
        messagebox.showerror(APP_NAME, "Please install Python 3.10 or newer "
                                       "from python.org, then run this again.")
        return
    add_env_paths()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()