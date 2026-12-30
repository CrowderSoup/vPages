"""Storage errors are 503, never a 404, empty page, 500 or an MCP tool result that pretends it worked."""
import base64, hashlib, json, os, shutil, sys, time
from urllib.parse import urlsplit
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from local import *

passed = 0
def ok(name, good, more=""):
    global passed
    if good: passed += 1; print("PASS " + name)
    else: failed.append(name); print("FAIL " + name + ": " + str(more)[:1500])

def main():
    m = cf("d1", "migrations", "apply", D1, "--local")
    if m.returncode or "✅" not in m.stdout: sys.exit(m.stdout + m.stderr)
    open_guard()
    start(VPAGES_DEV="1", VPAGES_ENTRY="./dev/slow_puts.js")
    try:
        ada = Person("ada")
        # 1. R2 write failure in publish: 503, no project row.
        r = ada.ask("publish", "failed-put", files=[{"path": "index.html", "text": "FAIL THIS PUT"}], visibility="public")
        ok("failed R2 write during publish answers 503, not 500", r.status == 503 and "on purpose" not in r.body and ada.project("failed-put") is None, (r.status, r.body[:200]))
        # 2. R2 write failure in direct upload: 503, upload stays waiting.
        u = ada.do("upload"); path = urlsplit(u["url"]).path
        r = send("PUT", path, b"FAIL THIS PUT")
        row = sql("SELECT key, consumed_at FROM uploads WHERE id = ?", u["id"])
        ok("failed R2 write during an upload answers 503 and keeps the upload waiting", r.status == 503 and row and row[0]["key"] is None and row[0]["consumed_at"] == 0, (r.status, r.body[:200], row))
        # 3. Existing page whose R2 object is missing is 503, not 404/500.
        ada.publish("good", {"index.html": "good"})
        ada.publish("mcp-missing", {"index.html": "mcp"})
        key = one("SELECT f.key FROM version_files f JOIN projects p ON p.current = f.version WHERE p.slug='good' AND f.path='index.html'")
        assert cf("r2", "objects", "delete", key, "--bucket-name", "vpages-files", "--local", "--force").returncode == 0
        r = at("ada", "/good/")
        ok("a live page whose object is missing answers 503, not 404 or 500", r.status == 503, (r.status, r.body[:200]))
        # 4. MCP read of a missing object is an HTTP 503, not a 200 tool result saying something went wrong.
        pid = one("SELECT id FROM people WHERE handle = 'ada'")
        now = int(time.time()); raw = "test-access-token"
        h = base64.urlsafe_b64encode(hashlib.sha256(raw.encode()).digest()).rstrip(b"=").decode()
        sql("INSERT INTO oauth_clients (id, name, redirects, method, secret, made_at, used_at) VALUES ('c1', 'check', '[\"https://example.test/cb\"]', 'none', '', ?, ?)", now, now)
        sql("INSERT INTO oauth_grants (id, client, person, code, redirect, challenge, code_until, code_used_at, resource, made_at, used_at, ended) VALUES ('g1', 'c1', ?, '', 'https://example.test/cb', '', 0, 0, ?, ?, ?, 0)", pid, ORIGIN + "/mcp", now, now)
        sql("INSERT INTO oauth_tokens (hash, kind, grant_id, made_at, expires_at) VALUES (?, 'access', 'g1', ?, ?)", h, now, now + 3600)
        def mcp(name, args):
            body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}
            return send("POST", "/mcp", json.dumps(body), {"content-type": "application/json", "accept": "application/json", "authorization": "Bearer " + raw})
        mkey = one("SELECT f.key FROM version_files f JOIN projects p ON p.current = f.version WHERE p.slug='mcp-missing' AND f.path='index.html'")
        assert cf("r2", "objects", "delete", mkey, "--bucket-name", "vpages-files", "--local", "--force").returncode == 0
        r = mcp("read_file", {"project": "mcp-missing", "path": "index.html"})
        ok("MCP storage error is HTTP 503, not a 200 tool error result", r.status == 503, (r.status, r.body[:300]))
        # 5. D1 error reading a page (dashboard) is 503, not 500/404/empty.
        sql("DROP TABLE grants")
        r = ada.get("/projects/good/?tab=overview")
        ok("D1 storage error reading the dashboard answers 503, not 500 or 404", r.status == 503, (r.status, r.body[:300]))
    finally:
        stop()
    if failed:
        print(f"\n{len(failed)} FAILED: {failed}"); sys.exit(1)
    print(f"\nALL STORAGE CHECKS PASSED ({passed} passed)")

if __name__ == "__main__":
    main()
