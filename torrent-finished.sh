# Lleva un torrent terminado de downloading/ a completed/CATEGORÍA.  Lo llama
# rtorrent (ver x260-torrent.scm):
#
#   target RAÍZ RUTA ETIQUETAS   imprime la carpeta de destino, o nada si el
#                                torrent debe quedarse donde está
#   move RUTA CARPETA            mueve los datos e imprime dónde quedaron
#
# La categoría es la primera etiqueta de Flood, tal como se escribió; su carpeta se
# crea si no existe.  Sin etiqueta, o si no sirve como nombre de carpeta, "otros".
# Nunca sobrescribe.
case $1 in
  target)
    root=$2 path=${3%/} tags=$4
    # Solo lo que está directamente en downloading/: si en Flood se eligió otra
    # carpeta (p. ej. para compartir algo que ya estaba), no se toca.
    [ "${path%/*}" = "$root/downloading" ] && [ -e "$path" ] || exit 0
    tag=${tags%%,*}
    # Flood codifica espacios, tildes y símbolos como %XX.
    tag=${tag//\\/\\\\}
    category=$(printf '%b' "${tag//%/\\x}")
    case $category in
      '' | .* | -* | */* | *[[:cntrl:]]*) category=otros ;;
    esac
    [ ${#category} -le 100 ] || category=otros
    printf '%s' "$root/completed/$category" ;;
  move)
    path=${2%/} target=${3%/} name=${2##*/}
    if mkdir -p -- "$target" >&2 && [ ! -e "$target/$name" ] &&
       mv -nT -- "$path" "$target/$name" >&2 && [ ! -e "$path" ]; then
      printf '%s' "$target"
    else
      printf '%s' "${path%/*}"
    fi ;;
esac
