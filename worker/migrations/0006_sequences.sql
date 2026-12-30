-- Old database sequences are preserved, and the tables that hand out ids after the move use
-- AUTOINCREMENT so sqlite_sequence carries the old last_value/is_called rather than MAX(id).
DROP TRIGGER project_gone;
DROP TRIGGER fold;

CREATE TABLE source_sequences (
	name TEXT PRIMARY KEY,
	table_name TEXT NOT NULL,
	last_value INTEGER NOT NULL,
	is_called INTEGER NOT NULL CHECK (is_called IN (0, 1))
) WITHOUT ROWID;

CREATE TABLE hits_new (
	id INTEGER PRIMARY KEY AUTOINCREMENT,
	person INTEGER NOT NULL REFERENCES people (id) ON DELETE CASCADE,
	project TEXT NOT NULL,
	day TEXT NOT NULL,
	path TEXT NOT NULL,
	visitor TEXT NOT NULL,
	referrer TEXT
);
INSERT INTO hits_new (id, person, project, day, path, visitor, referrer)
SELECT id, person, project, day, path, visitor, referrer FROM hits;
DROP TABLE hits;
ALTER TABLE hits_new RENAME TO hits;
CREATE INDEX hits_day ON hits (day);
CREATE INDEX hits_person ON hits (person, day);
CREATE INDEX hits_project ON hits (project, day);

CREATE TABLE waitlist_new (
	id INTEGER PRIMARY KEY AUTOINCREMENT,
	email TEXT NOT NULL UNIQUE,
	username TEXT NOT NULL,
	provider TEXT NOT NULL,
	hash TEXT NOT NULL DEFAULT '',
	made_at INTEGER NOT NULL,
	confirmed_at INTEGER NOT NULL DEFAULT 0,
	confirm_by INTEGER NOT NULL DEFAULT 0,
	invited_at INTEGER NOT NULL DEFAULT 0
);
INSERT INTO waitlist_new (id, email, username, provider, hash, made_at, confirmed_at, confirm_by, invited_at)
SELECT id, email, username, provider, hash, made_at, confirmed_at, confirm_by, invited_at FROM waitlist;
DROP TABLE waitlist;
ALTER TABLE waitlist_new RENAME TO waitlist;
CREATE UNIQUE INDEX waitlist_held ON waitlist (username) WHERE confirmed_at > 0;

CREATE TRIGGER project_gone AFTER DELETE ON projects BEGIN
	DELETE FROM versions WHERE project = OLD.id;
	DELETE FROM hits WHERE project = OLD.id;
	DELETE FROM day_totals WHERE project = OLD.id;
	DELETE FROM day_pages WHERE project = OLD.id;
	DELETE FROM day_referrers WHERE project = OLD.id;
	UPDATE objects SET check_at = unixepoch() + 900 WHERE key = OLD.preview_key;
END;

CREATE TRIGGER fold AFTER INSERT ON folds BEGIN
	INSERT INTO day_totals (person, project, day, views, visits) SELECT person, '', day, COUNT(*), COUNT(DISTINCT visitor) FROM hits WHERE day = NEW.day GROUP BY person
		ON CONFLICT (person, project, day) DO UPDATE SET views = views + excluded.views, visits = visits + excluded.visits;
	INSERT INTO day_totals (person, project, day, views, visits) SELECT person, project, day, COUNT(*), COUNT(DISTINCT visitor) FROM hits WHERE day = NEW.day GROUP BY person, project
		ON CONFLICT (person, project, day) DO UPDATE SET views = views + excluded.views, visits = visits + excluded.visits;
	INSERT INTO day_pages (project, day, path, views, visits) SELECT project, day, path, COUNT(*), COUNT(DISTINCT visitor) FROM hits WHERE day = NEW.day GROUP BY project, path
		ON CONFLICT (project, day, path) DO UPDATE SET views = views + excluded.views, visits = visits + excluded.visits;
	INSERT INTO day_referrers (person, project, day, host, views, visits) SELECT person, '', day, referrer, COUNT(*), COUNT(DISTINCT visitor) FROM hits WHERE day = NEW.day AND referrer IS NOT NULL GROUP BY person, referrer
		ON CONFLICT (person, project, day, host) DO UPDATE SET views = views + excluded.views, visits = visits + excluded.visits;
	INSERT INTO day_referrers (person, project, day, host, views, visits) SELECT person, project, day, referrer, COUNT(*), COUNT(DISTINCT visitor) FROM hits WHERE day = NEW.day AND referrer IS NOT NULL GROUP BY person, project, referrer
		ON CONFLICT (person, project, day, host) DO UPDATE SET views = views + excluded.views, visits = visits + excluded.visits;
	DELETE FROM hits WHERE day = NEW.day;
	DELETE FROM salts WHERE day = NEW.day;
	DELETE FROM folds WHERE day = NEW.day;
END;
