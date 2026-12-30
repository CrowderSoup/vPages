// Puts the files in static/ in one module, so the Worker can serve them itself, and only at the dashboard's address. Their
// address has the hash of all of them in it, so a browser may keep them for good.
import { createHash } from "node:crypto";
import { mkdirSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
const types = { css: "text/css; charset=utf-8", js: "text/javascript; charset=utf-8", woff2: "font/woff2", svg: "image/svg+xml", png: "image/png" };
const files = {}, all = createHash("sha256");
for (const name of readdirSync("static", { recursive: true }).sort()) {
	const type = types[name.split(".").pop()];
	if (!type) continue;
	const bytes = readFileSync(`static/${name}`);
	all.update(name).update(bytes);
	files[name] = [type, bytes.toString("base64")];
}
mkdirSync("build", { recursive: true });
writeFileSync("build/static.js", `export const version = ${JSON.stringify(all.digest("hex").slice(0, 12))};\nexport const files = ${JSON.stringify(files)};\n`);
