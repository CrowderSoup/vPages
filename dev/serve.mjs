// Local vPages Worker for checks: Miniflare with D1, R2 (with local S3 endpoint), and the
// scheduled trigger. Config comes from argv[2] JSON written by dev/local.py or dev/check_mcp.py.
// Pass --migrate as argv[3] to initialize D1 migrations and exit.
import fs from "node:fs";
import path from "node:path";

const cfg = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const migrateOnly = process.argv.includes("--migrate");
const ROOT = cfg.root;
const state = cfg.state;
const port = migrateOnly ? 0 : cfg.port;
const { Miniflare } = await import("file://" + ROOT + "/node_modules/miniflare/dist/src/index.js");
const read = (f) => fs.readFileSync(path.join(ROOT, f), "utf8");

function parseDotEnv(filePath) {
	const out = {};
	if (!fs.existsSync(filePath)) return out;
	for (const line of fs.readFileSync(filePath, "utf8").split("\n")) {
		const t = line.trim();
		if (!t || t.startsWith("#")) continue;
		const eq = t.indexOf("=");
		if (eq < 0) continue;
		out[t.slice(0, eq).trim()] = t.slice(eq + 1).trim();
	}
	return out;
}

const modules = {
	"worker.js": { type: "esm", contents: read("worker.js") },
	"previews.js": { type: "esm", contents: read("previews.js") },
	"build/worker.js": { type: "esm", contents: read("build/worker.js") },
	"build/cloudflare.js": { type: "esm", contents: read("build/cloudflare.js") },
	"build/blood-worker.js": { type: "esm", contents: read("build/blood-worker.js") },
	"build/static.js": { type: "esm", contents: read("build/static.js") },
	"build/app.wasm": { type: "wasm", contents: fs.readFileSync(path.join(ROOT, "build/app.wasm")) },
};
for (const f of fs.readdirSync(path.join(ROOT, "dev"))) {
	if (f.endsWith(".js")) modules[`dev/${f}`] = { type: "esm", contents: read(`dev/${f}`) };
}

const entry = (cfg.entry || "./worker.js").replace(/^\.\//, "");
const manifest = { mainModule: entry, modules };

const rawEnv = cfg.env || {};
const dev = rawEnv.VPAGES_DEV === "1";
const dotEnv = parseDotEnv(path.join(state, ".env"));
const origin = rawEnv.VPAGES_ORIGIN || (dev ? `http://localhost:${cfg.port}` : "");
const pages = rawEnv.VPAGES_PAGES_DOMAIN || `localhost:${cfg.port}`;

const textVars = {
	APP_ORIGIN: origin,
	PAGES_DOMAIN: pages,
	OLD_HOME: rawEnv.VPAGES_OLD_HOME ?? "",
	ISSUER: rawEnv.VPAGES_ISSUER || `http://localhost:${cfg.port + 1}`,
	OIDC_CLIENT_ID: rawEnv.VPAGES_CLIENT_ID || "vpages",
	SIGN_IN_NAME: rawEnv.VPAGES_SIGN_IN_NAME || "single sign-on",
	INVITE_URL: rawEnv.VPAGES_INVITE_URL ?? "",
	APPS: rawEnv.VPAGES_APPS ?? "",
	DEMO_URL: rawEnv.VPAGES_DEMO_URL ?? "",
	DEMO_PAGES: rawEnv.VPAGES_DEMO_PAGES ?? "",
	MAIL_FROM: rawEnv.VPAGES_MAIL_FROM || "vPages <vpages@example.com>",
	...(dev
		? {
			DEV: "1",
			MAIL_KEPT: "1",
			SIGNING_KEY: "ZGV2ZWxvcG1lbnQtb25seS1rZXktMzItYnl0ZXMhISE=",
			OIDC_CLIENT_SECRET: "dev-secret",
		}
		: {}),
	...dotEnv,
};

const env = {
	DB: { type: "d1", id: cfg.d1Id || "00000000-0000-4000-8000-000000000000" },
	FILES: {
		type: "r2",
		name: cfg.bucket || "vpages-files",
		dev: {
			experimentalS3Credentials: {
				accessKeyId: cfg.accessKey || "test-access",
				secretAccessKey: cfg.secretKey || "test-secret",
			},
		},
	},
};
for (const [k, v] of Object.entries(textVars)) {
	if (v !== undefined && v !== null) env[k] = { type: "text", value: String(v) };
}

const mf = new Miniflare({
	host: "127.0.0.1",
	port,
	workers: [{
		config: {
			name: "vpages",
			compatibilityDate: "2026-12-01",
			manifest,
			env,
			triggers: [{ type: "scheduled", schedule: "* * * * *" }],
		},
	}],
	resourcePersistencePath: state,
	unsafeTriggerHandlers: true,
});

const db = await mf.getD1Database("DB");
function splitSql(sql) {
	const clean = sql.split("\n").filter((line) => !line.trim().startsWith("--")).join("\n");
	const out = []; let buf = "", quote = null;
	for (let i = 0; i < clean.length; i++) {
		const c = clean[i];
		if (quote) { buf += c; if (c === quote) { if (clean[i + 1] === quote) { buf += c; i++; } else quote = null; } continue; }
		if (c === "'" || c === '"') { quote = c; buf += c; continue; }
		if (c === ";") {
			const t = buf.trim();
			if (/^CREATE\s+TRIGGER\b/i.test(t) && !/\bEND\s*$/i.test(t)) { buf += c; continue; }
			if (t.length) out.push(t);
			buf = "";
		} else buf += c;
	}
	if (buf.trim().length) out.push(buf.trim());
	return out;
}

await db.prepare("CREATE TABLE IF NOT EXISTS schema_migrations (name TEXT PRIMARY KEY)").run();
for (const f of fs.readdirSync(path.join(ROOT, "migrations")).sort()) {
	if (!f.endsWith(".sql")) continue;
	const done = await db.prepare("SELECT 1 AS x FROM schema_migrations WHERE name = ?").bind(f).first();
	if (done) continue;
	const sql = fs.readFileSync(path.join(ROOT, "migrations", f), "utf8");
	for (const stmt of splitSql(sql)) await db.prepare(stmt).run();
	await db.prepare("INSERT INTO schema_migrations (name) VALUES (?)").bind(f).run();
}

if (migrateOnly) {
	await mf.dispose();
	console.log("✅ migrations applied");
	process.exit(0);
}

fs.writeFileSync(path.join(state, "ready"), "1");
let stopping = false;
const stop = async () => {
	if (stopping) return;
	stopping = true;
	try { await mf.dispose(); } catch {}
	process.exit(0);
};
process.on("SIGTERM", stop);
process.on("SIGINT", stop);
console.log("vpages worker on", port);
