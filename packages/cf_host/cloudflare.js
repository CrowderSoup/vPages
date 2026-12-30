// `cf`'s side in JavaScript: runs a module with blood-web's Worker, and gives it D1, R2, Crypto, variables and fetch.
// Adapted from Artery (https://github.com/matthewp/artery), MIT.
import { createWorker } from "./blood-worker.js";

const enc = new TextEncoder();
const dec = new TextDecoder();

class Out {
  constructor(n = 256) { this.b = new Uint8Array(n); this.v = new DataView(this.b.buffer); this.n = 0; }
  room(k) {
    if (this.n + k <= this.b.length) return;
    const b = new Uint8Array(Math.max(this.b.length * 2, this.n + k));
    b.set(this.b.subarray(0, this.n));
    this.b = b;
    this.v = new DataView(b.buffer);
  }
  u8(x) { this.room(1); this.b[this.n++] = x; return this; }
  u32(x) { this.room(4); this.v.setUint32(this.n, x, true); this.n += 4; return this; }
  i64(x) { this.room(8); this.v.setBigInt64(this.n, BigInt(x), true); this.n += 8; return this; }
  u64(x) { this.room(8); this.v.setBigUint64(this.n, BigInt(x), true); this.n += 8; return this; }
  f64(x) { this.room(8); this.v.setFloat64(this.n, x, true); this.n += 8; return this; }
  bytes(x) { this.u32(x.length); this.room(x.length); this.b.set(x, this.n); this.n += x.length; return this; }
  str(s) {
    this.room(4 + 3 * s.length);
    const w = s.length ? enc.encodeInto(s, this.b.subarray(this.n + 4)).written : 0;
    this.v.setUint32(this.n, w, true);
    this.n += 4 + w;
    return this;
  }
  done() { return this.b.subarray(0, this.n); }
}

function decodeValues(b, from = { at: 0 }) {
  const v = new DataView(b.buffer, b.byteOffset, b.byteLength);
  let { at } = from;
  const n = v.getUint32(at, true); at += 4;
  const out = [];
  for (let i = 0; i < n; i++) {
    const tag = b[at++];
    if (tag === 0) out.push(null);
    else if (tag === 1) { out.push(Number(v.getBigInt64(at, true))); at += 8; }
    else if (tag === 2) { out.push(v.getFloat64(at, true)); at += 8; }
    else {
      const len = v.getUint32(at, true); at += 4;
      const bytes = b.slice(at, at + len); at += len;
      out.push(tag === 3 ? dec.decode(bytes) : bytes);
    }
  }
  from.at = at;
  return out;
}

function decodeStatements(b) {
  const v = new DataView(b.buffer, b.byteOffset, b.byteLength);
  const from = { at: 4 };
  return Array.from({ length: v.getUint32(0, true) }, () => {
    const start = from.at + 4, end = start + v.getUint32(from.at, true);
    from.at = end;
    return [dec.decode(b.slice(start, end)), decodeValues(b, from)];
  });
}

function encodeValue(o, x) {
  if (x === null || x === undefined) o.u8(0);
  else if (typeof x === "bigint" || (typeof x === "number" && Number.isInteger(x))) o.u8(1).i64(x);
  else if (typeof x === "number") o.u8(2).f64(x);
  else if (typeof x === "string") o.u8(3).str(x);
  else o.u8(4).bytes(x instanceof ArrayBuffer ? new Uint8Array(x) : new Uint8Array(x.buffer ?? x, x.byteOffset ?? 0, x.byteLength ?? x.length));
}

function encodeRows(columns, rows) {
  const o = new Out();
  o.u32(columns.length);
  for (const c of columns) o.str(c);
  o.u32(rows.length);
  for (const r of rows) for (const x of r) encodeValue(o, x);
  return o.done();
}

const encodeRun = (changes, last) => new Out(16).u64(changes).i64(last).done();

function encodeInfo(o, x) {
  return o.str(x.key).str(x.etag ?? "").str(x.httpMetadata?.contentType ?? "application/octet-stream").u64(x.size ?? 0).u64(x.uploaded ? x.uploaded.getTime() : 0);
}

function encodeR2Page(page) {
  const o = new Out();
  const objs = page.objects ?? [];
  o.u32(objs.length);
  for (const x of objs) encodeInfo(o, x);
  const prefs = page.delimitedPrefixes ?? [];
  o.u32(prefs.length);
  for (const p of prefs) o.str(p);
  o.u8(page.truncated ? 1 : 0);
  o.str(page.truncated ? (page.cursor ?? "") : "");
  return o.done();
}

function decodeR2Items(b) {
  const v = new DataView(b.buffer, b.byteOffset, b.byteLength);
  let at = 0;
  const bytes = () => { const n = v.getUint32(at, true); at += 4; const s = b.slice(at, at + n); at += n; return s; };
  const str = () => dec.decode(bytes());
  const n = v.getUint32(at, true); at += 4;
  return Array.from({ length: n }, () => ({ key: str(), contentType: str(), body: bytes() }));
}

function decodeRequest(b) {
  const v = new DataView(b.buffer, b.byteOffset, b.byteLength);
  let at = 0;
  const bytes = () => { const n = v.getUint32(at, true); at += 4; const s = b.slice(at, at + n); at += n; return s; };
  const str = () => dec.decode(bytes());
  const method = str(), url = str();
  const n = v.getUint32(at, true); at += 4;
  const headers = [];
  for (let i = 0; i < n; i++) headers.push([str(), str()]);
  return { method, url, headers, body: bytes() };
}

function decodeCrypto(b) {
  const v = new DataView(b.buffer, b.byteOffset, b.byteLength);
  let at = 0;
  const bytes = () => { const n = v.getUint32(at, true); at += 4; const s = b.slice(at, at + n); at += n; return s; };
  const op = dec.decode(bytes());
  const n = v.getUint32(at, true); at += 4;
  const parts = [];
  for (let i = 0; i < n; i++) parts.push(bytes());
  return { op, parts };
}

const SIGN_ALGS = {
  RS256: { import: { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" }, verify: { name: "RSASSA-PKCS1-v1_5" }, kty: "RSA" },
  ES256: { import: { name: "ECDSA", namedCurve: "P-256" }, verify: { name: "ECDSA", hash: "SHA-256" }, kty: "EC" },
};
async function aesKey(raw, usage) {
  if (raw.length !== 32) throw new Error("the key must be 32 bytes");
  return crypto.subtle.importKey("raw", raw, "AES-GCM", false, [usage]);
}
async function hmacKey(raw, usage) {
  if (raw.length < 32) throw new Error("the key must be 32 bytes or longer");
  return crypto.subtle.importKey("raw", raw, { name: "HMAC", hash: "SHA-256" }, false, [usage]);
}
const CRYPTO = {
  random(n) {
    const len = Number(dec.decode(n));
    if (!Number.isInteger(len) || len < 1 || len > 1024) throw new Error("random: 1 to 1024 bytes");
    return crypto.getRandomValues(new Uint8Array(len));
  },
  async sha256(data) { return new Uint8Array(await crypto.subtle.digest("SHA-256", data)); },
  async hmac(key, data) { return new Uint8Array(await crypto.subtle.sign("HMAC", await hmacKey(key, "sign"), data)); },
  async hmac_ok(key, mac, data) { return new Uint8Array([(await crypto.subtle.verify("HMAC", await hmacKey(key, "verify"), mac, data)) ? 1 : 0]); },
  async verify(algBytes, jwkBytes, sig, data) {
    const alg = SIGN_ALGS[dec.decode(algBytes)];
    if (!alg) throw new Error("unknown signing algorithm");
    const jwk = JSON.parse(dec.decode(jwkBytes));
    if (jwk.kty !== alg.kty) throw new Error("the key isn't for this algorithm");
    const pub = alg.kty === "RSA" ? { kty: "RSA", n: jwk.n, e: jwk.e } : { kty: "EC", crv: jwk.crv, x: jwk.x, y: jwk.y };
    const key = await crypto.subtle.importKey("jwk", pub, alg.import, false, ["verify"]);
    return new Uint8Array([(await crypto.subtle.verify(alg.verify, key, sig, data)) ? 1 : 0]);
  },
  async seal(key, about, data) {
    const iv = crypto.getRandomValues(new Uint8Array(12));
    const ct = new Uint8Array(await crypto.subtle.encrypt({ name: "AES-GCM", iv, additionalData: about }, await aesKey(key, "encrypt"), data));
    const out = new Uint8Array(12 + ct.length);
    out.set(iv, 0);
    out.set(ct, 12);
    return out;
  },
  async open(key, about, sealed) {
    if (sealed.length < 28) throw new Error("too short");
    const iv = sealed.subarray(0, 12), ct = sealed.subarray(12);
    return new Uint8Array(await crypto.subtle.decrypt({ name: "AES-GCM", iv, additionalData: about }, await aesKey(key, "decrypt"), ct));
  },
};

function imports(slot) {
  let pending = null;
  const view = (p, n) => new Uint8Array(slot.exports.memory.buffer, p >>> 0, n >>> 0);
  const text = (p, n) => (n >>> 0 ? dec.decode(view(p, n)) : "");
  const hold = (s) => ((pending = typeof s === "string" ? enc.encode(s) : s), pending.length);
  const failed = (e) => (hold(String(e?.message ?? e)), -2);
  const on = (method, what, fn) =>
    new WebAssembly.Suspending(async (bp, bn, ...args) => {
      const name = text(bp, bn);
      const binding = slot.env?.[name];
      if (typeof binding?.[method] !== "function") return failed(`no ${what} bound as ${name}`);
      try {
        return await fn(binding, ...args);
      } catch (e) {
        return failed(e);
      }
    });
  return {
    env: {
      cf_pending: () => pending?.length ?? 0,
      cf_take: (p, n) => {
        if (!pending) return 0;
        const part = pending.subarray(0, n >>> 0);
        view(p, n).set(part);
        pending = null;
        return part.length;
      },
      cf_var: (p, n) => {
        const v = slot.env?.[text(p, n)];
        return typeof v === "string" ? hold(v) : -1;
      },
      cf_log: (p, n) => console.error(text(p, n)),
      cf_d1: on("prepare", "D1 database", async (db, sp, sn, pp, pn, rows) => {
        const statement = db.prepare(text(sp, sn)).bind(...decodeValues(view(pp, pn)));
        if (rows) {
          const [columns = [], ...found] = await statement.raw({ columnNames: true });
          return hold(encodeRows(columns, found));
        }
        const { meta } = await statement.run();
        return hold(encodeRun(meta?.changes ?? 0, meta?.last_row_id ?? 0));
      }),
      cf_d1_batch: on("batch", "D1 database", async (db, p, n) => {
        const all = decodeStatements(view(p, n));
        if (all.length) await db.batch(all.map(([sql, values]) => db.prepare(sql).bind(...values)));
        return 0;
      }),
      cf_r2_get: on("head", "R2 bucket", async (bucket, kp, kn) => {
        const o = await bucket.get(text(kp, kn));
        return o ? hold(encodeInfo(new Out(), o).bytes(new Uint8Array(await o.arrayBuffer())).done()) : -1;
      }),
      cf_r2_head: on("head", "R2 bucket", async (bucket, kp, kn) => {
        const o = await bucket.head(text(kp, kn));
        return o ? hold(encodeInfo(new Out(), o).done()) : -1;
      }),
      cf_r2_put: on("head", "R2 bucket", async (bucket, kp, kn, vp, vn, cp, cn) => {
        const o = await bucket.put(text(kp, kn), view(vp, vn).slice(), { httpMetadata: { contentType: text(cp, cn) } });
        return hold(encodeInfo(new Out(), o).done());
      }),
      cf_r2_put_all: on("head", "R2 bucket", async (bucket, ip, il) => {
        const items = decodeR2Items(view(ip, il));
        let next = 0, stopped = null;
        const worker = async () => {
          while (!stopped && next < items.length) {
            const item = items[next++];
            try {
              await bucket.put(item.key, item.body, { httpMetadata: { contentType: item.contentType } });
            } catch (e) {
              stopped ??= e;
            }
          }
        };
        await Promise.all(Array.from({ length: Math.min(6, items.length) }, worker));
        if (stopped) throw stopped;
        return 0;
      }),
      cf_r2_delete: on("head", "R2 bucket", async (bucket, kp, kn) => {
        await bucket.delete(text(kp, kn));
        return 0;
      }),
      cf_r2_list: on("list", "R2 bucket", async (bucket, pp, pl, cp, cl, dp, dl, limit) => {
        const opts = {};
        const prefix = text(pp, pl), cursor = text(cp, cl), delimiter = text(dp, dl);
        if (prefix) opts.prefix = prefix;
        if (cursor) opts.cursor = cursor;
        if (delimiter) opts.delimiter = delimiter;
        if (limit >>> 0) opts.limit = limit >>> 0;
        const page = await bucket.list(opts);
        return hold(encodeR2Page(page));
      }),
      cf_fetch: new WebAssembly.Suspending(async (p, n) => {
        try {
          const r = decodeRequest(view(p, n));
          const res = await globalThis.fetch(r.url, { method: r.method, headers: r.headers, body: r.body.length ? r.body : undefined });
          const lines = [...res.headers].map(([k, v]) => `${k}: ${v}\n`).join("");
          return hold(new Out().u32(res.status).str(lines).bytes(new Uint8Array(await res.arrayBuffer())).done());
        } catch (e) {
          return failed(e);
        }
      }),
      cf_crypto: new WebAssembly.Suspending(async (p, n) => {
        try {
          const { op, parts } = decodeCrypto(view(p, n));
          const fn = CRYPTO[op];
          if (!fn) throw new Error(`unknown crypto op: ${op}`);
          const out = await fn(...parts);
          return hold(out instanceof Uint8Array ? out : new Uint8Array(out));
        } catch (e) {
          return failed(e);
        }
      }),
    },
  };
}

/** The Worker's `fetch` for a module. How large a request may be is up to who calls it. */
export function cloudflare(module) {
  const worker = createWorker(module, { imports, maxRequestBytes: Number.MAX_SAFE_INTEGER });
  return async (request, env, ctx) => {
    try {
      return await worker.fetch(request, env, ctx);
    } catch (e) {
      console.error("the module stopped:", e?.stack ?? e);
      return new Response("Internal Server Error\n", { status: 500 });
    }
  };
}
