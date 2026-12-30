-- When clean-up last looked for unknown R2 objects (once a day) and last refused them.
-- Not exported: it is scheduler state, recreated empty on a restore.
CREATE TABLE tidy_state (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  unknown_checked_at INTEGER NOT NULL DEFAULT 0,
  unknown_alert_at INTEGER NOT NULL DEFAULT 0,
  unknown_count INTEGER NOT NULL DEFAULT 0,
  unknown_total INTEGER NOT NULL DEFAULT 0
);
