#!/usr/bin/env bash
# Qué procesador emula boot-test.sh: el kernel ajustado a Skylake no arranca en el
# que QEMU pone por defecto.  Con guix y QEMU de mentira, haya /dev/kvm o no.
set -euo pipefail
export LC_ALL=C

kernel=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
failed=0
fail() { echo "FALLO: $*" >&2; failed=1; }

mkdir -p "$work/bin" "$work/tools/sbin"
cat >"$work/bin/guix" <<'GUIX'
#!/bin/sh
echo "$*" >>"$GUIX_LOG"
case "$1 $2" in
  "system vm") echo "$FAKE_RUN_VM" ;;
  "build e2fsprogs") echo "$FAKE_TOOLS" ;;
  *) echo "guix de mentira: $*" >&2; exit 64 ;;
esac
GUIX
cat >"$work/bin/qemu" <<'QEMU'
#!/usr/bin/env bash
printf '%s\0' "$@" >"$QEMU_ARGS"
for arg in "$@"; do
  [[ $arg != file:* ]] || echo "X260-TEST fin ${QEMU_FIN:-0}" >"${arg#file:}"
done
QEMU
printf '#!/bin/sh\nexit 0\n' >"$work/tools/sbin/mke2fs"

# El script de `guix system vm': con -enable-kvm solo si al generarlo había /dev/kvm.
run_vm() { # ARCHIVO [-enable-kvm]
  printf '#!/bin/sh\nexec %s -kernel /k -append "root=/dev/vda1 quiet" %s -object rng-random,id=r -m  512 "$@"\n' \
    "$work/bin/qemu" "${2-}" >"$1"
  chmod 555 "$1"
}
run_vm "$work/vm-kvm" -enable-kvm
run_vm "$work/vm-tcg"
chmod +x "$work/bin"/* "$work/tools/sbin/mke2fs"
export GUIX_LOG=$work/guix.log QEMU_ARGS=$work/qemu.args FAKE_TOOLS=$work/tools
original=$(sha256sum "$work/vm-kvm" && stat -c %a "$work/vm-kvm")

# boot SCRIPT-DE-LA-VM [ACELERACIÓN]: deja status, output y los argumentos de QEMU
boot() {
  local accel=()
  (($# < 2)) || accel=("BOOT_TEST_ACCEL=$2")
  rm -f "$QEMU_ARGS"
  : >"$GUIX_LOG"
  status=0
  env -u BOOT_TEST_ACCEL "${accel[@]}" BOOT_TEST_TIMEOUT=60 PATH="$work/bin:$PATH" \
    FAKE_RUN_VM="$1" bash "$kernel/scripts/boot-test.sh" >"$work/output" 2>&1 || status=$?
  args=()
  [[ ! -f $QEMU_ARGS ]] || mapfile -d '' args <"$QEMU_ARGS"
}
has_arg() {
  local arg
  for arg in "${args[@]}"; do [[ $arg != "$1" ]] || return 0; done
  return 1
}
# QEMU se queda con el último -cpu.
cpu() {
  local i found=ninguno
  for ((i = 0; i + 1 < ${#args[@]}; i++)); do
    [[ ${args[i]} != -cpu ]] || found=${args[i + 1]}
  done
  echo "$found"
}
started() { # CASO: la prueba de arranque terminó bien
  ((status == 0)) || { cat "$work/output" >&2; fail "$1: la prueba falló"; }
}
kvm() { # CASO
  has_arg -enable-kvm || fail "$1: QEMU no recibió -enable-kvm"
  [[ $(cpu) == host ]] || fail "$1: con KVM, -cpu $(cpu) en vez de host"
}
emulated() { # CASO
  ! has_arg -enable-kvm || fail "$1: QEMU recibió -enable-kvm"
  [[ $(cpu) == max ]] || fail "$1: al emular, -cpu $(cpu) en vez de max"
  ! has_arg host || fail "$1: al emular se pidió -cpu host"
}

boot "$work/vm-kvm"
started T13
kvm T13

boot "$work/vm-tcg"
started T14
emulated T14

boot "$work/vm-kvm" tcg
started T15
emulated T15
# Los argumentos del script, en su orden, y los de la prueba
expected=(-kernel /k -append "root=/dev/vda1 quiet" -object "rng-random,id=r" -m 512)
i=0
for arg in "${args[@]}"; do
  ((i >= ${#expected[@]})) || [[ $arg != "${expected[i]}" ]] || i=$((i + 1))
done
((i == ${#expected[@]})) || fail "T15: se perdió un argumento del script: ${expected[i]}"
{ has_arg -serial && has_arg -netdev; } || fail "T15: se perdieron argumentos de la prueba"
[[ $(sha256sum "$work/vm-kvm" && stat -c %a "$work/vm-kvm") == "$original" ]] ||
  fail "T15: cambió el script original"

boot "$work/vm-kvm" kvm
started T16
kvm T16
boot "$work/vm-tcg" kvm
((status != 0)) || fail "T16: pidiendo KVM con un script sin él, terminó bien"
grep -q KVM "$work/output" || fail "T16: el error no nombra KVM"
[[ ! -e $QEMU_ARGS ]] || fail "T16: sin KVM se lanzó QEMU"

for value in KVM xyz; do
  boot "$work/vm-kvm" "$value"
  ((status != 0)) || fail "T17: se aceptó BOOT_TEST_ACCEL=$value"
  grep -qF -- "$value" "$work/output" || fail "T17: el error no cita '$value'"
  [[ ! -s $GUIX_LOG ]] || fail "T17: con '$value' se llamó a guix"
done

export QEMU_FIN=1
boot "$work/vm-kvm" tcg
((status != 0)) || fail "T18: una prueba que falla emulando se dio por buena"
emulated T18

exit "$failed"
