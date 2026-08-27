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
from tkinter import filedialog, messagebox, scrolledtext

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


class DownloaderApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(APP_TITLE)
        self.geometry("940x460")
        self.minsize(780, 340)

        self._queue = queue.Queue()
        self._process = None
        self._history = []

        main = tk.Frame(self)
        main.grid(row=0, column=0, sticky="nsew")

        # --- Video URL row ---
        tk.Label(main, text="Video URL:").grid(
            row=0, column=0, padx=(10, 4), pady=(10, 4), sticky="e")
        self.url_var = tk.StringVar()
        url_entry = tk.Entry(main, textvariable=self.url_var)
        url_entry.grid(row=0, column=1, columnspan=2,
                       padx=(0, 10), pady=(10, 4), sticky="ew")
        url_entry.focus_set()

        # --- Download folder row ---
        tk.Label(main, text="Save to:").grid(
            row=1, column=0, padx=(10, 4), pady=4, sticky="e")
        default_folder = os.path.join(os.path.expanduser("~"), "Downloads")
        self.folder_var = tk.StringVar(value=default_folder)
        tk.Entry(main, textvariable=self.folder_var).grid(
            row=1, column=1, padx=(0, 4), pady=4, sticky="ew")
        tk.Button(main, text="Browse...", command=self._browse).grid(
            row=1, column=2, padx=(0, 10), pady=4, sticky="ew")

        # --- Download mode ---
        tk.Label(main, text="Mode:").grid(
            row=2, column=0, padx=(10, 4), pady=4, sticky="e")
        self.mode_var = tk.StringVar(value="separate")
        mode_frame = tk.Frame(main)
        mode_frame.grid(row=2, column=1, columnspan=2,
                        padx=(0, 10), pady=4, sticky="w")
        tk.Radiobutton(mode_frame, text="Separate video + audio files",
                       variable=self.mode_var,
                       value="separate").pack(side="left")
        tk.Radiobutton(mode_frame, text="Single merged file",
                       variable=self.mode_var,
                       value="merged").pack(side="left", padx=(12, 0))
        tk.Radiobutton(mode_frame, text="Download Music (audio only)",
                       variable=self.mode_var,
                       value="audio").pack(side="left", padx=(12, 0))

        # --- Action buttons ---
        self.download_btn = tk.Button(
            main, text="Download", command=self._start_download)
        self.download_btn.grid(row=3, column=0, columnspan=2,
                               padx=(10, 4), pady=(6, 6), sticky="ew")
        self.update_btn = tk.Button(
            main, text="Update yt-dlp", command=self._start_update)
        self.update_btn.grid(row=3, column=2,
                             padx=(0, 10), pady=(6, 6), sticky="ew")

        # --- Log output ---
        self.log = scrolledtext.ScrolledText(
            main, state="disabled", height=12, wrap="word")
        self.log.grid(row=4, column=0, columnspan=3,
                      padx=10, pady=(0, 10), sticky="nsew")

        main.columnconfigure(1, weight=1)
        main.rowconfigure(4, weight=1)

        # --- History sidebar ---
        sidebar = tk.Frame(self)
        sidebar.grid(row=0, column=1, sticky="ns", padx=(0, 10), pady=10)
        tk.Label(sidebar, text="Download History").pack(anchor="w")
        list_frame = tk.Frame(sidebar)
        list_frame.pack(fill="both", expand=True, pady=4)
        scrollbar = tk.Scrollbar(list_frame)
        scrollbar.pack(side="right", fill="y")
        self.history_list = tk.Listbox(list_frame, width=32,
                                       yscrollcommand=scrollbar.set)
        self.history_list.pack(side="left", fill="both", expand=True)
        scrollbar.config(command=self.history_list.yview)
        tk.Button(sidebar, text="Clear History",
                  command=self._clear_history).pack(fill="x")

        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)

        self._load_history()
        self.after(100, self._poll_queue)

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
        elif mode == "merged":
            fmt, template = MERGED_FORMAT, OUTPUT_TEMPLATE
        else:
            fmt, template = SEPARATE_FORMAT, OUTPUT_TEMPLATE

        needs_ffmpeg = mode in ("merged", "audio")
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
        if needs_ffmpeg:
            cmd += ["--ffmpeg-location", ffmpeg]
        cmd += ["--newline", url]

        messages = {
            "separate": "> Downloading best video (1080p or lower) + best "
                        "audio as separate files...\n",
            "merged": "> Downloading best video (1080p or lower) + best "
                      "audio, merged into one file...\n",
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

    def _start_task(self, cmd, message, record_url=None):
        self._log(message)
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
                    self._log(item[1])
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

    def _log(self, text):
        self.log.config(state="normal")
        self.log.insert("end", text)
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
