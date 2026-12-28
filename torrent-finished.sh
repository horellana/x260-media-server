# Lleva un torrent terminado de downloading/ a completed/CATEGORÍA.  Lo llama
# rtorrent (ver x260-torrent.scm):
#
#   target RAÍZ RUTA ETIQUETAS   imprime la carpeta de destino, o nada si el
#                                torrent debe quedarse donde está
#   move RUTA CARPETA            mueve los datos e imprime dónde quedaron
#
# La categoría es la primera etiqueta de Flood que coincida con una carpeta
# conocida; si no hay, "otros".  Nunca sobrescribe.
case $1 in
  target)
    root=$2 path=${3%/} tags=$4
    # Solo lo que está directamente en downloading/: si en Flood se eligió otra
    # carpeta (p. ej. para compartir algo que ya estaba), no se toca.
    [ "${path%/*}" = "$root/downloading" ] && [ -e "$path" ] || exit 0
    category=otros
    IFS=,
    for tag in $tags; do
      case ${tag,,} in   # Flood codifica las tildes como %C3%AD
        peliculas|pel%c3%adculas) category=peliculas; break ;;
        series) category=series; break ;;
        musica|m%c3%basica) category=musica; break ;;
        otros) break ;;
      esac
    done
    printf '%s' "$root/completed/$category" ;;
  move)
    path=${2%/} target=${3%/} name=${2##*/}
    if [ -d "$target" ] && [ ! -e "$target/$name" ] &&
       mv -nT -- "$path" "$target/$name" >&2 && [ ! -e "$path" ]; then
      printf '%s' "$target"
    else
      printf '%s' "${path%/*}"
    fi ;;
esac
