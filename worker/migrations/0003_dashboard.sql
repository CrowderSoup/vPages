-- Who looks after the waitlist. Only tools/admin.mjs changes this, never a page.
ALTER TABLE people ADD COLUMN admin INTEGER NOT NULL DEFAULT 0;

-- The waitlist looks for the accounts of an email.
CREATE INDEX people_email ON people (lower(email)) WHERE email != '';

-- Letters on their way out. The body is sealed, since it can hold a link; it is readable where nothing is sent (MAIL_KEPT).
CREATE TABLE outbox (
	id INTEGER PRIMARY KEY,
	to_email TEXT NOT NULL,
	subject TEXT NOT NULL,
	body TEXT NOT NULL,
	made_at INTEGER NOT NULL,
	tries INTEGER NOT NULL DEFAULT 0,
	tried_at INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX waitlist_hash ON waitlist (hash) WHERE hash != '';
CREATE INDEX waitlist_attempts_ip ON waitlist_attempts (ip, at);
