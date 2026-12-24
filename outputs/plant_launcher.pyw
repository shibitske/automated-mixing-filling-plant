"""Open the plant dashboard and control live sync from a Windows window."""

import argparse
import asyncio
import json
import logging
import sqlite3
import webbrowser
from contextlib import suppress
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event, Thread
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from batch_history_store import initialize_batch_baseline
from opcua_batch_check import ENDPOINT
from plant_collector import LOGGER, collect
from plant_dashboard import ASSETS, STATIC_FILES, DashboardHandler


class StatusLog(logging.Handler):
    def __init__(self, messages):
        super().__init__(logging.INFO)
        self.messages = messages
        self.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%H:%M:%S"))

    def emit(self, record):
        self.messages.put(self.format(record))


class PlantLauncher:
    def __init__(self, root, args):
        self.root = root
        self.args = args
        self.messages = SimpleQueue()
        self.stop_requested = Event()
        self.worker = None
        self.server = None
        self.closing = False
        self.status = tk.StringVar(value="Live sync stopped")
        self.log_handler = StatusLog(self.messages)
        LOGGER.addHandler(self.log_handler)
        LOGGER.setLevel(logging.INFO)

        root.title("Mixing & Filling Plant")
        root.geometry("590x350")
        root.minsize(490, 300)
        root.protocol("WM_DELETE_WINDOW", self.close)
        style = ttk.Style(root)
        if "vista" in style.theme_names():
            style.theme_use("vista")

        panel = ttk.Frame(root, padding=20)
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, text="Mixing & Filling Plant", font=("Segoe UI", 18, "bold")).pack(anchor="w")
        ttk.Label(panel, textvariable=self.status).pack(anchor="w", pady=(3, 12))

        actions = ttk.Frame(panel)
        actions.pack(fill="x", pady=(0, 12))
        ttk.Button(actions, text="Open dashboard", command=self.open_dashboard).pack(side="left", padx=(0, 8))
        self.start_button = ttk.Button(actions, text="Start live sync", command=self.start_sync)
        self.start_button.pack(side="left", padx=(0, 8))
        self.stop_button = ttk.Button(actions, text="Stop sync", command=self.stop_sync, state="disabled")
        self.stop_button.pack(side="left")

        activity = ttk.Frame(panel)
        activity.pack(fill="both", expand=True)
        self.activity = tk.Text(
            activity, state="disabled", wrap="word", height=6, padx=9, pady=8,
            font=("Segoe UI", 10), background="#F3F6F8", foreground="#172B3B",
            relief="flat", highlightthickness=1, highlightbackground="#DCE5EB",
        )
        scrollbar = ttk.Scrollbar(activity, orient="vertical", command=self.activity.yview)
        self.activity.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.activity.pack(side="left", fill="both", expand=True)
        root.after(150, self.update_window)

    def open_dashboard(self):
        try:
            if self.server is None:
                if not self.args.database.is_file():
                    raise ValueError("Start live sync once to create the history database.")
                if not all((ASSETS / filename).is_file() for filename, _ in STATIC_FILES.values()):
                    raise ValueError("The dashboard HTML or JavaScript file is missing.")
                handler = partial(DashboardHandler, database=self.args.database)
                self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
                Thread(
                    target=self.server.serve_forever, kwargs={"poll_interval": 0.15},
                    name="plant-dashboard", daemon=True,
                ).start()
            url = f"http://127.0.0.1:{self.server.server_port}/"
            if not webbrowser.open(url):
                messagebox.showinfo("Dashboard address", url, parent=self.root)
        except (OSError, ValueError) as error:
            messagebox.showerror("Dashboard", str(error), parent=self.root)

    def start_sync(self):
        if self.worker is not None:
            return
        required = (
            self.args.server_cert,
            self.args.identity_dir / "python-batch-reader-key.pem",
            self.args.identity_dir / "python-batch-reader.der",
        )
        missing = next((path for path in required if not path.is_file()), None)
        if missing:
            messagebox.showerror("Live sync", f"Certificate or client identity file missing.\n{missing}", parent=self.root)
            return
        password = simpledialog.askstring(
            "Connect to the PLC", f"Password for {self.args.user}", show="*", parent=self.root
        )
        if not password:
            return
        self.stop_requested.clear()
        self.start_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        self.status.set("Live sync running")
        LOGGER.info("Live sync started. Checking the PLC and WinCC every %s seconds.", self.args.interval)
        self.worker = Thread(target=self.run_sync, args=(password,), name="plant-live-sync")
        self.worker.start()

    def run_sync(self, password):
        async def run():
            sync = asyncio.create_task(collect(self.args, self.args.zone, password))
            try:
                while not self.stop_requested.is_set() and not sync.done():
                    await asyncio.sleep(0.2)
            finally:
                sync.cancel()
                with suppress(asyncio.CancelledError):
                    await sync

        try:
            archive = self.args.log_folder / "oldfiles" / "plant_history.db"
            count = initialize_batch_baseline(self.args.database, archive, self.args.source_id)
            if count is not None:
                LOGGER.info("Fresh history initialized. Excluding %s previously archived PLC batches.", count)
            asyncio.run(run())
        except (OSError, sqlite3.Error, ValueError, ZoneInfoNotFoundError) as error:
            LOGGER.error("Live sync stopped. %s", error)
        except Exception as error:
            LOGGER.error("Live sync stopped unexpectedly (%s).", type(error).__name__)

    def stop_sync(self):
        self.stop_requested.set()
        self.stop_button.configure(state="disabled")
        self.status.set("Stopping live sync…")

    def update_window(self):
        lines = []
        while True:
            try:
                lines.append(self.messages.get_nowait())
            except Empty:
                break
        if lines:
            self.activity.configure(state="normal")
            self.activity.insert("end", "\n".join(lines) + "\n")
            first_to_keep = max(1, int(self.activity.index("end-1c").split(".")[0]) - 100)
            self.activity.delete("1.0", f"{first_to_keep}.0")
            self.activity.see("end")
            self.activity.configure(state="disabled")
        if self.worker is not None and not self.worker.is_alive():
            self.worker = None
            self.status.set("Live sync stopped")
            self.stop_button.configure(state="disabled")
            self.start_button.configure(state="normal")
        if self.closing and self.worker is None:
            if self.server is not None:
                self.server.shutdown()
                self.server.server_close()
            LOGGER.removeHandler(self.log_handler)
            self.root.destroy()
            return
        self.root.after(150, self.update_window)

    def close(self):
        self.closing = True
        if self.worker is not None:
            self.stop_sync()


def main():
    project = ASSETS.parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=project / "plant.local.json")
    parser.add_argument("--database", type=Path)
    parser.add_argument("--log-folder", type=Path)
    parser.add_argument("--identity-dir", type=Path)
    parser.add_argument("--server-cert", type=Path)
    parser.add_argument("--endpoint")
    parser.add_argument("--user")
    parser.add_argument("--source-id")
    parser.add_argument("--timezone")
    args = parser.parse_args()
    root = tk.Tk()
    try:
        apply_local_settings(args, project)
    except (OSError, ValueError, ZoneInfoNotFoundError) as error:
        root.withdraw()
        messagebox.showerror("Plant configuration", str(error), parent=root)
        root.destroy()
        return
    PlantLauncher(root, args)
    root.mainloop()


def apply_local_settings(args, project):
    config_path = args.config.resolve()
    path_defaults = {
        "database": "local/plant_history.db",
        "log_folder": "local/logs",
        "identity_dir": "local/opcua",
        "server_cert": "local/plc-server.cer",
    }
    text_defaults = {
        "endpoint": ENDPOINT,
        "user": "reader",
        "source_id": "PLC_MixingFilling",
        "timezone": "Asia/Riyadh",
    }
    try:
        settings = json.loads(config_path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        if config_path != project / "plant.local.json":
            raise
        settings = {}
    if not isinstance(settings, dict):
        raise ValueError("Plant configuration must be a JSON object.")
    unknown = settings.keys() - (path_defaults.keys() | text_defaults.keys())
    if unknown:
        raise ValueError(f"Unknown plant configuration settings: {', '.join(sorted(unknown))}")
    if any(not isinstance(value, str) or not value.strip() for value in settings.values()):
        raise ValueError("Plant configuration values must be non-empty strings.")
    for name, default in path_defaults.items():
        configured = config_path.parent / settings[name] if name in settings else project / default
        setattr(args, name, (getattr(args, name) or configured).resolve())
    for name, default in text_defaults.items():
        setattr(args, name, getattr(args, name) or settings.get(name, default))
    args.zone = ZoneInfo(args.timezone)
    args.interval = 5


if __name__ == "__main__":
    main()
