-- Times are whole seconds since 1970, days are 'YYYY-MM-DD' in UTC. Sessions and upload addresses are kept only as SHA-256.
--
-- D1 has no transactions that wait for an answer, only statements that happen whole or not at all. So what has to happen
-- together with a change of the live version is in triggers here: it is part of the one statement that makes the change.

CREATE TABLE people (
	-- The same number the Django app gave them.
	id INTEGER PRIMARY KEY AUTOINCREMENT,
	-- Who they are at the sign-in server. The only thing people are recognized by.
	sub TEXT UNIQUE,
	-- Their subdomain. Set once: published addresses would move otherwise.
	handle TEXT NOT NULL UNIQUE,
	email TEXT NOT NULL DEFAULT '',
	-- From the sign-in server, and never shown to others. display_name is what they chose for their public page.
	name TEXT NOT NULL DEFAULT '',
	display_name TEXT NOT NULL DEFAULT '',
	bio TEXT NOT NULL DEFAULT '',
	picture_key TEXT REFERENCES objects (key),
	picture_type TEXT NOT NULL DEFAULT '',
	picture_size INTEGER NOT NULL DEFAULT 0,
	-- A public project shown at the root of their address instead of the card.
	profile_project TEXT REFERENCES projects (id) ON DELETE SET NULL,
	off INTEGER NOT NULL DEFAULT 0,
	made_at INTEGER NOT NULL,
	seen_at INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX people_picture ON people (picture_key) WHERE picture_key IS NOT NULL;
CREATE INDEX people_profile ON people (profile_project) WHERE profile_project IS NOT NULL;

CREATE TABLE sessions (
	hash TEXT PRIMARY KEY,
	person INTEGER NOT NULL REFERENCES people (id) ON DELETE CASCADE,
	made_at INTEGER NOT NULL,
	seen_at INTEGER NOT NULL,
	expires_at INTEGER NOT NULL
) WITHOUT ROWID;
CREATE INDEX sessions_person ON sessions (person);
CREATE INDEX sessions_expires ON sessions (expires_at);

-- Everything in R2. A row is written before its bytes and removed after them, so nothing there is ever unknown here.
CREATE TABLE objects (
	key TEXT PRIMARY KEY,
	made_at INTEGER NOT NULL,
	-- When to see whether anything still uses it. 0 is never: something does.
	check_at INTEGER NOT NULL,
	-- 1 while it is being deleted. No version may take it up again.
	gone INTEGER NOT NULL DEFAULT 0
) WITHOUT ROWID;
CREATE INDEX objects_check ON objects (check_at) WHERE check_at > 0;

CREATE TABLE projects (
	id TEXT PRIMARY KEY,
	person INTEGER NOT NULL REFERENCES people (id) ON DELETE CASCADE,
	slug TEXT NOT NULL,
	title TEXT NOT NULL DEFAULT '',
	visibility TEXT NOT NULL CHECK (visibility IN ('public', 'private')),
	-- The live version. Changing this is what publishing is.
	current INTEGER NOT NULL REFERENCES versions (id),
	made_at INTEGER NOT NULL,
	updated_at INTEGER NOT NULL,
	preview_key TEXT REFERENCES objects (key),
	preview_type TEXT NOT NULL DEFAULT '',
	preview_at INTEGER NOT NULL DEFAULT 0,
	-- When to draw a new one. 0 is never.
	preview_due_at INTEGER NOT NULL DEFAULT 0,
	UNIQUE (person, slug)
);
CREATE UNIQUE INDEX projects_current ON projects (current);
CREATE INDEX projects_preview ON projects (preview_key) WHERE preview_key IS NOT NULL;
CREATE INDEX projects_due ON projects (preview_due_at) WHERE preview_due_at > 0;

-- Slugs a project had before. They still lead to it.
CREATE TABLE aliases (
	person INTEGER NOT NULL REFERENCES people (id) ON DELETE CASCADE,
	slug TEXT NOT NULL,
	project TEXT NOT NULL REFERENCES projects (id) ON DELETE CASCADE,
	PRIMARY KEY (person, slug)
) WITHOUT ROWID;
CREATE INDEX aliases_project ON aliases (project);

-- What a project's files were at one moment. Never changed once it is live.
CREATE TABLE versions (
	-- Never used twice, so a version that is gone can't be mistaken for another.
	id INTEGER PRIMARY KEY AUTOINCREMENT,
	-- No reference: a new project's first version is written before the project is.
	project TEXT NOT NULL,
	person INTEGER NOT NULL REFERENCES people (id) ON DELETE CASCADE,
	-- Its place in the history, without gaps. 0 until it goes live.
	number INTEGER NOT NULL DEFAULT 0,
	made_at INTEGER NOT NULL,
	-- When newer ones pushed it off the list. It stays a little longer, so that undoing a restore brings it back.
	dropped_at INTEGER NOT NULL DEFAULT 0,
	-- What published it, by name, or '' for the person in the dashboard.
	client TEXT NOT NULL DEFAULT '',
	restored_from INTEGER,
	-- When the version it was restored from was made. That one may be gone.
	restored_at INTEGER NOT NULL DEFAULT 0,
	files INTEGER NOT NULL,
	bytes INTEGER NOT NULL,
	-- {"added":[..],"changed":[..],"removed":[..]}: paths, against the version before.
	changes TEXT NOT NULL,
	kept INTEGER NOT NULL DEFAULT 0,
	name TEXT NOT NULL DEFAULT ''
);
CREATE INDEX versions_project ON versions (project, number);
CREATE INDEX versions_person ON versions (person);
CREATE INDEX versions_left ON versions (made_at) WHERE number = 0;
CREATE INDEX versions_dropped ON versions (dropped_at) WHERE dropped_at > 0;

CREATE TABLE version_files (
	version INTEGER NOT NULL REFERENCES versions (id) ON DELETE CASCADE,
	path TEXT NOT NULL,
	-- Versions of one project share the bytes of files that didn't change.
	key TEXT NOT NULL REFERENCES objects (key),
	size INTEGER NOT NULL,
	sha256 TEXT NOT NULL,
	type TEXT NOT NULL,
	-- The upload that is used up when this version goes live.
	upload TEXT,
	PRIMARY KEY (version, path)
) WITHOUT ROWID;
CREATE INDEX version_files_key ON version_files (key);

-- People, by email, who may see one private project.
CREATE TABLE grants (
	project TEXT NOT NULL REFERENCES projects (id) ON DELETE CASCADE,
	email TEXT NOT NULL,
	PRIMARY KEY (project, email)
) WITHOUT ROWID;
CREATE INDEX grants_email ON grants (email);

-- One file sent by PUT, then named by publish. No key: nothing was sent yet. consumed_at: a version has it.
CREATE TABLE uploads (
	id TEXT PRIMARY KEY,
	person INTEGER NOT NULL REFERENCES people (id) ON DELETE CASCADE,
	hash TEXT NOT NULL UNIQUE,
	key TEXT REFERENCES objects (key),
	size INTEGER NOT NULL DEFAULT 0,
	sha256 TEXT NOT NULL DEFAULT '',
	made_at INTEGER NOT NULL,
	expires_at INTEGER NOT NULL,
	consumed_at INTEGER NOT NULL DEFAULT 0
) WITHOUT ROWID;
CREATE INDEX uploads_person ON uploads (person);
CREATE INDEX uploads_expires ON uploads (expires_at);
CREATE INDEX uploads_key ON uploads (key) WHERE key IS NOT NULL;

-- --- What goes with a new live version ------------------------------------------------------------------------------

CREATE TRIGGER project_made AFTER INSERT ON projects BEGIN
	UPDATE versions SET number = 1 WHERE id = NEW.current;
	UPDATE uploads SET consumed_at = NEW.updated_at, key = NULL WHERE id IN (SELECT upload FROM version_files WHERE version = NEW.current AND upload IS NOT NULL);
END;

CREATE TRIGGER project_switched AFTER UPDATE OF current ON projects WHEN NEW.current != OLD.current BEGIN
	-- Back to one that was live before is undoing a restore: the restored version was never wanted.
	DELETE FROM versions WHERE id = OLD.current AND (SELECT number FROM versions WHERE id = NEW.current) > 0;
	UPDATE versions SET number = 1 + (SELECT number FROM versions WHERE id = OLD.current) WHERE id = NEW.current AND number = 0;
	UPDATE uploads SET consumed_at = NEW.updated_at, key = NULL WHERE id IN (SELECT upload FROM version_files WHERE version = NEW.current AND upload IS NOT NULL);
	-- The last five stay, the live one among them.
	UPDATE versions SET dropped_at = NEW.updated_at WHERE project = NEW.id AND number > 0 AND kept = 0 AND dropped_at = 0 AND number <= (SELECT number FROM versions WHERE id = NEW.current) - 5;
	UPDATE versions SET dropped_at = 0 WHERE project = NEW.id AND dropped_at > 0 AND number > (SELECT number FROM versions WHERE id = NEW.current) - 5;
END;

CREATE TRIGGER project_renamed AFTER UPDATE OF slug ON projects WHEN NEW.slug != OLD.slug BEGIN
	DELETE FROM aliases WHERE person = NEW.person AND slug = NEW.slug AND project = NEW.id;
	INSERT INTO aliases (person, slug, project) VALUES (NEW.person, OLD.slug, NEW.id);
END;

-- A private page can't be the root of an address. Making it public again doesn't bring that back.
CREATE TRIGGER project_hidden AFTER UPDATE OF visibility ON projects WHEN NEW.visibility = 'private' BEGIN
	UPDATE people SET profile_project = NULL WHERE profile_project = NEW.id;
END;

CREATE TRIGGER project_gone AFTER DELETE ON projects BEGIN
	DELETE FROM versions WHERE project = OLD.id;
	DELETE FROM hits WHERE project = OLD.id;
	DELETE FROM day_totals WHERE project = OLD.id;
	DELETE FROM day_pages WHERE project = OLD.id;
	DELETE FROM day_referrers WHERE project = OLD.id;
	UPDATE objects SET check_at = unixepoch() + 900 WHERE key = OLD.preview_key;
END;

-- One that is no longer kept, and isn't among the last five, goes for good.
CREATE TRIGGER version_let_go AFTER UPDATE OF kept ON versions WHEN NEW.kept = 0 AND OLD.kept = 1 BEGIN
	DELETE FROM versions WHERE id = NEW.id AND number <= (SELECT MAX(number) FROM versions WHERE project = NEW.project) - 5;
END;

-- --- Bytes nobody uses are looked at again 15 minutes later ---------------------------------------------------------

CREATE TRIGGER version_file_gone AFTER DELETE ON version_files BEGIN
	UPDATE objects SET check_at = unixepoch() + 900 WHERE key = OLD.key AND NOT EXISTS (SELECT 1 FROM version_files WHERE key = OLD.key);
END;
CREATE TRIGGER upload_gone AFTER DELETE ON uploads WHEN OLD.key IS NOT NULL BEGIN
	UPDATE objects SET check_at = unixepoch() + 900 WHERE key = OLD.key;
END;
CREATE TRIGGER upload_replaced AFTER UPDATE OF key ON uploads WHEN OLD.key IS NOT NULL AND OLD.key IS NOT NEW.key BEGIN
	UPDATE objects SET check_at = unixepoch() + 900 WHERE key = OLD.key;
END;
CREATE TRIGGER picture_replaced AFTER UPDATE OF picture_key ON people WHEN OLD.picture_key IS NOT NULL AND OLD.picture_key IS NOT NEW.picture_key BEGIN
	UPDATE objects SET check_at = unixepoch() + 900 WHERE key = OLD.picture_key;
END;
CREATE TRIGGER preview_replaced AFTER UPDATE OF preview_key ON projects WHEN OLD.preview_key IS NOT NULL AND OLD.preview_key IS NOT NEW.preview_key BEGIN
	UPDATE objects SET check_at = unixepoch() + 900 WHERE key = OLD.preview_key;
END;

-- --- Stats ----------------------------------------------------------------------------------------------------------
-- A visit is one browser on one day. Nobody's address or browser is kept: `visitor` is an HMAC with that day's salt, and
-- the salt goes when the day is over.

CREATE TABLE salts (day TEXT PRIMARY KEY, secret TEXT NOT NULL) WITHOUT ROWID;

-- One view each, until its day is over.
CREATE TABLE hits (
	id INTEGER PRIMARY KEY,
	person INTEGER NOT NULL REFERENCES people (id) ON DELETE CASCADE,
	project TEXT NOT NULL,
	day TEXT NOT NULL,
	path TEXT NOT NULL,
	visitor TEXT NOT NULL,
	-- A host, '' for none, or null for a link from the same site.
	referrer TEXT
);
CREATE INDEX hits_day ON hits (day);
CREATE INDEX hits_person ON hits (person, day);
CREATE INDEX hits_project ON hits (project, day);

-- project '' is all of a person's pages together, where a browser that read two projects is one visit.
CREATE TABLE day_totals (
	person INTEGER NOT NULL REFERENCES people (id) ON DELETE CASCADE,
	project TEXT NOT NULL,
	day TEXT NOT NULL,
	views INTEGER NOT NULL,
	visits INTEGER NOT NULL,
	PRIMARY KEY (person, project, day)
) WITHOUT ROWID;
CREATE INDEX day_totals_project ON day_totals (project, day);
CREATE INDEX day_totals_day ON day_totals (day);

CREATE TABLE day_pages (
	project TEXT NOT NULL,
	day TEXT NOT NULL,
	path TEXT NOT NULL,
	views INTEGER NOT NULL,
	visits INTEGER NOT NULL,
	PRIMARY KEY (project, day, path)
) WITHOUT ROWID;
CREATE INDEX day_pages_day ON day_pages (day);

CREATE TABLE day_referrers (
	person INTEGER NOT NULL REFERENCES people (id) ON DELETE CASCADE,
	project TEXT NOT NULL,
	day TEXT NOT NULL,
	host TEXT NOT NULL,
	views INTEGER NOT NULL,
	visits INTEGER NOT NULL,
	PRIMARY KEY (person, project, day, host)
) WITHOUT ROWID;
CREATE INDEX day_referrers_project ON day_referrers (project, day);
CREATE INDEX day_referrers_day ON day_referrers (day);

-- Writing a day here folds its hits into the tables above and forgets them, in one go. The row itself doesn't stay.
-- A hit that comes in after its day was folded is added on when the day is folded again.
CREATE TABLE folds (day TEXT PRIMARY KEY) WITHOUT ROWID;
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

-- --- Waitlist -------------------------------------------------------------------------------------------------------

CREATE TABLE waitlist (
	id INTEGER PRIMARY KEY,
	email TEXT NOT NULL UNIQUE,
	username TEXT NOT NULL,
	provider TEXT NOT NULL,
	-- Of the link in the confirmation email, as SHA-256.
	hash TEXT NOT NULL DEFAULT '',
	made_at INTEGER NOT NULL,
	confirmed_at INTEGER NOT NULL DEFAULT 0,
	confirm_by INTEGER NOT NULL DEFAULT 0,
	invited_at INTEGER NOT NULL DEFAULT 0
);
-- A confirmed row holds its username. Others only ask for one.
CREATE UNIQUE INDEX waitlist_held ON waitlist (username) WHERE confirmed_at > 0;

CREATE TABLE waitlist_attempts (id INTEGER PRIMARY KEY, ip TEXT NOT NULL, email TEXT NOT NULL DEFAULT '', at INTEGER NOT NULL);
CREATE INDEX waitlist_attempts_at ON waitlist_attempts (at);
