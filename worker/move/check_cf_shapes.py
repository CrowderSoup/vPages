"""Answers from cf (remote D1 and R2, and admin.mjs) are checked for shape. Unexpected output stops
the program and is never read as no rows or an empty bucket."""
import importlib.util, json, os, shutil, subprocess, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__)); WORKER = os.path.dirname(HERE)
spec = importlib.util.spec_from_file_location("vpages_move", f"{HERE}/move.py")
move = importlib.util.module_from_spec(spec); spec.loader.exec_module(move)
failed = []
def ok(name, good, more=""):
    if good: print("PASS " + name)
    else: failed.append(name); print("FAIL " + name + ": " + str(more)[:1600])

class FakeTarget(move.Target):
    def __init__(self, responses):
        self.responses = list(responses); self.calls = []; self.d1 = "standin"; self.bucket = "bucket"; self.s3 = None
    def cf(self, *args, sql=False):
        self.calls.append(args)
        r = self.responses.pop(0) if self.responses else (b"[]", b"")
        if isinstance(r, Exception): raise r
        return r

def raises_failed(fn, has=None):
    try: fn()
    except move.Failed as e: return has is None or has in str(e)
    except Exception as e: return False
    return False

def main():
    # --- move.py Target.sql (cf d1 raw) -----------------------------------------------------
    good = b'[{"success":true,"results":{"rows":[[1],["x"]]},"meta":{}}]'
    t = FakeTarget([(good, b"")])
    ok("valid cf d1 raw answer returns its rows", t.sql("SELECT 1") == [[1], ["x"]])
    bad_sql = {
        "empty output": b"",
        "error text instead of JSON": b"Error: not logged in\n",
        "warning before JSON": b"Warning: deprecated flag used\n" + good,
        "object wrapper instead of array": b'{"success":true,"results":{"rows":[[1]]}}',
        "empty array": b"[]",
        "success false": b'[{"success":false,"results":{"rows":[]}}]',
        "success as 1 not true": b'[{"success":1,"results":{"rows":[[1]]}}]',
        "missing results": b'[{"success":true}]',
        "results not an object": b'[{"success":true,"results":[]}]',
        "missing rows": b'[{"success":true,"results":{"columns":[]}}]',
        "rows not a list": b'[{"success":true,"results":{"rows":"nope"}}]',
        "row not a list": b'[{"success":true,"results":{"rows":[{"a":1}]}}]',
        "trailing text": good + b"\nextra",
    }
    for label, raw in bad_sql.items():
        t = FakeTarget([(raw, b"")])
        ok(f"cf d1 raw stops on {label}", raises_failed(lambda: t.sql("SELECT 1"), "cf d1 raw"), (t.calls, raw[:120]))

    # --- move.py Target.objects (cf r2 objects list) ----------------------------------------
    info = lambda o: b'result_info: ' + json.dumps(o).encode() + b'\n'
    obj = b'[{"key":"pages/a","size":3,"etag":"\\"md5-1\\""}]'
    t = FakeTarget([(b"[]", info({"is_truncated": "false"}))])
    ok("valid empty cf r2 list answer is an empty bucket", t.objects() == {})
    t = FakeTarget([(obj, info({"is_truncated": "false"}))])
    ok("valid cf r2 list answer parses key, size and etag", t.objects() == {"pages/a": (3, "md5-1")})
    t = FakeTarget([(b'[{"key":"pages/a","size":3,"etag":"\\"e1\\""}]', info({"is_truncated": "true", "cursor": "c1"})),
                    (b'[{"key":"pages/b","size":4,"etag":"\\"e2\\""}]', info({"is_truncated": "false"}))])
    odd = lambda o: b'result_info: ' + json.dumps(o, ensure_ascii=False).encode() + b'\n'
    t2 = FakeTarget([(b"[]", odd({"is_truncated": "true", "cursor": "pages/a\u2028b\u0085c"})), (b"[]", info({"is_truncated": "false"}))])
    try: got = t2.objects()
    except move.Failed as e: got = str(e)
    ok("M15 a cursor with U+2028 and U+0085 in it stays one line", got == {} and t2.calls[1][-1] == "pages/a\u2028b\u0085c", got)
    ok("cf r2 list follows cursor pages and rejects a repeated cursor", t.objects() == {"pages/a": (3, "e1"), "pages/b": (4, "e2")} and len(t.calls) == 2)
    t = FakeTarget([(obj, info({"is_truncated": "true", "cursor": "same"})), (obj, info({"is_truncated": "true", "cursor": "same"}))])
    ok("cf r2 list stops on a repeated cursor", raises_failed(lambda: t.objects(), "cf r2 objects list"))
    t = FakeTarget([(obj, info({"is_truncated": "true"}))])
    ok("cf r2 list stops on truncated answer without cursor", raises_failed(lambda: t.objects(), "cf r2 objects list"))
    bad_r2 = {
        "empty output": (b"", info({"is_truncated": "false"})),
        "warning before JSON": (b"trying...\n" + obj, info({"is_truncated": "false"})),
        "object instead of array": (b'{"objects":[]}', info({"is_truncated": "false"})),
        "array item not object": (b'[1]', info({"is_truncated": "false"})),
        "missing key": (b'[{"size":1,"etag":"e"}]', info({"is_truncated": "false"})),
        "size not integer": (b'[{"key":"k","size":"1","etag":"e"}]', info({"is_truncated": "false"})),
        "negative size": (b'[{"key":"k","size":-1,"etag":"e"}]', info({"is_truncated": "false"})),
        "missing etag": (b'[{"key":"k","size":1}]', info({"is_truncated": "false"})),
        "missing result_info": (obj, b""),
        "bad result_info": (obj, b"result_info: not json\n"),
        "truncated value weird": (obj, info({"is_truncated": "maybe"})),
    }
    for label, (out, note) in bad_r2.items():
        t = FakeTarget([(out, note)])
        ok(f"cf r2 objects list stops on {label}", raises_failed(lambda: t.objects(), "cf r2 objects list"), (out[:100], note[:120]))

    # --- tools/admin.mjs remote D1 shape -----------------------------------------------------
    work = tempfile.mkdtemp(prefix="vpages-cf-", dir="/tmp/opencode")
    try:
        fakebin = os.path.join(work, "bin"); os.makedirs(fakebin)
        fake = '''#!/usr/bin/env node
const mode = process.env.FAKE_CF_MODE || "valid";
const good = JSON.stringify([{success:true, results:[{handle:"ann", email:"ann@example.com"}], meta:{}}]);
const modes = {
  empty: "",
  text: "Error: not logged in\\n",
  warning: "Warning: deprecated flag used\\n" + good + "\\n",
  object: JSON.stringify({result:[{success:true, results:[{handle:"ann"}]}]}) + "\\n",
  array_empty: "[]\\n",
  false_success: JSON.stringify([{success:false, results:[{handle:"ann"}]}]) + "\\n",
  missing_results: JSON.stringify([{success:true, meta:{}}]) + "\\n",
  bad_rows: JSON.stringify([{success:true, results:[1,2]}]) + "\\n",
};
process.stdout.write(mode in modes ? modes[mode] : good + "\\n");
'''
        npx = os.path.join(fakebin, "npx"); open(npx, "w").write(fake); os.chmod(npx, 0o755)
        def admin(mode):
            env = {**os.environ, "PATH": fakebin + ":" + os.environ.get("PATH", ""), "VPAGES_D1_ID": "standin-id", "FAKE_CF_MODE": mode}
            return subprocess.run(["node", "tools/admin.mjs", "list"], cwd=WORKER, env=env, capture_output=True, text=True)
        r = admin("valid")
        ok("admin.mjs valid remote D1 answer lists rows", r.returncode == 0 and "ann  ann@example.com" in r.stdout, (r.returncode, r.stdout, r.stderr))
        for mode in ["empty", "text", "warning", "object", "array_empty", "false_success", "missing_results", "bad_rows"]:
            r = admin(mode)
            ok(f"admin.mjs stops on remote D1 {mode} and never says no rows",
               r.returncode != 0 and "Nobody yet." not in r.stdout and "cf d1 query" in (r.stderr + r.stdout), (r.returncode, r.stdout[:120], r.stderr[:200]))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if failed:
        print(f"\n{len(failed)} FAILED: {failed}"); sys.exit(1)
    print("\nALL CF SHAPE CHECKS PASSED")

if __name__ == "__main__":
    main()
