CREATE TABLE live_backfill_jobs(
  id TEXT PRIMARY KEY REFERENCES live_recordings(id),
  status TEXT NOT NULL,
  attempts INTEGER NOT NULL DEFAULT 0,
  retry_at REAL,
  progress INTEGER NOT NULL DEFAULT 0,
  found_count INTEGER NOT NULL DEFAULT 0,
  result TEXT NOT NULL DEFAULT '{}',
  error TEXT,
  started_at REAL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE live_captures(
  recording_id TEXT NOT NULL REFERENCES live_recordings(id),
  photo_id TEXT NOT NULL,
  offset_seconds REAL NOT NULL,
  item_index INTEGER NOT NULL,
  label TEXT NOT NULL DEFAULT '',
  PRIMARY KEY(recording_id, photo_id)
);
