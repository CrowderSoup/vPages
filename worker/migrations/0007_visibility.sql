-- One action is one statement: asking for a new visibility and allowlist inserts one row here, and
-- this trigger changes the project, profile root, and every grant in that same statement. A failure
-- anywhere rolls all of it back.
CREATE TABLE visibility_changes (
	id INTEGER PRIMARY KEY,
	project TEXT NOT NULL,
	visibility TEXT NOT NULL CHECK (visibility IN ('public', 'private')),
	emails TEXT NOT NULL CHECK (json_valid(emails)),
	changed_at INTEGER NOT NULL
);
CREATE TRIGGER apply_visibility AFTER INSERT ON visibility_changes BEGIN
	UPDATE projects SET
		visibility = NEW.visibility,
		updated_at = NEW.changed_at,
		preview_due_at = CASE WHEN NEW.visibility = 'private'
			AND (SELECT profile_project FROM people WHERE id = projects.person) = NEW.project
			THEN NEW.changed_at + 30 ELSE preview_due_at END
	WHERE id = NEW.project;
	UPDATE people SET profile_project = NULL WHERE profile_project = NEW.project AND NEW.visibility = 'private';
	DELETE FROM grants WHERE project = NEW.project AND email NOT IN (SELECT value FROM json_each(NEW.emails));
	INSERT OR IGNORE INTO grants (project, email) SELECT NEW.project, value FROM json_each(NEW.emails);
	DELETE FROM visibility_changes WHERE id = NEW.id;
END;
