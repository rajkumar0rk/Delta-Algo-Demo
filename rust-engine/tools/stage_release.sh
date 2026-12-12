#!/usr/bin/env bash
# Publish a complete verified release; never overwrite a running executable.
set -Eeuo pipefail
umask 077
root="$1"
sha="$2"
incoming="$3"
[[ "$sha" =~ ^[a-f0-9]{40}$ ]]
[[ "$incoming" =~ ^\.incoming-[a-f0-9]{40}-[0-9]+-[0-9]+$ ]]
[[ "$incoming" == ".incoming-$sha-"* ]]
releases="$root/releases"
src="$releases/$incoming"
dest="$releases/$sha"
[[ -d "$src" && ! -L "$src" && ! -L "$dest" ]]
for f in delta-rust-engine full_cutover.py SHA256SUMS; do
    [[ -f "$src/$f" && ! -L "$src/$f" ]]
done
verify() (
    cd "$1"
    [[ $(wc -l < SHA256SUMS) -eq 2 ]]
    grep -Eq '^[a-f0-9]{64}  delta-rust-engine$' SHA256SUMS
    grep -Eq '^[a-f0-9]{64}  full_cutover.py$' SHA256SUMS
    sha256sum --strict -c SHA256SUMS
)
verify "$src"
chmod 700 "$src/delta-rust-engine"
exec 9>"$releases/.rust-release-publish.lock"
flock -x 9
if [[ -e "$dest" ]]; then
    [[ -d "$dest/rust-shadow" && ! -L "$dest/rust-shadow" ]]
    for f in delta-rust-engine full_cutover.py SHA256SUMS; do
        [[ -f "$dest/rust-shadow/$f" && ! -L "$dest/rust-shadow/$f" ]]
    done
    verify "$dest/rust-shadow"
    cmp "$src/full_cutover.py" "$dest/rust-shadow/full_cutover.py"
    [[ -x "$dest/rust-shadow/delta-rust-engine" ]]
    rm -rf -- "$src"
    echo "RUST_RELEASE_REUSED $sha"
else
    mkdir -m 700 "$dest"
    if ! mv -T -- "$src" "$dest/rust-shadow"; then rmdir "$dest"; exit 1; fi
    echo "RUST_RELEASE_PUBLISHED $sha"
fi
