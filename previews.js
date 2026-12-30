// Pictures of pages, taken in Browser Run by the timer. The app says which page is due and what to do with the result; this
// file opens a browser, answers the page's requests itself, and closes the browser again whatever happened.
//
// The page is at its real https address, but nothing for that address ever goes over the network: the browser stops at
// every request, and those are answered here with the files of the one version being drawn. So no cookie, link or
// exception is needed to draw a private page, and nothing counts as a view.

/** As the Django app takes them. */
const SIZE = { width: 1200, height: 750, deviceScaleFactor: 1, mobile: false };
const LOADS = 15_000;
const SETTLES = 600;
/** Everything between a browser opening and closing. */
const LONGEST = 30_000;
/** For one timer run. The rest waits a minute. */
const AT_MOST = 4;
const NONE_AFTER = 40_000;
/** What one page may be sent, and how much of that at once: a Worker has 128 MB for everything. */
const SENT_MOST = 60_000_000;
const SENT_AT_ONCE = 8_000_000;
const REQUESTS_MOST = 1500;

/** The page itself is why there is no picture. Trying again would end the same. */
class Never extends Error {}
/** Browser Run has no browser for us now. The page isn't to blame. */
class NoBrowser extends Error {}

const wait = (ms) => new Promise((done) => setTimeout(done, ms));

function within(promise, ms, what) {
	let timer;
	const late = new Promise((_, no) => (timer = setTimeout(() => no(new Error(`${what} took over ${ms / 1000} seconds`)), ms)));
	return Promise.race([promise, late]).finally(() => clearTimeout(timer));
}

/** `inside` asks the app, `serve` answers for people's addresses. True when nothing went wrong on our side. */
export async function pictures(env, ctx, inside, serve) {
	const began = Date.now();
	for (let n = 0; n < AT_MOST && Date.now() - began < NONE_AFTER; n++) {
		const next = await inside("preview/next");
		if (next.status === 204) return true;
		if (next.status !== 200) return false;
		const job = await next.json();
		let how = "drawn";
		try {
			const bytes = await draw(env, ctx, job, serve);
			await env.FILES.put(job.key, bytes, { httpMetadata: { contentType: "image/jpeg" } });
		} catch (e) {
			how = e instanceof Never ? "never" : e instanceof NoBrowser ? "busy" : "failed";
			console.error(`preview of ${job.id}: ${how}: ${e.message}`);
		}
		const { id, version, key, due } = job;
		const ended = await inside("preview/ended", { body: JSON.stringify({ id, version, key, due, how }) });
		if (ended.status !== 200) return false;
		if (how === "busy") return true;
	}
	return true;
}

async function draw(env, ctx, job, serve) {
	const opening = env.BROWSER.launch({ keepAlive: LONGEST });
	let browser;
	try {
		browser = await within(opening, 20_000, "opening a browser");
	} catch (e) {
		// It may still open later, and would then stay open.
		ctx.waitUntil(opening.then((late) => close(env, late.sessionId), () => {}));
		throw new NoBrowser(e.message);
	}
	try {
		return await within(shoot(env, browser, job, serve), LONGEST, "the page");
	} finally {
		await close(env, browser.sessionId);
	}
}

/** A browser is paid for until it is closed. If this doesn't work it closes by itself, after LONGEST without us. */
async function close(env, id) {
	for (let n = 0; n < 2; n++) {
		try {
			return await within(env.BROWSER.closeSession(id), 10_000, "closing a browser");
		} catch (e) {
			console.error(`browser ${id}: ${e.message}`);
		}
	}
}

/** Sends commands to the browser over its socket, and hands on what it says by itself. */
function commands(socket, heard) {
	const open = new Map();
	let last = 0;
	socket.addEventListener("message", (event) => {
		const m = JSON.parse(typeof event.data === "string" ? event.data : new TextDecoder().decode(event.data));
		if (!m.id) return heard(m.method, m.params, m.sessionId);
		const waits = open.get(m.id);
		open.delete(m.id);
		if (m.error) waits?.no(new Error(`${waits.method}: ${m.error.message}`));
		else waits?.yes(m.result);
	});
	socket.addEventListener("close", () => {
		for (const { no } of open.values()) no(new Error("the browser is gone"));
		open.clear();
	});
	return (method, params = {}, sessionId, ms = 5000) => {
		const id = ++last;
		const answer = new Promise((yes, no) => open.set(id, { yes, no, method }));
		socket.send(JSON.stringify({ id, method, params, sessionId }));
		return within(answer, ms, method).finally(() => open.delete(id));
	};
}

// The browser asks us about requests, but not about these other ways out. They are taken away before a page's first script
// runs. A socket that never connects is something pages know how to deal with, so that one is left as a stand-in.
const NO_OTHER_WAY_OUT = `(() => {
	// Not deleted: a worker gets some of these only after this.
	for (const name of ["WebSocketStream", "WebTransport", "RTCPeerConnection", "webkitRTCPeerConnection"]) Object.defineProperty(self, name, { value: undefined });
	if (self.document) self.open = () => null;
	if (self.Navigator) delete Navigator.prototype.serviceWorker;
	class WebSocket extends EventTarget {
		static CONNECTING = 0; static OPEN = 1; static CLOSING = 2; static CLOSED = 3;
		readyState = 3; bufferedAmount = 0; protocol = ""; extensions = ""; binaryType = "blob";
		constructor(url) {
			super();
			this.url = String(url);
			setTimeout(() => { for (const type of ["error", "close"]) { const e = new Event(type); this["on" + type]?.(e); this.dispatchEvent(e); } });
		}
		send() {}
		close() {}
	}
	Object.defineProperty(self, "WebSocket", { value: WebSocket, writable: true, configurable: true });
})()`;

async function shoot(env, browser, job, serve) {
	const { webSocket: socket } = await browser.webSocket.fetch("http://browser", { headers: { Upgrade: "websocket" } });
	if (!socket) throw new Error("the browser didn't take the connection");
	socket.accept();

	const home = `https://${job.host}/`;
	let main, blank, begin, settle, lose;
	const ready = new Promise((yes) => (begin = yes)), quiet = new Promise((yes) => (settle = yes));
	const lost = new Promise((_, no) => (lose = no));
	lost.catch(() => {});
	const isPublic = publicNames(env);
	const room = sluice(SENT_AT_ONCE);
	const others = new Set();
	let requests = 0, sent = 0;

	const tell = commands(socket, (method, p, session) => {
		if (method === "Fetch.requestPaused") answer(p, session).catch(() => tell("Fetch.failRequest", { requestId: p.requestId, errorReason: "Failed" }, session).catch(() => {}));
		else if (method === "Target.attachedToTarget") prepare(p.sessionId, p.targetInfo).catch((e) => p.targetInfo.targetId === main && lose(e));
		else if (method === "Page.javascriptDialogOpening") tell("Page.handleJavaScriptDialog", { accept: false }, session).catch(() => {});
		else if (method === "Page.lifecycleEvent" && p.name === "networkIdle" && p.frameId === main && blank && p.loaderId !== blank) settle();
		else if (method === "Inspector.targetCrashed" || (method === "Target.targetCrashed" && p.targetId === main)) lose(new Error("the page crashed"));
	});

	/** Every page, frame and worker waits here before it does anything, until its requests come to us as well. */
	async function prepare(session, { targetId, type }) {
		// Only one page is drawn. Others are windows it opens, or were there before. The page stands still until such a window
		// may go on, so it gets the same limits and nothing it asks for, and is closed.
		const other = type === "page" && targetId !== main;
		if (other) others.add(session);
		const all = [];
		if (type === "page" || type === "iframe") {
			all.push(tell("Fetch.enable", { patterns: [{ urlPattern: "*" }] }, session), tell("Page.enable", {}, session));
			all.push(tell("Page.addScriptToEvaluateOnNewDocument", { source: NO_OTHER_WAY_OUT, runImmediately: true }, session));
		} else {
			// What a worker asks for comes to us through the page it belongs to. Only some kinds of workers know this command.
			tell("Fetch.enable", { patterns: [{ urlPattern: "*" }] }, session).catch(() => {});
			all.push(tell("Runtime.evaluate", { expression: NO_OTHER_WAY_OUT }, session));
		}
		all.push(tell("Target.setAutoAttach", { autoAttach: true, waitForDebuggerOnStart: true, flatten: true }, session));
		if (targetId === main) {
			all.push(tell("Emulation.setDeviceMetricsOverride", SIZE, session), tell("Page.setLifecycleEventsEnabled", { enabled: true }, session));
			blank = (await tell("Page.getFrameTree", {}, session)).frameTree.frame.loaderId;
		}
		// If one of these fails it goes on waiting: better a gap in the picture than a page nobody watches.
		await Promise.all(all);
		await tell("Runtime.runIfWaitingForDebugger", {}, session);
		if (other) await tell("Target.closeTarget", { targetId });
		if (targetId === main) begin(session);
	}

	async function answer({ requestId, request, resourceType, frameId }, session) {
		const url = new URL(request.url);
		const refuse = (errorReason) => tell("Fetch.failRequest", { requestId, errorReason }, session);
		if (++requests > REQUESTS_MOST || others.has(session)) return refuse("BlockedByClient");
		if (url.protocol === "data:" || url.protocol === "blob:") return tell("Fetch.continueRequest", { requestId }, session);
		const whole = resourceType === "Document" && frameId === main;
		if (url.protocol === "https:" && url.host === job.host) {
			const found = await serve(job, request.method, url);
			if (whole && found.status >= 400) lose(new Never(`the page went to ${url.pathname}, which isn't one of its own`));
			const done = await room(found.size);
			try {
				if ((sent += found.size) > SENT_MOST) return refuse("BlockedByClient");
				const body = await found.bytes();
				// Waiting for the browser to have it keeps what is in memory, here and in the socket, small.
				await tell("Fetch.fulfillRequest", { requestId, responseCode: found.status, responseHeaders: [...found.headers].map(([name, value]) => ({ name, value })), body: body.toBase64() }, session, LONGEST);
			} finally {
				done();
			}
			return;
		}
		if (whole) {
			lose(new Never("the page left for another site"));
			return refuse("Aborted");
		}
		if (url.protocol === "https:" && (await isPublic(url.hostname))) return tell("Fetch.continueRequest", { requestId }, session);
		return refuse("BlockedByClient");
	}

	try {
		main = (await tell("Target.createTarget", { url: "about:blank" })).targetId;
		await tell("Browser.setDownloadBehavior", { behavior: "deny" });
		await tell("Target.setAutoAttach", { autoAttach: true, waitForDebuggerOnStart: true, flatten: true });
		const page = await within(Promise.race([ready, lost]), 10_000, "a new tab");
		// A page may never be done loading: a canvas that keeps drawing, a slow font. What is there by then is the picture.
		const going = tell("Page.navigate", { url: home + job.path }, page, LOADS).then(({ errorText }) => {
			if (errorText) throw new Error(errorText);
			return quiet;
		});
		await Promise.race([going, wait(LOADS), lost]);
		await Promise.race([wait(SETTLES), lost]);
		const still = async () => {
			const { url } = (await tell("Page.getFrameTree", {}, page)).frameTree.frame;
			if (!url.startsWith(home) && !url.startsWith(`blob:${home}`)) throw new Never("the page isn't there any more");
		};
		await still();
		const { data } = await Promise.race([tell("Page.captureScreenshot", { format: "jpeg", quality: 82 }, page, 8000), lost]);
		// It may have gone somewhere while the picture was taken.
		await still();
		await Promise.race([lost, wait(0)]);
		const bytes = Uint8Array.fromBase64(data);
		if (bytes[0] !== 0xff || bytes[1] !== 0xd8) throw new Error("that isn't a JPEG");
		return bytes;
	} finally {
		try { socket.close(); } catch {}
	}
}

/** Lets through what fits in `most` bytes at once, in order. One that is bigger goes alone. */
function sluice(most) {
	const queue = [];
	let inside = 0;
	const move = () => {
		while (queue.length && (inside === 0 || inside + queue[0].size <= most)) {
			const { size, go } = queue.shift();
			inside += size;
			go(() => { inside -= size; move(); });
		}
	};
	// Even an empty answer takes some.
	return (size) => new Promise((go) => { queue.push({ size: size + 1000, go }); move(); });
}

// --- Where a page may reach ------------------------------------------------------------------------------------------

/** Whether a host is out on the public internet, and isn't us: the dashboard and other people's pages are never drawn into. */
function publicNames(env) {
	const known = new Map(), ours = [new URL(env.APP_ORIGIN).hostname, env.PAGES_DOMAIN.split(":")[0]];
	return (hostname) => {
		const name = hostname.replace(/\.$/, "");
		if (!known.has(name)) known.set(name, isOut(name) && !ours.some((o) => name === o || name.endsWith(`.${o}`)) ? resolves(name) : Promise.resolve(false));
		return known.get(name);
	};
}

/** By its name alone. Addresses in numbers are refused too: `URL` has already written every form of them the same way. */
export function isOut(name) {
	return /\.[a-z][a-z0-9-]*$/.test(name) && !/\.(local|localhost|internal|intranet|lan|home|corp|private|arpa|test|invalid|onion)$/.test(name);
}

/** A public name can lead to a private address, so it is looked up. Unknown is no. */
async function resolves(name) {
	try {
		const all = await Promise.all(["A", "AAAA"].map(async (type) => {
			const res = await fetch(`https://cloudflare-dns.com/dns-query?name=${encodeURIComponent(name)}&type=${type}`, { headers: { accept: "application/dns-json" } });
			if (!res.ok) throw new Error(`DNS says ${res.status}`);
			return ((await res.json()).Answer ?? []).filter((a) => a.type === 1 || a.type === 28).map((a) => a.data);
		}));
		const found = all.flat();
		return found.length > 0 && found.every(isPublicAddress);
	} catch (e) {
		console.error(`looking up ${name}: ${e.message}`);
		return false;
	}
}

export function isPublicAddress(ip) {
	if (ip.includes(":")) {
		const [a, b] = ip.split(":").map((x) => parseInt(x || "0", 16));
		// 2000::/3 is what is given out. In it are examples, and ways to write an IPv4 address.
		return a >= 0x2000 && a < 0x4000 && a !== 0x2002 && !(a === 0x2001 && (b === 0 || b === 0xdb8));
	}
	const [a, b, c] = ip.split(".").map(Number);
	return !(a === 0 || a === 10 || a === 127 || a >= 224 || !(a >= 0) || (a === 100 && b >= 64 && b < 128) || (a === 169 && b === 254) || (a === 172 && b >= 16 && b < 32) || (a === 192 && (b === 168 || (b === 0 && (c === 0 || c === 2)))) || (a === 198 && (b === 18 || b === 19 || (b === 51 && c === 100))) || (a === 203 && b === 0 && c === 113));
}
