#!/usr/bin/env bash
# Run this trusted checkout as an ordinary user. Do not pipe a downloaded script into sudo.
set -euo pipefail
export LC_ALL=C
expected=${1:?Pass the full fingerprint recorded at key generation}
[[ $expected =~ ^[0-9A-F]{40}$ && $(rpm --eval '%{fedora}') == 45 && $(uname -m) == x86_64 ]]
source_dir="$(cd -- "$(dirname -- "$0")" && pwd)"
base=https://krnya.github.io/mesa-radv-wait-fedora
dir=$(mktemp -d)
trap 'rm -rf -- "$dir"' EXIT
cd "$dir"
export GNUPGHOME="$dir"
key=RPM-GPG-KEY-radv-wait
for file in "$key" radv-wait.repo radv-wait.repo.asc mesa-status mesa-status.asc; do
    curl -fsSL --proto '=https' --proto-redir '=https' --max-filesize 100000 --retry 2 -o "$file" "$base/$file"
done
actual=$(gpg --batch --show-keys --with-colons "$key" | awk -F: '
    $1=="pub" {count++}
    $1=="fpr" && !fp {fp=$10}
    END {if (count != 1 || !fp) exit 1; print fp}')
if [[ $actual != "$expected" ]]; then
    echo "Expected $expected, found $actual. Nothing installed." >&2
    exit 1
fi
gpg --batch --import "$key"
for file in radv-wait.repo mesa-status; do
    gpg --batch --verify "$file.asc" "$file"
    cmp -- "$file" "$source_dir/$file"
done
sudo install -D -m 0644 "$key" "/etc/pki/rpm-gpg/$key"
sudo rpmkeys --import "/etc/pki/rpm-gpg/$key"
sudo install -D -m 0755 mesa-status /usr/local/bin/mesa-status
sudo install -D -m 0644 radv-wait.repo /etc/yum.repos.d/radv-wait.repo
sudo dnf --refresh --repo=radv-wait --setopt=radv-wait.skip_if_unavailable=False makecache
