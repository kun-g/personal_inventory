CREATE TABLE item_purchases (
    id TEXT PRIMARY KEY,
    item_id TEXT NOT NULL REFERENCES items(id),
    line_id TEXT REFERENCES purchase_lines(id),
    document TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0, 1)),
    updated_at TEXT NOT NULL
);
CREATE INDEX item_purchases_item ON item_purchases(item_id, active);
CREATE UNIQUE INDEX item_purchases_line ON item_purchases(item_id, line_id) WHERE line_id IS NOT NULL;
CREATE TABLE item_purchase_links (
    id TEXT PRIMARY KEY,
    item_id TEXT NOT NULL REFERENCES items(id),
    line_id TEXT NOT NULL REFERENCES purchase_lines(id),
    status TEXT NOT NULL CHECK(status IN ('candidate', 'confirmed', 'rejected', 'unlinked')),
    reason TEXT NOT NULL,
    evidence TEXT NOT NULL DEFAULT '[]',
    source TEXT NOT NULL,
    actor TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL,
    UNIQUE(item_id, line_id)
);
CREATE INDEX item_purchase_links_item ON item_purchase_links(item_id, status);
CREATE INDEX item_purchase_links_line ON item_purchase_links(line_id, status);
