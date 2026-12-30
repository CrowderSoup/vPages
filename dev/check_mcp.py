"""Runs vPages on this computer with an empty database, connects apps to it over OAuth and MCP as Claude does, attacks both,
and says what went wrong. Needs `npm run build` first. With the `mcp` package installed it also runs that client against it.
Usage: python dev/check_mcp.py"""
import asyncio, base64, concurrent.futures, datetime, glob, hashlib, html, http.client, json, os, re, secrets, shutil, signal, sqlite3, subprocess, sys, tempfile, threading, time
from urllib.parse import parse_qs, quote, urlencode, urlsplit
from oidc import Provider

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = int(os.environ.get("VPAGES_CHECK_PORT") or 8830); IDP = PORT + 1
ORIGIN, PAGES = f"http://localhost:{PORT}", f"localhost:{PORT}"
# Not next to the folders of dev/check.py, which someone may clear away while this runs.
os.makedirs(SCRATCH := os.path.join("/tmp/opencode" if os.path.isdir("/tmp/opencode") else tempfile.gettempdir(), "vpages-mcp"), exist_ok=True)
STATE = tempfile.mkdtemp(prefix="run-", dir=SCRATCH)
D1 = "00000000-0000-4000-8000-000000000000"
CHROME = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/140 Safari/537.36"
CLAUDE = "https://claude.ai/api/mcp/auth_callback"
RESOURCE = f"{ORIGIN}/mcp"
# Miniflare persists local D1 and R2 under STATE.
passed, failed, skipped = 0, [], []


def ok(name, good, more=""):
    global passed
    if good: passed += 1
    else: failed.append(name); print(f"FAIL {name} {str(more)[:900]}")


class R:
    def __init__(self, res):
        self.status, self.headers, self.raw = res.status, res.headers, res.read()
        # Every page has to tell Cloudflare not to put its scripts in. The checks look at the rest of the header.
        if (self.headers["content-type"] or "").startswith("text/html"):
            kept = self.headers["cache-control"] or ""; del self.headers["cache-control"]
            self.headers["cache-control"] = kept.removesuffix("no-transform").removesuffix(", ") if kept.endswith("no-transform") else f"no no-transform: {kept}"
    @property
    def body(self): return self.raw.decode("utf-8", "replace")
    @property
    def to(self): return self.headers.get("location") or ""
    @property
    def json(self): return json.loads(self.raw)
    def __repr__(self): return f"{self.status} {self.to} {self.body[:400]}"


def send(method, path, body=None, headers=None, host=PAGES):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=120)
    try:
        try:
            c.request(method, path, body=body, headers={"host": host, **(headers or {})})
        except BrokenPipeError:
            pass
        return R(c.getresponse())
    finally: c.close()


class Browser:
    """Cookies as a browser keeps them: by host and path."""
    def __init__(self): self.jar = {}
    def go(self, method, url, body=None, headers=None):
        u = urlsplit(url if "://" in url else ORIGIN + url)
        have = [f"{k}={v}" for (h, p, k), v in self.jar.items() if h == u.netloc and u.path.startswith(p)]
        r = send(method, (u.path or "/") + (f"?{u.query}" if u.query else ""), body, {"user-agent": CHROME, **({"cookie": "; ".join(have)} if have else {}), **(headers or {})}, u.netloc)
        for c in r.headers.get_all("set-cookie") or []:
            k, v = c.split(";")[0].split("=", 1); path = re.search(r"Path=([^;]+)", c)[1]
            if "Max-Age=0" in c: self.jar.pop((u.netloc, path, k), None)
            else: self.jar[u.netloc, path, k] = v
        return r
    def get(self, url): return self.go("GET", url)
    def form(self, url, data, **headers): return self.go("POST", url, urlencode(data), {"content-type": "application/x-www-form-urlencoded", "origin": ORIGIN, "sec-fetch-site": "same-origin", **{k.replace("_", "-"): v for k, v in headers.items()}})


class Person(Browser):
    def __init__(self, handle):
        super().__init__(); self.handle = handle
        r = self.go("POST", "/_dev/in", json.dumps({"handle": handle, "email": f"{handle}@example.com"}), {"content-type": "application/json", "origin": ORIGIN, "sec-fetch-site": "same-origin"})
        if r.status != 200: sys.exit(f"dev sign-in: {r}\n" + log())


b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()
sha = lambda s: b64(hashlib.sha256(s.encode()).digest())
where = lambda url: {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
ips = iter(range(1, 60000))


def register(ip=None, **more):
    body = {"client_name": "Claude", "redirect_uris": [CLAUDE], "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"], "token_endpoint_auth_method": "none", **more}
    n = next(ips)
    return send("POST", "/o/register/", json.dumps({k: v for k, v in body.items() if v is not None}), {"content-type": "application/json", "cf-connecting-ip": ip or f"10.1.{n // 250}.{n % 250}"})


def form(path, data, **headers): return send("POST", path, urlencode(data, doseq=True), {"content-type": "application/x-www-form-urlencoded", **headers})


class App:
    """An MCP client: one registration, and the tokens it got."""
    def __init__(self, who=None, **more):
        r = register(**more); self.made = r.json; self.id = self.made["client_id"]; self.to = self.made["redirect_uris"][0]; self.n = 0; self.token = ""
        if who: self.connect(who)
    def asks(self, **more):
        self.verifier = secrets.token_urlsafe(48)
        q = {"response_type": "code", "client_id": self.id, "redirect_uri": self.to, "scope": "vpages", "state": "st-1", "code_challenge": sha(self.verifier), "code_challenge_method": "S256", "resource": RESOURCE, **more}
        return "/o/authorize/?" + urlencode({k: v for k, v in q.items() if v is not None}, doseq=True)
    def code(self, who, **more):
        r = who.form(self.asks(**more), {"answer": "yes"}); q = where(r.to)
        if r.status != 302 or "code" not in q: raise AssertionError(f"no code: {r}")
        return q["code"]
    def swap(self, given, **more): return form("/o/token/", {k: v for k, v in {"grant_type": "authorization_code", "code": given, "redirect_uri": self.to, "client_id": self.id, "code_verifier": self.verifier, **more}.items() if v is not None})
    def renew(self, token=None, **more): return form("/o/token/", {"grant_type": "refresh_token", "refresh_token": token or self.refresh, "client_id": self.id, **more})
    def take(self, r):
        if r.status != 200: raise AssertionError(f"no token: {r}")
        self.token, self.refresh = r.json["access_token"], r.json["refresh_token"]
        return self
    def connect(self, who): return self.take(self.swap(self.code(who)))
    def post(self, body, token=None, path="/mcp", **headers):
        h = {"accept": "application/json, text/event-stream", "content-type": "application/json", "authorization": f"Bearer {token or self.token}", **{k.replace("_", "-"): v for k, v in headers.items()}}
        return send("POST", path, body if isinstance(body, (str, bytes)) else json.dumps(body), {k: v for k, v in h.items() if v is not None})
    def rpc(self, method, params=None, **headers):
        self.n += 1
        return self.post({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params or {}}, **headers)
    def ask(self, tool, **args): return self.rpc("tools/call", {"name": tool, "arguments": args}).json["result"]
    def do(self, tool, **args):
        r = self.ask(tool, **args)
        if r["isError"]: raise AssertionError(f"{tool}: {r['content'][0]['text']}")
        if json.loads(r["content"][0]["text"]) != r["structuredContent"]["result"]: raise AssertionError(f"{tool}: the text isn't the result")
        return r["structuredContent"]["result"]
    def no(self, tool, **args):
        """What it says when it refuses, without the part before it, or "" if it doesn't."""
        r = self.ask(tool, **args); start = f"Error executing tool {tool}: "
        return r["content"][0]["text"].removeprefix(start) if r["isError"] else ""
    def works(self, token=None): return self.post({"jsonrpc": "2.0", "id": 1, "method": "ping"}, token).status == 200


ENV = {k: v for k, v in os.environ.items() if not k.startswith("VPAGES_")}; ENV.pop("CLOUDFLARE_API_TOKEN", None)
ENV |= {"VPAGES_DEV": "1", "VPAGES_ORIGIN": ORIGIN, "VPAGES_PAGES_DOMAIN": PAGES, "VPAGES_ISSUER": f"http://localhost:{IDP}"}
def _write_cfg():
    cfg = {"root": ROOT, "state": STATE, "port": PORT, "d1Id": D1, "bucket": "vpages-files", "entry": "./worker.js", "env": ENV}
    cfgpath = os.path.join(STATE, f"worker-config-{PORT}.json")
    open(cfgpath, "w").write(json.dumps(cfg))
    return cfgpath
def cf(*args):
    if args[:3] == ("d1", "migrations", "apply"):
        return subprocess.run(["node", f"{ROOT}/dev/serve.mjs", _write_cfg(), "--migrate"], cwd=ROOT, capture_output=True, text=True)
    raise RuntimeError(f"unsupported cf call: {args}")
def sql(text, *p):
    c = sqlite3.connect(next(p for p in glob.glob(f"{STATE}/**/miniflare-D1DatabaseObject/*.sqlite", recursive=True) if "metadata" not in p), timeout=30, isolation_level=None); c.row_factory = sqlite3.Row
    try: return [dict(r) for r in c.execute(text, p).fetchall()]
    finally: c.close()
def one(text, *p): return list(sql(text, *p)[0].values())[0]
def log(): return open(f"{STATE}/log").read()[-3000:]
def tick():
    r = send("GET", "/cdn-cgi/local/scheduled"); ok("timer", r.status == 200, (r, log()))
def together(jobs):
    gate = threading.Barrier(len(jobs))
    def run(j): gate.wait(); return j()
    with concurrent.futures.ThreadPoolExecutor(len(jobs)) as pool: return [f.result() for f in [pool.submit(run, j) for j in jobs]]
def page(text): return [{"path": "index.html", "text": text}]


server = None
def start():
    global server
    try: os.unlink(f"{STATE}/ready")
    except FileNotFoundError: pass
    server = subprocess.Popen(["node", f"{ROOT}/dev/serve.mjs", _write_cfg()], cwd=ROOT, stdout=open(f"{STATE}/log", "a"), stderr=subprocess.STDOUT, start_new_session=True)
    for _ in range(240):
        if os.path.exists(f"{STATE}/ready"):
            try:
                send("GET", "/robots.txt"); return
            except OSError: pass
        if server.poll() is not None: break
        time.sleep(0.25)
    sys.exit("it didn't start:\n" + log())
def stop():
    if server and server.poll() is None:
        os.killpg(server.pid, signal.SIGTERM)
        try: server.wait(15)
        except subprocess.TimeoutExpired: os.killpg(server.pid, signal.SIGKILL)


def check_oauth(ada, bob):
    # --- What it says about itself -----------------------------------------------------------------------------------
    for path in ["/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"]:
        r = send("GET", path); ok(path, r.status == 200 and r.json == {"resource": RESOURCE, "authorization_servers": [f"{ORIGIN}/o"], "scopes_supported": ["vpages"], "bearer_methods_supported": ["header"]} and r.headers["access-control-allow-origin"] == "*", r)
    for path, issuer, yes in [("/.well-known/oauth-authorization-server", ORIGIN, "/authorize/"), ("/.well-known/oauth-authorization-server/o", f"{ORIGIN}/o", "/o/authorize/"), ("/o/.well-known/oauth-authorization-server", f"{ORIGIN}/o", "/o/authorize/")]:
        r = send("GET", path); m = r.json
        ok(path, m["issuer"] == issuer and m["authorization_endpoint"] == ORIGIN + yes and [m[k] for k in ["token_endpoint", "registration_endpoint", "revocation_endpoint"]] == [f"{ORIGIN}/o/{p}/" for p in ["token", "register", "revoke_token"]] and m["code_challenge_methods_supported"] == ["S256"] and m["response_types_supported"] == ["code"] and m["grant_types_supported"] == ["authorization_code", "refresh_token"] and m["token_endpoint_auth_methods_supported"] == ["none", "client_secret_basic", "client_secret_post"] and m["authorization_response_iss_parameter_supported"], m)
        # What a strict app does with it: the `iss` it gets back has to be the issuer it read.
        app = App(); url = lambda **more: m["authorization_endpoint"] + "?" + app.asks(**more).split("?", 1)[1]
        got = [where(ada.form(url(), {"answer": a}).to) for a in ["yes", "no"]]; ok(f"{path}: the same issuer with a yes and a no", "code" in got[0] and got[1]["error"] == "access_denied" and [g["iss"] for g in got] == [m["issuer"]] * 2, got)
        ok(f"{path}: and its code works", app.take(app.swap(where(ada.form(url(), {"answer": "yes"}).to)["code"])).works())
        b = Browser(); back = url(); r = b.get(b.get(back).to); c = http.client.HTTPConnection("127.0.0.1", IDP); u = urlsplit(r.to); c.request("GET", f"{u.path}?{u.query}"); r = b.get(R(c.getresponse()).to)
        ok(f"{path}: also after signing in on the way", r.to == back[len(ORIGIN):] and where(b.form(r.to, {"answer": "yes"}).to)["iss"] == m["issuer"], r)
        r = ada.form(url(), {"answer": "yes"}, origin="https://evil.example", sec_fetch_site="cross-site"); ok(f"{path}: not from another site", r.status == 403 and not r.to, r)
    r = send("GET", "/.well-known/oauth-protected-resource"); ok("the way we point to leads to a document of that issuer", [send("GET", f"/.well-known/oauth-authorization-server{urlsplit(s).path}").json["issuer"] for s in r.json["authorization_servers"]] == r.json["authorization_servers"], r)
    for path in ["/.well-known/openid-configuration", "/.well-known/oauth-protected-resource/x", "/.well-known/oauth-authorization-server/mcp", "/.well-known/openid-configuration/o", "/o/.well-known/openid-configuration", "/o/applications/", "/o/applications/register/", "/o/introspect/", "/o/token"]: ok(f"no {path}", send("GET", path).status == 404)
    for path in ["/mcp", "/o/token/", "/.well-known/oauth-protected-resource"]: ok(f"not at a person's address: {path}", send("GET", path, host=f"ada.{PAGES}").status == 404)

    # --- Registering -------------------------------------------------------------------------------------------------
    r = register(); m = r.json
    ok("register", r.status == 201 and m["client_name"] == "Claude" and m["redirect_uris"] == [CLAUDE] and m["token_endpoint_auth_method"] == "none" and "client_secret" not in m and r.headers["cache-control"] == "private, no-store", r)
    for to in [[CLAUDE], ["http://127.0.0.1:4321/callback"], ["http://localhost:9999/oauth/callback"], ["http://[::1]:4312/callback"], ["https://www.cursor.com/agents/mcp/oauth/callback", "https://www.cursor.com/bot/mcp/oauth/callback"], ["cursor://anysphere.cursor-mcp/oauth/callback"], ["vscode://mcp/callback"], ["https://chatgpt.com/connector_platform_oauth_redirect"]]:
        r = register(redirect_uris=to); ok(f"register {to[0]}", r.status == 201 and r.json["redirect_uris"] == to, r)
    before = one("SELECT COUNT(*) FROM oauth_clients")
    for bad in ["javascript:alert(1)", "javascript://claude.ai/%0aalert(1)", "data:text/html,x", "http://evil.example/callback", "http://localhost.evil.example/cb", "https://claude.ai@evil.example/", "https://user:pass@claude.ai/x", "https://claude.ai/x#frag", "https://intranet/x", "evilscheme://x/y", "https://claude.ai\\@evil.example/", "https://claude.ai/x\n", " https://claude.ai/x", "//evil.example", "", 5, None]:
        r = register(redirect_uris=[CLAUDE, bad]); ok(f"register refuses {bad!r}", r.status == 400 and r.json["error"] == "invalid_client_metadata", r)
    for name, more in {"no addresses": {"redirect_uris": []}, "addresses in a text": {"redirect_uris": CLAUDE}, "11 addresses": {"redirect_uris": [f"https://a.example/{i}" for i in range(11)]}, "client credentials": {"grant_types": ["client_credentials"]}, "refresh alone": {"grant_types": ["refresh_token"]}, "implicit": {"response_types": ["token"]}, "a method it doesn't have": {"token_endpoint_auth_method": "private_key_jwt"}, "a huge one": {"client_name": "x" * 30000}}.items():
        r = register(**more); ok(f"register refuses {name}", r.status == 400 and r.json["error"] == "invalid_client_metadata", r)
    for body in ["{", "[]", "5", "[" * 5000, b"\xff\xfe"]: ok(f"register refuses {body[:6]!r}", send("POST", "/o/register/", body, {"content-type": "application/json"}).status == 400)
    ok("nothing was kept of those", one("SELECT COUNT(*) FROM oauth_clients") == before)
    got = [register(ip="203.0.113.9").status for _ in range(58)] + [r.status for r in together([lambda: register(ip="203.0.113.9") for _ in range(8)])]
    ok("60 an hour from one address", got[:58] == [201] * 58 and sorted(got[58:]) == [201] * 2 + [429] * 6, got)
    ok("others still can", register(ip="203.0.113.10").status == 201)
    [register(ip=f"2001:db8:1:2:{i:x}::1") for i in range(60)]; ok("an IPv6 network is one address", register(ip="2001:db8:1:2:ffff::9").status == 429 and register(ip="2001:db8:1:3::1").status == 201)
    ok("no address is kept", not [r for r in sql("SELECT who FROM oauth_tries") if "." in r["who"] or ":" in r["who"]])
    sql("WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 10000) INSERT INTO oauth_clients (id, redirects, method, made_at) SELECT 'flood' || i, '[]', 'none', 1 FROM n")
    r = register(); ok("10000 waiting and no more", r.status == 429 and r.headers["retry-after"], r)
    tick(); ok("the timer forgets apps nobody connected", one("SELECT COUNT(*) FROM oauth_clients WHERE id LIKE 'flood%'") == 0 and register().status == 201)
    n = one("SELECT COUNT(*) FROM oauth_clients")
    sql("WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 10000) INSERT INTO oauth_clients (id, redirects, method, made_at) SELECT 'flood' || i, '[]', 'none', unixepoch() - 3700 FROM n")
    full = register().status; tick(); ok("a full list is half empty again after an hour, without losing newer ones", full == 429 and one("SELECT COUNT(*) FROM oauth_clients WHERE used_at = 0") == 5000 and one("SELECT COUNT(*) FROM oauth_clients WHERE id NOT LIKE 'flood%'") == n and register().status == 201)
    sql("DELETE FROM oauth_clients WHERE id LIKE 'flood%'")

    # --- Asking ------------------------------------------------------------------------------------------------------
    app = App()
    r = ada.get(app.asks()); text = html.unescape(r.body)
    ok("the question", r.status == 200 and "Connect Claude to vPages?" in text and "ada" in text and "claude.ai" in text and CLAUDE in text, r)
    policy = r.headers["content-security-policy"]
    ok("can't be framed or kept", "frame-ancestors 'none'" in policy and r.headers["x-frame-options"] == "DENY" and r.headers["cache-control"] == "private, no-store" and "default-src 'none'" in policy, policy)
    ok("doesn't hold back the way to the app", "form-action" not in policy, policy)
    evil = App(client_name='</h1><script>alert(1)</script><img src=x onerror=alert(1)>" x="', redirect_uris=["https://evil.example/\"'><b>".replace('"', "%22").replace("<", "%3C").replace(">", "%3E")])
    r = ada.get(evil.asks()); ok("a name with HTML", r.status == 200 and "<script>" not in r.body and "<img src=x" not in r.body and "&lt;script&gt;" in r.body and "evil.example" in r.body, r)
    sly = App(client_name="Claude\u202e\u200b\n" + "x" * 200); ok("a name with tricks in it", sly.made["client_name"] == "Claude " + "x" * 73 or sly.made["client_name"] == "Claude" + " " + "x" * 73, sly.made)
    for name, want, more in [
        ("unknown app", "isn't known", dict(client_id="nope")), ("another address", "didn't register", dict(redirect_uri="https://evil.example/")), ("a longer address", "didn't register", dict(redirect_uri=CLAUDE + "/x")), ("an address with a query", "didn't register", dict(redirect_uri=CLAUDE + "?x=1")),
        ("javascript", "didn't register", dict(redirect_uri="javascript:alert(1)")), ("two addresses", "redirect_uri twice", dict(redirect_uri=[CLAUDE, "https://evil.example/"])), ("no PKCE", "PKCE", dict(code_challenge=None, code_challenge_method=None)), ("plain PKCE", "PKCE", dict(code_challenge_method="plain")), ("no method", "PKCE", dict(code_challenge_method=None)), ("a short challenge", "PKCE", dict(code_challenge="abc")),
        ("a token", "something other than a code", dict(response_type="token")), ("another scope", "scope", dict(scope="vpages admin")), ("another resource", "another place", dict(resource="https://evil.example/mcp")), ("ours and another resource", "another place", dict(resource=[RESOURCE, "https://evil.example/mcp"])), ("too much", "too long", dict(state="x" * 7000)),
    ]:
        for how, r in [("asked", ada.get(app.asks(**more))), ("answered", ada.form(app.asks(**more), {"answer": "yes"}))]: ok(f"refused when {how}: {name}", r.status == 400 and not r.to and want in html.unescape(r.body), r)
    ok("what may be left out", all(ada.get(app.asks(**{k: None})).status == 200 for k in ["scope", "state", "resource", "redirect_uri"]) and ada.get(app.asks(resource=RESOURCE + "/")).status == 200)
    local = App(redirect_uris=["http://localhost:1000/cb"])
    ok("any port on this computer, but the same path", ada.get(local.asks(redirect_uri="http://localhost:54321/cb")).status == 200 and ada.get(local.asks(redirect_uri="http://localhost:1000/other")).status == 400 and ada.get(local.asks(redirect_uri="http://127.0.0.1:1000/cb")).status == 400)
    r = local.swap(local.code(ada, redirect_uri="http://localhost:54321/cb"), redirect_uri="http://localhost:1000/cb"); ok("the code is for the port that was asked for", r.status == 400, r)
    r = local.swap(local.code(ada, redirect_uri="http://localhost:54321/cb"), redirect_uri="http://localhost:54321/cb"); ok("and works with it", r.status == 200, r)
    r = App(redirect_uris=["cursor://x/cb"]); r = ada.form(r.asks(), {"answer": "yes"}); ok("a desktop app's address", r.to.startswith("cursor://x/cb?code="), r)

    # --- Answering ---------------------------------------------------------------------------------------------------
    n = one("SELECT COUNT(*) FROM oauth_grants")
    for name, headers in {"another site": {"origin": "https://evil.example", "sec_fetch_site": "cross-site"}, "a person's page": {"origin": f"http://bob.{PAGES}", "sec_fetch_site": "same-site"}, "nowhere": {"origin": "null", "sec_fetch_site": "cross-site"}, "ours, says only the origin": {"origin": ORIGIN, "sec_fetch_site": "cross-site"}}.items():
        r = ada.form(app.asks(), {"answer": "yes"}, **headers); ok(f"a yes from {name}", r.status == 403 and not r.to, r)
    r = send("POST", app.asks(), "answer=yes", {"content-type": "application/x-www-form-urlencoded", "cookie": "; ".join(f"{k}={v}" for (_, _, k), v in ada.jar.items())}); ok("a yes from who knows where", r.status == 403, r)
    r = ada.form(app.asks(), {"answer": "no"}); ok("no", r.status == 302 and r.to.startswith(CLAUDE + "?") and where(r.to) == {"error": "access_denied", "state": "st-1", "iss": f"{ORIGIN}/o"}, r)
    r = ada.form(app.asks(), {}); ok("no answer is no", where(r.to).get("error") == "access_denied", r)
    ok("none of that connected anything", one("SELECT COUNT(*) FROM oauth_grants") == n)
    r = ada.form(app.asks(state="a b&c=d#é"), {"answer": "yes"}); q = where(r.to); ok("yes", r.status == 302 and r.to.startswith(CLAUDE + "?code=") and q["state"] == "a b&c=d#é" and q["iss"] == f"{ORIGIN}/o" and r.headers["referrer-policy"] == "no-referrer", r)
    r = app.swap(q["code"]); m = r.json
    ok("a token", r.status == 200 and m["token_type"] == "Bearer" and m["expires_in"] == 3600 and m["scope"] == "vpages" and m["refresh_token"] and "no-store" in r.headers["cache-control"], r)
    app.take(r); kept = json.dumps([sql(f"SELECT * FROM {t}") for t in ["oauth_clients", "oauth_grants", "oauth_tokens"]])
    ok("only hashes are kept", all(s not in kept for s in [q["code"], app.token, app.refresh]) and sha(app.token) in kept)

    # Signed out: to sign in and back, at the stand-in for the sign-in server.
    b = Browser(); ask = App(client_name="Later", redirect_uris=["http://localhost:7/cb"]); url = ask.asks(state="s" * 1200)
    r = b.get(url); ok("signed out: first sign in", r.status == 302 and r.to == "/login/?next=" + quote(url, safe=""), r)
    r = b.get(r.to); c = http.client.HTTPConnection("127.0.0.1", IDP); u = urlsplit(r.to); c.request("GET", f"{u.path}?{u.query}"); r = b.get(R(c.getresponse()).to)
    ok("and then back to the question", r.status == 302 and r.to == url and "Connect Later to vPages?" in html.unescape(b.get(r.to).body), r)
    r = Browser().form(url, {"answer": "yes"}); ok("an answer without being signed in", r.status == 302 and r.to.startswith("/login/?next="), r)
    r = Browser().get(ask.asks(state="s" * 3000)); ok("too long to come back to", r.status == 200 and "Sign in first" in r.body, r)

    # --- Codes -------------------------------------------------------------------------------------------------------
    app = App(); other = App(client_name="Other"); code = app.code(ada)
    for name, more in {"the wrong verifier": {"code_verifier": "x" * 43}, "no verifier": {"code_verifier": None}, "a short verifier": {"code_verifier": "x"}, "the challenge as verifier": {"code_verifier": sha(app.verifier)}, "another address": {"redirect_uri": CLAUDE + "/"}, "no address": {"redirect_uri": None}, "another app": {"client_id": other.id}, "another code": {"code": "x" * 43}, "no code": {"code": ""}}.items():
        r = app.swap(code, **more); ok(f"a code with {name}", r.status == 400 and r.json["error"] == "invalid_grant", r)
    r = app.swap(code, resource="https://evil.example/mcp"); ok("a code for another place", r.status == 400 and r.json["error"] == "invalid_target", r)
    r = app.swap(code, client_id="nope"); ok("a code with an unknown app", r.status == 401 and r.json["error"] == "invalid_client", r)
    r = app.swap(code, grant_type="password"); ok("another grant", r.status == 400 and r.json["error"] == "unsupported_grant_type", r)
    r = form("/o/token/", {"grant_type": "authorization_code", "code": [code, code], "client_id": app.id}); ok("a code twice in one form", r.status == 400 and r.json["error"] == "invalid_request", r)
    r = send("POST", "/o/token/", json.dumps({"grant_type": "authorization_code"}), {"content-type": "application/json"}); ok("JSON isn't a form", r.status == 400, r)
    ok("GET /o/token/", send("GET", "/o/token/").status == 405)
    app.take(app.swap(code, resource=RESOURCE)); ok("none of that used it up", app.works())
    r = app.swap(code); ok("a used code ends what it gave", r.status == 400 and not app.works() and app.renew().status == 400, r)
    for round in range(3):
        app = App(); code = app.code(ada); got = together([lambda: app.swap(code) for _ in range(12)]); won = [r for r in got if r.status == 200]
        ok(f"one code 12 times at once {round}", len(won) == 1 and all(r.json["error"] == "invalid_grant" for r in got if r.status != 200) and not app.works(won[0].json["access_token"]) and one("SELECT COUNT(*) FROM oauth_tokens t JOIN oauth_grants g ON g.id = t.grant_id WHERE g.client = ?", app.id) == 0, got)
    app = App(); code = app.code(ada); sql("UPDATE oauth_grants SET code_until = ? WHERE client = ?", int(time.time()) - 1, app.id); ok("a code that is too old", app.swap(code).status == 400)

    # --- Refreshing --------------------------------------------------------------------------------------------------
    app = App(ada); first, old = app.token, app.refresh
    ok("a refresh token isn't an access token, nor the other way", not app.works(app.refresh) and app.renew(app.token).status == 400)
    ok("someone else's refresh token", form("/o/token/", {"grant_type": "refresh_token", "refresh_token": old, "client_id": other.id}).status == 400 and app.works())
    r = app.renew(scope="vpages admin"); ok("more than was agreed to", r.status == 400 and r.json["error"] == "invalid_scope", r)
    r = app.renew(resource="https://evil.example/mcp"); ok("refreshing for another place", r.status == 400 and r.json["error"] == "invalid_target", r)
    life = lambda token: one("SELECT expires_at FROM oauth_tokens WHERE hash = ?", sha(token)) - time.time()
    count = lambda a: one("SELECT COUNT(*) FROM oauth_tokens t JOIN oauth_grants g ON g.id = t.grant_id WHERE t.kind = 'access' AND g.client = ?", a.id)
    sql("UPDATE oauth_tokens SET expires_at = ? WHERE hash = ?", int(time.time()) + 100, sha(old)); r = app.renew(resource=RESOURCE); m = r.json
    ok("refreshed: a new access token, the same refresh token", r.status == 200 and m["access_token"] != first and m["refresh_token"] == old and m["expires_in"] == 3600 and app.works(m["access_token"]), r)
    ok("its 30 days start over", 2591990 < life(old) <= 2592000, life(old))
    ok("the token before keeps its hour", app.works(first) and life(first) > 3500, life(first))
    again = app.renew(); ok("the reply was lost: asking again works, and nothing ends", again.status == 200 and again.json["refresh_token"] == old and all(app.works(t) for t in [first, m["access_token"], again.json["access_token"]]), again)
    for round in range(3):
        app = App(ada); got = together([lambda: app.renew() for _ in range(12)]); tokens = {r.json.get("access_token") for r in got}
        ok(f"12 refreshes at once all work {round}", all(r.status == 200 and r.json["refresh_token"] == app.refresh for r in got) and len(tokens) == 12 and all(app.works(t) and life(t) > 3500 for t in [app.token, *tokens]) and count(app) == 13, got)
    r = app.renew(); ok("and once more after those", r.status == 200 and app.works(app.token))
    # The bound: 50 with their full hour, 200 at all.
    app = App(ada); tokens = [app.token] + [app.renew().json["access_token"] for _ in range(53)]
    # Start them all with a full hour; earlier renewals during the loop may have already shortened some.
    sql("UPDATE oauth_tokens SET expires_at = ? WHERE kind = 'access' AND grant_id = (SELECT grant_id FROM oauth_tokens WHERE hash = ?)", int(time.time()) + 3600, sha(app.refresh))
    for i, t in enumerate(tokens): sql("UPDATE oauth_tokens SET made_at = made_at - ? WHERE hash = ?", 100 - i, sha(t))
    new = app.renew().json["access_token"]; tokens.append(new); left = [life(t) for t in tokens]
    ok("more than 50: the oldest get two minutes, the others keep their hour", all(100 < x <= 120 for x in left[:5]) and all(x > 3500 for x in left[5:]) and app.works(tokens[0]) and app.works(new), left)
    ok("whoever held an old one just refreshes", app.renew().status == 200)
    g = one("SELECT id FROM oauth_grants WHERE client = ?", app.id); n = int(time.time())
    sql("WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < ?) INSERT INTO oauth_tokens SELECT 'full' || i, 'access', ?, ?, ? FROM n", 198 - count(app), g, n - 1, n + 3600)
    got = together([lambda: app.renew() for _ in range(8)]); ok("200 and no more, also at once", sorted(r.status for r in got) == [200] * 2 + [429] * 6 and count(app) == 200 and all(r.headers["retry-after"] == "120" and r.json["error"] == "temporarily_unavailable" for r in got if r.status == 429), got)
    ok("being told to wait ends nothing", app.works(new) and all(app.works(r.json["access_token"]) for r in got if r.status == 200))
    sql("UPDATE oauth_tokens SET expires_at = expires_at - 121 WHERE grant_id = ? AND expires_at < ?", g, n + 200); r = app.renew(); ok("two minutes later there is room again", r.status == 200 and app.works(r.json["access_token"]), r)
    tick(); ok("the timer forgets the old ones, and not the refresh token", count(app) < 60 and app.renew().status == 200, count(app))
    # Whatever comes at the same moment, over is over.
    app = App(ada); got = together([lambda: app.renew() for _ in range(6)] + [lambda: form("/o/revoke_token/", {"token": app.refresh, "client_id": app.id})] + [lambda: app.renew() for _ in range(5)])
    ok("revoked while it is refreshed: nothing works after", app.renew().status == 400 and not any(app.works(r.json["access_token"]) for r in got if "access_token" in r.json) and count(app) == 0, got)
    app = App(); code = app.code(ada); app.take(app.swap(code)); new = app.renew().json["access_token"]; app.swap(code); ok("a used code also ends what refreshing gave", not app.works(new) and app.renew().status == 400)
    app = App(ada); sql("UPDATE oauth_tokens SET expires_at = 1 WHERE hash = ?", sha(app.refresh)); ok("a refresh token that is too old", app.renew().status == 400)
    sql("UPDATE oauth_tokens SET expires_at = ? WHERE hash = ?", int(time.time()) - 1, sha(app.token)); ok("an access token that is too old", not app.works())

    # --- Apps with a secret, and revoking ----------------------------------------------------------------------------
    for method in ["client_secret_post", "client_secret_basic", None]:
        app = App(token_endpoint_auth_method=method); secret = app.made["client_secret"]; code = app.code(ada); basic = lambda s: {"authorization": "Basic " + base64.b64encode(f"{app.id}:{s}".encode()).decode()}
        ok(f"secret, {method}: needed", app.swap(code).status == 401 and app.swap(code, client_secret="nope").status == 401 and form("/o/token/", {"grant_type": "authorization_code", "code": code}, **basic("nope")).status == 401)
        r = form("/o/token/", {"grant_type": "authorization_code", "code": code, "redirect_uri": app.to, "code_verifier": app.verifier}, **basic(secret)) if method != "client_secret_post" else app.swap(code, client_secret=secret)
        ok(f"secret, {method}: works", r.status == 200, r); app.take(r)
        ok(f"secret, {method}: for refreshing and revoking too", app.renew().status == 401 and form("/o/revoke_token/", {"token": app.token, "client_id": app.id}).status == 401 and app.works() and secret not in json.dumps(sql("SELECT * FROM oauth_clients")))
    for which in ["token", "refresh"]:
        app = App(ada); it = getattr(app, which)
        ok(f"revoking another app's {which}", form("/o/revoke_token/", {"token": it, "client_id": other.id}).status == 200 and app.works())
        r = form("/o/revoke_token/", {"token": it, "client_id": app.id}); ok(f"revoking by {which}", r.status == 200 and not app.works() and app.renew().status == 400, r)
    ok("revoking what isn't there", form("/o/revoke_token/", {"token": "zz", "client_id": other.id}).status == 200 and form("/o/revoke_token/", {"token": "zz", "client_id": "nope"}).status == 401)

    # --- Settings ----------------------------------------------------------------------------------------------------
    cat = Person("cat"); one_, two = App(cat, client_name="One <b>"), App(cat, client_name="Two"); two.connect(cat); App(cat, client_name="Gone").connect
    r = cat.get("/_settings/mcp/"); ok("connected apps", r.status == 200 and "One &lt;b&gt;" in r.body and r.body.count("/revoke/") == 3 and time.strftime("%Y", time.gmtime()) in r.body, r)
    ok("only for who is signed in", Browser().get("/_settings/mcp/").to.startswith(("/login/", "/accounts/login/")) and "/revoke/" not in bob.get("/_settings/mcp/").body)
    r = cat.form(f"/_settings/mcp/oauth/{two.id}/revoke/", {}, origin="https://evil.example", sec_fetch_site="cross-site"); ok("disconnecting from another site", r.status == 403 and two.works(), r)
    bob.form(f"/_settings/mcp/oauth/{two.id}/revoke/", {}); ok("disconnecting someone else's", two.works())
    extra = two.renew().json["access_token"]; r = cat.form(f"/_settings/mcp/oauth/{two.id}/revoke/", {}); ok("disconnected at once", r.to == "/_settings/mcp/" and not any(two.works(t) for t in [two.token, extra]) and two.renew().status == 400 and one_.works() and cat.get("/_settings/mcp/").body.count("/revoke/") == 2, r)

    # --- Locked out --------------------------------------------------------------------------------------------------
    dan = Person("dan"); app = App(dan); late = App(); code = late.code(dan); sql("UPDATE people SET off = 1 WHERE handle = 'dan'")
    r = late.swap(code); ok("locked out: a code", r.status == 400, r)
    ok("locked out: tokens", not app.works() and app.renew().status == 400)
    ok("locked out: 12 refreshes at once", {r.status for r in together([app.renew for _ in range(12)])} == {400})
    r = dan.form(late.asks(), {"answer": "yes"}); ok("locked out: saying yes", "code=" not in r.to, r)
    sql("UPDATE people SET off = 0 WHERE handle = 'dan'"); ok("and let in again", app.works() and app.renew().status == 200)
    app = App(ada); sql("UPDATE oauth_grants SET resource = 'https://other.example/mcp' WHERE client = ?", app.id); ok("a token for another address", not app.works())
    n = one("SELECT COUNT(*) FROM oauth_grants"); sql("UPDATE oauth_grants SET code_until = 1"); tick(); ok("the timer forgets what is over, and nothing that works", 0 < one("SELECT COUNT(*) FROM oauth_grants") < n and one_.works() and not sql("SELECT 1 FROM oauth_grants WHERE ended = 1"))


def check_protocol(ada):
    app = App(ada)
    ref = json.load(open(f"{ROOT}/dev/mcp_tools.json"))
    here = f"http://<your-handle>.{PAGES}/"
    listed = {t["name"]: t for t in app.rpc("tools/list").json["result"]["tools"]}
    for t in ref:
        mine = listed.get(t["name"], {})
        for part in ["inputSchema", "outputSchema", "annotations"]: ok(f"{t['name']}: the same {part} as Django's", mine.get(part) == t[part], (mine.get(part), t[part]))
        ok(f"{t['name']}: the same words", mine.get("description") == t["description"].strip().replace("https://<your-handle>.vpages.site/", here), mine.get("description"))
    ok("and five more", set(listed) - {t["name"] for t in ref} == {"list_versions", "restore_version", "undo_restore", "keep_version", "stop_keeping_version"}, list(listed))

    # --- Getting in --------------------------------------------------------------------------------------------------
    ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    for name, r in {"no token": app.post(ping, authorization=None), "a wrong token": app.post(ping, "nope"), "an empty one": app.post(ping, authorization="Bearer "), "Basic": app.post(ping, authorization=f"Basic {app.token}"), "a token in the address": app.post(ping, path=f"/mcp?access_token={app.token}", authorization=None), "GET": send("GET", "/mcp"), "a session's cookie": ada.go("POST", "/mcp", json.dumps(ping), {"content-type": "application/json"})}.items():
        ok(f"401: {name}", r.status == 401 and r.json["error"] == "invalid_token" and f'resource_metadata="{ORIGIN}/.well-known/oauth-protected-resource/mcp"' in r.headers["www-authenticate"] and r.headers["www-authenticate"].startswith("Bearer "), (r, r.headers))
    ok("bearer, written small", app.post(ping, authorization=f"bearer {app.token}").status == 200)
    ok("whatever site it comes from, only the token counts", all(app.post(ping, origin=o).status == 200 for o in ["https://claude.ai", "https://evil.example", f"http://bob.{PAGES}", "null", ORIGIN]))
    ok("and never a cookie", all(ada.go("POST", "/mcp", json.dumps(ping), {"content-type": "application/json", "accept": "application/json, text/event-stream", "origin": o}).status == 401 for o in ["https://claude.ai", ORIGIN]))
    r = send("GET", "/mcp", headers={"authorization": f"Bearer {app.token}"}); ok("no stream", r.status == 405 and r.headers["allow"] == "POST", r)
    ok("other methods", [send(m, "/mcp", headers={"authorization": f"Bearer {app.token}"}).status for m in ["DELETE", "PUT", "OPTIONS"]] == [405] * 3)
    ok("/mcp/ too", app.post(ping, path="/mcp/").json == {"jsonrpc": "2.0", "id": 1, "result": {}})
    r = app.post(ping, x_vpages_bare="1"); ok("the Worker's own headers don't come from outside", r.status == 200, r)

    # --- Messages ----------------------------------------------------------------------------------------------------
    for name, body, status, code in [("not JSON", "{nope", 400, -32700), ("nothing", "", 400, -32700), ("half of it", json.dumps(ping)[:-1], 400, -32700), ("not UTF-8", b'{"jsonrpc":"2.0","id":1,"method":"\xff\xfe"}', None, None), ("very deep", '{"jsonrpc":"2.0","id":1,"method":"ping","params":' + "[" * 100000 + "]" * 100000 + "}", 400, -32700),
        ("a batch", [ping], 400, -32600), ("an empty batch", [], 400, -32600), ("a number", 5, 400, -32600), ("no jsonrpc", {"id": 1, "method": "ping"}, 400, -32600), ("jsonrpc 1", {**ping, "jsonrpc": "1.0"}, 400, -32600), ("id null", {**ping, "id": None}, 400, -32600), ("id an object", {**ping, "id": {}}, 400, -32600), ("id a fraction", {**ping, "id": 1.5}, 400, -32600), ("no method", {"jsonrpc": "2.0", "id": 1}, 400, -32600), ("method a number", {**ping, "method": 5}, 400, -32600), ("two ids", '{"jsonrpc":"2.0","id":1,"id":2,"method":"ping"}', None, None),
        ("unknown method", {**ping, "method": "nope\"\n"}, 200, -32601), ("call without a name", {**ping, "method": "tools/call"}, 200, -32602), ("arguments a list", {**ping, "method": "tools/call", "params": {"name": "list", "arguments": []}}, 200, -32602), ("params a list", {**ping, "method": "tools/call", "params": [1]}, 200, -32602)]:
        r = app.post(body)
        ok(f"message: {name}", r.status < 500 if status is None else r.status == status and r.json["error"]["code"] == code, r)
    ok("ids come back as they were", [app.post({**ping, "id": i}).json["id"] for i in ["a\"é", 0, -5, 2**53, ""]] == ["a\"é", 0, -5, 2**53, ""])
    ok("notifications and answers", [app.post(b).status for b in [{"jsonrpc": "2.0", "method": "notifications/initialized"}, {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 1}}, {"jsonrpc": "2.0", "id": 1, "result": {}}]] == [202] * 3)
    ok("content types", app.post(ping, content_type="text/plain").status == 400 and app.post(ping, content_type="application/json; charset=utf-8").status == 200)
    ok("accept", [app.post(ping, accept=a).status for a in ["application/json", "*/*", "application/*;q=0.5", None, "text/html", "text/event-stream"]] == [200, 200, 200, 200, 406, 406])
    ok("lists of nothing", [app.rpc(m).json["result"] for m in ["prompts/list", "resources/list", "resources/templates/list"]] == [{"prompts": []}, {"resources": []}, {"resourceTemplates": []}])

    # --- Versions ----------------------------------------------------------------------------------------------------
    for asked, given in [("2024-11-05",) * 2, ("2025-03-26",) * 2, ("2025-06-18",) * 2, ("2025-11-25",) * 2, ("2026-07-28", "2025-11-25"), ("1999-01-01", "2025-11-25")]:
        m = app.rpc("initialize", {"protocolVersion": asked, "capabilities": {}, "clientInfo": {"name": "x", "version": "1"}}).json["result"]
        ok(f"initialize {asked}", m["protocolVersion"] == given and m["serverInfo"]["name"] == "vpages" and "tools" in m["capabilities"], m)
    ok("instructions", m["instructions"].startswith(f"vPages publishes and serves static sites for the signed-in person. Their address is http://<their-handle>.{PAGES}/<project>/.") and "restore_version" in m["instructions"] and "vpages.site" not in m["instructions"], m["instructions"])
    P = "io.modelcontextprotocol/"
    def modern(method, params=None, version="2026-07-28", meta=None, **headers): return app.post({"jsonrpc": "2.0", "id": 1, "method": method, "params": {**(params or {}), "_meta": meta if meta is not None else {P + "protocolVersion": version, P + "clientCapabilities": {}}}}, **{"mcp_protocol_version": version, "mcp_method": method, **headers})
    m = modern("server/discover").json["result"]; ok("discover", m["supportedVersions"] == ["2026-07-28"] and m["resultType"] == "complete" and m["instructions"] and m["ttlMs"] == 0 and m["cacheScope"] == "private" and m["_meta"][P + "serverInfo"]["name"] == "vpages", m)
    m = modern("tools/list").json["result"]; ok("the newer tools/list", len(m["tools"]) == 16 and m["resultType"] == "complete", m)
    m = modern("tools/call", {"name": "list", "arguments": {}}, mcp_name="list"); ok("the newer tools/call", m.json["result"]["structuredContent"]["result"] == {"projects": [], "shared": []} and m.json["result"]["resultType"] == "complete", m)
    ok("a name in base64", modern("tools/call", {"name": "list"}, mcp_name="=?base64?bGlzdA==?=").status == 200)
    for name, r, status, code in [("ping", modern("ping"), 404, -32601), ("unknown", modern("nope"), 404, -32601), ("another method in the header", modern("tools/list", mcp_method="ping"), 400, -32020), ("another tool in the header", modern("tools/call", {"name": "delete", "arguments": {"project": "x"}}, mcp_name="list"), 400, -32020), ("no tool in the header", modern("tools/call", {"name": "list"}), 400, -32020), ("another version in the header", modern("tools/list", mcp_protocol_version="2027-01-01"), 400, -32020), ("a version there isn't", modern("tools/list", version="2027-01-01"), 400, -32022), ("no envelope", app.rpc("tools/list", mcp_protocol_version="2026-07-28"), 400, -32602), ("half an envelope", modern("tools/list", meta={P + "protocolVersion": "2026-07-28"}), 400, -32602)]:
        ok(f"newer: {name}", r.status == status and r.json["error"]["code"] == code, r)
    ok("newer notifications", app.post({"jsonrpc": "2.0", "method": "notifications/x"}, mcp_protocol_version="2026-07-28").status == 202 and app.post({"jsonrpc": "2.0", "method": "notifications/x"}, mcp_protocol_version="2027-01-01").status == 400)

    # --- Sizes -------------------------------------------------------------------------------------------------------
    blob = base64.b64encode(secrets.token_bytes(5 * 1024 * 1024)).decode()
    m = app.do("publish", project="big", files=[*page("x"), {"path": "a.bin", "content_base64": blob}], visibility="private"); ok("a file of 5 MB in one message", m["bytes"] == 5 * 1024 * 1024 + 1, m["bytes"])
    app.do("delete", project="big", confirm_token=app.do("delete", project="big")["confirm_token"])
    r = app.post(b" " * (8 * 1024 * 1024 + 1)); ok("over 8 MB", r.status == 413, r)
    r = send("POST", "/o/token/", "x" * 2_000_000, {"content-type": "application/x-www-form-urlencoded"}); ok("elsewhere it stays 1 MB", r.status == 413, r)
    r = subprocess.run(["node", "--input-type=module", "-e", READS, f"{ROOT}/worker.js"], capture_output=True, text=True); m = json.loads(r.stdout or "[]")
    ok("nothing is read of a body without a good token", [x[:2] for x in m[:2]] == [[401, 0]] * 2, r)
    ok("with one, all of it is, up to 8 MB", m[2:3] == [[200, 81, "8000000"]] and m[3:4] and m[3][0] == 413 and m[3][1] == 84, m)
    ok("and up to 1 MB elsewhere", m[4:5] and m[4][0] == 413 and m[4][1] == 11, m)


# worker.js by itself, with an app that only knows good tokens from bad, and a body that counts what is read of it. `cf dev`
# has a proxy in front that waits for all of a body, so this can't be seen from outside on this computer.
READS = r"""
import { readFileSync } from "node:fs";
const app = { fetch: async (r) => r.headers.get("authorization") !== "Bearer good" ? new Response("no", { status: 401 }) : r.headers.has("x-vpages-bare") ? new Response(null, { status: 204 }) : new Response(String((await r.arrayBuffer()).byteLength)) };
globalThis.app = app;
const source = readFileSync(process.argv[1], "utf8").replace(/^import \{ createApp \} from .*$/m, "const createApp = () => globalThis.app.fetch;").replace(/^import app from .*$/m, "const app = globalThis.app;").replace(/^import (\w+) from .*$/gm, "const $1 = {};").replace(/^import \{(.*)\} from .*$/gm, "const {$1} = {};");
const worker = (await import("data:text/javascript," + encodeURIComponent(source))).default;
const out = [];
for (const [path, token, chunks] of [["/mcp", "bad", 100], ["/mcp/", "bad", 100], ["/mcp", "good", 80], ["/mcp", "good", 500], ["/o/token/", "good", 500]]) {
	let read = 0;
	const body = new ReadableStream({ pull(c) { if (read++ < chunks) c.enqueue(new Uint8Array(100_000)); else c.close(); } }, { highWaterMark: 0 });
	const env = { APP_ORIGIN: "http://localhost:1", PAGES_DOMAIN: "localhost:1", ISSUER: "https://id.example", OIDC_CLIENT_ID: "x", OIDC_CLIENT_SECRET: "x", MAIL_FROM: "a@b.co", SIGNING_KEY: "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=", DB: { prepare: () => ({ first: async () => ({ opened_at: "2026-01-01T00:00:00Z", closed_at: null }) }) }, FILES: {} };
const r = await worker.fetch(new Request("http://localhost:1" + path, { method: "POST", body, duplex: "half", headers: { authorization: "Bearer " + token } }), env, {});
	out.push([r.status, read, await r.text()]);
}
console.log(JSON.stringify(out));
"""


def check_tools(ada, bob):
    a, b = App(ada, client_name="Claude"), App(bob, client_name="Claude Code")
    url = f"http://ada.{PAGES}/"
    # --- Arguments ---------------------------------------------------------------------------------------------------
    ok("unknown tool", a.ask("zz") == {"content": [{"type": "text", "text": "Unknown tool: zz"}], "isError": True})
    for tool, args, want in [("publish", {}, "project is required."), ("publish", {"project": "x"}, "files is required."), ("publish", {"project": "x", "files": "y"}, "files has to be a list of files."), ("publish", {"project": 5, "files": []}, "project has to be a text."), ("set_visibility", {"project": "x", "visibility": "public", "allowlist": "a"}, "allowlist has to be a list of texts."), ("set_visibility", {"project": "x", "visibility": "public", "allowlist": [1]}, "allowlist has to be a list of texts."), ("read_file", {"project": "x", "include_base64": "yes"}, "include_base64 has to be true or false."), ("create_view_link", {"project": "x", "expires_in": 1.5}, "expires_in has to be a whole number."), ("publish", {"project": None, "files": []}, "project is required."), ("publish", {"project": "x", "files": [5], "visibility": "public"}, "Each file must be an object with path and text, content_base64, or upload_id.")]:
        ok(f"{tool} with {args}", (said := a.no(tool, **args)) == want, said)
    r = a.post('{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"delete","arguments":{"project":"x","project":"y"}}}'); ok("an argument twice", "project was given twice." in r.body, r)
    ok("what it doesn't know is left out", a.do("list", x=1) == {"projects": [], "shared": []})

    # --- Publishing, as in Django's tests ----------------------------------------------------------------------------
    m = a.do("publish", project="plan", files=page("<p>plan</p>"), visibility="public")
    ok("publish", m["url"] == url + "plan/" and m["project"] == "plan" and "warnings" not in m and set(m) == {"id", "owner", "project", "title", "slug", "former_slugs", "url", "visibility", "is_profile", "bytes", "files", "updated_at", "allowlist"}, m)
    ok("for who the token is", a.do("list")["projects"][0]["project"] == "plan" and b.do("list")["projects"] == [])
    up = a.do("create_upload"); body = b'{"laps":[1,2,3]}'; r = send("PUT", urlsplit(up["url"]).path, body); ok("upload", r.status == 200, r)
    m = a.do("publish", project="plan", files=[{"path": "index.html", "upload_id": up["id"]}], visibility="public"); ok("publish an upload", m["files"] == [{"path": "index.html", "bytes": len(body), "sha256": hashlib.sha256(body).hexdigest()}], m)
    m = a.do("publish", project="plan", files=[{"path": "app.css", "text": "body{}"}], mode="patch", visibility="private"); ok("a patch, and visibility stays", [f["path"] for f in m["files"]] == ["app.css", "index.html"] and m["visibility"] == "public", m)
    ok("refused as in Django", a.no("publish", project="plan", files=[]) == "files must be a non-empty list." and a.no("publish", project="12345678-1234-5678-1234-567812345678", files=page("x"), visibility="public") == "No project with that id.")
    pid = m["id"]; m = a.do("set_project", project=pid, slug="notes", title="Notes")
    ok("set_project", (m["id"], m["slug"], m["title"], m["url"], m["former_slugs"]) == (pid, "notes", "Notes", url + "notes/", ["plan"]), m)
    m = a.do("publish", project="plan", files=page("second"), visibility="private"); ok("by a former slug", (m["id"], m["slug"], m["visibility"], m["title"]) == (pid, "notes", "public", "Notes"), m)
    ok("an empty title clears it", a.do("set_project", project=pid, title="")["title"] == "" and a.no("set_project", project=pid) == "Pass a title, a slug, or both.")
    m = a.do("set_visibility", project="plan", visibility="private", allowlist=["Bob@Example.com"]); ok("set_visibility", m["visibility"] == "private" and m["allowlist"] == ["bob@example.com"], m)

    # --- Links and files ---------------------------------------------------------------------------------------------
    a.do("publish", project="finance", files=[*page("<h1>Budget</h1>"), {"path": "data.json", "text": '{"n": 1}'}, {"path": "daily/today.html", "text": "t"}, {"path": "big.txt", "text": "line\n" * 100}, {"path": "c.png", "content_base64": base64.b64encode(b"\x89PNG\r\n\x1a\n\0").decode()}], visibility="private", title="Household")
    a.do("publish", project="secret", files=page("s"), visibility="private")
    m = a.do("create_view_link", project="finance"); ok("create_view_link", (m["owner"], m["slug"], m["requires_auth"], m["expires_in"], m["target_url"]) == ("ada", "finance", True, 120, url + "finance/") and m["url"].startswith(url + "_auth/accept?"), m)
    x = Browser(); r = x.get(m["url"]); ok("it opens the page", r.status == 302 and r.to == "/finance/" and x.get(url + "finance/").body == "<h1>Budget</h1>" and x.get(url + "secret/").to.startswith(ORIGIN + "/auth/view/"), r)
    m = a.do("create_view_link", project="finance", path="daily/today.html", expires_in="30"); ok("to a file, and 30 seconds", m["target_url"] == url + "finance/daily/today.html" and m["expires_in"] == 30, m)
    ok("what it refuses", "expires_in" in a.no("create_view_link", project="finance", expires_in=9999) and "safe path" in a.no("create_view_link", project="finance", path="../other/"))
    ok("read_file", a.do("read_file", project="finance")["text"] == "<h1>Budget</h1>")
    m = a.do("read_file", project="finance", path="big.txt", max_bytes=20); ok("cut", m["truncated"] and m["text"] == ("line\n" * 4) and m["download_expires_in"] == 120 and send("GET", urlsplit(m["download_url"]).path).body == "line\n" * 100, m)
    m = a.do("read_file", project="finance", path="c.png"); n = a.do("read_file", project="finance", path="c.png", include_base64=True); ok("binary", m["encoding"] == "binary" and m["text"] is None and base64.b64decode(n["content_base64"]) == b"\x89PNG\r\n\x1a\n\0", (m, n))

    # --- One person's token on another's projects --------------------------------------------------------------------
    fid = a.do("list")["projects"][0]["id"]
    for ref in ["finance", "ada/finance", fid]: ok(f"can't read {ref}", b.no("read_file", project=ref).startswith("No project") and b.no("create_view_link", project=ref).startswith("No project"))
    live = a.do("list_versions", project="finance")["versions"][0]["id"]
    a.do("set_visibility", project="finance", visibility="private", allowlist=["bob@example.com", "other@example.com"])
    m = [p for p in b.do("list")["shared"] if p["slug"] == "finance"]; ok("shared, without the other addresses", len(m) == 1 and m[0]["owner"] == "ada" and "allowlist" not in m[0], m)
    ok("now it can read", all(b.do("read_file", project=ref, path="data.json")["text"] == '{"n": 1}' for ref in ["finance", "ada/finance", fid]))
    for tool, args in {"publish": dict(files=page("x"), mode="patch"), "set_project": dict(title="x"), "set_visibility": dict(visibility="public", allowlist=[]), "delete": {}, "stats": {}, "list_versions": {}, "restore_version": dict(version=live), "undo_restore": dict(version=live), "keep_version": dict(version=live), "stop_keeping_version": dict(version=live)}.items(): ok(f"but not {tool}", b.no(tool, project=fid, **args) == "No project with that id.")
    ok("nor set it as a profile page", b.no("set_profile", profile_project=fid) == "No project with that id.")
    token = a.do("delete", project="finance")["confirm_token"]; ok("nor delete with the owner's key", b.no("delete", project=fid, confirm_token=token) == "No project with that id.")
    b.do("publish", project="mine", files=page("m"), visibility="private"); ok("nor use another's version", b.no("restore_version", project="mine", version=live) == "That version isn't there any more." and b.no("keep_version", project="mine", version=live) == "That version isn't there any more.")

    # --- Profile -----------------------------------------------------------------------------------------------------
    home = a.do("publish", project="home", files=[*page("<h1>Mine</h1>"), {"path": "blog/index.html", "text": "b"}], visibility="public", title="Space")
    m = a.do("get_profile"); ok("get_profile", m == {"handle": "ada", "display_name": "", "bio": "", "picture_url": None, "profile_url": url, "profile_json_url": url + "_profile.json", "profile_project": None, "projects": m["projects"]} and [(p["slug"], p["is_profile"]) for p in m["projects"]] == [("home", False)], m)
    ok("set_profile without anything", a.no("set_profile") == "Pass display_name, bio, or profile_project to update.")
    ok("a private one", "private" in a.no("set_profile", profile_project="secret"))
    a.do("set_profile", display_name="Ada"); m = a.do("set_profile", bio="Hi", profile_project=home["id"]); ok("set_profile", (m["display_name"], m["bio"], m["profile_project"]) == ("Ada", "Hi", {"id": home["id"], "slug": "home", "title": "Space"}) and m["projects"][0]["url"] == url and send("GET", "/", host=f"ada.{PAGES}").body == "<h1>Mine</h1>", m)
    m = a.do("publish", project="blog", files=page("x"), visibility="public"); ok("warnings", len(m.get("warnings", [])) == 1 and "/blog/" in m["warnings"][0], m)
    m = a.do("set_visibility", project="home", visibility="private", allowlist=[]); ok("profile_page_cleared", m["profile_page_cleared"] is True and a.do("get_profile")["profile_project"] is None, m)
    m = a.do("set_profile", display_name=""); ok("clearing one thing", m["display_name"] == "" and m["bio"] == "Hi", m)

    # --- History -----------------------------------------------------------------------------------------------------
    ids = []
    for i in range(1, 7): a.do("publish", project="h", files=page(f"v{i}"), visibility="public", title="T"); ids.append(a.do("list_versions", project="h")["versions"][0]["id"])
    m = a.do("list_versions", project="h"); v = m["versions"]
    ok("list_versions", [x["id"] for x in v] == ids[:0:-1] and v[0]["live"] and v[0]["by"] == "Claude" and v[0]["changes"] == {"added": [], "changed": ["index.html"], "removed": []} and {"made_at", "bytes", "files", "kept", "name", "can_undo", "recent"} <= set(v[0]) and m["stored_most"] == 209715200, v)
    a.do("set_project", project="h", title="New"); m = a.do("restore_version", project="h", version=ids[2])
    v = a.do("list_versions", project="h")["versions"]; ok("restore_version", m["restored_from"] == ids[2] and m["title"] == "New" and v[0]["id"] == m["version"] and v[0]["can_undo"] and v[0]["by"] == "Claude" and v[0]["restored_from"]["id"] == ids[2] and send("GET", "/h/", host=f"ada.{PAGES}").body == "v3", (m, v))
    m = a.do("undo_restore", project="h", version=m["version"]); ok("undo_restore", m["version"] == ids[5] and send("GET", "/h/", host=f"ada.{PAGES}").body == "v6", m)
    ok("only once", a.no("undo_restore", project="h", version=ids[5]) == "There is no restore to undo.")
    ok("what isn't there", a.no("restore_version", project="h", version=ids[0]) == "That version isn't there any more." and a.no("restore_version", project="h", version=ids[5]) == "That version is live already.")
    m = a.do("keep_version", project="h", version=ids[1], name="Before\nthe redesign"); ok("keep_version", m["kept"] and m["name"] == "Before the redesign" and m["stored"] > 0, m)
    ok("61 letters", a.no("keep_version", project="h", version=ids[1], name="x" * 61).startswith("A version's name"))
    m = a.do("stop_keeping_version", project="h", version=ids[1]); ok("stop keeping a recent one", m["deleted"] is False and "stays" in m["message"], m)
    a.do("keep_version", project="h", version=ids[1]); a.do("publish", project="h", files=page("v7"))
    m = a.do("stop_keeping_version", project="h", version=ids[1]); ok("stop keeping an old one says it is gone", m["deleted"] is True and "for good" in m["message"] and ids[1] not in [x["id"] for x in a.do("list_versions", project="h")["versions"]], m)
    x = App(ada, client_name="You"); x.do("publish", project="h", files=page("sly")); ok("an app can't pass for the person", a.do("list_versions", project="h")["versions"][0]["by"] == "An app")

    # --- Deleting ----------------------------------------------------------------------------------------------------
    m = a.do("delete", project="h"); ok("delete asks first", m["deleted"] is False and m["confirm_token"] and any(p["slug"] == "h" for p in a.do("list")["projects"]), m)
    ok("a wrong key, or another project's", "confirm_token" in a.no("delete", project="h", confirm_token="nope") and "confirm_token" in a.no("delete", project="blog", confirm_token=m["confirm_token"]))
    a.do("set_project", project="h", slug="h2"); m = a.do("delete", project="h2", confirm_token=m["confirm_token"]); ok("and then deletes, also after a rename", m["deleted"] is True and not any(p["slug"] == "h2" for p in a.do("list")["projects"]), m)


def check_stats():
    eve = Person("eve"); app = App(eve); who = one("SELECT id FROM people WHERE handle = 'eve'")
    pid = app.do("publish", project="plan", files=page("x"), visibility="public", title="The plan")["id"]; app.do("publish", project="quiet", files=page("x"), visibility="private")
    now = datetime.datetime.now(datetime.timezone.utc).date(); day = lambda n: (now - datetime.timedelta(days=n)).isoformat(); HN = "news.ycombinator.com"
    for d, views, visits in [(day(3), 5, 3), (day(40), 2, 2)]:
        for project in [pid, ""]: sql("INSERT INTO day_totals VALUES (?, ?, ?, ?, ?)", who, project, d, views, visits)
        sql("INSERT INTO day_pages VALUES (?, ?, '/', ?, ?)", pid, d, views, visits); sql("INSERT INTO day_referrers VALUES (?, ?, ?, ?, ?, ?)", who, pid, d, HN, views, visits)
    hit = lambda d, path, visitor, ref: sql("INSERT INTO hits (person, project, day, path, visitor, referrer) VALUES (?, ?, ?, ?, ?, ?)", who, pid, d, path, visitor, ref)
    hit(day(0), "/gear.html", "a", HN); hit(day(0), "/gear.html", "a", None); hit(day(0), "/", "b", "")
    m = app.do("stats", project="plan")
    ok("stats of a project", m["project"] == {"id": pid, "slug": "plan", "title": "The plan", "visibility": "public"} and m["range"] == {"from": day(29), "to": day(0), "days": 30, "timezone": "UTC", "today_partial": True} and m["totals"] == {"views": 8, "visits": 5} and m["previous"] == {"views": 2, "visits": 2} and m["change"] == 3.0 and m["busiest_day"] == {"date": day(3), "views": 5, "visits": 3} and m["stats_url"] == f"{ORIGIN}/projects/plan/stats/", m)
    ok("each day", len(m["daily"]) == 30 and m["daily"][-1] == {"date": day(0), "views": 3, "visits": 2}, m["daily"][-3:])
    ok("pages", m["top_pages"] == [{"path": "/", "views": 6, "visits": 4}, {"path": "/gear.html", "views": 2, "visits": 1}], m["top_pages"])
    ok("referrers", m["top_referrers"] == [{"host": HN, "visits": 4, "views": 6}, {"host": None, "visits": 1, "views": 1}], m["top_referrers"])
    m = app.do("stats", range="7d", daily=False); quiet = m["projects"][1]
    ok("stats of all", "daily" not in m and m["range"]["days"] == 7 and m["totals"] == {"views": 8, "visits": 5} and [p["slug"] for p in m["projects"]] == ["plan", "quiet"] and m["projects"][0]["views"] == 8 and quiet == {"id": quiet["id"], "slug": "quiet", "title": "", "visibility": "private", "views": 0, "visits": 0, "change": None}, m)
    ok("the change of each", app.do("stats")["projects"][0]["change"] == 3.0)
    app.do("set_project", project="plan", slug="notes"); ok("by a former slug", app.do("stats", project="plan")["project"]["slug"] == "notes")
    m = app.do("stats", project=pid, from_date=day(3), to_date=day(1)); ok("from and to", m["range"]["days"] == 3 and not m["range"]["today_partial"] and m["totals"] == {"views": 5, "visits": 3}, m)
    ok("what it refuses", "400 days" in app.no("stats", from_date=day(401)) and "range is one of" in app.no("stats", range="12mo") and "dates" in app.no("stats", from_date="soon"))
    hit(day(1), "/", "z", ""); before = app.do("stats", project=pid); tick(); after = app.do("stats", project=pid)
    ok("the same before and after a day is folded", before == after and before["totals"]["views"] == 9 and one("SELECT COUNT(*) FROM hits WHERE day < ?", day(0)) == 0, (before["totals"], after["totals"]))


def check_official(ada):
    """The official Python client, which finds everything by itself from the address of /mcp."""
    try:
        import httpx2, mcp
        from mcp.client.auth import OAuthClientProvider
        from mcp.client.streamable_http import streamable_http_client
        from mcp.shared.auth import AuthorizationCodeResult, OAuthClientMetadata
    except ImportError as e: skipped.append(f"the official MCP client ({e})"); return
    class Kept:
        tokens = info = None
        async def get_tokens(self): return self.tokens
        async def set_tokens(self, t): self.tokens = t
        async def get_client_info(self): return self.info
        async def set_client_info(self, i): self.info = i
    class FromRoot(httpx2.AsyncHTTPTransport):
        """As at a server that doesn't say which issuer it trusts: the client then takes the document at the root."""
        seen = []
        async def handle_async_request(self, request):
            if "oauth-protected-resource" in request.url.path: return httpx2.Response(404, request=request)
            self.seen.append(request.url.path); return await super().handle_async_request(request)
    async def run(mode, root=False):
        kept, came = Kept(), {}
        async def show(url): came.update(where(ada.form(url[len(ORIGIN):], {"answer": "yes"}).to))
        async def back(): return AuthorizationCodeResult(code=came["code"], state=came["state"], iss=came["iss"])
        auth = OAuthClientProvider(server_url=RESOURCE, client_metadata=OAuthClientMetadata(client_name="Official", redirect_uris=["http://localhost:3030/callback"]), storage=kept, redirect_handler=show, callback_handler=back)
        async with httpx2.AsyncClient(auth=auth, timeout=60, **({"transport": FromRoot()} if root else {})) as http:
            async with mcp.Client(streamable_http_client(RESOURCE, http_client=http), mode=mode) as client:
                if root:
                    r = await client.call_tool("list", {}); return ok("official client, from the root document", not r.is_error and came["iss"] == ORIGIN and str(auth.context.oauth_metadata.authorization_endpoint) == f"{ORIGIN}/authorize/", (came.get("iss"), FromRoot.seen))
                ok(f"official client, {mode}: its issuer", came["iss"] == f"{ORIGIN}/o" == str(auth.context.oauth_metadata.issuer), came)
                tools = await client.list_tools(); ok(f"official client, {mode}: tools", len(tools.tools) == 16, tools)
                r = await client.call_tool("publish", {"project": f"official-{mode}", "files": page("hello"), "visibility": "public"}); ok(f"official client, {mode}: publish", not r.is_error and r.structured_content["result"]["slug"] == f"official-{mode}", r)
                r = await client.call_tool("list_versions", {"project": f"official-{mode}"}); ok(f"official client, {mode}: who did it", r.structured_content["result"]["versions"][0]["by"] == "Official", r)
                r = await client.call_tool("delete", {"project": "nope-nope"}); ok(f"official client, {mode}: a refusal", r.is_error and "No project named" in r.content[0].text, r)
                old, same = kept.tokens.access_token, kept.tokens.refresh_token; sql("UPDATE oauth_tokens SET expires_at = 1 WHERE hash = ?", sha(old)); auth.context.token_expiry_time = 1
                r = await client.call_tool("list", {}); ok(f"official client, {mode}: refreshes by itself", not r.is_error and kept.tokens.access_token != old and kept.tokens.refresh_token == same, r)
    for mode in ["legacy", "auto", "root"]:
        try: asyncio.run(asyncio.wait_for(run("legacy", True) if mode == "root" else run(mode), 60))
        except BaseException as e: ok(f"official client, {mode}", False, repr(e) + repr(getattr(e, "exceptions", "")))


print("in", STATE, flush=True)
idp = Provider(IDP)
idp.person["email"] = "oauth-ada@example.com"
try:
    m = cf("d1", "migrations", "apply", D1, "--local")
    if "✅" not in m.stdout: sys.exit(m.stdout + m.stderr)
    sql("INSERT OR IGNORE INTO move_guard (id, opened_at) VALUES (1, '2026-01-01T00:00:00.000000Z')")
    start()
    ada, bob, fay = Person("ada"), Person("bob"), Person("fay")
    for part in [lambda: check_oauth(ada, bob), lambda: check_protocol(fay), lambda: check_tools(ada, bob), check_stats, lambda: check_official(fay)]:
        try: part()
        except (AssertionError, KeyError, IndexError, ValueError, OSError) as e:
            import traceback; at = [f for f in traceback.extract_tb(e.__traceback__) if f.name.startswith("check_")][-1]; ok(f"stopped at line {at.lineno}", False, repr(e))
    errors = [l for l in open(f"{STATE}/log").read().splitlines() if "mcp:" in l or "BindingError" in l or "Uncaught" in l]; ok("nothing went wrong in the log", not errors, errors[:5])
finally:
    stop(); idp.close()
    shutil.rmtree(STATE, ignore_errors=True) if not failed else print("left for a look:", STATE)
print(f"{passed} passed, {len(failed)} failed" + (f", skipped: {'; '.join(skipped)}" if skipped else ""))
sys.exit(1 if failed else 0)
