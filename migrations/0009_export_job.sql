-- For the nightly export: whether the operator asked for one now, whether one is running (never two at once, whoever began them),
-- and how the last one ended. No row until the first one, because a restore wants every table empty. Not in the export itself.
CREATE TABLE export_job (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  asked INTEGER NOT NULL DEFAULT 0,
  started_ms INTEGER NOT NULL DEFAULT 0,
  state TEXT NOT NULL DEFAULT 'none' CHECK (state IN ('none', 'running', 'done', 'failed')),
  error TEXT NOT NULL DEFAULT ''
);
