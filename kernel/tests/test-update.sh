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

# Un salto de serie con Clang: el único camino en el que update-linux.sh configura el
# kernel, y en el que un make sin LLVM=1 quitaría el LTO sin avisar.
: "${GUIX_ENVIRONMENT:?ejecutar dentro de guix shell (kernel/tests/run.sh)}"
failed=0
problem() { echo "FALLO: $*" >&2; failed=1; }

jump=$work/jump
cp -R "$repo" "$jump"
defconfig=$jump/kernel/channel/x260/aux-files/x260.defconfig
grep -qx 'CONFIG_LTO_CLANG_FULL=y' "$defconfig" || echo 'CONFIG_LTO_CLANG_FULL=y' >>"$defconfig"
for v in 7.3.11 7.4.1; do
  mkdir -p "$work/jump-src/linux-$v"
  echo 'mainmenu "kernel de mentira"' >"$work/jump-src/linux-$v/Kconfig"
  tar -cf "$work/linux-$v.tar" -C "$work/jump-src" "linux-$v"
  xz -c "$work/linux-$v.tar" >"$mirror/v7.x/linux-$v.tar.xz"
  gpg --batch --quiet --yes --detach-sign -o "$mirror/v7.x/linux-$v.tar.sign" "$work/linux-$v.tar"
done

# make y LLVM solo existen dentro del `guix shell' de mentira.
mkdir "$work/llvm-bin" "$work/fake-bin"
for tool in clang ld.lld llvm-ar llvm-nm; do
  printf '#!/bin/sh\nexit 0\n' >"$work/llvm-bin/$tool"
done
cat >"$work/llvm-bin/make" <<'MAKE'
#!/usr/bin/env bash
llvm=${LLVM-} dir=. words=()
while (($# > 0)); do
  case $1 in
    -C) dir=$2; shift ;;
    LLVM=*) llvm=${1#LLVM=} ;;
    LSMOD=*) ;;
    *) words+=("$1") ;;
  esac
  shift
done
echo "${llvm:-no} ${dir##*/} ${words[*]}" >>"$MAKE_LOG"
for word in "${words[@]}"; do
  case $word in
    olddefconfig) [[ $llvm == 1 ]] || sed -i '/CONFIG_LTO_CLANG_FULL/d' "$dir/.config" ;;
    savedefconfig) cp "$dir/.config" "$dir/defconfig" ;;
  esac
done
MAKE
cat >"$work/fake-bin/guix" <<'GUIX'
#!/usr/bin/env bash
case $1 in
  hash) exec "$REAL_GUIX" "$@" ;;
  shell)
    shift
    manifest=
    while (($# > 0)) && [[ $1 != -- ]]; do
      case $1 in
        -m) manifest=$2; shift ;;
        --manifest=*) manifest=${1#*=} ;;
      esac
      shift
    done
    shift
    echo "$manifest" >>"$SHELL_LOG"
    export PATH=$LLVM_BIN:$PATH
    exec "$@"
    ;;
  *) echo "guix de mentira: $*" >&2; exit 64 ;;
esac
GUIX
chmod +x "$work/llvm-bin"/* "$work/fake-bin/guix"
export LLVM_BIN=$work/llvm-bin MAKE_LOG=$work/make.log SHELL_LOG=$work/shell.log
REAL_GUIX=$(command -v guix)
export REAL_GUIX
: >"$MAKE_LOG"
: >"$SHELL_LOG"

caller_path=$work/fake-bin:$GUIX_ENVIRONMENT/bin
! PATH=$caller_path command -v clang >/dev/null || problem "T12: hay un clang fuera de guix shell"
# T12: sin clang a la vista de quien llama, actualiza sin quejarse
if env -u LLVM -u MAKEFLAGS PATH="$caller_path" "$jump/$s/update-linux.sh" \
  --no-build --to 7.4.1 --save-configs "$work/configs" >"$work/out" 2>&1; then
  # T9
  if grep -v '^1 ' "$MAKE_LOG" >"$work/without"; then
    problem "T9: make sin LLVM=1: $(cut -d' ' -f2- "$work/without" | sort -u | tr '\n' ',')"
  fi
  for call in 'linux-7.3.11 olddefconfig' 'linux-7.4.1 listnewconfig' 'linux-7.4.1 savedefconfig'; do
    grep -q " $call\$" "$MAKE_LOG" || problem "T9: no se llamó a make en $call"
  done
  [[ $(sort -u "$SHELL_LOG") == "$jump/kernel/manifest-kernel.scm" ]] ||
    problem "T9: no todo pasó por guix shell con manifest-kernel.scm: $(sort -u "$SHELL_LOG")"
  # T10
  for config in old new; do
    grep -qx 'CONFIG_LTO_CLANG_FULL=y' "$work/configs/$config.config" ||
      problem "T10: $config.config perdió CONFIG_LTO_CLANG_FULL=y"
  done
  # T11: la receta solo cambia de versión y de hash
  git -C "$jump" diff -U0 -- "$scm" | grep '^[-+]' | grep -v '^\(---\|+++\)' >"$work/changes"
  if [[ $(wc -l <"$work/changes") != 4 ]] ||
    grep -qvE '^[-+]\(define %linux-(version|hash) "[^"]*"\)$' "$work/changes"; then
    problem "T11: en linux.scm cambió algo más que la versión y el hash"
  fi
else
  cat "$work/out" >&2
  problem "T12: el salto de serie falló sin clang en el PATH"
fi
exit "$failed"
