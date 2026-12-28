"""Clean-up safety: deleted projects' and replaced versions' due objects go in bounded portions without the
guard; unknown bucket objects still stop above 100 or 10%; errors/missing rechecks change nothing; one
refusal a day does not stop other work or ring every minute; exports are never in reach."""
import os, sys, time, urllib.parse
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from local import *

passed = 0
def ok(name, good, more=""):
    global passed
    if good: passed += 1; print("PASS " + name)
    else: failed.append(name); print("FAIL " + name + ": " + str(more)[:1700])

def put_old(key, body="x"):
    r = cf("r2", "objects", "put", key, "--bucket-name", "vpages-files", "--local", "--body", body)
    assert r.returncode == 0, r.stderr
    # Make it older than a day in the local bucket, as a real one would be.
    c = sqlite3.connect(files("R2BucketObject")[0], timeout=30)
    try:
        c.execute("UPDATE _mf_objects SET uploaded = 1 WHERE key = ?", (key,)); c.commit()
    finally:
        c.close()

def main():
    m = cf("d1", "migrations", "apply", D1, "--local")
    if m.returncode or "✅" not in m.stdout: sys.exit(m.stdout + m.stderr)
    open_guard()
    start(VPAGES_DEV="1", VPAGES_ENTRY="./dev/fault_db.js")
    def tick():
        return send("GET", "/cdn-cgi/local/scheduled")
    def fault(mode):
        r = send("POST", f"/__test/fault?mode={mode}"); assert r.status == 200
    def due(key, check_at=1, gone=0, made_at=1):
        sql("INSERT OR REPLACE INTO objects (key, made_at, check_at, gone) VALUES (?, ?, ?, ?)", key, made_at, check_at, gone)
    def gone_rows():
        return {r["key"] for r in sql("SELECT key FROM objects WHERE gone = 1")}
    try:
        ada = Person("ada")

        # 1. Objects whose own row says they go: a deleted project with 500 files is swept in
        #    bounded portions (200 a minute), without the guard, until all are gone.
        #    (Publishing allows 200 files; the other 300 arrive as uploads attached to the version,
        #    as a restored/older project can have.)
        big = {f"f{i}.txt": "x" for i in range(199)}
        big["index.html"] = "big"
        ada.publish("big", big)
        pid = ada.project("big")["id"]
        ver = one("SELECT current FROM projects WHERE id = ?", pid)
        for i in range(200, 500):
            uid, ur = ada.upload(f"extra-{i}".encode())
            assert ur.status == 200, ur
            u = sql("SELECT key, size, sha256 FROM uploads WHERE id = ?", uid)[0]
            assert u["key"], u
            sql("INSERT INTO version_files (version, path, key, size, sha256, type) VALUES (?, ?, ?, ?, ?, 'text/plain')",
                ver, f"f{i}.txt", u["key"], u["size"], u["sha256"])
            sql("DELETE FROM uploads WHERE id = ?", uid)
        keys = {r["key"] for r in sql("SELECT f.key FROM version_files f JOIN projects p ON p.current = f.version WHERE p.id = ?", pid)}
        ok("project of 500 files has 500 objects", len(keys) == 500, len(keys))
        ada.do("delete", "big", token=ada.do("delete_token", "big"))
        sql("UPDATE objects SET check_at = 1, made_at = 1 WHERE key IN (" + ",".join("?" * len(keys)) + ")", *sorted(keys))
        # the first tick runs the unknown check too; all bucket objects here have rows
        r = tick()
        left1 = {r["key"] for r in sql("SELECT key FROM objects")}
        ok("first tick deletes exactly 200 of 500 due objects, no refusal", r.status == 200 and len(keys - left1) == 200 and len(left1 & keys) == 300,
           (r.status, len(keys - left1), len(left1 & keys), r.body[:200]))
        r = tick()
        left2 = {r["key"] for r in sql("SELECT key FROM objects")}
        ok("second tick deletes the next 200", r.status == 200 and len(keys - left2) == 400 and len(left2 & keys) == 100, (r.status, len(keys - left2)))
        r = tick()
        ok("third tick deletes the last 100 and leaves no bytes in the bucket", r.status == 200 and not (keys & {r["key"] for r in sql("SELECT key FROM objects")})
           and not (keys & bucket()), (r.status, len(keys & bucket()), len(keys & {r["key"] for r in sql("SELECT key FROM objects")})))

        # 2. More than 10% due objects are also fine: their own rows say they go.
        sql("DELETE FROM objects")
        for i in range(10): due(f"pages/keep-{i}", check_at=0)
        for i in range(2): due(f"pages/few-{i}")
        r = tick()
        ok("more than 10% due objects are deleted, the rest stay", r.status == 200 and len(sql("SELECT 1 FROM objects")) == 10
           and not sql("SELECT 1 FROM objects WHERE key LIKE 'pages/few-%'") and not gone_rows(), (r.status, len(sql("SELECT 1 FROM objects")), gone_rows()))

        # 3. A D1 error while reading candidates changes nothing.
        due("pages/error-0")
        fault("error-candidates")
        r = tick()
        ok("a read error leaves every object row/object unchanged", r.status != 200 and len(sql("SELECT 1 FROM objects")) == 11 and not gone_rows(),
           (r.status, len(sql("SELECT 1 FROM objects")), gone_rows()))
        fault("")
        sql("DELETE FROM objects WHERE key = 'pages/error-0'")

        # 4. Recheck right before deleting: empty or failing recheck changes nothing.
        for mode in ["empty-recheck", "error-recheck", "empty-claimed", "error-claimed"]:
            rk = {"empty-recheck": "pages/recheck-a", "error-recheck": "pages/recheck-b",
                  "empty-claimed": "pages/recheck-c", "error-claimed": "pages/recheck-d"}[mode]
            due(rk)
            put_old(rk, "recheck bytes")
            fault(mode); r = tick(); fault("")
            ok(f"{mode} before deleting changes nothing and reports failure",
               r.status != 200 and sql("SELECT 1 FROM objects WHERE key = ?", rk) and not gone_rows()
               and rk in bucket(), (r.status, len(sql("SELECT 1 FROM objects")), gone_rows(), rk in bucket()))
            sql("DELETE FROM objects WHERE key = ?", rk)
            if rk in bucket(): cf("r2", "objects", "delete", rk, "--bucket-name", "vpages-files", "--local", "--force")

        # 5. Exports are outside every listed prefix and never in clean-up's reach.
        sql("DELETE FROM objects"); due("pages/keep-a", check_at=0); due("pages/keep-b", check_at=0)
        if "exports/latest.json" not in bucket():
            put_old("exports/latest.json", "{}")
        due("exports/latest.json")
        r = tick()
        ok("an exports/ key in objects is never selected by clean-up", r.status == 200 and sql("SELECT 1 FROM objects WHERE key='exports/latest.json'")
           and "exports/latest.json" in bucket(), (r.status, r.body[:200], bucket()))

        # 5b. Nothing younger than a day is deleted, even if its check_at is due.
        sql("DELETE FROM objects"); due("pages/young", made_at=int(time.time()))
        for i in range(10): due(f"pages/young-keep-{i}", check_at=0)
        r = tick()
        ok("an orphan younger than a day is not deleted even when check_at is due", r.status == 200
           and sql("SELECT 1 FROM objects WHERE key = 'pages/young'") and not gone_rows(), (r.status, sql("SELECT * FROM objects WHERE key = 'pages/young'")))

        # 6. Normal safe deletion (well below 10%) still removes the stale row and R2 bytes.
        sql("DELETE FROM objects WHERE key = 'exports/latest.json'")
        due("pages/normal-due")
        put_old("pages/normal-due", "normal bytes")
        for i in range(10): due(f"pages/normal-{i}", check_at=0)
        r = tick()
        ok("a due object with its own row is removed from rows and bucket", r.status == 200 and not sql("SELECT 1 FROM objects WHERE key = 'pages/normal-due'")
           and "pages/normal-due" not in bucket(), (r.status, r.body[:200], "pages/normal-due" in bucket(), sql("SELECT 1 FROM objects WHERE key = 'pages/normal-due'")))

        # 6b. A bug where rows are missing for half the bucket: the unknown objects are refused and
        #     nothing is deleted (neither the unknown bytes nor the living ones).
        sql("DELETE FROM objects"); sql("DELETE FROM tidy_state")
        for i in range(20): put_old(f"pages/half-{i}", "half")
        for i in range(10): due(f"pages/half-{i}", check_at=0)
        r = tick()
        ok("rows missing for half the bucket refuse and delete nothing",
           r.status != 200 and all(f"pages/half-{i}" in bucket() for i in range(20))
           and len(sql("SELECT 1 FROM objects")) == 10 and not gone_rows()
           and one("SELECT unknown_count FROM tidy_state") == 10 and one("SELECT unknown_total FROM tidy_state") == 20,
           (r.status, len(bucket()), len(sql("SELECT 1 FROM objects")), gone_rows(),
            sql("SELECT unknown_count, unknown_total FROM tidy_state")))
        for i in range(20): cf("r2", "objects", "delete", f"pages/half-{i}", "--bucket-name", "vpages-files", "--local", "--force")
        sql("DELETE FROM objects"); sql("DELETE FROM tidy_state")

        # 7. Unknown objects found only by listing the bucket still have the guard; a refusal is
        #    reported once a day, does not stop the due objects or other jobs, and deletes nothing unknown.
        sql("DELETE FROM objects")
        for i in range(20): put_old(f"pages/unknown-{i}", "unknown")
        due("pages/known-due")
        put_old("pages/known-due", "due bytes")
        for i in range(10): due(f"pages/living-{i}", check_at=0)
        sql("INSERT INTO waitlist_attempts (ip, at) VALUES ('192.0.2.1', 1)")
        sql("DELETE FROM tidy_state")
        r = tick()
        ok("unknown objects above 10% refuse and delete nothing unknown, but due objects and other jobs still go",
           r.status != 200 and one("SELECT unknown_count FROM tidy_state") == 20 and one("SELECT unknown_alert_at FROM tidy_state") > 0
           and all(f"pages/unknown-{i}" in bucket() for i in range(20))
           and not sql("SELECT 1 FROM objects WHERE key = 'pages/known-due'") and "pages/known-due" not in bucket()
           and one("SELECT COUNT(*) FROM waitlist_attempts WHERE at = 1") == 0
           and not gone_rows(),
           (r.status, r.body[:300], len(bucket()), sql("SELECT key FROM objects WHERE key='pages/known-due'"), one("SELECT COUNT(*) FROM waitlist_attempts")))
        r = tick()
        ok("the unknown refusal is not repeated the next minute (once a day is enough)",
           r.status == 200 and all(f"pages/unknown-{i}" in bucket() for i in range(20)), (r.status, r.body[:300]))
        # Put the state back a day so the next test starts fresh; the unknown objects stay and are
        # still refused when checked again, deleting nothing.
        sql("UPDATE tidy_state SET unknown_checked_at = 0")
        r = tick()
        ok("checking unknown objects again still refuses and deletes nothing", r.status != 200 and all(f"pages/unknown-{i}" in bucket() for i in range(20)), (r.status, r.body[:200]))
        for i in range(20): cf("r2", "objects", "delete", f"pages/unknown-{i}", "--bucket-name", "vpages-files", "--local", "--force")
        sql("UPDATE tidy_state SET unknown_checked_at = 0")
    finally:
        stop()
    if failed:
        print(f"\n{len(failed)} FAILED: {failed}"); sys.exit(1)
    print(f"\nALL CLEANUP CHECKS PASSED ({passed} passed)")

if __name__ == "__main__":
    main()
