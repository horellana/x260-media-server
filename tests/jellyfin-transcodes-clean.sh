#!/usr/bin/env bash
# Comprueba qué borra jellyfin-transcodes-clean.sh.
set -eu
cd "$(dirname "$0")/.."
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
clean() { bash jellyfin-transcodes-clean.sh "$tmp/t" 30; }
check() { # MENSAJE ESPERADO
    got=$(cd "$tmp/t" && find . -type f -printf '%f\n' | sort | tr '\n' ' ')
    if [ "$got" = "$2" ]; then echo "bien: $1"; else echo "MAL: $1: «$got»"; exit 1; fi
}
a=$(printf 'a%.0s' {1..32}); b=$(printf 'b%.0s' {1..32})
mkdir "$tmp/t"

clean; check "una carpeta vacía no es un error" ""

touch -d '2 hours ago' "$tmp/t/$a-1.mp4" "$tmp/t/${a}0.mp4" "$tmp/t/$a.m3u8"
touch -d '2 hours ago' "$tmp/t/$b-1.mp4"; touch -d '5 minutes ago' "$tmp/t/${b}90.mp4"
clean; check "borra lo abandonado y conserva entero lo que está en uso" "$b-1.mp4 ${b}90.mp4 "

touch -d '2 hours ago' "$tmp/t/${b}90.mp4" "$tmp/t/otro.txt"
clean; check "no toca archivos con otro nombre" "otro.txt "

if bash jellyfin-transcodes-clean.sh "$tmp/no-existe" 30 2>/dev/null; then
    echo "MAL: sin carpeta debería fallar"; exit 1
fi
echo "bien: sin carpeta falla en vez de borrar en otro sitio"
echo "todo bien"
