// Adds what vPages needs to the pinned Artery: Cloudflare's WebCrypto (artery-crypto.patch, the same as Antigen's),
// HMAC on top of it (artery-hmac.patch), and writing many R2 objects side by side (artery-r2-put-all.patch).
import { execFileSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
const at = "node_modules/artery/artery/crypto.blood";
const apply = (name) => execFileSync("patch", ["-p1", "-d", "node_modules/artery", "-i", new URL(`../patches/${name}`, import.meta.url).pathname], { stdio: "inherit" });
if (!existsSync(at)) apply("artery-crypto.patch");
if (!readFileSync(at, "utf8").includes("artery.hmac_of")) apply("artery-hmac.patch");
if (!readFileSync("node_modules/artery/artery/r2.blood", "utf8").includes("put_all")) apply("artery-r2-put-all.patch");
