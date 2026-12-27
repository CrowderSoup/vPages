"""Nightly export in common/backup/FORMAT.md: consistent snapshot, bounded verified pieces,
retention, check_export.py passes, and restoring into an empty place serves the same public,
private, shared, renamed and profile pages byte for byte."""
import base64, glob, hashlib, http.client, json, os, shutil, sqlite3, subprocess, sys, tempfile, time, urllib.parse
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from local import *
import local
from local import ORIGIN, PAGES, D1, ROOT, ENV
ROOT_WORKER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COMMON = os.path.abspath(os.path.join(ROOT_WORKER, "../../vSuite-blood/common/backup/check_export.py"))
failed = []
def ok(name, good, more=""):
    if good: print("PASS " + name)
    else: failed.append(name); print("FAIL " + name + ": " + str(more)[:1700])

def cf_bytes(state, *args, timeout=60):
    return subprocess.run(["npx", "--no-install", "cf", *args], cwd=state, env={**ENV, "VPAGES_DEV": "1"}, capture_output=True, timeout=timeout)

def r2_list(state, bucket="vpages-files"):
    r = cf_bytes(state, "r2", "objects", "list", "--bucket-name", bucket, "--local", "--per-page", "1000")
    if r.returncode: raise RuntimeError(r.stderr.decode())
    return json.loads(r.stdout.decode())

def start_at(state, **more):
    env = {**ENV, "VPAGES_DEV": "1", **more}
    log = open(f"{state}/log", "a")
    p = subprocess.Popen(["npx", "--no-install", "cf", "dev", "--port", str(PORT)], cwd=state, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    import signal
    for _ in range(160):
        try:
            send("GET", "/robots.txt"); return p
        except OSError: pass
        if p.poll() is not None: break
        time.sleep(0.25)
    log.flush(); raise RuntimeError("restored worker didn't start:\n" + open(f"{state}/log", errors="replace").read()[-3000:])

def stop_proc(p):
    import signal
    if p and p.poll() is None:
        try: os.killpg(p.pid, signal.SIGTERM)
        except ProcessLookupError: pass
        try: p.wait(15)
        except subprocess.TimeoutExpired:
            try: os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError: pass

def main():
    m = cf("d1", "migrations", "apply", D1, "--local")
    if m.returncode or "✅" not in m.stdout: sys.exit(m.stdout + m.stderr)
    open_guard()
    start(VPAGES_DEV="1")
    restored = None; restored_state = None
    try:
        ada, bob = Person("ada"), Person("bob")
        ada.publish("hello", {"index.html": "<h1>Hello café</h1>", "docs/index.html": "docs", "style.css": "body{color:red}"}, title="Hello")
        large = b"\x89PNG\r\n\x1a\n" + bytes((i * 37) % 256 for i in range(1200000))
        u = ada.do("upload"); upath = urllib.parse.urlsplit(u["url"]).path
        r = send("PUT", upath, large); assert r.status == 200, r
        ada.publish("hello", [{"path": "big.bin", "upload_id": u["id"]}], mode="patch")
        ada.publish("secret", {"index.html": "SECRET", "doc.txt": "private doc"}, visibility="private")
        ada.do("share", "secret", email="bob@example.com")
        ada.publish("renamed-now", {"index.html": "Now at the new address"}, slug=None)
        ada.publish("old-name", {"index.html": "Old name page"})
        ada.do("set_project", "old-name", slug="new-name")
        ada.publish("me", {"index.html": "<h1>Ada profile page</h1>", "asset.txt": "asset", "sub/index.html": "sub"})
        ada.do("profile", display_name="Ada <3", bio="Line\nTwo", profile_project="me")
        # Lots of day rows so the export has more than one bounded piece.
        project_id = one("SELECT id FROM projects WHERE slug='hello'")
        rows = [(project_id, f"2025-{1 + (i % 12):02d}-{1 + (i % 28):02d}", f"/many/{i:05d}.html", 1, 1) for i in range(9000)]
        c = sqlite3.connect(files("D1DatabaseObject")[0], timeout=30)
        try:
            c.executemany("INSERT OR REPLACE INTO day_pages (project, day, path, views, visits) VALUES (?,?,?,?,?)", rows); c.commit()
        finally:
            c.close()
        # Capture public/private/profile pages and permissions before export.
        priv_cookie = None
        r = ada.follow(f"http://ada.{PAGES}/secret/")
        assert r.status == 200 and r.body == "SECRET", r
        priv_cookie = ada.jar[f"ada.{PAGES}", "/secret/", "vpages_view"]
        bob_view = Browser(); bob_view.jar = dict(bob.jar)
        rb = bob_view.follow(f"http://ada.{PAGES}/secret/")
        assert rb.status == 200 and rb.body == "SECRET", rb
        bob_cookie = bob_view.jar[f"ada.{PAGES}", "/secret/", "vpages_view"]
        def snap(host, path, cookie=None, headers=None):
            r = send("GET", path, headers={"user-agent": CHROME, **({"cookie": cookie} if cookie else {}), **(headers or {})}, host=host)
            return (r.status, r.headers.get("content-type"), r.headers.get("etag"), r.headers.get("cache-control"), r.headers.get("location"), r.headers.get("content-disposition"), r.raw)
        cases = [
            ("hello root", f"ada.{PAGES}", "/", None),
            ("hello file", f"ada.{PAGES}", "/hello/style.css", None),
            ("hello docs", f"ada.{PAGES}", "/hello/docs/", None),
            ("large binary", f"ada.{PAGES}", "/hello/big.bin", None),
            ("alias redirect", f"ada.{PAGES}", "/old-name/", None),
            ("renamed page", f"ada.{PAGES}", "/new-name/", None),
            ("profile root", f"ada.{PAGES}", "/", None),
            ("profile asset", f"ada.{PAGES}", "/asset.txt", None),
            ("profile json", f"ada.{PAGES}", "/_profile.json", None),
            ("private owner", f"ada.{PAGES}", "/secret/", "vpages_view=" + priv_cookie),
            ("private shared bob", f"ada.{PAGES}", "/secret/", "vpages_view=" + bob_cookie),
            ("private anon", f"ada.{PAGES}", "/secret/", None),
            ("private anonymous file", f"ada.{PAGES}", "/secret/doc.txt", None),
        ]
        expected = {name: snap(host, path, cookie) for name, host, path, cookie in cases}
        q = urllib.parse.urlencode({"cron": "0 3 * * *", "time": str(1800000000 * 1000), "format": "json"})
        rr = send("GET", "/cdn-cgi/local/scheduled?" + q)
        ok("scheduled nightly export succeeds", rr.status == 200 and rr.json.get("outcome") == "ok", (rr.status, rr.body[:300]))
        keys = r2_list(local.STATE)
        ekeys = [x["key"] for x in keys if x["key"].startswith("exports/")]
        ok("export wrote latest, manifest and bounded pieces under exports/", any(k.endswith("latest.json") for k in ekeys) and any(k.endswith("manifest.json") for k in ekeys), ekeys[:10])
        root = os.path.join(local.STATE, "export-root")
        for k in ekeys:
            p = os.path.join(root, *k.split("/")); os.makedirs(os.path.dirname(p), exist_ok=True)
            raw = cf_bytes(local.STATE, "r2", "objects", "get", k, "--bucket-name", "vpages-files", "--local").stdout
            open(p, "wb").write(raw)
        chk = subprocess.run([sys.executable, COMMON, root, "--prefix", "exports/", "--app", "vpages"], capture_output=True, text=True)
        ok("common/backup/check_export.py validates the vPages export", chk.returncode == 0 and "export ok: run=" in chk.stdout, (chk.returncode, chk.stdout, chk.stderr))
        latest = json.load(open(os.path.join(root, "exports/latest.json")))
        manifest = json.load(open(os.path.join(root, latest["manifest"])))
        ok("manifest uses row_digest/file_sha256 and latest manifest_sha256",
           latest["manifest_sha256"] == hashlib.sha256(open(os.path.join(root, latest["manifest"]), "rb").read()).hexdigest()
           and all("row_digest" in t and "sha256" not in t for t in manifest["tables"])
           and all("file_sha256" in p and "sha256" not in p for t in manifest["tables"] for p in t["pieces"]), manifest)
        dp = next(t for t in manifest["tables"] if t["table"] == "day_pages")
        ok("large table is split into bounded pieces", len(dp["pieces"]) >= 2 and all(p["bytes"] <= 1048576 for p in dp["pieces"]), [(p["bytes"], p["rows"]) for p in dp["pieces"]])
        ok("snapshot rows are removed after export", one("SELECT COUNT(*) FROM export_snapshot_rows") == 0, one("SELECT COUNT(*) FROM export_snapshot_rows"))

        # Own retention: keep 30 days plus the newest three verified runs, deleting old runs together.
        T = 1800000000
        def stamp(sec): return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(sec))
        def seed_run(run, created):
            content = b'{"id":1,"sub":null,"handle":"old","email":"","name":"","display_name":"","bio":"","picture_key":null,"picture_type":"","picture_size":0,"profile_project":null,"off":0,"made_at":1,"seen_at":0,"admin":0,"refresh_free_at":0}\n'
            pkey = f"exports/{run}/people-0.ndjson"
            for k, data in [(pkey, content), (f"exports/{run}/manifest.json", json.dumps({"version": 2, "run": run, "created_at": stamp(created), "rows": 1, "tables": [{"table": "people", "rows": 1, "row_digest": "a" * 64, "pieces": [{"key": pkey, "rows": 1, "bytes": len(content), "file_sha256": hashlib.sha256(content).hexdigest()}]}]}).encode())]:
                r = cf_bytes(local.STATE, "r2", "objects", "put", k, "--bucket-name", "vpages-files", "--local", "--body", data.decode())
                assert r.returncode == 0, r.stderr.decode()
            return {pkey, f"exports/{run}/manifest.json"}
        T2 = T + 60 * 86400
        keep_keys = seed_run("retention-old-d", T2 - 37 * 86400) | seed_run("retention-recent", T2 - 86400)
        old_keys = seed_run("retention-old-a", T2 - 40 * 86400) | seed_run("retention-old-b", T2 - 39 * 86400) | seed_run("retention-old-c", T2 - 38 * 86400)
        first_run = json.load(open(os.path.join(root, "exports/latest.json")))["run"]
        old_keys |= {k for k in ekeys if k.startswith(f"exports/{first_run}/")}
        q2 = urllib.parse.urlencode({"cron": "0 3 * * *", "time": str(T2 * 1000), "format": "json"})
        rr2 = send("GET", "/cdn-cgi/local/scheduled?" + q2)
        after = {x["key"] for x in r2_list(local.STATE)}
        new_latest = json.loads(cf_bytes(local.STATE, "r2", "objects", "get", "exports/latest.json", "--bucket-name", "vpages-files", "--local").stdout)
        ok("own retention keeps 30 days plus the newest three and deletes old runs' pieces and manifest together",
           rr2.status == 200 and old_keys.isdisjoint(after) and keep_keys.issubset(after)
           and "exports/latest.json" in after and new_latest["run"].startswith(f"export-{T2}-"), (rr2.status, rr2.body[:200], sorted(old_keys & after)[:4], sorted(keep_keys - after)[:4], new_latest))

        # Save the source R2 bytes that pages need (not exports), then stop the first server.
        source_objects = {}
        for o in keys:
            if o["key"].startswith("exports/"): continue
            source_objects[o["key"]] = cf_bytes(local.STATE, "r2", "objects", "get", o["key"], "--bucket-name", "vpages-files", "--local").stdout
        stop()
        # New empty place: fresh D1 + fresh bucket, migrations then restore.
        restored_state = tempfile.mkdtemp(prefix="vpages-restore-", dir="/tmp/opencode")
        for name in ["build", "dev", "worker.js", "previews.js", "cloudflare.config.ts", "migrations", "node_modules", "package.json"]:
            os.symlink(f"{ROOT_WORKER}/{name}", f"{restored_state}/{name}")
        cm = cf_bytes(restored_state, "d1", "migrations", "apply", D1, "--local")
        ok("migrations applied in the empty place", cm.returncode == 0, cm.stderr.decode()[-500:])
        dbpath = next(p for p in glob.glob(f"{restored_state}/.cloudflare/**/miniflare-D1DatabaseObject/*.sqlite", recursive=True) if "metadata" not in p)
        rest = subprocess.run([sys.executable, f"{ROOT_WORKER}/move/restore.py", root, "--sqlite", dbpath], capture_output=True, text=True)
        ok("restore.py loads and verifies the export into the empty database", rest.returncode == 0 and "Restored and verified" in rest.stdout, (rest.returncode, rest.stdout, rest.stderr))
        rest2 = subprocess.run([sys.executable, f"{ROOT_WORKER}/move/restore.py", root, "--sqlite", dbpath], capture_output=True, text=True)
        ok("restore refuses a non-empty database", rest2.returncode != 0 and "not empty" in rest2.stderr, (rest2.returncode, rest2.stderr[:300]))
        # Copy the saved page objects into the empty bucket.
        tmpf = os.path.join(restored_state, "obj.bin")
        for k, data in source_objects.items():
            open(tmpf, "wb").write(data)
            rp = cf_bytes(restored_state, "r2", "objects", "put", k, "--bucket-name", "vpages-files", "--local", "--file", tmpf)
            if rp.returncode: raise RuntimeError(f"copy {k}: {rp.stderr.decode()}")
        os.unlink(tmpf)
        restored = start_at(restored_state, VPAGES_ORIGIN=ORIGIN, VPAGES_PAGES_DOMAIN=PAGES)
        mismatches = []
        for name, host, path, cookie in cases:
            got = snap(host, path, cookie)
            if got != expected[name]: mismatches.append((name, expected[name][:6], got[:6], expected[name][6][:80], got[6][:80]))
        ok("restored place serves public, private, shared, renamed and profile pages byte for byte with the same permissions",
           not mismatches, mismatches[:3])
        # Private access still follows the restored grants: remove bob's grant and his old view cookie no longer passes.
        c = sqlite3.connect(dbpath, timeout=30)
        try:
            c.execute("DELETE FROM grants WHERE email = 'bob@example.com'"); c.commit()
        finally:
            c.close()
        r = send("GET", "/secret/", headers={"user-agent": CHROME, "cookie": "vpages_view=" + bob_cookie}, host=f"ada.{PAGES}")
        ok("restored permissions are enforced live", r.status == 404 and expected["private shared bob"][0] == 200, r.status)
    finally:
        stop()
        stop_proc(restored)
        if restored_state: shutil.rmtree(restored_state, ignore_errors=True)
    if failed:
        print(f"\n{len(failed)} FAILED: {failed}"); sys.exit(1)
    print("\nALL EXPORT CHECKS PASSED")

if __name__ == "__main__":
    main()
