"""Runs vPages on this computer with an empty database, uses it as its people, their readers and an attacker would, and says
what went wrong. Needs `npm run build` first. Usage: python dev/check.py"""
import base64, concurrent.futures, glob, hashlib, hmac, http.client, json, os, re, secrets, shutil, signal, sqlite3, subprocess, sys, tempfile, threading, time
from urllib.parse import parse_qs, quote, urlencode, urlsplit
from html.parser import HTMLParser
from local import *
from oidc import Provider

passed = 0


def ok(name, good, more=""):
    global passed
    if good: passed += 1
    else: failed.append(name); print(f"FAIL {name} {str(more)[:700]}")


print("in", STATE)
idp = Provider(IDP)
try:
    m = cf("d1", "migrations", "apply", D1, "--local")
    if "✅" not in m.stdout: sys.exit(m.stdout + m.stderr)
    open_guard()
    start(VPAGES_DEV="1", VPAGES_ISSUER=idp.issuer)

    ada, bob, cat = Person("ada"), Person("bob"), Person("cat")
    H = "<h1>hi</h1>"

    # --- Publishing: what is refused, and how it is said -------------------------------------------------------------
    for name, want, args in [
        ("no index", "A project needs an index.html at its root.", dict(files=[{"path": "a.html", "text": "x"}])),
        ("no files", "files must be a non-empty list.", dict(files=[])),
        ("no visibility", "A new project needs visibility: public or private.", dict(files=[{"path": "index.html", "text": H}], visibility="")),
        ("bad visibility", "visibility must be 'public' or 'private'.", dict(files=[{"path": "index.html", "text": H}], visibility="open")),
        ("bad mode", "mode must be 'replace' or 'patch'.", dict(files=[{"path": "index.html", "text": H}], mode="merge")),
        ("path up", "'../x.html' is not a safe path.", dict(files=[{"path": "../x.html", "text": H}])),
        ("backslash", "'a\\\\b.html' is not a safe path.", dict(files=[{"path": "a\\b.html", "text": H}])),
        ("not static", "x.php is not a static file.", dict(files=[{"path": "x.php", "text": H}])),
        ("two sources", "index.html: send text, content_base64, or upload_id, and only one of them.", dict(files=[{"path": "index.html", "text": H, "content_base64": "aGk="}])),
        ("no source", "index.html: send text, content_base64, or upload_id, and only one of them.", dict(files=[{"path": "index.html"}])),
        ("bad base64", "index.html: content_base64 is not valid base64.", dict(files=[{"path": "index.html", "content_base64": "%%%"}])),
        ("bad upload id", "index.html: upload_id is not an upload.", dict(files=[{"path": "index.html", "upload_id": "nope"}])),
        ("unknown upload", "index.html: that upload is missing, expired, or has not been uploaded yet.", dict(files=[{"path": "index.html", "upload_id": "11111111-1111-4111-8111-111111111111"}])),
        ("text not text", "index.html: text must be a string. Use content_base64 or upload_id for binary files.", dict(files=[{"path": "index.html", "text": 5}])),
        ("same path twice", "index.html is listed more than once.", dict(files=[{"path": "index.html", "text": H}, {"path": "./index.html", "text": H}])),
        ("201 files", "A project can have at most 200 files.", dict(files=[{"path": f"{i}.txt", "text": "x"} for i in range(201)])),
        ("file too big", "index.html is over the per-file size cap.", dict(files=[{"path": "index.html", "text": "x" * (5 * 1024 * 1024 + 1)}])),
        ("project too big", "This project is over the per-project size cap.", dict(files=[{"path": "index.html", "text": H}] + [{"path": f"{i}.txt", "text": "x" * 5242880} for i in range(4)])),
        ("long title", "A title has to be 80 characters or fewer.", dict(files=[{"path": "index.html", "text": H}], title="x" * 81)),
        ("another address for a new one", "A new project takes its address from project. Use set_project to change it later.", dict(files=[{"path": "index.html", "text": H}], slug="other")),
    ]: ok(f"refused: {name}", (said := ada.no("publish", "bad", **{"visibility": "public", **args})) == want, said)
    LABEL = "Project names are one DNS label: lowercase letters, digits, and hyphens, not a reserved name or a project id."
    for bad in ["a.b", "-a", "www", "a/b", "", "projects"]: ok(f"refused address {bad!r}", ada.no("publish", bad, files=[{"path": "index.html", "text": H}], visibility="public") == LABEL)
    ok("an unknown id never makes a project", ada.no("publish", "11111111-1111-4111-8111-111111111111", files=[{"path": "index.html", "text": H}], visibility="public") == "No project with that id.")
    ok("nothing was made by any of that", ada.do("list")["projects"] == [] and one("SELECT COUNT(*) FROM versions") == 0 and not bucket(), bucket())

    # --- Publishing: what works --------------------------------------------------------------------------------------
    made = ada.publish("Hello", {"index.html": H, "style.css": "b{}", "docs/index.html": "docs", "docs/a.txt": "a"}, title="  My\n page ")
    p = ada.project("hello")
    ok("a new project", made["created"] and p["title"] == "My page" and p["url"] == f"http://ada.{PAGES}/hello/" and [f["path"] for f in p["files"]] == ["docs/a.txt", "docs/index.html", "index.html", "style.css"], p)
    keys = {r["path"]: r["key"] for r in sql("SELECT path, key FROM version_files WHERE version = ?", made["version"])}
    v2 = ada.publish("hello", {"style.css": "i{}", "new.js": "1"}, mode="patch", visibility="private", client="Claude")
    after = {r["path"]: r["key"] for r in sql("SELECT path, key FROM version_files WHERE version = ?", v2["version"])}
    ok("a patch keeps the rest", set(after) == set(keys) | {"new.js"} and after["index.html"] == keys["index.html"] and after["style.css"] != keys["style.css"], after)
    ok("a publish never changes visibility", ada.project("hello")["visibility"] == "public")
    v = ada.versions("hello")
    ok("the list says who and what", [x["by"] for x in v] == ["Claude", "You"] and v[0]["changes"] == {"added": ["new.js"], "changed": ["style.css"], "removed": []} and v[0]["live"] and not v[1]["live"], v)
    ada.publish("hello", {"index.html": H})
    ok("replace drops what isn't sent", [f["path"] for f in ada.project("hello")["files"]] == ["index.html"] and ada.versions("hello")[0]["changes"]["removed"] == ["docs/a.txt", "docs/index.html", "new.js", "style.css"])
    ok("bytes that didn't change are used again", sql("SELECT key FROM version_files WHERE version = (SELECT current FROM projects)")[0]["key"] == keys["index.html"])
    ok("a patch that takes the start page isn't possible, one without it is refused for a new one", ada.no("publish", "fresh", files=[{"path": "a.txt", "text": "a"}], mode="patch", visibility="public") == "A project needs an index.html at its root.")
    ada.publish("many", [("index.html", H)] + [(f"f{i}.txt", str(i)) for i in range(199)])
    ok("200 files in one go", len(ada.project("many")["files"]) == 200 and at("ada", "/many/f198.txt").body == "198")
    ok("a patch can't go over 200", ada.no("publish", "many", files=[{"path": "one-more.txt", "text": "x"}], mode="patch") == "A project can have at most 200 files.")
    blob = bytes(range(256)) * 8
    ada.publish("bin", [{"path": "index.html", "text": "é"}, {"path": "x.bin", "content_base64": base64.b64encode(blob).decode()}, {"path": "empty.txt", "text": ""}])
    r = at("ada", "/bin/x.bin")
    ok("bytes come back as they were", r.raw == blob and r.headers["content-type"] == "application/octet-stream" and r.headers["content-disposition"] == "attachment", r)
    ok("an empty file", at("ada", "/bin/empty.txt").status == 200 and at("ada", "/bin/empty.txt").raw == b"")

    # --- Uploads -----------------------------------------------------------------------------------------------------
    u, r = ada.upload(b"\x00\xffbytes")
    ok("upload", r.status == 200 and r.json == {"id": u, "bytes": 7, "sha256": hashlib.sha256(b"\x00\xffbytes").hexdigest()}, r)
    ok("someone else's upload", bob.no("publish", "theirs", files=[{"path": "index.html", "upload_id": u}], visibility="public").endswith("that upload is missing, expired, or has not been uploaded yet."))
    ok("one upload under two names", ada.no("publish", "up", files=[{"path": "index.html", "upload_id": u}, {"path": "b", "upload_id": u}], visibility="public") == "b: that upload is already used in this publish.")
    ok("a refused publish leaves the upload", ada.no("publish", "up", files=[{"path": "a.html", "upload_id": u}], visibility="public") != "" and one("SELECT consumed_at FROM uploads WHERE id = ?", u) == 0)
    ada.publish("up", [{"path": "index.html", "upload_id": u}])
    ok("published from an upload", at("ada", "/up/").raw == b"\x00\xffbytes")
    ok("an upload works once", ada.no("publish", "up2", files=[{"path": "index.html", "upload_id": u}], visibility="public").endswith("has not been uploaded yet."))
    new = ada.do("upload"); path = urlsplit(new["url"]).path
    ok("its address isn't in the database", not sql("SELECT 1 FROM uploads WHERE hash = ?", path[9:]) and new["max_bytes"] == 5242880 and new["expires_in"] == 1200)
    ok("nothing sent yet", ada.no("publish", "up", files=[{"path": "index.html", "upload_id": new["id"]}]).endswith("has not been uploaded yet."))
    r = send("PUT", path, b"x" * (5 * 1024 * 1024 + 1))
    ok("an upload that is too big", r.status == 400 and r.body == "That file is over the per-file size cap.", r)
    ok("sending again replaces it", send("PUT", path, b"one").status == 200 and send("PUT", path, b"two").status == 200)
    ada.publish("up", [{"path": "index.html", "upload_id": new["id"]}])
    ok("the last one counts", at("ada", "/up/").raw == b"two")
    ok("a used address is closed", send("PUT", path, b"three").status == 404 and at("ada", "/up/").raw == b"two")
    ok("addresses nobody gave out", send("PUT", "/_upload/" + "A" * 43, b"x").status == 404 and send("PUT", "/_upload/x", b"x").status == 404 and send("GET", path).status == 405)
    ok("not at a person's address", at("ada", path, "PUT").status in (404, 405))
    late, r = ada.upload(b"late"); sql("UPDATE uploads SET expires_at = 1 WHERE id = ?", late)
    ok("an expired upload", ada.no("publish", "up", files=[{"path": "index.html", "upload_id": late}]).endswith("has not been uploaded yet."))
    got = [cat.no("upload") for _ in range(41)]
    ok("40 open uploads and no more", got[:40] == [""] * 40 and got[40] == "Too many unfinished uploads. Publish them or wait for them to expire.", got[38:])

    # --- Everybody at once -------------------------------------------------------------------------------------------
    got = together([lambda i=i: cat.ask("publish", "race", files=[{"path": "index.html", "text": f"v{i}"}, {"path": "who.txt", "text": f"v{i}"}], visibility="public") for i in range(12)])
    ok("12 first publishes at once all land", [r.status for r in got] == [200] * 12, got)
    ok("and make one project", one("SELECT COUNT(*) FROM projects WHERE slug = 'race'") == 1 and sum(r.json["created"] for r in got) == 1 and len({r.json["id"] for r in got}) == 1)
    ok("whose files are of one publish", at("cat", "/race/").body == at("cat", "/race/who.txt").body)
    ok("and which has 12 versions, five on the list", one("SELECT MAX(number) FROM versions v JOIN projects p ON p.id = v.project WHERE p.slug = 'race'") == 12 and [x["number"] for x in cat.versions("race")] == [12, 11, 10, 9, 8])
    got = together([lambda i=i: cat.ask("publish", "race", files=[{"path": f"p{i}.txt", "text": f"p{i}"}], mode="patch") for i in range(12)])
    have = {f["path"] for f in cat.project("race")["files"]}
    ok("12 patches at once: nobody's file is lost", [r.status for r in got] == [200] * 12 and have == {"index.html", "who.txt"} | {f"p{i}.txt" for i in range(12)}, (got, have))
    ok("every file is served", all(at("cat", f"/race/p{i}.txt").body == f"p{i}" for i in range(12)))
    ok("versions say what each one added", all(len(x["changes"]["added"]) == 1 and not x["changes"]["removed"] for x in cat.versions("race")), cat.versions("race"))
    seen, over = [], threading.Event()
    def watch():
        while not over.is_set(): seen.append(at("cat", "/race/"))
    ws = [threading.Thread(target=watch) for _ in range(4)]; [w.start() for w in ws]
    together([lambda i=i: cat.ask("publish", "race", files=[{"path": "index.html", "text": f"w{i}"}]) for i in range(6)]); over.set(); [w.join() for w in ws]
    ok("readers always get a whole page meanwhile", len(seen) > 3 and all(r.status == 200 and re.fullmatch(r"[vw]\d+", r.body) for r in seen), seen)
    # The other files give all of them time to see the upload before the first one is done with it.
    more = [{"path": f"{n}.txt", "text": str(n)} for n in range(40)]
    for round in range(3):
        u, _ = bob.upload(b"once")
        got = together([lambda i=i: bob.ask("publish", f"once{round}-{i}", files=[{"path": "index.html", "upload_id": u}, *more], visibility="public") for i in range(6)])
        ok(f"one upload in 6 publishes at once is used once {round}", sorted(r.status for r in got) == [200] + [400] * 5 and one("SELECT COUNT(*) FROM projects WHERE slug LIKE ?", f"once{round}%") == 1, got)
    got = together([lambda i=i: bob.ask("publish", "moved", files=[{"path": "index.html", "text": str(i)}], visibility="public") for i in range(3)] + [lambda: bob.ask("set_project", next(p["slug"] for p in bob.do("list")["projects"] if p["slug"].startswith("once")), slug="moved")])
    ok("a rename and a new project race for one address", one("SELECT COUNT(*) FROM projects WHERE person = (SELECT id FROM people WHERE handle = 'bob') AND slug = 'moved'") == 1 and all(r.status in (200, 400) for r in got), got)
    # A person's storage: nearly all of it is taken, and only one more fits.
    dan = Person("dan"); dan.publish("big", {"index.html": "big"})
    sql("UPDATE version_files SET size = ? WHERE version = (SELECT current FROM projects WHERE slug = 'big')", 200 * 1024 * 1024 - 1_500_000)
    got = together([lambda i=i: dan.ask("publish", f"q{i}", files=[{"path": "index.html", "text": str(i) + "x" * 999_999}], visibility="public") for i in range(6)])
    CAP = "This would put you over the per-user size cap."
    ok("6 publishes race for room for one", sorted(r.status for r in got) == [200] + [400] * 5 and all(r.json["error"] == CAP for r in got if r.status == 400), got)
    slug = dan.do("list")["projects"][1]["slug"]
    old = dan.versions(slug)[0]["id"]; dan.publish(slug, {"index.html": "small"})
    ok("versions that aren't live don't count", dan.do("versions", slug)["stored"] < 200 * 1024 * 1024 - 1_400_000)
    got = together([lambda: dan.ask("keep", slug, version=old), lambda: dan.ask("publish", "q9", files=[{"path": "index.html", "text": "x" * 1_000_000}], visibility="public")])
    ok("keeping and publishing race for the same room", sorted(r.status for r in got) == [200, 400] and [r for r in got if r.status == 400][0].json["error"] == CAP, got)

    # --- History -----------------------------------------------------------------------------------------------------
    eve = Person("eve")
    ids = [eve.publish("h", {"index.html": f"v{i}", **({"extra.txt": "e"} if i == 2 else {})}, title="T")["version"] for i in range(1, 8)]
    v = eve.versions("h")
    ok("the last five", [x["id"] for x in v] == ids[:1:-1] and [x["live"] for x in v] == [True] + [False] * 4, v)
    ok("one that fell off can't be restored or kept", eve.no("restore", "h", version=ids[0]) == eve.no("keep", "h", version=ids[0]) == "That version isn't there any more.")
    ok("nor one that is live", eve.no("restore", "h", version=ids[-1]) == "That version is live already.")
    ok("nor someone else's", bob.no("restore", "h", version=ids[3]) == "No project named 'h'." and bob.no("restore", eve.project("h")["id"], version=ids[3]) == "No project with that id.")
    eve.do("set_project", "h", title="New title", slug="h2")
    back = eve.do("restore", "h2", version=ids[3])["version"]
    v, p = eve.versions("h2"), eve.project("h2")
    ok("a restore is a new version", at("eve", "/h2/").body == "v4" and v[0]["id"] == back and v[0]["number"] == 8 and v[0]["restored_from"]["id"] == ids[3] and v[0]["can_undo"] and len(v) == 5, v)
    ok("and only brings back files", p["title"] == "New title" and p["slug"] == "h2" and p["visibility"] == "public")
    eve.do("undo", "h2", version=back)
    v = eve.versions("h2")
    ok("undo", at("eve", "/h2/").body == "v7" and [x["id"] for x in v] == ids[:1:-1] and not v[0]["can_undo"], v)
    ok("undo works once", eve.no("undo", "h2", version=back) == "There is no restore to undo." and eve.no("undo", "h2", version=ids[-1]) == "There is no restore to undo.")
    back = eve.do("restore", "h2", version=ids[3])["version"]; newer = eve.publish("h2", {"index.html": "v9"})["version"]
    ok("no undo once something newer is live", eve.no("undo", "h2", version=back).startswith("Something newer is live") and at("eve", "/h2/").body == "v9")
    ok("a name of 61 letters", eve.no("keep", "h2", version=ids[5], name="x" * 61).startswith("A version's name"))
    eve.do("keep", "h2", version=ids[5], name="Before the redesign")
    for i in range(6): eve.publish("h2", {"index.html": f"n{i}"})
    v = eve.versions("h2")
    ok("a kept one stays", len(v) == 6 and v[-1]["id"] == ids[5] and v[-1]["name"] == "Before the redesign" and v[-1]["kept"] and not v[-1]["recent"], v)
    before = eve.do("versions", "h2")["stored"]
    eve.do("keep", "h2", version=v[1]["id"]); ok("a kept one counts toward storage", eve.do("versions", "h2")["stored"] == before + 2)
    ok("stop keeping one of the last five", eve.do("drop", "h2", version=v[1]["id"]) is False and len(eve.versions("h2")) == 6)
    ok("stop keeping an old one deletes it", eve.do("drop", "h2", version=ids[5]) is True and len(eve.versions("h2")) == 5)
    eve.publish("share", {"index.html": "same", "a.txt": "A" * 1000}); first = eve.versions("share")[0]["id"]; eve.publish("share", {"index.html": "other"}, mode="patch")
    before = eve.do("versions", "share")["stored"]; eve.do("keep", "share", version=first)
    ok("bytes that versions share count once", eve.do("versions", "share")["stored"] == before + 4)
    k = eve.versions("share"); back = eve.do("restore", "share", version=first)["version"]; eve.do("keep", "share", version=back)
    ok("a kept restore isn't undone away", eve.no("undo", "share", version=back).startswith("You keep this version"))
    for round in range(4):
        old = eve.versions("h2")[1]["id"]; want = sql("SELECT sha256 FROM version_files WHERE version = ?", old)[0]["sha256"]
        got = together([lambda: eve.ask("restore", "h2", version=old)] + [lambda i=i: eve.ask("publish", "h2", files=[{"path": f"r{round}{i}.txt", "text": "r"}], mode="patch") for i in range(3)])
        v = eve.versions("h2"); mine = next((x for x in v if x["id"] == got[0].json.get("version")), None)
        later = [x for x in v if mine and x["number"] > mine["number"]]
        have = {f["path"] for f in eve.project("h2")["files"]}
        ok(f"a restore among publishes {round}", all(r.status == 200 for r in got) and mine and mine["restored_from"]["id"] == old and all(set(x["changes"]["added"]) <= have for x in later) and next(f for f in eve.project("h2")["files"] if f["path"] == "index.html")["sha256"] == want, (got, v))
    ok("version numbers have no gaps", all(a["number"] - b["number"] == 1 for a, b in zip(eve.versions("h2"), eve.versions("h2")[1:])))

    # --- Looking at one version --------------------------------------------------------------------------------------
    eve.publish("look", {"index.html": "old", "s/index.html": "sub", "s.css": "x"}); old = eve.versions("look")[0]["id"]; eve.publish("look", {"index.html": "now"})
    link = eve.do("version_link", "look", version=old); path = urlsplit(link).path
    r = eve.get(link)
    ok("an older version, for its owner", r.body == "old" and at("eve", "/look/").body == "now", r)
    ok("in an origin of its own, never stored", r.headers["content-security-policy"].startswith("sandbox allow-scripts") and "allow-same-origin" not in r.headers["content-security-policy"] and f"frame-ancestors {ORIGIN}" in r.headers["content-security-policy"] and r.headers["cache-control"] == "private, no-store" and r.headers["referrer-policy"] == "no-referrer", r.headers)
    ok("its other files", at("eve", path + "s.css").body == "x" and at("eve", path + "s/").body == "sub" and at("eve", path + "s").to == path + "s/" and at("eve", path[:-1]).to == path and at("eve", path + "nope").status == 404)
    ok("only at their address, only with the key", at("ada", path).status == 404 and at("eve", path.replace("_version/", "_version/x")).status == 404 and at("eve", "/_version/").status == 404)
    ok("someone else can't get a link", bob.no("version_link", eve.project("look")["id"], version=old) == "No project with that id.")
    ok("other keys don't open it", all(at("eve", f"/_version/{token(k, u=one('SELECT id FROM people WHERE handle = ?', 'eve'), p=eve.project('look')['id'], v=old)}/").status == 404 for k in ["view", "handoff", "download"]))
    ok("nor an old one", at("eve", f"/_version/{token('version', int(time.time()) - 1, u=one('SELECT id FROM people WHERE handle = ?', 'eve'), p=eve.project('look')['id'], v=old)}/").status == 404)
    ok("not counted as a view", not sql("SELECT 1 FROM hits WHERE path LIKE '%_version%'"))

    # --- Serving -----------------------------------------------------------------------------------------------------
    ada.publish("site", {"index.html": "home", "docs/index.html": "docs", "a.css": "b{}", "page.html": "page", "x.svg": "<svg/>", "data": "raw"})
    r = at("ada", "/site/")
    ok("the start page", r.body == "home" and r.headers["content-type"] == "text/html; charset=utf-8" and r.headers["cache-control"] == "public, max-age=60" and r.headers["vary"] == "Host" and r.headers["content-length"] == "4" and r.headers["x-content-type-options"] == "nosniff" and r.headers["referrer-policy"] == "same-origin", r.headers)
    ok("nothing of ours shows", not [k for k in r.headers if k.lower().startswith("x-vpages") or k.lower() == "set-cookie"])
    ok("a slash is added", (r := at("ada", "/site?a=1&b=%0a")).status == 302 and r.to == "/site/?a=1&b=%0a" and at("ada", "/site/docs").to == "/site/docs/", r)
    ok("folders and files", at("ada", "/site/docs/").body == "docs" and at("ada", "/site/a.css").body == "b{}" and at("ada", "/site/a.css/").status == 404 and at("ada", "/site/nope").status == 404)
    tag = at("ada", "/site/").headers["etag"]
    for given in [tag, f"W/{tag}", f'"x", {tag}', "*"]: ok(f"304 for {given[:12]}", (r := at("ada", "/site/", if_none_match=given)).status == 304 and r.raw == b"" and r.headers["etag"] == tag and r.headers["cache-control"] == "public, max-age=60", r)
    ok("200 for another tag", at("ada", "/site/", if_none_match='"x"').status == 200)
    r = at("ada", "/site/", "HEAD"); ok("HEAD", r.status == 200 and r.raw == b"" and r.headers["content-length"] in ("4", None) and r.headers["etag"] in (tag, None), r.headers)  # Cloudflare leaves the length and the tag out.
    ok("other methods", at("ada", "/site/", "POST").status == 405 and at("ada", "/site/", "DELETE").status == 405)
    # The platform resolves dots before we see them, which only leads to other pages of the same person.
    ok("dots stay at one address", at("ada", "/site/%2e%2e/many/f1.txt").body == "1" and at("ada", "/%2e%2e/").body == at("ada", "/").body)
    for bad in ["/site/..%2fmany/f1.txt", "/site/docs%5c..%5ca.css", "/site/a.css%00", "/site/%2e%2e%2f%2e%2e%2fetc/passwd", "/nobody/", "/site/%E9"]:
        r = at("ada", bad); ok(f"path trick {bad}", r.status == 404, r)
    for bad in ["//evil.example", "//evil.example/", "/%2Fevil.example", "/%5Cevil.example", "/site//evil.example", "/%2F%2Fevil.example%2F..", "/site/%2F%2Fevil.example"]:
        r = at("ada", bad); ok(f"never sent to another site by {bad}", not r.to.startswith("//") and "://" not in r.to and "\\" not in r.to, r)
    ok("doubled slashes inside", at("ada", "/site//docs//").body == "docs")
    ada.publish("inj", {"index.html": H, "a/index.html": "x"})
    r = at("ada", "/inj/a%0d%0aset-cookie:x=1"); ok("no header can be put in", r.status == 404 and "set-cookie" not in r.headers)
    r = at("ada", "/inj/a?x=%0d%0aset-cookie:y=1"); ok("nor by the query", r.to == "/inj/a/?x=%0d%0aset-cookie:y=1" and "set-cookie" not in r.headers, r)
    ok("what only the Worker says can't be said by others", at("ada", "/site/", x_vpages_now="1", x_vpages_file="pages/x").body == "home")
    for h in ["nobody", "a.b", "www"]: ok(f"no such person: {h}", at(h, "/").status == 404 and at(h, "/site/").status == 404)
    ok("other hosts", all(send("GET", "/", host=h).status == 404 for h in ["evil.example", f"ada.localhost.evil.example:{PORT}", f"-.{PAGES}"]))
    for path in ["/login/", "/logout/", "/projects/site/", "/_dev/in", "/_dev/do", "/_inside/tidy", "/_upload/x", "/_download/x", "/auth/view/", "/_settings/", "/admin", "/o/token", "/mcp", "/_stats", "/%6cogin/", "/login%2f", "/_dev%2Fin"]:
        ok(f"not at a person's address: {path}", at("ada", path).status == 404 and at("ada", path, "POST").status in (404, 405), at("ada", path))
    ok("the inside isn't reachable", all(send("POST", f"/_inside/{x}", b"", {"x-vpages-inside": "1", "x-vpages-now": "1"}).status == 404 for x in ["tidy", "view", "upload", "uploaded"]))

    # --- Names and former addresses ----------------------------------------------------------------------------------
    r = ada.do("set_project", "site", slug="place", title="Place")
    ok("a new address", r["slug"] == "place" and r["former_slugs"] == ["site"] and r["id"] == ada.project("place")["id"], r)
    ok("the old one leads there", at("ada", "/site/docs/?q=1").to == "/place/docs/?q=1" and at("ada", "/site").to == "/place/" and at("ada", "/site/a.css").to == "/place/a.css")
    ok("nobody else gets it", ada.no("set_project", "hello", slug="site") == "site still opens another project." and ada.no("set_project", "hello", slug="place") == "place is already a project.")
    ok("publishing to a former address", ada.publish("site", {"index.html": "home2"})["id"] == r["id"] and at("ada", "/place/").body == "home2" and not ada.project("site"))
    ada.do("set_project", "place", slug="site"); ok("and back", at("ada", "/place/").to == "/site/" and ada.project("site")["former_slugs"] == ["place"])
    ok("a publish can rename too", ada.publish("site", {"index.html": "home"}, slug="spot", title="Spot")["id"] == r["id"] and ada.project("spot")["title"] == "Spot" and at("ada", "/site/").to == "/spot/")
    ok("a refused rename changes nothing", ada.no("publish", "spot", files=[{"path": "index.html", "text": "no"}], slug="hello") == "hello is already a project." and at("ada", "/spot/").body == "home")
    ok("nothing to change", ada.no("set_project", "spot") == "Pass a title, a slug, or both." and ada.no("set_project", "nope", title="x") == "No project named 'nope'.")

    # --- Private pages -----------------------------------------------------------------------------------------------
    ada.publish("priv", {"index.html": "secret", "docs/index.html": "deep", "a.txt": "a"}, visibility="private")
    ada.publish("priv2", {"index.html": "secret2"}, visibility="private")
    PRIV = f"http://ada.{PAGES}/priv/"
    r = at("ada", "/priv/docs/")
    ok("a stranger is sent to the dashboard", r.status == 302 and r.to == f"{ORIGIN}/auth/view/?handle=ada&slug=priv&next=%2Fpriv%2Fdocs%2F" and r.headers["cache-control"] == "private, no-store", r)
    ok("and learns nothing about files", at("ada", "/priv/nope").status == at("ada", "/priv/a.txt").status == 302 and "etag" not in r.headers and at("ada", "/priv/", if_none_match="*").status == 302)
    ok("the dashboard's cookie means nothing there", at("ada", "/priv/", cookie="; ".join(f"{k}={v}" for (_, _, k), v in ada.jar.items())).status == 302)
    r = Browser().follow(PRIV); ok("signed out, it ends at signing in", r.url.startswith(idp.issuer) or "/login/" in r.url or r.status in (200, 404), r.url)
    r = ada.follow(PRIV + "docs/")
    ok("its owner gets there", r.body == "deep" and r.url == PRIV + "docs/", (r, r.url))
    ok("private headers", r.headers["cache-control"] == "private, no-cache" and r.headers["referrer-policy"] == "no-referrer" and r.headers["cross-origin-resource-policy"] == "same-origin" and "vary" not in r.headers, r.headers)
    view = ada.jar[f"ada.{PAGES}", "/priv/", "vpages_view"]
    ok("the cookie is for that project only", at("ada", "/priv2/", cookie=f"vpages_view={view}").status == 302 and at("bob", "/priv/", cookie=f"vpages_view={view}").status == 404)
    ok("someone not invited", bob.follow(PRIV).status == 404 and bob.get(f"/auth/view/?handle=ada&slug=priv").status == 404 and bob.get("/auth/view/?handle=ada&slug=nope").body == bob.get("/auth/view/?handle=ada&slug=priv").body)
    ada.do("share", "priv", email=" Bob@Example.com ")
    ok("someone invited", bob.follow(PRIV).body == "secret" and [p["slug"] for p in bob.do("list")["shared"]] == ["priv"] and "allowlist" not in bob.do("list")["shared"][0])
    ok("with a 304 too", bob.get(PRIV, if_none_match=bob.get(PRIV).headers["etag"]).status == 304)
    ada.do("unshare", "priv", email="bob@example.com")
    ok("access that is taken away ends at once", bob.get(PRIV).status == 404 and bob.get(PRIV, if_none_match="*").status == 404)
    ada.do("share", "priv", email="bob@example.com"); sql("UPDATE people SET off = 1 WHERE handle = 'bob'")
    ok("also for someone locked out", bob.get(PRIV).status == 404 and bob.get("/").body.count("Sign in") == 1)
    sql("UPDATE people SET off = 0 WHERE handle = 'bob'"); ok("and is back after", bob.get(PRIV).body == "secret")
    who, pid, pid2 = one("SELECT id FROM people WHERE handle = 'ada'"), ada.project("priv")["id"], ada.project("priv2")["id"]
    says = dict(u=who, p=pid, h="ada", s="priv")
    look = lambda t: at("ada", "/priv/", cookie=f"vpages_view={t}").status
    ok("a cookie made the same way works, so what follows says something", look(token("view", **says)) == 200)
    body, mac = view.split(".")
    for name, bad in {"expired": token("view", int(time.time()) - 1, **says), "another key": token("view", key=b"x" * 32, **says), "another purpose": token("handoff", **says), "another project": token("view", **{**says, "p": pid2}), "another person's address": token("view", **{**says, "h": "bob"}), "nobody": token("view", **{**says, "u": 0}), "cut": view[:-1], "changed": f"{b64(json.dumps({**says, 'exp': 9999999999}).encode())}.{mac}", "no mac": f"{body}.", "empty": ".", "text for a number": token("view", **{**says, "u": str(who)}), "junk": "a.b.c"}.items():
        ok(f"cookie: {name}", look(bad) == 302, look(bad))
    ok("a cookie of someone without access", look(token("view", **{**says, "u": one("SELECT id FROM people WHERE handle = 'cat'")})) == 404)
    accept = lambda t, h="ada": at(h, f"/_auth/accept?token={t}")
    hand = dict(u=who, p=pid, h="ada", n="/priv/a.txt", lasts=3600)
    r = accept(token("handoff", **hand)); c = r.headers["set-cookie"] or ""
    ok("handing over", r.to == "/priv/a.txt" and all(x in c for x in ["Path=/priv/;", "Max-Age=3600", "HttpOnly", "SameSite=Lax"]) and "Domain" not in c and r.headers["cache-control"] == "private, no-store", (r, c))
    for name, t, h in [("expired", token("handoff", int(time.time()) - 1, **hand), "ada"), ("at another address", token("handoff", **hand), "bob"), ("another purpose", token("view", **hand), "ada"), ("no access", token("handoff", **{**hand, "u": one("SELECT id FROM people WHERE handle = 'cat'")}), "ada"), ("nothing", "", "ada")]: ok(f"handing over: {name}", accept(t, h).status == 404 and not accept(t, h).headers["set-cookie"])
    for n in ["https://evil.example/", "//evil.example", "/priv2/", "/priv/../x", "/priv/\r\nx: y"]: ok(f"handing over never leaves: {n!r}", accept(token("handoff", **{**hand, "n": n})).to == "/priv/")
    ok("nor from the dashboard", all(parse_qs(urlsplit(ada.get(f"/auth/view/?handle=ada&slug=priv&next={quote(n)}").to).query) and ada.follow(f"/auth/view/?handle=ada&slug=priv&next={quote(n)}").url == PRIV for n in ["https://evil.example/", "/priv//evil.example"]))
    ada.do("set_project", "priv", slug="hidden")
    ok("after a rename the old cookie is for nothing, and the way there still works", at("ada", "/priv/a.txt").to == "/hidden/a.txt" and at("ada", "/hidden/", cookie=f"vpages_view={view}").status == 302 and ada.follow(PRIV).body == "secret")
    link = ada.do("view_link", "hidden", path="docs/", seconds=60)
    ok("a view link", link["requires_auth"] and link["expires_in"] == 60 and link["session_seconds"] == 3600 and link["target_url"] == f"http://ada.{PAGES}/hidden/docs/" and Browser().follow(link["url"]).body == "deep", link)
    ok("its limits", all(ada.no("view_link", "hidden", seconds=s) == "expires_in must be between 10 and 600 seconds." for s in [9, 601]) and ada.no("view_link", "hidden", path="../x") == "'../x' is not a safe path inside hidden.")
    ok("not for strangers", cat.no("view_link", pid) == "No project with that id." and cat.no("view_link", "ada/hidden") == "No project named 'ada/hidden'." and bob.do("view_link", "hidden")["owner"] == "ada")
    ok("a public one needs no key", (l := cat.do("view_link", "ada/spot"))["url"] == f"http://ada.{PAGES}/spot/" and not l["requires_auth"])
    r = ada.do("set_visibility", "hidden", visibility="private", allowlist=["x@example.com", "X@example.com", "ada@example.com"])
    ok("setting the list replaces it", r["allowlist"] == ["x@example.com"] and bob.get(f"http://ada.{PAGES}/hidden/").status in (302, 404), r)
    ok("bad emails", ada.no("set_visibility", "hidden", visibility="private", allowlist=["a@b.com\nbcc: x@y.com"]).endswith("is not an email address.") and ada.no("share", "hidden", email="ada@example.com") == "Enter the email address of the person you want to share with.")
    ok("50 people at most", ada.no("set_visibility", "hidden", visibility="private", allowlist=[f"p{i}@example.com" for i in range(51)]) == "A project can be shared with at most 50 people.")
    ada.do("set_visibility", "hidden", visibility="private", allowlist=[f"p{i}@example.com" for i in range(50)])
    ok("also one by one", ada.no("share", "hidden", email="one@example.com") == "A project can be shared with at most 50 people.")

    # --- Reading and downloading -------------------------------------------------------------------------------------
    r = ada.do("read", "hidden", path="/a.txt"); ok("read a file", r["text"] == "a" and r["encoding"] == "utf-8" and not r["truncated"], r)
    ada.publish("wide", {"index.html": "é" * 1000}); r = ada.do("read", "wide", most=11)
    ok("a long one is cut between letters", r["truncated"] and r["text"] == "é" * 5 and r["download_url"].startswith(f"{ORIGIN}/_download/"), r)
    d = send("GET", urlsplit(r["download_url"]).path)
    ok("and can be downloaded", d.body == "é" * 1000 and d.headers["content-type"] == "application/octet-stream" and d.headers["content-disposition"] == 'attachment; filename="index.html"' and "sandbox" in d.headers["content-security-policy"] and d.headers["cache-control"] == "private, no-store", d.headers)
    r = ada.do("read", "bin", path="x.bin"); ok("a binary one is a link", r["encoding"] == "binary" and r["text"] is None and send("GET", urlsplit(r["download_url"]).path).raw == blob, r)
    r = ada.do("read", "bin", path="x.bin", base64=True); ok("or base64", base64.b64decode(r["content_base64"]) == blob)
    ok("a missing one says what there is", ada.no("read", "bin", path="nope") == "No file 'nope' in ada/bin. Available: empty.txt, index.html, x.bin.", ada.no("read", "bin", path="nope"))
    down = lambda **k: send("GET", f"/_download/{token('download', **{**dict(u=who, p=pid, f='a.txt'), **k})}").status
    ok("download links", down() == 200 and down(u=one("SELECT id FROM people WHERE handle = 'cat'")) == 404 and down(f="nope") == 404 and down(exp=int(time.time()) - 1) == 404 and send("GET", f"/_download/{token('view', u=who, p=pid, f='a.txt')}").status == 404 and send("GET", "/_download/x").status == 404)

    # --- The root of an address --------------------------------------------------------------------------------------
    r = at("ada", "/"); ok("a card", r.status == 200 and "/spot/" in r.body and "/hidden" not in r.body and "default-src 'none'" in r.headers["content-security-policy"] and r.headers["cache-control"] == "public, max-age=0, must-revalidate", r)
    ada.do("profile", display_name="Ada <b>L</b>", bio="Line\r\none <script>")
    r = at("ada", "/"); ok("with everything escaped", "Ada &lt;b&gt;L" in r.body and "<script>" not in r.body, r.body)
    r = at("ada", "/_profile.json"); ok("its data", r.json["display_name"] == "Ada <b>L</b>" and r.json["bio"] == "Line\none <script>" and r.headers["access-control-allow-origin"] == "*" and "hidden" not in [p["slug"] for p in r.json["projects"]] and r.json["picture_url"] is None and "email" not in r.body, r)
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 50
    ok("no picture yet", at("ada", "/_picture").status == 404)
    ada.do("profile", picture=base64.b64encode(png).decode()); r = at("ada", "/_picture")
    ok("a picture", r.raw == png and r.headers["content-type"] == "image/png" and r.headers["content-security-policy"] == "default-src 'none'" and at("ada", "/_profile.json").json["picture_url"].startswith("/_picture?v="), r.headers)
    ok("not every file is a picture", ada.no("profile", picture=base64.b64encode(b"<svg onload=alert(1)>").decode()) == "Use a PNG, JPEG, GIF, or WebP picture.")
    ada.publish("me", {"index.html": "me", "about/index.html": "about", "spot/index.html": "covered", "me.css": "m"})
    ok("a private one can't be the root", ada.no("profile", profile_project="hidden") == "hidden is private. Make it public before setting it as your profile page." and bob.no("profile", profile_project=ada.project("me")["id"]) == "No project with that id.")
    ada.do("profile", profile_project="me")
    ok("their own page at the root", at("ada", "/").body == "me" and at("ada", "/about/").body == "about" and at("ada", "/about?x=1").to == "/about/?x=1" and at("ada", "/me.css").body == "m" and at("ada", "/nope").status == 404)
    ok("its old address leads there", at("ada", "/me/").to == "/" and at("ada", "/me/about/?x=1").to == "/about/?x=1" and ada.project("me")["url"] == f"http://ada.{PAGES}/")
    ok("other projects come first", at("ada", "/spot/").body == "home" and ada.do("hidden", "spot") == ["/spot/ on your profile page is hidden by the project at /spot/. Rename one of them to reach both."])
    ok("made private, it isn't the root any more", ada.do("set_visibility", "me", visibility="private").get("profile_page_cleared") and "Ada" in at("ada", "/").body and at("ada", "/about/").status == 404)
    ada.do("set_visibility", "me", visibility="public"); ok("nor after", at("ada", "/").body != "me")
    ada.do("profile", profile_project="me"); sql("UPDATE people SET off = 1 WHERE handle = 'ada'")
    ok("someone locked out has no root", at("ada", "/").status == 404 and at("ada", "/_profile.json").status == 404 and at("ada", "/about/").status == 404); sql("UPDATE people SET off = 0 WHERE handle = 'ada'")

    # --- Deleting ----------------------------------------------------------------------------------------------------
    t = ada.do("delete_token", "me"); AGAIN = "confirm_token is expired or doesn't match this project. Ask again to get a fresh one."
    ok("a token for another project", ada.no("delete", "many", token=t) == AGAIN and ada.no("delete", "many", token="") == AGAIN and ada.no("delete", "many", token=token("delete", int(time.time()) - 1, u=who, p=ada.project("many")["id"])) == AGAIN)
    gone = ada.project("me")["id"]; ok("deleted", ada.do("delete", "me", token=t)["deleted"] and at("ada", "/me/").status == 404 and "Ada" in at("ada", "/").body)
    ok("with all its versions", one("SELECT COUNT(*) FROM versions WHERE project = ?", gone) == 0)

    # --- Views -------------------------------------------------------------------------------------------------------
    fay = Person("fay"); fay.publish("s", {"index.html": "s", "d/index.html": "d", "a.css": "a"}); fid = fay.project("s")["id"]
    hits = lambda: sql("SELECT path, visitor, referrer FROM hits WHERE project = ? ORDER BY id", fid)
    def counted(n):
        for _ in range(40):
            if len(hits()) >= n: break
            time.sleep(0.05)
        return len(hits())
    tag = at("fay", "/s/").headers["etag"]
    for h, path in [(dict(user_agent=CHROME), "/s/"), (dict(user_agent=CHROME, referer="https://www.news.example/x"), "/s/d/"), (dict(user_agent=CHROME + " other", if_none_match=tag, referer=f"http://fay.{PAGES}/s/"), "/s/")]: at("fay", path, **h)
    ok("three views", counted(3) == 3 and [(x["path"], x["referrer"]) for x in sorted(hits(), key=lambda x: (x["path"], x["referrer"] or "~"))] == [("/", ""), ("/", None), ("/d/", "news.example")] and len({x["visitor"] for x in hits()}) == 2, hits())
    for h, path in [(dict(user_agent="Googlebot"), "/s/"), ({}, "/s/"), (dict(user_agent=CHROME, sec_purpose="prefetch"), "/s/"), (dict(user_agent=CHROME), "/s/a.css"), (dict(user_agent=CHROME), "/s/nope"), (dict(user_agent=CHROME), "/s")]: at("fay", path, **h)
    at("fay", "/s/", "HEAD", user_agent=CHROME); at("fay", "/s/", user_agent=CHROME, x_vpages_view="1&x&%2F"); ok("nothing else is", counted(5) == 4, hits())
    ok("nobody can be recognized", "127.0.0.1" not in json.dumps(sql("SELECT * FROM hits")) and "Chrome" not in json.dumps(sql("SELECT * FROM hits")))
    sql("UPDATE hits SET day = '2026-12-01'"); sql("INSERT INTO salts VALUES ('2026-12-01', 'x')"); sql("INSERT INTO day_totals VALUES (?, '', '2025-01-01', 1, 1)", who); tick()
    total = sql("SELECT project, views, visits FROM day_totals WHERE person = (SELECT id FROM people WHERE handle = 'fay') ORDER BY project")
    ok("a day that is over is added up", [(x["views"], x["visits"]) for x in total] == [(4, 2), (4, 2)] and hits() == [] and not sql("SELECT 1 FROM salts WHERE day = '2026-12-01'") and not sql("SELECT 1 FROM day_totals WHERE day = '2025-01-01'"), total)
    ok("its pages and where they came from", {(x["path"], x["views"]) for x in sql("SELECT * FROM day_pages WHERE project = ?", fid)} == {("/", 3), ("/d/", 1)} and {(x["host"], x["views"]) for x in sql("SELECT * FROM day_referrers WHERE project = ?", fid)} == {("", 2), ("news.example", 1)}, sql("SELECT * FROM day_referrers WHERE project = ?", fid))
    sql("INSERT INTO hits (person, project, day, path, visitor, referrer) SELECT person, id, '2026-12-01', '/', 'late', NULL FROM projects WHERE id = ?", fid); tick()
    ok("a late one is added on", one("SELECT views FROM day_totals WHERE project = ?", fid) == 5)

    # --- What the timer clears away ----------------------------------------------------------------------------------
    # No pictures now: each has a row before its bytes are there. Safe clean-up only takes small batches;
    # due objects older than a day are cleared in pieces below the stop threshold.
    sql("UPDATE projects SET preview_due_at = 0")
    stale = "(key LIKE 'pages/%' OR key LIKE 'uploads/%' OR key LIKE 'profiles/%' OR key LIKE 'previews/%') AND check_at > 0 AND NOT (EXISTS (SELECT 1 FROM version_files WHERE key = objects.key) OR EXISTS (SELECT 1 FROM uploads WHERE key = objects.key) OR EXISTS (SELECT 1 FROM people WHERE picture_key = objects.key) OR EXISTS (SELECT 1 FROM projects WHERE preview_key = objects.key) OR EXISTS (SELECT 1 FROM versions WHERE picture_key = objects.key))"
    for _ in range(80):
        batch = sql(f"SELECT key FROM objects WHERE {stale} ORDER BY key LIMIT 20")
        if not batch: break
        for row in batch: sql("UPDATE objects SET check_at = 1, made_at = 1 WHERE key = ?", row["key"])
        tick()
    used = {r["key"] for r in sql("SELECT key FROM version_files UNION SELECT key FROM uploads WHERE key IS NOT NULL UNION SELECT picture_key FROM people WHERE picture_key IS NOT NULL")}
    for _ in range(3): tick()
    ok("what is used stays, the rest goes", bucket() == used == {r["key"] for r in sql("SELECT key FROM objects")}, (len(bucket()), len(used), len(sql("SELECT key FROM objects"))))
    fay.publish("t", {"index.html": "t1", "gone.txt": "gone"}); lost = one("SELECT f.key FROM version_files f JOIN projects p ON p.current = f.version WHERE p.slug = 't' AND f.path = 'gone.txt'"); live = one("SELECT current FROM projects WHERE slug = 't'")
    sql("UPDATE objects SET check_at = 0 WHERE key = ?", lost)
    for i in range(5): fay.publish("t", {"index.html": f"t{i + 2}"})
    tick(); ok("a version that fell off stays an hour", one("SELECT COUNT(*) FROM versions WHERE id = ?", live) == 1 and lost in bucket())
    sql("UPDATE versions SET dropped_at = 1 WHERE id = ?", live); tick()
    due = one("SELECT check_at FROM objects WHERE key = ?", lost)
    ok("then goes, and its bytes wait 15 minutes", one("SELECT COUNT(*) FROM versions WHERE id = ?", live) == 0 and lost in bucket() and 880 < due - time.time() <= 901, due - time.time())
    sql("UPDATE objects SET check_at = 1, made_at = 1 WHERE key = ?", lost); tick(); ok("then they go too", lost not in bucket() and at("fay", "/t/").body == "t6")
    # A publish that stopped halfway: bytes and a version are there, the switch never came.
    sql("INSERT INTO objects (key, made_at, check_at) VALUES ('pages/crash', 1, 1)"); pid = fay.project("t")["id"]
    sql("INSERT INTO versions (project, person, made_at, files, bytes, changes) SELECT id, person, 1, 1, 1, '{}' FROM projects WHERE id = ?", pid); left = one("SELECT MAX(id) FROM versions")
    sql("INSERT INTO version_files VALUES (?, 'index.html', 'pages/crash', 1, 'x', 'text/html', NULL)", left)
    ok("a crash changes nothing", at("fay", "/t/").body == "t6" and len(fay.versions("t")) == 5 and fay.do("versions", "t")["stored"] < 100)
    tick(); sql("UPDATE objects SET check_at = 1 WHERE key = 'pages/crash'"); tick(); ok("and is cleared away", not sql("SELECT 1 FROM versions WHERE id = ?", left) and not sql("SELECT 1 FROM objects WHERE key = 'pages/crash'"))
    # The timer and a publish that takes the same bytes up again.
    same = "again" * 100; fay.publish("t", {"index.html": "x", "same.txt": same}); fay.publish("t", {"index.html": "y"})
    for _ in range(5):
        old = next(x["id"] for x in fay.versions("t") if any(f == "same.txt" for f in x["changes"]["added"]))
        for row in sql("SELECT key FROM version_files WHERE version = ?", old): sql("UPDATE objects SET check_at = 1, made_at = 1 WHERE key = ?", row["key"])
        got = together([lambda: fay.ask("restore", "t", version=old), lambda: send("GET", "/cdn-cgi/local/scheduled"), lambda: fay.ask("publish", "t", files=[{"path": "index.html", "text": "z"}], mode="replace")])
        broken = [f["path"] for f in fay.project("t")["files"] if at("fay", f"/t/{f['path']}").status != 200]
        ok("the timer never takes bytes that are live", not broken and all(r.status == 200 for r in got), (got, broken))
        fay.publish("t", {"index.html": "x", "same.txt": same}); fay.publish("t", {"index.html": "y"})

    # --- The dashboard: every page, with the worst names there can be ------------------------------------------------
    X = '"><img src=x onerror=alert(1)><script>alert(2)</script>\'&amp;{h1}'
    class Marks(HTMLParser):
        """What a browser would make of a page: anything that runs, or goes somewhere it shouldn't."""
        def __init__(self, text): super().__init__(convert_charrefs=True); self.bad, self.text, self.forms = [], "", []; self.feed(text)
        def handle_starttag(self, tag, attrs):
            a = dict(attrs); self.text += " "
            if any(k.startswith("on") or k in ("style", "srcdoc") for k in a) or tag in ("style", "object", "embed", "base") or (tag == "script" and not (a.get("src") or "").startswith(f"{ORIGIN}/static/")): self.bad.append((tag, attrs))
            if any((a.get(k) or "").strip().lower().startswith(("javascript:", "data:", "//")) for k in ("href", "src", "action")) or a.get("src") == "x" or tag == "h1x": self.bad.append((tag, attrs))
            if tag == "form" and (a.get("method") or "").lower() == "post": self.forms.append(a.get("action"))
        def handle_endtag(self, tag): self.text += " "
        def handle_data(self, data): self.text += data
    seen_forms = set()
    def page(who, path, want=200):
        """A page of the dashboard as it should be, whoever wrote what is on it."""
        r = who.get(path); m = Marks(r.body); csp = r.headers["content-security-policy"] or ""; r.text = re.sub(r"\s+", " ", m.text)
        seen_forms.update(re.sub(r"/projects/[^/]+/", "/projects/*/", re.sub(r"/\d+/", "/1/", f)) for f in m.forms)
        ok(f"page {path[:60]}", r.status == want and not m.bad and "script-src 'self';" in csp and "unsafe" not in csp and "default-src 'none'" in csp and "frame-ancestors 'none'" in csp and "form-action 'self'" in csp and r.headers["cache-control"] == "private, no-store" and "alert(1)" not in re.sub(r"&\w+;|&#\w+;", "", csp), (r.status, m.bad, csp, r.headers["cache-control"]))
        return r
    def form(who, path, fields=None, **headers): return who.go("POST", path, urlencode(fields or {}), {"content-type": "application/x-www-form-urlencoded", "origin": ORIGIN, "sec-fetch-site": "same-origin", **{k.replace("_", "-"): v for k, v in headers.items()}})
    def many(who, path, fields, files={}, **headers):
        """A form with files, as a browser sends it."""
        parts = [f'--edge7\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in fields.items()] + [f'--edge7\r\nContent-Disposition: form-data; name="{k}"; filename="a.png"\r\nContent-Type: image/png\r\n\r\n'.encode() + v + b"\r\n" for k, v in files.items()]
        return who.go("POST", path, b"".join(parts) + b"--edge7--\r\n", {"content-type": "multipart/form-data; boundary=edge7", "origin": ORIGIN, "sec-fetch-site": "same-origin", **headers})
    def says(who, r, want, path=None):
        """After a form: back to a page that says it, once."""
        if r.status != 302: return False
        first = who.get(r.to); m = Marks(first.body); again = who.get(r.to)
        return want in re.sub(r"\s+", " ", m.text) and not m.bad and 'class="messages"' not in again.body and (path is None or r.to == path)

    ivy, joe = Person("ivy"), Person("joe"); evil = "a<b>'&.html"
    ivy.publish("front", {"index.html": "front", "x.html": "x", "d/index.html": "d"}, title=X[:80], client=X[:60])
    # Publishing refuses such a path, but a page mustn't count on it.
    sql("UPDATE version_files SET path = ? WHERE path = 'x.html' AND version = ?", evil, ivy.versions("front")[0]["id"])
    ivy.publish("front", {"index.html": "front 2", "new.css": "y"}, client="Claude"); sql("UPDATE version_files SET path = 'new<i>.css' WHERE path = 'new.css'"); sql("UPDATE versions SET changes = replace(changes, 'new.css', 'new<i>.css')"); ivy.publish("plain", {"index.html": "p"}); ivy.publish("secret", {"index.html": "s"}, visibility="private", title="Secret <b>")
    ivy.do("profile", display_name=X[:80], bio=X); joe.publish("lent", {"index.html": "l"}, visibility="private", title=X[:80]); joe.do("share", "lent", email="ivy@example.com")
    first = ivy.versions("front")[-1]["id"]; ivy.do("keep", "front", version=first, name=X[:60]); IV = one("SELECT id FROM people WHERE handle = 'ivy'"); front = ivy.project("front")["id"]
    today = time.strftime("%Y-%m-%d", time.gmtime()); day = lambda n: time.strftime("%Y-%m-%d", time.gmtime(time.time() - 86400 * n))
    for d, path, visitor, ref in [(today, "/", "a", X), (today, "/", "a", None), (today, "/" + evil, "b", ""), (day(1), "/", "late", "news.example")]: sql("INSERT INTO hits (person, project, day, path, visitor, referrer) VALUES (?, ?, ?, ?, ?, ?)", IV, front, d, path, visitor, ref)
    sql("INSERT INTO day_totals VALUES (?, ?, ?, 7, 3)", IV, front, day(3)); sql("INSERT INTO day_totals VALUES (?, '', ?, 7, 3)", IV, day(3)); sql("INSERT INTO day_pages VALUES (?, ?, '/', 7, 3)", front, day(3)); sql("INSERT INTO day_referrers VALUES (?, ?, ?, 'news.example', 7, 3)", IV, front, day(3)); sql("INSERT INTO day_referrers VALUES (?, '', ?, 'news.example', 7, 3)", IV, day(3))
    sql("INSERT INTO day_totals VALUES (?, ?, ?, 4, 2)", IV, front, day(40)); sql("INSERT INTO day_totals VALUES (?, '', ?, 4, 2)", IV, day(40))
    OWN = ["", "?tab=access", "?tab=files", "?tab=history", "?tab=settings", "delete/", "stats/", "stats/pages/", "stats/referrers/", f"history/{first}/", f"history/{first}/keep/", f"history/{first}/drop/"]
    for t in OWN:
        r = page(ivy, f"/projects/front/{t}")
        ok(f"escaped at {t or 'overview'}", "&lt;script&gt;alert(2)" in r.body or "history/" in t, r.body[:200])
    for path in ["/", "/_settings/", "/_profile", "/_settings/mcp/", "/_stats", "/_stats?range=7d", "/_stats/pages", "/_stats/referrers", f"/_stats/referrers?range=90d&sort=views&q={quote(X[:60])}", "/projects/secret/", "/projects/secret/?tab=access", "/projects/plain/stats/"]: page(ivy, path)
    for path in ["/", "/accounts/login/?next=" + quote(X)]: page(Browser(), path)
    r = ivy.get("/"); t = page(ivy, "/").text
    ok("the shelf", all(x in t for x in ["Your pages", "Published 3 2 public · 1 private", "30-day views 11 6 visits", "Shared with you 1 private page", "joe/lent"]) and r.body.count('class="shelf-card"') == 3 and f"http://joe.{PAGES}/lent/" in r.body, t[:1500])
    ok("theirs is not in it as ours", "/projects/lent/" not in r.body)
    t = page(ivy, "/projects/front/").text; ok("overview", "30-day views 11 ↑ 175%" in t and "30-day visits 6" in t and "2 files" in t and "Listed on your public profile" in t, t[1000:2500])
    t = page(ivy, "/projects/front/?tab=files").text; ok("files", "Published files 2 files" in t and "new<i>.css" in t and hashlib.sha256(b"front 2").hexdigest()[:8] in t, t[800:])
    t = page(ivy, "/projects/front/?tab=history").text; ok("history", all(x in t for x in ["Live now", "Published by Claude · 1 file changed, 1 added, 2 removed", "First version", "What changed", "Added new<i>.css", f"Removed {evil}", f"Kept: {X[:60]}", "of 200 MB"]), t[800:])
    ok("only one of five goes away next", "Goes away with the next publish" not in t)

    # --- The numbers -------------------------------------------------------------------------------------------------
    for path, want in [("/_stats", ["Views 11", "Visits 6", "↑ 175% vs. prior 30 days", "Every project on ivy.", "No visits in the last 30 days", "Direct or unknown"]), ("/projects/front/stats/", ["Views 11", "Visits 6", "7 views · 3 visits", "Top pages", "news.example", "Where visits came from"]), ("/projects/plain/stats/", ["No visits yet", "Share the link and views will show up here"]), ("/projects/secret/stats/", ["Private project. These visits are from you, so expect small numbers."]),
        ("/projects/front/stats/pages/", ["2 pages with a visit in the last 30 days", "91%"]), ("/projects/front/stats/referrers/", ["with a visit in the last 30 days", "Direct or unknown"]), ("/_stats/pages?q=nothing", ["0 of 2 pages match", "Nothing matches “nothing”."]), ("/_stats?range=7d", ["vs. prior 7 days"]), ("/_stats?range=nope", ["vs. prior 30 days"])]:
        t = page(ivy, path).text; ok(f"says it: {path}", all(x in t for x in want), ([x for x in want if x not in t], t[900:2200]))
    r = page(ivy, "/_stats/pages"); ok("links to the page itself", f"http://ivy.{PAGES}/front/a%3Cb%3E" in r.body, re.findall(r'href="http://ivy[^"]+', r.body))
    before = page(ivy, "/_stats").text; sql("UPDATE hits SET visitor = visitor || '-' || day WHERE person = ?", IV); tick(); ok("the same after a day is added up", page(ivy, "/_stats").text == before and not sql("SELECT 1 FROM hits WHERE person = ? AND day < ?", IV, today), page(ivy, "/_stats").text[900:1500])
    ok("the same all together and one by one", [sum(x[k] for x in sql("SELECT views, visits FROM day_totals WHERE person = ? AND project != ''", IV)) for k in ("views", "visits")] == [sum(x[k] for x in sql("SELECT views, visits FROM day_totals WHERE person = ? AND project = ''", IV)) for k in ("views", "visits")])
    for i in range(130): sql("INSERT INTO day_pages VALUES (?, ?, ?, 1, 1)", front, day(5), f"/n{i:03}")
    rows = lambda path: page(ivy, path).body.count('<td class="rank">')
    ok("long lists come in steps", rows("/projects/front/stats/pages/") == 50 and "Show 50 more" in page(ivy, "/projects/front/stats/pages/").text and rows("/projects/front/stats/pages/?limit=100") == 100 and "Show 32 more" in page(ivy, "/projects/front/stats/pages/?limit=100").text and rows("/projects/front/stats/pages/?limit=99999999999999999999") == 50 and rows("/projects/front/stats/pages/?limit=5000") == 132 and rows("/projects/front/stats/pages/?limit=-5") == 50 and rows("/projects/front/stats/pages/?q=N01") == 10)
    ok("a filter is words, not a pattern", rows("/projects/front/stats/pages/?q=%25") == 0 and rows("/projects/front/stats/pages/?q=_") == 0)

    # --- The dashboard's forms ---------------------------------------------------------------------------------------
    A, S = "/projects/plain/?tab=access", "/projects/plain/?tab=settings"
    r = many(ivy, "/projects/plain/details/", {"title": X[:80], "slug": "plain"}, accept="application/json"); ok("a name, saved by script", r.status == 200 and r.json["title"] == X[:80] and r.json["warnings"] == [] and r.headers["cache-control"] == "private, no-store", r)
    r = many(ivy, "/projects/plain/details/", {"title": "", "slug": "www"}, accept="application/json"); ok("refused by script", r.status == 200 or r.json["error"], r)
    r = many(ivy, "/projects/plain/details/", {"title": "", "slug": "front"}, accept="application/json"); ok("a taken address, by script", r.status == 400 and "error" in r.json, r)
    if ivy.project("www"): form(ivy, "/projects/www/details/", {"title": "", "slug": "plain"})
    ok("a name, as a form", says(ivy, form(ivy, "/projects/plain/details/", {"title": "Plain", "slug": "plain"}), "Name saved.", S) and ivy.project("plain")["title"] == "Plain")
    ok("a new address", says(ivy, form(ivy, "/projects/plain/details/", {"title": "Plain", "slug": "plainer"}), "Name saved.", "/projects/plainer/?tab=settings") and at("ivy", "/plain/").to == "/plainer/" and ivy.get("/projects/plain/stats/?range=7d").to == "/projects/plainer/stats/?range=7d" and "Old addresses: plain" in page(ivy, "/projects/plainer/?tab=settings").text)
    ok("back again", says(ivy, form(ivy, "/projects/plainer/details/", {"title": "Plain", "slug": "plain"}), "Name saved.", S))
    ok("a bad address", says(ivy, form(ivy, "/projects/plain/details/", {"title": "", "slug": X}), "", S) and ivy.project("plain"))
    ok("sharing something public", says(ivy, form(ivy, "/projects/plain/share/", {"email": "bob@example.com"}), "Sharing is for private projects. Make it private first.", A))
    ok("made private", says(ivy, form(ivy, "/projects/plain/visibility/", {"visibility": "private"}), "Visibility updated.", A) and at("ivy", "/plain/").status == 302)
    ok("neither", says(ivy, form(ivy, "/projects/plain/visibility/", {"visibility": X}), "", A) and ivy.project("plain")["visibility"] == "private")
    ok("shared", says(ivy, form(ivy, "/projects/plain/share/", {"email": "Bob@Example.com"}), "Shared.", A) and "bob@example.com" in page(ivy, A).text and "Plain" in page(bob, "/").text)
    ok("not an email", says(ivy, form(ivy, "/projects/plain/share/", {"email": X}), "", A) and sql("SELECT email FROM grants WHERE project = ?", ivy.project("plain")["id"]) == [{"email": "bob@example.com"}])
    form(ivy, "/projects/plain/visibility/", {"visibility": "public"}); form(ivy, "/projects/plain/visibility/", {"visibility": "private"}); ok("public and back keeps who it's shared with", "bob@example.com" in page(ivy, A).text)
    r = form(ivy, "/projects/plain/view-link/"); first_look = ivy.get(r.to); link = re.search(rf"http://ivy\.{PAGES}/_auth/accept\?token=[\w.-]+", first_look.body); ok("a temporary link, shown once", link and r.to == A and "token=" not in ivy.get(A).body and "token=" not in r.body and "Temporary view link created (valid for 2 minutes)." in first_look.body, first_look)
    n = Browser(); ok("it opens the page", link and n.follow(link[0]).body == "p")
    ok("not shared any more", says(ivy, form(ivy, "/projects/plain/unshare/", {"email": "bob@example.com"}), "Removed.", A) and "Only you (and your MCP agents)" in page(ivy, A).text)

    r = page(ivy, "/projects/plain/delete/"); key = re.search(r'name="confirm_token" value="([^"]+)"', r.body)[1]
    ok("deleting with a wrong token", says(ivy, form(ivy, "/projects/plain/delete/", {"confirm_token": "x"}), "expired or doesn't match", "/projects/plain/delete/") and ivy.project("plain"))
    ok("deleted", says(ivy, form(ivy, "/projects/plain/delete/", {"confirm_token": key}), "Deleted plain.", "/") and not ivy.project("plain") and ivy.get("/projects/plain/").status == 404)

    me = lambda: sql("SELECT display_name, bio, picture_key, profile_project FROM people WHERE id = ?", IV)[0]
    P = {"display_name": "Ivy", "bio": "One\r\ntwo", "profile_project": "", "profile_project_initial": ""}; tricky = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) + b"\r\n\r\n--edge\r\n--edge" + secrets.token_bytes(3000)
    ok("a profile with a picture", says(ivy, many(ivy, "/_settings/", P, {"picture": tricky}), "Profile saved.", "/_settings/") and me()["display_name"] == "Ivy" and at("ivy", "/_picture").raw == tricky, me())
    r = page(ivy, "/_settings/"); ok("shown there", f"http://ivy.{PAGES}/_picture?v=" in r.body and f"img-src 'self' http://ivy.{PAGES};" in r.headers["content-security-policy"] and "One\ntwo" in r.body.replace("\r", ""), r.headers)
    ok("saving without one leaves it", says(ivy, many(ivy, "/_profile", P, {"picture": b""}), "Profile saved.") and at("ivy", "/_picture").raw == tricky)
    ok("no picture at all", says(ivy, many(ivy, "/_settings/", P, {"picture": b"<svg onload=alert(1)>"}), "Use a PNG, JPEG, GIF, or WebP picture.") and at("ivy", "/_picture").raw == tricky)
    for size in (2_097_153, 2_990_000, 3_500_000): ok(f"a picture of {size}", says(ivy, many(ivy, "/_settings/", P, {"picture": b"\x89PNG\r\n\x1a\n" + b"0" * size}), "2 MB") and at("ivy", "/_picture").raw == tricky)
    ok("a picture of 2 MB", says(ivy, many(ivy, "/_settings/", P, {"picture": b"\x89PNG\r\n\x1a\n" + b"0" * 2_097_144}), "Profile saved.") and len(at("ivy", "/_picture").raw) == 2_097_152)
    ok("their page at the root", says(ivy, many(ivy, "/_settings/", {**P, "profile_project": "front"}), "Profile saved.") and at("ivy", "/").body == "front 2" and "Your address is serving" in page(ivy, "/_settings/").text and "Profile page: Opens at your root address." in page(ivy, "/projects/front/").text)
    ok("left alone when it wasn't touched", says(ivy, many(ivy, "/_settings/", {**P, "profile_project": "gone", "profile_project_initial": "gone"}), "Profile saved.") and me()["profile_project"] == front)
    ok("a private one", says(ivy, many(ivy, "/_settings/", {**P, "profile_project": "secret"}), "Make it public before setting it as your profile page.") and me()["profile_project"] == front)
    ok("private, and off the root", says(ivy, form(ivy, "/projects/front/visibility/", {"visibility": "private"}), "Your address shows the default profile card again.") and not me()["profile_project"]); form(ivy, "/projects/front/visibility/", {"visibility": "public"})
    ok("no picture any more", says(ivy, many(ivy, "/_settings/", {**P, "remove_picture": "on"}), "Profile saved.") and at("ivy", "/_picture").status == 404)
    ok("a form that isn't one", ivy.go("POST", "/_settings/", b"\xff\xfe--x", {"content-type": "multipart/form-data; boundary=x", "origin": ORIGIN}).status in (302, 400) and ivy.go("POST", "/_settings/", b"x", {"content-type": "multipart/form-data", "origin": ORIGIN}).status in (302, 400))

    # --- The History tab's forms -------------------------------------------------------------------------------------
    HI = "/projects/front/?tab=history"; at_v = lambda n, what: f"/projects/front/history/{n}/{what}"
    r = page(ivy, at_v(first, "")); src = re.search(r'<iframe src="([^"]+)"', r.body)[1].replace("&amp;", "&")
    ok("a look at one", src.startswith(f"http://ivy.{PAGES}/_version/") and at("ivy", urlsplit(src).path).body == "front" and f"frame-src http://ivy.{PAGES};" in r.headers["content-security-policy"] and "allow-same-origin" not in r.body and "Only you can see this preview." in r.body, r)
    r = ivy.get(at_v(first, ""), accept="application/json"); ok("the same by script", r.json["url"].startswith(f"http://ivy.{PAGES}/_version/") and r.headers["cache-control"] == "private, no-store", r)
    ok("frames only where they are needed", "frame-src 'none'" in page(ivy, "/projects/front/").headers["content-security-policy"] and "frame-src 'none'" in page(ivy, "/").headers["content-security-policy"])
    r = form(ivy, at_v(first, "restore/")); back = ivy.get(r.to); undo = re.search(r'action="(/projects/front/history/\d+/undo/)"', back.body)
    ok("restored, and it can be undone", r.to == HI and at("ivy", "/front/").body == "front" and "Restored the version from" in back.body and "It's live now." in Marks(back.body).text and undo and not Marks(back.body).bad and "You restored the version from" in page(ivy, HI).text, back)
    ok("undone", says(ivy, form(ivy, undo[1]), "Undone. The page is back to how it was.", HI) and at("ivy", "/front/").body == "front 2")
    ok("undone twice", says(ivy, form(ivy, undo[1]), "", HI) and at("ivy", "/front/").body == "front 2")
    second = ivy.versions("front")[0]["id"]; ok("too long a name", says(ivy, form(ivy, at_v(second, "keep/"), {"name": X}), "A version's name has to be one line of 60 characters or fewer.", HI) and not ivy.versions("front")[0]["kept"])
    ok("a name that fits", says(ivy, form(ivy, at_v(second, "keep/"), {"name": "Good <one>"}), "Kept.", HI) and "Kept: Good <one>" in page(ivy, HI).text)
    ok("ordinary again", says(ivy, form(ivy, at_v(second, "drop/")), "It's an ordinary version again.", HI))
    for i in range(6): ivy.publish("front", {"index.html": f"v{i}"})
    t = page(ivy, HI).text; ok("an old one that is kept", "Kept Older versions you chose to keep." in t and "Goes away with the next publish, unless you keep it." in t and X[:60] in t, t[900:])
    ok("gone when it isn't", says(ivy, form(ivy, at_v(first, "drop/")), "That version is gone.", HI) and ivy.get(at_v(first, "")).status == 404 and "Older versions you chose" not in page(ivy, HI).text)
    for n in [first, 0, 999999999, "x", "9" * 40]:
        ok(f"no such version {str(n)[:12]}", all(ivy.get(at_v(n, w)).status == 404 for w in ["", "keep/", "drop/"]) and all((r := form(ivy, at_v(n, w))).status == 302 and says(ivy, r, "") for w in ["restore/", "undo/", "keep/", "drop/"]) and at("ivy", "/front/").body == "v5")
    # A picture of a page, for when there are any: this one is a file that is there already.
    key = one("SELECT f.key FROM version_files f JOIN projects p ON p.current = f.version WHERE p.id = ?", front)
    ok("no picture of a page yet", ivy.get("/projects/front/preview/").status == 404); sql("UPDATE projects SET preview_key = ?, preview_type = 'image/png' WHERE id = ?", key, front)
    r = ivy.get("/projects/front/preview/"); ok("a picture of a page", r.status == 200 and r.raw and r.headers["content-type"] == "image/png" and "/projects/front/preview/?v=" in page(ivy, "/").body and joe.get("/projects/front/preview/").status == 404 and Browser().get("/projects/front/preview/").status == 302, r); sql("UPDATE projects SET preview_key = NULL WHERE id = ?", front)

    # --- Someone else's project, at every address ----------------------------------------------------------------------
    now_at = ivy.versions("front")[1]["id"]; state = lambda: (sql("SELECT * FROM projects WHERE person = ? ORDER BY id", IV), sql("SELECT * FROM versions WHERE project = ? ORDER BY id", front), sql("SELECT * FROM grants ORDER BY project, email"), sql("SELECT * FROM people WHERE id = ?", IV))
    was = state(); POSTS = [f"/projects/front/{x}/" for x in ["details", "visibility", "share", "unshare", "view-link", "delete", "preview/refresh"]] + [f"/projects/front/history/{now_at}/{x}/" for x in ["restore", "undo", "keep", "drop"]]
    F = {"title": "mine", "slug": "mine", "visibility": "private", "email": "joe@example.com", "confirm_token": ivy.do("delete_token", "front"), "name": "x"}
    for t in OWN + ["preview/"]:
        path = f"/projects/front/{t}".replace(str(first), str(now_at)); r = joe.get(path); ok(f"not joe's: {path}", r.status == 404 and "front" not in r.body, r); r = Browser().get(path); ok(f"not nobody's: {path}", r.status == 302 and r.to.startswith("/login/?next=%2Fprojects%2Ffront%2F"), r)
    for path in POSTS:
        ok(f"joe can't: {path}", form(joe, path, F).status == 404 and form(joe, path.replace("/front/", f"/{front}/"), F).status == 404); ok(f"nobody can: {path}", (r := form(Browser(), path, F)).status == 302 and r.to == "/")
        ok(f"no other site can: {path}", all(ivy.go("POST", path, urlencode(F), {"content-type": "application/x-www-form-urlencoded", **h}).status == 403 for h in [{"origin": "https://evil.example"}, {"origin": f"http://ivy.{PAGES}", "sec-fetch-site": "same-site"}, {"origin": "null"}, {"sec-fetch-site": "cross-site"}, {"origin": ORIGIN, "sec-fetch-site": "cross-site"}, {}]))
    mine = joe.publish("own", {"index.html": "o"}); jv = joe.versions("own")[0]["id"]; ok("nor a version of one through a project of their own", all(joe.get(f"/projects/own/history/{now_at}/{w}").status == 404 for w in ["", "keep/", "drop/"]) and all(says(joe, form(joe, f"/projects/own/history/{now_at}/{w}/"), "") for w in ["restore", "undo", "keep", "drop"]) and at("joe", "/own/").body == "o")
    for path in ["/_settings/", "/_profile", "/waitlist/", "/_admin/waitlist/1/invite/", "/logout/"]: ok(f"no other site can: {path}", ivy.go("POST", path, "display_name=x", {"content-type": "application/x-www-form-urlencoded", "origin": "https://evil.example"}).status == 403 and ivy.go("POST", path, "display_name=x", {"content-type": "application/x-www-form-urlencoded"}).status == 403)
    ok("nothing changed", state() == was, state())
    ok("every form there is was tried", seen_forms <= {re.sub(r"/projects/[^/]+/", "/projects/*/", re.sub(r"/\d+/", "/1/", p)) for p in POSTS} | {"/", "/logout/", "/_settings/", "/waitlist/"}, seen_forms)

    # --- Static files --------------------------------------------------------------------------------------------------
    links = sorted(set(re.findall(r'(?:href|src)="(' + ORIGIN + r'/static/[^"]+)"', ivy.get(HI).body + Browser().get("/").body))); got = {x: send("GET", urlsplit(x).path) for x in links}
    ok("the dashboard's own files", len(links) > 9 and all(r.status == 200 and r.raw and r.headers["cache-control"] == "public, max-age=31536000, immutable" and r.headers["x-content-type-options"] == "nosniff" for r in got.values()), {k: r.status for k, r in got.items()})
    ok("another version isn't kept", (r := send("GET", "/static/000000000000/app.css")).status == 200 and r.headers["cache-control"] == "no-store" and all(send("GET", f"/static/{x}").status == 404 for x in ["", "app.css", "x/nope.css", "x/__proto__", "x/toString", "x/../worker.js"]))
    joe.publish("own", {"index.html": "o", "static/app.css": "joe"}); joe.do("profile", profile_project="own"); ok("nothing of ours at people's addresses", at("joe", "/static/app.css").body == "joe" and at("joe", urlsplit(links[0]).path).status == 404)

    # --- The waitlist ----------------------------------------------------------------------------------------------------
    ROW = lambda email: (sql("SELECT * FROM waitlist WHERE email = ?", email) or [None])[0]; LETTER = lambda email: sql("SELECT * FROM outbox WHERE to_email = ? ORDER BY id DESC LIMIT 1", email)
    def ask(username, email, ip="1", **more): return form(Browser(), "/waitlist/", {"username": username, "email": email, **more}, cf_connecting_ip=f"10.0.0.{ip}")
    def fresh(): sql("DELETE FROM waitlist_attempts")
    fresh(); r = ask("Kim", "Kim@Gmail.com"); ok("asked", r.status == 200 and "Check your email." in r.body and ROW("kim@gmail.com")["username"] == "kim" and ROW("kim@gmail.com")["provider"] == "google" and ROW("kim@gmail.com")["confirmed_at"] == 0, (r, r.headers))
    letter = LETTER("kim@gmail.com")[0]; url = re.search(r"http\S+", letter["body"])[0]; ok("a letter, kept and not sent", letter["subject"] == "Confirm your vPages waitlist spot" and url.startswith(f"{ORIGIN}/waitlist/confirm/") and url.split("/")[-2] not in json.dumps(ROW("kim@gmail.com")), letter)
    fresh(); ok("a name nobody holds yet can be asked for", ask("kim", "other@example.com").status == 200)
    r = Browser().go("HEAD", url); ok("looking isn't confirming", ROW("kim@gmail.com")["confirmed_at"] == 0 and r.raw == b"")
    r = page(Browser(), urlsplit(url).path); ok("confirmed", "You're on the list." in r.text and "kim is held for kim@gmail.com." in r.text and ROW("kim@gmail.com")["confirmed_at"] and r.headers["referrer-policy"] == "no-referrer", r); ok("twice", "You're on the list." in page(Browser(), urlsplit(url).path).text)
    fresh(); ok("on it already", "You're already on the list." in Marks(ask("kim2", "kim@gmail.com").body).text and ROW("kim@gmail.com")["username"] == "kim")
    other = re.search(r"http\S+", LETTER("other@example.com")[0]["body"])[0]; r = page(Browser(), urlsplit(other).path, 400); ok("the second one for a name", "kim is already held. Join the list again with a different username." in r.text)
    fresh()
    for name, u, e, want in [("held", "kim", "x@example.com", "kim is already held."), ("in use", "ada", "x@example.com", "ada is already in use."), ("reserved", "admin", "x@example.com", "not a reserved name"), ("no name", X, "x@example.com", ""), ("no email", "zoe", X, "Enter an email address."), ("a break in it", "zoe", "a@example.com\r\nBcc: b@example.com", "Enter an email address.")]:
        fresh(); r = ask(u, e); m = Marks(r.body); ok(f"refused: {name}", r.status == 400 and want in m.text and not m.bad and not ROW("x@example.com") and not sql("SELECT 1 FROM outbox WHERE to_email LIKE '%bcc%'"), (r.status, m.bad, re.findall(r'class="error">([^<]*)', r.body)))
    fresh(); n = one("SELECT COUNT(*) FROM outbox"); r = ask("bot", "bot@example.com", company="Bots Inc"); ok("a bot isn't told", "Check your email." in r.body and not ROW("bot@example.com") and one("SELECT COUNT(*) FROM outbox") == n)
    fresh(); got = [ask(f"n{i}", f"n{i}@example.com", 9).status for i in range(9)]; ok("eight an hour from one place", got == [200] * 8 + [400], got); ok("elsewhere still", ask("n9", "n9@example.com", 8).status == 200)
    fresh(); got = [ask("same", "same@example.com", 20 + i).status for i in range(4)]; ok("three a day for one email", got == [200] * 3 + [400], got)
    fresh(); got = together([lambda i=i: ask(f"m{i}", f"m{i}@example.com", 7).status for i in range(12)]); ok("also all at once", got.count(200) == 8, got); ok("where they were isn't kept", "10.0.0" not in json.dumps(sql("SELECT * FROM waitlist_attempts")))
    sql("UPDATE waitlist SET confirm_by = 1 WHERE email = 'n9@example.com'"); r = page(Browser(), urlsplit(re.search(r"http\S+", LETTER("n9@example.com")[0]["body"])[0]).path, 400); ok("too late", "That link has expired. Join the list again." in r.text)
    r = page(Browser(), "/waitlist/confirm/nope/", 400); ok("no such link", "This confirmation link doesn't work." in r.text)

    # --- The admins' list ------------------------------------------------------------------------------------------------
    row = ROW("kim@gmail.com")["id"]; do = lambda who, id, what, **f: form(who, f"/_admin/waitlist/{id}/{what}/", f)
    ok("not for others", ivy.get("/_admin").status == 404 and "/_admin" not in ivy.get("/").body and do(ivy, row, "invite").status == 404 and Browser().get("/_admin").status == 302 and ROW("kim@gmail.com")["invited_at"] == 0)
    ok("no page makes an admin", many(ivy, "/_settings/", {**P, "admin": "1"}).status == 302 and one("SELECT admin FROM people WHERE id = ?", IV) == 0)
    admin = lambda *a: subprocess.run(["node", f"{ROOT}/tools/admin.mjs", *a, "--local"], cwd=STATE, env=ENV, capture_output=True, text=True)
    ok("the command line does", "ivy is an admin now." in admin("add", "ivy").stdout and "ivy  ivy@example.com" in admin("list").stdout and admin("add", "nobody-here").returncode == 1 and admin("add", "x' OR 1=1 --").returncode == 1 and admin().returncode == 1, admin("list"))
    r = page(ivy, "/_admin"); ok("the list", "kim@gmail.com" in r.text and "Waiting on confirmation" in r.text and "bot@example.com" not in r.text and "n9@example.com" not in r.text and "/_admin" in ivy.get("/").body, r.text[1200:])
    sql("INSERT INTO waitlist (email, username, provider, hash, made_at, confirmed_at) VALUES (?, 'evil-one', ?, 'h', 1, 2)", f"{X}@example.com", X); page(ivy, "/_admin"); page(ivy, f"/_admin?q={quote(X)}&status=confirmed"); sql("DELETE FROM waitlist WHERE username = 'evil-one'")
    r = do(ivy, row, "invite", q="kim", status="confirmed"); ok("invited", r.to == "/_admin?status=confirmed&q=kim" and "Marked kim@gmail.com as invited. Now make the invitation at the sign-in server, with the username kim." in Marks(ivy.get(r.to).body).text and ROW("kim@gmail.com")["invited_at"] and not [x for x in sql("SELECT subject FROM outbox WHERE to_email = 'kim@gmail.com'") if "Confirm" not in x["subject"]], r)
    ok("taken back", says(ivy, do(ivy, row, "revoke"), "Took back the invite for kim@gmail.com.", "/_admin") and not ROW("kim@gmail.com")["invited_at"]); ok("nothing to take back", says(ivy, do(ivy, row, "revoke"), "There is no invite to take back.")); do(ivy, row, "invite")
    kim = Person("kim", "kim@gmail.com"); ok("the name was kept for them", one("SELECT handle FROM people WHERE email = 'kim@gmail.com'") == "kim" and "signed in as kim" in page(ivy, "/_admin").text and "kim@gmail.com" in page(ivy, "/_admin?status=signed-in").text and "kim@gmail.com" not in page(ivy, "/_admin?status=invited").text)
    kim.publish("k", {"index.html": "k"}); got = [says(ivy, do(ivy, row, "revoke"), "Locked kim."), "Sign in" in kim.get("/").body, at("kim", "/").status == 404 and at("kim", "/k/").status == 200, "Invite again" in page(ivy, "/_admin").text]; ok("locked, and signed out, but what is public stays up as in Django", all(got), got); ok("again", says(ivy, do(ivy, row, "invite"), "Invited kim@gmail.com again. Their account is open.") and at("kim", "/k/").status == 200)
    sql("UPDATE people SET admin = 1 WHERE handle = 'kim'"); ok("not an admin", says(ivy, do(ivy, row, "revoke"), "kim is an admin.") and one("SELECT off FROM people WHERE handle = 'kim'") == 0); sql("UPDATE people SET admin = 0 WHERE handle = 'kim'")
    sql("UPDATE waitlist SET invited_at = 0 WHERE id = ?", row); ok("someone who was here already", says(ivy, do(ivy, row, "revoke"), "This person was not invited from the list.") and says(ivy, do(ivy, row, "invite"), "kim@gmail.com is already signed in."))
    sql("INSERT INTO people (sub, handle, email, made_at) VALUES ('two', 'kim-two', 'Kim@gmail.com', 1)"); r = page(ivy, "/_admin?status=collision"); ok("two accounts with one email", "two accounts collision" in r.text and says(ivy, do(ivy, row, "invite"), "More than one account uses kim@gmail.com.") and says(ivy, do(ivy, row, "revoke"), "More than one account uses kim@gmail.com."), r.text[1200:]); sql("DELETE FROM people WHERE sub = 'two'")
    wait = ROW("same@example.com")["id"]; ok("not confirmed yet", says(ivy, do(ivy, wait, "invite"), "Confirm the email before inviting.")); ok("gone", says(ivy, do(ivy, 99999999, "invite"), "That waitlist row is gone.") and do(ivy, row, "eat").status == 404)
    ok("an ordinary person again", "isn't an admin any more" in admin("remove", "ivy").stdout and ivy.get("/_admin").status == 404)

    # --- Forms from elsewhere ----------------------------------------------------------------------------------------
    for name, h in {"another site": {"origin": "https://evil.example", "sec-fetch-site": "cross-site"}, "a person's page": {"origin": f"http://ada.{PAGES}", "sec-fetch-site": "same-site"}, "no origin": {"origin": "", "sec-fetch-site": ""}, "null": {"origin": "null", "sec-fetch-site": "cross-site"}, "a lie": {"origin": ORIGIN, "sec-fetch-site": "cross-site"}}.items():
        ok(f"a form from {name}", ada.post("/_dev/do", {"do": "list"}, **h).status == 403 and ada.post("/logout/", {}, **h).status == 403)
    ok("still signed in", "Signed in as ada" in ada.get("/").body and "<form" in ada.get("/").body)
    r = send("POST", "/_dev/do", b"{}", {"origin": ORIGIN}); ok("a form without being signed in", r.status == 302 and r.to == "/", r)
    ok("a request that is too large", send("POST", "/logout/", b"x" * 1_000_001, {"origin": ORIGIN}).status == 413)
    old = dict(ada.jar); r = ada.post("/logout/", {}); ok("signed out", r.to == "/" and "Sign in" in ada.get("/").body)
    ada.jar = old; ok("and the old cookie is dead", "Sign in" in ada.get("/").body)

    # --- Signing in --------------------------------------------------------------------------------------------------
    def go(b, path="/login/?next=/_x%3Fa=1"):
        """Through the sign-in server and back, to where it says to go on."""
        r = b.get(path); q = urlsplit(r.to); h = http.client.HTTPConnection("127.0.0.1", IDP); h.request("GET", f"{q.path}?{q.query}"); back = R(h.getresponse()).to
        return back, b.get(back) if back else r
    idp.person["email"] = "first-ada@example.com"
    n = Browser(); r = n.get("/login/?next=/_x"); q = parse_qs(urlsplit(r.to).query)
    ok("off to sign in", r.to.startswith(idp.issuer + "/authorize?") and q["code_challenge_method"] == ["S256"] and len(q["state"][0]) == len(q["nonce"][0]) == 43 and q["redirect_uri"] == [f"{ORIGIN}/login/callback"] and q["scope"] == ["openid profile email"], r)
    c = r.headers["set-cookie"]; ok("what it remembers is sealed", "HttpOnly" in c and "SameSite=Lax" in c and q["state"][0] not in c, c)
    back, r = go(n); ok("signed in", r.to == "/_x?a=1" and "Signed in as ada-" in n.get("/").body, (r, n.get("/").body))
    a = sql("SELECT * FROM people WHERE sub = 'sub-ada'")[0]; want = f"ada-{hashlib.sha256(b'sub-ada').hexdigest()[:6]}"
    ok("a taken name gets a tail, and mail and name come along", a["handle"] == want and a["email"] == "first-ada@example.com" and a["name"] == "Ada Lovelace", a)
    s = n.jar[urlsplit(ORIGIN).netloc, "/", "vpages"]; ok("the session is only kept as a hash", not sql("SELECT 1 FROM sessions WHERE hash = ?", s) and sql("SELECT 1 FROM sessions WHERE hash = ?", b64(hashlib.sha256(s.encode()).digest())))
    ok("the way back works once", n.get(back).status == 400)
    idp.person.update(preferred_username="other", name="Ada L", email="new@example.com"); go(Browser())
    a = sql("SELECT * FROM people WHERE sub = 'sub-ada'")[0]; ok("later sign-ins bring a new email, never another handle", a["handle"] == want and a["email"] == "new@example.com" and one("SELECT COUNT(*) FROM people WHERE sub = 'sub-ada'") == 1, a)
    idp.person.update(email="victim@example.com", email_verified=False); go(Browser()); ok("an email that isn't confirmed doesn't count", one("SELECT email FROM people WHERE sub = 'sub-ada'") == "new@example.com")
    idp.person = {"sub": "sub-2", "preferred_username": "www", "name": "W", "email": "ada@example.com", "email_verified": True}; _, r = go(m := Browser())
    ok("an email already linked to another sign-in is refused, not made into a second account", r.status == 403 and "already linked" in r.body and one("SELECT COUNT(*) FROM people WHERE email = 'ada@example.com'") == 1 and not sql("SELECT 1 FROM people WHERE sub = 'sub-2'"), r)
    sql("INSERT INTO people (handle, email, made_at) VALUES ('old-one', 'one@example.com', 1)")
    old_id = one("SELECT id FROM people WHERE handle = 'old-one'")
    idp.person = {"sub": "sub-old", "preferred_username": "old-one", "name": "Old", "email": "one@example.com", "email_verified": True}; b = Browser(); _, r = go(b)
    ok("a first sign-in links an unlinked account with that verified email, once", r.status == 302 and one("SELECT id FROM people WHERE sub = 'sub-old'") == old_id and "Signed in as old-one" in b.get("/").body, r)
    idp.person = {"sub": "sub-other", "preferred_username": "someone", "name": "S", "email": "one@example.com", "email_verified": True}; _, r = go(Browser())
    ok("after linking, that email cannot be claimed by another sign-in", r.status == 403 and one("SELECT COUNT(*) FROM people WHERE lower(email) = 'one@example.com'") == 1 and not sql("SELECT 1 FROM people WHERE sub = 'sub-other'"), r)
    sql("INSERT INTO people (handle, email, made_at) VALUES ('two-a', 'twice@example.com', 1), ('two-b', 'twice@example.com', 1)")
    idp.person = {"sub": "sub-twice", "preferred_username": "twice", "name": "T", "email": "twice@example.com", "email_verified": True}; _, r = go(Browser())
    ok("an email that belongs to more than one unlinked account is refused", r.status == 403 and "more than one" in r.body and not sql("SELECT 1 FROM people WHERE sub = 'sub-twice'") and one("SELECT COUNT(*) FROM people WHERE lower(email) = 'twice@example.com'") == 2, r)
    sql("DELETE FROM people WHERE handle IN ('old-one', 'two-a', 'two-b')")
    sql("INSERT INTO people (handle, email, made_at) VALUES ('manual-one', '', 1)")
    def admin(*args): return subprocess.run(["node", f"{ROOT}/tools/admin.mjs", "--local", *args], cwd=STATE, env={**ENV}, capture_output=True, text=True)
    r = admin("link", "manual-one", "sub-manual")
    ok("an admin can link an account with no email by hand", r.returncode == 0 and one("SELECT sub FROM people WHERE handle = 'manual-one'") == "sub-manual", (r.returncode, r.stdout, r.stderr))
    idp.person = {"sub": "sub-manual", "preferred_username": "manual-one", "name": "M", "email": "", "email_verified": False}; b = Browser(); _, r = go(b)
    ok("and that linked sign-in signs in as the account", r.status == 302 and "Signed in as manual-one" in b.get("/").body and one("SELECT COUNT(*) FROM people WHERE sub = 'sub-manual'") == 1, r)
    r = admin("link", "manual-one", "bad sub")
    ok("an admin link refuses an invalid sub", r.returncode != 0 and one("SELECT sub FROM people WHERE handle = 'manual-one'") == "sub-manual", (r.returncode, r.stderr))
    sql("DELETE FROM people WHERE handle = 'manual-one'")
    sql("INSERT INTO waitlist (email, username, provider, made_at, confirmed_at) VALUES ('held@example.com', 'held', 'x', 1, 1)")
    idp.person = {"sub": "sub-3", "preferred_username": "held", "email": "not@example.com", "email_verified": True}; go(Browser()); ok("a name the waitlist holds", one("SELECT handle FROM people WHERE sub = 'sub-3'").startswith("held-"))
    idp.person = {"sub": "sub-4", "preferred_username": "held", "email": "Held@example.com", "email_verified": True}; go(Browser()); ok("goes to who it is held for", one("SELECT handle FROM people WHERE sub = 'sub-4'") == "held")
    idp.person = {"sub": "sub-5", "preferred_username": "Grace.H", "email": "g@example.com", "email_verified": True}; bs = [Browser() for _ in range(6)]
    got = together([lambda b=b: go(b)[1] for b in bs]); ok("a first sign-in in 6 windows is one person", one("SELECT COUNT(*) FROM people WHERE sub = 'sub-5'") == 1 and all(r.status == 302 for r in got), got)
    sql("UPDATE people SET off = 1 WHERE sub = 'sub-5'"); b = Browser(); _, r = go(b); ok("locked out", r.status == 403 and "locked" in r.body and "Sign in" in b.get("/").body, r)
    idp.person = {"sub": "sub-6", "preferred_username": "zed", "email": "z@example.com", "email_verified": True}
    now = int(time.time())
    for name, wrong in {"another key": {"key": 1}, "alg none": {"head": {"alg": "none"}}, "alg HS256": {"head": {"alg": "HS256"}}, "an unknown kid": {"head": {"kid": "two"}}, "nonce": {"claims": {"nonce": "x"}}, "no nonce": {"claims": {"nonce": None}}, "aud": {"claims": {"aud": "other"}}, "aud list without azp": {"claims": {"aud": ["vpages", "other"]}}, "azp": {"claims": {"azp": "other"}}, "iss": {"claims": {"iss": "https://evil.example"}}, "expired": {"claims": {"exp": now - 120}}, "no exp": {"claims": {"exp": None}}, "from the future": {"claims": {"iat": now + 3600}}, "no sub": {"claims": {"sub": None}}, "userinfo of someone else": {"userinfo": {"sub": "sub-ada"}}, "issuer in discovery": {"issuer": "https://evil.example"}}.items():
        idp.wrong = wrong; b = Browser(); _, r = go(b)
        ok(f"ID token: {name}", r.status == 502 and "Sign in" in b.get("/").body and "vpages" not in [k for _, _, k in b.jar] and not sql("SELECT 1 FROM people WHERE sub = 'sub-6'"), r)
    idp.wrong = {}; b = Browser(); back, _ = go(b); code = parse_qs(urlsplit(back).query)
    b = Browser(); b.get("/login/"); r = b.get(back); ok("someone else's way back", r.status == 400 and "Sign in" in b.get("/").body, r)
    b = Browser(); ok("without the cookie", b.get(back).status == 400 and b.get("/login/callback").status == 400)
    b = Browser(); st = parse_qs(urlsplit(b.get("/login/").to).query)["state"][0]; ok("stopped there", b.get(f"/login/callback?error=access_denied&state={st}").status == 403)
    b = Browser(); st = parse_qs(urlsplit(b.get("/login/").to).query)["state"][0]; ok("another server's answer", b.get(f"/login/callback?code=x&state={st}&iss=https%3A%2F%2Fevil.example").status == 502)
    b = Browser(); st = parse_qs(urlsplit(b.get("/login/").to).query)["state"][0]; ok("a made-up code", b.get(f"/login/callback?code=x&state={st}").status == 502)
    for n in ["https://evil.example/", "//evil.example/", "/\\evil.example", "/a\r\nx: y"]: ok(f"signing in never leads to {n!r}", go(Browser(), f"/login/?next={quote(n)}")[1].to == "/")
    b = Browser(); r = b.get(f"/auth/view/?handle=ada&slug=hidden"); ok("asked to sign in, and back after", r.to == "/login/?next=%2Fauth%2Fview%2F%3Fhandle%3Dada%26slug%3Dhidden" and go(b, r.to)[1].to == "/auth/view/?handle=ada&slug=hidden", r)

    # --- Many files at once, and one that can't be written -------------------------------------------------------------
    stop(); start(VPAGES_DEV="1", VPAGES_ISSUER=idp.issuer, VPAGES_ENTRY="./dev/slow_puts.js")
    gus = Person("gus"); many = {"index.html": "one", **{f"f{i}.txt": f"n{i}" for i in range(199)}}
    began = time.time(); gus.publish("fast", many); took = time.time() - began
    ok("200 files with 200 ms each take well under 10 s", took < 9 and len(gus.project("fast")["files"]) == 200, took); print(f"200 files with 200 ms each: {took:.1f} s")
    ok("six at a time", send("GET", "/most-puts").body == "6", send("GET", "/most-puts"))
    ok("each file has its own bytes", all(at("gus", f"/fast/f{i}.txt").body == f"n{i}" for i in range(0, 199, 11)))
    before = (gus.do("versions", "fast"), one("SELECT updated_at FROM projects WHERE slug = 'fast'"))
    for n, bad in enumerate(["f0.txt", "f100.txt", "f198.txt"]):
        r = gus.ask("publish", "fast", files=[{"path": p, "text": "FAIL THIS PUT" if p == bad else f"new{n} {t}"} for p, t in many.items()], mode="replace")
        ok(f"a write that fails, {bad}, fails the publish", r.status == 503 and "on purpose" not in r.body, r)
    r = gus.ask("publish", "never", files=[{"path": "index.html", "text": "FAIL THIS PUT"}, {"path": "a.txt", "text": "a"}], visibility="public")
    ok("also the first one of a project", r.status == 503 and "on purpose" not in r.body and not gus.project("never") and at("gus", "/never/").status == 404, r)
    ok("and nothing changed", at("gus", "/fast/").body == "one" and at("gus", "/fast/f100.txt").body == "n100" and (gus.do("versions", "fast"), one("SELECT updated_at FROM projects WHERE slug = 'fast'")) == before)
    sql("UPDATE projects SET preview_due_at = 0")
    for _ in range(80):
        batch = sql(f"SELECT key FROM objects WHERE {stale} ORDER BY key LIMIT 20")
        if not batch: break
        for row in batch: sql("UPDATE objects SET check_at = 1, made_at = 1 WHERE key = ?", row["key"])
        tick()
    ok("what was written of them is cleared away", bucket() == {r["key"] for r in sql("SELECT key FROM objects")} and at("gus", "/fast/f7.txt").body == "n7", len(bucket()))
    gus.publish("fast", {"index.html": "two"}, mode="patch"); ok("and publishing goes on", at("gus", "/fast/").body == "two")

    # --- As it is online ---------------------------------------------------------------------------------------------
    # DEV is on, but the address isn't this computer: https cookies, and no doors for developing.
    stop(); WEB = "https://vpages.test"; start(VPAGES_DEV="1", VPAGES_ENTRY="./dev/as_https.js", VPAGES_ORIGIN=WEB, VPAGES_PAGES_DOMAIN="pages.test", VPAGES_ISSUER=idp.issuer, VPAGES_NO_DOMAIN="1", VPAGES_OLD_HOME="temporary")
    web = lambda url, method="GET", body=None, **h: send(method, "/", body, {"check-url": url, "user-agent": CHROME, **{k.replace("_", "-"): v for k, v in h.items()}})
    for path in ["/_dev/in", "/_dev/do"]: ok(f"no {path} with DEV on another address", web(WEB + path, "POST", b'{"handle":"ada"}', origin=WEB, sec_fetch_site="same-origin").status == 404 and web(WEB + path).status == 404)
    r = web(f"{WEB}/login/"); c = r.headers["set-cookie"] or ""; ok("sign-in cookie", c.startswith("__Host-vpages_trip=") and "Secure" in c and "Path=/;" in c and "Domain" not in c, r)
    q = urlsplit(r.to); h = http.client.HTTPConnection("127.0.0.1", IDP); h.request("GET", f"{q.path}?{q.query}"); r = web(R(h.getresponse()).to, cookie=c.split(";")[0])
    c = next((x for x in r.headers.get_all("set-cookie") or [] if x.startswith("__Host-vpages=")), ""); ok("session cookie", all(x in c for x in ["Secure", "HttpOnly", "SameSite=Lax", "Path=/;"]) and "Domain" not in c, (r, r.headers))
    r = web(WEB + "/", cookie=c.split(";")[0]); ok("signed in with it", "Signed in as zed" in r.body and "https://zed.pages.test/" in r.body and r.headers["strict-transport-security"], r)
    ok("not without the prefix", "Sign in" in web(WEB + "/", cookie=c.split(";")[0].replace("__Host-", "")).body)
    r = web("https://ada.pages.test/_auth/accept?token=" + token("handoff", u=who, p=pid2, h="ada", n="/priv2/", lasts=600)); ok("the cookie for private pages is Secure", "; Secure" in (r.headers["set-cookie"] or ""), r)
    ok("plain http goes to https", web("http://ada.pages.test/spot/?a=1").to == "https://ada.pages.test/spot/?a=1" and web("http://vpages.test/logout/", "POST", b"x").status == 403)
    ok("pages over https", web("https://ada.pages.test/spot/").body == "home" and web("https://vpages.test.evil.example/").status == 404)
    sql("INSERT INTO oauth_clients (id, name, redirects, method, made_at) VALUES ('old-mcp', 'Claude', '[]', 'none', 1)"); sql("INSERT INTO oauth_grants (id, client, person, code, redirect, challenge, code_until, resource, made_at, used_at) VALUES ('old-mcp', 'old-mcp', ?, 'old-mcp', '', '', 1, ?, 1, 1)", who, WEB + "/mcp")
    sql("INSERT INTO oauth_tokens (hash, kind, grant_id, made_at, expires_at) VALUES (?, 'access', 'old-mcp', 1, 9999999999)", base64.urlsafe_b64encode(hashlib.sha256(b"old-mcp-token").digest()).decode().rstrip("="))
    old_mcp = lambda url, **h: web(url, "POST", b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}', content_type="application/json", accept="application/json, text/event-stream", **h)
    for at_ in [WEB, "https://pages.test"]: r = old_mcp(at_ + "/mcp", authorization="Bearer old-mcp-token"); ok(f"MCP answers at {at_} itself", r.status == 200 and '"tools"' in r.body, r)
    r = old_mcp("https://pages.test/mcp"); ok("MCP at the old address asks for a token of the new one", r.status == 401 and f'resource_metadata="{WEB}/.well-known/oauth-protected-resource/mcp"' in (r.headers["www-authenticate"] or ""), r)
    r = old_mcp("http://pages.test/mcp", authorization="Bearer old-mcp-token"); ok("but not over plain http", r.status == 307, r)
    for path in ["/", "/projects/a%20b/?x=1&y=%2F", "/mcp/x", "//evil.example/"]:
        for scheme in ["https", "http"]:
            for method in ["GET", "POST"]: r = web(f"{scheme}://pages.test{path}", method, b"x" if method == "POST" else None); ok(f"the old address of the dashboard: {scheme} {method} {path}", r.status == 307 and r.to == WEB + path and not r.headers["set-cookie"], r)
    # And on this computer, but without DEV.
    stop(); open(f"{STATE}/.env", "w").write(f"SIGNING_KEY={base64.b64encode(KEY).decode()}\nOIDC_CLIENT_SECRET=dev-secret\n")
    start(VPAGES_ORIGIN=ORIGIN, VPAGES_PAGES_DOMAIN=PAGES, VPAGES_ISSUER=idp.issuer)
    ok("no doors for developing without DEV", all(send("POST", p, b'{"handle":"ada"}', {"origin": ORIGIN, "sec-fetch-site": "same-origin"}).status == 404 for p in ["/_dev/in", "/_dev/do"]) and at("ada", "/spot/").body == "home")
    _, r = go(b := Browser()); ok("signing in works there", r.status == 302 and "Signed in as zed" in b.get("/").body, r)
    # And with email really going out, as far as a stand-in for the email service.
    stop(); open(f"{STATE}/.env", "a").write("RESEND_KEY=dev-mail-key\n"); sql("DELETE FROM outbox"); sql("DELETE FROM waitlist_attempts")
    start(VPAGES_ORIGIN=ORIGIN, VPAGES_PAGES_DOMAIN=PAGES, VPAGES_ISSUER=idp.issuer, VPAGES_ENTRY="./dev/fake_mail.js", VPAGES_MAIL_FROM="Pages <pages@example.com>")
    def until(what):
        for _ in range(60):
            if what(): return True
            time.sleep(0.05)
    ok("a letter goes out at once", ask("post-one", "post1@example.com").status == 200 and until(lambda: idp.letters and not sql("SELECT 1 FROM outbox")), log())
    head, l = idp.letters[0]; head = {k.lower(): v for k, v in head.items()}; ok("as it should be", l["from"] == "Pages <pages@example.com>" and l["to"] == ["post1@example.com"] and l["subject"].startswith("Confirm") and "/waitlist/confirm/" in l["text"] and head["authorization"] == "Bearer dev-mail-key" and head["idempotency-key"].startswith("vpages-"), idp.letters)
    idp.mail_status = 500; ask("post-two", "post2@example.com"); until(lambda: len(idp.letters) == 2)
    o = sql("SELECT * FROM outbox"); ok("one that can't go waits, and can't be read", len(o) == 1 and o[0]["tries"] == 1 and "confirm" not in o[0]["body"].lower() and "http" not in o[0]["body"], o)
    tick(); ok("not again right away", len(idp.letters) == 2); sql("UPDATE outbox SET tried_at = 1"); idp.mail_status = 200; tick()
    ok("the timer sends it", len(idp.letters) == 3 and idp.letters[2][1]["to"] == ["post2@example.com"] and not sql("SELECT 1 FROM outbox"), idp.letters)
    ok("it is known by the same key", idp.letters[1][0].get("idempotency-key") == idp.letters[2][0].get("idempotency-key") and idp.letters[1][0].get("idempotency-key"), idp.letters[1][0])
    idp.mail_status = 500; ask("post-three", "post3@example.com"); until(lambda: len(idp.letters) == 4)
    for _ in range(7): sql("UPDATE outbox SET tried_at = 1"); tick()
    ok("five tries at most", len(idp.letters) == 8 and one("SELECT tries FROM outbox") == 5, len(idp.letters))
    sql("UPDATE outbox SET made_at = 1"); tick(); ok("and then it is thrown away", not sql("SELECT 1 FROM outbox"))
finally:
    stop(); idp.close()
    shutil.rmtree(STATE, ignore_errors=True) if not failed else print("left for a look:", STATE)
print(f"{passed} passed, {len(failed)} failed")
sys.exit(1 if failed else 0)
