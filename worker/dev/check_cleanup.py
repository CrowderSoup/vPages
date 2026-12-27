"""Clean-up safety: bounded prefixes only, no deletion before finalized/while closed, stop above
100 objects or 10%, errors/missing rechecks change nothing, and normal safe deletions still run."""
import os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from local import *

passed = 0
def ok(name, good, more=""):
    global passed
    if good: passed += 1; print("PASS " + name)
    else: failed.append(name); print("FAIL " + name + ": " + str(more)[:1700])

def main():
    m = cf("d1", "migrations", "apply", D1, "--local")
    if m.returncode or "✅" not in m.stdout: sys.exit(m.stdout + m.stderr)
    open_guard()
    start(VPAGES_DEV="1", VPAGES_ENTRY="./dev/fault_db.js")
    def tick():
        return send("GET", "/cdn-cgi/local/scheduled")
    def fault(mode):
        r = send("POST", f"/__test/fault?mode={mode}"); assert r.status == 200
    def due(key, check_at=1, gone=0):
        sql("INSERT OR REPLACE INTO objects (key, made_at, check_at, gone) VALUES (?, 1, ?, ?)", key, check_at, gone)
    def gone_rows():
        return {r["key"] for r in sql("SELECT key FROM objects WHERE gone = 1")}
    try:
        ada = Person("ada")
        # A real stale object from a deleted project, so bucket and row deletions are checked.
        ada.publish("doomed", {"index.html": "gone"})
        key = one("SELECT f.key FROM version_files f JOIN projects p ON p.current=f.version WHERE p.slug='doomed'")
        ada.do("delete", "doomed", token=ada.do("delete_token", "doomed"))
        sql("UPDATE objects SET check_at = 1 WHERE key = ?", key)

        # 1. More than 100 due objects: stop and report, delete nothing.
        for i in range(101): due(f"pages/bulk-{i}")
        sql("INSERT INTO waitlist_attempts (ip, at) VALUES ('192.0.2.1', 1)")
        r = tick()
        ok("M16 what isn't about objects is still cleared away then", one("SELECT COUNT(*) FROM waitlist_attempts WHERE at = 1") == 0)
        ok("more than 100 due objects stops the clean-up with failure and deletes nothing",
           r.status != 200 and all(sql("SELECT 1 FROM objects WHERE key = ?", k) for k in [key] + [f"pages/bulk-{i}" for i in range(101)])
           and not gone_rows() and key in bucket(), (r.status, len(sql("SELECT 1 FROM objects")), len(gone_rows()), key in bucket()))
        sql("DELETE FROM objects WHERE key LIKE 'pages/bulk-%'")

        # 2. More than 10% of objects: stop and report, delete nothing.
        sql("DELETE FROM objects")
        for i in range(10): due(f"pages/keep-{i}", check_at=0)
        for i in range(2): due(f"pages/few-{i}")
        r = tick()
        ok("more than 10% due objects stops the clean-up and deletes nothing", r.status != 200 and len(sql("SELECT 1 FROM objects")) == 12 and not gone_rows(), (r.status, len(sql("SELECT 1 FROM objects")), gone_rows()))

        # 3. A D1 error while reading candidates (after the old code would already mark) changes nothing.
        fault("error-candidates")
        r = tick()
        ok("a read error leaves every object row/object unchanged", r.status != 200 and len(sql("SELECT 1 FROM objects")) == 12 and not gone_rows(), (r.status, len(sql("SELECT 1 FROM objects")), gone_rows()))
        fault("")

        # 4. Recheck right before deleting: empty or failing recheck changes nothing.
        for mode in ["empty-recheck", "error-recheck", "empty-claimed", "error-claimed"]:
            fault(mode); r = tick(); fault("")
            ok(f"{mode} before deleting changes nothing and reports failure", r.status != 200 and len(sql("SELECT 1 FROM objects")) == 12 and not gone_rows(), (r.status, len(sql("SELECT 1 FROM objects")), gone_rows()))

        # 5. Exports are outside every listed prefix and never in clean-up's reach.
        sql("DELETE FROM objects"); due("pages/keep-a", check_at=0); due("pages/keep-b", check_at=0)
        if "exports/latest.json" not in bucket():
            assert cf("r2", "objects", "put", "exports/latest.json", "--bucket-name", "vpages-files", "--local", "--body", "{}").returncode == 0
        due("exports/latest.json")
        r = tick()
        ok("an exports/ key in objects is never selected by clean-up", r.status == 200 and sql("SELECT 1 FROM objects WHERE key='exports/latest.json'") and "exports/latest.json" in bucket(), (r.status, r.body[:200], bucket()))

        # 5b. Nothing younger than a day is deleted, even if its check_at is due.
        sql("DELETE FROM objects"); due("pages/young"); sql("UPDATE objects SET made_at = ? WHERE key = 'pages/young'", int(time.time()))
        for i in range(10): due(f"pages/young-keep-{i}", check_at=0)
        r = tick()
        ok("an orphan younger than a day is not deleted even when check_at is due", r.status == 200 and sql("SELECT 1 FROM objects WHERE key = 'pages/young'") and not gone_rows(), (r.status, sql("SELECT * FROM objects WHERE key = 'pages/young'")))

        # 6. Normal safe deletion (well below 10%) still removes the stale row and R2 bytes.
        sql("DELETE FROM objects WHERE key = 'exports/latest.json'")
        due(key)
        for i in range(10): due(f"pages/normal-{i}", check_at=0)
        r = tick()
        ok("a safe small clean-up still removes the stale row and object", r.status == 200 and not sql("SELECT 1 FROM objects WHERE key = ?", key) and key not in bucket(), (r.status, r.body[:200], key in bucket()))
    finally:
        stop()
    if failed:
        print(f"\n{len(failed)} FAILED: {failed}"); sys.exit(1)
    print(f"\nALL CLEANUP CHECKS PASSED ({passed} passed)")

if __name__ == "__main__":
    main()
