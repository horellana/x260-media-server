#!/usr/bin/env bash
# Arranca el kernel del X260 en una VM (kernel/tests/boot-os.scm) con un disco SATA, uno
# USB-UAS y una tarjeta e1000e, y comprueba lo que dice boot-checks.sh.
#
# Uso: boot-test.sh
#   BOOT_TEST_TIMEOUT  segundos como máximo (por defecto 900: sin KVM es lento)
# Usa KVM si se puede; si no, emula.  Necesita guix, su daemon y bash.
set -euo pipefail

die() {
  echo "boot-test: $*" >&2
  exit 1
}

kernel=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
# Con /dev/kvm presente, el script de Guix lo exige y no pasa a emular.
[[ ! -e /dev/kvm || -w /dev/kvm ]] || die "sin permiso para usar /dev/kvm"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

run_vm=$(guix system vm "$kernel/tests/boot-os.scm") || die "no se pudo preparar la VM"
tools=$(guix build e2fsprogs | grep -v -- '-debug$\|-static$' | head -n 1)
for disk in sata uas; do
  truncate -s 200M "$work/$disk.img"
  mkdir "$work/$disk"
  "$tools/sbin/mke2fs" -q -t ext4 -L "prueba-$disk" "$work/$disk.img"
done

truncate -s 64M "$work/vfat.img"

log=$work/serial.log
start=$SECONDS
timeout -k 10 "${BOOT_TEST_TIMEOUT:-900}" "$run_vm" -m 1024 -smp 2 -display none -no-reboot \
  -serial "file:$log" \
  -netdev user,id=n -device e1000e,netdev=n \
  -drive "file=$work/vfat.img,format=raw,if=virtio" \
  -device ich9-ahci,id=ahci \
  -drive "file=$work/sata.img,format=raw,if=none,id=sata" -device ide-hd,drive=sata,bus=ahci.0 \
  -device qemu-xhci,id=xhci -device usb-uas,id=uas,bus=xhci.0 \
  -drive "file=$work/uas.img,format=raw,if=none,id=uasd" -device scsi-hd,drive=uasd,bus=uas.0 ||
  echo "boot-test: la VM terminó con código $?" >&2

grep -a '^X260-TEST' "$log" | tr -d '\r' || true
if ! tr -d '\r' <"$log" | grep -qx 'X260-TEST fin 0'; then
  echo "--- final de la consola" >&2
  tail -n 60 "$log" >&2
  die "la prueba no pasó"
fi
echo "arranque correcto en $((SECONDS - start)) s"
