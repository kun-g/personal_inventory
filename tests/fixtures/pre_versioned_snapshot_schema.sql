CREATE TABLE locations(
          id TEXT PRIMARY KEY, code TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
          parent_id TEXT REFERENCES locations(id), created_at TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1, archived INTEGER NOT NULL DEFAULT 0, is_system INTEGER NOT NULL DEFAULT 0, system_type TEXT);

CREATE TABLE items(
          id TEXT PRIMARY KEY, name TEXT NOT NULL, location_id TEXT NOT NULL REFERENCES locations(id),
          quantity REAL, precision TEXT NOT NULL CHECK(precision IN ('exact','estimate','unknown')),
          unit TEXT NOT NULL, category TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '',
          condition TEXT NOT NULL DEFAULT 'untested', identity TEXT NOT NULL DEFAULT 'pending',
          notes TEXT NOT NULL DEFAULT '', photos TEXT NOT NULL DEFAULT '[]',
          source TEXT UNIQUE, original TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
          version INTEGER NOT NULL DEFAULT 1, usage_frequency TEXT,
          CHECK(quantity IS NULL OR quantity>=0),
          CHECK((precision='unknown' AND quantity IS NULL) OR (precision!='unknown' AND quantity IS NOT NULL)));

CREATE TABLE operations(
          id TEXT PRIMARY KEY, kind TEXT NOT NULL, item_id TEXT, payload_hash TEXT NOT NULL,
          result TEXT NOT NULL, created_at TEXT NOT NULL, actor TEXT, reason TEXT);

CREATE TABLE history(
          id INTEGER PRIMARY KEY, item_id TEXT NOT NULL REFERENCES items(id),
          before_json TEXT, after_json TEXT NOT NULL, reason TEXT NOT NULL, created_at TEXT NOT NULL, actor TEXT NOT NULL DEFAULT 'web', operation_id TEXT);

CREATE TABLE recognition_jobs(
          id TEXT PRIMARY KEY, item_id TEXT NOT NULL REFERENCES items(id), version INTEGER NOT NULL,
          photos TEXT NOT NULL, status TEXT NOT NULL, candidate TEXT, error TEXT,
          model TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);

CREATE TABLE photo_jobs(
          id TEXT PRIMARY KEY, original TEXT NOT NULL, status TEXT NOT NULL,
          error TEXT, attempts INTEGER NOT NULL DEFAULT 0, origin TEXT NOT NULL DEFAULT 'user' CHECK(origin IN ('user','reference','generated')));

CREATE TABLE batches(
          id TEXT PRIMARY KEY, photos TEXT NOT NULL, location_id TEXT NOT NULL,
          status TEXT NOT NULL, progress INTEGER NOT NULL DEFAULT 0,
          candidates TEXT NOT NULL DEFAULT '[]', version INTEGER NOT NULL DEFAULT 1,
          created_at TEXT NOT NULL, updated_at TEXT NOT NULL, source_item_id TEXT, attempts INTEGER NOT NULL DEFAULT 0, retry_at REAL, error TEXT, note TEXT NOT NULL DEFAULT '', photo_notes TEXT NOT NULL DEFAULT '{}', dismissed_links TEXT NOT NULL DEFAULT '[]');

CREATE TABLE batch_feedback(
          id TEXT PRIMARY KEY, batch_id TEXT NOT NULL, candidate_ids TEXT NOT NULL,
          opinion TEXT NOT NULL, status TEXT NOT NULL, source TEXT NOT NULL,
          result TEXT, error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);

CREATE TABLE showcase_jobs(
            photo_id TEXT PRIMARY KEY, status TEXT NOT NULL, background TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0, error TEXT, result TEXT NOT NULL DEFAULT '{}', started_at REAL);

CREATE INDEX showcase_job_status ON showcase_jobs(status,started_at);

CREATE TABLE showcase_inputs_changed(id INTEGER PRIMARY KEY CHECK(id=1));

CREATE TRIGGER showcase_item_insert AFTER INSERT ON items BEGIN
                INSERT OR IGNORE INTO showcase_inputs_changed VALUES(1);
            END;

CREATE TRIGGER showcase_item_update AFTER UPDATE OF photos,category ON items
            WHEN old.photos!=new.photos OR old.category!=new.category BEGIN
                INSERT OR IGNORE INTO showcase_inputs_changed VALUES(1);
            END;

CREATE TRIGGER showcase_item_delete AFTER DELETE ON items BEGIN
                INSERT OR IGNORE INTO showcase_inputs_changed VALUES(1);
            END;

CREATE TABLE showcase_candidates(
            id TEXT PRIMARY KEY, item_id TEXT NOT NULL REFERENCES items(id),
            kind TEXT NOT NULL CHECK(kind IN ('reference','generated')), photo_id TEXT NOT NULL,
            source_url TEXT, image_url TEXT, source TEXT NOT NULL, note TEXT NOT NULL,
            created_at TEXT NOT NULL);

CREATE INDEX showcase_candidate_item ON showcase_candidates(item_id);

CREATE INDEX showcase_candidate_photo ON showcase_candidates(photo_id);

CREATE TABLE item_showcases(
            item_id TEXT PRIMARY KEY REFERENCES items(id),
            kind TEXT NOT NULL DEFAULT 'cutout' CHECK(kind IN ('cutout','reference','generated','original')),
            photo_id TEXT, candidate_id TEXT REFERENCES showcase_candidates(id),
            version INTEGER NOT NULL DEFAULT 1, confirmed_by_user INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL);

CREATE TABLE showcase_history(
            id INTEGER PRIMARY KEY, item_id TEXT NOT NULL REFERENCES items(id),
            before_json TEXT NOT NULL, after_json TEXT NOT NULL, reason TEXT NOT NULL, created_at TEXT NOT NULL, actor TEXT NOT NULL DEFAULT 'web', operation_id TEXT);

CREATE TRIGGER new_item_showcase AFTER INSERT ON items BEGIN
            INSERT INTO item_showcases(item_id,updated_at) VALUES(new.id,new.created_at);
        END;

CREATE TABLE location_history(
                id INTEGER PRIMARY KEY, location_id TEXT NOT NULL, kind TEXT NOT NULL,
                before_json TEXT, after_json TEXT, version INTEGER NOT NULL,
                reason TEXT NOT NULL, created_at TEXT NOT NULL, actor TEXT NOT NULL DEFAULT 'web', operation_id TEXT);

CREATE INDEX location_history_location ON location_history(location_id,id);

CREATE TABLE stock_item_events(
        item_id TEXT NOT NULL REFERENCES items(id), version INTEGER NOT NULL,
        history_id INTEGER REFERENCES history(id), operation_id TEXT NOT NULL,
        actor TEXT NOT NULL, kind TEXT NOT NULL, PRIMARY KEY(item_id,version));

CREATE TABLE stock_transfers(
        operation_id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES items(id),
        target_id TEXT NOT NULL REFERENCES items(id), quantity REAL NOT NULL CHECK(quantity>0),
        unit TEXT NOT NULL, actor TEXT NOT NULL, reason TEXT NOT NULL, created_at TEXT NOT NULL);

CREATE TABLE item_attributes(
          item_id TEXT PRIMARY KEY REFERENCES items(id),
          document TEXT NOT NULL, version INTEGER NOT NULL, updated_at TEXT NOT NULL);

CREATE TABLE attribute_history(
          id INTEGER PRIMARY KEY, item_id TEXT NOT NULL REFERENCES items(id),
          before_json TEXT, after_json TEXT, reason TEXT NOT NULL, created_at TEXT NOT NULL);

CREATE TABLE location_audits(
            id TEXT PRIMARY KEY, location_id TEXT NOT NULL, status TEXT NOT NULL,
            reason TEXT NOT NULL, interval_days INTEGER NOT NULL, completed_at TEXT NOT NULL,
            reverted_at TEXT, present_count INTEGER NOT NULL, missing_count INTEGER NOT NULL,
            extra_created_count INTEGER NOT NULL, extra_pending_count INTEGER NOT NULL);

CREATE TABLE location_audit_lines(
            id INTEGER PRIMARY KEY, audit_id TEXT NOT NULL, location_id TEXT NOT NULL,
            kind TEXT NOT NULL, item_id TEXT, observation_id TEXT, name TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '', status TEXT NOT NULL, resolved_by TEXT,
            created_at TEXT NOT NULL, usage_before TEXT, usage_after TEXT);

CREATE INDEX location_audits_loc
            ON location_audits(location_id, status, completed_at);

CREATE INDEX location_audit_lines_open
            ON location_audit_lines(location_id, status, kind);

CREATE TABLE book_lookups(
        id TEXT PRIMARY KEY, item_id TEXT NOT NULL REFERENCES items(id),
        isbn TEXT NOT NULL, item_version INTEGER NOT NULL, attribute_version INTEGER NOT NULL,
        result TEXT NOT NULL, created_at TEXT NOT NULL);

CREATE TABLE candidate_merges(
        id TEXT PRIMARY KEY, batch_id TEXT NOT NULL REFERENCES batches(id),
        candidate_id TEXT NOT NULL, item_id TEXT NOT NULL REFERENCES items(id),
        history_id INTEGER NOT NULL REFERENCES history(id),
        attribute_history_id INTEGER, undo_attribute_history_id INTEGER, item_version INTEGER NOT NULL,
        attribute_version INTEGER NOT NULL, reverted INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL);

CREATE INDEX candidate_merges_item ON candidate_merges(item_id);

CREATE TABLE item_version_restorations(
        item_id TEXT NOT NULL REFERENCES items(id), entity TEXT NOT NULL,
        version INTEGER NOT NULL, restored_version INTEGER NOT NULL,
        PRIMARY KEY(item_id,entity,version),
        CHECK(entity IN ('item','attributes')),
        CHECK(restored_version >= 0 AND restored_version < version));
