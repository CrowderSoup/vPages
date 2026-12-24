// The browser binding on this computer, for `npm run dev` and the checks: the methods previews.js calls, on top of
// dev/chrome.mjs. Miniflare's binding doesn't have them yet. A deploy never uses it.
import { plain } from "./plain_fetch.js";
import worker from "../worker.js";

const at = (path, init) => plain(`http://localhost:8822/v1/${path}`, init);
export const browsers = {
	async launch({ keepAlive }) {
		const res = await at(`devtools/browser?keep_alive=${keepAlive}`, { method: "POST" });
		if (!res.ok) throw new Error(`${res.status} ${await res.text()}`);
		const { sessionId } = await res.json();
		return { sessionId, webSocket: { fetch: (_, init) => at(`devtools/browser/${sessionId}`, init) } };
	},
	async closeSession(id) {
		const res = await at(`devtools/browser/${id}`, { method: "DELETE" });
		if (!res.ok) throw new Error(`${res.status}`);
		return res.json();
	},
	listSessions: async () => (await (await at("sessions")).json()).sessions,
};

export default {
	fetch: (request, env, ctx) => worker.fetch(request, env, ctx),
	scheduled: (event, env, ctx) => worker.scheduled(event, { ...env, BROWSER: browsers }, ctx),
};
