"""move/export_now.py and the door it asks at: the nightly export right after opening, asked for by the operator and made by the
minute timer. The checks themselves are in vSuite-blood/common/backup/rehearsal.py, the same for vUpload and vPages."""
import os, sys, time, urllib.parse
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from local import *
import local
WORKER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.append(os.path.join(WORKER, "../../vSuite-blood/common/backup"))
import rehearsal

KEY = "k" * 20 + "0123456789abcdef"; VPAGES = {"VPAGES_DEV": "1", "VPAGES_ENTRY": "./dev/hold.js"}
failed = []
def ok(name, cond, more=""):
    if cond: print("PASS " + name, flush=True)
    else: failed.append(name); print("FAIL " + name + ": " + str(more)[:1800], flush=True)

def main():
    m = cf("d1", "migrations", "apply", D1, "--local")
    if m.returncode or "✅" not in m.stdout: sys.exit(m.stdout + m.stderr)
    start(**VPAGES, VPAGES_LOADER_TOKEN=KEY)
    try:
        def timer(cron):
            r = send("GET", "/cdn-cgi/local/scheduled?" + urllib.parse.urlencode({"cron": cron, "time": str(int(time.time() * 1000)), "format": "json"}))
            return r.status == 200 and r.json.get("outcome") == "ok"
        def hold(): assert send("POST", "/__test/hold?" + urllib.parse.urlencode({"pattern": "SELECT ord, row_json FROM export_snapshot_rows"})).status == 200
        with rehearsal.s3(WORKER, f"{local.STATE}/.cloudflare/state/v3", "vpages-files") as endpoint:
            rehearsal.export_now(ok, "vpages", f"{WORKER}/move/export_now.py", f"http://127.0.0.1:{PORT}", endpoint, "vpages-files", KEY, sql, timer, hold, lambda: send("POST", "/__test/hold/release"))
        # As it is between steps 6 and 8 of the move: open, and only reachable at its workers.dev address.
        ada = Person("ada"); ada.publish("secret", {"index.html": "SECRET"}, visibility="private"); ada.publish("hello", {"index.html": "HELLO"})
        seen = [(p, send("GET", p, host="vpages.example.workers.dev")) for p in ("/", "/hello/", "/secret/", "/ada/hello/", "/login/", "/projects/", "/mcp")]
        ok("at another address than its own the app shows nothing", all(r.status == 404 and "HELLO" not in r.body and "SECRET" not in r.body for _, r in seen), seen)
        for key in ("", "short"):
            stop(); start(**VPAGES, VPAGES_LOADER_TOKEN=key); r = send("POST", "/_load/export_now", '{"action":"ask"}', {"x-loader-token": key})
            ok(f"with {'a key that is too short' if key else 'no key'} set in the Worker there is no door", r.status == send("POST", "/_load/nothing").status >= 400, r)
    finally: stop()
    if failed: print(f"\n{len(failed)} FAILED: {failed}"); sys.exit(1)
    print("\nALL EXPORT NOW CHECKS PASSED")

if __name__ == "__main__": main()
