// Runs Blood: `node tools/blood.mjs test app`. Uses the toolchain named in workspace.blood when installed.
import { spawnSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";

const root = path.join(import.meta.dirname, "..");
const version = /toolchain: "([^"]+)"/.exec(readFileSync(path.join(root, "workspace.blood"), "utf8"))[1];
const installed = path.join(os.homedir(), ".blood", "toolchains", `v${version}`, "blood");

export function bloodBin() {
	if (process.env.BLOOD) return process.env.BLOOD;
	if (existsSync(installed)) return installed;
	const homeBin = path.join(os.homedir(), ".blood", "bin", "blood");
	if (existsSync(homeBin)) return homeBin;
	return "blood";
}

/** Runs blood with `args`, and exits when it fails. */
export function blood(...args) {
	const { status, error } = spawnSync(bloodBin(), args, { cwd: root, stdio: "inherit" });
	if (error) console.error(`Couldn't run Blood ${version}: ${error.message}`);
	if (status !== 0) process.exit(status ?? 1);
}

if (process.argv[1] === import.meta.filename) blood(...process.argv.slice(2));
