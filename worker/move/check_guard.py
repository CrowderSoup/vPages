"""Closed until opened, and closed again before going back: 503 with Retry-After, timer/export off,
load refuses after opening, open runs verify itself, close is explicit and idempotent."""
import json, os, shutil, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); WORKER = os.path.dirname(HERE)
sys.path.insert(0, f"{WORKER}/dev")
import local
from stand_in import old_export

SEQUENCES = [
  {"table": "users_user", "name": "users_user_id_seq", "last_value": 2, "is_called": False},
  {"table": "pages_projectalias", "name": "pages_projectalias_id_seq", "last_value": 2, "is_called": False},
  {"table": "pages_projectfile", "name": "pages_projectfile_id_seq", "last_value": 2, "is_called": False},
  {"table": "pages_projectgrant", "name": "pages_projectgrant_id_seq", "last_value": 2, "is_called": False},
  {"table": "waitlist_waitlistentry", "name": "waitlist_waitlistentry_id_seq", "last_value": 2, "is_called": False},
  {"table": "stats_hit", "name": "stats_hit_id_seq", "last_value": 2, "is_called": False},
  {"table": "stats_daytotal", "name": "stats_daytotal_id_seq", "last_value": 2, "is_called": False},
  {"table": "stats_daypage", "name": "stats_daypage_id_seq", "last_value": 2, "is_called": False},
  {"table": "stats_dayreferrer", "name": "stats_dayreferrer_id_seq", "last_value": 2, "is_called": False}
]

failed = []
def ok(name, good, more=""):
    if good: print("PASS " + name)
    else: failed.append(name); print("FAIL " + name + ": " + str(more)[:1600])

def make_export(folder):
    os.makedirs(f"{folder}/bytes", exist_ok=True)
    tables = ["people", "projects", "aliases", "files", "grants", "waitlist", "day_totals", "day_pages", "day_referrers", "hits"]
    counts = {}
    for name in tables:
        json.dump([], open(f"{folder}/{name}.json", "w")); counts[name] = 0
    json.dump(SEQUENCES, open(f"{folder}/sequences.json", "w"))
    json.dump({"format": 1, "at": "2026-12-26T00:00:00+00:00", "public_url": local.ORIGIN, "admins": [],
               "counts": counts, "left_out": {"uploads": 0, "salts": 0, "waitlist_attempts": 0}, "objects": {}, "missing": [], "sequences": 9},
              open(f"{folder}/export.json", "w"))

def main():
    work = os.path.join(local.STATE, "guard-work"); os.makedirs(work, exist_ok=True)
    STATE_DIR = f"{local.STATE}/.cloudflare/state"
    r = local.cf("d1", "migrations", "apply", local.D1, "--local")
    if r.returncode: sys.exit(r.stdout + r.stderr)
    try:
        local.start(VPAGES_DEV="1", VPAGES_ISSUER=f"http://localhost:{local.IDP}")
        r = local.send("GET", "/")
        ok("before open the dashboard answers 503 with Retry-After", r.status == 503 and (r.headers.get("retry-after") or "").isdigit(), (r.status, r.headers, r.body[:80]))
        r2 = local.at("ada", "/")
        ok("before open pages answer 503 too", r2.status == 503 and (r2.headers.get("retry-after") or "").isdigit(), r2.status)
        r3 = local.send("POST", "/mcp", b"{}", {"content-type": "application/json"})
        ok("before open MCP answers 503 too", r3.status == 503 and (r3.headers.get("retry-after") or "").isdigit(), r3.status)
        local.sql("INSERT INTO objects (key, made_at, check_at) VALUES ('pages/due', 1, 1)")
        local.tick()
        ok("timer does nothing before open", local.one("SELECT count(*) FROM objects WHERE key='pages/due' AND gone=0") == 1)
        local.sql("DELETE FROM objects WHERE key='pages/due'")
        local.stop()

        def move(*args):
            r = subprocess.run([sys.executable, "-B", f"{HERE}/move.py", *args], capture_output=True, text=True); r.all = r.stdout + r.stderr; return r
        c0 = move("close", "--local", "--state", STATE_DIR)
        ok("close refuses before the new app was ever opened", c0.returncode != 0 and "opened" in c0.stderr, c0.all)
        make_export(f"{work}/export"); json.dump({}, open(f"{work}/who.json", "w"))
        b = move("build", f"{work}/export", f"{work}/who.json", f"{work}/plan")
        ok("build empty export", b.returncode == 0, b.all)
        l = move("load", f"{work}/plan", "--local", "--state", STATE_DIR)
        ok("load into closed empty database", l.returncode == 0, l.all)
        v = move("verify", f"{work}/plan", f"{work}/export", f"{work}/who.json", "--local", "--state", STATE_DIR)
        ok("verify before open", v.returncode == 0 and "Everything is the same." in v.stdout, v.all)
        local.sql("INSERT INTO objects (key, made_at, check_at) VALUES ('pages/extra', 1, 0)")
        of = move("open", f"{work}/plan", f"{work}/export", f"{work}/who.json", "--local", "--state", STATE_DIR, "--old-export", old_export(f"{work}/export"))
        ok("open refuses when its own verify fails and writes no marker", of.returncode != 0 and "NOT THE SAME" in of.all and local.one("SELECT count(*) FROM move_guard") == 0, of.all)
        local.sql("DELETE FROM objects WHERE key='pages/extra'")
        o = move("open", f"{work}/plan", f"{work}/export", f"{work}/who.json", "--local", "--state", STATE_DIR, "--old-export", old_export(f"{work}/export"))
        ok("open runs verify itself and writes the marker", o.returncode == 0 and "Opened vPages" in o.stdout and local.one("SELECT count(*) FROM move_guard WHERE id=1 AND opened_at IS NOT NULL AND closed_at IS NULL") == 1, o.all)
        o2 = move("open", f"{work}/plan", f"{work}/export", f"{work}/who.json", "--local", "--state", STATE_DIR, "--old-export", old_export(f"{work}/export"))
        ok("open refuses a second time", o2.returncode != 0 and "opened" in o2.stderr, o2.all)
        l2 = move("load", f"{work}/plan", "--local", "--state", STATE_DIR)
        ok("load refuses after open", l2.returncode != 0 and "opened" in l2.stderr, l2.all)
        v2 = move("verify", f"{work}/plan", f"{work}/export", f"{work}/who.json", "--local", "--state", STATE_DIR)
        ok("verify refuses after open too", v2.returncode != 0 and "opened" in v2.stderr, v2.all)
        local.start(VPAGES_DEV="1", VPAGES_ISSUER=f"http://localhost:{local.IDP}")
        r = local.send("GET", "/")
        ok("after open the dashboard answers", r.status == 200 and "vPages" in r.body, (r.status, r.body[:100]))
        local.sql("INSERT INTO objects (key, made_at, check_at) VALUES ('pages/due-closed', 1, 1)")
        c = move("close", "--local", "--state", STATE_DIR)
        ok("close marks the opened app closed and keeps opened_at", c.returncode == 0 and "Closed vPages" in c.stdout and local.one("SELECT COUNT(*) FROM move_guard WHERE id=1 AND opened_at IS NOT NULL AND closed_at IS NOT NULL") == 1, c.all)
        r = local.send("GET", "/")
        ok("closed app answers 503 with Retry-After again", r.status == 503 and (r.headers.get("retry-after") or "").isdigit(), r.status)
        c2 = move("close", "--local", "--state", STATE_DIR)
        ok("close is idempotent", c2.returncode == 0 and "already closed" in c2.stdout, c2.all)
        local.tick()
        ok("timer does nothing while closed", local.one("SELECT count(*) FROM objects WHERE key='pages/due-closed' AND gone=0") == 1)
        ro = move("reopen", "--local", "--state", STATE_DIR)
        ok("reopen clears the closed marker and drops guard triggers", ro.returncode == 0 and local.one("SELECT COUNT(*) FROM move_guard WHERE id=1 AND closed_at IS NULL") == 1 and local.one("SELECT COUNT(*) FROM sqlite_master WHERE type='trigger' AND name LIKE '_vpages_closed_%'") == 0, ro.all)
    finally:
        local.stop()
        shutil.rmtree(local.STATE, ignore_errors=True)
    if failed:
        print(f"\n{len(failed)} FAILED: {failed}"); sys.exit(1)
    print("\nALL GUARD CHECKS PASSED")

if __name__ == "__main__":
    main()
