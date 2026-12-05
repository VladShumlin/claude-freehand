#!/usr/bin/env bash
# Remove the links install.sh made (only links that point into this checkout).
set -euo pipefail
root="$(cd -P "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
bin="${BIN_DIR:-$HOME/.local/bin}"
for cmd in claude-freehand; do
  if [ "$(readlink "$bin/$cmd" 2>/dev/null || true)" = "$root/bin/$cmd" ]; then
    rm "$bin/$cmd" && echo "removed $bin/$cmd"
  fi
done
