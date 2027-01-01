#!/usr/bin/env bash
# Espera a que el sitio muestre lo que se acaba de desplegar.
#
# Uso: wait-published.sh SITIO CARPETA [INTENTOS]
# GitHub sirve copias de hasta 10 minutos.  El siguiente workflow que publique parte de lo que
# lee del sitio: con una copia antigua borraría lo recién publicado.  Por eso este paso va
# dentro del trabajo que publica, que no deja empezar a otro hasta que termina.
set -euo pipefail
# shellcheck source=packages/lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

(($# == 2 || $# == 3)) || die "uso: wait-published.sh SITIO CARPETA [INTENTOS]"
site=${1%/} folder=$2 attempts=${3:-50}
check_url "$site"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$folder"
pending=(*.json *.narinfo)
for ((n = 1; n <= attempts; n++)); do
  left=()
  for file in "${pending[@]}"; do
    curl --silent --fail --globoff --proto "=$protocol" --connect-timeout 20 --max-time 60 \
      --output "$work/live" "$site/$file" && cmp -s "$work/live" "$file" || left+=("$file")
  done
  ((${#left[@]} > 0)) || { echo "el sitio ya muestra lo publicado"; exit 0; }
  pending=("${left[@]}")
  ((n == attempts)) || sleep 15
done
die "el sitio aún no muestra: ${pending[*]}"
