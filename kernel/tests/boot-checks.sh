# Se ejecuta dentro de la VM de boot-os.scm.  Escribe en la consola serie una línea por
# comprobación y, al final, "X260-TEST fin N", donde N es el número de fallos.
exec >/dev/ttyS0 2>&1
# En Guix los módulos no están en /lib/modules.
export LINUX_MODULE_DIRECTORY=/run/booted-system/kernel/lib/modules
failed=0

check() { # NOMBRE ORDEN...
  local name=$1 out
  shift
  if out=$("$@" 2>&1); then
    echo "X260-TEST bien $name"
  else
    echo "X260-TEST FALLO $name: $out"
    failed=$((failed + 1))
  fi
}

bound() { # BUS DRIVER: hay al menos un dispositivo usando ese driver
  local device
  for device in "/sys/bus/$1/drivers/$2/"*[0-9]*; do
    [ -e "$device" ] && return 0
  done
  echo "ningún dispositivo $1 usa $2"
  return 1
}

wait_for() { # ORDEN...: hasta 60 s
  local _
  for _ in $(seq 60); do
    "$@" >/dev/null 2>&1 && return 0
    sleep 1
  done
  "$@"
}

release() { case $(uname -r) in *-x260) ;; *) uname -r; return 1 ;; esac; }

mount_label() { # ETIQUETA CARPETA
  local device
  wait_for findfs "LABEL=$1" || return 1
  device=$(findfs "LABEL=$1") && mkdir -p "$2" && mount -t ext4 "$device" "$2"
}

pool() {
  mkdir -p /pool && mergerfs -o allow_other,use_ino,cache.files=auto-full,category.create=mfs,minfreespace=1M \
    /disk-sata:/disk-uas /pool && echo hola >/pool/archivo && [ "$(cat /pool/archivo)" = hola ]
}

vfat() {
  mkfs.vfat /dev/vdb && mkdir -p /efi &&
    mount -o codepage=437,iocharset=iso8859-1 /dev/vdb /efi && umount /efi
}

firewall() { nft list counter inet filter blocked_internet && nft list table inet traffic; }

ipv4() { ip -4 -o address show scope global | grep -q inet; }

# Sin el hardware no se pueden cargar, pero sí comprobar que están completos.
modules() {
  local module missing=0
  for module in i915 e1000e rtsx_pci_sdmmc thinkpad_acpi think_lmi \
    snd_hda_intel snd_hda_codec_alc269 snd_hda_codec_intelhdmi iTCO_wdt mei_me \
    intel_rapl_msr coretemp x86_pkg_temp_thermal intel_pch_thermal i2c_i801 r8152 \
    ntfs3 exfat tcp_diag udp_diag; do
    modprobe -n "$module" || missing=1
  done
  return $missing
}

clean_log() { ! dmesg | grep -E 'BUG:|Oops|Call Trace|Unknown symbol|disagrees about version'; }

check "versión propia" release
check "disco SATA (ahci)" bound pci ahci
check "disco USB (uas)" wait_for bound usb uas
check "ext4 en SATA" mount_label prueba-sata /disk-sata
check "ext4 en USB" mount_label prueba-uas /disk-uas
check "mergerfs" pool
check "vfat" vfat
check "red e1000e" bound pci e1000e
check "dirección por DHCP" wait_for ipv4
check "firewall" firewall
check "conexiones por socket (ss)" ss -tuna
check "swap zram" wait_for grep -q zram /proc/swaps
check "espacios de nombres" unshare --user --pid --net --mount --fork true
check "config.gz" test -r /proc/config.gz
check "módulos del equipo" modules
check "kernel sin errores" clean_log
echo "X260-TEST fin $failed"
sync
halt
