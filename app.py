"""YouTube Power Downloader - a simple GUI front-end for yt-dlp.

yt-dlp is the actively maintained fork of youtube-dl and accepts the
exact same command-line arguments. The legacy youtube-dl no longer
works with current YouTube, so yt-dlp is used as the download engine.
"""

import os
import queue
import shutil
import subprocess
import sys
import threading
import tkinter as tk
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

# Include the format id in the filename so the video and audio files
# are easy to tell apart.
OUTPUT_TEMPLATE = "%(title)s [%(format_id)s].%(ext)s"

# Python module providing the downloader CLI (yt_dlp or youtube_dl).
DL_MODULE = "yt_dlp"

# PyPI package name, used by the update button.
DL_PACKAGE = "yt-dlp"


class DownloaderApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(APP_TITLE)
        self.geometry("680x440")
        self.minsize(520, 340)

        self._queue = queue.Queue()
        self._process = None

        # --- Video URL row ---
        tk.Label(self, text="Video URL:").grid(
            row=0, column=0, padx=(10, 4), pady=(10, 4), sticky="e")
        self.url_var = tk.StringVar()
        url_entry = tk.Entry(self, textvariable=self.url_var)
        url_entry.grid(row=0, column=1, columnspan=2,
                       padx=(0, 10), pady=(10, 4), sticky="ew")
        url_entry.focus_set()

        # --- Download folder row ---
        tk.Label(self, text="Save to:").grid(
            row=1, column=0, padx=(10, 4), pady=4, sticky="e")
        default_folder = os.path.join(os.path.expanduser("~"), "Downloads")
        self.folder_var = tk.StringVar(value=default_folder)
        tk.Entry(self, textvariable=self.folder_var).grid(
            row=1, column=1, padx=(0, 4), pady=4, sticky="ew")
        tk.Button(self, text="Browse...", command=self._browse).grid(
            row=1, column=2, padx=(0, 10), pady=4, sticky="ew")

        # --- Download mode ---
        tk.Label(self, text="Mode:").grid(
            row=2, column=0, padx=(10, 4), pady=4, sticky="e")
        self.mode_var = tk.StringVar(value="separate")
        mode_frame = tk.Frame(self)
        mode_frame.grid(row=2, column=1, columnspan=2,
                        padx=(0, 10), pady=4, sticky="w")
        tk.Radiobutton(mode_frame, text="Separate video + audio files",
                       variable=self.mode_var,
                       value="separate").pack(side="left")
        tk.Radiobutton(mode_frame, text="Single merged file",
                       variable=self.mode_var,
                       value="merged").pack(side="left", padx=(12, 0))

        # --- Action buttons ---
        self.download_btn = tk.Button(
            self, text="Download", command=self._start_download)
        self.download_btn.grid(row=3, column=0, columnspan=2,
                               padx=(10, 4), pady=(6, 6), sticky="ew")
        self.update_btn = tk.Button(
            self, text="Update yt-dlp", command=self._start_update)
        self.update_btn.grid(row=3, column=2,
                             padx=(0, 10), pady=(6, 6), sticky="ew")

        # --- Log output ---
        self.log = scrolledtext.ScrolledText(
            self, state="disabled", height=12, wrap="word")
        self.log.grid(row=4, column=0, columnspan=3,
                      padx=10, pady=(0, 10), sticky="nsew")

        self.columnconfigure(1, weight=1)
        self.rowconfigure(4, weight=1)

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

        merged = self.mode_var.get() == "merged"
        cmd = [
            sys.executable, "-m", DL_MODULE,
            "-f", MERGED_FORMAT if merged else SEPARATE_FORMAT,
            "-o", os.path.join(folder, OUTPUT_TEMPLATE),
            "--newline",
        ]
        if merged:
            ffmpeg = self._ffmpeg_location()
            if not ffmpeg:
                messagebox.showerror(
                    "ffmpeg missing",
                    "Merging video and audio into one file requires ffmpeg, "
                    "which could not be found.")
                return
            cmd += ["--ffmpeg-location", ffmpeg]
        cmd.append(url)

        if merged:
            self._start_task(cmd, "> Downloading best video (1080p or lower) "
                                  "+ best audio, merged into one file...\n")
        else:
            self._start_task(cmd, "> Downloading best video (1080p or lower) "
                                  "+ best audio as separate files...\n")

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

    def _start_task(self, cmd, message):
        self._log(message)
        self.download_btn.config(state="disabled")
        self.update_btn.config(state="disabled")
        threading.Thread(target=self._run, args=(cmd,), daemon=True).start()

    def _run(self, cmd):
        try:
            kwargs = {}
            if os.name == "nt":  # avoid a console window flashing on Windows
                kwargs["creationflags"] = getattr(
                    subprocess, "CREATE_NO_WINDOW", 0)
            self._process = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, bufsize=1, **kwargs)
            for line in self._process.stdout:
                self._queue.put(line)
            code = self._process.wait()
            if code == 0:
                self._queue.put("\nFinished successfully.\n")
            else:
                self._queue.put(f"\nFailed (exit code {code}).\n")
        except Exception as exc:
            self._queue.put(f"\nError: {exc}\n")
        finally:
            self._queue.put(None)  # signal: worker done

    def _poll_queue(self):
        try:
            while True:
                item = self._queue.get_nowait()
                if item is None:
                    self.download_btn.config(state="normal")
                    self.update_btn.config(state="normal")
                    self._process = None
                else:
                    self._log(item)
        except queue.Empty:
            pass
        self.after(100, self._poll_queue)

    def _log(self, text):
        self.log.config(state="normal")
        self.log.insert("end", text)
        self.log.see("end")
        self.log.config(state="disabled")


if __name__ == "__main__":
    DownloaderApp().mainloop()
