"""vPages on this computer with an empty database of its own, and people to use it: for check.py and browser.py."""
import base64, concurrent.futures, glob, hashlib, hmac, http.client, json, os, re, secrets, shutil, signal, sqlite3, subprocess, sys, tempfile, threading, time
from urllib.parse import parse_qs, quote, urlencode, urlsplit

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = int(os.environ.get("VPAGES_CHECK_PORT") or 8820); IDP = PORT + 1
ORIGIN, PAGES = f"http://localhost:{PORT}", f"localhost:{PORT}"
STATE = tempfile.mkdtemp(prefix="vpages-check-", dir="/tmp/opencode" if os.path.isdir("/tmp/opencode") else None)
D1 = "00000000-0000-4000-8000-000000000000"
KEY = base64.b64decode("ZGV2ZWxvcG1lbnQtb25seS1rZXktMzItYnl0ZXMhISE=")
CHROME = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/140 Safari/537.36"
# The local database and bucket live beside the project, so these get a folder of their own.
for name in ["build", "dev", "worker.js", "previews.js", "cloudflare.config.ts", "migrations", "node_modules", "package.json"]: os.symlink(f"{ROOT}/{name}", f"{STATE}/{name}")
failed = []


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
    def __repr__(self): return f"{self.status} {self.to} {self.body[:300]}"


def send(method, path, body=None, headers=None, host=PAGES):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=120)
    c.request(method, path, body=body, headers={"host": host, **(headers or {})})
    try: return R(c.getresponse())
    finally: c.close()


def at(handle, path, method="GET", **headers): return send(method, path, headers={k.replace("_", "-"): v for k, v in headers.items()}, host=f"{handle}.{PAGES}")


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
    def get(self, url, **headers): return self.go("GET", url, headers={k.replace("_", "-"): v for k, v in headers.items()})
    def follow(self, url, most=6):
        r = self.get(url)
        while r.status in (301, 302, 303) and most:
            u = urlsplit(url if "://" in url else ORIGIN + url)
            url, most = r.to if "://" in r.to else f"{u.scheme}://{u.netloc}{r.to}", most - 1
            r = self.get(url)
        r.url = url
        return r
    def post(self, path, data, **headers): return self.go("POST", path, json.dumps(data), {"content-type": "application/json", "origin": ORIGIN, "sec-fetch-site": "same-origin", **headers})


class Person(Browser):
    def __init__(self, handle, email=""):
        super().__init__(); self.handle = handle; self.email = email or f"{handle}@example.com"
        r = self.post("/_dev/in", {"handle": handle, "email": self.email})
        if r.status != 200: sys.exit(f"dev sign-in: {r}\n" + log())
    def ask(self, do, project="", **more): return self.post("/_dev/do", {"do": do, "project": project, **more})
    def do(self, do, project="", **more):
        r = self.ask(do, project, **more)
        if r.status != 200: raise AssertionError(f"{do} {project}: {r}")
        return r.json
    def no(self, do, project="", **more):
        """What it says when it refuses, or "" if it doesn't."""
        r = self.ask(do, project, **more)
        return r.json["error"] if r.status == 400 else "" if r.status == 200 else str(r)
    def publish(self, project, files, mode="replace", visibility="public", **more):
        return self.do("publish", project, files=[f if isinstance(f, dict) else {"path": f[0], "text": f[1]} for f in (files.items() if isinstance(files, dict) else files)], mode=mode, visibility=visibility, **more)
    def upload(self, data):
        u = self.do("upload"); r = send("PUT", urlsplit(u["url"]).path, data)
        return u["id"], r
    def versions(self, project): return self.do("versions", project)["versions"]
    def project(self, slug): return next((p for p in self.do("list")["projects"] if p["slug"] == slug), None)


ENV = {k: v for k, v in os.environ.items() if not k.startswith("VPAGES_")}; ENV.pop("CLOUDFLARE_API_TOKEN", None)
ENV |= {"VPAGES_ORIGIN": ORIGIN, "VPAGES_PAGES_DOMAIN": PAGES, "VPAGES_ISSUER": f"http://localhost:{IDP}"}
def cf(*args): return subprocess.run(["npx", "--no-install", "cf", *args], cwd=STATE, env={**ENV, "VPAGES_DEV": "1"}, capture_output=True, text=True)
def files(kind): return [p for p in glob.glob(f"{STATE}/.cloudflare/**/miniflare-{kind}/*.sqlite", recursive=True) if "metadata" not in p]
def sql(text, *p, kind="D1DatabaseObject"):
    c = sqlite3.connect(files(kind)[0], timeout=30, isolation_level=None); c.row_factory = sqlite3.Row
    try: return [dict(r) for r in c.execute(text, p).fetchall()]
    finally: c.close()
def one(text, *p): return list(sql(text, *p)[0].values())[0]
def bucket(): return {r["key"] for r in sql("SELECT key FROM _mf_objects", kind="R2BucketObject")} if files("R2BucketObject") else set()
def log(): return open(f"{STATE}/log").read()[-3000:]
def tick():
    r = send("GET", "/cdn-cgi/local/scheduled")
    if r.status != 200: failed.append("timer"); print("FAIL timer", r, log())
def b64(b): return base64.urlsafe_b64encode(b).rstrip(b"=").decode()
def token(kind, exp=None, key=KEY, **says):
    body = b64(json.dumps({**says, "exp": exp if exp is not None else int(time.time()) + 300}).encode())
    return f"{body}.{b64(hmac.new(key, f'vpages.{kind}\n{body}'.encode(), hashlib.sha256).digest())}"
def together(jobs):
    """All at the same moment, as near as threads get."""
    gate = threading.Barrier(len(jobs))
    def run(j): gate.wait(); return j()
    with concurrent.futures.ThreadPoolExecutor(len(jobs)) as pool: return [f.result() for f in [pool.submit(run, j) for j in jobs]]


chrome = None
def start_chrome():
    """The browser that takes pictures, for the timer."""
    global chrome
    chrome = subprocess.Popen(["node", f"{ROOT}/dev/chrome.mjs"], env={**ENV, "TMPDIR": STATE}, stdout=subprocess.PIPE, text=True, start_new_session=True)
    if "Chrome at" not in chrome.stdout.readline(): sys.exit("dev/chrome.mjs didn't start")
def stop_chrome():
    if chrome and chrome.poll() is None:
        chrome.terminate()
        try: chrome.wait(15)
        except subprocess.TimeoutExpired: chrome.kill()


def open_guard():
    """Marks the local database opened, as move/open.py does after verify. Tests of being closed skip this."""
    sql("INSERT OR IGNORE INTO move_guard (id, opened_at) VALUES (1, '2026-01-01T00:00:00.000000Z')")


server = None
def start(**env):
    global server
    server = subprocess.Popen(["npx", "--no-install", "cf", "dev", "--port", str(PORT)], cwd=STATE, env={**ENV, **env}, stdout=open(f"{STATE}/log", "a"), stderr=subprocess.STDOUT, start_new_session=True)
    for _ in range(120):
        try:
            # A closed app answers 503, which still means the server is up.
            send("GET", "/robots.txt", headers={"check-url": f"{env.get('VPAGES_ORIGIN', ORIGIN)}/robots.txt"})
            return
        except OSError: pass
        time.sleep(0.5)
    sys.exit("it didn't start:\n" + log())
def stop():
    if server and server.poll() is None:
        os.killpg(server.pid, signal.SIGTERM)
        try: server.wait(15)
        except subprocess.TimeoutExpired: os.killpg(server.pid, signal.SIGKILL)
    for _ in range(40):
        try: send("GET", "/robots.txt")
        except OSError: return
        time.sleep(0.25)
