CREATE TABLE snapshots (
  tenant_id TEXT PRIMARY KEY,
  made_at INTEGER NOT NULL,
  data TEXT NOT NULL
);

CREATE TABLE notice_health (
  tenant_id TEXT PRIMARY KEY,
  chat TEXT NOT NULL,
  moved_to TEXT,
  ok INTEGER NOT NULL CHECK (ok IN (0, 1)),
  error TEXT NOT NULL,
  checked_at INTEGER NOT NULL,
  send_error TEXT
);
