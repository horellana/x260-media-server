#!/bin/sh
# Mantiene en el pool los discos externos que estén conectados.
#
#   pool-disks.sh once|watch POOL MONTAJE=ETIQUETA...
#
# once: espera como mucho 15 s a que aparezcan todos y termina.
# watch: cada 5 s añade el disco que se conecta y retira el que se desconecta.
# El punto de montaje es inmutable: sin su disco no se puede escribir en él, así
# que nada acaba por error en el SSD interno.
mode=$1 pool=$2
shift 2
control=$pool/.mergerfs

mounted() { mountpoint -q "$1"; }
in_pool() {
    getfattr --only-values -n user.mergerfs.branches "$control" 2>/dev/null |
        tr ':' '\n' | grep -q "^$1="
}
branch() { setfattr -n user.mergerfs.branches -v "$1" "$control"; }

# Devuelve 0 si el disco queda en el pool.
sync_disk() {
    dir=${1%%=*} device=/dev/disk/by-label/${1#*=}
    # Montado, pero el dispositivo ya no existe: se ha desconectado.
    if mounted "$dir" && [ ! -b "$(findmnt -nro SOURCE --mountpoint "$dir" | tail -n 1)" ]; then
        echo "$dir: disco desconectado, lo retiro del pool"
        if in_pool "$dir"; then branch "-$dir"; fi
        umount -l "$dir"
    fi
    if ! mounted "$dir"; then
        if in_pool "$dir"; then branch "-$dir"; fi
        mkdir -p "$dir"
        chmod 0 "$dir" 2>/dev/null
        chattr +i "$dir" || return 1
        [ -b "$device" ] || return 1
        mount -t ext4 -o noatime,nosuid,nodev "$device" "$dir" || return 1
    fi
    in_pool "$dir" && return 0
    # mergerfs no copia el setgid al crear carpetas en otro disco; lo que se cree
    # dentro de estas sí lo hereda.
    for source in "$pool"/*/; do
        copy=$dir/$(basename "$source")
        mkdir -p "$copy"
        chown --reference="$source" "$copy"
        chmod --reference="$source" "$copy"
    done
    branch "+>$dir" && echo "$dir: añadido al pool"
}

tries=0
while :; do
    missing=0
    for disk in "$@"; do sync_disk "$disk" || missing=1; done
    if [ "$mode" = once ]; then
        [ $missing = 0 ] && exit 0
        tries=$((tries + 1))
        [ $tries -ge 15 ] && { echo "faltan discos; sigo sin ellos"; exit 0; }
        sleep 1
    else
        sleep 5
    fi
done
