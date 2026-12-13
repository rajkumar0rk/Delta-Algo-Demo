#!/usr/bin/env bash
# Code-only immutable native release packager. Never activates systemd or touches state.
set -Eeuo pipefail
umask 077
[[ $# == 3 ]] || { echo "usage: bash native_release.sh BINARY_DIR RELEASE_ROOT SOURCE_SHA" >&2; exit 2; }
bin="$(realpath "$1")"
root="$2"
sha="$3"
[[ "$sha" =~ ^[0-9a-f]{40}$ ]]
[[ -d "$bin" ]]
source_dir="$(cd "$(dirname "$0")/.." && pwd)"
mkdir -p -- "$root"
root="$(realpath "$root")"
exec 9>"$root/.native-release.lock"
flock -x 9
tmp="$(mktemp -d "$root/.incoming-$sha-XXXXXXXX")"
trap 'rm -rf -- "$tmp"; rm -f -- "$tmp.manifest"' EXIT
mkdir -p "$tmp/bin" "$tmp/systemd-candidates"
for name in delta-rust-engine journal_parity strategy_parity support_probe; do
    [[ -f "$bin/$name" && ! -L "$bin/$name" && -x "$bin/$name" ]]
    install -m 0755 "$bin/$name" "$tmp/bin/$name"
done
mkdir -p "$tmp/tools"
install -m 0755 "$source_dir/tools/native_cutover.sh" "$tmp/tools/native_cutover.sh"
bash -n "$tmp/tools/native_cutover.sh"
mkdir "$tmp/ui"
for file in dashboard_v2.html dashboard_v2.js dashboard_v3.js dashboard_v3.css dashboard_v4.js dashboard_v4.css dashboard_subaccount1.js; do
    install -m 0644 "$source_dir/../vps-btc-ema-st/$file" "$tmp/ui/$file"
done
while IFS= read -r -d '' file; do
    rel="${file#"$source_dir/systemd-candidates/"}"
    [[ "$rel" =~ ^[a-zA-Z0-9_@./-]+$ ]]
    install -D -m 0644 "$file" "$tmp/systemd-candidates/$rel"
    # The staged artifact has a bin/ directory; keep packaged candidate commands consistent.
    sed -i 's|/native-support/delta-rust-engine|/native-support/bin/delta-rust-engine|g' "$tmp/systemd-candidates/$rel"
done < <(find "$source_dir/systemd-candidates" -type f \( -name '*.conf' -o -name '*.service' -o -name '*.timer' -o -name 'manifest.json' \) -print0)
[[ -n "$(find "$tmp/systemd-candidates" -type f -print -quit)" ]]
printf '%s\n' "$sha" > "$tmp/SOURCE_SHA"
verify() (
    cd "$1"
    [[ -z "$(find . -type l -print -quit)" ]]
    [[ -z "$(find . -type f \( -name '*.py' -o -name '*.pyc' -o -name 'requirements*.txt' \) -print -quit)" ]]
    if grep -REi '^[[:space:]]*(ExecStart|ExecStartPre|ExecStartPost|ExecReload|ExecStop|ExecStopPost)=.*(python|\.venv|\.py([[:space:]]|$))' systemd-candidates; then echo 'Python service command denied' >&2; return 1; fi
    sha256sum --strict -c SHA256SUMS >/dev/null
    cmp SHA256SUMS <(find . -type f ! -name SHA256SUMS -print0 | LC_ALL=C sort -z | xargs -0 sha256sum)
)
(cd "$tmp"; find . -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum > "$tmp.manifest")
mv -- "$tmp.manifest" "$tmp/SHA256SUMS"
verify "$tmp"
dest="$root/$sha"
if [[ -e "$dest" || -L "$dest" ]]; then
    [[ -d "$dest" && ! -L "$dest" ]]
    verify "$dest"
    cmp "$tmp/SHA256SUMS" "$dest/SHA256SUMS"
    echo "NATIVE_RELEASE_REUSED $sha"
else
    mv -T -- "$tmp" "$dest"
    echo "NATIVE_RELEASE_STAGED $sha"
fi
