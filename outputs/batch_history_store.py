"""Store completed or aborted PLC batches in the local SQLite archive."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime


CREATE_BATCHES = """
CREATE TABLE IF NOT EXISTS batches (
    source_id TEXT NOT NULL,
    batch_id INTEGER NOT NULL,
    recipe_index INTEGER NOT NULL,
    mode INTEGER NOT NULL,
    started_at_utc TEXT NOT NULL,
    finished_at_utc TEXT NOT NULL,
    start_clock_status INTEGER NOT NULL,
    finish_clock_status INTEGER NOT NULL,
    approved_bottle_count INTEGER NOT NULL,
    rejected_bottle_count INTEGER NOT NULL,
    outcome INTEGER NOT NULL,
    started_by TEXT NOT NULL,
    aborted_by TEXT NOT NULL,
    PRIMARY KEY (source_id, batch_id, started_at_utc)
)
"""

CREATE_BASELINE = """
CREATE TABLE IF NOT EXISTS batch_baseline (
    source_id TEXT NOT NULL,
    batch_id INTEGER NOT NULL,
    started_at_utc TEXT NOT NULL,
    PRIMARY KEY (source_id, batch_id, started_at_utc)
)
"""

CREATE_ARCHIVE_NUMBERS = """
CREATE TABLE IF NOT EXISTS batch_archive_numbers (
    archive_id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id TEXT NOT NULL,
    batch_id INTEGER NOT NULL,
    started_at_utc TEXT NOT NULL,
    UNIQUE (source_id, batch_id, started_at_utc)
)
"""

CREATE_ARCHIVE_NUMBER_TRIGGER = """
CREATE TRIGGER IF NOT EXISTS number_archived_batch
AFTER INSERT ON batches
BEGIN
    INSERT INTO batch_archive_numbers (source_id, batch_id, started_at_utc)
    VALUES (NEW.source_id, NEW.batch_id, NEW.started_at_utc)
    ON CONFLICT (source_id, batch_id, started_at_utc) DO NOTHING;
END
"""

INSERT_BATCH = """
INSERT INTO batches (
    source_id, batch_id, recipe_index, mode, started_at_utc, finished_at_utc,
    start_clock_status, finish_clock_status, approved_bottle_count,
    rejected_bottle_count, outcome, started_by, aborted_by
)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (source_id, batch_id, started_at_utc) DO NOTHING
"""


def ensure_batch_archive_numbers(connection):
    """Preserve existing archive numbers and assign new ones as batches arrive."""
    if connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'batch_archive_numbers'"
    ).fetchone():
        return
    connection.execute(CREATE_ARCHIVE_NUMBERS)
    connection.execute(
        "INSERT INTO batch_archive_numbers (archive_id, source_id, batch_id, started_at_utc) "
        "SELECT rowid, source_id, batch_id, started_at_utc FROM batches ORDER BY rowid"
    )
    connection.execute(CREATE_ARCHIVE_NUMBER_TRIGGER)


def initialize_batch_baseline(database, archive, source_id):
    """Copy archived batch identities once, without copying their history."""
    if not archive.is_file() or archive.resolve() == database.resolve():
        return None

    database.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(database, timeout=10)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        initialized = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'batch_baseline'"
        ).fetchone()
        if initialized:
            return None

        with closing(sqlite3.connect(archive.resolve().as_uri() + "?mode=ro", uri=True)) as source:
            keys = source.execute(
                "SELECT source_id, batch_id, started_at_utc FROM batches WHERE source_id = ?",
                (source_id,),
            ).fetchall()

        connection.execute(CREATE_BATCHES)
        connection.execute(CREATE_BASELINE)
        connection.executemany(
            "INSERT INTO batch_baseline (source_id, batch_id, started_at_utc) VALUES (?, ?, ?)",
            keys,
        )
    return len(keys)


def dtl_to_utc(dtl):
    """Format an RD_SYS_T timestamp while preserving its nanoseconds."""
    base = datetime(
        dtl["YEAR"], dtl["MONTH"], dtl["DAY"],
        dtl["HOUR"], dtl["MINUTE"], dtl["SECOND"], tzinfo=UTC,
    )
    return f"{base:%Y-%m-%dT%H:%M:%S}.{dtl['NANOSECOND']:09d}Z"


def save_batches(database, source_id, records):
    """Insert a PLC snapshot in one transaction. Return seen, added, and total counts."""
    rows = [
        (
            source_id, record["BatchID"], record["RecipeIndex"], record["Mode"],
            dtl_to_utc(record["StartedDT"]), dtl_to_utc(record["FinishedDT"]),
            record["StartClockStatus"], record["FinishClockStatus"],
            record["ApprovedBottleCount"], record["RejectedBottleCount"],
            record["Outcome"], record["StartedBy"] or "", record["AbortedBy"] or "",
        )
        for record in records
        if record["BatchID"] > 0
    ]

    database.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(database, timeout=10)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(CREATE_BATCHES)
        ensure_batch_archive_numbers(connection)
        connection.execute(CREATE_BASELINE)
        excluded = set(connection.execute(
            "SELECT batch_id, started_at_utc FROM batch_baseline WHERE source_id = ?",
            (source_id,),
        ))
        inserted = connection.executemany(INSERT_BATCH, (row for row in rows if (row[1], row[4]) not in excluded))
        added = inserted.rowcount
        (total,) = connection.execute(
            "SELECT COUNT(*) FROM batches WHERE source_id = ?", (source_id,)
        ).fetchone()
    return len(rows), added, total
