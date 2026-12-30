// Has to run before worker.js, which holds on to `fetch` when it is loaded. Names on the pretend internet are looked up here.
import { web } from "./fake_web_data.js";
const send = globalThis.fetch;
globalThis.fetch = (input, init) => {
	const url = new URL(typeof input === "string" ? input : input.url);
	if (url.hostname !== "cloudflare-dns.com") return send(input, init);
	const ip = web[url.searchParams.get("name")]?.ip;
	return Promise.resolve(Response.json({ Status: ip ? 0 : 3, Answer: ip && url.searchParams.get("type") === "A" ? [{ type: 1, data: ip }] : [] }));
};
