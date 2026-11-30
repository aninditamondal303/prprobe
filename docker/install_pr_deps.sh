#!/bin/sh
# Install an untrusted PR's Python dependencies into /deps so its tests can run later with the
# network disabled. Runs inside the sandbox container (no secrets, unprivileged user).
# Failures are tolerated: the analysis battery still runs and reports what it could not do.
set -u
SRC=/work/head
DEST=/deps
BUILD=$(mktemp -d)
cp -r "$SRC/." "$BUILD/" 2>/dev/null || true
cd "$BUILD" || exit 0

for req in requirements.txt requirements-dev.txt requirements/dev.txt requirements/test.txt; do
  if [ -f "$req" ]; then
    timeout 600 pip install --target "$DEST" -r "$req" || echo "prprobe: could not install $req"
  fi
done
if [ -f pyproject.toml ] || [ -f setup.py ]; then
  timeout 600 pip install --target "$DEST" ".[test]" 2>/dev/null \
    || timeout 600 pip install --target "$DEST" . \
    || echo "prprobe: could not install the project package"
fi
exit 0
