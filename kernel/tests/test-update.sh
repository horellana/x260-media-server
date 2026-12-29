#!/usr/bin/env bash
# Una actualización automática de principio a fin, sin red: un kernel.org de mentira con
# su propia clave y un repositorio temporal con su «origin».
set -euo pipefail
export LC_ALL=C

kernel=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
work=$(mktemp -d)
trap 'GNUPGHOME=$work/gpg gpgconf --kill all 2>/dev/null || true; rm -rf "$work"' EXIT
unset "${!GIT_@}"
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null

fail() { echo "FALLO: $*" >&2; exit 1; }
refused() { # MENSAJE ORDEN...: la orden tiene que fallar diciendo MENSAJE
  local message=$1
  shift
  if "$@" >"$work/out" 2>&1; then fail "se aceptó: $*"; fi
  grep -qF -- "$message" "$work/out" || { cat "$work/out" >&2; fail "no dijo '$message'"; }
}

# El repositorio, tal como está ahora, con la versión del paquete fijada
repo=$work/repo
mkdir "$repo"
cp -R "$kernel" "$repo/kernel"
scm=kernel/channel/x260/linux.scm
sed -i 's/^(define %linux-version .*/(define %linux-version "7.3.11")/' "$repo/$scm"
rm -f "$repo"/kernel/keys/signatures/linux-7.3.12.tar.sign
git -C "$repo" init -q -b master
git -C "$repo" add -A
git -C "$repo" -c user.name=t -c user.email=t@example.invalid commit -q -m base
git clone -q --bare "$repo" "$work/origin.git"

# kernel.org de mentira
export GNUPGHOME=$work/gpg
mkdir -m 700 "$GNUPGHOME"
gpg --batch --quiet --passphrase '' --quick-gen-key kernel@example.invalid ed25519 sign never 2>/dev/null
gpg --export >"$work/keyring.gpg"
mirror=$work/mirror
mkdir -p "$mirror/v7.x" "$work/src/linux-7.3.12"
echo hola >"$work/src/linux-7.3.12/Makefile"
tar -cf "$work/linux.tar" -C "$work/src" linux-7.3.12
xz -c "$work/linux.tar" >"$mirror/v7.x/linux-7.3.12.tar.xz"
gpg --batch --quiet --detach-sign -o "$mirror/v7.x/linux-7.3.12.tar.sign" "$work/linux.tar"
cat >"$work/releases.json" <<'JSON'
{"latest_stable": {"version": "7.3.12"}, "releases": [
 {"moniker": "mainline", "version": "7.4", "iseol": false},
 {"moniker": "stable", "version": "7.3.12", "iseol": false}]}
JSON
export UPDATE_LINUX_MIRROR=file://$mirror UPDATE_LINUX_KEYRING=$work/keyring.gpg
export KERNEL_UPDATE_RELEASES_URL=file://$work/releases.json

cd "$repo"
s=kernel/scripts
$s/pick-kernel-update.sh >"$work/plan"
grep -qx 'candidate point 7.3.12' "$work/plan" || fail "el plan no ofrece 7.3.12"
! grep -q 'series' "$work/plan" || fail "ofrece una serie que aún no tiene revisiones"

$s/prepare-kernel-update.sh "$work/plan" "$work/update" 2>"$work/log" ||
  { cat "$work/log" >&2; fail "prepare"; }
$s/offered-version.sh "$work/update/version" "7.3.12" >/dev/null
commit=$($s/commit-kernel-update.sh "$work/update/update.patch" 7.3.12 "$work/bundle")
[[ -z "$(git status --porcelain)" ]] || fail "la comprobación tocó el repositorio"

git clone -q "$work/origin.git" "$work/ci"
"$work/ci/$s/checkout-kernel-update.sh" "$work/bundle" "$commit"
grep -qx '(define %linux-version "7.3.12")' "$work/ci/$scm" || fail "la versión no cambió"
[[ -f "$work/ci/kernel/keys/signatures/linux-7.3.12.tar.sign" ]] || fail "falta la firma"
[[ "$(git -C "$work/ci" diff --name-only HEAD~1 | wc -l)" == 2 ]] || fail "cambian archivos de más"

$s/advance-master.sh "$work/bundle" "$commit" "$work/origin.git"
[[ "$(git -C "$work/origin.git" rev-parse master)" == "$commit" ]] || fail "master no avanzó"

# Lo que no se puede aceptar
echo intruso >x260.scm
git add x260.scm
git apply --cached "$work/update/update.patch"
git diff --cached --binary HEAD >"$work/bad.patch"
git reset -q
rm x260.scm
refused "not an allowed change" $s/check-kernel-update.sh "$work/bad.patch" 7.3.12
echo cambiado >>"$work/linux.tar"
xz -c "$work/linux.tar" >"$mirror/v7.x/linux-7.3.12.tar.xz"
refused "signature verification failed" $s/update-linux.sh --no-build --to 7.3.12
[[ -z "$(git status --porcelain)" ]] || fail "un intento fallido cambió el repositorio"
