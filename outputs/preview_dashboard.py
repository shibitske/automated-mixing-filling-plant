"""Open the dashboard with synthetic batch history and no simulator connection."""

import argparse
import sqlite3
import webbrowser
from contextlib import closing
from datetime import UTC, datetime, timedelta
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

from batch_history_store import dtl_to_utc, save_batches
from plant_dashboard import DashboardHandler
from wincc_history_import import CREATE_ALARMS, CREATE_TRENDS, INSERT_ALARM, INSERT_TREND


DEMO_SOURCE = "Demo_Simulator"


def dtl(at):
    return {
        "YEAR": at.year, "MONTH": at.month, "DAY": at.day,
        "HOUR": at.hour, "MINUTE": at.minute, "SECOND": at.second,
        "NANOSECOND": at.microsecond * 1000,
    }


def seed_demo(database):
    first_start = datetime(2026, 1, 1, 9, tzinfo=UTC)
    second_start = first_start + timedelta(minutes=15)
    common = {
        "BatchID": 7, "RecipeIndex": 3, "Mode": 1,
        "StartClockStatus": 0, "FinishClockStatus": 0, "StartedBy": "demo-operator",
    }
    # The two sample runs reuse a PLC batch ID to show the separate archive IDs.
    save_batches(database, DEMO_SOURCE, [
        {**common, "StartedDT": dtl(first_start), "FinishedDT": dtl(first_start + timedelta(minutes=4)),
         "ApprovedBottleCount": 4, "RejectedBottleCount": 1, "Outcome": 1, "AbortedBy": ""},
        {**common, "StartedDT": dtl(second_start), "FinishedDT": dtl(second_start + timedelta(minutes=1)),
         "ApprovedBottleCount": 0, "RejectedBottleCount": 0, "Outcome": 2, "AbortedBy": "demo-operator"},
    ])
    samples = []
    for elapsed in range(0, 242, 2):
        at = dtl_to_utc(dtl(first_start + timedelta(seconds=elapsed)))
        phase = 3 if elapsed < 100 else 4
        values = {"MixerTemp": min(70, 25 + elapsed * 0.45), "TempTarget": 70}
        if 100 <= elapsed < 240:
            bottle, seconds = divmod(elapsed - 100, 28)
            peak = 1.27 if bottle == 2 else 1.5
            values["BottleSimDeliveredL"] = peak * min(1, seconds / 18) if seconds <= 20 else 0
            values["BottleFillTargetL"] = 1.5
            if seconds == 0:
                values["BottleStrokeStartL"] = 10 - bottle * 1.5
        samples.extend((DEMO_SOURCE, at, tag, value, 7, phase) for tag, value in values.items())

    alarms = [
        (first_start + timedelta(seconds=176), 22, "Bottle Dose Out of Tolerance", 4),
        (second_start + timedelta(seconds=3), 3, "Water Valve Failed To Open", 3),
    ]
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute(CREATE_TRENDS)
        connection.execute(CREATE_ALARMS)
        connection.executemany(INSERT_TREND, samples + [
            (DEMO_SOURCE, dtl_to_utc(dtl(first_start + timedelta(seconds=242))), "MixerTemp", 70, 0, 0),
            (DEMO_SOURCE, dtl_to_utc(dtl(second_start)), "MixerTemp", 25, 7, 3),
        ])
        connection.executemany(INSERT_ALARM, [
            (DEMO_SOURCE, dtl_to_utc(dtl(at)), number, 1, message, DEMO_SOURCE, 7, phase)
            for at, number, message, phase in alarms
        ])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-browser", action="store_true", help="Print the dashboard URL without opening it.")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mixing-filling-demo-") as directory:
        database = Path(directory) / "demo.db"
        seed_demo(database)
        handler = partial(DashboardHandler, database=database)
        with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
            url = f"http://127.0.0.1:{server.server_port}/"
            print(f"Sample dashboard (synthetic data): {url}", flush=True)
            print("Press Ctrl+C here to close the preview.", flush=True)
            if not args.no_browser:
                webbrowser.open(url)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass


if __name__ == "__main__":
    main()
