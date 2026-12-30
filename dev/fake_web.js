// Only for dev/check_pictures.py: the browser is a real one, but what it is allowed to get from the internet comes from
// fake_web_data.js. So nothing leaves this computer, and /fake-web says what would have.
import "./fake_web_fetch.js";
import { browsers } from "./local_browser.js";
import { web } from "./fake_web_data.js";
import worker from "../worker.js";

const said = { reached: [], opened: 0, closed: 0, now: 0, most: 0, methods: {} };
let mode = "";

function watched(socket) {
	const paused = new Map();
	socket.addEventListener("message", (event) => {
		const m = JSON.parse(event.data);
		if (m.method === "Fetch.requestPaused") paused.set(m.sessionId + m.params.requestId, m.params.request.url);
	});
	return {
		accept: () => socket.accept(),
		close: () => socket.close(),
		addEventListener: (...all) => socket.addEventListener(...all),
		send(text) {
			const m = JSON.parse(text);
			said.methods[m.method] = (said.methods[m.method] ?? 0) + 1;
			const url = paused.get(m.sessionId + m.params.requestId) ?? "";
			if (m.method !== "Fetch.continueRequest" || !/^https?:/.test(url)) return socket.send(text);
			said.reached.push(url);
			const at = new URL(url), found = web[at.hostname]?.files[at.pathname];
			const [status, headers, body] = !found ? [404, {}, ""] : found[0] === 302 ? [302, { location: found[1] }, ""] : [200, { "content-type": found[0] }, found[1]];
			m.method = "Fetch.fulfillRequest";
			m.params = { requestId: m.params.requestId, responseCode: status, responseHeaders: Object.entries({ "access-control-allow-origin": "*", ...headers }).map(([name, value]) => ({ name, value })), body: btoa(body) };
			socket.send(JSON.stringify(m));
		},
	};
}

const watchedBrowsers = {
	async launch(options) {
		if (mode === "busy") throw new Error("429: too many browsers");
		const one = await browsers.launch(options);
		said.opened++;
		said.most = Math.max(said.most, ++said.now);
		return { sessionId: one.sessionId, webSocket: { fetch: async (...all) => {
			const { webSocket } = await one.webSocket.fetch(...all);
			// As if the Worker was stopped halfway.
			if (mode === "die") setTimeout(() => webSocket.close(), 300);
			return { webSocket: watched(webSocket) };
		} } };
	},
	async closeSession(id) {
		const done = await browsers.closeSession(id);
		said.closed++;
		said.now--;
		return done;
	},
};

export default {
	async fetch(request, env, ctx) {
		const url = new URL(request.url);
		if (url.pathname !== "/fake-web") return worker.fetch(request, env, ctx);
		if (url.searchParams.has("mode")) mode = url.searchParams.get("mode");
		const res = Response.json({ ...said, left: (await browsers.listSessions()).length });
		Object.assign(said, { reached: [], opened: 0, closed: 0, most: 0, methods: {} });
		return res;
	},
	scheduled: (event, env, ctx) => worker.scheduled(event, { ...env, BROWSER: watchedBrowsers }, ctx),
};
