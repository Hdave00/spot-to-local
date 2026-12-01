""" CustomCsvScreen: Download audio from a custom csv file """

import csv
import os
import re
import unicodedata
import threading

from textual.screen import Screen
from textual.containers import Vertical, Center
from textual.widgets import Button, Footer, Header, Input, LoadingIndicator, ProgressBar, Select, Static
from textual.binding import Binding
from textual import work
from rich.text import Text

import batch_download
import functions
from functions import ConfigStatusBanner


def _normalize_for_batch(song: dict) -> dict | None:

    """Ensure track has track_name and artist_names (list) expected by batch_download.download_one."""
    track_name = song.get("track_name")
    if not track_name:
        return None

    artists = song.get("artist_names")
    if not artists:
        raw_artist = song.get("artist_name", "")
        artists = [a.strip() for a in raw_artist.split(",") if a.strip()]

    return {**song, "track_name": track_name, "artist_names": artists}


class CustomCsvScreen(Screen):

    CSS = """
    CustomCsvScreen {
        align: center middle;
    }

    #container {
        width: 65;
        height: auto;
        border: solid #333333;
        background: #1c1c1c;
        padding: 2 3;
    }

    .title {
        text-style: bold;
        color: #ffffff;
        margin-bottom: 2;
        text-align: center;
    }

    Input {
        margin-bottom: 1;
        width: 100%;
    }

    Button {
        width: 100%;
        margin-bottom: 1;
    }

    #status {
        margin-top: 1;
        text-align: center;
        color: #e0e0e0;
    }

    LoadingIndicator {
        height: 3;
    }
    """

    BINDINGS = [
        Binding("escape", "back", "Back"),
        Binding("q", "quit_app", "Quit"),
        Binding("p", "toggle_pause", "Pause/Resume", show=True, priority=True), # pause option uses "set()" because it works like a bool
        Binding("c", "cancel_download", "Cancel", show=True, priority=True),
    ]

    # initialise the pause and cancel events
    # use cooperative flags, threading.Event/boolean attributes on CustomCsvScreen that the worker thread checks between tracks and inside _make_ydl_hook/_on_song_progress
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._pause_event = threading.Event()
        self._pause_event.set()  # set = running, cleared = paused
        self._cancel_event = threading.Event()


    def action_toggle_pause(self):

        # pre check if cancel is already called OR paused, then allow resume if unpaused
        if self._cancel_event.is_set():
            return
        if self._pause_event.is_set():
            self._pause_event.clear()
            self._update_progress("Paused. Press P to resume.", style="yellow")
        else:
            self._pause_event.set()
            self._update_progress("Resuming download...", style="#e0e0e0")

    def action_cancel_download(self):
        if self._cancel_event.is_set():
            return
        self._cancel_event.set()
        self._pause_event.set()  # unblock if currently paused so worker exits cleanly
        self._update_progress("Cancelling after current step...", style="red")

    def compose(self):
        yield Header()
        yield ConfigStatusBanner()
        yield Static("", id="status")
        yield Static("", id="track-detail")
        yield ProgressBar(total=100, show_eta=False, id="dl-progress")
        yield Center(
            Vertical(
                Static("Download from Custom CSV or TuneMyMusic CSV", classes="title"),
                Input(placeholder="Path to a .csv file or folder of .csv files...", id="folder"),
                Button("Download", variant="primary", id="btn_download"),
                LoadingIndicator(id="spinner"),
                Static("", id="status"),
                Button("Back to Main Menu", id="btn_back"),
                id="container",
            )
        )
        yield Footer()

    def on_mount(self):
        self.query_one("#spinner", LoadingIndicator).display = False
        self.query_one("#dl-progress", ProgressBar).display = False

    def on_button_pressed(self, event: Button.Pressed):
        if event.button.id == "btn_download":
            self.start_download()
        elif event.button.id == "btn_back":
            self.action_back()

    def on_input_submitted(self, event: Input.Submitted):
        if event.input.id == "folder":
            self.start_download()

    # returns bool to help identify when/if a thread has terminated
    def _set_busy(self, busy: bool):
        self.query_one("#spinner", LoadingIndicator).display = busy
        self.query_one("#btn_download", Button).disabled = busy
        self.query_one("#btn_back", Button).disabled = busy


    # start download of csv, store all csvs and check for file type
    def start_download(self):

        target = self.query_one("#folder", Input).value.strip().strip('"').strip("'")
        status = self.query_one("#status", Static)

        if not target or not os.path.exists(target):
            status.update(Text("File or folder does not exist.", style="red"))
            return

        csv_targets: list[dict] = []

        if os.path.isfile(target):
            if not target.lower().endswith(".csv"):
                status.update(Text("Selected file must be a .csv file.", style="red"))
                return
            norm_base = os.path.splitext(unicodedata.normalize("NFC", os.path.basename(target)))[0]
            clean_name = re.sub(r'[<>:"/\\|?*]', "", norm_base).strip() or "custom_csv"
            csv_targets.append({"path": target, "name": clean_name})

        elif os.path.isdir(target):
            csv_targets = batch_download.list_csv_files(target)

        if not csv_targets:
            status.update(Text("No .csv files found.", style="red"))
            return

        with open(csv_targets[0]["path"], mode="r", encoding="utf-8") as f:
            headers = set(csv.DictReader(f).fieldnames or [])
        mode = "tunemymusic" if {"Track name", "Artist name"} <= headers else "custom"

        settings = self.app.settings
        fmt = settings.get("format")
        if not fmt or fmt is Select.BLANK:
            fmt = "mp3"

        out_path = settings.get("output_path") or "."
        cookie = settings.get("cookie_file") or None
        platform = settings.get("platform") or "ytmusic"

        self._set_busy(True)
        status.update(Text(f"Found {len(csv_targets)} CSV file(s). Starting...", style="#e0e0e0"))
        self.run_csv_batch(csv_targets, mode, fmt, out_path, cookie, platform)


    def _update_progress(self, message: str, style: str = "#e0e0e0"):
        self.query_one("#status", Static).update(Text(message, style=style))


    @work(thread=True, exclusive=True)
    def run_csv_batch(
        self,
        csv_targets: list[dict],
        mode: str,
        fmt: str,
        out_path: str,
        cookie: str | None,
        platform: str="youtube",
    ):

        # cancel and pause flags are already clean on the main thread before the worker thread starts
        self._cancel_event.clear()
        self._pause_event.set()

        # keep track of skipped songs and store, just keep count of done
        skipped_songs: list[dict] = []
        done_count = 0

        
        for item in csv_targets:

            # if cancel event is called, stop before starting any remaining CSV files in a folder
            if self._cancel_event.is_set():
                break

            csv_path = item["path"]
            folder_name = item["name"]
            dest_dir = os.path.join(out_path, folder_name)
            os.makedirs(dest_dir, exist_ok=True)

            self.app.call_from_thread(
                self._update_progress,
                f"Processing {folder_name}...",
                "#e0e0e0",
            )

            # If a CSV is malformed or unreadable, try to avoid raising an error outside the try block, then append to skipped songs list with data dicts
            try:
                with open(csv_path, mode="r", encoding="utf-8") as f:
                    headers = set(csv.DictReader(f).fieldnames or [])
            except Exception as exc:
                skipped_songs.append({
                    "album": folder_name,
                    "track": os.path.basename(csv_path),
                    "artist": "",
                    "error": str(exc),
                })
                continue

            # check which csv mode we have ie, what format do the headers match
            if {"Track Name", "Artist Name(s)"} <= headers:
                file_mode = "exportify"
            elif {"Track name", "Artist name"} <= headers:
                file_mode = "tunemymusic"
            else:
                file_mode = "custom"

            # call each function from function depending on what csv type we need to parse
            # NOTE -- block for custom csv file -------------------------
            if file_mode == "custom":
                try:
                    functions.read_download_custom_csv(
                        file_path=csv_path,
                        format=fmt,
                        output_path=dest_dir,
                        cookiefile=cookie,
                        platform=platform,
                    )
                    done_count += 1
                except Exception as exc:
                    skipped_songs.append({
                        "album": folder_name,
                        "track": os.path.basename(csv_path),
                        "artist": "",
                        "error": str(exc),
                    })

            # NOTE -- block for exportify csv file -------------------------
            elif file_mode == "exportify":
                try:
                    songs = batch_download.read_exportify_csv_file(csv_path)
                except Exception as exc:
                    skipped_songs.append({
                        "album": folder_name,
                        "track": os.path.basename(csv_path),
                        "artist": "",
                        "error": str(exc),
                    })
                    continue

                # we want to enumerate the tracks and call our on_progress ydl hooks from functions.py that we wrote for progress bars ONLY for exportify and tune my music
                # since they are predictable and have a set structure
                total_tracks = len(songs)
                for idx, song in enumerate(songs, start=1):

                    # block the worker thread while paused without freezing textuals ui thread
                    if self._cancel_event.is_set():
                        break
                    self._pause_event.wait()
                    if self._cancel_event.is_set():
                        break

                    title = song.get("track_name", "")
                    artist = ", ".join(song.get("artist_names", []))
                    label = f"Queue {idx}/{total_tracks} — {title}" + (f" ({artist})" if artist else "")

                    self.app.call_from_thread(
                        self._update_track_progress,
                        label,
                        0.0,
                        f"Downloading {idx}/{total_tracks}: {title} (0.0%)",
                    )

                    # nested helper to call WHILE a track is downloaded, and which out of how many total as well
                    def _on_song_progress(pct: float, info: str, q_idx=idx, q_total=total_tracks, song_title=title):
                        msg = f"Downloading {q_idx}/{q_total}: {song_title} — {pct:.1f}%"
                        # we want to do this for for each message ie, each song in the playlist and/or csv
                        if info:
                            msg += f" [{info}]"
                        self.app.call_from_thread(
                            self._update_track_progress,
                            f"Queue {q_idx}/{q_total} — {song_title}",
                            pct,
                            msg,
                        )
                    # NOW try batch download as an exportify bulk download
                    try:
                        status = batch_download.download_one(
                            song,
                            audio_format=fmt,
                            platform=platform,
                            output_dir=dest_dir,
                            cookiefile=cookie,
                            on_progress=_on_song_progress,
                        )
                        if status == "done":
                            done_count += 1
                    except Exception as exc:
                        skipped_songs.append({
                            "album": folder_name,
                            "track": title,
                            "artist": artist,
                            "error": str(exc),
                        })
            # NOTE -- block for tunemymusic csv file -------------------------
            else:
                try:
                    songs = functions.read_tunemymusic_csv_file(csv_path)
                except Exception as exc:
                    skipped_songs.append({
                        "album": folder_name,
                        "track": os.path.basename(csv_path),
                        "artist": "",
                        "error": str(exc),
                    })
                    continue

                # same track counting for progress as before, with exportify, just with different params
                total_tracks = len(songs)
                for idx, raw_song in enumerate(songs, start=1):
                    
                    # block the worker thread while paused without freezing textuals ui thread
                    if self._cancel_event.is_set():
                        break
                    self._pause_event.wait()
                    if self._cancel_event.is_set():
                        break

                    track = _normalize_for_batch(raw_song)
                    if not track:
                        continue

                    # now set 
                    title = track["track_name"]
                    artist = ", ".join(track.get("artist_names", []))
                    label = f"Queue {idx}/{total_tracks} — {title}" + (f" ({artist})" if artist else "")

                    self.app.call_from_thread(
                        self._update_track_progress,
                        label,
                        0.0,
                        f"Downloading {idx}/{total_tracks}: {title} (0.0%)",
                    )

                    def _on_song_progress(pct: float, info: str, q_idx=idx, q_total=total_tracks, song_title=title):
                        msg = f"Downloading {q_idx}/{q_total}: {song_title} — {pct:.1f}%"
                        if info:
                            msg += f" [{info}]"
                        self.app.call_from_thread(
                            self._update_track_progress,
                            f"Queue {q_idx}/{q_total} — {song_title}",
                            pct,
                            msg,
                        )

                    try:
                        status = batch_download.download_one(
                            track,
                            audio_format=fmt,
                            platform=platform,
                            output_dir=dest_dir,
                            cookiefile=cookie,
                            on_progress=_on_song_progress,
                        )
                        if status == "done":
                            done_count += 1
                    except Exception as exc:
                        skipped_songs.append({
                            "album": folder_name,
                            "track": title,
                            "artist": artist,
                            "error": str(exc),
                        })

        # finally, save skipped tracks to the same output path, show the user a finishing summary and call finish batch helper
        batch_download.save_skipped(skipped_songs, out_path)
        summary = f"Finished: {done_count} completed, {len(skipped_songs)} skipped/failed."
        style = "bold green" if not skipped_songs else "yellow"
        self.app.call_from_thread(self._finish_batch, summary, style)

    # shows x/n tracks reamaining to download
    def _update_progress(self, message: str, style: str = "#e0e0e0"):
        self.query_one("#status", Static).update(Text(message, style=style))


    # tracks the progress of current track only
    def _update_track_progress(self, queue_label: str, percent: float | None = None, detail: str = "",):

        self.query_one("#track-detail", Static).update(Text(queue_label, style="#b0b0b0"))
        # show progress bar only when actively downloading something
        bar = self.query_one("#dl-progress", ProgressBar)
        bar.display = True
        if percent is not None:
            bar.update(progress=max(0.0, min(100.0, percent)))
        if detail:
            self.query_one("#status", Static).update(Text(detail, style="#e0e0e0"))

    # finish helper that flips _set_bust helper bool to false to enable and indicate termination of a thread, hide progress bar and inform user
    def _finish_batch(self, summary: str, style: str = "#e0e0e0"):
        self._set_busy(False)
        # hide progress bar once batch finishes
        self.query_one("#dl-progress", ProgressBar).display = False
        self.query_one("#status", Static).update(Text(summary, style=style))

    def action_back(self):
        from hub_screen import HubScreen
        self.app.switch_screen(HubScreen())

    def action_quit_app(self):
        self.app.exit(message="Thank you for using Lsave. Goodbye!")