"""Serve the mixing and filling history dashboard on this PC."""

import argparse
import json
import os
import sqlite3
import webbrowser
from contextlib import closing
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


ASSETS = Path(__file__).resolve().parent
TREND_GROUPS = {
    "temperature": ("MixerTemp", "TempTarget"),
    "dose": ("BottleSimDeliveredL", "BottleFillTargetL"),
    "mixer-volume": ("BottleStrokeStartL",),
}
STATIC_FILES = {
    "/": ("plant_dashboard.html", "text/html; charset=utf-8"),
    "/dashboard.js": ("plant_dashboard.js", "text/javascript; charset=utf-8"),
}


def recent_history(connection, tables):
    result = {
        "counts": {"batches": 0, "approved": 0, "alarms": 0, "trends": 0},
        "batches": [],
    }
    if "batches" in tables:
        counts = connection.execute(
            "SELECT COUNT(*), COALESCE(SUM(approved_bottle_count), 0) FROM batches"
        ).fetchone()
        result["counts"]["batches"], result["counts"]["approved"] = counts
        if "batch_archive_numbers" in tables:
            query = (
                "SELECT batches.*, batch_archive_numbers.archive_id FROM batches "
                "JOIN batch_archive_numbers USING (source_id, batch_id, started_at_utc) "
                "ORDER BY finished_at_utc DESC, archive_id DESC LIMIT 100"
            )
        else:
            query = "SELECT *, rowid AS archive_id FROM batches ORDER BY finished_at_utc DESC, rowid DESC LIMIT 100"
        result["batches"] = [dict(row) for row in connection.execute(query)]
    for table, key in (("alarms", "alarms"), ("trend_samples", "trends")):
        if table in tables:
            result["counts"][key] = connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    return result


def get_batch(connection, tables, query):
    source, batch, started = (query.get(name, [""])[0] for name in ("source", "batch", "started"))
    if not any((source, batch, started)):
        return None
    if "batches" not in tables or not source or not batch or not started:
        raise ValueError("Select a saved batch.")
    row = connection.execute(
        "SELECT source_id, batch_id, started_at_utc, finished_at_utc FROM batches "
        "WHERE source_id = ? AND batch_id = ? AND started_at_utc = ?",
        (source, int(batch), started),
    ).fetchone()
    if row is None:
        raise ValueError("This batch could not be found.")
    return tuple(row)


def alarm_history(connection, tables, batch):
    if "alarms" not in tables:
        return []
    where = ""
    params = ()
    if batch:
        source_id, batch_id, plc_start, _ = batch
        window = trend_batch_window(connection, source_id, batch_id, plc_start) if "trend_samples" in tables else None
        where = "WHERE source_id = ? AND batch_id = ?"
        if window is None:
            where += " AND occurred_at_utc BETWEEN ? AND ?"
            params = batch
        else:
            started_at, next_started_at = window
            where += " AND occurred_at_utc >= ?"
            params = (source_id, batch_id, started_at)
            if next_started_at is not None:
                where += " AND occurred_at_utc < ?"
                params += (next_started_at,)
    return [dict(row) for row in connection.execute(
        f"SELECT occurred_at_utc, alarm_number, alarm_class, message, batch_id, phase "
        f"FROM alarms {where} ORDER BY occurred_at_utc DESC, alarm_number LIMIT 200",
        params,
    )]


def trend_batch_window(connection, source_id, batch_id, plc_start):
    """Find the WinCC batch interval using its logged batch ID transitions."""
    return connection.execute(
        """
        WITH snapshots AS (
            SELECT sampled_at_utc, MAX(batch_id) AS batch_id
            FROM trend_samples
            WHERE source_id = :source_id AND batch_id IS NOT NULL
            GROUP BY sampled_at_utc
        ), changes AS (
            SELECT sampled_at_utc, batch_id,
                   LAG(batch_id) OVER (ORDER BY sampled_at_utc) AS previous_batch_id
            FROM snapshots
        ), runs AS (
            SELECT sampled_at_utc AS started_at, batch_id,
                   LEAD(sampled_at_utc) OVER (ORDER BY sampled_at_utc) AS next_started_at
            FROM changes
            WHERE previous_batch_id IS NULL OR batch_id <> previous_batch_id
        )
        SELECT started_at, next_started_at
        FROM runs
        WHERE runs.batch_id = :batch_id
          AND NOT EXISTS (
              SELECT 1 FROM batches AS other
              WHERE other.source_id = :source_id AND other.batch_id = :batch_id
                AND ABS(julianday(runs.started_at) - julianday(other.started_at_utc))
                    < ABS(julianday(runs.started_at) - julianday(:plc_start))
          )
        ORDER BY ABS(julianday(started_at) - julianday(:plc_start)), started_at
        LIMIT 1
        """,
        {"source_id": source_id, "batch_id": batch_id, "plc_start": plc_start},
    ).fetchone()


def trend_history(connection, tables, batch, group):
    tags = TREND_GROUPS.get(group)
    if tags is None:
        raise ValueError("Choose a trend group.")
    if "trend_samples" not in tables:
        return []
    params = list(tags)
    where = f"tag_name IN ({', '.join('?' for _ in tags)})"
    fields = "sampled_at_utc, tag_name, value, batch_id, phase"
    if batch:
        source_id, batch_id, plc_start, _ = batch
        window = trend_batch_window(connection, source_id, batch_id, plc_start)
        if window is None:
            return []
        started_at, next_started_at = window
        where += " AND source_id = ? AND batch_id = ? AND sampled_at_utc >= ?"
        params.extend((source_id, batch_id, started_at))
        if next_started_at is not None:
            where += " AND sampled_at_utc < ?"
            params.append(next_started_at)
        query = f"SELECT {fields} FROM trend_samples WHERE {where} ORDER BY sampled_at_utc, tag_name"
    else:
        query = (
            f"SELECT {fields} FROM (SELECT {fields} FROM trend_samples WHERE {where} "
            "ORDER BY sampled_at_utc DESC LIMIT 3000) ORDER BY sampled_at_utc, tag_name"
        )
    return [dict(row) for row in connection.execute(query, params)]


def read_api(database, route, query):
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=5)) as connection:
        connection.row_factory = sqlite3.Row
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if route == "/api/history":
            return recent_history(connection, tables)
        batch = get_batch(connection, tables, query)
        if route == "/api/alarms":
            return alarm_history(connection, tables, batch)
        return trend_history(connection, tables, batch, query.get("group", ["temperature"])[0])


class DashboardHandler(BaseHTTPRequestHandler):
    def __init__(self, *args, database, **kwargs):
        self.database = database
        super().__init__(*args, **kwargs)

    def respond(self, status, content_type, data):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(data)

    def json_response(self, payload, status=200):
        self.respond(status, "application/json; charset=utf-8", json.dumps(payload, allow_nan=False).encode())

    def do_GET(self):
        if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
            self.send_error(403)
            return
        parts = urlsplit(self.path)
        if parts.path in STATIC_FILES:
            filename, content_type = STATIC_FILES[parts.path]
            self.respond(200, content_type, (ASSETS / filename).read_bytes())
        elif parts.path in {"/api/history", "/api/alarms", "/api/trends"}:
            try:
                self.json_response(read_api(self.database, parts.path, parse_qs(parts.query)))
            except ValueError as error:
                self.json_response({"error": str(error)}, 400)
            except sqlite3.Error:
                self.json_response({"error": "The local history database could not be read."}, 503)
        else:
            self.send_error(404)

    def log_message(self, format, *args):
        pass


def main():
    default_database = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "MixingFillingPlant" / "plant_history.db"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=default_database)
    parser.add_argument("--port", type=int, default=0, help="Use an available port by default.")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    database = args.database.resolve()
    if not database.is_file():
        parser.exit(1, f"History database was not found at {database}.\n")
    if not all((ASSETS / filename).is_file() for filename, _ in STATIC_FILES.values()):
        parser.exit(1, "Keep the dashboard HTML and JavaScript files beside this script.\n")

    handler = partial(DashboardHandler, database=database)
    with ThreadingHTTPServer(("127.0.0.1", args.port), handler) as server:
        url = f"http://127.0.0.1:{server.server_port}/"
        print(f"Plant history: {url}", flush=True)
        if not args.no_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("Dashboard closed.")


if __name__ == "__main__":
    main()
