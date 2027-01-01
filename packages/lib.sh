# shellcheck shell=bash disable=SC2034 # las variables las usan los scripts que lo cargan
# Lo común a los scripts de packages/.  Necesita guix, jq, curl y sha256sum.
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
repo=$(cd "$here/.." && pwd)
helpers=$repo/kernel/scripts/lib
list=${PACKAGES_LIST:-$repo/published-packages.scm}
public=${SUBSTITUTE_PUBLIC_KEY:-$repo/kernel/keys/substitutes.pub}
hash_re='[0-9a-df-np-sv-z]{32}'
item_re="^/gnu/store/($hash_re)-([0-9a-zA-Z+._?=-]+)\$"

die() {
  echo "${0##*/}: $*" >&2
  exit 1
}
warn() { echo "${0##*/}: aviso: $*" >&2; }

check_url() {
  [[ "$1" =~ ^(https|file):// ]] || die "no es la dirección de un sitio: '$1'"
  protocol=${BASH_REMATCH[1]}
}

# fetch DIRECCIÓN ARCHIVO MAX_BYTES: 0 si se descargó, 1 si el sitio dice que no existe.
# Cualquier otra cosa detiene el script: publicar sin haber podido leer el sitio actual
# borraría lo que tiene.
fetch() {
  local attempt status code
  for attempt in 1 2 3; do
    status=0
    code=$(curl --silent --show-error --fail --globoff --proto "=$protocol" \
      --connect-timeout 20 --max-time 180 --max-filesize "$3" \
      --write-out '%{http_code}' --output "$2" "$1") || status=$?
    case $protocol:$status:$code in
      file:37:* | https:22:404) rm -f "$2"; return 1 ;; # 37: no hay tal archivo
      file:0:* | https:0:200) [[ "$(stat -c %s "$2")" -gt "$3" ]] || return 0 ;;
    esac
    rm -f "$2"
    ((attempt == 3)) || sleep $((attempt * 3 + RANDOM % 5))
  done
  die "no se pudo leer $1 (curl $status, HTTP $code)"
}

# paths GUIX: las rutas de la lista con ese Guix.
paths() {
  local output line
  output=$("$1" repl -- "$here/paths.scm" "$list") || die "$1 no pudo calcular las rutas"
  [[ -n "$output" ]] || die "la lista de paquetes está vacía"
  while read -r line; do
    [[ "$line" =~ $item_re && "${BASH_REMATCH[2]}" != linux-x260-* ]] ||
      die "no es la ruta de un paquete: '$line'"
  done <<<"$output"
  echo "$output"
}

# digest PACKAGES.JSON: resume qué contiene cada paquete.  Dos compilaciones iguales dan lo
# mismo; no cuenta el archivo comprimido, que se comprueba contra esto al firmar.
digest() {
  jq -cS 'map({store_path, nar_hash, nar_size, references: (.references | sort)})
          | sort_by(.store_path)' "$1" | sha256sum | cut -d' ' -f1
}
