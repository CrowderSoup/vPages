"""One action is one statement: set_visibility changes the project and its allowlist together;
a failure while writing the new allowlist leaves the old visibility and allowlist untouched."""
import os, sys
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
    start(VPAGES_DEV="1")
    try:
        ada = Person("ada")
        ada.publish("p", {"index.html": "p"}, visibility="private")
        ada.do("set_visibility", "p", visibility="private", allowlist=["old@example.com"])
        sql("CREATE TRIGGER fail_grants BEFORE INSERT ON grants WHEN NEW.email = 'boom@example.com' BEGIN SELECT RAISE(ABORT, 'boom'); END")
        r = ada.ask("set_visibility", "p", visibility="public", allowlist=["boom@example.com", "new@example.com"])
        p = ada.project("p")
        grants = [x["email"] for x in sql("SELECT email FROM grants ORDER BY email")]
        ok("a failed allowlist write rolls the whole visibility change back",
           r.status == 503 and p["visibility"] == "private" and grants == ["old@example.com"],
           (r.status, r.body[:200], p["visibility"], grants))
        r2 = ada.ask("publish", "p", files=[{"path": "index.html", "text": "p2"}], mode="patch")
        p2 = ada.project("p")
        grants2 = [x["email"] for x in sql("SELECT email FROM grants ORDER BY email")]
        ok("a failed publish leaves the previous visibility and sharing untouched",
           r2.status == 200 and p2["visibility"] == "private" and grants2 == ["old@example.com"],
           (r2.status, r2.body[:200], p2["visibility"], grants2))
        sql("DROP TRIGGER fail_grants")
        ada.do("set_visibility", "p", visibility="public", allowlist=["boom@example.com", "new@example.com"])
        p3 = ada.project("p")
        grants3 = [x["email"] for x in sql("SELECT email FROM grants ORDER BY email")]
        ok("a successful set_visibility changes both together", p3["visibility"] == "public" and grants3 == ["boom@example.com", "new@example.com"], (p3["visibility"], grants3))
    finally:
        stop()
    if failed:
        print(f"\n{len(failed)} FAILED: {failed}"); sys.exit(1)
    print("\nALL ATOMIC CHECKS PASSED")

if __name__ == "__main__":
    main()
