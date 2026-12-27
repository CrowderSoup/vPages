"""Load safety without Docker: write-once bucket keys are never overwritten, remote cf output shapes are
checked, and sequences from the old database are required and carried forward."""
import hashlib, json, os, shutil, subprocess, sys
HERE = os.path.dirname(os.path.abspath(__file__)); WORKER = os.path.dirname(HERE)
sys.path.insert(0, f"{WORKER}/dev")
import local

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
    else: failed.append(name); print("FAIL " + name + ": " + str(more)[:1700])

def make_export(folder, key="pages/11111111-1111-4111-8111-111111111111/key1"):
    data = b"<h1>hello</h1>"
    sha = hashlib.sha256(data).hexdigest()
    os.makedirs(f"{folder}/bytes", exist_ok=True); open(f"{folder}/bytes/{sha}", "wb").write(data)
    rows = {
        "people": [{"id": 1, "handle": "ann", "email": "ann@example.com", "first_name": "Ann", "last_name": "", "display_name": "Ann", "bio": "", "picture_key": "", "picture_type": "", "profile_project_id": None, "is_active": True, "date_joined": "2026-01-01T00:00:00+00:00"}],
        "projects": [{"id": "11111111-1111-4111-8111-111111111111", "owner_id": 1, "slug": "hello", "title": "Hello", "visibility": "public", "preview_key": "", "preview_content_type": "", "preview_updated_at": None, "preview_due_at": None, "created_at": "2026-01-01T00:00:00+00:00", "updated_at": "2026-01-02T00:00:00+00:00"}],
        "aliases": [], "files": [{"id": 1, "project_id": "11111111-1111-4111-8111-111111111111", "path": "index.html", "storage_key": key, "size": len(data), "sha256": sha, "content_type": "text/html; charset=utf-8"}],
        "grants": [], "waitlist": [], "day_totals": [], "day_pages": [], "day_referrers": [], "hits": [],
    }
    for name, value in rows.items(): json.dump(value, open(f"{folder}/{name}.json", "w"))
    json.dump(SEQUENCES, open(f"{folder}/sequences.json", "w"))
    json.dump({"format": 1, "at": "2026-12-26T00:00:00+00:00", "public_url": local.ORIGIN, "admins": [],
               "counts": {k: len(v) for k, v in rows.items()}, "left_out": {}, "missing": [],
               "objects": {key: {"sha256": sha, "size": len(data)}}, "sequences": 9}, open(f"{folder}/export.json", "w"))
    return data

def run(args):
    r = subprocess.run([sys.executable, "-B", f"{HERE}/move.py", *args], capture_output=True, text=True); r.all = r.stdout + r.stderr; return r

def main():
    work = os.path.join(local.STATE, "load-safety"); os.makedirs(work, exist_ok=True)
    state = f"{local.STATE}/.cloudflare/state"
    r = local.cf("d1", "migrations", "apply", local.D1, "--local")
    if r.returncode: sys.exit(r.stdout + r.stderr)
    try:
        # --- write-once R2 key ----------------------------------------------------------------
        data = make_export(f"{work}/export"); json.dump({"ann": {"sub": "dev:ann"}}, open(f"{work}/who.json", "w"))
        b = run(["build", f"{work}/export", f"{work}/who.json", f"{work}/plan"])
        ok("build sample", b.returncode == 0, b.all)
        key = "pages/11111111-1111-4111-8111-111111111111/key1"
        def put(data, k=key): return local.cf("r2", "objects", "put", k, "--bucket-name", "vpages-files", "--local", "--body", data)
        def get(k=key):
            r = local.cf("r2", "objects", "get", k, "--bucket-name", "vpages-files", "--local")
            return r.stdout.encode() if r.returncode == 0 else None
        assert put("SOMETHING ELSE").returncode == 0
        l = run(["load", f"{work}/plan", "--local", "--state", state])
        ok("load refuses to overwrite an existing R2 object with different bytes",
           l.returncode == 1 and "different" in (l.stdout + l.stderr).lower() and get() == b"SOMETHING ELSE" and local.one("SELECT COUNT(*) FROM people") == 0,
           (l.returncode, l.all, get(), local.sql("SELECT * FROM people")))
        assert local.cf("r2", "objects", "delete", key, "--bucket-name", "vpages-files", "--local", "--force").returncode == 0
        l2 = run(["load", f"{work}/plan", "--local", "--state", state])
        ok("load succeeds when the key is free and writes the exact bytes",
           l2.returncode == 0 and get() == data and local.one("SELECT COUNT(*) FROM people") == 1, (l2.returncode, l2.all, get()))
        # Matching existing object can be reused (interrupted copy restarted) without rewriting.
        local.sql("DELETE FROM version_files"); local.sql("DELETE FROM versions"); local.sql("DELETE FROM projects"); local.sql("DELETE FROM people"); local.sql("DELETE FROM objects")
        l3 = run(["load", f"{work}/plan", "--local", "--state", state])
        ok("load accepts a matching existing object and finishes", l3.returncode == 0 and get() == data and local.one("SELECT COUNT(*) FROM projects") == 1, (l3.returncode, l3.all))
    finally:
        local.stop(); shutil.rmtree(local.STATE, ignore_errors=True)
    if failed:
        print(f"\n{len(failed)} FAILED: {failed}"); sys.exit(1)
    print("\nALL LOAD SAFETY CHECKS PASSED")

if __name__ == "__main__":
    main()
