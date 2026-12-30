-- A picture belongs to the version it was drawn from. projects.preview_key is the one a project shows: its live version's,
-- or the last one while that has none yet.
ALTER TABLE versions ADD COLUMN picture_key TEXT REFERENCES objects (key);
CREATE INDEX versions_picture ON versions (picture_key) WHERE picture_key IS NOT NULL;

-- How often drawing the one that is due was begun.
ALTER TABLE projects ADD COLUMN preview_tries INTEGER NOT NULL DEFAULT 0;
-- Each picture moves this on. When it is too far ahead, the next one waits: see app/previews.blood.
ALTER TABLE projects ADD COLUMN preview_free_at INTEGER NOT NULL DEFAULT 0;
-- The same for how often someone presses Refresh.
ALTER TABLE people ADD COLUMN refresh_free_at INTEGER NOT NULL DEFAULT 0;

-- A restored version looks like the one it came from.
CREATE TRIGGER version_restored AFTER INSERT ON versions WHEN NEW.restored_from IS NOT NULL BEGIN
	UPDATE versions SET picture_key = (SELECT picture_key FROM versions WHERE id = NEW.restored_from AND project = NEW.project) WHERE id = NEW.id;
END;

CREATE TRIGGER version_pictured AFTER UPDATE OF picture_key ON versions WHEN NEW.picture_key IS NOT OLD.picture_key BEGIN
	UPDATE projects SET preview_key = NEW.picture_key, preview_type = 'image/jpeg', preview_at = unixepoch() WHERE current = NEW.id AND NEW.picture_key IS NOT NULL;
	UPDATE objects SET check_at = unixepoch() + 900 WHERE key = OLD.picture_key;
END;

-- One that has its picture already doesn't need another when it goes live.
CREATE TRIGGER project_pictured AFTER UPDATE OF current ON projects WHEN NEW.current != OLD.current AND EXISTS (SELECT 1 FROM versions WHERE id = NEW.current AND picture_key IS NOT NULL) BEGIN
	UPDATE projects SET preview_key = (SELECT picture_key FROM versions WHERE id = NEW.current), preview_type = 'image/jpeg', preview_at = unixepoch(), preview_due_at = 0 WHERE id = NEW.id;
END;

-- Whatever asks for a new picture, or takes that back, starts the count again. Only beginning to draw changes both.
CREATE TRIGGER preview_asked AFTER UPDATE OF preview_due_at ON projects WHEN NEW.preview_due_at != OLD.preview_due_at AND NEW.preview_tries = OLD.preview_tries AND NEW.preview_tries > 0 BEGIN
	UPDATE projects SET preview_tries = 0 WHERE id = NEW.id;
END;

CREATE TRIGGER version_gone AFTER DELETE ON versions WHEN OLD.picture_key IS NOT NULL BEGIN
	UPDATE objects SET check_at = unixepoch() + 900 WHERE key = OLD.picture_key;
END;
