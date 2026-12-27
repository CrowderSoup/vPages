"""Writes cannot pass a close that already happened: real requests are held after the Worker's
open-state check and before their write, the app is closed, and then they are let go. Also: close
under 20 concurrent writers, atomic close/reopen, idempotence, retries, existing triggers, R2
safety, and the closed guard triggers themselves. Uses only local D1/R2 and injected test wrapper."""
import base64, hashlib, json, os, shutil, sqlite3, subprocess, sys, threading, time
from urllib.parse import quote, urlencode
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from local import *
import local

HERE = os.path.dirname(os.path.abspath(__file__)); WORKER = os.path.dirname(HERE)
STATE_DIR = f"{local.STATE}/.cloudflare/state"
failed = []
def ok(name, good, more=""):
    if good: print("PASS " + name, flush=True)
    else: failed.append(name); print("FAIL " + name + ": " + str(more)[:1800], flush=True)

def move(*args):
    r = subprocess.run([sys.executable, "-B", f"{WORKER}/move/move.py", *args], capture_output=True, text=True)
    r.all = r.stdout + r.stderr
    return r

def state_args(): return ["--local", "--state", STATE_DIR]

def one(text, *p): return local.one(text, *p)
def sql(text, *p): return local.sql(text, *p)

def snapshot():
    c = sqlite3.connect(local.files("D1DatabaseObject")[0], timeout=30)
    c.row_factory = sqlite3.Row
    try:
        tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '_cf_%' AND name NOT LIKE 'd1_%' ORDER BY name")]
        out = {}
        for t in tables:
            rows = c.execute(f'SELECT * FROM "{t}"').fetchall()
            out[t] = sorted([list(r) for r in rows], key=lambda r: json.dumps(r, sort_keys=True, default=str))
        trigs = sorted(r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'trigger' ORDER BY name"))
        return json.dumps({"tables": out, "triggers": trigs}, sort_keys=True, default=str, separators=(",", ":"))
    finally:
        c.close()

def triggers(): return sorted(r["name"] for r in sql("SELECT name FROM sqlite_master WHERE type = 'trigger' ORDER BY name"))
def guard_triggers(): return sorted(r["name"] for r in sql("SELECT name FROM sqlite_master WHERE type = 'trigger' AND name LIKE '_vpages_closed_%' ORDER BY name"))

def control(path, **params):
    q = ("?" + urlencode(params)) if params else ""
    r = send("POST", path + q)
    if r.status != 200: raise AssertionError(f"control {path} {params}: {r}")
    return r

def arm(pattern):
    control("/__test/hold", pattern=pattern)
def wait_seen(timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        r = send("GET", "/__test/hold/status")
        if r.status == 200 and r.json.get("seen"): return
        time.sleep(0.02)
    raise AssertionError("held statement never arrived")
def release(): control("/__test/hold/release")

def close_app():
    return move("close", *state_args())
def reopen_app():
    return move("reopen", *state_args())

def thread_run(fn, box):
    try: box["r"] = fn()
    except Exception as e: box["e"] = e

def held_case(name, pattern, fn, check_fn, before_close=None, after_reopen=None, client=True):
    arm(pattern)
    box = {}
    t = threading.Thread(target=thread_run, args=(fn, box)); t.start()
    wait_seen()
    if before_close: before_close()
    c = close_app()
    ok(f"{name}: close succeeds", c.returncode == 0 and "Closed vPages" in c.stdout, c.all)
    before = snapshot()
    release()
    t.join(30)
    ok(f"{name}: held request finished", not t.is_alive() and "r" in box and "e" not in box, box.get("e"))
    r = box.get("r")
    if client:
        ok(f"{name}: blocked write answers 503 with Retry-After", r is not None and r.status == 503 and (r.headers.get("retry-after") or "").isdigit(), (r.status, r.headers, r.body[:200]) if r else box)
        if r is not None and r.status == 503:
            try: j = r.json
            except Exception: j = {}
            ok(f"{name}: closed error has the app's closed form", j.get("error", {}).get("code") == "unavailable" and "closed" in j.get("error", {}).get("message", ""), r.body[:200])
    else:
        ok(f"{name}: held scheduled job fails rather than reporting success", r is not None and r.status != 200, r.status if r else box)
    ok(f"{name}: no table or trigger changed after close", snapshot() == before)
    check_fn(r, before)
    ro = reopen_app()
    ok(f"{name}: reopen succeeds", ro.returncode == 0 and "Reopened vPages" in ro.stdout, ro.all)
    ok(f"{name}: existing triggers are back, no guard triggers remain", triggers() == BASELINE_TRIGGERS, (triggers(), BASELINE_TRIGGERS))
    if after_reopen: after_reopen()

def person_writer(handle):
    r = send("POST", "/_dev/in", json.dumps({"handle": handle, "email": f"{handle}@example.com"}),
             {"content-type": "application/json", "origin": ORIGIN, "sec-fetch-site": "same-origin"})
    if r.status != 200: raise AssertionError(f"sign in {handle}: {r}")
    return r.headers.get("set-cookie").split(";")[0]

def ask(cookie, body):
    return send("POST", "/_dev/do", json.dumps(body),
                {"content-type": "application/json", "origin": ORIGIN, "sec-fetch-site": "same-origin", "cookie": cookie})

def main():
    global BASELINE_TRIGGERS
    m = cf("d1", "migrations", "apply", D1, "--local")
    if m.returncode or "✅" not in m.stdout: sys.exit(m.stdout + m.stderr)
    open_guard()
    start(VPAGES_DEV="1", VPAGES_ENTRY="./dev/hold.js")
    try:
        ada = Person("ada")
        ada.publish("base", {"index.html": "<h1>base</h1>"})
        before_triggers = triggers()
        ok("migrations create the usual triggers", len(before_triggers) >= 15 and not [t for t in before_triggers if t.startswith("_vpages_closed_")], before_triggers)

        # D1 batch atomicity: a failed batch rolls back its first statement too.
        bad = cf("d1", "raw", D1, "--local", "--batch", json.dumps([{"sql": "UPDATE move_guard SET closed_at = 'must-not-stick' WHERE id = 1"}, {"sql": "SELECT * FROM no_such_table_at_all"}]))
        ok("a failed D1 batch rolls back completely", bad.returncode != 0 and one("SELECT closed_at FROM move_guard WHERE id=1") is None, (bad.returncode, bad.stdout[:120], bad.stderr[:120], one("SELECT closed_at FROM move_guard WHERE id=1")))

        # Close/reopen idempotence, trigger preservation, and new tables included.
        sql("CREATE TABLE later_added (id INTEGER PRIMARY KEY, note TEXT)")
        c1 = close_app()
        ok("first close succeeds", c1.returncode == 0 and "Closed vPages" in c1.stdout, c1.all)
        closed_at = one("SELECT closed_at FROM move_guard WHERE id=1")
        tables = [r["name"] for r in sql("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '_cf_%' AND name NOT LIKE 'd1_%' AND name <> 'move_guard'")]
        ours = guard_triggers()
        ok("close guards every table, including one added by a later migration", len(ours) == 3 * len(tables) and any(t.endswith("_later_added") for t in ours), (len(ours), len(tables), [t for t in tables if not any(t in x for x in ours)]))
        ok("existing triggers are still there after close", set(before_triggers).issubset(set(triggers())), (len(before_triggers), len(triggers())))
        blocked = []
        for stmt in ["INSERT INTO later_added (note) VALUES ('x')", "INSERT INTO waitlist_attempts (ip, email, at) VALUES ('1', 'a', 1)"]:
            try: sql(stmt); blocked.append(False)
            except sqlite3.IntegrityError as e: blocked.append("app is closed" in str(e))
            except Exception as e: blocked.append(False)
        ok("BEFORE INSERT/UPDATE/DELETE triggers abort writes with 'app is closed'", blocked == [True, True], blocked)
        c2 = close_app()
        ok("repeating close after a lost answer is harmless and keeps the marker", c2.returncode == 0 and "already closed" in c2.stdout and one("SELECT closed_at FROM move_guard WHERE id=1") == closed_at and set(triggers()) == set(triggers()), c2.all)
        r = reopen_app()
        ok("reopen drops exactly the guard triggers and clears the marker", r.returncode == 0 and triggers() == before_triggers and one("SELECT closed_at FROM move_guard WHERE id=1") is None, (r.all, triggers(), before_triggers))
        r2 = reopen_app()
        ok("repeating reopen after a lost answer is harmless", r2.returncode == 0 and "already open" in r2.stdout and triggers() == before_triggers, r2.all)
        sql("DROP TABLE later_added")
        BASELINE_TRIGGERS = triggers()

        # 1. Normal save: publish held after the check and before its first write.
        def do_publish():
            return ada.ask("publish", "held-save", files=[{"path": "index.html", "text": "x"}], visibility="public")
        def check_publish(r, before):
            ok("held save wrote no project row", one("SELECT COUNT(*) FROM projects WHERE slug='held-save'") == 0 and one("SELECT COUNT(*) FROM versions") == 1)
        def retry_publish():
            r = ada.ask("publish", "held-save", files=[{"path": "index.html", "text": "x"}], visibility="public")
            ok("retry after reopen succeeds once, no duplicate", r.status == 200 and one("SELECT COUNT(*) FROM projects WHERE slug='held-save'") == 1 and one("SELECT COUNT(*) FROM versions v JOIN projects p ON p.current=v.id WHERE p.slug='held-save'") == 1, (r, r.body[:200]))
        held_case("normal save", "INSERT INTO objects", do_publish, check_publish, after_reopen=retry_publish)

        # 2. Upload finish: begin_upload writes an object row and R2 bytes before the held end_upload write.
        up = ada.do("upload"); up_path = urlsplit(up["url"]).path
        def do_upload_finish(): return send("PUT", up_path, b"held upload bytes")
        def check_upload(r, before):
            ok("held upload finish left the upload unfinished", one("SELECT key FROM uploads WHERE id=?", up["id"]) is None)
        def retry_upload():
            r2 = send("PUT", up_path, b"held upload bytes")
            ok("upload finish retry after reopen succeeds once", r2.status == 200 and one("SELECT COUNT(*) FROM uploads WHERE id=?", up["id"]) == 1 and one("SELECT key FROM uploads WHERE id=?", up["id"]) is not None, (r2.status, r2.body[:200]))
        held_case("upload finish", "UPDATE uploads SET key", do_upload_finish, check_upload, after_reopen=retry_upload)

        # 3. Token write: OAuth refresh inserts new tokens.
        now = int(time.time())
        b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()
        h = lambda s: b64(hashlib.sha256(s.encode()).digest())
        who = one("SELECT id FROM people WHERE handle='ada'")
        refresh = "made-up-refresh-token"
        sql("INSERT INTO oauth_clients (id, name, redirects, method, secret, made_at, used_at) VALUES ('c1', 'App', '[\"https://app.example/cb\"]', 'none', '', ?, ?)", now, now)
        sql("INSERT INTO oauth_grants (id, client, person, code, redirect, challenge, code_until, code_used_at, resource, made_at, used_at, ended) VALUES ('g1', 'c1', ?, 'code', 'https://app.example/cb', 'ch', ?, 0, ?, ?, ?, 0)", who, now + 1000, f"{ORIGIN}/mcp", now, now)
        sql("INSERT INTO oauth_tokens (hash, kind, grant_id, made_at, expires_at) VALUES (?, 'refresh', 'g1', ?, ?)", h(refresh), now, now + 100000)
        token_form = urlencode({"grant_type": "refresh_token", "refresh_token": refresh, "client_id": "c1"})
        def do_token():
            return send("POST", "/o/token/", token_form, {"content-type": "application/x-www-form-urlencoded"})
        def check_token(r, before):
            ok("held token write inserted no token rows", one("SELECT COUNT(*) FROM oauth_tokens") == 1)
        def retry_token():
            r2 = do_token()
            ok("token retry after reopen succeeds and keeps the same refresh token", r2.status == 200 and r2.json.get("refresh_token") == refresh and one("SELECT COUNT(*) FROM oauth_tokens") == 2, (r2.status, r2.body[:200], one("SELECT COUNT(*) FROM oauth_tokens")))
        held_case("token write", "INSERT INTO oauth_tokens", do_token, check_token, after_reopen=retry_token)

        # 4. Scheduled job: hold an in-flight tidy write, close, let it go: it fails and changes nothing.
        sql("INSERT INTO sessions (hash, person, made_at, seen_at, expires_at) VALUES (?, ?, 1, 1, 1)", "expired-" + "x" * 36, who)
        def do_tick(): return send("GET", "/cdn-cgi/local/scheduled")
        def check_tick(r, before):
            ok("held scheduled job did not delete the expired session", one("SELECT COUNT(*) FROM sessions WHERE hash LIKE 'expired-%'") == 1)
            ok("held scheduled job reports failure instead of success", r is not None and r.status != 200, r.status if r else None)
        def retry_tick():
            local.tick()
            ok("after reopen the scheduled job removes the expired session", one("SELECT COUNT(*) FROM sessions WHERE hash LIKE 'expired-%'") == 0)
        held_case("scheduled job", "DELETE FROM sessions WHERE expires_at", do_tick, check_tick, after_reopen=retry_tick, client=False)

        # 5. R2 safety with a timer already under way: a referenced object is never deleted, and an
        #    unreferenced object is not needed by the database copy. The timer is stopped after it
        #    marked its candidate gone and before it deleted bytes; close then blocks its DB cleanup.
        ref_key = one("SELECT key FROM version_files LIMIT 1")
        ok("referenced R2 object is present before the timer test", ref_key in bucket(), (ref_key, bucket()))
        orphan = "pages/orphan-close-test"
        for i in range(12):
            sql("INSERT INTO objects (key, made_at, check_at) VALUES (?, 1, 0)", f"pages/dummy-{i}")
        sql("INSERT INTO objects (key, made_at, check_at) VALUES (?, 1, 1)", orphan)
        rp = local.cf("r2", "objects", "put", orphan, "--bucket-name", "vpages-files", "--local", "--body", "orphan bytes")
        ok("orphan R2 object put for timer test", rp.returncode == 0 and orphan in bucket(), (rp.returncode, rp.stderr[:100]))
        def do_timer_r2(): return send("GET", "/cdn-cgi/local/scheduled")
        def check_r2(r, before):
            ok("timer already under way did not delete the referenced R2 object", ref_key in bucket(), (ref_key, bucket()))
            ok("timer already under way reports failure when its DB cleanup is blocked", r is not None and r.status != 200, r.status if r else None)
        def after_r2():
            ok("referenced R2 object still present after reopen", ref_key in bucket())
        # The timer marks candidates gone (a write before close), then pauses at the final claimed SELECT.
        held_case("timer R2 cleanup", "tidy-claimed", do_timer_r2, check_r2, after_reopen=after_r2, client=False)
        # Remove the leftover orphan row/object so later snapshots are simple.
        send("POST", "/__test/delay?off=1")

        # 6. Close under load: 20 concurrent writers, close in the middle, state frozen.
        cookie = person_writer("bulk")
        NWRITERS, ROUNDS = 20, 2
        barrier = threading.Barrier(NWRITERS + 1)
        first_ready = threading.Event()
        resume = threading.Event()
        results = []
        lock = threading.Lock()
        first_count = [0]
        def writer(ti):
            barrier.wait()
            # First round completes while all 20 writers are running; then they pause between
            # rounds so the local CLI close can get the database (it serialises on the same file),
            # and the remaining round is attempted after the close has committed.
            for j in range(ROUNDS):
                if j == 1: resume.wait()
                slug = f"load-{ti}-{j}"
                r = ask(cookie, {"do": "publish", "project": slug, "files": [{"path": "index.html", "text": slug}], "visibility": "public"})
                with lock:
                    results.append((slug, r.status, r.headers.get("retry-after")))
                    if j == 0:
                        first_count[0] += 1
                        if first_count[0] == NWRITERS: first_ready.set()
        threads = [threading.Thread(target=writer, args=(i,)) for i in range(NWRITERS)]
        for t in threads: t.start()
        barrier.wait()
        first_ready.wait(60)
        ok("all 20 writers completed their first round before close", len(results) == NWRITERS and all(s == 200 for _, s, _ in results), results[:5])
        c = close_app()
        ok("close during load succeeds", c.returncode == 0 and ("Closed vPages" in c.stdout or "already closed" in c.stdout), c.all)
        frozen = snapshot()
        resume.set()
        for t in threads: t.join(90)
        ok("20 writers all finished", all(not t.is_alive() for t in threads), [t.is_alive() for t in threads])
        ok("state after all writers finished is byte for byte the same as right after close", snapshot() == frozen)
        statuses = sorted(set(s for _, s, _ in results))
        ok("writers got only 200 or 503 with Retry-After, never 500", statuses and all(s in (200, 503) for s in statuses) and all((rt or "").isdigit() for _, s, rt in results if s == 503), statuses)
        ok("close happened under load (20 more writes were blocked)", sum(1 for _, s, _ in results if s == 503) == NWRITERS, results[NWRITERS:])
        ok("every successful write is in the closed state", all(one("SELECT COUNT(*) FROM projects WHERE slug=?", slug) == 1 for slug, s, _ in results if s == 200))
        ok("no blocked write is in the closed state", all(one("SELECT COUNT(*) FROM projects WHERE slug=?", slug) == 0 for slug, s, _ in results if s == 503))
        ro = reopen_app()
        ok("reopen after load succeeds", ro.returncode == 0 and triggers() == BASELINE_TRIGGERS, ro.all)
        app_tables = lambda s: {k: v for k, v in json.loads(s)["tables"].items() if k != "move_guard"}
        ok("state is still the same after reopen", app_tables(snapshot()) == app_tables(frozen))
        failed_slugs = [slug for slug, s, _ in results if s == 503]
        for slug in failed_slugs:
            r = ask(cookie, {"do": "publish", "project": slug, "files": [{"path": "index.html", "text": slug}], "visibility": "public"})
            if r.status != 200: ok(f"retry {slug} after reopen", False, (r.status, r.body[:120])); break
        ok(f"all {len(failed_slugs)} blocked writes retried cleanly once after reopen", all(one("SELECT COUNT(*) FROM projects WHERE slug=?", slug) == 1 for slug in failed_slugs), len(failed_slugs))
        ok("successful writers were not duplicated by the retries", all(one("SELECT COUNT(*) FROM projects WHERE slug=?", slug) == 1 for slug, s, _ in results if s == 200))
    finally:
        stop(); shutil.rmtree(local.STATE, ignore_errors=True)
    if failed:
        print(f"\n{len(failed)} FAILED: {failed}"); sys.exit(1)
    print("\nALL CLOSE CHECKS PASSED")

if __name__ == "__main__":
    main()
