"""YouTube Power Downloader - a simple GUI front-end for yt-dlp.

yt-dlp is the actively maintained fork of youtube-dl and accepts the
exact same command-line arguments. The legacy youtube-dl no longer
works with current YouTube, so yt-dlp is used as the download engine.
"""

import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import tkinter as tk
from datetime import datetime
from tkinter import filedialog, messagebox, ttk

APP_TITLE = "YouTube Power Downloader"

# Download the best video-only stream at 1080p or lower, plus the best
# audio-only stream, as two SEPARATE files (comma = multiple downloads,
# no merging). Falls back to the best combined file <= 1080p if no
# video-only stream exists.
SEPARATE_FORMAT = "bestvideo[height<=1080]/best[height<=1080],bestaudio"

# Download the best video at 1080p or lower plus the best audio and MERGE
# them into a single file (requires ffmpeg). Falls back to the best
# combined file <= 1080p if no separate streams exist.
MERGED_FORMAT = "bestvideo[height<=1080]+bestaudio/best[height<=1080]"

# Download the best audio stream only and convert it to MP3 (requires
# ffmpeg). Falls back to extracting audio from the best combined file.
AUDIO_FORMAT = "bestaudio/best"

# Clean filenames for music downloads (no format id suffix).
AUDIO_OUTPUT_TEMPLATE = "%(title)s.%(ext)s"

# Include the format id in the filename so the video and audio files
# are easy to tell apart.
OUTPUT_TEMPLATE = "%(title)s [%(format_id)s].%(ext)s"

# Python module providing the downloader CLI (yt_dlp or youtube_dl).
DL_MODULE = "yt_dlp"

# PyPI package name, used by the update button.
DL_PACKAGE = "yt-dlp"

# File storing the download history (JSON list, most recent first).
HISTORY_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "history.json")
MAX_HISTORY = 200

# Highlight these URL hosts when clipping from the clipboard.
CLIP_DOMAINS = ("youtube.com/", "youtu.be/", "twitch.tv/", "tiktok.com/",
                "vimeo.com/", "bilibili.com/", "dailymotion.com/")

# --- Dark theme (YouTube-inspired: black with red accents) ---
BG = "#0f0f0f"          # window background
BG_RAISED = "#1f1f1f"   # input fields
BG_WIDGET = "#121212"   # log and history list
FG = "#f1f1f1"          # primary text
BORDER = "#3d3d3d"      # subtle borders
RED = "#ff0000"         # YouTube red accent
RED_DARK = "#b80000"    # pressed state of the red button
ERROR_FG = "#ff6b6b"    # log text tinted by error lines

BTN_PRIMARY = dict(bg=RED, fg="white", activebackground=RED_DARK,
                   activeforeground="white", relief="flat", bd=0,
                   highlightthickness=0, cursor="hand2")
BTN_SECONDARY = dict(bg=BG_RAISED, fg=FG, activebackground=BORDER,
                     activeforeground=FG, relief="flat", bd=0,
                     highlightthickness=0, cursor="hand2")


class DownloaderApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(APP_TITLE)
        self.geometry("940x460")
        self.minsize(780, 340)
        self.configure(bg=BG)

        # Dark scrollbars via the fully colorable "clam" ttk theme.
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("Vertical.TScrollbar", background=BG_RAISED,
                        troughcolor=BG, bordercolor=BG, arrowcolor=FG,
                        darkcolor=BG, lightcolor=BG)
        style.map("Vertical.TScrollbar", background=[("active", BORDER)])

        self._queue = queue.Queue()
        self._process = None
        self._history = []

        main = tk.Frame(self, bg=BG)
        main.grid(row=0, column=0, sticky="nsew")

        # --- Video URL row ---
        tk.Label(main, text="Video URL:", bg=BG, fg=FG).grid(
            row=0, column=0, padx=(10, 4), pady=(10, 4), sticky="e")
        self.url_var = tk.StringVar()
        url_entry = tk.Entry(
            main, textvariable=self.url_var, bg=BG_RAISED, fg=FG,
            insertbackground=FG, selectbackground=RED,
            selectforeground="white", highlightthickness=1,
            highlightbackground=BORDER, highlightcolor=RED, bd=0)
        url_entry.grid(row=0, column=1, columnspan=2,
                       padx=(0, 10), pady=(10, 4), sticky="ew", ipady=3)
        url_entry.focus_set()

        # --- Download folder row ---
        tk.Label(main, text="Save to:", bg=BG, fg=FG).grid(
            row=1, column=0, padx=(10, 4), pady=4, sticky="e")
        default_folder = os.path.join(os.path.expanduser("~"), "Downloads")
        self.folder_var = tk.StringVar(value=default_folder)
        tk.Entry(main, textvariable=self.folder_var, bg=BG_RAISED, fg=FG,
                 insertbackground=FG, selectbackground=RED,
                 selectforeground="white", highlightthickness=1,
                 highlightbackground=BORDER, highlightcolor=RED, bd=0).grid(
            row=1, column=1, padx=(0, 4), pady=4, sticky="ew", ipady=3)
        tk.Button(main, text="Browse...", command=self._browse,
                  **BTN_SECONDARY).grid(
            row=1, column=2, padx=(0, 10), pady=4, sticky="ew")

        # --- Download mode ---
        tk.Label(main, text="Mode:", bg=BG, fg=FG).grid(
            row=2, column=0, padx=(10, 4), pady=4, sticky="e")
        self.mode_var = tk.StringVar(value="separate")
        mode_frame = tk.Frame(main, bg=BG)
        mode_frame.grid(row=2, column=1, columnspan=2,
                        padx=(0, 10), pady=4, sticky="w")
        for text, value in (("Separate video + audio files", "separate"),
                            ("Single merged file", "merged"),
                            ("Merged h.264 (MP4)", "h264"),
                            ("Download Music (audio only)", "audio")):
            tk.Radiobutton(mode_frame, text=text, variable=self.mode_var,
                           value=value, bg=BG, fg=FG, selectcolor=BG_RAISED,
                           activebackground=BG, activeforeground=FG,
                           highlightthickness=0).pack(side="left",
                                                      padx=(0, 12))

        # --- Action buttons ---
        self.download_btn = tk.Button(
            main, text="Download", command=self._start_download,
            **BTN_PRIMARY)
        self.download_btn.grid(row=3, column=0, columnspan=2,
                               padx=(10, 4), pady=(6, 6), sticky="ew",
                               ipady=2)
        self.update_btn = tk.Button(
            main, text="Update yt-dlp", command=self._start_update,
            **BTN_SECONDARY)
        self.update_btn.grid(row=3, column=2,
                             padx=(0, 10), pady=(6, 6), sticky="ew", ipady=2)

        # --- Log output ---
        log_frame = tk.Frame(main, bg=BG)
        log_frame.grid(row=4, column=0, columnspan=3,
                       padx=10, pady=(0, 10), sticky="nsew")
        log_sb = ttk.Scrollbar(log_frame, orient="vertical",
                               style="Vertical.TScrollbar")
        log_sb.pack(side="right", fill="y")
        self.log = tk.Text(
            log_frame, state="disabled", height=12, wrap="word",
            yscrollcommand=log_sb.set, bg=BG_WIDGET, fg=FG,
            insertbackground=FG, selectbackground=RED,
            selectforeground="white", highlightthickness=1,
            highlightbackground=BORDER, highlightcolor=BORDER, bd=0)
        self.log.pack(side="left", fill="both", expand=True)
        log_sb.config(command=self.log.yview)

        main.columnconfigure(1, weight=1)
        main.rowconfigure(4, weight=1)

        # --- History sidebar ---
        sidebar = tk.Frame(self, bg=BG)
        sidebar.grid(row=0, column=1, sticky="ns", padx=(0, 10), pady=10)
        tk.Label(sidebar, text="Download History", bg=BG, fg=FG).pack(
            anchor="w")
        list_frame = tk.Frame(sidebar, bg=BG)
        list_frame.pack(fill="both", expand=True, pady=4)
        scrollbar = ttk.Scrollbar(list_frame, orient="vertical",
                                  style="Vertical.TScrollbar")
        scrollbar.pack(side="right", fill="y")
        self.history_list = tk.Listbox(
            list_frame, width=32, yscrollcommand=scrollbar.set,
            bg=BG_WIDGET, fg=FG, selectbackground=RED,
            selectforeground="white", highlightthickness=1,
            highlightbackground=BORDER, highlightcolor=BORDER, bd=0)
        self.history_list.pack(side="left", fill="both", expand=True)
        scrollbar.config(command=self.history_list.yview)
        tk.Button(sidebar, text="Clear History",
                  command=self._clear_history, **BTN_SECONDARY).pack(fill="x")

        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)

        self._load_history()
        self._dark_title_bar()
        self.log.tag_config("error", foreground=ERROR_FG)
        self.after(1500, self._poll_clipboard)
        self.after(100, self._poll_queue)

    def _dark_title_bar(self):
        """Ask Windows to draw a dark title bar (best effort, Win10+)."""
        if os.name != "nt":
            return
        try:
            import ctypes
            self.update_idletasks()
            hwnd = ctypes.windll.user32.GetAncestor(self.winfo_id(), 2)
            value = ctypes.c_int(1)
            for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE
                if ctypes.windll.dwmapi.DwmSetWindowAttribute(
                        hwnd, attr, ctypes.byref(value),
                        ctypes.sizeof(value)) == 0:
                    break
        except Exception:
            pass

    def _browse(self):
        folder = filedialog.askdirectory(
            initialdir=self.folder_var.get() or os.path.expanduser("~"))
        if folder:
            self.folder_var.set(folder)

    def _start_download(self):
        url = self.url_var.get().strip()
        folder = self.folder_var.get().strip()
        if not url:
            messagebox.showwarning(
                "Missing URL", "Please paste a video URL first.")
            return
        if not folder:
            messagebox.showwarning(
                "Missing folder", "Please choose a download folder.")
            return
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError as exc:
            messagebox.showerror("Invalid folder", str(exc))
            return

        mode = self.mode_var.get()
        if mode == "audio":
            fmt, template = AUDIO_FORMAT, AUDIO_OUTPUT_TEMPLATE
        elif mode in ("merged", "h264"):
            fmt, template = MERGED_FORMAT, OUTPUT_TEMPLATE
        else:
            fmt, template = SEPARATE_FORMAT, OUTPUT_TEMPLATE

        needs_ffmpeg = mode in ("merged", "h264", "audio")
        if needs_ffmpeg:
            ffmpeg = self._ffmpeg_location()
            if not ffmpeg:
                messagebox.showerror(
                    "ffmpeg missing",
                    "This download mode requires ffmpeg, which could not be "
                    "found.")
                return

        cmd = [sys.executable, "-m", DL_MODULE,
               "-f", fmt, "-o", os.path.join(folder, template)]
        if mode == "audio":
            cmd += ["-x", "--audio-format", "mp3", "--audio-quality", "0"]
        elif mode == "h264":
            # Re-encode to h.264 + AAC in MP4 via ffmpeg (tested: yields
            # avc1/mp4a streams). Takes longer than plain merging.
            cmd += ["--recode-video", "mp4"]
        if needs_ffmpeg:
            cmd += ["--ffmpeg-location", ffmpeg]
        cmd += ["--newline", url]

        messages = {
            "separate": "> Downloading best video (1080p or lower) + best "
                        "audio as separate files...\n",
            "merged": "> Downloading best video (1080p or lower) + best "
                      "audio, merged into one file...\n",
            "h264": "> Downloading, merging, and re-encoding to h.264 "
                    "MP4...\n",
            "audio": "> Downloading best audio and converting to MP3...\n",
        }
        self._start_task(cmd, messages[mode], record_url=url)

    @staticmethod
    def _ffmpeg_location():
        """Return an ffmpeg executable path, or None if unavailable."""
        exe = shutil.which("ffmpeg")
        if exe:
            return exe
        try:  # fall back to the ffmpeg binary bundled in the venv
            import imageio_ffmpeg
            return imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            return None

    def _start_update(self):
        cmd = [sys.executable, "-m", "pip", "install", "--upgrade",
               "--disable-pip-version-check", DL_PACKAGE]
        self._start_task(cmd, f"> Checking for {DL_PACKAGE} updates...\n")

    def _start_task(self, cmd, message, record_url=None, tag=None):
        self._log(message, tag)
        self.download_btn.config(state="disabled")
        self.update_btn.config(state="disabled")
        threading.Thread(target=self._run, args=(cmd, record_url),
                         daemon=True).start()

    def _run(self, cmd, record_url):
        code = 1
        titles = []
        try:
            kwargs = {}
            if os.name == "nt":  # avoid a console window flashing on Windows
                kwargs["creationflags"] = getattr(
                    subprocess, "CREATE_NO_WINDOW", 0)
            self._process = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, bufsize=1, **kwargs)
            for line in self._process.stdout:
                self._queue.put(("line", line))
                if record_url:
                    title = self._title_from_line(line)
                    if title and title not in titles:
                        titles.append(title)
            code = self._process.wait()
            if code == 0:
                self._queue.put(("line", "\nFinished successfully.\n"))
            else:
                self._queue.put(("line", f"\nFailed (exit code {code}).\n"))
        except Exception as exc:
            self._queue.put(("line", f"\nError: {exc}\n"))
        finally:
            self._queue.put(("done", code, record_url, titles))

    @staticmethod
    def _title_from_line(line):
        """Extract a video title from a yt-dlp output line, if present."""
        path = None
        for prefix in ("[download] Destination: ",
                       "[ExtractAudio] Destination: "):
            if line.startswith(prefix):
                path = line[len(prefix):]
                break
        if path is None and line.startswith("[Merger] Merging formats into "):
            path = line.rsplit("into ", 1)[1]
        if path is None:
            return None
        name = os.path.basename(path.strip().strip('"'))
        stem = os.path.splitext(name)[0]
        stem = re.sub(r"\.f\d+$", "", stem)         # merge intermediates
        stem = re.sub(r"\s*\[[^\]]*\]$", "", stem)  # [format_id] suffix
        return stem.strip() or None

    def _poll_queue(self):
        try:
            while True:
                item = self._queue.get_nowait()
                if item[0] == "line":
                    tag = "error" if item[1].split(":")[0] in (
                        "ERROR:", "ERROR", "WARNING:") else None
                    self._log(item[1], tag)
                elif item[0] == "done":
                    _, code, record_url, titles = item
                    self.download_btn.config(state="normal")
                    self.update_btn.config(state="normal")
                    self._process = None
                    if record_url and code == 0 and titles:
                        self._add_history(titles, record_url)
        except queue.Empty:
            pass
        self.after(100, self._poll_queue)

    def _poll_clipboard(self):
        """Paste YouTube links copied to the clipboard (1.5s interval)."""
        try:
            text = self.clipboard_get()
            if any(d in text for d in CLIP_DOMAINS) and \
                    text.startswith(("http://", "https://")):
                if text != self.url_var.get():
                    self.url_var.set(text)
        except tk.TclError:
            pass  # clipboard empty or unreadable
        self.after(1500, self._poll_clipboard)

    def _log(self, text, tag=None):
        self.log.config(state="normal")
        self.log.insert("end", text, tag)
        self.log.see("end")
        self.log.config(state="disabled")

    # --- History ---

    def _add_history(self, titles, url):
        entries = [{
            "title": t,
            "url": url,
            "mode": self.mode_var.get(),
            "folder": self.folder_var.get(),
            "time": datetime.now().strftime("%Y-%m-%d %H:%M"),
        } for t in titles]
        self._history = (entries + self._history)[:MAX_HISTORY]
        for entry in reversed(entries):  # newest first, keep batch order
            self.history_list.insert(0, entry["title"])
        while self.history_list.size() > MAX_HISTORY:
            self.history_list.delete(MAX_HISTORY)
        try:
            with open(HISTORY_FILE, "w", encoding="utf-8") as f:
                json.dump(self._history, f, ensure_ascii=False, indent=2)
        except OSError:
            pass

    def _load_history(self):
        try:
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                self._history = json.load(f)
        except (OSError, ValueError):
            self._history = []
        for entry in self._history:
            self.history_list.insert("end", entry.get("title", "?"))

    def _clear_history(self):
        self._history = []
        self.history_list.delete(0, "end")
        try:
            os.remove(HISTORY_FILE)
        except OSError:
            pass


if __name__ == "__main__":
    DownloaderApp().mainloop()
