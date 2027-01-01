#!/usr/bin/env bash
# Copia a CARPETA lo que el sitio actual ya publica y este despliegue no trae.  Cada
# despliegue de GitHub Pages reemplaza el sitio entero: sin esto, publicar un kernel borraría
# los paquetes, y al revés.
#
# Uso: carry-site.sh packages|kernels SITIO CARPETA
#   packages  los paquetes de packages.json; los llama quien publica un kernel
#   kernels   los kernels de kernels.json y su página; los llama quien publica paquetes
# Solo copia lo que lleva nuestra firma.  Lo que no la pase se descarta con un aviso; si el
# sitio no se puede leer, falla.
# De cada paquete se conservan los 8 más recientes, contando los nuevos.  Son rutas, no versiones:
# cada cambio en una dependencia da una nueva, y el X260 puede ir por detrás.  Las rutas de
# PACKAGES_IN_USE (una por línea) no se retiran.
set -euo pipefail
# shellcheck source=packages/lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

[[ $# -eq 3 && "$1" =~ ^(packages|kernels)$ && -d "$3" ]] ||
  die "uso: carry-site.sh packages|kernels SITIO CARPETA"
kind=$1 site=${2%/} target=$3
check_url "$site"
mkdir -p "$target/nar"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
keep=${PACKAGES_KEEP:-8}

field() { # NOMBRE ARCHIVO: el valor de la única línea NOMBRE de un narinfo
  [[ "$(grep -c "^$1:" "$2")" -eq 1 ]] && sed -n "s/^$1: //p" "$2"
}

# carry HASH: descarga esa entrada y la comprueba.  Deja su nombre en $name.
carry() {
  local narinfo=$work/$1.narinfo nar=$work/$1.nar path url size sum
  [[ ! -e "$target/$1.narinfo" ]] || return 1
  fetch "$site/$1.narinfo" "$narinfo" 65536 || return 1
  guix repl -- "$helpers/substitute-narinfo.scm" verify "$public" "$narinfo" || return 1
  path=$(field StorePath "$narinfo") || return 1
  [[ "$path" =~ $item_re && "${BASH_REMATCH[1]}" == "$1" ]] || return 1
  name=${BASH_REMATCH[2]}
  if [[ $kind == kernels ]]; then
    [[ "$name" =~ ^linux-x260-[0-9]+(\.[0-9]+)*$ ]] || return 1
  else
    [[ "$name" != linux-x260-* ]] || return 1
    name=${name%-*} # sin la versión
    ((${count[$name]-0} < keep)) || grep -qxF "$path" <<<"${PACKAGES_IN_USE-}" || { echo "se retira el antiguo $path" >&2; return 2; }
  fi
  url=$(field URL "$narinfo") || return 1
  [[ "$url" =~ ^nar/([0-9a-f]{64})\.nar\.zst$ ]] || return 1
  sum=${BASH_REMATCH[1]}
  size=$(field FileSize "$narinfo") || return 1
  fetch "$site/$url" "$nar" 268435456 || return 1
  [[ "$(stat -c %s "$nar")" == "$size" ]] || return 1
  [[ "$(sha256sum "$nar" | cut -d' ' -f1)" == "$sum" ]] || return 1
  mv "$nar" "$target/$url"
  mv "$narinfo" "$target/$1.narinfo"
}

# Los nuevos ya están en CARPETA y van primero.
hashes=()
declare -A count
if [[ -f "$target/$kind.json" ]]; then
  [[ $kind == packages ]] || die "$target ya tiene kernels"
  mapfile -t hashes < <(jq -r '.packages[]' "$target/packages.json")
  for hash in "${hashes[@]}"; do
    [[ "$(field StorePath "$target/$hash.narinfo")" =~ $item_re ]]
    name=${BASH_REMATCH[2]%-*}
    count[$name]=$((${count[$name]-0} + 1))
  done
fi

if ! fetch "$site/$kind.json" "$work/index" 65536; then
  [[ $kind == packages ]] || die "el sitio no tiene kernels.json: publicar borraría el kernel"
  warn "el sitio aún no tiene paquetes"
  live=''
else
  live=$(jq -ers --arg kind "$kind" --arg re "^$hash_re\$" '
    if length == 1 and .[0].schema == 1 and (.[0][$kind] | type == "array" and length <= 50
       and all(type == "string" and test($re)))
    then .[0][$kind] | join(" ") else error("índice desconocido") end' "$work/index") ||
    die "no se entiende $site/$kind.json"
fi
refused=0 known=0
for hash in $live; do
  [[ " ${hashes[*]} " != *" $hash "* ]] || continue
  status=0
  carry "$hash" || status=$?
  case $status in
    0)
      hashes+=("$hash")
      count[$name]=$((${count[$name]-0} + 1))
      known=$((known + 1))
      ;;
    2) known=$((known + 1)) ;;
    *)
      refused=$((refused + 1))
      warn "se descarta $hash, que no pasa las comprobaciones"
      ;;
  esac
done
# Que no pase ninguno apunta a que falla la comprobación, no a lo publicado.
((refused == 0 || known > 0)) || die "nada de $site/$kind.json pasa las comprobaciones"
if [[ $kind == kernels ]]; then
  ((${#hashes[@]} > 0)) || die "ningún kernel del sitio es válido: publicar los borraría"
  fetch "$site/index.html" "$target/index.html" 1048576 || die "el sitio no tiene index.html"
fi
jq -n --arg kind "$kind" '{schema: 1, ($kind): $ARGS.positional}' --args "${hashes[@]}" \
  >"$work/new-index"
cp "$work/new-index" "$target/$kind.json"
# Pages necesita poder leerlos, sea cual sea la umask.
chmod -R u=rwX,go=rX "$target"
