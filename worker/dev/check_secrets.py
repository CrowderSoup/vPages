"""Settings and secrets: production has no made-up defaults and refuses to start without them;
production secrets are secret bindings, never text. Local/development still starts with dev settings."""
import json, os, subprocess, sys
HERE = os.path.dirname(os.path.abspath(__file__)); WORKER = os.path.dirname(HERE)
failed = []
def ok(name, good, more=""):
    if good: print("PASS " + name)
    else: failed.append(name); print("FAIL " + name + ": " + str(more)[:1600])

def load(env):
    base = {k: v for k, v in os.environ.items() if k not in ("VPAGES_DEV",) and not k.startswith("VPAGES_")}
    e = {**base, **{k: v for k, v in env.items() if v is not None}}
    code = "import cfg from './cloudflare.config.ts'; console.log(JSON.stringify(cfg))"
    return subprocess.run(["node", "--input-type=module", "-e", code], cwd=WORKER, env=e, capture_output=True, text=True)

def main():
    prod = {
        "VPAGES_ORIGIN": "https://pages.example.net", "VPAGES_PAGES_DOMAIN": "sites.example.net",
        "VPAGES_ISSUER": "https://id.example.net", "VPAGES_CLIENT_ID": "vpages-prod",
        "VPAGES_D1_ID": "11111111-1111-4111-8111-111111111111", "VPAGES_BUCKET": "vpages-prod-files",
        "VPAGES_MAIL_FROM": "vPages <pages@example.net>", "VPAGES_SIGN_IN_NAME": "Example ID",
    }
    r = load({})
    ok("production with no settings refuses to start", r.returncode != 0 and "missing" in (r.stderr + r.stdout).lower(), (r.returncode, r.stderr[-500:]))
    r = load({**prod, "VPAGES_D1_ID": None})
    ok("production missing one required setting names it and refuses", r.returncode != 0 and "VPAGES_D1_ID" in (r.stderr + r.stdout), (r.returncode, r.stderr[-400:]))
    r = load(prod)
    good = False; cfg = None
    if r.returncode == 0:
        try: cfg = json.loads(r.stdout)
        except Exception: pass
    if cfg:
        env = cfg["worker"]["env"]
        good = (env["APP_ORIGIN"]["value"] == prod["VPAGES_ORIGIN"] and env["PAGES_DOMAIN"]["value"] == prod["VPAGES_PAGES_DOMAIN"]
                and env["ISSUER"]["value"] == prod["VPAGES_ISSUER"] and env["DB"]["id"] == prod["VPAGES_D1_ID"]
                and env["FILES"]["name"] == prod["VPAGES_BUCKET"] and env["MAIL_FROM"]["value"] == prod["VPAGES_MAIL_FROM"])
    ok("production uses the real configured origin, issuer, database and bucket", good, (r.returncode, r.stderr[-300:], r.stdout[:300]))
    if cfg:
        env = cfg["worker"]["env"]
        ok("production secrets are secret bindings, never text",
           all(env[k].get("type") == "secret" for k in ["SIGNING_KEY", "OIDC_CLIENT_SECRET", "RESEND_KEY"]),
           {k: env.get(k) for k in ["SIGNING_KEY", "OIDC_CLIENT_SECRET", "RESEND_KEY"]})
    else:
        ok("production secrets are secret bindings, never text", False, "config did not load")
    r = load({"VPAGES_DEV": "1"})
    ok("development still has its local defaults", r.returncode == 0 and "localhost:8820" in r.stdout, (r.returncode, r.stderr[-300:]))
    r = load({"VPAGES_ORIGIN": "http://localhost:9000", "VPAGES_PAGES_DOMAIN": "localhost:9000", "VPAGES_ISSUER": "http://localhost:9001"})
    ok("local test without VPAGES_DEV still starts", r.returncode == 0 and "localhost:9000" in r.stdout, (r.returncode, r.stderr[-300:]))
    if failed:
        print(f"\n{len(failed)} FAILED: {failed}"); sys.exit(1)
    print("\nALL SECRET/SETTING CHECKS PASSED")

if __name__ == "__main__":
    main()
