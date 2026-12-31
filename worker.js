// The Worker: zero-import step-based blood-web app (`build/worker.js`) plus vPages's own edge glue:
// streaming files straight from R2, direct uploads without copying through Blood, the dashboard's own
// static files, counting views and sending email after the response, and the scheduled timer.
import { createApp } from "./build/worker.js";
import { files, version } from "./build/static.js";
import { pictures } from "./previews.js";

const dec = new TextDecoder();

function decodeParts(b) {
	const v = new DataView(b.buffer, b.byteOffset, b.byteLength);
	let at = 0;
	const n = v.getUint32(at, true); at += 4;
	const parts = [];
	for (let i = 0; i < n; i++) {
		const len = v.getUint32(at, true); at += 4;
		parts.push(b.slice(at, at + len)); at += len;
	}
	return parts;
}

const SIGN_ALGS = {
	RS256: { import: { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" }, verify: { name: "RSASSA-PKCS1-v1_5" }, kty: "RSA" },
	ES256: { import: { name: "ECDSA", namedCurve: "P-256" }, verify: { name: "ECDSA", hash: "SHA-256" }, kty: "EC" },
};

async function aesKey(raw, usage) {
	if (raw.length !== 32) throw new Error("the key must be 32 bytes");
	return crypto.subtle.importKey("raw", raw, "AES-GCM", false, [usage]);
}

const actions = {
	async r2_put_all(payload, { env }) {
		const v = new DataView(payload.buffer, payload.byteOffset, payload.byteLength);
		let at = 0;
		const bytes = () => { const n = v.getUint32(at, true); at += 4; const s = payload.slice(at, at + n); at += n; return s; };
		const str = () => dec.decode(bytes());
		const binding = str();
		const bucket = env?.[binding];
		if (typeof bucket?.put !== "function") throw new Error(`no R2 bucket bound as ${binding}`);
		const count = v.getUint32(at, true); at += 4;
		const items = Array.from({ length: count }, () => ({ key: str(), contentType: str(), body: bytes() }));
		let next = 0, stopped = null;
		const worker = async () => {
			while (!stopped && next < items.length) {
				const item = items[next++];
				try {
					await bucket.put(item.key, item.body, { httpMetadata: { contentType: item.contentType } });
				} catch (e) {
					stopped ??= e;
				}
			}
		};
		await Promise.all(Array.from({ length: Math.min(6, items.length) }, worker));
		if (stopped) throw stopped;
		return new Uint8Array(0);
	},
	crypto_random(payload) {
		const len = Number(dec.decode(payload));
		if (!Number.isInteger(len) || len < 1 || len > 1024) throw new Error("random: 1 to 1024 bytes");
		return crypto.getRandomValues(new Uint8Array(len));
	},
	async crypto_verify(payload) {
		const [algBytes, jwkBytes, sig, data] = decodeParts(payload);
		const alg = SIGN_ALGS[dec.decode(algBytes)];
		if (!alg) throw new Error("unknown signing algorithm");
		const jwk = JSON.parse(dec.decode(jwkBytes));
		if (jwk.kty !== alg.kty) throw new Error("the key isn't for this algorithm");
		const pub = alg.kty === "RSA" ? { kty: "RSA", n: jwk.n, e: jwk.e } : { kty: "EC", crv: jwk.crv, x: jwk.x, y: jwk.y };
		const key = await crypto.subtle.importKey("jwk", pub, alg.import, false, ["verify"]);
		return new Uint8Array([(await crypto.subtle.verify(alg.verify, key, sig, data)) ? 1 : 0]);
	},
	async crypto_seal(payload) {
		const [key, about, data] = decodeParts(payload);
		const iv = crypto.getRandomValues(new Uint8Array(12));
		const ct = new Uint8Array(await crypto.subtle.encrypt({ name: "AES-GCM", iv, additionalData: about }, await aesKey(key, "encrypt"), data));
		const out = new Uint8Array(12 + ct.length);
		out.set(iv, 0);
		out.set(ct, 12);
		return out;
	},
	async crypto_open(payload) {
		const [key, about, sealed] = decodeParts(payload);
		if (sealed.length < 28) throw new Error("too short");
		const iv = sealed.subarray(0, 12), ct = sealed.subarray(12);
		return new Uint8Array(await crypto.subtle.decrypt({ name: "AES-GCM", iv, additionalData: about }, await aesKey(key, "decrypt"), ct));
	},
};

const appFetch = createApp({ maxSteps: 8192, maxRequestBytes: 32 * 1024 * 1024, maxFetchBytes: 32 * 1024 * 1024, actions });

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
	return appFetch(new Request(`${env.APP_ORIGIN}/_inside/${path}`, { method: "POST", headers: all, body }), env, ctx);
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
		const at = event.scheduledTime ? Math.floor(new Date(event.scheduledTime).getTime() / 1000) : Math.floor(Date.now() / 1000);
		const done = await inside(env, ctx, "tidy", { now: at });
		// Letters that couldn't go out right away.
		const sent = await inside(env, ctx, "mail", { now: at });
		const drawn = await pictures(env, ctx, (path, more) => inside(env, ctx, path, { ...more, now: at }), (job, method, url) => shown(env, ctx, job, method, url));
		if (done.status !== 200 || sent.status !== 200 || !drawn) throw new Error("the timer's work wasn't done, see the line above");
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
			const first = await appFetch(new Request(request.url, { method, headers: new Headers([...headers, ["x-vpages-bare", "1"]]) }), env, ctx);
			if (first.status !== 204) response = first;
		}
		const most = mcp ? MOST_MCP : home && url.pathname.startsWith("/_dev/") && env.DEV === "1" ? MOST_DEV : picture ? MOST_PICTURE : MOST;
		const take = async () => {
			const body = await start(request, most);
			if (!body && !picture) return plain(413, "Too large\n");
			if (!body) headers.set("x-vpages-over", "1");
			return appFetch(new Request(request.url, { method, headers, body }), env, ctx);
		};
		response ??= await (mcp ? inTurn(request, most, take) : take());
	}
	response ??= await appFetch(new Request(request.url, { method, headers }), env, ctx);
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
	const got = await appFetch(new Request(at, { method: method === "GET" ? "GET" : "HEAD", headers: { "x-vpages-now": seconds(), "x-vpages-draw": `${id}/${version}` } }), env, ctx);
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
