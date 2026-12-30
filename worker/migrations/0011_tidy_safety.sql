-- A row that disappeared gets at least a day before its bytes go, unless a person's own
-- action explains it (project deletion, replaced version, replaced upload/picture/preview).
-- Unexplained key losses are marked by check_at alone; explained keys get a row here.
-- Not exported: scheduler state.
CREATE TABLE tidy_explained (
	key TEXT PRIMARY KEY,
	at INTEGER NOT NULL DEFAULT 0
) WITHOUT ROWID;

ALTER TABLE tidy_state ADD COLUMN due_alert_at INTEGER NOT NULL DEFAULT 0;
ALTER TABLE tidy_state ADD COLUMN due_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE tidy_state ADD COLUMN due_total INTEGER NOT NULL DEFAULT 0;

-- Rows already waiting when this migration runs wait a day from now, never 15 minutes.
UPDATE objects SET check_at = unixepoch() + 86400 WHERE check_at > 0 AND check_at < unixepoch() + 86400;

-- The final part of a deliberate version deletion: mark keys that really became free as
-- explained (check_at +900) and drop pending marks on keys still used.
DROP TRIGGER IF EXISTS project_gone;
CREATE TRIGGER project_gone AFTER DELETE ON projects BEGIN
	INSERT OR IGNORE INTO tidy_explained (key, at)
		SELECT DISTINCT key, -1 FROM version_files WHERE version IN (SELECT id FROM versions WHERE project = OLD.id);
	INSERT OR IGNORE INTO tidy_explained (key, at)
		SELECT DISTINCT picture_key, -1 FROM versions WHERE project = OLD.id AND picture_key IS NOT NULL;
	DELETE FROM versions WHERE project = OLD.id;
	DELETE FROM hits WHERE project = OLD.id;
	DELETE FROM day_totals WHERE project = OLD.id;
	DELETE FROM day_pages WHERE project = OLD.id;
	DELETE FROM day_referrers WHERE project = OLD.id;
	UPDATE objects SET check_at = unixepoch() + 900
		WHERE key IN (SELECT key FROM tidy_explained WHERE at = -1)
		  AND NOT EXISTS (SELECT 1 FROM version_files WHERE key = objects.key)
		  AND NOT EXISTS (SELECT 1 FROM uploads WHERE key = objects.key)
		  AND NOT EXISTS (SELECT 1 FROM people WHERE picture_key = objects.key)
		  AND NOT EXISTS (SELECT 1 FROM projects WHERE preview_key = objects.key)
		  AND NOT EXISTS (SELECT 1 FROM versions WHERE picture_key = objects.key);
	UPDATE tidy_explained SET at = unixepoch() WHERE at = -1
		  AND NOT EXISTS (SELECT 1 FROM version_files WHERE key = tidy_explained.key)
		  AND NOT EXISTS (SELECT 1 FROM uploads WHERE key = tidy_explained.key)
		  AND NOT EXISTS (SELECT 1 FROM people WHERE picture_key = tidy_explained.key)
		  AND NOT EXISTS (SELECT 1 FROM projects WHERE preview_key = tidy_explained.key)
		  AND NOT EXISTS (SELECT 1 FROM versions WHERE picture_key = tidy_explained.key);
	DELETE FROM tidy_explained WHERE at = -1;
	INSERT OR IGNORE INTO tidy_explained (key, at)
		SELECT OLD.preview_key, unixepoch() WHERE OLD.preview_key IS NOT NULL
		  AND NOT EXISTS (SELECT 1 FROM version_files WHERE key = OLD.preview_key)
		  AND NOT EXISTS (SELECT 1 FROM uploads WHERE key = OLD.preview_key)
		  AND NOT EXISTS (SELECT 1 FROM people WHERE picture_key = OLD.preview_key)
		  AND NOT EXISTS (SELECT 1 FROM projects WHERE preview_key = OLD.preview_key)
		  AND NOT EXISTS (SELECT 1 FROM versions WHERE picture_key = OLD.preview_key);
	UPDATE objects SET check_at = unixepoch() + 900 WHERE key = OLD.preview_key AND check_at > 0;
END;

DROP TRIGGER IF EXISTS project_switched;
CREATE TRIGGER project_switched AFTER UPDATE OF current ON projects WHEN NEW.current != OLD.current BEGIN
	INSERT OR IGNORE INTO tidy_explained (key, at)
		SELECT DISTINCT key, -1 FROM version_files WHERE version = OLD.current AND EXISTS (SELECT 1 FROM versions WHERE id = NEW.current AND number > 0);
	INSERT OR IGNORE INTO tidy_explained (key, at)
		SELECT DISTINCT picture_key, -1 FROM versions WHERE id = OLD.current AND picture_key IS NOT NULL AND EXISTS (SELECT 1 FROM versions WHERE id = NEW.current AND number > 0);
	-- Back to one that was live before is undoing a restore: the restored version was never wanted.
	DELETE FROM versions WHERE id = OLD.current AND (SELECT number FROM versions WHERE id = NEW.current) > 0;
	UPDATE objects SET check_at = unixepoch() + 900
		WHERE key IN (SELECT key FROM tidy_explained WHERE at = -1)
		  AND NOT EXISTS (SELECT 1 FROM version_files WHERE key = objects.key)
		  AND NOT EXISTS (SELECT 1 FROM uploads WHERE key = objects.key)
		  AND NOT EXISTS (SELECT 1 FROM people WHERE picture_key = objects.key)
		  AND NOT EXISTS (SELECT 1 FROM projects WHERE preview_key = objects.key)
		  AND NOT EXISTS (SELECT 1 FROM versions WHERE picture_key = objects.key);
	UPDATE tidy_explained SET at = unixepoch() WHERE at = -1
		  AND NOT EXISTS (SELECT 1 FROM version_files WHERE key = tidy_explained.key)
		  AND NOT EXISTS (SELECT 1 FROM uploads WHERE key = tidy_explained.key)
		  AND NOT EXISTS (SELECT 1 FROM people WHERE picture_key = tidy_explained.key)
		  AND NOT EXISTS (SELECT 1 FROM projects WHERE preview_key = tidy_explained.key)
		  AND NOT EXISTS (SELECT 1 FROM versions WHERE picture_key = tidy_explained.key);
	DELETE FROM tidy_explained WHERE at = -1;
	UPDATE versions SET number = 1 + (SELECT number FROM versions WHERE id = OLD.current) WHERE id = NEW.current AND number = 0;
	UPDATE uploads SET consumed_at = NEW.updated_at, key = NULL WHERE id IN (SELECT upload FROM version_files WHERE version = NEW.current AND upload IS NOT NULL);
	-- The last five stay, the live one among them.
	UPDATE versions SET dropped_at = NEW.updated_at WHERE project = NEW.id AND number > 0 AND kept = 0 AND dropped_at = 0 AND number <= (SELECT number FROM versions WHERE id = NEW.current) - 5;
	UPDATE versions SET dropped_at = 0 WHERE project = NEW.id AND dropped_at > 0 AND number > (SELECT number FROM versions WHERE id = NEW.current) - 5;
END;

DROP TRIGGER IF EXISTS version_let_go;
CREATE TRIGGER version_let_go AFTER UPDATE OF kept ON versions WHEN NEW.kept = 0 AND OLD.kept = 1 BEGIN
	INSERT OR IGNORE INTO tidy_explained (key, at)
		SELECT DISTINCT key, -1 FROM version_files WHERE version = NEW.id AND NEW.number <= (SELECT MAX(number) FROM versions WHERE project = NEW.project) - 5;
	INSERT OR IGNORE INTO tidy_explained (key, at)
		SELECT DISTINCT picture_key, -1 FROM versions WHERE id = NEW.id AND picture_key IS NOT NULL AND NEW.number <= (SELECT MAX(number) FROM versions WHERE project = NEW.project) - 5;
	DELETE FROM versions WHERE id = NEW.id AND number <= (SELECT MAX(number) FROM versions WHERE project = NEW.project) - 5;
	UPDATE objects SET check_at = unixepoch() + 900
		WHERE key IN (SELECT key FROM tidy_explained WHERE at = -1)
		  AND NOT EXISTS (SELECT 1 FROM version_files WHERE key = objects.key)
		  AND NOT EXISTS (SELECT 1 FROM uploads WHERE key = objects.key)
		  AND NOT EXISTS (SELECT 1 FROM people WHERE picture_key = objects.key)
		  AND NOT EXISTS (SELECT 1 FROM projects WHERE preview_key = objects.key)
		  AND NOT EXISTS (SELECT 1 FROM versions WHERE picture_key = objects.key);
	UPDATE tidy_explained SET at = unixepoch() WHERE at = -1
		  AND NOT EXISTS (SELECT 1 FROM version_files WHERE key = tidy_explained.key)
		  AND NOT EXISTS (SELECT 1 FROM uploads WHERE key = tidy_explained.key)
		  AND NOT EXISTS (SELECT 1 FROM people WHERE picture_key = tidy_explained.key)
		  AND NOT EXISTS (SELECT 1 FROM projects WHERE preview_key = tidy_explained.key)
		  AND NOT EXISTS (SELECT 1 FROM versions WHERE picture_key = tidy_explained.key);
	DELETE FROM tidy_explained WHERE at = -1;
END;

DROP TRIGGER IF EXISTS version_file_gone;
CREATE TRIGGER version_file_gone AFTER DELETE ON version_files BEGIN
	UPDATE objects SET check_at = CASE
			WHEN EXISTS (SELECT 1 FROM tidy_explained WHERE key = OLD.key AND at >= 0) THEN unixepoch() + 900
			ELSE unixepoch() + 86400
		END
		WHERE key = OLD.key AND NOT EXISTS (SELECT 1 FROM version_files WHERE key = OLD.key);
END;

DROP TRIGGER IF EXISTS version_gone;
CREATE TRIGGER version_gone AFTER DELETE ON versions WHEN OLD.picture_key IS NOT NULL BEGIN
	UPDATE objects SET check_at = CASE
			WHEN EXISTS (SELECT 1 FROM tidy_explained WHERE key = OLD.picture_key AND at >= 0) THEN unixepoch() + 900
			ELSE unixepoch() + 86400
		END
		WHERE key = OLD.picture_key;
END;

DROP TRIGGER IF EXISTS upload_gone;
CREATE TRIGGER upload_gone AFTER DELETE ON uploads WHEN OLD.key IS NOT NULL BEGIN
	UPDATE objects SET check_at = unixepoch() + 86400 WHERE key = OLD.key;
END;

DROP TRIGGER IF EXISTS upload_replaced;
CREATE TRIGGER upload_replaced AFTER UPDATE OF key ON uploads WHEN OLD.key IS NOT NULL AND NEW.key IS NOT NULL AND OLD.key IS NOT NEW.key BEGIN
	INSERT OR IGNORE INTO tidy_explained (key, at)
		SELECT OLD.key, unixepoch()
		WHERE NOT EXISTS (SELECT 1 FROM version_files WHERE key = OLD.key)
		  AND NOT EXISTS (SELECT 1 FROM uploads WHERE key = OLD.key)
		  AND NOT EXISTS (SELECT 1 FROM people WHERE picture_key = OLD.key)
		  AND NOT EXISTS (SELECT 1 FROM projects WHERE preview_key = OLD.key)
		  AND NOT EXISTS (SELECT 1 FROM versions WHERE picture_key = OLD.key);
	UPDATE objects SET check_at = unixepoch() + 900 WHERE key = OLD.key AND EXISTS (SELECT 1 FROM tidy_explained WHERE key = OLD.key AND at >= 0);
END;

DROP TRIGGER IF EXISTS picture_replaced;
CREATE TRIGGER picture_replaced AFTER UPDATE OF picture_key ON people WHEN OLD.picture_key IS NOT NULL AND OLD.picture_key IS NOT NEW.picture_key BEGIN
	INSERT OR IGNORE INTO tidy_explained (key, at)
		SELECT OLD.picture_key, unixepoch()
		WHERE NOT EXISTS (SELECT 1 FROM version_files WHERE key = OLD.picture_key)
		  AND NOT EXISTS (SELECT 1 FROM uploads WHERE key = OLD.picture_key)
		  AND NOT EXISTS (SELECT 1 FROM people WHERE picture_key = OLD.picture_key)
		  AND NOT EXISTS (SELECT 1 FROM projects WHERE preview_key = OLD.picture_key)
		  AND NOT EXISTS (SELECT 1 FROM versions WHERE picture_key = OLD.picture_key);
	UPDATE objects SET check_at = unixepoch() + 900 WHERE key = OLD.picture_key AND EXISTS (SELECT 1 FROM tidy_explained WHERE key = OLD.picture_key AND at >= 0);
END;

DROP TRIGGER IF EXISTS preview_replaced;
CREATE TRIGGER preview_replaced AFTER UPDATE OF preview_key ON projects WHEN OLD.preview_key IS NOT NULL AND OLD.preview_key IS NOT NEW.preview_key BEGIN
	INSERT OR IGNORE INTO tidy_explained (key, at)
		SELECT OLD.preview_key, unixepoch()
		WHERE NOT EXISTS (SELECT 1 FROM version_files WHERE key = OLD.preview_key)
		  AND NOT EXISTS (SELECT 1 FROM uploads WHERE key = OLD.preview_key)
		  AND NOT EXISTS (SELECT 1 FROM people WHERE picture_key = OLD.preview_key)
		  AND NOT EXISTS (SELECT 1 FROM projects WHERE preview_key = OLD.preview_key)
		  AND NOT EXISTS (SELECT 1 FROM versions WHERE picture_key = OLD.preview_key);
	UPDATE objects SET check_at = unixepoch() + 900 WHERE key = OLD.preview_key AND EXISTS (SELECT 1 FROM tidy_explained WHERE key = OLD.preview_key AND at >= 0);
END;

DROP TRIGGER IF EXISTS version_pictured;
CREATE TRIGGER version_pictured AFTER UPDATE OF picture_key ON versions WHEN NEW.picture_key IS NOT OLD.picture_key BEGIN
	UPDATE projects SET preview_key = NEW.picture_key, preview_type = 'image/jpeg', preview_at = unixepoch() WHERE current = NEW.id AND NEW.picture_key IS NOT NULL;
	INSERT OR IGNORE INTO tidy_explained (key, at)
		SELECT OLD.picture_key, unixepoch() WHERE OLD.picture_key IS NOT NULL
		  AND NOT EXISTS (SELECT 1 FROM version_files WHERE key = OLD.picture_key)
		  AND NOT EXISTS (SELECT 1 FROM uploads WHERE key = OLD.picture_key)
		  AND NOT EXISTS (SELECT 1 FROM people WHERE picture_key = OLD.picture_key)
		  AND NOT EXISTS (SELECT 1 FROM projects WHERE preview_key = OLD.picture_key)
		  AND NOT EXISTS (SELECT 1 FROM versions WHERE picture_key = OLD.picture_key);
	UPDATE objects SET check_at = unixepoch() + 900 WHERE key = OLD.picture_key AND EXISTS (SELECT 1 FROM tidy_explained WHERE key = OLD.picture_key AND at >= 0);
END;

CREATE TRIGGER IF NOT EXISTS version_kept AFTER INSERT ON version_files BEGIN
	DELETE FROM tidy_explained WHERE key = NEW.key;
	UPDATE objects SET check_at = 0 WHERE key = NEW.key;
END;
