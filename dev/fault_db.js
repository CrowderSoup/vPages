// Test-only entry: switches D1 statement faults for the cleanup checks through /__test/fault.
import worker from "../worker.js";
let mode = "";
function fault(sql) {
	if (mode === "error-candidates" && (/tidy-candidates/.test(sql) || /SELECT key FROM objects WHERE check_at > 0 AND gone = 1 LIMIT/.test(sql))) return "error";
	if (mode === "empty-candidates" && /tidy-candidates/.test(sql)) return "empty";
	if (mode === "empty-recheck" && /tidy-recheck/.test(sql)) return "empty";
	if (mode === "error-recheck" && /tidy-recheck/.test(sql)) return "error";
	if (mode === "empty-claimed" && /tidy-claimed/.test(sql)) return "empty";
	if (mode === "error-claimed" && /tidy-claimed/.test(sql)) return "error";
	return "";
}
function wrap(stmt, sql) {
	return new Proxy(stmt, {
		get(target, prop) {
			if (prop === "bind") return (...args) => wrap(target.bind(...args), sql);
			if (prop === "raw") return async (...args) => {
				const f = fault(sql);
				if (f === "error") throw new Error("forced D1 error for " + sql.slice(0, 60));
				if (f === "empty") return [["key"]];
				return target.raw(...args);
			};
			if (prop === "all") return async (...args) => {
				const f = fault(sql);
				if (f === "error") throw new Error("forced D1 error for " + sql.slice(0, 60));
				if (f === "empty") return { success: true, results: [], meta: { changes: 0, last_row_id: 0 } };
				return target.all(...args);
			};
			if (prop === "first") return async (...args) => {
				const f = fault(sql);
				if (f === "error") throw new Error("forced D1 error for " + sql.slice(0, 60));
				if (f === "empty") return null;
				return target.first(...args);
			};
			if (prop === "run") return async (...args) => {
				const f = fault(sql);
				if (f === "error") throw new Error("forced D1 error for " + sql.slice(0, 60));
				return target.run(...args);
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
		if (u.pathname === "/__test/fault") { mode = u.searchParams.get("mode") ?? ""; return new Response("ok"); }
		return worker.fetch(request, proxyEnv(env), ctx);
	},
	scheduled: (event, env, ctx) => worker.scheduled(event, proxyEnv(env), ctx),
};
