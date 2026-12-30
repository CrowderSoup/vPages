// Only for dev/check.py: every write to R2 takes 200 ms, as it does online, and one whose bytes hold "FAIL THIS PUT" fails.
import worker from "../worker.js";

const wait = (ms) => new Promise((done) => setTimeout(done, ms));
let open = 0, most = 0;

function slow(files) {
	return new Proxy(files, {
		get(target, name) {
			if (name !== "put") return typeof target[name] === "function" ? target[name].bind(target) : target[name];
			return async (key, body, options) => {
				most = Math.max(most, ++open);
				try {
					await wait(200);
					if (new TextDecoder().decode(body).includes("FAIL THIS PUT")) throw new Error("put failed on purpose");
					return await target.put(key, body, options);
				} finally {
					open--;
				}
			};
		},
	});
}

export default {
	async fetch(request, env, ctx) {
		if (new URL(request.url).pathname === "/most-puts") return new Response(String(most));
		return worker.fetch(request, { ...env, FILES: slow(env.FILES) }, ctx);
	},
	scheduled: (event, env, ctx) => worker.scheduled(event, env, ctx),
};
