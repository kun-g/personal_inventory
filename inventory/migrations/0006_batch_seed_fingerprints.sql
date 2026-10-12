CREATE TABLE batch_seed_fingerprints(
  batch_id TEXT PRIMARY KEY REFERENCES batches(id) ON DELETE CASCADE,
  fingerprint TEXT NOT NULL
);
