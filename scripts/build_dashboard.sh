#!/usr/bin/env bash
# Rebuild the dashboard in src/spectrax/web/ from a checkout of the UI repository.
#
# Usage: scripts/build_dashboard.sh <ui-checkout> [commit-or-branch]
#
# Builds a committed version (default: the checkout's HEAD) in a temporary clone, so the
# checkout is not touched and its uncommitted changes are not included. The UI commit is
# recorded in src/spectrax/web/ui-commit.txt. Needs git, Node.js and npm. Restart SpectraX
# afterwards: it reads the list of dashboard files once, at startup.
set -euo pipefail

if [ $# -lt 1 ]; then
    echo "Usage: $0 <ui-checkout> [commit-or-branch]" >&2
    exit 1
fi

web="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/src/spectrax/web"
commit="$(git -C "$1" rev-parse --verify "${2:-HEAD}^{commit}")"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

git clone --quiet --no-checkout "$1" "$tmp/ui"
git -C "$tmp/ui" checkout --quiet --detach "$commit"
(cd "$tmp/ui/perimeter-ui" && npm ci && npm run build)

out="$tmp/ui/perimeter-ui/out"
if [ ! -f "$out/index.html" ]; then
    echo "The build did not write $out/index.html; $web is unchanged." >&2
    exit 1
fi
rm -rf "$web"
cp -R "$out" "$web"
echo "$commit" > "$web/ui-commit.txt"
echo "Updated $web from UI commit $commit ($(du -sh "$web" | cut -f1))"
