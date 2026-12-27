import { bindings, defineConfig } from "cf/config";

// Everything about whose vPages this is comes from here. See deploy.env.sample.
const dev = process.env.VPAGES_DEV === "1";
const origin = process.env.VPAGES_ORIGIN || (dev ? "http://localhost:8820" : "https://vpages.example.com");
// People's pages: <handle>.<this>. Another site than the dashboard, so that pages can never act as the person reading them.
const pages = process.env.VPAGES_PAGES_DOMAIN || (dev ? "localhost:8820" : "pages.example.com");
// `cf dev` answers for every host. A deploy needs the dashboard's domain and a route for all of the pages'.
const online = origin.startsWith("https://") && !process.env.VPAGES_NO_DOMAIN;

export default defineConfig({
	worker: {
		name: process.env.VPAGES_WORKER || "vpages",
		compatibilityDate: "2026-12-01",
		// Checks put something in front of it, to look like https.
		entrypoint: process.env.VPAGES_ENTRY || "./worker.js",
		...(online ? { domains: [...new Set([new URL(origin).hostname, ...(process.env.VPAGES_OLD_HOME ? [pages] : [])])] } : {}),
		workersDev: false,
		previewUrls: false,
		// Publishing asks the database several things, one after the other, so it is done next to it.
		...(process.env.VPAGES_PLACEMENT ? { placement: { region: process.env.VPAGES_PLACEMENT } } : {}),
		triggers: [{ type: "scheduled", schedule: "* * * * *" }, ...(online ? [{ type: "fetch" as const, pattern: `*.${pages}/*`, zone: process.env.VPAGES_PAGES_ZONE || pages }] : [])],
		env: {
			DB: bindings.d1({ name: process.env.VPAGES_D1_NAME || "vpages", id: process.env.VPAGES_D1_ID ?? "00000000-0000-4000-8000-000000000000" }),
			// Private. Everything in it is served by the Worker, after it has looked at who asks.
			FILES: bindings.r2({ name: process.env.VPAGES_BUCKET || "vpages-files" }),
			// Takes the pictures of pages.
			BROWSER: bindings.browser(),
			APP_ORIGIN: bindings.text(origin),
			PAGES_DOMAIN: bindings.text(pages),
			// "temporary" or "permanent": the bare pages domain sends everyone on to the dashboard.
			OLD_HOME: bindings.text(process.env.VPAGES_OLD_HOME ?? ""),
			// The OpenID Connect server people sign in at. Its secret is OIDC_CLIENT_SECRET.
			ISSUER: bindings.text(process.env.VPAGES_ISSUER || (dev ? "http://localhost:8821" : "https://id.example.com")),
			OIDC_CLIENT_ID: bindings.text(process.env.VPAGES_CLIENT_ID || "vpages"),
			// What the button to sign in says after "Continue with".
			SIGN_IN_NAME: bindings.text(process.env.VPAGES_SIGN_IN_NAME || "single sign-on"),
			// Where an admin invites someone to that server, once they are marked as invited here. Empty shows no link.
			INVITE_URL: bindings.text(process.env.VPAGES_INVITE_URL ?? ""),
			// Other apps in the switcher by the logo: "Name=https://address Name=https://address".
			APPS: bindings.text(process.env.VPAGES_APPS ?? ""),
			// Live examples on the start page: whose address they are at, and "example=project" for those there are.
			DEMO_URL: bindings.text(process.env.VPAGES_DEMO_URL ?? ""),
			DEMO_PAGES: bindings.text(process.env.VPAGES_DEMO_PAGES ?? ""),
			// Email goes out through Resend with RESEND_KEY. In development it stays in the outbox, to be read there.
			MAIL_FROM: bindings.text(process.env.VPAGES_MAIL_FROM || "vPages <vpages@example.com>"),
			...(dev ? { MAIL_KEPT: bindings.text("1") } : { RESEND_KEY: bindings.secret() }),
			// SIGNING_KEY: 32 random bytes in base64. Links, cookies for private pages and unfinished sign-ins are signed or sealed with it.
			...(dev
				? { DEV: bindings.text("1"), SIGNING_KEY: bindings.text("ZGV2ZWxvcG1lbnQtb25seS1rZXktMzItYnl0ZXMhISE="), OIDC_CLIENT_SECRET: bindings.text("dev-secret") }
				: { SIGNING_KEY: bindings.secret(), OIDC_CLIENT_SECRET: bindings.secret() }),
		},
	},
});
