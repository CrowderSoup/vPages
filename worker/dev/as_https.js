// Only for dev/check.py: `cf dev` speaks plain http, and this makes the Worker see the address a request names instead,
// so that what only happens with https can be checked too. A deploy never uses it.
import worker from "../worker.js";

export default {
	fetch(request, env, ctx) {
		const headers = new Headers(request.headers), url = headers.get("check-url") ?? request.url;
		headers.delete("check-url");
		return worker.fetch(new Request(url, { method: request.method, headers, body: request.body, redirect: "manual" }), env, ctx);
	},
	scheduled: (event, env, ctx) => worker.scheduled(event, env, ctx),
};
