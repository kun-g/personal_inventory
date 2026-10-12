CREATE TABLE purchase_orders (
    id TEXT PRIMARY KEY,
    platform TEXT NOT NULL,
    order_number TEXT NOT NULL,
    document TEXT NOT NULL,
    digest TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(platform, order_number)
);
CREATE TABLE purchase_lines (
    id TEXT PRIMARY KEY,
    source_order_id TEXT NOT NULL REFERENCES purchase_orders(id),
    document TEXT NOT NULL,
    digest TEXT NOT NULL,
    corrections TEXT NOT NULL DEFAULT '{}',
    version INTEGER NOT NULL DEFAULT 1,
    active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),
    updated_at TEXT NOT NULL
);
CREATE INDEX purchase_lines_order ON purchase_lines(source_order_id, active);
CREATE TABLE purchase_reference_history (
    id INTEGER PRIMARY KEY,
    entity_kind TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    before_json TEXT,
    after_json TEXT NOT NULL,
    actor TEXT NOT NULL,
    reason TEXT NOT NULL,
    operation_id TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX purchase_reference_history_entity ON purchase_reference_history(entity_kind, entity_id, id);
