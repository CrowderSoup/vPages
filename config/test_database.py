"""The database settings production gets (config/settings.py), read in a
fresh interpreter so the environment decides them as it does at deploy."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PG = "postgres://vpages:pw@db.example:25060/vpages"


def database(**env):
    environ = {k: v for k, v in os.environ.items() if not k.startswith(("DATABASE_", "DB_", "PGBOUNCER"))}
    environ.update(env, DJANGO_SETTINGS_MODULE="config.settings")
    code = "from django.conf import settings; import json; print(json.dumps(settings.DATABASES['default']))"
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=environ, capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


@pytest.mark.parametrize(
    ("port", "max_size"),
    [
        # Behind PgBouncer: client connections, queued onto the pool's one.
        ("25061", 4),
        # Direct: real cluster connections, out of the shared 22.
        ("", 2),
    ],
)
def test_postgres_keeps_a_small_pool_of_checked_connections(port, max_size):
    db = database(DATABASE_URL=PG, DATABASE_PORT=port)
    assert db["OPTIONS"]["pool"] == {"min_size": 1, "max_size": max_size, "timeout": 10, "max_idle": 300}
    assert db["CONN_HEALTH_CHECKS"] is True
    assert db["CONN_MAX_AGE"] == 0  # Django refuses a pool with persistent connections


def test_the_pool_can_be_resized_or_turned_off():
    assert database(DATABASE_URL=PG, DB_POOL_MAX="6")["OPTIONS"]["pool"]["max_size"] == 6
    assert "pool" not in database(DATABASE_URL=PG, DB_POOL="false").get("OPTIONS", {})


def test_pgbouncer_still_turns_off_prepared_statements_and_cursors():
    db = database(DATABASE_URL=PG, DATABASE_PORT="25061")
    assert db["OPTIONS"]["prepare_threshold"] is None
    assert db["DISABLE_SERVER_SIDE_CURSORS"] is True


def test_sqlite_has_no_pool():
    db = database(DATABASE_URL="sqlite:///:memory:", PGBOUNCER="true")
    assert "pool" not in db.get("OPTIONS", {})
    assert "prepare_threshold" not in db.get("OPTIONS", {})


def test_psycopg_pool_is_installed():
    import psycopg_pool  # noqa: F401  (Django imports it lazily, on the first query)
