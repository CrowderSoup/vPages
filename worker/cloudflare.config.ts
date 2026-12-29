import { bindings, defineConfig } from "cf/config";

// Everything about whose vPages this is comes from here. See deploy.env.sample.
const env = process.env;
const dev = env.VPAGES_DEV === "1";
const origin = env.VPAGES_ORIGIN || (dev ? "http://localhost:8820" : "");
// Local checks may run without VPAGES_DEV to test that the development doors stay shut.
const local = dev || /^http:\/\/(localhost|127\.0\.0\.1)(:|\/|$)/.test(origin);
if (!local) {
	const required = ["VPAGES_ORIGIN", "VPAGES_PAGES_DOMAIN", "VPAGES_ISSUER", "VPAGES_CLIENT_ID", "VPAGES_D1_ID", "VPAGES_BUCKET", "VPAGES_MAIL_FROM", "VPAGES_SIGN_IN_NAME"];
	const missing = required.filter((name) => !String(env[name] ?? "").trim());
	if (missing.length) throw new Error(`vPages refuses to start: missing settings ${missing.join(", ")}. Nothing falls back to a made-up value outside development.`);
}
// People's pages: <handle>.<this>. Another site than the dashboard's, so that pages can never act as the person reading them.
const pages = env.VPAGES_PAGES_DOMAIN || (local ? "localhost:8820" : "");
// `cf dev` answers for every host. A deploy needs the dashboard's domain and a route for all the pages'.
const online = origin.startsWith("https://") && !env.VPAGES_NO_DOMAIN;
// VPAGES_BARE=route: the bare pages domain is a route too, not a custom domain. Then nothing about its DNS changes with a
// deploy, and all the names move, and move back, when their DNS records go through Cloudflare or not.
const bareRoute = online && !!env.VPAGES_OLD_HOME && env.VPAGES_BARE === "route";
const zone = env.VPAGES_PAGES_ZONE || pages;

export default defineConfig({
	worker: {
		name: env.VPAGES_WORKER || "vpages",
		compatibilityDate: "2026-12-01",
		// Checks put something in front of it, to look like https.
		entrypoint: env.VPAGES_ENTRY || "./worker.js",
		...(online ? { domains: [...new Set([new URL(origin).hostname, ...(env.VPAGES_OLD_HOME && !bareRoute ? [pages] : [])])] } : {}),
		// Without its names, on the day of the move, its workers.dev address is the only one, for move/export_now.py.
		workersDev: !!env.VPAGES_NO_DOMAIN,
		previewUrls: false,
		// Publishing asks the database several things, one after the other, so it is done next to it.
		...(env.VPAGES_PLACEMENT ? { placement: { region: env.VPAGES_PLACEMENT } } : {}),
		triggers: [{ type: "scheduled", schedule: "* * * * *" }, { type: "scheduled", schedule: "0 3 * * *" }, ...(online ? [`*.${pages}/*`, ...(bareRoute ? [`${pages}/*`] : [])].map((pattern) => ({ type: "fetch" as const, pattern, zone })) : [])],
		env: {
			DB: bindings.d1({ name: env.VPAGES_D1_NAME || "vpages", id: env.VPAGES_D1_ID || (local ? "00000000-0000-4000-8000-000000000000" : "") }),
			// Private. Everything in it is served by the Worker, after it has looked at who asks.
			FILES: bindings.r2({ name: env.VPAGES_BUCKET || (local ? "vpages-files" : "") }),
			// Takes the pictures of pages.
			BROWSER: bindings.browser(),
			APP_ORIGIN: bindings.text(origin),
			PAGES_DOMAIN: bindings.text(pages),
			// "temporary" or "permanent": the bare pages domain sends everyone on to the dashboard.
			OLD_HOME: bindings.text(env.VPAGES_OLD_HOME ?? ""),
			// The OpenID Connect server people sign in at. Its secret is OIDC_CLIENT_SECRET.
			ISSUER: bindings.text(env.VPAGES_ISSUER || (local ? "http://localhost:8821" : "")),
			OIDC_CLIENT_ID: bindings.text(env.VPAGES_CLIENT_ID || (local ? "vpages" : "")),
			// What the button to sign in says after "Continue with".
			SIGN_IN_NAME: bindings.text(env.VPAGES_SIGN_IN_NAME || (local ? "single sign-on" : "")),
			// Where an admin invites someone to that server, once they are marked as invited here. Empty shows no link.
			INVITE_URL: bindings.text(env.VPAGES_INVITE_URL ?? ""),
			// Other apps in the switcher by the logo: "Name=https://address Name=https://address".
			APPS: bindings.text(env.VPAGES_APPS ?? ""),
			// Live examples on the start page: whose address they are at, and "example=project" for those there are.
			DEMO_URL: bindings.text(env.VPAGES_DEMO_URL ?? ""),
			DEMO_PAGES: bindings.text(env.VPAGES_DEMO_PAGES ?? ""),
			// Email goes out through Resend with RESEND_KEY. In development it stays in the outbox, to be read there.
			MAIL_FROM: bindings.text(env.VPAGES_MAIL_FROM || (local ? "vPages <vpages@example.com>" : "")),
			...(dev ? { MAIL_KEPT: bindings.text("1") } : { RESEND_KEY: bindings.secret() }),
			// The key of the move, at least 32 characters, for move/export_now.py. Empty: that door isn't there.
			LOADER_TOKEN: local ? bindings.text(env.VPAGES_LOADER_TOKEN ?? "") : bindings.secret(),
			// SIGNING_KEY: 32 random bytes in base64. Links, cookies for private pages and unfinished sign-ins are signed or sealed with it.
			...(dev
				? { DEV: bindings.text("1"), SIGNING_KEY: bindings.text("ZGV2ZWxvcG1lbnQtb25seS1rZXktMzItYnl0ZXMhISE="), OIDC_CLIENT_SECRET: bindings.text("dev-secret") }
				: { SIGNING_KEY: bindings.secret(), OIDC_CLIENT_SECRET: bindings.secret() }),
		},
	},
});
