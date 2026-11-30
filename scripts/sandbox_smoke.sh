#!/usr/bin/env bash
# Smoke test for the sandbox container: build a tiny repo with a regression, run the analyser
# battery with --network none / --read-only, and check the report contents.
set -euo pipefail
WORK=$(mktemp -d)
mkdir -p "$WORK/repo" "$WORK/out"
chmod 0777 "$WORK/out"
cd "$WORK/repo"
git init -q -b main
git config user.email ci@example.com && git config user.name ci
printf 'def add(a, b):\n    return a + b\n' > calc.py
printf 'from calc import add\n\ndef test_add():\n    assert add(2, 2) == 4\n' > test_calc.py
git add -A && git commit -qm base
BASE=$(git rev-parse HEAD)
printf 'import subprocess\n\ndef add(a, b):\n    subprocess.call(str(a), shell=True)\n    return a - b + undefined_name\n' > calc.py
git commit -qam head
HEAD_SHA=$(git rev-parse HEAD)
git worktree add -q --detach "$WORK/base" "$BASE"
git diff --no-color "$BASE...$HEAD_SHA" > "$WORK/out/pr.diff"

docker run --rm --network none --read-only --tmpfs /tmp:rw,size=256m \
  --cap-drop ALL --security-opt no-new-privileges --pids-limit 256 --memory 1g \
  -e GEMINI_API_KEY=should-not-leak \
  -v "$WORK/repo:/work/head:ro" -v "$WORK/base:/work/base:ro" -v "$WORK/out:/out" \
  prprobe-sandbox prprobe sandbox --head /work/head --base /work/base --diff /out/pr.diff \
    --out /out/report.json --head-sha "$HEAD_SHA" --base-sha "$BASE"

python3 - "$WORK/out/report.json" <<'PY'
import json, sys
r = json.load(open(sys.argv[1]))["results"]
assert r["ruff"]["status"] == "findings", r["ruff"]
assert any(i["code"] == "F821" for i in r["ruff"]["items"]), r["ruff"]
assert r["bandit"]["status"] == "findings", r["bandit"]
assert r["pytest"]["status"] == "failed", r["pytest"]
print("sandbox smoke test passed:", {k: v["status"] for k, v in r.items()})
PY

# Network really is disabled inside the sandbox
if docker run --rm --network none prprobe-sandbox python -c "import urllib.request; urllib.request.urlopen('https://example.com', timeout=5)" 2>/dev/null; then
  echo "network should be unreachable inside the sandbox" >&2; exit 1
fi
echo "network isolation verified"
