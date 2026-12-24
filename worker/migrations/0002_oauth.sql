-- Apps that act for people over MCP. Codes, tokens and secrets are only here as SHA-256.

CREATE TABLE oauth_clients (
	id TEXT PRIMARY KEY,
	-- What the app calls itself. Anyone can register, so this proves nothing.
	name TEXT NOT NULL DEFAULT '',
	-- A JSON list of the addresses it may send people back to.
	redirects TEXT NOT NULL,
	-- 'none', 'client_secret_basic' or 'client_secret_post', and the secret's hash for the last two.
	method TEXT NOT NULL,
	secret TEXT NOT NULL DEFAULT '',
	made_at INTEGER NOT NULL,
	-- When someone last connected it. 0: nobody did.
	used_at INTEGER NOT NULL DEFAULT 0
) WITHOUT ROWID;
CREATE INDEX oauth_clients_left ON oauth_clients (used_at, made_at);

-- One time that someone said yes to an app. Everything the app gets from that hangs on this row.
CREATE TABLE oauth_grants (
	id TEXT PRIMARY KEY,
	client TEXT NOT NULL REFERENCES oauth_clients (id) ON DELETE CASCADE,
	person INTEGER NOT NULL REFERENCES people (id) ON DELETE CASCADE,
	-- What the code is good for: this address, whoever knows the verifier, once, until then.
	code TEXT NOT NULL UNIQUE,
	redirect TEXT NOT NULL,
	challenge TEXT NOT NULL,
	code_until INTEGER NOT NULL,
	code_used_at INTEGER NOT NULL DEFAULT 0,
	-- The address its tokens work at.
	resource TEXT NOT NULL,
	made_at INTEGER NOT NULL,
	used_at INTEGER NOT NULL,
	-- 1 when it is over: disconnected, revoked, or a code or token was used twice.
	ended INTEGER NOT NULL DEFAULT 0
) WITHOUT ROWID;
CREATE INDEX oauth_grants_person ON oauth_grants (person, client);
CREATE INDEX oauth_grants_client ON oauth_grants (client);

CREATE TABLE oauth_tokens (
	hash TEXT PRIMARY KEY,
	kind TEXT NOT NULL CHECK (kind IN ('access', 'refresh')),
	grant_id TEXT NOT NULL REFERENCES oauth_grants (id) ON DELETE CASCADE,
	-- The code or refresh token it was given for, as its hash.
	parent TEXT NOT NULL,
	made_at INTEGER NOT NULL,
	expires_at INTEGER NOT NULL,
	-- When a refresh token was used. It stays until it would have expired, so that using it again is noticed.
	used_at INTEGER NOT NULL DEFAULT 0
) WITHOUT ROWID;
-- One code or refresh token gives one of each, however many ask at once.
CREATE UNIQUE INDEX oauth_tokens_parent ON oauth_tokens (parent, kind);
CREATE INDEX oauth_tokens_grant ON oauth_tokens (grant_id);
CREATE INDEX oauth_tokens_expires ON oauth_tokens (expires_at);

-- Using up what a token was given for is part of the statement that writes the token. The access token before it only
-- works two minutes more, for requests that are on their way.
CREATE TRIGGER oauth_given AFTER INSERT ON oauth_tokens WHEN NEW.kind = 'refresh' BEGIN
	UPDATE oauth_grants SET code_used_at = NEW.made_at WHERE id = NEW.grant_id AND code = NEW.parent;
	UPDATE oauth_tokens SET used_at = NEW.made_at WHERE hash = NEW.parent;
	UPDATE oauth_tokens SET expires_at = NEW.made_at + 120 WHERE grant_id = NEW.grant_id AND kind = 'access' AND parent != NEW.parent AND expires_at > NEW.made_at + 120;
END;

CREATE TRIGGER oauth_ended AFTER UPDATE OF ended ON oauth_grants WHEN NEW.ended = 1 BEGIN
	DELETE FROM oauth_tokens WHERE grant_id = NEW.id;
END;

-- How many apps registered from one address in one hour. `who` is an HMAC of the address.
CREATE TABLE oauth_tries (who TEXT NOT NULL, hour INTEGER NOT NULL, n INTEGER NOT NULL, PRIMARY KEY (who, hour)) WITHOUT ROWID;
