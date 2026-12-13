#!/usr/bin/env bash
set -Eeuo pipefail
d="$(mktemp -d)"
pid=""
trap 'if [[ -n "$pid" ]]; then kill "$pid" 2>/dev/null || true; fi; rm -rf "$d"' EXIT
sha=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
mkdir -p "$d/releases"
make_stage() {
    local name=".incoming-$sha-1-$1"
    mkdir "$d/releases/$name"
    cp /bin/sleep "$d/releases/$name/delta-rust-engine"
    printf 'print("deployment script")\n' > "$d/releases/$name/full_cutover.py"
    (cd "$d/releases/$name"; sha256sum delta-rust-engine full_cutover.py > SHA256SUMS)
}
make_stage 1
bash tools/stage_release.sh "$d" "$sha" ".incoming-$sha-1-1"
exe="$d/releases/$sha/rust-shadow/delta-rust-engine"
before="$(stat -c '%i:%s' "$exe")"
"$exe" 60 & pid=$!
make_stage 2
bash tools/stage_release.sh "$d" "$sha" ".incoming-$sha-1-2"
[[ "$(stat -c '%i:%s' "$exe")" == "$before" ]]
kill -0 "$pid"
make_stage 3
printf 'corrupted' >> "$d/releases/.incoming-$sha-1-3/delta-rust-engine"
if bash tools/stage_release.sh "$d" "$sha" ".incoming-$sha-1-3"; then echo 'unexpected acceptance of corrupt release'; exit 1; fi
[[ "$(stat -c '%i:%s' "$exe")" == "$before" ]]
kill -0 "$pid"
echo "IMMUTABLE_RELEASE_RETRY_TEST_PASSED"
