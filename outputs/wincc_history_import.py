"""Import WinCC alarms and trends into the local plant SQLite database."""

import argparse
import csv
import io
import os
import sqlite3
from bisect import bisect_right
from collections import defaultdict
from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


WINCC_EPOCH = datetime(1899, 12, 30)
CONTEXT_TAGS = {"AlarmContextBatchID": 0, "AlarmContextPhase": 1}
# WinCC writes the process tag name to the CSV. Prefer the live ID when both occur.
TREND_CONTEXT_TAGS = {"BatchId": 0, "TrendBatchID": 0, "BatchPhaseStatus": 1}
RUNTIME_BOUNDARIES = {"$RT_OFF$", "$RT_ON$"}
DATA_COLUMNS = {"VarName", "VarValue", "Validity", "Time_ms"}
ALARM_COLUMNS = {"Time_ms", "StateAfter", "MsgNumber", "MsgClass", "MsgText", "PLC"}

CREATE_ALARMS = """
CREATE TABLE IF NOT EXISTS alarms (
    source_id TEXT NOT NULL,
    occurred_at_utc TEXT NOT NULL,
    alarm_number INTEGER NOT NULL,
    alarm_class INTEGER NOT NULL,
    message TEXT NOT NULL,
    connection_name TEXT NOT NULL,
    batch_id INTEGER,
    phase INTEGER,
    PRIMARY KEY (source_id, occurred_at_utc, alarm_number, alarm_class, connection_name)
)
"""

CREATE_TRENDS = """
CREATE TABLE IF NOT EXISTS trend_samples (
    source_id TEXT NOT NULL,
    sampled_at_utc TEXT NOT NULL,
    tag_name TEXT NOT NULL,
    value REAL NOT NULL,
    batch_id INTEGER,
    phase INTEGER,
    PRIMARY KEY (source_id, sampled_at_utc, tag_name)
)
"""

INSERT_ALARM = """
INSERT INTO alarms (source_id, occurred_at_utc, alarm_number, alarm_class, message,
                    connection_name, batch_id, phase)
VALUES (?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (source_id, occurred_at_utc, alarm_number, alarm_class, connection_name)
DO UPDATE SET
    batch_id = COALESCE(alarms.batch_id, excluded.batch_id),
    phase = COALESCE(alarms.phase, excluded.phase)
WHERE (alarms.batch_id IS NULL AND excluded.batch_id IS NOT NULL)
   OR (alarms.phase IS NULL AND excluded.phase IS NOT NULL)
"""

INSERT_TREND = """
INSERT INTO trend_samples (source_id, sampled_at_utc, tag_name, value, batch_id, phase)
VALUES (?, ?, ?, ?, ?, ?)
ON CONFLICT (source_id, sampled_at_utc, tag_name)
DO UPDATE SET
    batch_id = COALESCE(trend_samples.batch_id, excluded.batch_id),
    phase = COALESCE(trend_samples.phase, excluded.phase)
WHERE (trend_samples.batch_id IS NULL AND excluded.batch_id IS NOT NULL)
   OR (trend_samples.phase IS NULL AND excluded.phase IS NOT NULL)
"""


def read_wincc_rows(folder, prefix, required_columns):
    paths = sorted(folder.glob(f"{prefix}*.csv"))
    if not paths:
        raise ValueError(f"No {prefix} CSV export found in {folder}")
    for path in paths:
        raw = path.read_bytes()
        if not raw:
            continue
        if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            text = raw.decode("utf-16")
        else:
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = raw.decode("cp1252")
        # Runtime may be appending a row as we read the file.
        if not text.endswith(("\n", "\r")):
            text = text[:text.rfind("\n") + 1]
        header = text.splitlines()[0] if text else ""
        if not header:
            continue
        delimiter = ";" if header.count(";") > header.count(",") else ","
        reader = csv.DictReader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
        if not required_columns <= set(reader.fieldnames or ()):
            raise ValueError(f"Unexpected WinCC columns in {path.name}")
        for row in reader:
            if any(row[column] is None for column in required_columns):
                raise ValueError(f"Incomplete row in {path.name} near line {reader.line_num}")
            yield row


def timestamp_utc(ticks, local_zone):
    """WinCC Time_ms encodes local Excel-serial days multiplied by one million."""
    local = WINCC_EPOCH + timedelta(microseconds=round(ticks * 86_400))
    utc = local.replace(tzinfo=local_zone).astimezone(UTC)
    # Match the fixed width used in saved batches so SQLite can compare times as text.
    return f"{utc:%Y-%m-%dT%H:%M:%S}.{utc.microsecond:06d}000Z"


def read_alarm_context(rows):
    events = []
    for row in rows:
        name = row["VarName"]
        if name in RUNTIME_BOUNDARIES:
            events.append((Decimal(row["Time_ms"]), None, None))
        elif name in CONTEXT_TAGS and row["Validity"] == "1":
            value = int(Decimal(row["VarValue"]))
            events.append((Decimal(row["Time_ms"]), CONTEXT_TAGS[name], value))
    events.sort(key=lambda event: event[0])
    times = []
    context = []
    state = [None, None]
    for ticks, index, value in events:
        if index is None:
            state = [None, None]
        else:
            state[index] = value
        times.append(ticks)
        context.append(tuple(state))
    return times, context


def alarm_records(rows, context_times, context_values, source, zone):
    for row in rows:
        if row["StateAfter"] != "1":
            continue
        ticks = Decimal(row["Time_ms"])
        index = bisect_right(context_times, ticks) - 1
        batch_id, phase = context_values[index] if index >= 0 else (None, None)
        yield (
            source, timestamp_utc(ticks, zone), int(row["MsgNumber"]), int(row["MsgClass"]),
            row["MsgText"], row["PLC"], batch_id, phase,
        )


def trend_records(rows, source, zone):
    values_by_time = defaultdict(dict)
    for row in rows:
        if row["Validity"] == "1" and row["VarName"] not in RUNTIME_BOUNDARIES:
            values_by_time[Decimal(row["Time_ms"])][row["VarName"]] = Decimal(row["VarValue"])
    for ticks, values in values_by_time.items():
        sample_time = timestamp_utc(ticks, zone)
        context = [None, None]
        for name, index in TREND_CONTEXT_TAGS.items():
            if name in values:
                context[index] = int(values[name])
        for name, value in values.items():
            if name not in TREND_CONTEXT_TAGS:
                yield source, sample_time, name, float(value), *context


def import_history(folder, database, source, zone):
    times, values = read_alarm_context(read_wincc_rows(folder, "PlantContextLog", DATA_COLUMNS))
    alarms = list(alarm_records(
        read_wincc_rows(folder, "PlantAlarmLog", ALARM_COLUMNS), times, values, source, zone
    ))
    trends = list(trend_records(read_wincc_rows(folder, "PlantTrendLog", DATA_COLUMNS), source, zone))
    database.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(database, timeout=10)) as connection, connection:
        connection.execute(CREATE_ALARMS)
        connection.execute(CREATE_TRENDS)
        before = connection.total_changes
        connection.executemany(INSERT_ALARM, alarms)
        alarm_changes = connection.total_changes - before
        before = connection.total_changes
        connection.executemany(INSERT_TREND, trends)
        trend_changes = connection.total_changes - before
    return len(alarms), alarm_changes, len(trends), trend_changes


def main():
    default_database = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "MixingFillingPlant" / "plant_history.db"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log_folder", type=Path, help="Folder where WinCC writes its CSV logs.")
    parser.add_argument("--database", type=Path, default=default_database)
    parser.add_argument("--source-id", default="PLC_MixingFilling")
    parser.add_argument("--timezone", default="Asia/Riyadh", help="Time zone of the WinCC Runtime PC.")
    args = parser.parse_args()
    try:
        alarms, alarm_changes, trends, trend_changes = import_history(
            args.log_folder, args.database, args.source_id, ZoneInfo(args.timezone)
        )
    except (OSError, ValueError, InvalidOperation, ZoneInfoNotFoundError, sqlite3.Error, csv.Error) as error:
        parser.exit(1, f"{error}\n")
    print(f"Incoming alarms: {alarms} read | {alarm_changes} added or updated")
    print(f"Trend samples: {trends} read | {trend_changes} added or updated")
    print(f"SQLite database: {args.database}")


if __name__ == "__main__":
    main()
