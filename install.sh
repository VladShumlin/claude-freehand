#!/usr/bin/env bash
# Link claude-freehand into a bin directory on PATH (default ~/.local/bin, or BIN_DIR). The link points
# into this checkout, so `git pull` updates it. Run ./uninstall.sh to remove it.
set -euo pipefail
root="$(cd -P "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
bin="${BIN_DIR:-$HOME/.local/bin}"

command -v claude >/dev/null || {
  echo "Claude Code (the claude command) is not on PATH: https://claude.com/claude-code" >&2; exit 1
}
ok=""
for c in ${CLAUDE_FREEHAND_PYTHON:+"$CLAUDE_FREEHAND_PYTHON"} python3 python3.15 python3.14; do
  command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 14))' 2>/dev/null && { ok=1; break; }
done
[ -n "$ok" ] || { echo "Python 3.14 or newer is not on PATH (as python3, python3.14 and up, or CLAUDE_FREEHAND_PYTHON)" >&2; exit 1; }
mkdir -p "$bin"
for cmd in claude-freehand; do
  target="$bin/$cmd"
  if [ -e "$target" ] && [ "$(readlink "$target" 2>/dev/null || true)" != "$root/bin/$cmd" ]; then
    mv "$target" "$target.bak"
    echo "kept the existing $target as $target.bak"
  fi
  chmod +x "$root/bin/$cmd"
  ln -sfn "$root/bin/$cmd" "$target"
  echo "linked $target -> $root/bin/$cmd"
done
case ":$PATH:" in *":$bin:"*) ;; *) echo "note: $bin is not on PATH; add it to your shell's PATH." ;; esac
