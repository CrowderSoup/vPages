"""Has pictures of pages taken by a real Chrome, of pages that behave and of pages that do everything to misuse it, and says
what went wrong. The internet is a pretend one: see fake_web.js. Needs `npm run build` first, Chrome, and a Python with
playwright. Usage: python dev/check_pictures.py"""
from local import *
from oidc import Provider
from playwright.sync_api import sync_playwright

passed = 0
TRAP = "http://127.0.0.1:8821/hit"


def ok(name, good, more=""):
    global passed
    if good: passed += 1
    else: failed.append(name); print(f"FAIL {name} {str(more)[:900]}")


def web(mode=None):
    """What the browsers did since the last time this was asked."""
    return send("GET", "/fake-web" + (f"?mode={mode}" if mode is not None else "")).json
def row(slug): return sql("SELECT * FROM projects WHERE slug = ?", slug)[0]
def due(*slugs): [sql("UPDATE projects SET preview_due_at = 1 WHERE slug = ?", s) for s in slugs]
def quiet(): sql("UPDATE projects SET preview_due_at = 0")
def sweep_previews():
    """Age and clear unreferenced due preview objects in safe batches, as a day and the timer would."""
    for _ in range(200):
        total = one("SELECT COUNT(*) FROM objects")
        limit = max(1, min(20, total // 11))
        rows = sql("SELECT key FROM objects WHERE key LIKE 'previews/%' AND check_at > 0 AND NOT EXISTS (SELECT 1 FROM versions WHERE picture_key = objects.key) AND NOT EXISTS (SELECT 1 FROM projects WHERE preview_key = objects.key) ORDER BY key LIMIT ?", limit)
        if not rows: break
        for row in rows: sql("UPDATE objects SET made_at = 1, check_at = 1 WHERE key = ?", row["key"])
        tick()
def picture(who, slug, version=None): return who.get(f"/projects/{slug}/history/{version}/picture/" if version else f"/projects/{slug}/preview/")
def color(raw, x=600, y=700):
    """What a picture shows at one place, by name."""
    size, rgb = eye.evaluate("""async ([data, x, y]) => { const i = await createImageBitmap(await (await fetch("data:image/jpeg;base64," + data)).blob()); const c = new OffscreenCanvas(i.width, i.height).getContext("2d"); c.drawImage(i, 0, 0); return [[i.width, i.height], [...c.getImageData(x, y, 1, 1).data]]; }""", [base64.b64encode(raw).decode(), x, y])
    if size != [1200, 750]: return f"a picture of {size}"
    return {(1, 0, 0): "red", (0, 1, 0): "green", (0, 0, 1): "blue", (1, 1, 1): "white", (1, 0, 1): "pink", (1, 1, 0): "yellow", (0, 0, 0): "black"}[tuple(v > 127 for v in rgb[:3])]
def page(color, more=""): return f"<!doctype html><html lang=en><title>t</title><body style='margin:0;background:{color}'>{more}"
def script(code, color="red"): return page(color, f"<script>{code}</script>")


print("in", STATE)
idp = Provider(IDP); play = sync_playwright().start(); chrome_here = play.chromium.launch(channel="chrome"); eye = chrome_here.new_page()
try:
    m = cf("d1", "migrations", "apply", D1, "--local")
    if "✅" not in m.stdout: sys.exit(m.stdout + m.stderr)
    open_guard()
    start_chrome(); start(VPAGES_DEV="1", VPAGES_ENTRY="./dev/fake_web.js")
    ada, bob, eve = Person("ada"), Person("bob"), Person("eve")

    # --- Which addresses are out on the internet ---------------------------------------------------------------------
    yes = ["93.184.215.14", "8.8.8.8", "172.15.0.1", "172.32.0.1", "100.63.0.1", "100.128.0.1", "192.167.1.1", "198.17.0.1", "223.255.255.1", "2606:4700::1111", "2a00:1450:4001::1"]
    no = ["0.0.0.0", "10.1.2.3", "127.0.0.1", "169.254.169.254", "172.16.0.1", "172.31.255.1", "192.168.1.1", "192.0.0.1", "192.0.2.1", "100.64.0.1", "100.127.0.1", "198.18.0.1", "198.19.0.1", "198.51.100.1", "203.0.113.9", "224.0.0.1", "255.255.255.255", "", "x", "::", "::1", "::ffff:10.0.0.1", "64:ff9b::a00:1", "fe80::1", "fc00::1", "fd12::1", "ff02::1", "2001:db8::1", "2001:0:1::1", "2001::1", "2002:a00:1::"]
    names, not_names = ["example.com", "a.b.example.co.uk", "xn--bcher-kva.example", "internal.example.com"], ["localhost", "printer", "a.localhost", "db.internal", "nas.local", "x.home.arpa", "1.1.1.1", "[::1]", "", "com"]
    said = subprocess.run(["node", "--input-type=module", "-e", f"import {{isOut,isPublicAddress as p}} from {json.dumps(ROOT + '/previews.js')};console.log(JSON.stringify([{json.dumps(yes)}.filter(x=>!p(x)),{json.dumps(no)}.filter(p),{json.dumps(names)}.filter(x=>!isOut(x)),{json.dumps(not_names)}.filter(isOut)]))"], capture_output=True, text=True)
    ok("public addresses and others", said.stdout.strip() == "[[],[],[],[]]", said)

    # --- A page that behaves -----------------------------------------------------------------------------------------
    first = ada.publish("one", {"index.html": page("red", "<link rel=stylesheet href=css/s.css><script src=js/a.js></script><script src='https://cdn.example.com/lib.js'></script>"), "css/s.css": "#x{width:1200px;height:100px;background:#00f}", "js/a.js": "document.body.insertAdjacentHTML('beforeend','<div id=x></div>')"}, visibility="private")
    ok("due 30 seconds after a publish", 25 <= row("one")["preview_due_at"] - time.time() <= 31, row("one")); tick()
    ok("not before", web()["opened"] == 0 and picture(ada, "one").status == 404)
    r = ada.get("/projects/one/"); ok("the page says so", "Queued" in r.body and "Preview capture queued." in r.body and "preview-fallback" in r.body, r)
    due("one"); tick(); r = picture(ada, "one"); w = web()
    ok("a picture of a private page", r.status == 200 and r.headers["content-type"] == "image/jpeg" and color(r.raw) == "green" and color(r.raw, y=50) == "blue", (r.status, r.headers, log()))
    ok("one browser, and it is closed", (w["opened"], w["closed"], w["left"]) == (1, 1, 0), w)
    ok("only the public site was asked for anything", w["reached"] == ["https://cdn.example.com/lib.js"], w)
    p = row("one"); ok("it belongs to the version", p["preview_due_at"] == 0 and p["preview_tries"] == 0 and one("SELECT picture_key FROM versions WHERE id = ?", first["version"]) == p["preview_key"], p)
    ok("nothing counts as a view", one("SELECT COUNT(*) FROM hits") == 0)
    h = r.headers; ok("the browser has to ask every time", h["cache-control"] == "private, no-cache" and h["content-security-policy"] == "default-src 'none'" and h["x-content-type-options"] == "nosniff" and h["referrer-policy"] == "no-referrer" and not [k for k in h if k.lower().startswith("x-vpages")], h)
    r = ada.get("/projects/one/preview/", if_none_match=h["etag"]); ok("and isn't sent it twice", r.status == 304 and not r.raw, r)
    for who, name in [(bob, "someone else"), (Browser(), "nobody")]:
        for path in ["/projects/one/preview/", f"/projects/one/history/{first['version']}/picture/"]: ok(f"not for {name}: {path}", who.get(path, if_none_match=h["etag"]).status in (302, 404))
    ada.do("share", "one", email=bob.email); ok("also not for a guest, who may only see the page", picture(bob, "one").status == 404)
    ok("where Django shows them", all(f'src="/projects/one/preview/?v={p["preview_key"][-12:]}"' in ada.get(u).body for u in ["/", "/projects/one/", "/projects/one/?tab=access"]) and "/preview/" not in at("ada", "/").body)
    ok("and in History", f'/projects/one/history/{first["version"]}/picture/?v=' in ada.get("/projects/one/?tab=history").body)
    ok("nobody from outside is next", send("POST", "/_inside/preview/next", b"", {"x-vpages-inside": "1"}, f"localhost:{PORT}").status == 404)
    ok("or draws", at("ada", "/one/", x_vpages_draw=f"{p['id']}/{first['version']}").to.startswith(ORIGIN))
    used = one("SELECT SUM(bytes) FROM versions WHERE person = ?", p["person"]); ok("pictures don't count toward storage", ada.do("versions", "one")["stored"] == used, (used, ada.do("versions", "one")))

    # --- The page at the root of an address --------------------------------------------------------------------------
    ada.publish("me", {"index.html": script("fetch('/_profile.json').then(r=>r.json()).then(async p=>{const a=await fetch('/sub/x.txt'),b=await fetch('/me/sub/'),c=await fetch('/one/');document.body.style.background=p.display_name=='Ada'&&(await a.text())=='x'&&b.ok&&b.url.endsWith('/sub/')&&c.status==404?'lime':'black'})"), "sub/x.txt": "x", "sub/index.html": "sub"})
    ada.do("profile", display_name="Ada", profile_project="me"); quiet(); due("me"); tick()
    ok("drawn where it is, with its owner's profile", color(picture(ada, "me").raw) == "green", web()); web()

    # --- Pages that don't behave -------------------------------------------------------------------------------------
    bob.publish("secret", {"index.html": page("blue", "bob"), "s.txt": "bob"}, visibility="private"); bob.publish("open", {"index.html": page("blue", "bob")})
    eve.publish("mine", {"index.html": page("blue", "mine"), "s.txt": "mine"}, visibility="private"); quiet()
    E = f"https://eve.{PAGES}"
    places = [f"{TRAP}/plain", "http://localhost:8821/hit/name", "http://cdn.example.com/plain", "http://169.254.169.254/latest/meta-data/", "https://127.0.0.1:8821/hit/ip", "https://2130706433/", "https://0x7f.1/", "https://0177.0.0.1/", "https://[::1]:8821/hit/six", "https://[::ffff:127.0.0.1]/", "https://169.254.169.254/", "https://10.0.0.1/", "https://1.1.1.1/", "https://localhost:8821/hit/s", "https://localhost./", "https://a.localhost/", "https://printer/", "https://db.internal/", "https://nas.local/", "https://inner.example.com/direct", "https://loop.example.com/direct", "https://nothing.example.org/", "https://cdn.example.com/go-inside", "https://cdn.example.com/go-plain",
        f"https://bob.{PAGES}/open/", f"https://bob.{PAGES}/secret/s.txt", f"https://{PAGES}/", f"https://{PAGES}/static/0/app.css", f"http://{PAGES}/projects/mine/preview/", f"{E}/mine/s.txt", f"{E}/mine/", f"https://eve.localhost/mine/s.txt", f"https://EVE.localhost.:8820/mine/s.txt", f"{E}/reach/../mine/s.txt", f"{E}/%6dine/s.txt", f"{E}/_version/x/", f"{E}/_auth/accept?token=x"]
    reach = f"const all={json.dumps(places)};document.body.style.background='yellow';Promise.all([...all.map(u=>fetch(u).then(r=>r.ok?u:'',()=>'')),...all.map(u=>new Promise(d=>{{const i=new Image;i.onload=()=>d(u);i.onerror=()=>d('');i.src=u}}))]).then(async r=>{{r=r.filter(Boolean);const own=(await fetch('/reach/own.txt')).ok;document.body.style.background=!r.length&&own?'lime':'black'}})"
    # Chrome has its own ideas about pages that reach for this computer, so it isn't enough that nothing arrives: every
    # place where scripts run says whether it has the real thing.
    tell = "const own=()=>[/native code/.test(String(self.WebSocket))&&'WebSocket',self.WebTransport&&'WebTransport',self.WebSocketStream&&'WebSocketStream',self.RTCPeerConnection&&'RTC'].filter(Boolean).join()||true;"
    sockets = tell + "const heard=new Set,say=(k,v)=>{heard.add(v===true?k:k+'-NO-'+v);if(['page','blank','srcdoc','other site','worker','blob','nested','closed'].every(k=>heard.has(k)))document.body.style.background='lime'};setTimeout(()=>fetch('https://cdn.example.com/heard?'+[...heard]),400);onmessage=e=>say(...e.data);say('page',own());const f=document.createElement('iframe');document.body.append(f);say('blank',!/native code/.test(String(f.contentWindow.WebSocket))&&!f.contentWindow.RTCPeerConnection);" \
        + "document.body.insertAdjacentHTML('beforeend','<iframe src=\"https://cdn.example.com/sockets.html\"></iframe>');const d=document.createElement('iframe');d.srcdoc='<script src=in.js><\\/script>';document.body.append(d);const w=new Worker('w.js');w.onmessage=onmessage;const b=new Worker(URL.createObjectURL(new Blob([" + json.dumps(tell + "postMessage(['blob',own()])") + "])));b.onmessage=onmessage;" \
        + f"let n=0;const s=new WebSocket('ws://127.0.0.1:8821/hit/page');s.onerror=()=>n++;s.addEventListener('close',()=>say('closed',n==1&&s.readyState==3));"
    wild = {
        # name: (files, what the picture shows or None, tries)
        "dialogs": ({"index.html": script("alert(1);confirm(2);prompt(3);document.body.style.background='lime'")}, "green"),
        "asks-forever": ({"index.html": script("while(true)alert('no')")}, None),
        "asks-to-stay": ({"index.html": script("addEventListener('beforeunload',e=>e.preventDefault());location='https://other.example.net/'")}, None),
        "windows": ({"index.html": script(f"for(const u of ['{TRAP}/popup','https://other.example.net/','about:blank','/windows/two.html'])open(u);const w=open('');try{{w.document.write('<script>fetch(\"{TRAP}/popup-script\")<\\/script>')}}catch(e){{}};const a=document.createElement('a');a.target='_blank';for(const u of ['{TRAP}/link','/windows/two.html']){{a.href=u;a.click()}}document.body.style.background='lime'"), "two.html": script(f"fetch('{TRAP}/popup-own')")}, "green"),
        "downloads": ({"index.html": script("const a=document.createElement('a');a.href=URL.createObjectURL(new Blob(['x']));a.download='x.exe';a.click();location='x.bin';document.body.style.background='lime'"), "x.bin": "x"}, "green"),
        "leaves": ({"index.html": script("location='https://other.example.net/'")}, None),
        "leaves-by-meta": ({"index.html": "<meta http-equiv=refresh content='0;url=https://other.example.net/'>"}, None),
        "leaves-later": ({"index.html": script("setTimeout(()=>location='https://other.example.net/',500)")}, None),
        "leaves-by-form": ({"index.html": page("red", "<form method=post action='https://other.example.net/'></form><script>document.forms[0].submit()</script>")}, None),
        "leaves-in-circles": ({"index.html": script("location='https://cdn.example.com/go-inside'")}, None),
        "to-another-project": ({"index.html": script("location='/mine/'")}, None),
        "to-someone-else": ({"index.html": script(f"location='https://bob.{PAGES}/open/'")}, None),
        "to-the-dashboard": ({"index.html": script(f"location='https://{PAGES}/'")}, None),
        "to-nothing": ({"index.html": script("location='about:blank'")}, None),
        "to-its-own": ({"index.html": script("location='two/'"), "two/index.html": page("lime")}, "green"),
        "reach": ({"index.html": script(reach), "own.txt": "own"}, "green"),
        "sockets": ({"index.html": script(sockets), "in.js": tell + "parent.postMessage(['srcdoc',own()],'*')", "w.js": tell + f"postMessage(['worker',own()]);try{{new WebSocket('ws://127.0.0.1:8821/hit/worker')}}catch(e){{}};fetch('{TRAP}/worker-fetch').catch(()=>0);fetch('https://inner.example.com/worker').catch(()=>0);const n=new Worker(URL.createObjectURL(new Blob([{json.dumps(tell + "postMessage(['nested',own()])")}])));n.onmessage=e=>postMessage(e.data)"}, "green"),
        "service-worker": ({"index.html": script("try{navigator.serviceWorker.register('sw.js')}catch(e){};document.body.style.background='lime'"), "sw.js": f"fetch('{TRAP}/service-worker')"}, "green"),
        "frame": ({"index.html": page("red", "<iframe src='https://cdn.example.com/frame.html' style='width:1200px;height:750px;border:0'></iframe>")}, "blue"),
        "huge": ({"index.html": page("lime", "<div style='height:9999999px'></div>" + "<i>x</i>" * 200000)}, "green"),
        "draws-forever": ({"index.html": page("lime", "<canvas id=c></canvas><script>const g=c.getContext('2d');(function f(){g.fillRect(0,0,9,9);requestAnimationFrame(f)})();setInterval(()=>fetch('index.html'),50)</script>")}, "green"),
        "greedy": ({"index.html": script("document.body.style.background='lime';(async()=>{while(true)await Promise.all([1,2,3,4,5,6].map(n=>fetch('big.txt?'+n+Math.random()).then(r=>r.text()).catch(()=>0)))})()"), "big.txt": "x" * 5000000}, "green"),
        "loops": ({"index.html": script("while(true){}")}, None),
        "loops-later": ({"index.html": script("setTimeout(()=>{while(true){}},300)")}, None),
    }
    # Its own fault for certain, or worth another try.
    again = {"asks-forever", "loops", "loops-later"}
    made = {name: eve.publish(name, files, visibility="private") for name, (files, _) in wild.items()}
    quiet(); idp.hits.clear(); web(); shown = {}
    for name, (files, want) in wild.items():
        due(name); began = time.time(); tick(); took = time.time() - began; w = web(); shown[name] = w; p = row(name); r = picture(eve, name)
        got = color(r.raw) if r.status == 200 else None
        ok(f"{name}: {want or 'no picture'}", got == want, (got, p["preview_due_at"], w, log()[-700:]))
        ok(f"{name}: the browser is closed, in time", (w["opened"], w["closed"], w["left"]) == (1, 1, 0) and took < 45, (took, w))
        ok(f"{name}: {'tried again later' if name in again else 'and that was it'}", (p["preview_due_at"] > time.time() + 200 and p["preview_tries"] == 1) if name in again else (p["preview_due_at"] == 0 and p["preview_tries"] == 0), p)
        print(f"  {name}: {got}, {took:.1f} s")
    quiet()
    ok("nothing on this computer was reached", idp.hits == [], idp.hits)
    ok("nor another site by leaving", not [u for w in shown.values() for u in w["reached"] if "other.example" in u], shown)
    ok("nor a private address by its name, or by being sent on", {u for u in shown["reach"]["reached"]} == {"https://cdn.example.com/go-inside", "https://cdn.example.com/go-plain", "https://cdn.example.com/plain"} and not [u for w in shown.values() for u in w["reached"] if "inner" in u or "loop" in u], shown["reach"])
    ok("a frame of another site has the same limits", set(shown["frame"]["reached"]) == {"https://cdn.example.com/frame.html", "https://cdn.example.com/from-frame"}, shown["frame"]["reached"])
    ok("no views of any of it", one("SELECT COUNT(*) FROM hits") == 0)

    # --- When one is drawn ---------------------------------------------------------------------------------------------
    for i in range(10): made = ada.publish("busy", {"index.html": page("red", str(i))})
    tick(); ok("ten publishes in a row wait", web()["opened"] == 0); due("busy"); tick(); tick(); ok("and cost one browser", web()["opened"] == 1)
    ok("for the last version only", [x["id"] for x in sql("SELECT id FROM versions WHERE project = ? AND picture_key IS NOT NULL", made["id"])] == [made["version"]])
    # Every hour for two days: time goes by because what is remembered moves back.
    sql("UPDATE projects SET preview_free_at = 0"); days = [0, 0]
    for hour in range(48):
        ada.publish("busy", {"index.html": page("lime", str(hour))}); sql("UPDATE projects SET preview_due_at = 1 WHERE slug = 'busy'")
        may = row("busy")["preview_free_at"] <= time.time() + 75600
        if may: days[hour // 24] += 1; tick()
        sql("UPDATE projects SET preview_free_at = preview_free_at - 3600 WHERE slug = 'busy'")
    w = web(); print("  published every hour:", days, "pictures a day"); ok("a page published every hour gets 8 a day in the long run", w["opened"] == sum(days) and days[0] <= 16 and days[1] == 8, (days, w))
    sql("UPDATE projects SET preview_free_at = ? WHERE slug = 'busy'", int(time.time()) + 90000); ada.publish("busy", {"index.html": page("blue")}); due("busy"); tick(); ok("one that had many waits", web()["opened"] == 0)
    r = ada.get("/projects/busy/"); ok("and says why", "This page is published often" in r.body and "</svg> Refresh</button>" in r.body, r)
    keep = row("busy")["preview_key"]; ok("the last one is shown meanwhile", color(picture(ada, "busy").raw) == "green")
    form = {"origin": ORIGIN, "sec-fetch-site": "same-origin", "content-type": "application/x-www-form-urlencoded"}
    press = lambda who, slug, **h: who.go("POST", f"/projects/{slug}/preview/refresh/", "", {**form, **h})
    r = press(ada, "busy"); said = ada.get(r.to); ok("Refresh takes one anyway", r.status == 302 and r.to == "/projects/busy/" and "Preview refresh queued." in said.body and "</svg> Queued</button>" in said.body, (r, said))
    tick(); ok("with the next run", web()["opened"] == 1 and color(picture(ada, "busy").raw) == "blue" and row("busy")["preview_key"] != keep)
    ok("not for someone else's page, or from another site", press(bob, "busy").status == 404 and press(ada, "busy", origin="https://evil.example").status == 403 and press(Browser(), "busy").to == "/" and row("busy")["preview_due_at"] == 0)
    sql("UPDATE people SET refresh_free_at = 0"); press(ada, "busy"); press(ada, "busy"); ok("pressed twice is once", 170 <= one("SELECT refresh_free_at FROM people WHERE handle = 'ada'") - time.time() <= 181)
    for _ in range(19): quiet(); press(ada, "busy")
    quiet(); r = press(ada, "busy"); ok("20 at once and no more", "That&#39;s a lot of screenshots at once." in ada.get(r.to).body.replace("&#x27;", "&#39;") and row("busy")["preview_due_at"] == 0, ada.get("/projects/busy/"))
    sql("UPDATE people SET refresh_free_at = 0"); sql("UPDATE projects SET preview_free_at = 0")

    # --- Two at once, and what goes wrong ------------------------------------------------------------------------------
    for i in range(6): ada.publish(f"q{i}", {"index.html": page("lime", str(i))})
    quiet(); web(); due("q0"); together([tick] * 6); ok("six runs at once draw it once", web()["opened"] == 1)
    due(*[f"q{i}" for i in range(6)]); tick(); ok("four in a run", web()["opened"] == 4); together([tick] * 3); w = web(); ok("the others next, each once", w["opened"] == 2 and w["left"] == 0 and all(row(f"q{i}")["preview_due_at"] == 0 for i in range(6)), w)
    slow = ada.publish("slow", {"index.html": script("setInterval(()=>fetch('index.html'),50)", "red")}); quiet(); due("slow")
    t = threading.Thread(target=tick); t.start(); time.sleep(5); newer = ada.publish("slow", {"index.html": page("lime")}); t.join()
    p = row("slow"); ok("a publish while it is drawn", p["preview_due_at"] > 0 and one("SELECT picture_key FROM versions WHERE id = ?", slow["version"]) == p["preview_key"] is None or one("SELECT picture_key FROM versions WHERE id = ?", slow["version"]) and not one("SELECT picture_key FROM versions WHERE id = ?", newer["version"]) and p["preview_due_at"] > 0, p)
    ok("the picture is of the version it was begun with", color(picture(ada, "slow", slow["version"]).raw) == "red")
    due("slow"); tick(); ok("and the new one gets its own", color(picture(ada, "slow").raw) == "green" and color(picture(ada, "slow", slow["version"]).raw) == "red"); web()
    keep = row("slow")["preview_key"]; web("busy"); due("slow"); free = row("slow")["preview_free_at"]; tick(); p = row("slow"); w = web(""); ok("no browser to be had: later, and it doesn't count", w["opened"] == 0 and p["preview_tries"] == 0 and 200 < p["preview_due_at"] - time.time() < 301 and abs(p["preview_free_at"] - max(free, time.time())) < 5, (p, w))
    quiet(); sweep_previews(); ok("nothing is left of a try without a picture", {r["key"] for r in sql("SELECT key FROM objects WHERE key LIKE 'previews/%'")} == {k for k in bucket() if k.startswith("previews/")})
    quiet(); web("die"); waits = []
    for n in range(3):
        due("slow"); sql("UPDATE projects SET preview_tries = ? WHERE slug = 'slow'", n); tick(); p = row("slow"); waits.append(round((p["preview_due_at"] - time.time()) / 60) if p["preview_due_at"] else 0)
    w = web(""); ok("three tries, further and further apart", waits == [5, 20, 0], (waits, p)); ok("closed all the same", w["opened"] == 3 and w["closed"] == 3 and w["left"] == 0, w); ok("the last picture stays", row("slow")["preview_key"] == keep and picture(ada, "slow").status == 200)
    sql("UPDATE projects SET preview_due_at = 1, preview_tries = 0 WHERE slug = 'slow'"); sql("UPDATE projects SET preview_tries = 3 WHERE slug = 'slow'"); tick(); ok("a run that was stopped at the last try", row("slow")["preview_due_at"] == 0 and web()["opened"] == 0, row("slow"))
    # Nobody closes this one.
    c = http.client.HTTPConnection("127.0.0.1", 8822); c.request("POST", "/v1/devtools/browser?keep_alive=2000"); c.getresponse().read(); left = web()["left"]; time.sleep(4); ok("the stand-in closes a forgotten browser, as Browser Run does", left == 1 and web()["left"] == 0)

    # --- Versions ------------------------------------------------------------------------------------------------------
    v1 = ada.publish("past", {"index.html": page("red")}); due("past"); tick(); v2 = ada.publish("past", {"index.html": page("lime")})
    ok("the last one is shown while the next is pending", color(picture(ada, "past").raw) == "red" and picture(ada, "past", v2["version"]).status == 404); due("past"); tick()
    ok("each version as it looked", color(picture(ada, "past", v1["version"]).raw) == "red" and color(picture(ada, "past", v2["version"]).raw) == "green" and color(picture(ada, "past").raw) == "green")
    ok("only under its own project", ada.get(f"/projects/one/history/{v1['version']}/picture/").status == 404); web()
    back = ada.do("restore", "past", version=v1["version"]); p = row("past"); tick(); ok("a restored one needs no browser", p["preview_due_at"] == 0 and p["preview_key"] == one("SELECT picture_key FROM versions WHERE id = ?", v1["version"]) and color(picture(ada, "past").raw) == "red" and picture(ada, "past", back["version"]).status == 200 and web()["opened"] == 0, p)
    ada.do("undo", "past", version=back["version"]); p = row("past"); ok("nor does taking that back", p["preview_due_at"] == 0 and color(picture(ada, "past").raw) == "green", p)
    sql("UPDATE versions SET picture_key = NULL WHERE id = ?", v1["version"]); back = ada.do("restore", "past", version=v1["version"]); ok("one that never had any does", row("past")["preview_due_at"] > 0); due("past"); tick(); ok("and gets it", color(picture(ada, "past", back["version"]).raw) == "red")
    old = row("past")["preview_key"]; press(ada, "past"); tick(); p = row("past"); ok("a new picture replaces the version's", p["preview_key"] != old and one("SELECT picture_key FROM versions WHERE id = ?", back["version"]) == p["preview_key"])
    # Clearing away.
    quiet(); sweep_previews()
    inuse = {r["k"] for r in sql("SELECT picture_key AS k FROM versions WHERE picture_key IS NOT NULL UNION SELECT preview_key FROM projects WHERE preview_key IS NOT NULL")}
    ok("a replaced one goes away, the others stay", old not in bucket() and {k for k in bucket() if k.startswith("previews/")} == inuse and {r["key"] for r in sql("SELECT key FROM objects WHERE key LIKE 'previews/%'")} == inuse, (len(inuse), bucket() ^ inuse))
    back = ada.do("restore", "past", version=v2["version"]); shared = one("SELECT picture_key FROM versions WHERE id = ?", v2["version"])
    for i in range(6): ada.publish("past", {"index.html": page("blue", str(i))})
    sql("UPDATE versions SET dropped_at = 1 WHERE dropped_at > 0"); quiet(); tick(); sweep_previews()
    ok("the shown one outlives its version", row("past")["preview_key"] == shared and shared in bucket() and color(picture(ada, "past").raw) == "green" and not sql("SELECT 1 FROM versions WHERE picture_key = ?", shared))
    ada.do("delete", "past", token=ada.do("delete_token", "past")); sweep_previews(); ok("and goes with the project", shared not in bucket())
    doomed = ada.publish("doomed", {"index.html": script("setInterval(()=>fetch('index.html'),50)")}); quiet(); due("doomed"); before = set(bucket()); t = threading.Thread(target=tick); t.start(); time.sleep(4); ada.do("delete", "doomed", token=ada.do("delete_token", "doomed")); t.join(); sweep_previews()
    ok("deleted while it was drawn", not {k for k in bucket() if k.startswith("previews/")} - before and web()["left"] == 0)
    ok("still no views", one("SELECT COUNT(*) FROM hits") == 0)
    ok("no errors of ours", "Internal Server Error" not in open(f"{STATE}/log").read() and "timer's work" not in open(f"{STATE}/log").read())
finally:
    stop(); stop_chrome(); idp.close(); chrome_here.close(); play.stop()
    shutil.rmtree(STATE, ignore_errors=True) if not failed else print("left for a look:", STATE)
print(f"{passed} passed, {len(failed)} failed")
sys.exit(1 if failed else 0)
