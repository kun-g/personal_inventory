CREATE TABLE digital_holdings (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    group_code TEXT NOT NULL,
    amount TEXT,
    currency TEXT NOT NULL,
    cycle TEXT NOT NULL,
    cycle_years INTEGER,
    quantity INTEGER NOT NULL DEFAULT 1 CHECK(quantity >= 1),
    last_charged_on TEXT,
    next_charge_on TEXT,
    cycle_anchor_on TEXT,
    channel TEXT NOT NULL DEFAULT '',
    used_by TEXT NOT NULL,
    paid_by TEXT NOT NULL,
    status TEXT NOT NULL,
    ends_on TEXT,
    impact TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    evidence TEXT NOT NULL DEFAULT '[]',
    item_id TEXT REFERENCES items(id),
    source TEXT,
    source_id TEXT,
    source_digest TEXT,
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(source, source_id)
);
CREATE INDEX digital_holdings_status ON digital_holdings(status, kind);
CREATE TABLE digital_phones (
    holding_id TEXT PRIMARY KEY REFERENCES digital_holdings(id),
    number TEXT NOT NULL UNIQUE,
    carrier TEXT NOT NULL DEFAULT '',
    purpose TEXT NOT NULL DEFAULT '',
    payment TEXT NOT NULL,
    last_topup_on TEXT,
    bound_accounts TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE digital_charges (
    id TEXT PRIMARY KEY,
    holding_id TEXT NOT NULL REFERENCES digital_holdings(id),
    charged_on TEXT NOT NULL,
    amount TEXT NOT NULL,
    currency TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    source_key TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(holding_id, source_key)
);
CREATE INDEX digital_charges_holding ON digital_charges(holding_id, charged_on);
CREATE TABLE digital_history (
    id INTEGER PRIMARY KEY,
    holding_id TEXT NOT NULL REFERENCES digital_holdings(id),
    before_json TEXT,
    after_json TEXT NOT NULL,
    actor TEXT NOT NULL,
    reason TEXT NOT NULL,
    operation_id TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX digital_history_holding ON digital_history(holding_id, id);
