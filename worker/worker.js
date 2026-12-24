// The Worker: Artery's, plus what it can't do yet. That is sending files straight from R2, taking uploads without copying
// them through Blood, counting a view after the page is out, and the timer.
import app from "./build/worker.js";

/** What this file and the app tell each other. Nobody else gets to say any of it. */
const OWN = "x-vpages-";
const TIMEOUT = 10_000;
/** The most a request to the dashboard may carry. Publishing with everything in one request is only there in development. */
const MOST = 1_000_000;
const MOST_DEV = 30_000_000;
/** A message to /mcp: a file of 5 MB in base64, and some room. Only taken from someone with a good token. */
const MOST_MCP = 8 * 1024 * 1024;
const send = globalThis.fetch;

// Only the sign-in server is ever asked anything. It gets ten seconds, and can't send us anywhere else.
globalThis.fetch = (input, init = {}) => send(input, { ...init, redirect: "manual", signal: AbortSignal.timeout(TIMEOUT) });

const seconds = () => String(Math.floor(Date.now() / 1000));
const plain = (status, text) => new Response(text, { status, headers: { "content-type": "text/plain; charset=utf-8", "x-content-type-options": "nosniff", "cache-control": "no-store" } });

function inside(env, ctx, path, { body, headers } = {}) {
	const all = new Headers(headers);
	all.set("x-vpages-inside", "1");
	all.set("x-vpages-now", seconds());
	return app.fetch(new Request(`${env.APP_ORIGIN}/_inside/${path}`, { method: "POST", headers: all, body }), env, ctx);
}

export default {
	async fetch(request, env, ctx) {
		const url = new URL(request.url);
		if (env.APP_ORIGIN.startsWith("https:") && url.protocol === "http:") {
			// Nothing but a look is taken over plain http.
			if (request.method !== "GET" && request.method !== "HEAD") return plain(403, "Use https.\n");
			url.protocol = "https:";
			return Response.redirect(url.href, 301);
		}
		const home = url.origin === env.APP_ORIGIN;
		if (home && url.pathname.startsWith("/_upload/")) return upload(request, env, ctx, url.pathname.slice(9));
		return respond(request, env, ctx, url, home);
	},
	async scheduled(event, env, ctx) {
		const done = await inside(env, ctx, "tidy");
		if (done.status !== 200) throw new Error("tidying didn't work, see the line above");
	},
};

async function respond(request, env, ctx, url, home) {
	const { method } = request;
	if (home && !["GET", "HEAD", "POST"].includes(method)) return plain(405, "Method Not Allowed\n");
	// People's addresses only show things. The app says so itself, but only knows two methods.
	if (!home && method !== "GET" && method !== "HEAD") return new Response("Method Not Allowed\n", { status: 405, headers: { allow: "GET, HEAD", "content-type": "text/plain; charset=utf-8" } });
	const headers = new Headers(request.headers);
	for (const name of [...headers.keys()]) if (name.startsWith(OWN)) headers.delete(name);
	headers.set("x-vpages-now", seconds());
	let body, response;
	if (method === "POST") {
		const mcp = home && /^\/mcp\/?$/.test(url.pathname);
		if (mcp) {
			// The token is looked at before any of the body is read.
			const first = await app.fetch(new Request(request.url, { method, headers: new Headers([...headers, ["x-vpages-bare", "1"]]) }), env, ctx);
			if (first.status !== 204) response = first;
		}
		if (!response) {
			body = await start(request, mcp ? MOST_MCP : home && url.pathname.startsWith("/_dev/") && env.DEV === "1" ? MOST_DEV : MOST);
			if (!body) return plain(413, "Too large\n");
		}
	}
	response ??= await app.fetch(new Request(request.url, { method, headers, body }), env, ctx);
	const out = new Headers(response.headers);
	const file = out.get("x-vpages-file"), seen = out.get("x-vpages-view");
	for (const name of [...out.keys()]) if (name.startsWith(OWN)) out.delete(name);
	let content = response.body;
	if (file) {
		await content?.cancel();
		content = null;
		if (method === "GET") {
			const found = await env.FILES.get(file);
			if (!found) {
				console.error(`FILES: ${file} is missing`);
				return plain(500, "Internal Server Error\n");
			}
			content = found.body;
		}
	}
	if (seen) ctx.waitUntil(count(env, ctx, request, url, seen).catch((e) => console.error(`stats: ${e}`)));
	if (!out.has("x-content-type-options")) out.set("x-content-type-options", "nosniff");
	if (!out.has("referrer-policy")) out.set("referrer-policy", "strict-origin-when-cross-origin");
	if (env.APP_ORIGIN.startsWith("https:")) out.set("strict-transport-security", "max-age=63072000");
	return new Response([204, 304].includes(response.status) ? null : content, { status: response.status, headers: out });
}

function count(env, ctx, request, url, seen) {
	const headers = { "x-vpages-seen": seen, "x-vpages-at": url.host.slice(0, -env.PAGES_DOMAIN.length - 1), "x-vpages-ip": request.headers.get("cf-connecting-ip") ?? "" };
	for (const name of ["user-agent", "referer"]) headers[name] = request.headers.get(name) ?? "";
	return inside(env, ctx, "view", { headers });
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
	if (begun.status !== 200) return begun.status === 404 ? plain(404, "Not Found\n") : plain(500, "Internal Server Error\n");
	const { id, key, most } = await begun.json();
	const body = await start(request, most);
	if (!body) return plain(400, "That file is over the per-file size cap.");
	const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", body)).toHex();
	await env.FILES.put(key, body, { httpMetadata: { contentType: "application/octet-stream" } });
	const done = await inside(env, ctx, "uploaded", { body: JSON.stringify({ id, key, size: body.length, sha256: digest }) });
	return done.status === 200 || done.status === 404 ? new Response(done.body, { status: done.status, headers: { "content-type": done.headers.get("content-type"), "cache-control": "no-store", "x-content-type-options": "nosniff" } }) : plain(500, "Internal Server Error\n");
}
