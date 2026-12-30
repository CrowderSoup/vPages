"""Old database sequences: exported for every moved table, stored, applied to the new tables that
have ids, verified, and missing/lower refused by load/verify/open."""
import json, os, shutil, subprocess, sys
HERE = os.path.dirname(os.path.abspath(__file__)); WORKER = os.path.dirname(HERE)
sys.path.insert(0, f"{WORKER}/dev")
import local
from stand_in import old_export

TABLES = ["users_user", "pages_projectalias", "pages_projectfile", "pages_projectgrant", "waitlist_waitlistentry", "stats_hit", "stats_daytotal", "stats_daypage", "stats_dayreferrer"]
def sequences(people_seq=10, people_called=True, waitlist_seq=7, waitlist_called=False, hits_seq=33):
    out = []
    for t in TABLES:
        if t == "users_user": out.append({"table": t, "name": f"{t}_id_seq", "last_value": people_seq, "is_called": people_called})
        elif t == "waitlist_waitlistentry": out.append({"table": t, "name": f"{t}_id_seq", "last_value": waitlist_seq, "is_called": waitlist_called})
        elif t == "stats_hit": out.append({"table": t, "name": f"{t}_id_seq", "last_value": hits_seq, "is_called": True})
        else: out.append({"table": t, "name": f"{t}_id_seq", "last_value": 1, "is_called": False})
    return out

def make_export(folder, seqs=None, people=None):
    os.makedirs(f"{folder}/bytes", exist_ok=True)
    people = people if people is not None else [
        {"id": 1, "handle": "ann", "email": "ann@example.com", "first_name": "Ann", "last_name": "", "display_name": "Ann", "bio": "", "picture_key": "", "picture_type": "", "profile_project_id": None, "is_active": True, "date_joined": "2026-01-01T00:00:00+00:00"},
        {"id": 2, "handle": "bob", "email": "bob@example.com", "first_name": "Bob", "last_name": "", "display_name": "Bob", "bio": "", "picture_key": "", "picture_type": "", "profile_project_id": None, "is_active": True, "date_joined": "2026-01-02T00:00:00+00:00"},
    ]
    rows = {"people": people, "projects": [], "aliases": [], "files": [], "grants": [], "waitlist": [], "day_totals": [], "day_pages": [], "day_referrers": [], "hits": []}
    for name, value in rows.items(): json.dump(value, open(f"{folder}/{name}.json", "w"))
    json.dump(sequences() if seqs is None else seqs, open(f"{folder}/sequences.json", "w"))
    json.dump({"format": 1, "at": "2026-12-26T00:00:00+00:00", "public_url": local.ORIGIN, "admins": [],
               "counts": {k: len(v) for k, v in rows.items()}, "left_out": {}, "missing": [], "objects": {},
               "sequences": len(seqs if seqs is not None else sequences())}, open(f"{folder}/export.json", "w"))

def run(args):
    r = subprocess.run([sys.executable, "-B", f"{HERE}/move.py", *args], capture_output=True, text=True); r.all = r.stdout + r.stderr; return r

def main():
    failed = []
    def ok(name, good, more=""):
        if good: print("PASS " + name)
        else: failed.append(name); print("FAIL " + name + ": " + str(more)[:1700])
    work = os.path.join(local.STATE, "seq-work"); os.makedirs(work, exist_ok=True)
    state = f"{local.STATE}/.cloudflare/state"
    r = local.cf("d1", "migrations", "apply", local.D1, "--local")
    if r.returncode: sys.exit(r.stdout + r.stderr)
    try:
        make_export(f"{work}/export"); json.dump({"ann": {"sub": "dev:ann"}, "bob": {"sub": "dev:bob"}}, open(f"{work}/who.json", "w"))
        b = run(["build", f"{work}/export", f"{work}/who.json", f"{work}/plan"])
        ok("build keeps every exported sequence", b.returncode == 0 and json.load(open(f"{work}/plan/plan.json")).get("sequences") == sequences(), b.all)
        l = run(["load", f"{work}/plan", "--local", "--state", state])
        ok("load sets sqlite_sequence from the old sequences (not MAX(id))", l.returncode == 0, l.all)
        got = {r["name"]: r["seq"] for r in local.sql("SELECT name, seq FROM sqlite_sequence")}
        ok("people sequence is 10 while highest person id is 2", got.get("people") == 10, got)
        ok("waitlist sequence carries is_called=false as seq 6 (next id 7)", got.get("waitlist") == 6, got)
        ok("hits sequence is 33 with no hit rows", got.get("hits") == 33, got)
        ok("source_sequences preserves every old sequence", local.one("SELECT COUNT(*) FROM source_sequences") == len(TABLES) and local.one("SELECT last_value FROM source_sequences WHERE table_name='waitlist_waitlistentry'") == 7, local.sql("SELECT * FROM source_sequences"))
        v = run(["verify", f"{work}/plan", f"{work}/export", f"{work}/who.json", "--local", "--state", state])
        ok("verify accepts matching sequences", v.returncode == 0 and "Everything is the same." in v.stdout, v.all)

        # verify/open refuse when a sequence is lower than the old database's, even if not below MAX(id)
        local.sql("UPDATE sqlite_sequence SET seq = 5 WHERE name = 'people'")
        v2 = run(["verify", f"{work}/plan", f"{work}/export", f"{work}/who.json", "--local", "--state", state])
        ok("verify refuses a people sequence lower than the old sequence", v2.returncode == 1 and "people" in open(f"{work}/plan/verify.txt").read() and "10" in open(f"{work}/plan/verify.txt").read(), v2.all)
        o = run(["open", f"{work}/plan", f"{work}/export", f"{work}/who.json", "--local", "--state", state, "--old-export", old_export(f"{work}/export")])
        ok("open refuses while a sequence is lower and writes no marker", o.returncode != 0 and local.one("SELECT COUNT(*) FROM move_guard") == 0, o.all)
        local.sql("UPDATE sqlite_sequence SET seq = 10 WHERE name = 'people'")
        local.sql("DELETE FROM sqlite_sequence WHERE name = 'waitlist'")
        v3 = run(["verify", f"{work}/plan", f"{work}/export", f"{work}/who.json", "--local", "--state", state])
        ok("verify refuses a missing new sequence", v3.returncode == 1 and "waitlist" in open(f"{work}/plan/verify.txt").read(), v3.all)
        local.sql("INSERT INTO sqlite_sequence (name, seq) VALUES ('waitlist', 6)")
        v4 = run(["verify", f"{work}/plan", f"{work}/export", f"{work}/who.json", "--local", "--state", state])
        ok("verify accepts after the sequence is restored", v4.returncode == 0, v4.all)

        # missing sequence in the export/plan is refused before load
        make_export(f"{work}/missing", [s for s in sequences() if s["table"] != "stats_hit"])
        b2 = run(["build", f"{work}/missing", f"{work}/who.json", f"{work}/missing-plan"])
        ok("build refuses an export missing an old sequence", b2.returncode != 0 and "sequence" in b2.stderr and "stats_hit" in b2.stderr, b2.all)
        # sequence lower than a moved row is refused
        make_export(f"{work}/low", sequences(people_seq=1, people_called=True))
        b3 = run(["build", f"{work}/low", f"{work}/who.json", f"{work}/low-plan"])
        ok("build refuses a sequence lower than the rows it moves", b3.returncode != 0 and "sequence" in b3.stderr and "people" in b3.stderr, b3.all)
        # empty table still carries its sequence
        make_export(f"{work}/empty", sequences(people_seq=9, people_called=True, waitlist_seq=4, waitlist_called=True, hits_seq=1), people=[])
        json.dump({}, open(f"{work}/empty-who.json", "w"))
        b4 = run(["build", f"{work}/empty", f"{work}/empty-who.json", f"{work}/empty-plan"])
        ok("build accepts an empty table with a sequence ahead", b4.returncode == 0, b4.all)
        # load into a fresh empty database for the empty-table plan
        shutil.rmtree(f"{local.STATE}/.cloudflare", ignore_errors=True)
        r = local.cf("d1", "migrations", "apply", local.D1, "--local"); assert r.returncode == 0
        l4 = run(["load", f"{work}/empty-plan", "--local", "--state", state])
        got4 = {r["name"]: r["seq"] for r in local.sql("SELECT name, seq FROM sqlite_sequence")}
        ok("empty table gets its old sequence (people 9, waitlist 4)", l4.returncode == 0 and got4.get("people") == 9 and got4.get("waitlist") == 4, (l4.all, got4))
    finally:
        local.stop(); shutil.rmtree(local.STATE, ignore_errors=True)
    if failed:
        print(f"\n{len(failed)} FAILED: {failed}"); sys.exit(1)
    print("\nALL SEQUENCE CHECKS PASSED")

if __name__ == "__main__":
    main()
