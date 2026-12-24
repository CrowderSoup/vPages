import { env } from "cloudflare:workers";

// Has to run before worker.js, which holds on to `fetch` when it is loaded.
const send = globalThis.fetch;
globalThis.fetch = (input, init) => {
	const request = new Request(input, init);
	return request.url === "https://api.resend.com/emails" ? send(new Request(`${env.ISSUER}/emails`, request)) : send(request);
};
