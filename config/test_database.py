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


def _settings(**env):
    environ = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("DATABASE_", "DB_", "PGBOUNCER", "MCP_THREADS"))
    }
    environ.update(env, DJANGO_SETTINGS_MODULE="config.settings")
    code = (
        "from django.conf import settings; import json; "
        "print(json.dumps({'db': settings.DATABASES['default'], 'mcp_threads': settings.MCP_THREADS}))"
    )
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=environ, capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def database(**env):
    return _settings(**env)["db"]


@pytest.mark.parametrize(
    ("port", "max_size", "mcp_threads"),
    [
        # Behind PgBouncer: 6 client connections leave headroom above 4 MCP threads.
        ("25061", 6, 4),
        # Direct: 2 real cluster connections leave 1 slot above 1 MCP thread.
        ("", 2, 1),
    ],
)
def test_postgres_keeps_a_small_pool_of_checked_connections(port, max_size, mcp_threads):
    got = _settings(DATABASE_URL=PG, DATABASE_PORT=port)
    db = got["db"]
    assert db["OPTIONS"]["pool"] == {"min_size": 1, "max_size": max_size, "timeout": 10, "max_idle": 300}
    assert db["OPTIONS"]["connect_timeout"] == 5
    assert db["CONN_HEALTH_CHECKS"] is True
    assert db["CONN_MAX_AGE"] == 0  # Django refuses a pool with persistent connections
    assert got["mcp_threads"] == mcp_threads


def test_the_pool_can_be_resized_or_turned_off():
    resized = _settings(DATABASE_URL=PG, DB_POOL_MAX="4")
    assert resized["db"]["OPTIONS"]["pool"]["max_size"] == 4
    assert resized["mcp_threads"] == 3  # leaves 1 connection headroom
    assert _settings(DATABASE_URL=PG, DATABASE_PORT="25061", DB_POOL_MAX="3")["mcp_threads"] == 2
    assert database(DATABASE_URL=PG, DB_CONNECT_TIMEOUT="3")["OPTIONS"]["connect_timeout"] == 3

    unpooled_direct = _settings(DATABASE_URL=PG, DB_POOL="false")
    assert "pool" not in unpooled_direct["db"].get("OPTIONS", {})
    assert unpooled_direct["mcp_threads"] == 2
    assert _settings(DATABASE_URL=PG, DATABASE_PORT="25061", DB_POOL="false")["mcp_threads"] == 4


def test_pgbouncer_still_turns_off_prepared_statements_and_cursors():
    db = database(DATABASE_URL=PG, DATABASE_PORT="25061")
    assert db["OPTIONS"]["prepare_threshold"] is None
    assert db["DISABLE_SERVER_SIDE_CURSORS"] is True


def test_sqlite_has_no_pool():
    db = database(DATABASE_URL="sqlite:///:memory:", PGBOUNCER="true")
    assert "pool" not in db.get("OPTIONS", {})
    assert "prepare_threshold" not in db.get("OPTIONS", {})
    assert "connect_timeout" not in db.get("OPTIONS", {})


def test_psycopg_pool_is_installed():
    import psycopg_pool  # noqa: F401  (Django imports it lazily, on the first query)
