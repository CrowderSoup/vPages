// Who may see the waitlist and invite people. The only way to change it: no page can.
//   npm run admin -- list              who they are
//   npm run admin -- add <handle>      makes someone one who has signed in before
//   npm run admin -- remove <handle>   makes them an ordinary person again
//   npm run admin -- link <handle> <sub>  links an account (for example one with no email) to a sign-in
// It writes to the database of VPAGES_D1_ID, with your own Cloudflare sign-in. --local is for development.
import { spawnSync } from "node:child_process";
import { existsSync, readdirSync } from "node:fs";

const local = process.argv.includes("--local");
const [what, handle, ...rest] = process.argv.slice(2).filter((a) => a !== "--local");
const quote = (v) => "'" + String(v).replaceAll("'", "''") + "'";
const id = process.env.VPAGES_D1_ID;
const die = (why) => { console.error(why); process.exit(1); };
if (!local && !id) die("Set VPAGES_D1_ID first. It is in deploy.env.");

async function ask(sql) {
	if (local) {
		// cf has no local query, so this opens the file it keeps.
		const { DatabaseSync } = await import("node:sqlite");
		const dir = existsSync("d1/miniflare-D1DatabaseObject")
			? "d1/miniflare-D1DatabaseObject"
			: ".cloudflare/state/v3/d1/miniflare-D1DatabaseObject";
		const file = readdirSync(dir).find((f) => f.endsWith(".sqlite") && f !== "metadata.sqlite");
		const db = new DatabaseSync(`${dir}/${file}`, { timeout: 5000 });
		try { return db.prepare(sql).all(); } finally { db.close(); }
	}
	const r = spawnSync("npx", ["--no-install", "cf", "d1", "query", id, "--sql", sql], { encoding: "utf8" });
	if (r.error) die("cf d1 query failed: " + r.error.message);
	if (r.status !== 0) die(r.stderr || r.stdout);
	if (typeof r.stdout !== "string" || !r.stdout.trim()) die("cf d1 query returned no output (refusing to treat it as no rows)");
	let out;
	try { out = JSON.parse(r.stdout); } catch (e) { die("cf d1 query output is not one JSON document: " + (e?.message ?? e)); }
	if (!Array.isArray(out) || out.length !== 1) die("cf d1 query output has an unexpected shape (expected one result item)");
	const first = out[0];
	if (!first || typeof first !== "object" || Array.isArray(first)) die("cf d1 query result item is not an object");
	if (first.success !== true) die("cf d1 query result was not successful");
	if (!Array.isArray(first.results)) die("cf d1 query output has no results array");
	for (const row of first.results) if (!row || typeof row !== "object" || Array.isArray(row)) die("cf d1 query output row is not an object");
	return first.results;
}

if (what === "list" && !handle) {
	const all = await ask("SELECT handle, email FROM people WHERE admin = 1 ORDER BY handle");
	console.log(all.map((p) => `${p.handle}  ${p.email}`).join("\n") || "Nobody yet.");
} else if (what === "link" && handle && rest.length === 1 && /^[A-Za-z0-9._~:@+-]{1,255}$/.test(rest[0]) && /^[a-z0-9-]{1,63}$/.test(handle)) {
	const done = await ask(`UPDATE people SET sub = ${quote(rest[0])} WHERE handle = ${quote(handle)} RETURNING id, sub`);
	if (!done.length) die(`Nobody has the handle ${handle}. They have to sign in once first.`);
	console.log(`${handle} is linked to ${rest[0]}.`);
} else if ((what === "add" || what === "remove") && handle && !rest.length) {
	// A handle is a DNS label, so nothing in it needs escaping.
	if (!/^[a-z0-9-]{1,63}$/.test(handle)) die("That isn't a handle.");
	const done = await ask(`UPDATE people SET admin = ${what === "add" ? 1 : 0} WHERE handle = '${handle}' RETURNING handle`);
	if (!done.length) die(`Nobody has the handle ${handle}. They have to sign in once first.`);
	console.log(what === "add" ? `${handle} is an admin now.` : `${handle} isn't an admin any more.`);
} else die("Use: npm run admin -- list\n or: npm run admin -- add <handle>\n or: npm run admin -- remove <handle>\n or: npm run admin -- link <handle> <sub>");
