"""Copy vSuite's shared theme into vPages, or check the copy.

vPages, vTodo, and vJournal share their colours, type, components, and frame.
They live in the vJournal repository (`packages/theme`). vPages keeps a copy
of the files it uses in `static/vendor/vsuite-theme/`, with `SOURCE.json`
recording which vJournal commit they came from and each file's sha256.

    .venv/bin/python scripts/vsuite_theme.py ../vJournal   # update from a checkout
    .venv/bin/python scripts/vsuite_theme.py --check       # check the copy is untouched

Never edit the copies: change them in vJournal, then update.
"""

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

SOURCES = {
    "tokens.css": "packages/theme/tokens.css",
    "frame.css": "packages/theme/frame.css",
    "components.css": "packages/theme/components.css",
    "fonts.css": "packages/theme/fonts.css",
    "icons.svg": "packages/theme/icons.svg",
    "fonts/plus-jakarta-sans.woff2": "packages/theme/fonts/plus-jakarta-sans.woff2",
    "fonts/plus-jakarta-sans-italic.woff2": "packages/theme/fonts/plus-jakarta-sans-italic.woff2",
    "fonts/literata.woff2": "packages/theme/fonts/literata.woff2",
    "fonts/literata-italic.woff2": "packages/theme/fonts/literata-italic.woff2",
    "fonts/LICENSE.md": "packages/theme/fonts/LICENSE.md",
}
FILES = list(SOURCES)
VENDOR = Path(__file__).resolve().parent.parent / "static" / "vendor" / "vsuite-theme"
SOURCE = VENDOR / "SOURCE.json"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def update(checkout: str) -> None:
    root = Path(checkout)
    missing = [path for path in SOURCES.values() if not (root / path).is_file()]
    if missing:
        sys.exit(f"No {', '.join(missing)} in {checkout}: pass a vJournal checkout.")
    commit = subprocess.run(
        ["git", "-C", str(checkout), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    dirty = subprocess.run(
        ["git", "-C", str(checkout), "status", "--porcelain", "--", *SOURCES.values()],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    if dirty:
        sys.exit("Those files have uncommitted changes in that checkout: commit them first.")
    VENDOR.mkdir(parents=True, exist_ok=True)
    for name, rel in SOURCES.items():
        dest = VENDOR / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / rel, dest)
    SOURCE.write_text(
        json.dumps(
            {
                "from": "vJournal",
                "sources": SOURCES,
                "commit": commit,
                "files": {name: sha256(VENDOR / name) for name in FILES},
            },
            indent=2,
        )
        + "\n"
    )
    print(f"Copied {len(FILES)} files from vJournal {commit[:10]}.")


def problems() -> list[str]:
    """What's wrong with the copy, or [] when it matches SOURCE.json."""
    if not SOURCE.exists():
        return ["static/vendor/vsuite-theme/SOURCE.json is missing"]
    source = json.loads(SOURCE.read_text())
    found = []
    if sorted(source.get("files", {})) != sorted(FILES):
        found.append(f"SOURCE.json lists {sorted(source.get('files', {}))}, expected {FILES}")
    for name, expected in source.get("files", {}).items():
        path = VENDOR / name
        if not path.exists():
            found.append(f"{name} is missing")
        elif sha256(path) != expected:
            found.append(f"{name} was edited by hand: update it from vJournal instead")
    return found


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("checkout", nargs="?", help="a vJournal checkout to copy from")
    parser.add_argument("--check", action="store_true", help="check the copy instead")
    args = parser.parse_args()
    if args.check:
        found = problems()
        for problem in found:
            print(problem)
        sys.exit(1 if found else 0)
    if not args.checkout:
        parser.error("pass a vJournal checkout, or --check")
    update(args.checkout)


if __name__ == "__main__":
    main()
