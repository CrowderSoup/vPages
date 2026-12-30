#!/usr/bin/env bash
# Everything the build machine checks before a deploy: the units, then the whole Worker on this machine.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p /tmp/opencode
python3 -c 'import cryptography' 2>/dev/null || apt-get install -y -qq --no-install-recommends python3-cryptography >/dev/null
npm test
python3 dev/check.py
python3 dev/check_mcp.py
