"""For the checks without a PostgreSQL: a command for `move.py open --old-export` that gives an export folder as a tar, as
the old server would. The rehearsal and check_move.py use the real export.py."""
import json, os, re, shlex, sys, tarfile


def old_export(folder, read_only=True): return shlex.join([sys.executable, "-B", os.path.abspath(__file__), folder, "on" if read_only else "off"])


if __name__ == "__main__":
    import io
    folder, read_only = sys.argv[1], sys.argv[2] == "on"
    asked = re.search(rb'^ASKED = "(\w+)"$', sys.stdin.buffer.read(), re.M)
    about = json.load(open(f"{folder}/export.json")); about["read_only"] = read_only; about["asked"] = asked[1].decode() if asked else ""
    with tarfile.open(fileobj=sys.stdout.buffer, mode="w|") as tar:
        for name in sorted(os.listdir(folder)):
            if name not in ("bytes", "export.json"): tar.add(f"{folder}/{name}", name)
        for name in sorted(os.listdir(f"{folder}/bytes")): tar.add(f"{folder}/bytes/{name}", f"bytes/{name}")
        data = json.dumps(about).encode(); info = tarfile.TarInfo("export.json"); info.size = len(data); tar.addfile(info, io.BytesIO(data))
