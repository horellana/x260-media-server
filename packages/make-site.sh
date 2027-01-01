#!/usr/bin/env bash
# Firma los paquetes de ARTEFACTO (de build.sh) y escribe en SALIDA el sitio entero, con los
# kernels y los paquetes que ya había.
#
# Uso: PACKAGES_CONFIRMED_DIGEST=... make-site.sh ARTEFACTO CLAVE SALIDA SITIO GUIX...
# Solo firma lo que este commit calcula con alguno de los GUIX, y solo si otra compilación,
# en otra máquina, dio el mismo resultado (PACKAGES_CONFIRMED_DIGEST).
set -euo pipefail
# shellcheck source=packages/lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

(($# >= 5)) || die "uso: make-site.sh ARTEFACTO CLAVE SALIDA SITIO GUIX..."
artifact=$1 key=$2 out=$3 site=${4%/}
shift 4
check_url "$site"
[[ -s "$key" ]] || die "falta la clave"
[[ ! -e "$out" ]] || die "$out ya existe"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
new=$work/site
mkdir -p "$new/nar"

# Se comprueba y se firma la copia, no el original.
packages=$work/packages.json
cp "$artifact/packages.json" "$packages" || die "falta packages.json"
jq -es --arg hash "$hash_re" '
  def matches($re): type == "string" and test("\\A(?:" + $re + ")\\z");
  def count: type == "number" and . > 0 and . == floor and . < 1e12;
  def item: matches("/gnu/store/" + $hash + "-[0-9a-zA-Z+._?=-]+");
  length == 1 and (.[0] | type == "array" and length > 0 and length <= 20
    and (map(.store_path) | unique | length) == length
    and all(type == "object" and (.store_path | item)
      and (.nar_hash | matches("sha256:[0-9a-df-np-sv-z]{52}"))
      and (.nar_size | count) and (.archive_size | count)
      and (.archive_sha256 | matches("[0-9a-f]{64}"))
      and (.references | type == "array" and all(item))))' "$packages" >/dev/null ||
  die "packages.json no es válido"
[[ "${PACKAGES_CONFIRMED_DIGEST-}" =~ ^[0-9a-f]{64}$ ]] || die "falta la confirmación"
[[ "$(digest "$packages")" == "$PACKAGES_CONFIRMED_DIGEST" ]] ||
  die "las dos compilaciones no dan lo mismo: no se firma"

expected=''
for guix in "$@"; do
  expected+=$(paths "$guix")$'\n'
done
hashes=()
for ((i = 0; i < $(jq length "$packages"); i++)); do
  jq ".[$i]" "$packages" >"$work/one.json"
  path=$(jq -r .store_path "$work/one.json")
  grep -qxF "$path" <<<"$expected" || die "este commit no compila $path"
  [[ "$path" =~ $item_re ]]
  hash=${BASH_REMATCH[1]}
  sum=$(jq -r .archive_sha256 "$work/one.json")
  nar=$new/nar/$sum.nar.zst
  cp "$artifact/$sum.nar.zst" "$nar" || die "falta el archivo de $path"
  [[ "$(sha256sum "$nar" | cut -d' ' -f1)" == "$sum" ]] || die "el archivo de $path no cuadra"
  # Comprueba también que el archivo contenga lo que dice la descripción.
  guix repl -- "$helpers/substitute-narinfo.scm" sign "$key" "$public" "$work/one.json" \
    "$nar" "nar/$sum.nar.zst" >"$new/$hash.narinfo" || die "no se pudo firmar $path"
  hashes+=("$hash")
done
jq -n '{schema: 1, packages: $ARGS.positional}' --args "${hashes[@]}" >"$new/packages.json"
echo 'StoreDir: /gnu/store' >"$new/nix-cache-info"

# Lo que este commit usa no se retira por antiguo.
PACKAGES_IN_USE=$expected "$here/carry-site.sh" packages "$site" "$new"
"$here/carry-site.sh" kernels "$site" "$new"
cp -r "$new" "$out"
# La copia pasa por la umask, que en el workflow es 077, y Pages tiene que poder leerla.
chmod -R u=rwX,go=rX "$out"
