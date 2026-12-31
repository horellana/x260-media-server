#!/usr/bin/env bash
# configure.sh configura siempre con LLVM: un make sin LLVM=1 hace que Kconfig crea que
# compila GCC y quite el LTO sin avisar.  Con un make de mentira, sin kernel.
set -euo pipefail
export LC_ALL=C
: "${GUIX_ENVIRONMENT:?ejecutar dentro de guix shell (kernel/tests/run.sh)}"

kernel=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
failed=0
fail() { echo "FALLO: $*" >&2; failed=1; }

# Apunta «LLVM objetivos variables»; como Kconfig, olddefconfig sin LLVM=1 pierde el LTO.
mkdir "$work/make"
cat >"$work/make/make" <<'MAKE'
#!/usr/bin/env bash
llvm=${LLVM-} dir=. words=()
while (($# > 0)); do
  case $1 in
    -C) dir=$2; shift ;;
    LLVM=*) llvm=${1#LLVM=} ;;
    *) words+=("$1") ;;
  esac
  shift
done
echo "${llvm:-no} ${words[*]}" >>"$MAKE_LOG"
for word in "${words[@]}"; do
  case $word in
    olddefconfig) [[ $llvm == 1 ]] || sed -i '/CONFIG_LTO_CLANG_FULL/d' "$dir/.config" ;;
    savedefconfig) cp "$dir/.config" "$dir/defconfig" ;;
  esac
done
MAKE
chmod +x "$work/make/make"
export MAKE_LOG=$work/make.log
tools=(clang ld.lld llvm-ar llvm-nm)

# doubles DIRECTORIO [AUSENTE]: las herramientas de LLVM, salvo una
doubles() {
  local tool
  mkdir "$1"
  for tool in "${tools[@]}"; do
    [[ $tool == "${2-}" ]] || printf '#!/bin/sh\nexit 0\n' >"$1/$tool"
  done
  chmod +x "$1"/*
}

# configure DIRECTORIO-DE-DOBLES: solo ve los dobles y las herramientas de `guix shell'
configure() {
  env -u LLVM -u MAKEFLAGS PATH="$1:$work/make:$GUIX_ENVIRONMENT/bin" \
    bash "$kernel/scripts/configure.sh" "$work/src" "$work/base" "$work/out" >"$work/output" 2>&1
}

mkdir "$work/src"
touch "$work/src/Kconfig"
echo 'CONFIG_EXT4_FS=y' >"$work/base" # como la de Guix: sin LTO
doubles "$work/all"

: >"$MAKE_LOG"
if configure "$work/all"; then
  # T6
  if grep -v '^1 ' "$MAKE_LOG" >"$work/without"; then
    fail "T6: make sin LLVM=1: $(cut -d' ' -f2- "$work/without" | sed 's/ LSMOD=.*//' | sort -u | tr '\n' ' ')"
  fi
  for goal in olddefconfig yes2modconfig localmodconfig savedefconfig; do
    grep -qw -- "$goal" "$MAKE_LOG" || fail "T6: no se llamó a make $goal"
  done
  ! grep -w localmodconfig "$MAKE_LOG" | grep -qv 'LSMOD=/' || fail "T6: localmodconfig sin LSMOD="
  # T7
  grep -qx 'CONFIG_LTO_CLANG_FULL=y' "$work/out" ||
    fail "T7: el defconfig de salida no tiene CONFIG_LTO_CLANG_FULL=y"
else
  cat "$work/output" >&2
  fail "T6/T7: configure.sh falló con todas las herramientas"
fi

# T8: sin una herramienta, avisa antes de tocar nada
for missing in "${tools[@]}"; do
  doubles "$work/no-$missing" "$missing"
  rm -f "$work/src/.config" "$work/out"
  echo 'CONFIG_PREVIA=y' >"$work/src/.config"
  echo 'salida anterior' >"$work/out"
  before=$(sha256sum "$work/src/.config" "$work/out")
  : >"$MAKE_LOG"
  if configure "$work/no-$missing"; then
    fail "T8: sin $missing terminó bien"
  else
    grep -qF -- "$missing" "$work/output" || fail "T8: sin $missing, el mensaje no la nombra"
  fi
  [[ ! -s $MAKE_LOG ]] || fail "T8: sin $missing se ejecutó make"
  [[ $(sha256sum "$work/src/.config" "$work/out") == "$before" ]] ||
    fail "T8: sin $missing cambió .config o la salida"
done

exit "$failed"
