ALTER TABLE models ADD COLUMN price_currency TEXT NOT NULL DEFAULT 'USD';
ALTER TABLE models ADD COLUMN price_source TEXT;
ALTER TABLE models ADD COLUMN price_effective_date TEXT;
ALTER TABLE models ADD COLUMN price_verified_at TEXT;

CREATE TABLE IF NOT EXISTS diagnostics (
    diagnostic_id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    model_id TEXT NOT NULL,
    diagnostic_type TEXT NOT NULL,
    status TEXT NOT NULL,
    response_text TEXT,
    usage_json TEXT,
    provider_metadata_json TEXT,
    error_code TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL,
    completed_at TEXT
);

