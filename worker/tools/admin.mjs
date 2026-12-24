// Who may see the waitlist and invite people. The only way to change it: no page can.
//   npm run admin -- list              who they are
//   npm run admin -- add <handle>      makes someone one who has signed in before
//   npm run admin -- remove <handle>   makes them an ordinary person again
// It writes to the database of VPAGES_D1_ID, with your own Cloudflare sign-in. --local is for development.
import { spawnSync } from "node:child_process";
import { readdirSync } from "node:fs";

const local = process.argv.includes("--local");
const [what, handle, ...rest] = process.argv.slice(2).filter((a) => a !== "--local");
const id = process.env.VPAGES_D1_ID;
const die = (why) => { console.error(why); process.exit(1); };
if (!local && !id) die("Set VPAGES_D1_ID first. It is in deploy.env.");

async function ask(sql) {
	if (local) {
		// cf has no local query, so this opens the file it keeps.
		const { DatabaseSync } = await import("node:sqlite");
		const dir = ".cloudflare/state/v3/d1/miniflare-D1DatabaseObject";
		const file = readdirSync(dir).find((f) => f.endsWith(".sqlite") && f !== "metadata.sqlite");
		const db = new DatabaseSync(`${dir}/${file}`, { timeout: 5000 });
		try { return db.prepare(sql).all(); } finally { db.close(); }
	}
	const r = spawnSync("npx", ["--no-install", "cf", "d1", "query", id, "--sql", sql], { encoding: "utf8" });
	if (r.status !== 0) die(r.stderr || r.stdout);
	const out = JSON.parse(r.stdout.slice(r.stdout.search(/[[{]/)));
	const first = Array.isArray(out) ? out[0] : (out.result?.[0] ?? out);
	return first?.results ?? [];
}

if (what === "list" && !handle) {
	const all = await ask("SELECT handle, email FROM people WHERE admin = 1 ORDER BY handle");
	console.log(all.map((p) => `${p.handle}  ${p.email}`).join("\n") || "Nobody yet.");
} else if ((what === "add" || what === "remove") && handle && !rest.length) {
	// A handle is a DNS label, so nothing in it needs escaping.
	if (!/^[a-z0-9-]{1,63}$/.test(handle)) die("That isn't a handle.");
	const done = await ask(`UPDATE people SET admin = ${what === "add" ? 1 : 0} WHERE handle = '${handle}' RETURNING handle`);
	if (!done.length) die(`Nobody has the handle ${handle}. They have to sign in once first.`);
	console.log(what === "add" ? `${handle} is an admin now.` : `${handle} isn't an admin any more.`);
} else die("Use: npm run admin -- list\n or: npm run admin -- add <handle>\n or: npm run admin -- remove <handle>");
