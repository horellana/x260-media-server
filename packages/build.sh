#!/usr/bin/env bash
# Compila los paquetes de published-packages.scm que el sitio aún no tiene.
#
# Uso: build.sh SALIDA SITIO GUIX...
# Deja en SALIDA (carpeta nueva) packages.json y un <sha256>.nar.zst por paquete.  Con varios
# GUIX, compila lo que necesite cada uno; lo que coincide, una vez.  Escribe count=N y
# digest=... en la salida estándar.  Las dependencias vienen de los servidores oficiales.
set -euo pipefail
# shellcheck source=packages/lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

(($# >= 3)) || die "uso: build.sh SALIDA SITIO GUIX..."
out=$1 site=${2%/}
shift 2
check_url "$site"
mkdir "$out" || die "$out ya existe"

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
official="https://bordeaux.guix.gnu.org https://ci.guix.gnu.org"
declare -A seen
echo '[]' >"$out/packages.json"
for guix in "$@"; do
  index=-1
  expected=$(paths "$guix")
  while read -r path <&3; do
    index=$((index + 1))
    [[ -z "${seen[$path]-}" ]] || continue
    seen[$path]=1
    [[ "$path" =~ $item_re ]]
    if fetch "$site/${BASH_REMATCH[1]}.narinfo" "$work/narinfo" 65536; then
      echo "ya publicado: $path" >&2
      continue
    fi
    echo "compilando: $path" >&2
    built=$("$guix" build --no-grafts --cores=0 --substitute-urls="$official" \
      -e "(list-ref (load \"$list\") $index)") || die "no compila: $path"
    grep -qxF "$path" <<<"$built" || die "compiló '$built', no $path"
    facts=$(guix repl -- "$helpers/export-nar.scm" "$path" "$work/nar") ||
      die "no se pudo exportar $path"
    sum=$(sha256sum "$work/nar" | cut -d' ' -f1)
    jq --arg path "$path" --arg sum "$sum" --argjson size "$(stat -c %s "$work/nar")" \
      --argjson facts "$facts" \
      '. + [$facts + {store_path: $path, archive_sha256: $sum, archive_size: $size}]' \
      "$out/packages.json" >"$work/json"
    mv "$work/nar" "$out/$sum.nar.zst"
    cp "$work/json" "$out/packages.json"
  done 3<<<"$expected"
done
echo "count=$(jq length "$out/packages.json")"
echo "digest=$(digest "$out/packages.json")"
