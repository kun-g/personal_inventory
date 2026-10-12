CREATE TABLE live_recordings(
  id TEXT PRIMARY KEY,
  batch_id TEXT,
  status TEXT NOT NULL,
  slice_mode TEXT NOT NULL,
  segment_count INTEGER,
  started_at TEXT NOT NULL,
  ended_at TEXT,
  video_relpath TEXT,
  duration_seconds REAL,
  reviewed_at TEXT,
  purge_after TEXT,
  error TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE live_recording_segments(
  recording_id TEXT NOT NULL REFERENCES live_recordings(id),
  sequence INTEGER NOT NULL,
  byte_size INTEGER NOT NULL,
  sha256 TEXT NOT NULL,
  content_type TEXT NOT NULL,
  stored_name TEXT NOT NULL,
  received_at TEXT NOT NULL,
  PRIMARY KEY(recording_id, sequence)
);

CREATE INDEX live_recordings_batch ON live_recordings(batch_id);
CREATE INDEX live_recordings_purge ON live_recordings(purge_after);
