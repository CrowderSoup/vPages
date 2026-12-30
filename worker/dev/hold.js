// Test-only entry: hold the next matching D1 statement before it runs, until /__test/hold/release.
// This sits between Worker/application reads (the open-state check) and a real write, so a test can
// close the app while a request that already passed the check is still in flight. Never used in production.
import worker from "../worker.js";

let armed = null;
let seen = false;
let released = false;
let id = 0;
let delay = null;

const wait = (ms) => new Promise((done) => setTimeout(done, ms));

function arm(pattern) {
	id += 1;
	armed = { pattern: new RegExp(pattern), id, released: false };
	seen = false;
	released = false;
}

async function gate(sql) {
	if (delay && delay.pattern.test(sql)) await wait(delay.ms);
	if (!armed || seen) return;
	if (!armed.pattern.test(sql)) return;
	seen = true;
	const mine = armed;
	// Polling timers keeps the continuation inside this request's context; resolving a promise
	// from another request is cancelled by the Workers runtime.
	while (!mine.released) await wait(10);
}

function releaseNow() {
	if (armed) { armed.released = true; released = true; }
}

function wrap(stmt, sql) {
	return new Proxy(stmt, {
		get(target, prop) {
			if (prop === "bind") return (...args) => wrap(target.bind(...args), sql);
			if (["first", "all", "raw", "run", "last"].includes(prop)) return async (...args) => {
				await gate(sql);
				return target[prop](...args);
			};
			const v = Reflect.get(target, prop, target);
			return typeof v === "function" ? v.bind(target) : v;
		},
	});
}

function proxyEnv(env) {
	if (!env.DB) return env;
	const db = new Proxy(env.DB, {
		get(target, prop) {
			if (prop === "prepare") return (sql) => wrap(target.prepare(sql), sql);
			const v = Reflect.get(target, prop, target);
			return typeof v === "function" ? v.bind(target) : v;
		},
	});
	return new Proxy(env, { get(target, prop) { return prop === "DB" ? db : Reflect.get(target, prop, target); } });
}

export default {
	async fetch(request, env, ctx) {
		const u = new URL(request.url);
		if (u.pathname === "/__test/hold") {
			const pattern = u.searchParams.get("pattern") ?? "";
			if (!pattern) return new Response("pattern required", { status: 400 });
			arm(pattern);
			return new Response(JSON.stringify({ ok: true, id }));
		}
		if (u.pathname === "/__test/hold/status") {
			return new Response(JSON.stringify({ armed: !!armed, id: armed?.id ?? 0, seen, released }));
		}
		if (u.pathname === "/__test/hold/release") {
			releaseNow();
			return new Response(JSON.stringify({ ok: true }));
		}
		if (u.pathname === "/__test/delay") {
			if (u.searchParams.get("off")) delay = null;
			else delay = { pattern: new RegExp(u.searchParams.get("pattern") ?? ""), ms: Number(u.searchParams.get("ms") ?? 0) };
			return new Response(JSON.stringify({ ok: true }));
		}
		return worker.fetch(request, proxyEnv(env), ctx);
	},
	scheduled: (event, env, ctx) => worker.scheduled(event, proxyEnv(env), ctx),
};
