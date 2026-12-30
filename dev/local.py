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
# Miniflare persists local D1 and R2 under STATE.
failed = []
S3_ACCESS = "test-access"
S3_SECRET = "test-secret"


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
    try:
        c.request(method, path, body=body, headers={"host": host, **(headers or {})})
    except BrokenPipeError:
        pass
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
def _s3_request(method, bucket_name, key, body=b""):
    def enc(v): return quote(str(v), safe="-_.~")
    path = "/cdn-cgi/local/r2/s3/" + enc(bucket_name) + "/" + "/".join(enc(s) for s in key.split("/"))
    now = time.gmtime(); amz_date = time.strftime("%Y%m%dT%H%M%SZ", now); date = amz_date[:8]
    ph = hashlib.sha256(body).hexdigest()
    hdrs = {"host": f"127.0.0.1:{PORT}", "x-amz-content-sha256": ph, "x-amz-date": amz_date}
    names = sorted(hdrs)
    canon_headers = "".join(f"{k}:{hdrs[k].strip()}\n" for k in names)
    signed = ";".join(names)
    canon = "\n".join([method, path, "", canon_headers, signed, ph])
    scope = f"{date}/auto/s3/aws4_request"
    sts = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canon.encode()).hexdigest()])
    k = hmac.new(("AWS4" + S3_SECRET).encode(), date.encode(), hashlib.sha256).digest()
    for part in ("auto", "s3", "aws4_request"): k = hmac.new(k, part.encode(), hashlib.sha256).digest()
    sig = hmac.new(k, sts.encode(), hashlib.sha256).hexdigest()
    hdrs["Authorization"] = f"AWS4-HMAC-SHA256 Credential={S3_ACCESS}/{scope}, SignedHeaders={signed}, Signature={sig}"
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=30)
    c.request(method, path, body=body if method == "PUT" else None, headers=hdrs)
    r = c.getresponse(); raw = r.read(); st = r.status; c.close()
    return subprocess.CompletedProcess(["s3", method, key], 0 if 200 <= st < 300 else 1, raw.decode("utf-8", "replace"), "" if 200 <= st < 300 else f"{st} {raw.decode('utf-8', 'replace')}")

def _write_cfg(env_map):
    cfg = {"root": ROOT, "state": STATE, "port": PORT, "d1Id": D1, "bucket": "vpages-files",
           "accessKey": S3_ACCESS, "secretKey": S3_SECRET, "entry": env_map.get("VPAGES_ENTRY", "./worker.js"), "env": env_map}
    cfgpath = os.path.join(STATE, f"worker-config-{PORT}.json")
    open(cfgpath, "w").write(json.dumps(cfg))
    return cfgpath

def cf(*args):
    if args[:3] == ("d1", "migrations", "apply"):
        cfgpath = _write_cfg({**ENV, "VPAGES_DEV": "1"})
        return subprocess.run(["node", f"{ROOT}/dev/serve.mjs", cfgpath, "--migrate"], cwd=ROOT, capture_output=True, text=True)
    if args[:3] == ("r2", "objects", "put"):
        key = args[3]; bucket_name = "vpages-files"; body = b""
        i = 4
        while i < len(args):
            if args[i] == "--bucket-name": bucket_name = args[i + 1]; i += 2
            elif args[i] == "--body": body = args[i + 1].encode() if isinstance(args[i + 1], str) else args[i + 1]; i += 2
            else: i += 1
        return _s3_request("PUT", bucket_name, key, body)
    if args[:3] == ("r2", "objects", "delete"):
        key = args[3]; bucket_name = "vpages-files"
        i = 4
        while i < len(args):
            if args[i] == "--bucket-name": bucket_name = args[i + 1]; i += 2
            else: i += 1
        return _s3_request("DELETE", bucket_name, key)
    raise RuntimeError(f"unsupported cf call: {args}")

def files(kind): return [p for p in glob.glob(f"{STATE}/**/miniflare-{kind}/*.sqlite", recursive=True) if "metadata" not in p]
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
    """Marks the local database opened for tests."""
    sql("INSERT OR IGNORE INTO move_guard (id, opened_at) VALUES (1, '2026-01-01T00:00:00.000000Z')")


server = None
def start(**env):
    global server
    try: os.unlink(f"{STATE}/ready")
    except FileNotFoundError: pass
    cfgpath = _write_cfg({**ENV, **env})
    server = subprocess.Popen(["node", f"{ROOT}/dev/serve.mjs", cfgpath], cwd=ROOT, stdout=open(f"{STATE}/log", "a"), stderr=subprocess.STDOUT, start_new_session=True)
    for _ in range(240):
        if os.path.exists(f"{STATE}/ready"):
            try:
                # A closed app answers 503, which still means the server is up.
                send("GET", "/robots.txt", headers={"check-url": f"{env.get('VPAGES_ORIGIN', ORIGIN)}/robots.txt"})
                return
            except OSError: pass
        if server.poll() is not None: break
        time.sleep(0.25)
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
