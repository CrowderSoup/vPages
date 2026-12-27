-- The new app answers 503 until an explicit open command writes opened_at; closing before going back
-- leaves opened_at in place and makes it 503 and jobs-inert again.
CREATE TABLE move_guard (
	id INTEGER PRIMARY KEY CHECK (id = 1),
	opened_at TEXT NOT NULL,
	closed_at TEXT
);
