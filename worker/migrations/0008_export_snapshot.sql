-- Nightly export: one SQL statement copies every exported table at one snapshot into these rows;
-- pieces are written from this snapshot and verified before latest.json changes.
CREATE TABLE export_snapshot_rows (
	run TEXT NOT NULL,
	tbl TEXT NOT NULL,
	ord INTEGER NOT NULL,
	row_json TEXT NOT NULL,
	PRIMARY KEY (run, tbl, ord)
) WITHOUT ROWID;
