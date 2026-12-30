#!/usr/bin/env bash
# Prueba jellyfin-copies.sh sin root: pgrep y mount son falsos.  El "mount" falso
# enlaza la copia sobre el original, que para `test -ef` se ve igual que uno real.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
script=$PWD/jellyfin-copies.sh

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
copies=$work/copias originals=$work/originales
mkdir -p "$work/bin" "$copies/tv/Una serie" "$originals/tv/Una serie"

cat > "$work/bin/pgrep" <<'STUB'
#!/usr/bin/env bash
[ -n "${FAKE_PID:-}" ] && echo "$FAKE_PID"
STUB
cat > "$work/bin/mount" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$MOUNT_LOG"
[ "$1 $2 $3" = "-N /proc/$FAKE_PID/ns/mnt --bind" ] || exit 1
ln -f -- "$4" "$5"
STUB
chmod +x "$work/bin/"*
export PATH="$work/bin:$PATH" MOUNT_LOG=$work/log FAKE_PID=$$

fail() { echo "FALLO: $1" >&2; exit 1; }
mounts() { wc -l < "$MOUNT_LOG"; }
run() { bash "$script" once "$copies" "$originals"; }
: > "$MOUNT_LOG"

episode="tv/Una serie/E01 [HDR] 'x'.mkv"
echo original > "$originals/$episode"
echo copia > "$copies/$episode"
echo "a medias" > "$copies/tv/Una serie/E02.mkv.partial"
echo original > "$originals/tv/Una serie/E02.mkv"
echo original > "$originals/tv/Una serie/E03.mkv"
echo huerfana > "$copies/tv/Una serie/E04.mkv"

FAKE_PID='' run || fail "sin Jellyfin en marcha no debe dar error"
[ "$(mounts)" = 0 ] || fail "ha montado sin Jellyfin en marcha"

run
[ "$(cat "$originals/$episode")" = copia ] || fail "no muestra la copia en lugar del original"
[ "$(cat "$originals/tv/Una serie/E02.mkv")" = original ] || fail "usa una copia a medias"
[ "$(cat "$originals/tv/Una serie/E03.mkv")" = original ] || fail "toca un archivo sin copia"
[ ! -e "$originals/tv/Una serie/E04.mkv" ] || fail "crea un archivo cuyo original no existe"
[ "$(mounts)" = 1 ] || fail "esperaba un solo montaje, no $(mounts)"

run
[ "$(mounts)" = 1 ] || fail "vuelve a montar lo que ya estaba"

rm -r "$copies"
run || fail "sin carpeta de copias no debe dar error"
echo "jellyfin-copies: bien"
