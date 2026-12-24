-- Mixing & Filling Plant SQLite source
-- Named parameters and question marks are bound by Python.

-- CREATE_BATCHES from batch_history_store.py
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
);

-- CREATE_BASELINE from batch_history_store.py
CREATE TABLE IF NOT EXISTS batch_baseline (
    source_id TEXT NOT NULL,
    batch_id INTEGER NOT NULL,
    started_at_utc TEXT NOT NULL,
    PRIMARY KEY (source_id, batch_id, started_at_utc)
);

-- INSERT_BATCH from batch_history_store.py
INSERT INTO batches (
    source_id, batch_id, recipe_index, mode, started_at_utc, finished_at_utc,
    start_clock_status, finish_clock_status, approved_bottle_count,
    rejected_bottle_count, outcome, started_by, aborted_by
)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (source_id, batch_id, started_at_utc) DO NOTHING;

-- CREATE_ALARMS from wincc_history_import.py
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
);

-- CREATE_TRENDS from wincc_history_import.py
CREATE TABLE IF NOT EXISTS trend_samples (
    source_id TEXT NOT NULL,
    sampled_at_utc TEXT NOT NULL,
    tag_name TEXT NOT NULL,
    value REAL NOT NULL,
    batch_id INTEGER,
    phase INTEGER,
    PRIMARY KEY (source_id, sampled_at_utc, tag_name)
);

-- INSERT_ALARM from wincc_history_import.py
INSERT INTO alarms (source_id, occurred_at_utc, alarm_number, alarm_class, message,
                    connection_name, batch_id, phase)
VALUES (?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (source_id, occurred_at_utc, alarm_number, alarm_class, connection_name)
DO UPDATE SET
    batch_id = COALESCE(alarms.batch_id, excluded.batch_id),
    phase = COALESCE(alarms.phase, excluded.phase)
WHERE (alarms.batch_id IS NULL AND excluded.batch_id IS NOT NULL)
   OR (alarms.phase IS NULL AND excluded.phase IS NOT NULL);

-- INSERT_TREND from wincc_history_import.py
INSERT INTO trend_samples (source_id, sampled_at_utc, tag_name, value, batch_id, phase)
VALUES (?, ?, ?, ?, ?, ?)
ON CONFLICT (source_id, sampled_at_utc, tag_name)
DO UPDATE SET
    batch_id = COALESCE(trend_samples.batch_id, excluded.batch_id),
    phase = COALESCE(trend_samples.phase, excluded.phase)
WHERE (trend_samples.batch_id IS NULL AND excluded.batch_id IS NOT NULL)
   OR (trend_samples.phase IS NULL AND excluded.phase IS NOT NULL);

-- WINCC_BATCH_WINDOW from plant_dashboard.py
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
LIMIT 1;

-- Recent batch history
SELECT * FROM batches ORDER BY finished_at_utc DESC LIMIT 100;

-- Selected trend series in the WinCC interval returned by WINCC_BATCH_WINDOW
SELECT sampled_at_utc, tag_name, value, batch_id, phase
FROM trend_samples
WHERE tag_name IN (:first_tag, :second_tag)
  AND source_id = :source_id AND batch_id = :batch_id
  AND sampled_at_utc >= :started_at
  AND (:next_started_at IS NULL OR sampled_at_utc < :next_started_at)
ORDER BY sampled_at_utc, tag_name;
