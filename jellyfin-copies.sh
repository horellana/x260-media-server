# Hace que Jellyfin vea unas copias en lugar de los archivos originales.
#
#   jellyfin-copies.sh once|watch COPIAS ORIGINALES
#
# Cada archivo de COPIAS sustituye al que tenga la misma ruta en ORIGINALES, mediante un
# montaje que solo existe dentro del contenedor de Jellyfin: rtorrent sigue viendo y
# compartiendo el original.  Ignora los *.partial (copias a medias) y las copias sin original.
# once: una pasada.  watch: repite al arrancar Jellyfin y cada minuto.
mode=$1 copies=$2 originals=$3

show_copies() {
  local pid=$1 copy target
  [ -d "$copies" ] || return 0
  while IFS= read -r -d '' copy; do
    target=$originals/${copy#"$copies"/}
    # -ef: mismo archivo, es decir, ya está montada.
    [ -f "/proc/$pid/root$target" ] || continue
    [ "/proc/$pid/root$target" -ef "$copy" ] && continue
    mount -N "/proc/$pid/ns/mnt" --bind "$copy" "$target" &&
      echo "Jellyfin usa la copia de ${target##*/}"
  done < <(find "$copies" -type f ! -name '*.partial' -print0)
  return 0
}

last_pid='' waited=0
while :; do
  pid=$(pgrep -o -u jellyfin -x jellyfin)
  if [ -n "$pid" ] && { [ "$pid" != "$last_pid" ] || [ $waited -ge 60 ]; }; then
    show_copies "$pid"
    waited=0
  fi
  last_pid=$pid
  [ "$mode" = watch ] || exit 0
  sleep 2
  waited=$((waited + 2))
done
