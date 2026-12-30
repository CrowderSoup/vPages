// The Worker: blood-web's (`build/worker.js`) with D1, R2, Crypto and Fetch (`packages/cf_host`), plus vPages's own
// edge glue: streaming files straight from R2, direct uploads without copying through Blood, the dashboard's own
// static files, counting views and sending email after the response, and the scheduled timer.
import app from "./build/worker.js";
import { files, version } from "./build/static.js";
import { pictures } from "./previews.js";

/** What this file and the app tell each other. Nobody else gets to say any of it. */
const OWN = "x-vpages-";
const TIMEOUT = 10_000;
/** The most a request to the dashboard may carry. Publishing with everything in one request is only there in development. */
const MOST = 1_000_000;
const MOST_DEV = 30_000_000;
/** Settings can carry a picture. It may have 2 MB; a little more gets through, so that the app can say what is wrong. */
const MOST_PICTURE = 3_000_000;
/** A message to /mcp: a file of 5 MB in base64, and some room. Only taken from someone with a good token. */
const MOST_MCP = 8 * 1024 * 1024;
const send = globalThis.fetch;

// Only the sign-in server, the one that sends email and a DNS server are ever asked anything. They get ten seconds, and can't send us on.
globalThis.fetch = (input, init = {}) => send(input, { ...init, redirect: "manual", signal: AbortSignal.timeout(TIMEOUT) });

const seconds = () => String(Math.floor(Date.now() / 1000));
const plain = (status, text) => new Response(text, { status, headers: { "content-type": "text/plain; charset=utf-8", "x-content-type-options": "nosniff", "cache-control": "no-store" } });

function inside(env, ctx, path, { body, headers, now } = {}) {
	const all = new Headers(headers);
	all.set("x-vpages-inside", "1");
	all.set("x-vpages-now", String(now ?? seconds()));
	return app.fetch(new Request(`${env.APP_ORIGIN}/_inside/${path}`, { method: "POST", headers: all, body }), env, ctx);
}

async function openState(env) {
	if (!env.DB) return "unopened";
	try {
		const row = await env.DB.prepare("SELECT opened_at, closed_at FROM move_guard WHERE id = 1 LIMIT 1").first();
		if (!row || !row.opened_at) return "unopened";
		if (row.closed_at) return "closed";
		return "open";
	} catch {
		return "unopened";
	}
}

// --- The nightly export: by the timer, or now because the operator asked ---

/** Longer than a timer may run (15 minutes). One that began before that was cut off, and the next takes over from it. */
const EXPORT_MOST = 960_000;

/** Every export goes through here, so that two never run together. `make` does the work. */
async function exportOnce(env, make) {
	const now = Date.now();
	const mine = await env.DB.prepare("INSERT INTO export_job (id, state, started_ms) VALUES (1, 'running', ?1) ON CONFLICT (id) DO UPDATE SET state = 'running', asked = 0, started_ms = ?1, error = '' WHERE NOT (state = 'running' AND started_ms > ?2)").bind(now, now - EXPORT_MOST).run();
	if (!mine.meta.changes) return console.log("vpages: an export is running already");
	const ended = (state, error) => env.DB.prepare("UPDATE export_job SET state = ?, error = ? WHERE id = 1 AND started_ms = ?").bind(state, error, now).run();
	try {
		await make();
		await ended("done", "");
	} catch (e) {
		try { await ended("failed", String(e?.message ?? e).slice(0, 200)); } catch {}
		throw e;
	}
}

const exportAsked = async (env) => (await env.DB.prepare("SELECT asked FROM export_job WHERE id = 1").first())?.asked === 1;

/** The key of the move, compared in constant time. Without a proper one set there is no door. */
async function moveKey(request, env) {
	const want = String(env.LOADER_TOKEN ?? ""), got = request.headers.get("x-loader-token") ?? "";
	if (want.length < 32 || !got) return false;
	const digest = (s) => crypto.subtle.digest("SHA-256", new TextEncoder().encode(s));
	return crypto.subtle.timingSafeEqual(await digest(want), await digest(got));
}

/** POST /_load/export_now, for move/export_now.py: {"action":"ask"} wants an export now, and the minute timer makes it; anything else
 * says how it goes. Never what is in it. Nothing without the key: then it is an address like any other that isn't there. */
async function exportNow(request, env) {
	if (!(await moveKey(request, env))) return null;
	const say = (status, body) => new Response(JSON.stringify(body) + "\n", { status, headers: { "content-type": "application/json", "cache-control": "no-store" } });
	if (request.method !== "POST") return say(405, { error: "POST only" });
	let ask = false;
	try { ask = (await request.json())?.action === "ask"; } catch {}
	if (ask) {
		if ((await openState(env)) !== "open") return say(409, { error: "vPages isn't open, and only an open app makes an export" });
		const res = await env.DB.prepare("INSERT INTO export_job (id, asked) VALUES (1, 1) ON CONFLICT (id) DO UPDATE SET asked = 1 WHERE NOT (state = 'running' AND started_ms > ?)").bind(Date.now() - EXPORT_MOST).run();
		if (!res.meta.changes) return say(409, { error: "an export is running" });
	}
	const job = await env.DB.prepare("SELECT asked, state, error FROM export_job WHERE id = 1").first();
	return say(ask ? 202 : 200, job?.asked ? { state: "asked", error: "" } : { state: job?.state ?? "none", error: job?.error ?? "" });
}

function nonempty(v) { return typeof v === "string" && v.trim().length > 0; }
function signingKeyOk(v) {
	if (!nonempty(v)) return false;
	try { return atob(v).length >= 32; } catch { return false; }
}
function requireSettings(env) {
	const missing = [];
	for (const k of ["APP_ORIGIN", "PAGES_DOMAIN", "ISSUER", "OIDC_CLIENT_ID", "OIDC_CLIENT_SECRET", "MAIL_FROM"]) if (!nonempty(env[k])) missing.push(k);
	if (!signingKeyOk(env.SIGNING_KEY)) missing.push("SIGNING_KEY (32 random bytes in base64)");
	if (!env.DB) missing.push("DB");
	if (!env.FILES) missing.push("FILES");
	const origin = String(env.APP_ORIGIN ?? "");
	const local = origin.startsWith("http://localhost") || origin.startsWith("http://127.0.0.1");
	if (!local && !nonempty(env.RESEND_KEY) && String(env.MAIL_KEPT ?? "") !== "1") missing.push("RESEND_KEY");
	if (missing.length) throw new Error("vPages refuses to start without settings: " + missing.join(", "));
}

export default {
	async fetch(request, env, ctx) {
		requireSettings(env);
		const url = new URL(request.url);
		if (url.pathname === "/_load/export_now") {
			const said = await exportNow(request, env);
			if (said) return said;
		}
		const state = await openState(env);
		if (state !== "open") {
			return new Response(JSON.stringify({ error: { code: "unavailable", message: state === "closed" ? "vPages is closed" : "vPages is not open yet" } }) + "\n", {
				status: 503,
				headers: { "content-type": "application/json", "cache-control": "no-store", "retry-after": "60" },
			});
		}
		// The dashboard used to be at the bare domain of people's pages. 307 and 308 keep the method and the body.
		if (env.OLD_HOME && url.host === env.PAGES_DOMAIN && url.origin !== env.APP_ORIGIN) {
			// Programs that still have the old MCP address are answered here: sent on to another host, they leave their token behind.
			if (url.protocol === "https:" && /^\/mcp\/?$/.test(url.pathname)) {
				const there = new URL(env.APP_ORIGIN + url.pathname + url.search);
				return respond(new Request(there, request), env, ctx, there, true);
			}
			return new Response(null, { status: env.OLD_HOME === "permanent" ? 308 : 307, headers: { location: env.APP_ORIGIN + url.pathname + url.search, "cache-control": "no-store" } });
		}
		if (env.APP_ORIGIN.startsWith("https:") && url.protocol === "http:") {
			// Nothing but a look is taken over plain http.
			if (request.method !== "GET" && request.method !== "HEAD") return plain(403, "Use https.\n");
			url.protocol = "https:";
			return Response.redirect(url.href, 301);
		}
		const home = url.origin === env.APP_ORIGIN;
		if (home && url.pathname.startsWith("/static/")) return fixed(request, url.pathname.slice(8));
		if (home && url.pathname.startsWith("/_upload/")) return upload(request, env, ctx, url.pathname.slice(9));
		return respond(request, env, ctx, url, home);
	},
	async scheduled(event, env, ctx) {
		requireSettings(env);
		if ((await openState(env)) !== "open") return;
		const cron = String(event.cron ?? "");
		const at = event.scheduledTime ? Math.floor(new Date(event.scheduledTime).getTime() / 1000) : Math.floor(Date.now() / 1000);
		const backup = () => exportOnce(env, async () => {
			const out = await inside(env, ctx, "export", { now: at });
			if (out.status !== 200) {
				let detail = "";
				try { detail = (await out.text()).slice(0, 200); } catch {}
				throw new Error(`export failed with HTTP ${out.status}${detail ? `: ${detail}` : ""}`);
			}
		});
		if (cron && cron !== "* * * * *") return backup();
		// The operator waits for one. When it fails, the minute's own work is still done.
		let failed;
		if (await exportAsked(env)) await backup().catch((e) => { failed = e; });
		const done = await inside(env, ctx, "tidy", { now: at });
		// Letters that couldn't go out right away.
		const sent = await inside(env, ctx, "mail", { now: at });
		const drawn = await pictures(env, ctx, (path, more) => inside(env, ctx, path, { ...more, now: at }), (job, method, url) => shown(env, ctx, job, method, url));
		if (done.status !== 200 || sent.status !== 200 || !drawn) throw new Error("the timer's work wasn't done, see the line above");
		if (failed) throw failed;
	},
};

// A Worker has 128 MB for everything it does at once, and a big request is in there a few times over. So only some of them
// are taken in together, and the others wait a moment. Everyone asks again by themselves, because one request can't wake
// another in a Worker.
const BIG = 1_000_000;
const BIG_AT_ONCE = 24_000_000;
let big = 0;

/** Does `work` when there is room for this request's body. Only for those that have shown a good token: a stranger could
 * send theirs slowly and keep everyone else waiting. */
async function inTurn(request, most, work) {
	const size = Math.min(Number(request.headers.get("content-length") ?? most), most);
	if (size <= BIG) return work();
	for (let n = 0; big > 0 && big + size > BIG_AT_ONCE; n++) {
		if (n === 250) return new Response("Too many big requests at once. Try again in a moment.\n", { status: 503, headers: { "retry-after": "5", "content-type": "text/plain; charset=utf-8", "cache-control": "no-store" } });
		await new Promise((done) => setTimeout(done, 80 + Math.random() * 40));
	}
	big += size;
	try {
		return await work();
	} finally {
		big -= size;
	}
}

async function respond(request, env, ctx, url, home) {
	const { method } = request;
	if (home && !["GET", "HEAD", "POST"].includes(method)) return plain(405, "Method Not Allowed\n");
	// People's addresses only show things. The app says so itself, but only knows two methods.
	if (!home && method !== "GET" && method !== "HEAD") return new Response("Method Not Allowed\n", { status: 405, headers: { allow: "GET, HEAD", "content-type": "text/plain; charset=utf-8" } });
	const headers = new Headers(request.headers);
	for (const name of [...headers.keys()]) if (name.startsWith(OWN)) headers.delete(name);
	headers.set("x-vpages-now", seconds());
	headers.set("x-vpages-static", version);
	let response;
	if (method === "POST") {
		const picture = home && (url.pathname === "/_settings/" || url.pathname === "/_profile");
		const mcp = home && /^\/mcp\/?$/.test(url.pathname);
		if (mcp) {
			// The token is looked at before any of the body is read.
			const first = await app.fetch(new Request(request.url, { method, headers: new Headers([...headers, ["x-vpages-bare", "1"]]) }), env, ctx);
			if (first.status !== 204) response = first;
		}
		const most = mcp ? MOST_MCP : home && url.pathname.startsWith("/_dev/") && env.DEV === "1" ? MOST_DEV : picture ? MOST_PICTURE : MOST;
		const take = async () => {
			const body = await start(request, most);
			if (!body && !picture) return plain(413, "Too large\n");
			if (!body) headers.set("x-vpages-over", "1");
			return app.fetch(new Request(request.url, { method, headers, body }), env, ctx);
		};
		response ??= await (mcp ? inTurn(request, most, take) : take());
	}
	response ??= await app.fetch(new Request(request.url, { method, headers }), env, ctx);
	const out = new Headers(response.headers);
	const file = out.get("x-vpages-file"), seen = out.get("x-vpages-view"), mail = out.has("x-vpages-mail");
	for (const name of [...out.keys()]) if (name.startsWith(OWN)) out.delete(name);
	let content = response.body;
	if (file) {
		await content?.cancel();
		content = null;
		if (method === "GET") {
			let found;
			try {
				found = await env.FILES.get(file);
			} catch (e) {
				console.error(`FILES: ${file} could not be read:`, e?.message ?? e);
				return plain(503, "Service Unavailable\n");
			}
			if (!found) {
				console.error(`FILES: ${file} is missing`);
				return plain(503, "Service Unavailable\n");
			}
			content = found.body;
		}
	}
	if (seen) ctx.waitUntil(count(env, ctx, request, url, seen).catch((e) => console.error(`stats: ${e}`)));
	if (mail) ctx.waitUntil(inside(env, ctx, "mail").catch((e) => console.error(`mail: ${e}`)));
	if (!out.has("x-content-type-options")) out.set("x-content-type-options", "nosniff");
	if (!out.has("referrer-policy")) out.set("referrer-policy", "strict-origin-when-cross-origin");
	// Cloudflare puts its own analytics script into pages, sometimes also when that is switched off. We promise that nothing
	// is added to people's pages, and this is what it listens to.
	if (/^text\/html/i.test(out.get("content-type") ?? "")) out.set("cache-control", [out.get("cache-control"), "no-transform"].filter(Boolean).join(", "));
	if (env.APP_ORIGIN.startsWith("https:")) out.set("strict-transport-security", "max-age=63072000");
	return new Response([204, 304].includes(response.status) ? null : content, { status: response.status, headers: out });
}

/** What a page asks for at its own address while its picture is taken: only what is in that version of that project. */
async function shown(env, ctx, { id, version }, method, url) {
	const at = new URL(url);
	at.protocol = new URL(env.APP_ORIGIN).protocol;
	const got = await app.fetch(new Request(at, { method: method === "GET" ? "GET" : "HEAD", headers: { "x-vpages-now": seconds(), "x-vpages-draw": `${id}/${version}` } }), env, ctx);
	const headers = new Headers(got.headers), file = headers.get("x-vpages-file");
	for (const name of [...headers.keys()]) if (name.startsWith(OWN)) headers.delete(name);
	if (!file) return { status: got.status, headers, size: 0, bytes: async () => new Uint8Array(await got.arrayBuffer()) };
	return { status: got.status, headers, size: method === "GET" ? Number(headers.get("content-length")) : 0, bytes: async () => new Uint8Array((method === "GET" && (await (await env.FILES.get(file))?.arrayBuffer())) || 0) };
}

function count(env, ctx, request, url, seen) {
	const headers = { "x-vpages-seen": seen, "x-vpages-at": url.host.slice(0, -env.PAGES_DOMAIN.length - 1), "x-vpages-ip": request.headers.get("cf-connecting-ip") ?? "" };
	for (const name of ["user-agent", "referer"]) headers[name] = request.headers.get(name) ?? "";
	return inside(env, ctx, "view", { headers });
}

/** The dashboard's stylesheets, scripts and fonts. People's profile cards use them from here too. */
function fixed(request, path) {
	if (request.method !== "GET" && request.method !== "HEAD") return plain(405, "Method Not Allowed\n");
	const at = path.indexOf("/"), name = path.slice(at + 1);
	if (at < 0 || !Object.hasOwn(files, name)) return plain(404, "Not Found\n");
	const [type, bytes] = files[name];
	// A page from before a deploy still finds its files, but then nobody keeps them.
	const kept = path.slice(0, at) === version ? "public, max-age=31536000, immutable" : "no-store";
	const headers = { "content-type": type, "cache-control": kept, "x-content-type-options": "nosniff", "access-control-allow-origin": "*", "content-security-policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox" };
	return new Response(request.method === "HEAD" ? null : Uint8Array.fromBase64(bytes), { headers });
}

/** The body, or nothing when it is over `most` bytes. No more than that is ever held. */
async function start(request, most) {
	if (Number(request.headers.get("content-length")) > most) return null;
	const chunks = [];
	let size = 0;
	for await (const chunk of request.body ?? []) {
		size += chunk.length;
		if (size > most) return null;
		chunks.push(chunk);
	}
	const all = new Uint8Array(size);
	let at = 0;
	for (const chunk of chunks) {
		all.set(chunk, at);
		at += chunk.length;
	}
	return all;
}

/** One file to an address from create_upload. The address is the key, so no cookie is looked at. */
async function upload(request, env, ctx, token) {
	if (request.method !== "PUT" && request.method !== "POST") return plain(405, "Method Not Allowed\n");
	if (!/^[\w-]{43}$/.test(token)) return plain(404, "Not Found\n");
	const begun = await inside(env, ctx, "upload", { body: token });
	if (begun.status !== 200) {
		if (begun.status === 404) return plain(404, "Not Found\n");
		if (begun.status === 503) return new Response(begun.body, { status: 503, headers: { "content-type": begun.headers.get("content-type") ?? "text/plain; charset=utf-8", "cache-control": "no-store", "x-content-type-options": "nosniff", "retry-after": begun.headers.get("retry-after") ?? "5" } });
		return plain(500, "Internal Server Error\n");
	}
	const { id, key, most } = await begun.json();
	return inTurn(request, most, async () => {
		const body = await start(request, most);
		if (!body) return plain(400, "That file is over the per-file size cap.");
		const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", body)).toHex();
		try {
			await env.FILES.put(key, body, { httpMetadata: { contentType: "application/octet-stream" } });
		} catch (e) {
			console.error(`FILES: upload ${id} could not be written:`, e?.message ?? e);
			return plain(503, "Service Unavailable\n");
		}
		const done = await inside(env, ctx, "uploaded", { body: JSON.stringify({ id, key, size: body.length, sha256: digest }) });
		if (done.status === 200 || done.status === 404 || done.status === 503) return new Response(done.body, { status: done.status, headers: { "content-type": done.headers.get("content-type"), "cache-control": "no-store", "x-content-type-options": "nosniff", ...(done.status === 503 ? { "retry-after": done.headers.get("retry-after") ?? "5" } : {}) } });
		return plain(500, "Internal Server Error\n");
	});
}
