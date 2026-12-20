#!/usr/bin/env bash
# Build only committed package files with the pinned Hatchling environment.
set -euo pipefail
sha=${1:?full commit SHA}
output=${2:?empty destination}
[[ $sha =~ ^[0-9a-f]{40}$ && $(git rev-parse --verify "$sha^{commit}") == "$sha" ]]
mkdir -p "$output"
output=$(cd "$output" && pwd)
[[ -z $(ls -A "$output") ]] || exit 1
source_dir=$(mktemp -d)
trap 'rm -rf "$source_dir"' EXIT
git archive "$sha" pyproject.toml notes | tar -x -C "$source_dir"
cd "$source_dir"
export SOURCE_DATE_EPOCH=1704067200
python -m hatchling build -t wheel -d "$output"
python -m zipfile -t "$output"/*.whl
python -c 'import hashlib, sys; print(hashlib.file_digest(open(sys.argv[1], "rb"), "sha256").hexdigest(), sys.argv[1])' "$output"/*.whl
