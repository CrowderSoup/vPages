// Builds build/app.wasm, build/worker.js, and build/static.js, and optionally runs `cf dev` or `cf deploy`.
//
//     node tools/build.mjs            build/app.wasm, build/worker.js, build/static.js
//     node tools/build.mjs dev        apply local migrations, build, and run `cf dev` with rebuild-on-change
//     node tools/build.mjs deploy     build and deploy with `cf deploy`
import { execFileSync, spawn } from "node:child_process";
import { existsSync, mkdirSync, readdirSync, readFileSync, renameSync, rmSync, statSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { bloodBin } from "./blood.mjs";

const root = join(import.meta.dirname, "..");
const build = join(root, "build");
const [what = "", ...args] = process.argv.slice(2);

const run = (command, given, options = {}) =>
	new Promise((resolve) => {
		const child = spawn(command, given, { cwd: root, stdio: "inherit", ...options });
		child.on("error", (error) => (console.error(`Couldn't run ${command}: ${error.message}`), resolve(1)));
		child.on("close", (code) => resolve(code ?? 1));
	});

/** Replaces a file only if it changed, so that cf reloads once. */
function put(name, bytes) {
	const file = join(build, name);
	if (existsSync(file) && readFileSync(file).equals(bytes)) return;
	writeFileSync(`${file}.new`, bytes);
	renameSync(`${file}.new`, file);
}

async function make() {
	mkdirSync(build, { recursive: true });
	execFileSync(process.execPath, [join(import.meta.dirname, "static.mjs")], { cwd: root, stdio: "inherit" });
	const made = join(build, `app.${process.pid}.tmp`);
	try {
		if ((await run(bloodBin(), ["build", "vpages_worker", "--target", "wasm32-unknown-unknown", "--emit", "cdylib", "-o", made])) !== 0) return false;
		put("app.wasm", readFileSync(made));
	} finally {
		rmSync(made, { force: true });
	}
	const bwJs = join(root, "node_modules/blood-web/js");
	put("cloudflare.js", readFileSync(join(bwJs, "blood-cloudflare.js")));
	put("blood-worker.js", readFileSync(join(bwJs, "blood-worker.js")));
	put("worker.js", Buffer.from('// Written by tools/build.mjs.\nimport app from "./app.wasm";\nimport { cloudflare } from "./cloudflare.js";\n\nexport const createApp = (options) => cloudflare(app, options);\nexport default { fetch: cloudflare(app) };\n'));
	return true;
}

function stamp() {
	const files = ["app", "packages", "static"].flatMap((folder) =>
		readdirSync(join(root, folder), { recursive: true })
			.filter((f) => /\.(blood|js|css|svg|png|woff2)$/.test(f))
			.map((f) => join(root, folder, f)),
	);
	return `${files.length} ${Math.max(...files.map((f) => statSync(f, { throwIfNoEntry: false })?.mtimeMs ?? 0))}`;
}

if (!["", "dev", "deploy"].includes(what)) {
	console.error("Usage: node tools/build.mjs [dev | deploy]");
	process.exit(1);
}

if (what === "dev") {
	execFileSync(join(root, "node_modules/.bin/cf"), ["d1", "migrations", "apply", "00000000-0000-4000-8000-000000000000", "--local"], { cwd: root, stdio: "inherit" });
}

let last = stamp();
if (!(await make())) process.exit(1);
if (what) {
	const cfEnv = what === "dev" ? { ...process.env, VPAGES_DEV: process.env.VPAGES_DEV ?? "1", VPAGES_ENTRY: process.env.VPAGES_ENTRY ?? "./dev/local_browser.js" } : process.env;
	const cfArgs = what === "dev" ? ["dev", "--port", "8820", ...args] : [what, ...args];
	const served = run(join(root, "node_modules/.bin/cf"), cfArgs, { env: cfEnv });
	if (what === "dev") {
		let busy = false;
		setInterval(async () => {
			const now = stamp();
			if (busy || now === last) return;
			busy = true;
			last = now;
			console.error((await make()) ? "Built again." : "That didn't build, so the last one that did is still running.");
			busy = false;
		}, 300).unref();
	}
	process.exitCode = await served;
}
