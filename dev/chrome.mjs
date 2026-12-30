// Browser Run on this computer: opens the Chrome that is installed here, each session a browser of its own, and hands on
// its socket. At the same addresses as Miniflare's own, whose Chrome isn't made for every computer. Usage: node dev/chrome.mjs
import { spawn } from "node:child_process";
import { existsSync, mkdtempSync, rmSync } from "node:fs";
import http from "node:http";
import net from "node:net";
import { tmpdir } from "node:os";
import { delimiter, join } from "node:path";

const PORT = 8822;
const CHROME = process.env.CHROME || ["google-chrome-stable", "google-chrome", "chromium", "chromium-browser"].flatMap((name) => process.env.PATH.split(delimiter).map((folder) => join(folder, name))).find(existsSync);
if (!CHROME) throw new Error("no Chrome here: say where it is in CHROME");
const open = new Map();

function launch(keepAlive) {
	const folder = mkdtempSync(join(tmpdir(), "vpages-chrome-"));
	const chrome = spawn(CHROME, ["--headless=new", "--remote-debugging-port=0", `--user-data-dir=${folder}`, "--no-first-run", "--no-default-browser-check", "--disable-background-networking", "--disable-component-update", "--disable-sync", "--disable-extensions", "--disable-popup-blocking", "--hide-scrollbars", "--mute-audio", "about:blank"], { stdio: ["ignore", "ignore", "pipe"], detached: true });
	const id = crypto.randomUUID(), one = { id, folder, seen: Date.now(), keepAlive, at: null };
	one.over = new Promise((done) => ["exit", "error"].forEach((how) => chrome.once(how, () => {
		open.delete(id);
		rmSync(folder, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
		done();
	})));
	one.end = () => { try { process.kill(-chrome.pid, "SIGKILL"); } catch {} return one.over; };
	open.set(id, one);
	return new Promise((done, failed) => {
		let said = "";
		one.over.then(() => failed(new Error(said.slice(0, 500))));
		chrome.stderr.on("data", (data) => {
			said = (said + data).slice(-5000);
			const found = /ws:\/\/([^:]+):(\d+)(\S+)/.exec(said);
			if (found && !one.at) { one.at = { host: found[1], port: Number(found[2]), path: found[3] }; done(one); }
		});
	});
}

// Browser Run closes one that nobody talked to for as long as was asked for.
setInterval(() => { for (const one of open.values()) if (Date.now() - one.seen > one.keepAlive) one.end(); }, 500);

const server = http.createServer(async (req, res) => {
	const url = new URL(req.url, "http://x"), id = url.pathname.split("/")[4];
	const say = (status, what) => res.writeHead(status, { "content-type": "application/json" }).end(JSON.stringify(what));
	try {
		if (req.method === "POST" && url.pathname === "/v1/devtools/browser") return say(200, { sessionId: (await launch(Number(url.searchParams.get("keep_alive")) || 60_000)).id });
		if (req.method === "GET" && url.pathname === "/v1/sessions") return say(200, { sessions: [...open.keys()].map((sessionId) => ({ sessionId })) });
		if (req.method === "DELETE" && open.has(id)) { await open.get(id).end(); return say(200, { status: "closed" }); }
		say(404, {});
	} catch (e) { say(500, { error: String(e) }); }
});
server.on("upgrade", (req, from, head) => {
	const one = open.get(req.url.split("/")[4]);
	if (!one) return from.destroy();
	const to = net.connect(one.at.port, one.at.host, () => {
		to.write(`GET ${one.at.path} HTTP/1.1\r\nHost: ${one.at.host}:${one.at.port}\r\n` + ["upgrade", "connection", "sec-websocket-key", "sec-websocket-version", "sec-websocket-extensions"].filter((h) => req.headers[h]).map((h) => `${h}: ${req.headers[h]}\r\n`).join("") + "\r\n");
		to.write(head);
		from.pipe(to).pipe(from);
	});
	for (const s of [from, to]) s.on("data", () => (one.seen = Date.now())).on("error", () => {}).on("close", () => { from.destroy(); to.destroy(); });
});
server.listen(PORT, "127.0.0.1", () => console.log(`Chrome at http://localhost:${PORT}`));
const stop = async () => { await Promise.all([...open.values()].map((one) => one.end())); process.exit(); };
process.on("SIGTERM", stop).on("SIGINT", stop);
