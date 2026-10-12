CREATE TABLE live_recording_batches(
  recording_id TEXT NOT NULL REFERENCES live_recordings(id),
  batch_id TEXT NOT NULL,
  linked_at TEXT NOT NULL,
  PRIMARY KEY(recording_id, batch_id)
);

INSERT INTO live_recording_batches(recording_id, batch_id, linked_at)
SELECT id, batch_id, COALESCE(updated_at, created_at)
FROM live_recordings
WHERE batch_id IS NOT NULL AND batch_id != '';
